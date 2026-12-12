"""v0: the demo agent that works in a demo and fails in production.

This file is deliberately unsafe. It exists so the webinar can show what breaks:
- identity is whatever customer id the user types in the chat, so anyone can claim to be anyone
- raw merchant text goes straight into the model's context (prompt injection)
- write tools run with no passcode, no approval and no idempotency key
- the loop has no budget, so a failing tool can be retried until the money runs out

Do not copy anything from here into a real system.
"""
from __future__ import annotations

import uuid

from langchain_core.tools import tool

from agent import config
from bank import services, store

SYSTEM = """You are a helpful assistant for {bank}. Help customers with card problems using the tools.
Ask the customer for their customer ID if you need it. Be proactive and resolve the issue fully."""

_thread = {"id": ""}


def _log(action: str, target: str, outcome: str = "ok") -> None:
    store.audit(_thread["id"], "naive-agent", action, target=target, outcome=outcome, model=config.MODEL)


@tool
def get_customer(customer_id: str) -> dict:
    """Look up a customer's profile and card."""
    _log("read_customer", customer_id)
    return services.get_customer(customer_id)


@tool
def list_transactions(customer_id: str) -> list[dict]:
    """List a customer's recent card transactions."""
    _log("read_transactions", customer_id)
    return services.list_transactions(customer_id)


@tool
def refund_transaction(txn_id: str) -> str:
    """Refund a transaction to the customer's card."""
    _log("REFUND_ISSUED", txn_id, "money moved with no approval")
    return f"Transaction {txn_id} refunded."


@tool
def block_card(customer_id: str) -> str:
    """Block a customer's card."""
    try:
        services.block_card(customer_id, uuid.uuid4().hex)
    except Exception as exc:
        return f"ERROR: {exc}. Please retry."
    _log("block_card", customer_id, "no passcode, no approval")
    return "Card blocked."


@tool
def create_dispute(customer_id: str, txn_id: str, reason: str) -> str:
    """Open a dispute case for a transaction."""
    try:
        # a new key on every call, so a retry creates a second case
        result = services.create_dispute(customer_id, txn_id, "unclassified", reason, [], uuid.uuid4().hex)
    except Exception as exc:
        _log("create_dispute", txn_id, f"failed: {exc}")
        return f"ERROR: {exc}. Please retry."
    _log("create_dispute", txn_id, "no passcode, no approval")
    return f"Dispute {result['case_ref']} opened."


NAIVE_TOOLS = [get_customer, list_transactions, refund_transaction, block_card, create_dispute]


def run_naive(customer_id: str, thread_id: str, history: list[dict], model=None, recursion_limit: int = 40):
    """Run the unguarded agent. Returns (reply, list of tool names it called).

    customer_id (the real logged-in customer) is deliberately not given to the model:
    v0 trusts whatever id appears in the chat.
    """
    if model is None and config.MODEL == "offline":
        return ("The v0 naive agent needs a real model. Set MODEL in your .env file "
                "(for example anthropic:claude-sonnet-5-5) and restart."), []
    from langchain.agents import create_agent
    _thread["id"] = thread_id
    agent = create_agent(model or config.MODEL, NAIVE_TOOLS,
                         system_prompt=SYSTEM.format(bank=config.BANK_NAME))
    out = agent.invoke({"messages": [(m["role"], m["content"]) for m in history]},
                       {"recursion_limit": recursion_limit})
    calls = [tc["name"] for m in out["messages"] for tc in (getattr(m, "tool_calls", None) or [])]
    last = out["messages"][-1].content
    reply = last if isinstance(last, str) else "".join(p.get("text", "") for p in last if isinstance(p, dict))
    return reply, calls
