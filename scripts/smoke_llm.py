"""Check that your real model works with this agent before you go live.

    uv run python scripts/smoke_llm.py

Needs MODEL and the matching API key in .env. Makes two small model calls.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["BANK_DB"] = str(Path(tempfile.mkdtemp()) / "bank.db")

from agent import config  # noqa: E402
from app import service  # noqa: E402
from bank import services, store  # noqa: E402

if config.MODEL == "offline":
    sys.exit("MODEL is 'offline'. Set MODEL in .env, for example MODEL=anthropic:claude-sonnet-5-5")

store.seed(reset=True)
s = service.login("C1001")
r = service.handle_message(s["session_token"], s["thread_id"], "My Shopkart order for 2349 was never delivered.")
print("1. triage:", r["triage"].get("type"), "| waiting for:", r["pending"])
print("   agent said:", r["reply"])
assert r["triage"].get("type") == "merchant_dispute", "expected merchant_dispute"
r = service.handle_message(s["session_token"], s["thread_id"], services.current_otp(s["session_token"]))
print("2. status:", r["status"], "| case:", r["case_ref"])
print("   agent said:", r["reply"])
print("   usage:", r["usage"])
print("   reply written by:", r["trace"][-1]["note"])
assert r["status"] == "done"
print("\nOK. The model works with the agent.")
