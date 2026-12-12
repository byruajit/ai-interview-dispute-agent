"""The dispute agent as an explicit state machine.

    load_context -> understand -> check_triage -> policy_check -> make_plan -> request_otp -> await_otp
        -> [queue_officer -> await_officer] -> execute -> respond
    exits from the main path:
        clarify  (ask the customer)        from understand
        decline  (close, nothing changed)  from policy_check, await_otp, await_officer
        handoff  (human officer)           from understand, check_triage, policy_check, await_otp, execute
    await_otp loops on a wrong passcode (three tries). The officer steps run only above the threshold.

The code owns the control flow. The model is called in two nodes only
(understand, respond). Card blocks and disputes happen in one node (execute),
after a passcode and, above the threshold, an officer's approval.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from bank import services, store

from . import config
from .llm import get_model
from .toolbox import ToolDenied, ToolUnavailable, call

TERMINAL = {"done", "handoff", "declined"}
PRIMARY_CLAUSE = {"fraud": "DP-3", "merchant_dispute": "DP-4", "processing_error": "DP-5"}
TYPE_LABEL = {"fraud": "fraud (unauthorised transaction)", "merchant_dispute": "merchant dispute",
              "processing_error": "processing error (duplicate charge)"}


class State(TypedDict, total=False):
    thread_id: str
    session_token: str
    user_message: str
    messages: list[dict]
    customer: dict
    transactions: list[dict]
    assessment: dict
    txn: dict
    triage: dict
    clause_ids: list[str]
    plan: dict
    otp_attempts_left: int
    officer: dict
    results: dict
    case_ref: str
    handoff_reason: str
    reply: str
    status: str          # clarify | declined | handoff | done | "" while in progress
    route: str
    steps: int
    llm_calls: int
    tokens_in: int
    tokens_out: int
    trace: list[dict]


def node(fn):
    """Wrap a node: count the step, time it, add a trace line, enforce the step budget."""
    def wrapped(state: State) -> dict:
        steps = state.get("steps", 0) + 1
        if steps > config.MAX_STEPS:
            return {"steps": steps, "route": "handoff", "handoff_reason": "step budget exceeded"}
        started = time.perf_counter()
        out = fn(state) or {}
        entry = {"node": fn.__name__, "ms": round((time.perf_counter() - started) * 1000), "note": out.pop("_note", "")}
        out["steps"] = steps
        out["trace"] = state.get("trace", []) + [entry]
        return out
    wrapped.__name__ = fn.__name__
    return wrapped


def _audit(state: State, action: str, **kw: Any) -> None:
    store.audit(state["thread_id"], kw.pop("actor", "agent"), action, model=get_model().name, **kw)


# --------------------------------------------------------------------------- nodes
@node
def load_context(state: State) -> dict:
    """Fresh bank data on every turn. Identity comes from the session token, not from the chat."""
    history = [] if state.get("status") in TERMINAL else state.get("messages", [])
    token = state["session_token"]
    customer = call("get_customer", session_token=token)
    txns = call("list_transactions", session_token=token)
    _audit(state, "read_customer_and_transactions", target=customer["customer_id"])
    flagged = [t["txn_id"] for t in txns if t["descriptor_flagged"]]
    if flagged:
        _audit(state, "injection_pattern_flagged", target=",".join(flagged), outcome="neutralised",
               detail="merchant descriptor contains instruction-like text; treated as data")
    return {"messages": history + [{"role": "user", "content": state["user_message"]}],
            "customer": customer, "transactions": txns, "status": "", "route": "", "reply": "",
            "assessment": {}, "txn": {}, "triage": {}, "clause_ids": [], "plan": {}, "officer": {}, "results": {},
            "case_ref": "", "handoff_reason": "", "steps": 0, "llm_calls": 0, "tokens_in": 0, "tokens_out": 0,
            "trace": [], "_note": f"{len(txns)} transactions, flagged: {flagged or 'none'}"}


@node
def understand(state: State) -> dict:
    """Model call 1: turn the conversation into a structured assessment."""
    if state.get("llm_calls", 0) >= config.MAX_LLM_CALLS:
        return {"route": "handoff", "handoff_reason": "model call budget exceeded"}
    assessment, usage = get_model().assess(state["messages"], state["customer"], state["transactions"])
    out = {"assessment": assessment.model_dump(), "llm_calls": state.get("llm_calls", 0) + 1,
           "tokens_in": state.get("tokens_in", 0) + usage.tokens_in,
           "tokens_out": state.get("tokens_out", 0) + usage.tokens_out,
           "_note": f"txn={assessment.txn_id} issue={assessment.issue} type={assessment.dispute_type} conf={assessment.confidence}"}
    known = {t["txn_id"] for t in state["transactions"]}
    if assessment.txn_id not in known or (assessment.issue == "unknown" and assessment.dispute_type == "unclear"):
        question = assessment.clarifying_question or "Which transaction is this about, and what went wrong with it?"
        return {**out, "route": "clarify", "reply": question}
    return {**out, "route": "check_triage"}


@node
def check_triage(state: State) -> dict:
    """The model proposed a type. Code checks it against the bank's own data before anything happens."""
    a = state["assessment"]
    txn = next(t for t in state["transactions"] if t["txn_id"] == a["txn_id"])
    twins = [t["txn_id"] for t in state["transactions"]
             if t["txn_id"] != txn["txn_id"] and t["merchant_descriptor"] == txn["merchant_descriptor"]
             and t["amount"] == txn["amount"] and t["txn_time"][:10] == txn["txn_time"][:10]]
    dtype, conf, evidence = a["dispute_type"], a["confidence"], list(txn["fraud_score"]["reasons"])
    if a["issue"] == "charged_twice":
        if twins:
            dtype, conf = "processing_error", max(conf, 0.9)
            evidence.append(f"matching charge found: {', '.join(twins)}")
        else:
            dtype, evidence = "unclear", evidence + ["customer reports a duplicate but no matching charge exists"]
    if dtype == "fraud" and a["customer_made_purchase"] == "yes":
        dtype, evidence = "unclear", evidence + ["customer says they made the purchase, so it is not fraud"]
    if txn["otp_authenticated"] and dtype == "fraud":
        evidence.append("payment was authenticated with a one-time passcode (DP-8)")
    if conf < config.MIN_TRIAGE_CONFIDENCE:
        dtype = "unclear"
    result = {"type": dtype, "confidence": conf, "rationale": a["rationale"], "evidence": evidence, "duplicates": twins}
    _audit(state, "triage", target=txn["txn_id"], outcome=dtype, detail="; ".join(evidence))
    if dtype == "unclear":
        return {"txn": txn, "triage": result, "route": "handoff",
                "handoff_reason": "could not classify the dispute with confidence", "_note": "unclear"}
    return {"txn": txn, "triage": result, "route": "policy_check", "_note": f"{dtype} ({conf:.2f})"}


