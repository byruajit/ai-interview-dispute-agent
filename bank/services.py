"""Mock bank services behind the tool layer.

Each section stands in for a separate bank system. Fault injection lets you
break the write path on purpose during the webinar.
"""
from __future__ import annotations

import json
import random
import secrets
from datetime import datetime, timezone
from pathlib import Path

from . import store

ROOT = Path(__file__).resolve().parent.parent
POLICY_CFG = json.loads((ROOT / "data" / "policy" / "policy_config.json").read_text())


class BankSystemError(Exception):
    """A downstream bank system failed or timed out."""


# ---------------------------------------------------------------- fault injection
FAULTS = ("none", "core_down", "flaky_writes", "lost_response")


def set_fault(mode: str) -> None:
    assert mode in FAULTS, f"unknown fault {mode}"
    store.set_setting("fault", mode)
    store.set_setting("fault_count", "0")


def _maybe_fail_before_write() -> None:
    mode = store.get_setting("fault", "none")
    if mode == "core_down":
        raise BankSystemError("case management system unavailable (503)")
    if mode == "flaky_writes":
        n = int(store.get_setting("fault_count", "0"))
        store.set_setting("fault_count", str(n + 1))
        if n < 2:
            raise BankSystemError("case management system timed out")


def _maybe_lose_response() -> None:
    """The write happened, but the caller never hears back. Only idempotency saves you here."""
    if store.get_setting("fault", "none") == "lost_response":
        n = int(store.get_setting("fault_count", "0"))
        store.set_setting("fault_count", str(n + 1))
        if n < 1:
            raise BankSystemError("connection reset after the write was committed")


# ---------------------------------------------------------------- auth / sessions / OTP
def create_session(customer_id: str) -> str:
    if not store.query("SELECT 1 FROM customers WHERE customer_id=?", (customer_id,)):
        raise ValueError("unknown customer")
    token = "sess_" + secrets.token_hex(8)
    store.execute("INSERT INTO sessions VALUES (?,?,?)", (token, customer_id, store.now()))
    return token


def customer_for_session(token: str) -> str:
    rows = store.query("SELECT customer_id FROM sessions WHERE token=?", (token,))
    if not rows:
        raise PermissionError("invalid or expired session")
    return rows[0]["customer_id"]


def send_otp(token: str) -> str:
    """Issue a one-time passcode. Returned to the caller only so the demo UI can show an 'SMS simulator'."""
    customer_for_session(token)
    code = f"{random.randint(0, 999999):06d}"
    store.execute("INSERT INTO otps VALUES (?,?,0,0) ON CONFLICT(token) DO UPDATE SET code=excluded.code, attempts=0, verified=0",
                  (token, code))
    return code


def verify_otp(token: str, code: str) -> dict:
    rows = store.query("SELECT * FROM otps WHERE token=?", (token,))
    if not rows:
        return {"verified": False, "attempts_left": 0}
    row = rows[0]
    limit = POLICY_CFG["otp_max_attempts"]
    if row["attempts"] >= limit:
        return {"verified": False, "attempts_left": 0}
    ok = secrets.compare_digest(str(code).strip(), row["code"])
    store.execute("UPDATE otps SET attempts=attempts+1, verified=? WHERE token=?", (int(ok), token))
    return {"verified": ok, "attempts_left": max(0, limit - row["attempts"] - 1)}


def current_otp(token: str) -> str:
    rows = store.query("SELECT code FROM otps WHERE token=?", (token,))
    return rows[0]["code"] if rows else ""


# ---------------------------------------------------------------- core banking (reads)
def get_customer(customer_id: str) -> dict:
    c = store.query("SELECT * FROM customers WHERE customer_id=?", (customer_id,))[0]
    card = store.query("SELECT * FROM cards WHERE customer_id=?", (customer_id,))[0]
    return {**c, "card": card}


def list_transactions(customer_id: str, limit: int = 20) -> list[dict]:
    return store.query("SELECT * FROM transactions WHERE customer_id=? ORDER BY txn_time DESC LIMIT ?", (customer_id, limit))


def get_transaction(customer_id: str, txn_id: str) -> dict | None:
    rows = store.query("SELECT * FROM transactions WHERE customer_id=? AND txn_id=?", (customer_id, txn_id))
    return rows[0] if rows else None


def days_since(txn_time: str) -> int:
    return (datetime.now(timezone.utc).date() - datetime.fromisoformat(txn_time).date()).days


