"""Decision-pipeline, ledger, hold, freeze and verdict behaviour."""

from __future__ import annotations

import uuid

import pytest

from tests import support as s


def new_session_id():
    return "S-" + uuid.uuid4().hex[:10]


HOLD_RULE = s.rule(
    "R-HOLD",
    "If the amount is 100 or more, hold it as an account takeover, and keep checking the rest.",
    priority=10,
)
FREEZE_RULE = s.rule(
    "R-FREEZE",
    "If the amount is 50000 or more, decline it as an account takeover, freeze the account, and don't check any further rules.",
    priority=10,
)


def start(client, session_id, **cfg_kwargs):
    s.assert_ack(client.post(s.session_start(1, session_id=session_id, cfg=s.config(**cfg_kwargs))))


def hold_rule_set():
    return s.ruleset([HOLD_RULE])


def freeze_rule_set():
    return s.ruleset([FREEZE_RULE])


def test_hold_reserves_funds(client):
    sid = new_session_id()
    start(client, sid, accounts=[s.account(balance=100000)], rules=hold_rule_set())
    body = client.post(s.transfer(2, 15000, session_id=sid)).body
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["matched_rules"] == ["R-HOLD"]
    assert body["actions"] == []
    assert body["balance_after"] == 85000


def test_hold_capacity_turns_hold_into_approve(client):
    sid = new_session_id()
    start(
        client,
        sid,
        accounts=[s.account(balance=100000)],
        rules=hold_rule_set(),
        hold_capacity_per_hour=1,
    )
    first = client.post(s.transfer(2, 1000, session_id=sid)).body
    assert first["decision"] == "HOLD"
    assert first["balance_after"] == 99000

    second = client.post(s.transfer(3, 1000, session_id=sid)).body
    assert second["decision"] == "APPROVE"
    assert second["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert second["matched_rules"] == ["R-HOLD"]
    assert second["balance_after"] == 98000

    # A new Dhaka hour has fresh capacity.
    third = client.post(s.transfer(4, 1000, session_id=sid, hour=23)).body
    assert third["decision"] == "HOLD"
    assert third["balance_after"] == 97000


def test_decline_freezes_and_later_outgoing_is_declined(client):
    sid = new_session_id()
    start(client, sid, accounts=[s.account(balance=100000)], rules=freeze_rule_set())

    declined = client.post(s.transfer(2, 50000, session_id=sid)).body
    assert declined["decision"] == "DECLINE"
    assert declined["matched_rules"] == ["R-FREEZE"]
    assert declined["actions"] == [{"type": "FREEZE", "account_id": s.DEFAULT_ACCOUNT}]
    assert declined["balance_after"] == 100000

    credited = client.post(
        s.money_event(3, "SALARY_CREDIT", 20000, session_id=sid, source="Employer")
    ).body
    assert credited["decision"] == "APPROVE"
    assert credited["balance_after"] == 120000

    frozen = client.post(
        s.money_event(4, "BILL_PAY", 1000, session_id=sid, biller_category="GAS")
    ).body
    assert frozen["decision"] == "DECLINE"
    assert frozen["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert frozen["matched_rules"] == []
    assert frozen["actions"] == []
    assert frozen["balance_after"] == 120000


def test_insufficient_funds_uses_available_after_holds(client):
    sid = new_session_id()
    start(client, sid, accounts=[s.account(balance=5000)], rules=hold_rule_set())
    held = client.post(s.transfer(2, 4000, session_id=sid)).body
    assert held["decision"] == "HOLD"
    assert held["balance_after"] == 1000
    declined = client.post(
        s.money_event(3, "BILL_PAY", 2000, session_id=sid, biller_category="GAS")
    ).body
    assert declined["decision"] == "DECLINE"
    assert declined["reason_codes"] == ["INSUFFICIENT_FUNDS"]


def test_internal_transfer_approve_credits_receiver(client):
    sid = new_session_id()
    accounts = [s.account("A-1", "C-1", 100000), s.account("A-2", "C-2", 50000)]
    start(client, sid, accounts=accounts)
    event = s.transfer(
        2,
        10000,
        session_id=sid,
        rail="INTERNAL",
        counterparty={"account_id": "A-2", "bank": "Byte City", "name": "Second", "first_seen": None},
    )
    assert client.post(event).body["balance_after"] == 90000
    follow_up = s.money_event(
        3, "BILL_PAY", 1000, session_id=sid, account_id="A-2", cust=s.customer(id="C-2"), biller_category="GAS"
    )
    assert client.post(follow_up).body["balance_after"] == 59000


def test_held_internal_transfer_credits_receiver_only_on_legit(client):
    sid = new_session_id()
    accounts = [s.account("A-1", "C-1", 100000), s.account("A-2", "C-2", 50000)]
    start(client, sid, accounts=accounts, rules=hold_rule_set())
    event = s.transfer(
        2,
        10000,
        session_id=sid,
        rail="INTERNAL",
        counterparty={"account_id": "A-2", "bank": "Byte City", "name": "Second", "first_seen": None},
    )
    assert client.post(event).body["decision"] == "HOLD"
    s.assert_ack(client.post(s.analyst_verdict(3, 2, "LEGIT", session_id=sid)))
    follow_up = s.money_event(
        4, "BILL_PAY", 1000, session_id=sid, account_id="A-2", cust=s.customer(id="C-2"), biller_category="GAS"
    )
    assert client.post(follow_up).body["balance_after"] == 59000


def test_held_internal_transfer_fraud_releases_without_credit(client):
    sid = new_session_id()
    accounts = [s.account("A-1", "C-1", 100000), s.account("A-2", "C-2", 50000)]
    start(client, sid, accounts=accounts, rules=hold_rule_set())
    event = s.transfer(
        2,
        10000,
        session_id=sid,
        rail="INTERNAL",
        counterparty={"account_id": "A-2", "bank": "Byte City", "name": "Second", "first_seen": None},
    )
    assert client.post(event).body["decision"] == "HOLD"
    s.assert_ack(client.post(s.analyst_verdict(3, 2, "FRAUD", session_id=sid)))
    follow_up = s.money_event(
        4, "BILL_PAY", 1000, session_id=sid, account_id="A-2", cust=s.customer(id="C-2"), biller_category="GAS"
    )
    assert client.post(follow_up).body["balance_after"] == 49000


def test_verdict_on_non_hold_has_no_money_effect(client):
    sid = new_session_id()
    start(client, sid, accounts=[s.account(balance=100000)])
    assert client.post(s.transfer(2, 1000, session_id=sid)).body["decision"] == "APPROVE"
    s.assert_ack(client.post(s.analyst_verdict(3, 2, "LEGIT", session_id=sid)))
    # The APPROVE already debited 1000; LEGIT must not debit it a second time.
    assert client.post(s.money_event(4, "BILL_PAY", 1000, session_id=sid, biller_category="GAS")).body["balance_after"] == 98000


def test_confirmed_fraud_is_remembered_for_later_transfers(client):
    sid = new_session_id()
    rule_set = s.ruleset(
        [
            s.rule(
                "R-CF",
                "If the payee has been confirmed as a fraudster, hold it as mule activity, and keep checking the rest.",
            )
        ]
    )
    start(client, sid, accounts=[s.account(balance=100000)], rules=rule_set)
    assert client.post(s.transfer(2, 1000, session_id=sid)).body["decision"] == "APPROVE"
    s.assert_ack(client.post(s.analyst_verdict(3, 2, "FRAUD", session_id=sid)))
    later = client.post(s.transfer(4, 1000, session_id=sid)).body
    assert later["decision"] == "HOLD"
    assert later["reason_codes"] == ["MULE_ACTIVITY"]
    assert later["facts"] == {"counterparty.confirmed_fraud": True}


def test_missing_fact_is_echoed_as_null(client):
    sid = new_session_id()
    rule_set = s.ruleset(
        [
            s.rule(
                "R-NEW",
                "If the payee is new, hold it as mule activity, and keep checking the rest.",
            )
        ]
    )
    start(client, sid, accounts=[s.account(balance=100000)], rules=rule_set)
    body = client.post(
        s.money_event(2, "MFS_CASHOUT", 1000, session_id=sid, agent_id="AG-1", geo="Dhaka")
    ).body
    assert body["decision"] == "APPROVE"
    assert body["facts"] == {"counterparty.is_new": None}


def test_manual_threshold_declines_freezes_and_preserves_salary(client):
    sid = new_session_id()
    manual = s.rule("R-MANUAL", "If the amount is 100 or more, decline it as card testing, freeze the account, and don't check any further rules.")
    start(client, sid, accounts=[s.account(balance=1000)], rules=s.ruleset([manual]))
    salary = s.money_event(2, "SALARY_CREDIT", 500, session_id=sid, source="Employer")
    assert client.post(salary).body["balance_after"] == 1500
    transfer = s.transfer(3, 100, session_id=sid)
    result = client.post(transfer)
    assert result.status == 200
    assert result.body["decision"] == "DECLINE"
    assert result.body["matched_rules"] == ["R-MANUAL"]
    assert result.body["reason_codes"] == ["CARD_TESTING"]
    assert result.body["actions"] == [{"type": "FREEZE", "account_id": s.DEFAULT_ACCOUNT}]
    assert result.body["facts"] == {}
    assert result.body["balance_after"] == 1500
    assert client.post(s.transfer(4, 1, session_id=sid)).body["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert client.post(transfer).body == result.body