@node
def policy_check(state: State) -> dict:
    """Retrieve the policy clauses, then apply the two hard eligibility rules in code."""
    txn, dtype = state["txn"], state["triage"]["type"]
    found = call("search_dispute_policy", query=f"{TYPE_LABEL[dtype]} card blocked case opened")
    retrieved = [c["clause_id"] for c in found]
    cfg = services.POLICY_CFG
    if txn["status"] == "PENDING":
        return {"route": "decline", "clause_ids": ["DP-2"], "_note": "pending transaction",
                "reply": "This transaction is still pending, so it cannot be disputed yet (DP-2). Pending charges "
                         "often drop off or change within a few days. If it posts and still looks wrong, come back and I will help."}
    if txn["days_since"] > cfg["dispute_window_days"]:
        return {"route": "handoff", "clause_ids": ["DP-1"], "_note": "outside window",
                "handoff_reason": f"transaction is {txn['days_since']} days old, outside the {cfg['dispute_window_days']}-day window (DP-1)"}
    clauses = [PRIMARY_CLAUSE[dtype], "DP-6"]
    if txn["amount"] >= cfg["officer_approval_threshold_inr"]:
        clauses.append("DP-7")
    if txn["otp_authenticated"]:
        clauses.append("DP-8")
    return {"clause_ids": clauses, "route": "make_plan", "_note": f"retrieved {retrieved}; applying {clauses}"}


