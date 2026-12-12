"""MCP server exposing the six bank tools.

Run it on its own to inspect the tools:   uv run python -m mcp_server.server
The agent talks to it over stdio when TOOL_TRANSPORT=mcp.
"""
from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from bank import store
from bank_tools import tools

mcp = FastMCP("nilgiri-bank-disputes")


@mcp.tool()
def get_customer(session_token: str) -> dict:
    """Return the logged-in customer's masked profile and card status."""
    return tools.get_customer(session_token)


@mcp.tool()
def list_transactions(session_token: str, limit: int = 20) -> list[dict]:
    """Return the logged-in customer's recent card transactions (masked, with fraud score)."""
    return tools.list_transactions(session_token, limit)


@mcp.tool()
def search_dispute_policy(query: str) -> list[dict]:
    """Search the card dispute policy and return the best matching clauses."""
    return tools.search_dispute_policy(query)


@mcp.tool()
def get_dispute_status(session_token: str, case_ref: str) -> dict:
    """Return the status of one of the logged-in customer's dispute cases."""
    return tools.get_dispute_status(session_token, case_ref)


@mcp.tool()
def block_card(session_token: str, idem_key: str) -> dict:
    """Block the logged-in customer's card. Irreversible. Needs a verified one-time passcode."""
    return tools.block_card(session_token, idem_key)


@mcp.tool()
def create_dispute(session_token: str, thread_id: str, txn_id: str, case_type: str, summary: str,
                   policy_clauses: list[str], idem_key: str) -> dict:
    """Open a dispute case. Needs a verified one-time passcode, and officer approval above the threshold."""
    return tools.create_dispute(session_token, thread_id, txn_id, case_type, summary, policy_clauses, idem_key)


if __name__ == "__main__":
    store.seed()
    mcp.run()
