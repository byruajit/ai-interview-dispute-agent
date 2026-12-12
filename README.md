# Card dispute agent: from demo to production

Companion code for the webinar **"Crack Your Next AI Interview: Design, Build and Deploy a Production AI Agent Live"**.

Interview prompt this repo answers: *"Design an AI agent that handles card transaction disputes for a retail bank."*

Nilgiri Bank is fictional. All customers, cards and transactions are synthetic. The dispute policy in
`data/policy/` is a teaching simplification and its figures are not the Reserve Bank of India's.

## What it does

A customer says a card charge looks wrong. The agent:

1. takes the customer's identity from the logged-in session
2. pulls recent transactions (masked) and finds the one in question
3. classifies the case: fraud, merchant dispute or processing error
4. looks up the policy and applies the clauses
5. proposes an action: only fraud blocks the card
6. waits for a one-time passcode from the customer
7. waits for a bank officer if the amount is 25,000 rupees or more
8. files the case, writes the audit trail, returns a case reference
9. hands over to a human with a written summary when it is unsure or a system is down

## Quick start (no API key needed)

```
uv sync
uv run pytest                          # 23 tests
uv run python -m evals.run_evals       # 17 golden cases, the release gate
uv run streamlit run app/ui.py         # the app, at http://localhost:8501
```

Without `uv`: `python -m venv .venv`, activate it, `pip install -r requirements.txt`, then run the same
commands without the `uv run` prefix.

With `MODEL=offline` (the default) a small set of keyword rules stands in for the model, so everything
runs anywhere. It is only good enough to exercise the graph. For the real thing:

```
copy .env.example .env                 # then set MODEL and your API key in .env
uv run python scripts/smoke_llm.py     # two small model calls to confirm it works
```

## The eight interview steps, and where each lives in the code

| Step | Question the interviewer asks | Where to look |
|---|---|---|
| 1. Requirements | What is in scope, what must never happen? | this README, `evals/golden.jsonl` |
| 2. Architecture | Who controls the flow, the model or your code? | `agent/graph.py` (explicit state machine) |
| 3. Tools and data | How does the agent reach bank systems? | `bank_tools/tools.py`, `mcp_server/server.py` |
| 4. Memory | How does it remember across turns and pauses? | SQLite checkpointer in `agent/graph.py` |
| 5. Safety | PII, prompt injection, wrong user, risky actions? | `bank_tools/tools.py`, `await_otp`, `await_officer` |
| 6. Evals | How do you know it works before you ship? | `evals/run_evals.py` |
| 7. Cost and scale | What stops a runaway bill? | budgets in `agent/config.py`, `demos/runaway_loop.py` |
| 8. Failure handling | What if a downstream system fails mid-write? | `_with_retries`, idempotency in `bank/services.py` |

## Design choices worth defending

- **One agent, a fixed graph.** The model is called in two nodes only: `understand` (structured
  assessment) and `respond` (wording). Everything that changes an account is ordinary code.
- **The model proposes, code verifies.** `check_triage` checks the model's classification against bank
  data. A "charged twice" claim needs a matching second charge. A fraud claim cannot stand if the
  customer says they made the purchase.
- **Authorization lives in the tool.** Tools take a session token, never a customer id. Write tools
  check for a verified passcode and, above the threshold, an officer's approval. A tricked prompt
  still cannot make them run.
- **Merchant text is data.** Descriptors are truncated, scanned and flagged, and passed in a data
  block the model is told not to obey. Even if that failed, the flow is fixed and writes are gated.
- **Idempotent writes.** Each write carries a key built from conversation and transaction. A retry
  after a timeout or a lost response returns the first result, so there is never a second case.
- **Evals check outcomes, not wording.** Each case asserts on card status, case count, clauses and
  the audit trail.

## Layout

```
agent/        graph.py (the state machine), llm.py (two model calls), toolbox.py, config.py
bank/         mock bank: store.py (SQLite), services.py (cards, cases, OTP, fraud score, faults)
bank_tools/   the six tools with their own permission checks
mcp_server/   the same six tools served over MCP
app/          service.py (gateway), ui.py (Streamlit), api.py (FastAPI)
naive/        v0: the unguarded demo agent, for showing what breaks
evals/        golden.jsonl and the runner
demos/        DEMO_SCRIPT.md and runaway_loop.py
tests/        end-to-end tests, including MCP transport, API and UI
data/         synthetic customers and transactions, the policy document
```

## Run options

- `TOOL_TRANSPORT=mcp` makes the agent call its tools through `mcp_server/server.py` over stdio.
- `uv run uvicorn app.api:app` serves the HTTP API (docs at `/docs`).
- `NAIVE_PLAN=1 uv run python -m evals.run_evals` shows the release gate blocking a bad change.
- In the UI sidebar, "Break the bank" injects faults into the bank's write path.

## Deploy

`render.yaml` describes one web service on Render running the Streamlit app. The free plan has no
persistent disk, so data resets when the service restarts, which suits a demo.

## What has and has not been tested

Tested: 23 tests on Linux (22 of them also on Windows), including the MCP path, the API and the UI. The 17 eval cases
pass with the offline rules and with `anthropic:claude-sonnet-5-5` (12 December 2026). The app is
deployed on Render from this repo.

Not tested: other model providers, LangSmith tracing, and running with `TOOL_TRANSPORT=mcp` on Render.
The v0 agent's behaviour depends on the model and can differ from run to run.
