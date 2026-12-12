"""How the agent reaches the bank tools: in-process, or through the MCP server over stdio."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from pathlib import Path

from bank.services import BankSystemError
from bank_tools import tools

from . import config


ROOT = Path(__file__).resolve().parent.parent


class ToolDenied(Exception):
    """The tool refused: not authorised, or a precondition is missing."""


class ToolUnavailable(Exception):
    """A bank system failed or timed out. Safe to retry with the same idempotency key."""


class _McpClient:
    """Keeps one MCP stdio session open on a background event loop so sync code can call it."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._session = None
        self._error: Exception | None = None
        threading.Thread(target=self._run, daemon=True).start()
        if not self._ready.wait(timeout=30) or self._error:
            raise RuntimeError(f"could not start MCP server: {self._error}")

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._serve())

    async def _serve(self) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        try:
            # pass our environment through: by default the MCP client forwards only a small safe subset
            params = StdioServerParameters(command=sys.executable, args=["-m", "mcp_server.server"],
                                           env=dict(os.environ), cwd=str(ROOT))
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                self._session = session
                self._stop = asyncio.Event()
                self._ready.set()
                await self._stop.wait()
        except Exception as exc:  # surfaced to the caller in __init__
            self._error = exc
            self._ready.set()

    def call(self, name: str, args: dict):
        fut = asyncio.run_coroutine_threadsafe(self._session.call_tool(name, args), self._loop)
        result = fut.result(timeout=30)
        text = result.content[0].text if result.content else ""
        if result.isError:
            raise RuntimeError(text)
        data = result.structuredContent
        if data is None:
            return json.loads(text) if text else None
        return data["result"] if set(data) == {"result"} else data


_client: _McpClient | None = None
_DENIED_WORDS = ("required", "does not belong", "invalid or expired", "not authorised")


def call(name: str, **args):
    """Call one bank tool by name. Raises ToolDenied or ToolUnavailable."""
    global _client
    if name not in tools.TOOLS:
        raise ToolDenied(f"unknown tool {name}")
    try:
        if config.TOOL_TRANSPORT == "mcp":
            _client = _client or _McpClient()
            return _client.call(name, args)
        return tools.TOOLS[name](**args)
    except PermissionError as exc:
        raise ToolDenied(str(exc)) from exc
    except BankSystemError as exc:
        raise ToolUnavailable(str(exc)) from exc
    except RuntimeError as exc:  # error text relayed by the MCP server
        if any(w in str(exc) for w in _DENIED_WORDS):
            raise ToolDenied(str(exc)) from exc
        raise ToolUnavailable(str(exc)) from exc
