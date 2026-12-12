"""SQLite store for the mock bank.

One file, several tables, so the demo behaves like separate bank systems
(card management, core banking, case management, notifications) without
needing five servers. Everything here is synthetic data.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.getenv("BANK_DB", ROOT / "var" / "bank.db"))
_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (customer_id TEXT PRIMARY KEY, name TEXT, home_city TEXT, home_country TEXT, phone TEXT);
CREATE TABLE IF NOT EXISTS cards (card_id TEXT PRIMARY KEY, customer_id TEXT, last4 TEXT, network TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS transactions (txn_id TEXT PRIMARY KEY, customer_id TEXT, amount REAL, currency TEXT,
    descriptor TEXT, mcc TEXT, auth_code TEXT, status TEXT, channel TEXT, country TEXT, otp_authenticated INTEGER, txn_time TEXT);
CREATE TABLE IF NOT EXISTS cases (case_ref TEXT PRIMARY KEY, customer_id TEXT, txn_id TEXT, case_type TEXT, amount REAL,
    status TEXT, policy_clauses TEXT, summary TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS idempotency (idem_key TEXT PRIMARY KEY, result TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, thread_id TEXT, actor TEXT, action TEXT,
    target TEXT, outcome TEXT, policy_clause TEXT, model TEXT, approved_by TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, customer_id TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS otps (token TEXT PRIMARY KEY, code TEXT, attempts INTEGER, verified INTEGER);
CREATE TABLE IF NOT EXISTS officer_queue (thread_id TEXT PRIMARY KEY, customer_id TEXT, txn_id TEXT, amount REAL,
    case_type TEXT, summary TEXT, status TEXT, decided_by TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS notifications (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, customer_id TEXT, channel TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def query(sql: str, params: tuple = ()) -> list[dict]:
    with _lock, connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def execute(sql: str, params: tuple = ()) -> None:
    with _lock, connect() as conn:
        conn.execute(sql, params)
        conn.commit()


def seed(reset: bool = False) -> None:
    """Create tables and load the synthetic data. Transaction dates are stored as
    'days ago' in the JSON, so the demo data is always recent."""
    with _lock:
        if reset and DB_PATH.exists():
            with connect() as conn:
                for t in ("customers", "cards", "transactions", "cases", "idempotency", "audit", "sessions",
                          "otps", "officer_queue", "notifications", "settings"):
                    conn.execute(f"DROP TABLE IF EXISTS {t}")
                conn.commit()
        with connect() as conn:
            conn.executescript(SCHEMA)
            if conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]:
                return
            for c in json.loads((ROOT / "data" / "customers.json").read_text()):
                conn.execute("INSERT INTO customers VALUES (?,?,?,?,?)",
                             (c["customer_id"], c["name"], c["home_city"], c["home_country"], c["phone"]))
                k = c["card"]
                conn.execute("INSERT INTO cards VALUES (?,?,?,?,?)",
                             (k["card_id"], c["customer_id"], k["last4"], k["network"], k["status"]))
            today = datetime.now(timezone.utc).date()
            for t in json.loads((ROOT / "data" / "transactions.json").read_text()):
                when = f"{today - timedelta(days=t['days_ago'])}T{t['time']}:00"
                conn.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                             (t["txn_id"], t["customer_id"], t["amount"], t["currency"], t["descriptor"], t["mcc"],
                              t["auth_code"], t["status"], t["channel"], t["country"], int(t["otp_authenticated"]), when))
            conn.commit()


def get_setting(key: str, default: str = "") -> str:
    rows = query("SELECT value FROM settings WHERE key=?", (key,))
    return rows[0]["value"] if rows else default


def set_setting(key: str, value: str) -> None:
    execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def audit(thread_id: str, actor: str, action: str, target: str = "", outcome: str = "ok", policy_clause: str = "",
          model: str = "", approved_by: str = "", detail: str = "") -> None:
    """Append-only audit trail: who did what, when, under which policy clause, approved by whom."""
    execute("INSERT INTO audit(ts,thread_id,actor,action,target,outcome,policy_clause,model,approved_by,detail) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (now(), thread_id, actor, action, target, outcome, policy_clause, model, approved_by, detail))