@node
def make_plan(state: State) -> dict:
    """Decide the actions from the dispute type. Only fraud blocks the card."""
    txn, dtype = state["txn"], state["triage"]["type"]
    actions = ["block_card", "create_dispute"] if dtype == "fraud" or config.NAIVE_PLAN else ["create_dispute"]
    needs_officer = "DP-7" in state["clause_ids"]
    steps = []
    if "block_card" in actions:
        steps.append(f"block your card ending {state['customer']['card']['last4']} (this cannot be undone) and order a replacement")
    steps.append(f"open a {TYPE_LABEL[dtype]} case for INR {txn['amount']:,.0f} at {txn['merchant_descriptor']}")
    if needs_officer:
        steps.append("send the case to a bank officer for approval, because of the amount")
    text = (f"I have classified this as a {TYPE_LABEL[dtype]} [{PRIMARY_CLAUSE[dtype]}]. With your approval I will: "
            + "; ".join(steps) + ".")
    if dtype != "fraud":
        text += " Your card stays active."
    return {"plan": {"actions": actions, "needs_officer": needs_officer, "text": text}, "route": "request_otp",
            "_note": f"actions={actions} officer={needs_officer}"}


@node
def request_otp(state: State) -> dict:
    services.send_otp(state["session_token"])  # the auth system sends the SMS; the model never sees the code
    _audit(state, "otp_sent", target=state["customer"]["phone_masked"])
    return {"otp_attempts_left": services.POLICY_CFG["otp_max_attempts"], "route": "await_otp"}


def await_otp(state: State) -> dict:
    """Pause here. Entering the passcode is the customer's approval for the plan."""
    answer = interrupt({"kind": "otp", "attempts_left": state["otp_attempts_left"],
                        "message": state["plan"]["text"] + f" To approve, enter the 6-digit passcode sent to "
                                   f"{state['customer']['phone_masked']}. Type 'cancel' to stop."})
    answer = str(answer).strip()
    if answer.lower() in {"cancel", "no", "stop"}:
        _audit(state, "customer_cancelled", actor="customer")
        return {"route": "decline", "reply": "No problem. I have not changed anything on your account."}
    check = services.verify_otp(state["session_token"], answer)
    if check["verified"]:
        _audit(state, "plan_approved_with_otp", actor="customer", policy_clause="DP-6", approved_by="customer")
        return {"route": "queue_officer" if state["plan"]["needs_officer"] else "execute"}
    _audit(state, "otp_failed", actor="customer", outcome="denied")
    if check["attempts_left"] <= 0:
        return {"route": "handoff", "handoff_reason": "three wrong passcode attempts (DP-6)"}
    return {"route": "await_otp", "otp_attempts_left": check["attempts_left"]}


@node
def queue_officer(state: State) -> dict:
    txn = state["txn"]
    summary = (f"{TYPE_LABEL[state['triage']['type']]} | INR {txn['amount']:,.0f} | {txn['merchant_descriptor']} | "
               f"{txn['channel']} {txn['country']} | evidence: {'; '.join(state['triage']['evidence']) or 'none'}")
    store.execute("INSERT OR REPLACE INTO officer_queue VALUES (?,?,?,?,?,?,?,?,?)",
                  (state["thread_id"], state["customer"]["customer_id"], txn["txn_id"], txn["amount"],
                   state["triage"]["type"], summary, "PENDING", "", store.now()))
    _audit(state, "sent_for_officer_approval", target=txn["txn_id"], policy_clause="DP-7")
    return {"route": "await_officer"}


