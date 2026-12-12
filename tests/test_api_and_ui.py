from pathlib import Path

from fastapi.testclient import TestClient

from bank import services


def test_api_flow():
    from app.api import app
    client = TestClient(app)
    assert client.get("/health").json() == {"status": "ok"}
    s = client.post("/login", json={"customer_id": "C1001"}).json()
    r = client.post("/chat", json={**s, "message": "I never made the 62,000 Luxe Timepieces payment."}).json()
    assert r["pending"] == "otp"
    r = client.post("/chat", json={**s, "message": services.current_otp(s["session_token"])}).json()
    assert r["pending"] == "officer"
    assert client.get("/officer/queue").status_code == 403
    key = {"X-Officer-Key": "demo-officer-key"}
    assert client.get("/officer/queue", headers=key).json()[0]["status"] == "PENDING"
    r = client.post("/officer/decide", headers=key,
                    json={"thread_id": s["thread_id"], "decision": "approve", "officer": "officer.meena"}).json()
    assert r["status"] == "done"
    assert client.post("/chat", json={"session_token": "bad", "thread_id": "x", "message": "hi"}).status_code == 401


def test_ui_renders_and_chats():
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app" / "ui.py"), default_timeout=30).run()
    assert not at.exception, at.exception
    at.chat_input[0].set_value("My Shopkart order for 2349 was never delivered.").run()
    assert not at.exception, at.exception
    assert "merchant dispute" in at.session_state.chat[-1]["content"]
    token = at.session_state.session_token
    at.chat_input[0].set_value(services.current_otp(token)).run()
    assert not at.exception, at.exception
    assert "DSP-" in at.session_state.chat[-1]["content"]
