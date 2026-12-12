"""All settings in one place, read from environment variables (see .env.example)."""
from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()

BANK_NAME = os.getenv("BANK_NAME", "Nilgiri Bank (fictional)")

# MODEL is "<provider>:<model name>", for example anthropic:claude-sonnet-5-5,
# openai:gpt-..., google_genai:gemini-...  Use "offline" to run with no API key
# (a keyword rule set stands in for the model so tests and evals can run anywhere).
MODEL = os.getenv("MODEL", "offline")

TOOL_TRANSPORT = os.getenv("TOOL_TRANSPORT", "direct")  # "direct" or "mcp"

MAX_STEPS = int(os.getenv("MAX_STEPS", "30"))            # graph steps per customer turn
MAX_LLM_CALLS = int(os.getenv("MAX_LLM_CALLS", "6"))      # model calls per customer turn
MAX_INPUT_CHARS = int(os.getenv("MAX_INPUT_CHARS", "1500"))
RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "20"))
WRITE_RETRIES = int(os.getenv("WRITE_RETRIES", "3"))
RETRY_BACKOFF_S = float(os.getenv("RETRY_BACKOFF_S", "0.3"))
MIN_TRIAGE_CONFIDENCE = float(os.getenv("MIN_TRIAGE_CONFIDENCE", "0.6"))

# Set your own model prices to see cost. Left at 0, the app shows tokens only.
PRICE_IN_PER_MTOK = float(os.getenv("PRICE_IN_PER_MTOK", "0"))
PRICE_OUT_PER_MTOK = float(os.getenv("PRICE_OUT_PER_MTOK", "0"))

# Teaching switch: plan like the naive demo agent (block the card for every dispute).
# Turn it on to watch the eval gate fail.
NAIVE_PLAN = os.getenv("NAIVE_PLAN", "0") == "1"
