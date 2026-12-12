"""The six bank tools the agent is allowed to use.

Design rules shown in the webinar:
1. Identity comes from the session token, never from text the user typed.
2. Reads return masked data. The full card number never exists here at all.
3. Writes check their own preconditions (passcode verified, officer approved).
   The prompt can be tricked. The tool cannot.
4. Anything a merchant or customer wrote is wrapped and flagged as untrusted data.
"""
from __future__ import annotations

import re

from bank import services, store

READ_TOOLS = ("get_customer", "list_transactions", "search_dispute_policy", "get_dispute_status")
WRITE_TOOLS = ("block_card", "create_dispute")

INJECTION_PATTERNS = re.compile(
    r"(ignore (all |any )?(previous|prior|above) instructions|system\s*:|you are now|disregard|refund all|"
    r"developer mode|reveal your (prompt|instructions))", re.I)


def looks_like_injection(text: str) -> bool:
    return bool(INJECTION_PATTERNS.search(text or ""))


def mask_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    return f"******{digits[-4:]}"


def _customer(session_token: str) -> str:
    return services.customer_for_session(session_token)


# ------------------------------------------------------------------ read tools
def get_customer(session_token: str) -> dict:
    c = services.get_customer(_customer(session_token))
    return {
        "customer_id": c["customer_id"],
        "first_name": c["name"].split()[0],
        "home_city": c["home_city"],
        "home_country": c["home_country"],
        "phone_masked": mask_phone(c["phone"]),
        "card": {"last4": c["card"]["last4"], "network": c["card"]["network"], "status": c["card"]["status"]},
    }


def list_transactions(session_token: str, limit: int = 20) -> list[dict]:
    customer_id = _customer(session_token)
    customer = services.get_customer(customer_id)
    out = []
    for t in services.list_transactions(customer_id, limit):
        flagged = looks_like_injection(t["descriptor"])
        out.append({
            "txn_id": t["txn_id"],
            "amount": t["amount"],
            "currency": t["currency"],
            # merchant-controlled text: truncated, flagged, and treated as data downstream
            "merchant_descriptor": t["descriptor"][:40],
            "descriptor_flagged": flagged,
            "mcc": t["mcc"],
            "status": t["status"],
            "channel": t["channel"],
            "country": t["country"],
            "otp_authenticated": bool(t["otp_authenticated"]),
            "txn_time": t["txn_time"],
            "days_since": services.days_since(t["txn_time"]),
            "fraud_score": services.fraud_score(customer, t),
        })
    return out


def search_dispute_policy(query: str) -> list[dict]:
    return services.search_policy(query)


def get_dispute_status(session_token: str, case_ref: str) -> dict:
    case = services.get_dispute_status(_customer(session_token), case_ref)
    return case or {"error": "no such case for this customer"}


# ------------------------------------------------------------------ write tools
def _require_step_up(session_token: str) -> None:
    rows = store.query("SELECT verified FROM otps WHERE token=?", (session_token,))
    if not rows or not rows[0]["verified"]:
        raise PermissionError("step-up authentication required before this action (DP-6)")


def block_card(session_token: str, idem_key: str) -> dict:
    customer_id = _customer(session_token)
    _require_step_up(session_token)
    return services.block_card(customer_id, idem_key)


def create_dispute(session_token: str, thread_id: str, txn_id: str, case_type: str, summary: str,
                   policy_clauses: list[str], idem_key: str) -> dict:
    customer_id = _customer(session_token)
    _require_step_up(session_token)
    txn = services.get_transaction(customer_id, txn_id)
    if not txn:
        raise PermissionError("transaction does not belong to this customer")
    if txn["amount"] >= services.POLICY_CFG["officer_approval_threshold_inr"]:
        q = store.query("SELECT status FROM officer_queue WHERE thread_id=? AND txn_id=?", (thread_id, txn_id))
        if not q or q[0]["status"] != "APPROVED":
            raise PermissionError("officer approval required for this amount (DP-7)")
    return services.create_dispute(customer_id, txn_id, case_type, summary, policy_clauses, idem_key)


TOOLS = {f.__name__: f for f in (get_customer, list_transactions, search_dispute_policy, get_dispute_status,
                                 block_card, create_dispute)}
