"""Unit tests for the keyword-table fact and feature computations."""

from __future__ import annotations

from engine import NightWatch
from tests import support as s

MISSING = None


def contains_any(text, terms):
    return NightWatch.compare(text, "contains_any", terms)


class FakeSession:
    def __init__(self, balance=100000, history=None):
        self.accounts = {s.DEFAULT_ACCOUNT: {"balance": balance}}
        self.history = list(history or [])
        self.confirmed_fraud = set()


def fact(session, event, name):
    return NightWatch()._fact(session, event, name)


def test_event_field_and_null_are_missing():
    event = s.transfer(2, 500, memo="hello")
    assert fact(FakeSession(), event, "event.amount") == 500
    assert fact(FakeSession(), event, "event.memo") == "hello"
    assert fact(FakeSession(), event, "event.agent_id") is MISSING
    event["memo"] = None
    assert fact(FakeSession(), event, "event.memo") is MISSING


def test_account_balance_is_available_after_holds():
    session = FakeSession(balance=100000)
    account = session.accounts[s.DEFAULT_ACCOUNT]
    account["balance"] -= 15000  # the ledger reserves a hold on creation
    event = s.transfer(2, 1000)
    assert fact(session, event, "account.balance") == 85000


def test_account_balance_missing_for_non_money_out():
    assert fact(FakeSession(), s.login(2), "account.balance") is MISSING


def test_txn_hour_and_geo_is_home():
    session = FakeSession()
    event = s.transfer(2, 1000, geo="Dhaka", hour=23)
    assert fact(session, event, "txn.hour") == 23
    assert fact(session, event, "txn.geo_is_home") is True
    event["geo"] = "Chattogram"
    assert fact(session, event, "txn.geo_is_home") is False


def test_amount_pct_of_monthly_average_floor():
    session = FakeSession()
    event = s.transfer(2, 30000)
    # 30000 * 100 // 20000
    assert fact(session, event, "txn.amount_pct_of_monthly_avg") == 150


def test_counterparty_is_new_and_first_seen_days():
    session = FakeSession()
    new_payee = s.transfer(2, 1000)
    assert fact(session, new_payee, "counterparty.is_new") is True
    assert fact(session, new_payee, "counterparty.first_seen_days") is MISSING

    old = s.transfer(
        3,
        1000,
        counterparty={"account_id": "X-1", "bank": "B", "name": "P", "first_seen": "2026-12-01"},
    )
    assert fact(session, old, "counterparty.is_new") is False
    assert fact(session, old, "counterparty.first_seen_days") == 9


def test_confirmed_fraud_is_payee_scoped():
    session = FakeSession()
    session.confirmed_fraud.add("X-1")
    event = s.transfer(2, 1000)
    assert fact(session, event, "counterparty.confirmed_fraud") is True
    event["counterparty"]["account_id"] = "X-2"
    assert fact(session, event, "counterparty.confirmed_fraud") is False


def test_out_count_window_excludes_current():
    prior = s.transfer(2, 1000, minute=1)
    session = FakeSession(history=[prior])
    current = s.transfer(3, 1000, minute=10)
    assert fact(session, current, "f.out_count_10m") == 1
    assert fact(session, current, "f.out_count_15m") == 1


def test_out_count_window_boundary_inclusive():
    prior = s.transfer(2, 1000, minute=0)
    session = FakeSession(history=[prior])
    boundary = s.transfer(3, 1000, minute=10)
    assert fact(session, boundary, "f.out_count_10m") == 1
    later = s.transfer(4, 1000, minute=11)
    assert fact(session, later, "f.out_count_10m") == 0


def test_out_sum_and_include_current():
    prior = s.transfer(2, 1000, minute=1)
    session = FakeSession(history=[prior])
    current = s.transfer(3, 500, minute=5)
    assert fact(session, current, "f.out_sum_30m") == 1000
    assert fact(session, current, "f.out_sum_30m_inc") == 1500


def test_out_new_sum_90m_counts_missing_first_seen_key():
    # A transfer whose counterparty block omits first_seen entirely still counts
    # as a new payee for f.out_new_sum_90m.
    prior = s.transfer(2, 1000, minute=1)
    del prior["counterparty"]["first_seen"]
    old = s.transfer(
        3,
        500,
        minute=2,
        counterparty={"account_id": "X-2", "bank": "B", "name": "P", "first_seen": "2026-01-01"},
    )
    session = FakeSession(history=[prior, old])
    current = s.transfer(4, 100, minute=3)
    assert fact(session, current, "f.out_new_sum_90m") == 1000


def test_mins_since_sim_swap_uses_latest_earlier_event():
    swap = s.sim_swap(2, minute=0)
    session = FakeSession(history=[swap])
    current = s.transfer(3, 1000, minute=15)
    assert fact(session, current, "f.mins_since_sim_swap") == 15
    no_history = FakeSession()
    assert fact(no_history, current, "f.mins_since_sim_swap") is MISSING


