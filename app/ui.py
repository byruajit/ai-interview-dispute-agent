"""Web UI for the webinar: customer chat, officer console, audit trail, trace, bank data.

Run:  uv run streamlit run app/ui.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from agent import config  # noqa: E402
from app import service  # noqa: E402
from bank import services, store  # noqa: E402

st.set_page_config(page_title=f"{config.BANK_NAME} - Dispute desk", page_icon=":bank:", layout="wide")
service.startup()
ss = st.session_state

CUSTOMERS = {c["customer_id"]: f"{c['name']} ({c['customer_id']})" for c in store.query("SELECT * FROM customers")}


def start_session(customer_id: str) -> None:
    ss.customer_id = customer_id
    ss.update(service.login(customer_id))
    ss.chat = [{"role": "assistant", "content": f"Hello, this is the {config.BANK_NAME} dispute desk. "
                                                 "Tell me which card transaction looks wrong."}]
    ss.naive_chat = []
    ss.last = {}


if "customer_id" not in ss:
    start_session("C1001")

# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.header(config.BANK_NAME)
    st.caption("Teaching demo. Synthetic data. Not a real bank.")
    picked = st.selectbox("Logged in as", list(CUSTOMERS), format_func=CUSTOMERS.get,
                          index=list(CUSTOMERS).index(ss.customer_id))
    if picked != ss.customer_id:
        start_session(picked)
        st.rerun()
    agent_version = st.radio("Agent", ["v1 production agent", "v0 naive demo agent"],
                             help="v0 has no guardrails. Use it to show what breaks.")
    st.write(f"Model: `{config.MODEL}`  \nTools via: `{config.TOOL_TRANSPORT}`")

    st.subheader("SMS simulator")
    code = services.current_otp(ss.session_token)
    st.code(code or "no passcode sent yet")
    for n in store.query("SELECT body FROM notifications WHERE customer_id=? ORDER BY id DESC LIMIT 3", (ss.customer_id,)):
        st.caption(n["body"])

    st.subheader("Break the bank")
    fault = st.selectbox("Fault injection", services.FAULTS, index=services.FAULTS.index(store.get_setting("fault", "none")),
                         help="core_down: writes fail. flaky_writes: first two attempts time out. "
                              "lost_response: the write commits but the reply is lost.")
    if fault != store.get_setting("fault", "none"):
        services.set_fault(fault)
    c1, c2 = st.columns(2)
    if c1.button("New chat"):
        start_session(ss.customer_id)
        st.rerun()
    if c2.button("Reset data"):
        store.seed(reset=True)
        start_session(ss.customer_id)
        st.rerun()

chat_tab, officer_tab, audit_tab, trace_tab, data_tab = st.tabs(
    ["Customer chat", "Officer console", "Audit trail", "Trace and cost", "Bank data"])

# ------------------------------------------------------------------ customer chat
with chat_tab:
    naive = agent_version.startswith("v0")
    history = ss.naive_chat if naive else ss.chat
    if naive:
        st.warning("v0 naive agent: no triage, no approval, identity taken from the chat, raw data in the prompt.")
    for m in history:
        with st.chat_message(m["role"]):
            st.write(m["content"])
            if m.get("tools"):
                st.caption("Tool calls: " + " -> ".join(m["tools"]))
    if text := st.chat_input("Type as the customer"):
        history.append({"role": "user", "content": text})
        try:
            if naive:
                from naive.agent import run_naive
                reply, tool_log = run_naive(ss.customer_id, ss.thread_id, [m for m in history if m["role"] in ("user", "assistant")])
                history.append({"role": "assistant", "content": reply, "tools": tool_log})
            else:
                with st.spinner("Working"):
                    ss.last = service.handle_message(ss.session_token, ss.thread_id, text)
                history.append({"role": "assistant", "content": ss.last["reply"]})
        except service.Rejected as exc:
            history.append({"role": "assistant", "content": str(exc)})
        except Exception as exc:  # show the failure on screen instead of a stack trace mid-demo
            history.append({"role": "assistant", "content": f"Something went wrong: {exc}"})
        st.rerun()

# ------------------------------------------------------------------ officer console
with officer_tab:
    st.caption("Maker-checker: disputes at or above the threshold wait here for a bank officer (DP-7).")
    officer = st.text_input("Officer id", "officer.meena")
    queue = service.officer_queue()
    if not queue:
        st.info("No cases are waiting.")
    for row in queue:
        with st.container(border=True):
            st.write(f"**{row['status']}** | {row['customer_id']} | {row['txn_id']} | INR {row['amount']:,.0f} | {row['case_type']}")
            st.caption(row["summary"])
            if row["status"] == "PENDING":
                a, b, _ = st.columns([1, 1, 6])
                for col, decision in ((a, "approve"), (b, "reject")):
                    if col.button(decision.capitalize(), key=f"{decision}-{row['thread_id']}"):
                        result = service.officer_decide(row["thread_id"], decision, officer)
                        if row["thread_id"] == ss.thread_id:
                            ss.last = result
                            ss.chat.append({"role": "assistant", "content": result["reply"]})
                        st.rerun()
            else:
                st.caption(f"Decided by {row['decided_by']}")

# ------------------------------------------------------------------ audit trail
with audit_tab:
    only_this = st.toggle("This conversation only", True)
    rows = service.audit_trail(ss.thread_id if only_this else None)
    if rows:
        st.dataframe(pd.DataFrame(rows)[["ts", "actor", "action", "target", "outcome", "policy_clause", "approved_by",
                                         "model", "detail", "thread_id"]], width="stretch", hide_index=True)
    else:
        st.info("Nothing recorded yet.")

# ------------------------------------------------------------------ trace and cost
with trace_tab:
    last = ss.get("last") or {}
    if not last:
        st.info("Send a message to the v1 agent to see its trace.")
    else:
        u = last["usage"]
        a, b, c, d = st.columns(4)
        a.metric("Graph steps", u["steps"], help=f"budget {config.MAX_STEPS}")
        b.metric("Model calls", u["llm_calls"], help=f"budget {config.MAX_LLM_CALLS}")
        c.metric("Tokens in / out", f"{u['tokens_in']} / {u['tokens_out']}")
        d.metric("Cost", f"{u['cost']:.4f}" if (config.PRICE_IN_PER_MTOK or config.PRICE_OUT_PER_MTOK) else "set prices",
                 help="Set PRICE_IN_PER_MTOK and PRICE_OUT_PER_MTOK for your model to see cost.")
        if last.get("triage"):
            st.write("**Triage**", last["triage"])
        if last.get("trace"):
            st.dataframe(pd.DataFrame(last["trace"]), width="stretch", hide_index=True)

# ------------------------------------------------------------------ bank data
with data_tab:
    cust = services.get_customer(ss.customer_id)
    st.write(f"Card ending **{cust['card']['last4']}**: **{cust['card']['status']}**")
    st.caption("Raw rows as the bank stores them. The v1 agent only ever sees a masked, truncated view.")
    st.dataframe(pd.DataFrame(services.list_transactions(ss.customer_id)), width="stretch", hide_index=True)
    st.write("**Cases**")
    cases = services.list_cases(ss.customer_id)
    st.dataframe(pd.DataFrame(cases), width="stretch", hide_index=True) if cases else st.caption("No cases yet.")
