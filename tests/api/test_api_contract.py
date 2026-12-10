"""API contract and response-shape tests."""

from __future__ import annotations

import uuid

import pytest

from tests import support as s


def new_session_id():
    return "S-" + uuid.uuid4().hex[:10]


def start(client, session_id, **cfg_kwargs):
    s.assert_ack(client.post(s.session_start(1, session_id=session_id, cfg=s.config(**cfg_kwargs))))


def test_health(client):
    response = client.get("/health")
    assert response.status == 200
    assert response.body == {"status": "ok"}
    assert "application/json" in response.content_type


def test_unknown_routes_do_not_crash(client):
    assert client.get("/decide").status in {404, 405}
    assert client.request("POST", "/health").status in {404, 405}
    assert client.get("/health").status == 200


@pytest.mark.parametrize(
    "event_type",
    [
        "LOGIN",
        "SIM_SWAP",
        "DEVICE_CHANGE",
        "PASSWORD_RESET",
        "BENEFICIARY_ADD",
        "ANALYST_VERDICT",
        "RULES_UPDATE",
        "SESSION_END",
    ],
)
def test_non_money_events_are_exact_ack(client, event_type):
    sid = new_session_id()
    start(client, sid)
    if event_type == "LOGIN":
        event = s.login(2, session_id=sid)
    elif event_type == "SIM_SWAP":
        event = s.sim_swap(2, session_id=sid)
    elif event_type == "DEVICE_CHANGE":
        event = s.envelope(
            2,
            "DEVICE_CHANGE",
            session_id=sid,
            minute=2,
            customer=s.customer(),
            old_device_id="D-1",
            new_device_id="D-2",
        )
    elif event_type == "PASSWORD_RESET":
        event = s.envelope(
            2,
            "PASSWORD_RESET",
            session_id=sid,
            minute=2,
            customer=s.customer(),
            device_id="D-1",
            method="SMS_OTP",
        )
    elif event_type == "BENEFICIARY_ADD":
        event = s.envelope(
            2,
            "BENEFICIARY_ADD",
            session_id=sid,
            minute=2,
            customer=s.customer(),
            beneficiary={"account_id": "X-1", "bank": "B", "name": "P"},
        )
    elif event_type == "ANALYST_VERDICT":
        event = s.analyst_verdict(2, 1, "LEGIT", session_id=sid)
    elif event_type == "RULES_UPDATE":
        event = s.rules_update(2, s.ruleset(), session_id=sid)
    else:
        event = s.session_end(2, session_id=sid)
    s.assert_ack(client.post(event))


@pytest.mark.parametrize(
    "event_type,fields,balance",
    [
        ("SALARY_CREDIT", {"source": "Employer"}, 120000),
        ("REMITTANCE_IN", {"source_country": "UAE"}, 120000),
    ],
)
def test_money_in_is_credited_and_approved(client, event_type, fields, balance):
    sid = new_session_id()
    start(client, sid, accounts=[s.account(balance=100000)])
    event = s.money_event(2, event_type, 20000, session_id=sid, **fields)
    response = client.post(event)
    assert response.status == 200
    body = response.body
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["balance_after"] == balance
    assert body.get("facts") in ({}, None)


@pytest.mark.parametrize(
    "event_type,fields",
    [
        ("TRANSFER", {"rail": "NPSB", "device_id": "D-1", "geo": "Dhaka", "counterparty": {"account_id": "X-1", "bank": "B", "name": "P", "first_seen": None}}),
        ("MFS_CASHOUT", {"agent_id": "AG-1", "geo": "Dhaka"}),
        ("CARD_TXN", {"card_id": "C-1", "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"}, "entry_mode": "ONLINE"}),
        ("BILL_PAY", {"biller_category": "ELECTRICITY"}),
    ],
)
def test_money_out_approve_shape(client, event_type, fields):
    sid = new_session_id()
    start(client, sid, accounts=[s.account(balance=100000)])
    event = s.money_event(2, event_type, 1000, session_id=sid, **fields)
    response = client.post(event)
    assert response.status == 200
    body = response.body
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["balance_after"] == 99000
    assert isinstance(body["facts"], dict)
    assert isinstance(body["explanation"], str) and body["explanation"]
    assert all(not key.startswith("event.") for key in body["facts"])


def test_non_money_response_has_no_balance_after(client):
    sid = new_session_id()
    start(client, sid)
    response = client.post(s.login(2, session_id=sid))
    assert response.status == 200
    assert "balance_after" not in response.body or response.body["balance_after"] is None


def test_insufficient_funds_shape(client):
    sid = new_session_id()
    start(client, sid, accounts=[s.account(balance=500)])
    event = s.money_event(
        2,
        "BILL_PAY",
        1000,
        session_id=sid,
        biller_category="GAS",
    )
    body = client.post(event).body
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["balance_after"] == 500
    assert body.get("facts") in ({}, None)