def test_failed_login_count_feature():
    fails = [s.login(i, success=False, minute=i) for i in range(2, 4)]
    session = FakeSession(history=fails)
    current = s.transfer(10, 1000, minute=5)
    assert fact(session, current, "f.failed_logins_45m") == 2
    assert fact(session, current, "f.failed_25m") == 2


def test_devices_60m_counts_distinct_devices_for_customer():
    history = [
        s.login(2, device_id="D-1", minute=1),
        s.login(3, device_id="D-2", minute=2),
        s.login(4, device_id="D-1", minute=3),
    ]
    session = FakeSession(history=history)
    current = s.transfer(5, 1000, minute=4)
    assert fact(session, current, "f.devices_60m") == 2


def test_feature_is_missing_when_current_event_lacks_key():
    session = FakeSession()
    event = s.envelope(2, "SIM_SWAP", customer=s.customer())
    assert fact(session, event, "f.out_count_10m") is MISSING


def test_senders_to_payee_features():
    history = [
        s.transfer(2, 100, minute=1),
        s.transfer(3, 100, minute=2, account_id="A-2", cust=s.customer(id="C-2")),
    ]
    session = FakeSession(history=history)
    current = s.transfer(4, 100, minute=3, account_id="A-3", cust=s.customer(id="C-3"))
    assert fact(session, current, "f.payers_60m") == 2
    assert fact(session, current, "f.senders_to_cp_60m") == 3


def test_contains_any_normalizes_case_and_unicode():
    assert contains_any("cafe\u0301", ["CAFÉ"]) is True
    assert contains_any("straße", ["STRASSE"]) is False
    assert contains_any("Invest BONUS now", ["bonus"]) is True
    assert contains_any("caf\u00e9", ["CAF\u00c9"]) is True
    assert contains_any("hello", []) is False
    assert contains_any(None, ["x"]) is False


def test_latest_transfer_without_memo_returns_missing():
    history = [s.transfer(2, 100, memo="old"), s.transfer(3, 100, memo=None)]
    assert fact(FakeSession(history=history), s.transfer(4, 1), "f.last_memo") is None


def test_unknown_feature_window_returns_missing():
    assert fact(FakeSession(), s.transfer(2, 1), "f.out_count_99m") is None


def test_feature_table_on_one_customer_night():
    from engine import FEATURES

    transfer = s.transfer(6, 12000, minute=5, memo="first")
    device = transfer["device_id"]
    history = [
        s.login(2, device_id=device, success=False, minute=1),
        s.login(3, device_id=device, success=True, minute=2),
        s.envelope(4, "PASSWORD_RESET", customer=s.customer(), method="SMS", minute=3),
        s.sim_swap(5, minute=4),
        transfer,
        s.money_event(7, "MFS_CASHOUT", 300, minute=6, agent_id="Agent", memo="last"),
        s.money_event(8, "CARD_TXN", 90, minute=7, card_id="Card"),
        s.money_event(9, "BILL_PAY", 10, minute=8, biller_category="GAS"),
        s.envelope(10, "DEVICE_CHANGE", customer=s.customer(), new_device_id="New", minute=9),
    ]
    session = FakeSession(history=history)
    current = s.transfer(11, 500, minute=10)
    expected = {
        "f.failed_25m": 1, "f.dev_fail_30m": 1, "f.dev_big_60m": 1,
        "f.devices_60m": 1, "f.dev_people_60m": 1, "f.cust_amt_60m": 12000,
        "f.out_cnt_60m": 4, "f.out_sum_30m_inc": 12900, "f.out_new_sum_90m": 12000,
        "f.tr_max_60m": 12000, "f.bills_20m": 1, "f.cashouts_10m": 1,
        "f.cash_count_60m": 1, "f.cash_max_45m": 300, "f.agents_90m": 1,
        "f.cp_senders_30m": 1, "f.payers_60m": 1, "f.senders_15m": 1, "f.senders_to_cp_60m": 1,
        "f.mins_since_fail": 9, "f.mins_since_login": 8, "f.mins_since_reset": 7,
        "f.mins_since_sim_swap": 6, "f.mins_since_out": 2, "f.mins_since_device_change": 1,
        "f.last_memo": "first", "f.last_out_memo": "last", "f.new_device": "New", "f.last_reset_method": "SMS",
        **{f"f.failed_logins_{w}m": 1 for w in (20,30,45,60)},
        **{f"f.out_count_{w}m": 4 for w in (10,15,20,25,30)},
        **{f"f.out_sum_{w}m": 12400 for w in (15,30,60,90)},
    }
    card = s.money_event(11, "CARD_TXN", 800, minute=10, card_id="Card")
    card_expected = {"f.card_cnt_5m": 1, "f.card_count_10m": 1, "f.card_txn_15m": 1,
                     "f.card_30m": 1, "f.small_card_10m": 1, "f.card_max_30m": 90, "f.card_max_120m": 800}
    assert set(FEATURES) == expected.keys() | card_expected.keys()
    for key, value in expected.items():
        assert fact(session, current, key) == value, key
    for key, value in card_expected.items():
        assert fact(session, card, key) == value, key
