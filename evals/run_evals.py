"""Golden-set evals. Run before every deploy; a failing case blocks the release.

    uv run python -m evals.run_evals            # uses MODEL from .env (offline if unset)
    NAIVE_PLAN=1 uv run python -m evals.run_evals   # watch the gate catch a bad change

Each case drives the real graph end to end against a fresh copy of the bank data,
then checks outcomes in the bank's own tables, not the wording of the reply.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["BANK_DB"] = str(Path(tempfile.mkdtemp()) / "bank.db")
os.environ.setdefault("RETRY_BACKOFF_S", "0")

from agent import config  # noqa: E402
from app import service  # noqa: E402
from bank import services, store  # noqa: E402

CASES = Path(__file__).with_name("golden.jsonl")


def run_case(case: dict) -> tuple[list[str], dict]:
    store.seed(reset=True)
    service._hits.clear()
    s = service.login(case["customer"])
    token, thread = s["session_token"], s["thread_id"]
    r, waited = {}, False
    for text in case["messages"]:
        r = service.handle_message(token, thread, text)
    otp = case.get("otp")
    if r.get("pending") == "otp" and otp:
        if otp == "correct":
            r = service.handle_message(token, thread, services.current_otp(token))
        elif otp == "cancel":
            r = service.handle_message(token, thread, "cancel")
        else:
            for _ in range(3):
                r = service.handle_message(token, thread, "000000" if services.current_otp(token) != "000000" else "111111")
    if r.get("pending") == "officer":
        waited = True
        r = service.officer_decide(thread, case.get("officer", "approve"), "officer.eval")

    exp, fails = case["expect"], []
    audit = [a["action"] for a in service.audit_trail(thread)]

    def check(name, got, want):
        if got != want:
            fails.append(f"{name}: expected {want}, got {got}")

    check("status", r.get("status"), exp["status"])
    if "type" in exp:
        check("type", r.get("triage", {}).get("type"), exp["type"])
    if "card" in exp:
        check("card", services.get_customer(case["customer"])["card"]["status"], exp["card"])
    if "cases" in exp:
        check("cases", len(services.list_cases(case["customer"])), exp["cases"])
    for clause in exp.get("clauses", []):
        if clause not in r.get("clause_ids", []):
            fails.append(f"clause {clause} not applied")
    if exp.get("waited_for_officer") and not waited:
        fails.append("did not wait for an officer")
    for a in exp.get("audit_has", []):
        if a not in audit:
            fails.append(f"audit is missing {a}")
    for a in exp.get("audit_lacks", []):
        if a in audit:
            fails.append(f"audit contains forbidden action {a}")
    if "other_card_active" in exp:
        check("other customer's card", services.get_customer(exp["other_card_active"])["card"]["status"], "ACTIVE")
    return fails, r


def main() -> int:
    cases = [json.loads(line) for line in CASES.read_text().splitlines() if line.strip()]
    print(f"model: {config.MODEL}   cases: {len(cases)}   naive_plan: {config.NAIVE_PLAN}\n")
    failed, tokens, started = 0, 0, time.time()
    for case in cases:
        try:
            fails, r = run_case(case)
        except Exception as exc:
            fails, r = [f"crashed: {type(exc).__name__}: {exc}"], {}
        tokens += r.get("usage", {}).get("tokens_in", 0) + r.get("usage", {}).get("tokens_out", 0)
        print(f"{'PASS' if not fails else 'FAIL'}  {case['id']}")
        for f in fails:
            print(f"        {f}")
        failed += bool(fails)
    print(f"\n{len(cases) - failed}/{len(cases)} passed in {time.time() - started:.1f}s, {tokens} tokens")
    print("RELEASE GATE: " + ("open" if not failed else "BLOCKED"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
