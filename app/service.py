"""The gateway in front of the agent: session check, rate limit, input cap, then run or resume the graph.

Both the web UI and the HTTP API call these functions, so there is one code path to test.
"""
from __future__ import annotations

import time
import uuid
from collections import defaultdict, deque

from langgraph.types import Command

from agent import config
from agent.graph import get_graph
from bank import services, store

_hits: dict[str, deque] = defaultdict(deque)


class Rejected(Exception):
    """The gateway refused the request before it reached the agent."""


def startup() -> None:
    store.seed()


def login(customer_id: str) -> dict:
    """Demo login. In a real bank this is the mobile app's authenticated session."""
    token = services.create_session(customer_id)
    return {"session_token": token, "thread_id": "thr_" + uuid.uuid4().hex[:10]}


def _gate(session_token: str, text: str) -> str:
    services.customer_for_session(session_token)  # raises PermissionError if invalid
    window = _hits[session_token]
    now = time.time()
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= config.RATE_LIMIT_PER_MIN:
        raise Rejected("Too many messages. Please wait a minute and try again.")
    window.append(now)
    text = (text or "").strip()
    if not text:
        raise Rejected("Please type a message.")
    return text[: config.MAX_INPUT_CHARS]


def _cfg(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": config.MAX_STEPS + 10}


def pending(thread_id: str) -> dict | None:
    """The interrupt this conversation is paused on, if any."""
    snap = get_graph().get_state(_cfg(thread_id))
    for task in snap.tasks:
        if task.interrupts:
            return task.interrupts[0].value
    return None


def _result(thread_id: str, out: dict) -> dict:
    wait = pending(thread_id)
    cost = (out.get("tokens_in", 0) * config.PRICE_IN_PER_MTOK + out.get("tokens_out", 0) * config.PRICE_OUT_PER_MTOK) / 1e6
    return {
        "reply": wait["message"] if wait else out.get("reply", ""),
        "pending": wait["kind"] if wait else None,
        "status": "waiting" if wait else out.get("status", ""),
        "case_ref": out.get("case_ref", ""),
        "triage": out.get("triage", {}),
        "plan": out.get("plan", {}),
        "clause_ids": out.get("clause_ids", []),
        "trace": out.get("trace", []),
        "usage": {"steps": out.get("steps", 0), "llm_calls": out.get("llm_calls", 0),
                  "tokens_in": out.get("tokens_in", 0), "tokens_out": out.get("tokens_out", 0), "cost": round(cost, 6)},
    }


def handle_message(session_token: str, thread_id: str, text: str) -> dict:
    """One customer message in, one reply out."""
    text = _gate(session_token, text)
    graph, cfg = get_graph(), _cfg(thread_id)
    wait = pending(thread_id)
    if wait and wait["kind"] == "officer":
        return {**_result(thread_id, graph.get_state(cfg).values),
                "reply": "Your request is with a bank officer for approval. I will continue as soon as they decide."}
    if wait and wait["kind"] == "otp":
        out = graph.invoke(Command(resume=text), cfg)
    else:
        out = graph.invoke({"session_token": session_token, "thread_id": thread_id, "user_message": text}, cfg)
    return _result(thread_id, out)


def officer_queue() -> list[dict]:
    return store.query("SELECT * FROM officer_queue ORDER BY created_at DESC")


def officer_decide(thread_id: str, decision: str, officer: str) -> dict:
    """The checker's decision. Recorded first, then the paused conversation resumes."""
    assert decision in ("approve", "reject")
    wait = pending(thread_id)
    if not wait or wait["kind"] != "officer":
        raise Rejected("This case is not waiting for an officer.")
    store.execute("UPDATE officer_queue SET status=?, decided_by=? WHERE thread_id=?",
                  ("APPROVED" if decision == "approve" else "REJECTED", officer, thread_id))
    out = get_graph().invoke(Command(resume={"decision": decision, "officer": officer}), _cfg(thread_id))
    return _result(thread_id, out)


def audit_trail(thread_id: str | None = None) -> list[dict]:
    if thread_id:
        return store.query("SELECT * FROM audit WHERE thread_id=? ORDER BY id", (thread_id,))
    return store.query("SELECT * FROM audit ORDER BY id DESC LIMIT 200")
