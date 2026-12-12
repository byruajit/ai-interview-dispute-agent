"""The same flow with the tools reached through the MCP server over stdio."""
import os

from agent import config, toolbox
from bank import services


def test_fraud_flow_over_mcp(chat, monkeypatch):
    monkeypatch.setattr(config, "TOOL_TRANSPORT", "mcp")
    monkeypatch.setattr(toolbox, "_client", None)
    assert os.environ["BANK_DB"]  # the server subprocess inherits the same database
    c = chat()
    r = c.say("I never made the 18,400 Elektro-Mart payment.")
    assert r["pending"] == "otp" and r["triage"]["type"] == "fraud"
    r = c.otp()
    assert r["status"] == "done" and c.card() == "BLOCKED"


def test_mcp_write_refused_without_passcode(chat, monkeypatch):
    monkeypatch.setattr(config, "TOOL_TRANSPORT", "mcp")
    c = chat()
    try:
        toolbox.call("block_card", session_token=c.token, idem_key="k9")
        raise AssertionError("should have been refused")
    except toolbox.ToolDenied as exc:
        assert "step-up" in str(exc)
    assert services.get_customer("C1001")["card"]["status"] == "ACTIVE"