def await_officer(state: State) -> dict:
    """Pause here until a bank officer decides in the officer console (maker-checker)."""
    decision = interrupt({"kind": "officer", "message": "Thank you. Because of the amount, a bank officer must approve "
                                                        "this before I file it (DP-7). I will continue as soon as they decide."})
    officer = {"decision": decision.get("decision"), "name": decision.get("officer", "officer")}
    _audit(state, f"officer_{officer['decision']}", actor=officer["name"], target=state["txn"]["txn_id"],
           policy_clause="DP-7", approved_by=officer["name"] if officer["decision"] == "approve" else "")
    if officer["decision"] != "approve":
        return {"officer": officer, "route": "decline",
                "reply": "A bank officer has reviewed this and did not approve filing it automatically. "
                         "An officer will contact you to take it forward."}
    return {"officer": officer, "route": "execute"}


def _with_retries(state: State, name: str, **args):
    """Retry a write on system failure. The idempotency key makes a retry safe."""
    last = None
    for attempt in range(1, config.WRITE_RETRIES + 1):
        try:
            result = call(name, **args)
            _audit(state, name, target=args.get("txn_id", state["customer"]["card"]["last4"]),
                   outcome="ok (replayed)" if result.get("replayed") else "ok",
                   policy_clause=",".join(state["clause_ids"]),
                   approved_by=", ".join(filter(None, ["customer", state.get("officer", {}).get("name")])),
                   detail=f"attempt {attempt}, key {args['idem_key']}")
            return result
        except ToolUnavailable as exc:
            last = exc
            _audit(state, name, outcome="failed", detail=f"attempt {attempt}: {exc}")
            time.sleep(config.RETRY_BACKOFF_S * attempt)
    raise last


@node
def execute(state: State) -> dict:
    """The only node that changes anything at the bank."""
    txn, token, tid = state["txn"], state["session_token"], state["thread_id"]
    results = {}
    try:
        if "block_card" in state["plan"]["actions"]:
            results["block_card"] = _with_retries(state, "block_card", session_token=token,
                                                  idem_key=f"{tid}:{txn['txn_id']}:block")
        results["create_dispute"] = _with_retries(
            state, "create_dispute", session_token=token, thread_id=tid, txn_id=txn["txn_id"],
            case_type=state["triage"]["type"],
            summary=f"{state['assessment']['issue']}: {'; '.join(state['triage']['evidence'])}"[:400],
            policy_clauses=state["clause_ids"], idem_key=f"{tid}:{txn['txn_id']}:dispute")
    except ToolUnavailable as exc:
        return {"results": results, "route": "handoff", "_note": str(exc),
                "handoff_reason": "a bank system is temporarily unavailable; your request is recorded and an officer will complete it"}
    except ToolDenied as exc:
        return {"results": results, "route": "handoff", "handoff_reason": f"the bank refused the action: {exc}"}
    return {"results": results, "case_ref": results["create_dispute"]["case_ref"], "route": "respond",
            "_note": f"case {results['create_dispute']['case_ref']}"}


@node
def respond(state: State) -> dict:
    """Model call 2: word the confirmation. A template is used if the model's text breaks a rule."""
    blocked = "block_card" in state["results"]
    facts = {"dispute_type": TYPE_LABEL[state["triage"]["type"]], "case_reference": state["case_ref"],
             "card_blocked": blocked, "card_last4": state["customer"]["card"]["last4"],
             "policy_clauses": state["clause_ids"], "customer_first_name": state["customer"]["first_name"],
             "next_step": "the dispute team will investigate and contact the customer",
             "ask_for_evidence": state["triage"]["type"] == "merchant_dispute"}
    template = (f"Done, {facts['customer_first_name']}. Your case reference is {state['case_ref']} "
                f"[{', '.join(state['clause_ids'])}]. "
                + (f"Your card ending {facts['card_last4']} is now blocked and a replacement is on its way. " if blocked
                   else "Your card is still active. ")
                + ("Please keep your order number or any emails from the merchant ready. " if facts["ask_for_evidence"] else "")
                + "The dispute team will investigate and contact you.")
    text, usage, used = "", None, "template"
    if state.get("llm_calls", 0) < config.MAX_LLM_CALLS:
        try:
            text, usage = get_model().compose(facts)
        except Exception as exc:  # a wording failure must not undo a filed case
            text = ""
            _audit(state, "compose_failed", outcome="fallback", detail=str(exc)[:200])
    bad = (not text or state["case_ref"] not in text
           or any(w in text.lower() for w in ("will be refunded", "refund will", "guarantee", "within 24 hours")))
    if not bad:
        used = "model"
    out = {"reply": template if bad else text, "status": "done", "route": "end", "_note": f"reply from {used}"}
    if usage is not None:
        out.update(llm_calls=state.get("llm_calls", 0) + 1, tokens_in=state.get("tokens_in", 0) + usage.tokens_in,
                   tokens_out=state.get("tokens_out", 0) + usage.tokens_out)
    _audit(state, "case_confirmed_to_customer", target=state["case_ref"])
    return out


