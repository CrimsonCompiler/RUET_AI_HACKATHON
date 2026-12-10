"""Additional contract scenarios derived from the Problem Statement and Rule Language."""

from concurrent.futures import ThreadPoolExecutor
import copy
import uuid

from tests import support as s


def sid():
    return "S-SYN-" + uuid.uuid4().hex[:8]


def start(client, session_id, **kwargs):
    response = client.post(s.session_start(1, session_id=session_id, cfg=s.config(**kwargs)))
    s.assert_ack(response)


def test_syn_001_remittance_is_credited_even_when_account_is_frozen(client):
    session_id = sid()
    start(client, session_id, accounts=[s.account(balance=1000)], rules=s.ruleset([
        s.rule("R-F", "If the amount is 100 or more, decline it as card testing, freeze the account, and don't check any further rules.")
    ]))
    client.post(s.transfer(2, 100, session_id=session_id))
    response = client.post(s.money_event(3, "REMITTANCE_IN", 500, session_id=session_id, source_country="UAE"))
    assert response.body["decision"] == "APPROVE"
    assert response.body["balance_after"] == 1500


def test_syn_002_insufficient_funds_precedes_rules(client):
    session_id = sid()
    start(client, session_id, accounts=[s.account(balance=50)], rules=s.ruleset([
        s.rule("R-H", "If the amount is 1 or more, hold it as mule activity, and keep checking the rest.")
    ]))
    body = client.post(s.transfer(2, 51, session_id=session_id)).body
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body["matched_rules"] == []


