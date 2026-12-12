"""Demo: a failing tool, an agent with no budget, and the bill.

Run:  uv run python demos/runaway_loop.py

Part 1 uses a SCRIPTED stand-in model that always answers "retry" when a tool
reports an error, which is what an eager model with "resolve the issue fully"
in its prompt tends to do. It is a simulation of the failure mode, run against
the real naive agent loop and the real failing bank service. No API key needed.

Part 2 runs the production agent against the same outage.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["BANK_DB"] = str(Path(tempfile.mkdtemp()) / "bank.db")
os.environ["MODEL"] = "offline"

from langchain_core.language_models.chat_models import BaseChatModel  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.outputs import ChatGeneration, ChatResult  # noqa: E402
from langgraph.errors import GraphRecursionError  # noqa: E402

from app import service  # noqa: E402
from bank import services, store  # noqa: E402
from naive.agent import run_naive  # noqa: E402

TOKENS_PER_CALL = 900  # assumed prompt size for the illustration; a real loop grows every turn


class RetryForeverModel(BaseChatModel):
    """Scripted: calls create_dispute again every time."""
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-retry"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        msg = AIMessage(content="", tool_calls=[{"name": "create_dispute", "id": f"call_{self.calls}",
                                                 "args": {"customer_id": "C1001", "txn_id": "T-9002", "reason": "not delivered"}}])
        return ChatResult(generations=[ChatGeneration(message=msg)])


def main() -> None:
    store.seed(reset=True)
    services.set_fault("core_down")
    print("Bank case system is DOWN (fault: core_down)\n")

    print("Part 1: v0 naive agent, no step budget (scripted model, limit raised to 200 steps)")
    model = RetryForeverModel()
    try:
        run_naive("C1001", "thr_demo_v0", [{"role": "user", "content": "My Shopkart order never arrived."}],
                  model=model, recursion_limit=200)
    except GraphRecursionError:
        pass
    print(f"  model calls made before the framework's own limit stopped it: {model.calls}")
    print(f"  at an assumed {TOKENS_PER_CALL} tokens per call that is at least {model.calls * TOKENS_PER_CALL:,} input tokens")
    print("  cases opened: 0. The customer got nothing.\n")

    print("Part 2: v1 production agent, same outage")
    s = service.login("C1001")
    service.handle_message(s["session_token"], s["thread_id"], "My Shopkart order for 2349 was never delivered.")
    r = service.handle_message(s["session_token"], s["thread_id"], services.current_otp(s["session_token"]))
    attempts = [a for a in service.audit_trail(s["thread_id"]) if a["action"] == "create_dispute"]
    print(f"  write attempts: {len(attempts)} (limit {os.getenv('WRITE_RETRIES', '3')}), then it stopped")
    print(f"  graph steps: {r['usage']['steps']}, model calls: {r['usage']['llm_calls']}")
    print(f"  outcome: {r['status']}")
    print(f"  said to customer: {r['reply']}")


if __name__ == "__main__":
    main()