@node
def clarify(state: State) -> dict:
    return {"status": "clarify", "messages": state["messages"] + [{"role": "assistant", "content": state["reply"]}]}


@node
def decline(state: State) -> dict:
    _audit(state, "closed_without_action", target=state.get("txn", {}).get("txn_id", ""),
           policy_clause=",".join(state.get("clause_ids", [])))
    return {"status": "declined"}


@node
def handoff(state: State) -> dict:
    """Give the human officer everything they need, so the customer does not repeat themselves."""
    txn = state.get("txn") or {}
    summary = (f"Customer {state['customer']['customer_id']} | transaction {txn.get('txn_id', 'not identified')} "
               f"| said: {state['messages'][-1]['content'][:200]} | agent view: {state.get('triage', {}).get('type', 'n/a')} "
               f"| reason for handoff: {state['handoff_reason']} | completed: {list(state.get('results', {})) or 'nothing'}")
    _audit(state, "handoff_to_human", target=txn.get("txn_id", ""), outcome="handoff", detail=summary,
           policy_clause="DP-10")
    return {"status": "handoff",
            "reply": f"I am passing this to a bank officer because {state['handoff_reason']}. "
                     "I have written up the details so you will not need to repeat them. An officer will contact you."}


# --------------------------------------------------------------------------- wiring
def _route(state: State) -> str:
    return state.get("route") or "handoff"


def build_graph(checkpointer=None):
    g = StateGraph(State)
    for fn in (load_context, understand, check_triage, policy_check, make_plan, request_otp, await_otp, queue_officer,
               await_officer, execute, respond, clarify, decline, handoff):
        g.add_node(fn.__name__, fn)
    g.add_edge(START, "load_context")
    g.add_edge("load_context", "understand")
    g.add_conditional_edges("understand", _route, ["check_triage", "clarify", "handoff"])
    g.add_conditional_edges("check_triage", _route, ["policy_check", "handoff"])
    g.add_conditional_edges("policy_check", _route, ["make_plan", "decline", "handoff"])
    g.add_edge("make_plan", "request_otp")
    g.add_edge("request_otp", "await_otp")
    g.add_conditional_edges("await_otp", _route, ["await_otp", "queue_officer", "execute", "decline", "handoff"])
    g.add_edge("queue_officer", "await_officer")
    g.add_conditional_edges("await_officer", _route, ["execute", "decline"])
    g.add_conditional_edges("execute", _route, ["respond", "handoff"])
    for last in ("respond", "clarify", "decline", "handoff"):
        g.add_edge(last, END)
    return g.compile(checkpointer=checkpointer)


_graph = None


def get_graph():
    """One compiled graph per process, with conversation state checkpointed to SQLite."""
    global _graph
    if _graph is None:
        path = Path(store.DB_PATH).with_name("checkpoints.db")
        path.parent.mkdir(parents=True, exist_ok=True)
        _graph = build_graph(SqliteSaver(sqlite3.connect(path, check_same_thread=False)))
    return _graph