def test_syn_003_hold_capacity_is_shared_by_account_and_hour(client):
    session_id = sid()
    start(client, session_id, accounts=[s.account(balance=1000)], hold_capacity_per_hour=1, rules=s.ruleset([
        s.rule("R-H", "If the amount is 1 or more, hold it as mule activity, and keep checking the rest.")
    ]))
    first = client.post(s.transfer(2, 100, session_id=session_id)).body
    second = client.post(s.transfer(3, 100, session_id=session_id)).body
    assert first["decision"] == "HOLD"
    assert second["decision"] == "APPROVE"
    assert second["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


def test_syn_004_freeze_blocks_outgoing_but_allows_salary(client):
    session_id = sid()
    start(client, session_id, accounts=[s.account(balance=1000)], rules=s.ruleset([
        s.rule("R-F", "If the amount is 500 or more, decline it as account takeover, freeze the account, and don't check any further rules.")
    ]))
    declined = client.post(s.transfer(2, 500, session_id=session_id)).body
    credited = client.post(s.money_event(3, "SALARY_CREDIT", 300, session_id=session_id, source="Employer")).body
    blocked = client.post(s.transfer(4, 1, session_id=session_id)).body
    assert declined["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert credited["balance_after"] == 1300
    assert blocked["reason_codes"] == ["ACCOUNT_FROZEN"]


def test_syn_005_internal_approved_transfer_moves_money_to_receiver(client):
    session_id = sid()
    accounts = [s.account("A-1", "C-1", 1000), s.account("A-2", "C-2", 100)]
    start(client, session_id, accounts=accounts)
    transfer = s.transfer(2, 300, session_id=session_id, rail="INTERNAL", counterparty={
        "account_id": "A-2", "bank": "Byte City", "name": "Receiver", "first_seen": None
    })
    assert client.post(transfer).body["balance_after"] == 700
    receiver = client.post(s.money_event(3, "BILL_PAY", 1, session_id=session_id, account_id="A-2", cust=s.customer(id="C-2"), biller_category="GAS")).body
    assert receiver["balance_after"] == 399


def test_syn_006_internal_hold_legit_captures_and_credits_receiver(client):
    session_id = sid()
    accounts = [s.account("A-1", "C-1", 1000), s.account("A-2", "C-2", 100)]
    hold = s.ruleset([s.rule("R-H", "If the amount is 1 or more, hold it as mule activity, and keep checking the rest.")])
    start(client, session_id, accounts=accounts, rules=hold)
    transfer = s.transfer(2, 300, session_id=session_id, rail="INTERNAL", counterparty={
        "account_id": "A-2", "bank": "Byte City", "name": "Receiver", "first_seen": None
    })
    assert client.post(transfer).body["balance_after"] == 700
    s.assert_ack(client.post(s.analyst_verdict(3, 2, "LEGIT", session_id=session_id)))
    receiver = client.post(s.money_event(4, "BILL_PAY", 1, session_id=session_id, account_id="A-2", cust=s.customer(id="C-2"), biller_category="GAS")).body
    assert receiver["balance_after"] == 399


def test_syn_007_internal_hold_fraud_releases_sender_without_crediting_receiver(client):
    session_id = sid()
    accounts = [s.account("A-1", "C-1", 1000), s.account("A-2", "C-2", 100)]
    hold = s.ruleset([s.rule("R-H", "If the amount is 1 or more, hold it as mule activity, and keep checking the rest.")])
    start(client, session_id, accounts=accounts, rules=hold)
    transfer = s.transfer(2, 300, session_id=session_id, rail="INTERNAL", counterparty={
        "account_id": "A-2", "bank": "Byte City", "name": "Receiver", "first_seen": None
    })
    client.post(transfer)
    s.assert_ack(client.post(s.analyst_verdict(3, 2, "FRAUD", session_id=session_id)))
    receiver = client.post(s.money_event(4, "BILL_PAY", 1, session_id=session_id, account_id="A-2", cust=s.customer(id="C-2"), biller_category="GAS")).body
    assert receiver["balance_after"] == 99


def test_syn_008_confirmed_fraud_feature_is_used_after_verdict(client):
    session_id = sid()
    rules = s.ruleset([s.rule("R-CF", "If the payee has been confirmed as a fraudster, hold it as mule activity, and keep checking the rest.")])
    start(client, session_id, accounts=[s.account(balance=1000)], rules=rules)
    transfer = s.transfer(2, 100, session_id=session_id)
    client.post(transfer)
    s.assert_ack(client.post(s.analyst_verdict(3, 2, "FRAUD", session_id=session_id)))
    later = client.post(s.transfer(4, 100, session_id=session_id)).body
    assert later["decision"] == "HOLD"
    assert later["facts"] == {"counterparty.confirmed_fraud": True}


def test_syn_009_rules_update_replaces_the_previous_ruleset(client):
    session_id = sid()
    start(client, session_id, accounts=[s.account(balance=1000)], rules=s.ruleset())
    update = s.ruleset([s.rule("R-D", "If the amount is 1 or more, decline it as card testing, and keep checking the rest.")], version="new")
    s.assert_ack(client.post(s.rules_update(2, update, session_id=session_id)))
    body = client.post(s.transfer(3, 1, session_id=session_id)).body
    assert body["decision"] == "DECLINE"
    assert body["matched_rules"] == ["R-D"]


def test_syn_010_duplicate_returns_the_original_response_after_rule_update(client):
    session_id = sid()
    start(client, session_id, accounts=[s.account(balance=1000)], rules=s.ruleset())
    original_event = s.transfer(2, 100, session_id=session_id)
    first = client.post(original_event)
    update = s.ruleset([s.rule("R-D", "If the amount is 1 or more, decline it as card testing, and keep checking the rest.")])
    s.assert_ack(client.post(s.rules_update(3, update, session_id=session_id)))
    duplicate = client.post(copy.deepcopy(original_event))
    assert duplicate.status == first.status
    assert duplicate.body == first.body


def test_syn_011_invalid_event_does_not_consume_sequence(client):
    session_id = sid()
    start(client, session_id, accounts=[s.account(balance=1000)])
    invalid = s.transfer(2, 0, session_id=session_id)
    s.assert_error(client.post(invalid), 400, "INVALID_FIELD")
    valid = client.post(s.transfer(2, 100, session_id=session_id))
    assert valid.status == 200
    assert valid.body["balance_after"] == 900


def test_syn_012_out_of_order_requests_reconstruct_sequence(client):
    session_id = sid()
    start(client, session_id, accounts=[s.account(balance=1000)], gap_timeout_ms=800)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(client.post, s.transfer(3, 100, session_id=session_id))
        result_two = client.post(s.transfer(2, 100, session_id=session_id))
        result_three = future.result()
    assert result_two.body["balance_after"] == 900
    assert result_three.body["balance_after"] == 800