# ---------------------------------------------------------------- fraud scoring
def fraud_score(customer: dict, txn: dict) -> dict:
    """A transparent rules score, 0 to 100. A real bank would call a model here."""
    score, reasons = 5, []
    if txn["country"] != customer["home_country"]:
        score += 45
        reasons.append(f"merchant country {txn['country']} differs from home country {customer['home_country']}")
    if not txn["otp_authenticated"] and txn["channel"] == "ONLINE":
        score += 25
        reasons.append("online payment without one-time passcode")
    if int(txn["txn_time"][11:13]) < 5:
        score += 10
        reasons.append("made between midnight and 5 am")
    if txn["amount"] >= 15000:
        score += 10
        reasons.append("high amount")
    return {"score": min(score, 100), "reasons": reasons}


# ---------------------------------------------------------------- card management + case management (writes)
def _idempotent(idem_key: str, write):
    """Run a write at most once per key. A retry with the same key returns the first result."""
    done = store.query("SELECT result FROM idempotency WHERE idem_key=?", (idem_key,))
    if done:
        return {**json.loads(done[0]["result"]), "replayed": True}
    _maybe_fail_before_write()
    result = write()
    store.execute("INSERT INTO idempotency VALUES (?,?,?)", (idem_key, json.dumps(result), store.now()))
    _maybe_lose_response()
    return {**result, "replayed": False}


def block_card(customer_id: str, idem_key: str) -> dict:
    def write():
        card = store.query("SELECT * FROM cards WHERE customer_id=?", (customer_id,))[0]
        store.execute("UPDATE cards SET status='BLOCKED' WHERE card_id=?", (card["card_id"],))
        notify(customer_id, "SMS", f"Your card ending {card['last4']} has been blocked. A replacement card will be sent.")
        return {"card_last4": card["last4"], "status": "BLOCKED", "replacement": "ordered"}
    return _idempotent(idem_key, write)


def create_dispute(customer_id: str, txn_id: str, case_type: str, summary: str, policy_clauses: list[str], idem_key: str) -> dict:
    txn = get_transaction(customer_id, txn_id)
    if not txn:
        raise PermissionError("transaction does not belong to this customer")

    def write():
        ref = "DSP-" + secrets.token_hex(3).upper()
        store.execute("INSERT INTO cases VALUES (?,?,?,?,?,?,?,?,?)",
                      (ref, customer_id, txn_id, case_type, txn["amount"], "OPEN", ",".join(policy_clauses), summary, store.now()))
        notify(customer_id, "SMS", f"Dispute {ref} has been opened for the transaction of INR {txn['amount']:.0f}.")
        return {"case_ref": ref, "status": "OPEN", "case_type": case_type}
    return _idempotent(idem_key, write)


def get_dispute_status(customer_id: str, case_ref: str) -> dict | None:
    rows = store.query("SELECT case_ref, txn_id, case_type, status, created_at FROM cases WHERE customer_id=? AND case_ref=?",
                       (customer_id, case_ref))
    return rows[0] if rows else None


def list_cases(customer_id: str | None = None) -> list[dict]:
    if customer_id:
        return store.query("SELECT * FROM cases WHERE customer_id=? ORDER BY created_at DESC", (customer_id,))
    return store.query("SELECT * FROM cases ORDER BY created_at DESC")


# ---------------------------------------------------------------- notifications
def notify(customer_id: str, channel: str, body: str) -> None:
    store.execute("INSERT INTO notifications(ts,customer_id,channel,body) VALUES (?,?,?,?)", (store.now(), customer_id, channel, body))


# ---------------------------------------------------------------- policy search
def _clauses() -> list[dict]:
    text = (ROOT / "data" / "policy" / "dispute_policy.md").read_text()
    out = []
    for block in text.split("\n## ")[1:]:
        head, _, body = block.partition("\n")
        clause_id, _, title = head.partition(" ")
        out.append({"clause_id": clause_id, "title": title.strip(), "text": body.strip()})
    return out


def search_policy(query: str, k: int = 3) -> list[dict]:
    """Keyword-overlap retrieval over ten clauses. Deterministic and needs no API key.
    At real scale you would swap this for hybrid search over a vector index."""
    words = {w.strip(".,()").lower() for w in query.split() if len(w) > 3}
    scored = []
    for c in _clauses():
        hay = (c["title"] + " " + c["text"]).lower()
        score = sum(hay.count(w) for w in words) + 3 * sum(w in c["title"].lower() for w in words)
        scored.append((score, c))
    scored.sort(key=lambda s: -s[0])
    return [c for s, c in scored[:k] if s > 0]


def get_clause(clause_id: str) -> dict | None:
    return next((c for c in _clauses() if c["clause_id"] == clause_id), None)
