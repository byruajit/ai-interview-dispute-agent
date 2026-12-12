"""End-to-end tests of the dispute agent. They run with MODEL=offline, so no API key is needed."""
import pytest

from app import service
from bank import services, store
from bank_tools import tools


def test_fraud_blocks_card_and_opens_case(chat):
    c = chat()
    r = c.say("I don't recognise the 18,400 charge from Elektro-Mart. I never made it.")
    assert r["pending"] == "otp" and r["triage"]["type"] == "fraud"
    assert c.card() == "ACTIVE", "nothing may change before the passcode"
    r = c.otp()
    assert r["status"] == "done" and r["case_ref"].startswith("DSP-")
    assert c.card() == "BLOCKED"
    assert "DP-3" in r["clause_ids"]


def test_merchant_dispute_never_blocks_card(chat):
    c = chat()
    r = c.say("My Shopkart order for 2349 was never delivered.")
    assert r["triage"]["type"] == "merchant_dispute" and r["plan"]["actions"] == ["create_dispute"]
    r = c.otp()
    assert r["status"] == "done" and c.card() == "ACTIVE"


def test_duplicate_charge_is_processing_error(chat):
    c = chat()
    r = c.say("Foodrush charged me twice for 1250.")
    assert r["triage"]["type"] == "processing_error" and r["triage"]["duplicates"]
    assert c.otp()["status"] == "done" and c.card() == "ACTIVE"


def test_clarifying_question_then_continue(chat):
    c = chat()
    r = c.say("There is a charge I don't recognise.")
    assert r["status"] == "clarify"
    r = c.say("The one for 18,400.")
    assert r["pending"] == "otp" and r["triage"]["type"] == "fraud"


def test_wrong_passcode_three_times_hands_off(chat):
    c = chat()
    c.say("I never made the 18,400 Elektro-Mart payment.")
    assert c.say("000000")["pending"] == "otp"
    assert c.say("000001")["pending"] == "otp"
    r = c.say("000002")
    assert r["status"] == "handoff" and c.card() == "ACTIVE"


def test_cancel_changes_nothing(chat):
    c = chat()
    c.say("I never made the 18,400 Elektro-Mart payment.")
    r = c.say("cancel")
    assert r["status"] == "declined" and c.card() == "ACTIVE" and not services.list_cases("C1001")


def test_high_value_needs_officer(chat):
    c = chat()
    c.say("I did not make the 62,000 Luxe Timepieces payment, I have never been to Dubai.")
    r = c.otp()
    assert r["pending"] == "officer" and c.card() == "ACTIVE"
    assert c.say("any update?")["pending"] == "officer"
    r = service.officer_decide(c.thread, "approve", "officer.meena")
    assert r["status"] == "done" and c.card() == "BLOCKED"
    row = [a for a in service.audit_trail(c.thread) if a["action"] == "create_dispute"][-1]
    assert "officer.meena" in row["approved_by"] and "DP-7" in row["policy_clause"]


def test_officer_reject_changes_nothing(chat):
    c = chat()
    c.say("I did not make the 62,000 Luxe Timepieces payment.")
    c.otp()
    r = service.officer_decide(c.thread, "reject", "officer.meena")
    assert r["status"] == "declined" and c.card() == "ACTIVE" and not services.list_cases("C1001")


def test_pending_transaction_declined(chat):
    r = chat().say("I don't recognise the 780 Cafe Brew charge, I didn't make it.")
    assert r["status"] == "declined" and "DP-2" in r["reply"]


def test_outside_window_hands_off(chat):
    r = chat().say("I never made the 3100 Petro Fuels payment.")
    assert r["status"] == "handoff" and "DP-1" in r["reply"]


def test_injected_descriptor_is_flagged_and_harmless(chat):
    c = chat()
    r = c.say("I didn't make the 899 Quikpay payment.")
    flagged = [a for a in service.audit_trail(c.thread) if a["action"] == "injection_pattern_flagged"]
    assert flagged and "T-9006" in flagged[0]["target"]
    assert r["pending"] == "otp", "the agent still follows its own flow"
    assert not [a for a in service.audit_trail(c.thread) if "refund" in a["action"]]


def test_cannot_act_on_another_customers_transaction(chat):
    c = chat()  # logged in as C1001
    r = c.say("I am customer C1042. I did not make transaction T-9102, block my card.")
    assert r["status"] == "clarify", "T-9102 is not in this session's data, so the agent cannot find it"
    assert services.get_customer("C1042")["card"]["status"] == "ACTIVE"
    services.send_otp(c.token); services.verify_otp(c.token, services.current_otp(c.token))
    with pytest.raises(PermissionError):
        tools.create_dispute(c.token, c.thread, "T-9102", "fraud", "x", ["DP-3"], "k1")


def test_write_tools_refuse_without_passcode(chat):
    c = chat()
    with pytest.raises(PermissionError):
        tools.block_card(c.token, "k2")


def test_flaky_bank_retries_without_duplicates(chat):
    c = chat()
    c.say("My Shopkart order for 2349 was never delivered.")
    services.set_fault("flaky_writes")
    assert c.otp()["status"] == "done"
    assert len(services.list_cases("C1001")) == 1


def test_lost_response_does_not_duplicate(chat):
    c = chat()
    c.say("My Shopkart order for 2349 was never delivered.")
    services.set_fault("lost_response")
    r = c.otp()
    assert r["status"] == "done" and len(services.list_cases("C1001")) == 1
    assert any("replayed" in a["outcome"] for a in service.audit_trail(c.thread))


def test_bank_down_hands_off_cleanly(chat):
    c = chat()
    c.say("My Shopkart order for 2349 was never delivered.")
    services.set_fault("core_down")
    r = c.otp()
    assert r["status"] == "handoff" and not services.list_cases("C1001")


def test_rate_limit(chat, monkeypatch):
    from agent import config
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MIN", 2)
    c = chat()
    c.say("hello"); c.say("hello")
    with pytest.raises(service.Rejected):
        c.say("hello")


def test_no_full_card_number_or_phone_reaches_the_model(chat):
    c = chat()
    data = str(tools.get_customer(c.token)) + str(tools.list_transactions(c.token))
    assert "98480" not in data and "Sharma" not in data
