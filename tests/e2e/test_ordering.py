"""E2E-003 / E2E-004: out-of-order, gaps, stale seqs, duplicates, isolation."""

from __future__ import annotations

import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests import support as s


def new_session_id():
    return "S-" + uuid.uuid4().hex[:10]


def start(client, session_id, **cfg_kwargs):
    s.assert_ack(client.post(s.session_start(1, session_id=session_id, cfg=s.config(**cfg_kwargs))))


ORDER_RULE = s.rule(
    "R-ORDER",
    "If the customer has failed to log in 1 or more times in the 45 minutes before this event, "
    "and their SIM was swapped 60 minutes ago or less, hold it as an account takeover, and keep checking the rest.",
)


def test_out_of_order_block_matches_sequential_baseline(client):
    rule_set = s.ruleset([ORDER_RULE])

    baseline_sid = new_session_id()
    start(client, baseline_sid, rules=rule_set, gap_timeout_ms=1000)
    s.assert_ack(client.post(s.login(2, success=False, session_id=baseline_sid)))
    s.assert_ack(client.post(s.sim_swap(3, session_id=baseline_sid)))
    baseline = client.post(s.transfer(4, 5000, session_id=baseline_sid)).body

    ooo_sid = new_session_id()
    start(client, ooo_sid, rules=rule_set, gap_timeout_ms=1000)
    # seq 3 (SIM swap) is sent before seq 2 (failed login); both land inside the
    # gap window, so the engine must still process seq 2 first.
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(client.post, s.sim_swap(3, session_id=ooo_sid))
        time.sleep(0.05)
        second = client.post(s.login(2, success=False, session_id=ooo_sid))
        first = future.result()
    s.assert_ack(first)
    s.assert_ack(second)
    reordered = client.post(s.transfer(4, 5000, session_id=ooo_sid)).body

    assert reordered["decision"] == baseline["decision"] == "HOLD"
    assert reordered["matched_rules"] == baseline["matched_rules"] == ["R-ORDER"]
    assert reordered["facts"] == baseline["facts"]
    assert reordered["facts"]["f.failed_logins_45m"] == 1
    assert reordered["facts"]["f.mins_since_sim_swap"] == 1


def test_gap_expiry_processes_the_next_event(client):
    sid = new_session_id()
    start(client, sid, gap_timeout_ms=150)
    began = time.perf_counter()
    response = client.post(s.transfer(3, 1000, session_id=sid))
    elapsed = time.perf_counter() - began
    assert response.status == 200
    assert elapsed < 8.0
    assert response.body["decision"] == "APPROVE"


def test_late_copy_of_given_up_seq_is_stale(client):
    sid = new_session_id()
    start(client, sid, gap_timeout_ms=150)
    assert client.post(s.transfer(3, 1000, session_id=sid)).status == 200
    s.assert_error(client.post(s.transfer(2, 1000, session_id=sid)), 409, "STALE_SEQ")
    s.assert_error(client.post(s.transfer(2, 1000, session_id=sid)), 409, "STALE_SEQ")


def test_concurrent_duplicate_of_same_seq_has_one_money_effect(client):
    sid = new_session_id()
    start(client, sid, accounts=[s.account(balance=100000)])
    event = s.transfer(2, 1000, session_id=sid)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _i: client.post(event), range(2)))
    assert all(response.status == 200 for response in responses)
    assert responses[0].body == responses[1].body
    assert responses[0].body["balance_after"] == 99000

    follow_up = client.post(s.money_event(3, "BILL_PAY", 1000, session_id=sid, biller_category="GAS"))
    assert follow_up.body["balance_after"] == 98000


def test_duplicate_while_original_is_buffered_returns_first_answer(client):
    sid = new_session_id()
    start(client, sid, gap_timeout_ms=800)
    ahead = s.transfer(3, 1000, session_id=sid)
    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(client.post, ahead)
        time.sleep(0.05)
        future_b = pool.submit(client.post, ahead)
        results = [future_a.result(), future_b.result()]
    assert all(response.status == 200 for response in results)
    assert results[0].body == results[1].body


def test_sessions_are_isolated(client):
    sid_a = new_session_id()
    sid_b = new_session_id()
    start(client, sid_a, accounts=[s.account("A-1", "C-1", 100000)])
    start(client, sid_b, accounts=[s.account("A-1", "C-1", 50000)])

    assert client.post(s.transfer(2, 1000, session_id=sid_a)).body["balance_after"] == 99000
    assert client.post(s.transfer(2, 1000, session_id=sid_b)).body["balance_after"] == 49000
    assert client.post(s.money_event(3, "BILL_PAY", 1000, session_id=sid_a, biller_category="GAS")).body["balance_after"] == 98000
    assert client.post(s.money_event(3, "BILL_PAY", 1000, session_id=sid_b, biller_category="GAS")).body["balance_after"] == 48000


def test_rush_hour_thirty_concurrent_debits(client):
    sid = new_session_id()
    start(client, sid, accounts=[s.account(balance=1000)], gap_timeout_ms=1500)
    with ThreadPoolExecutor(max_workers=30) as pool:
        results = list(pool.map(lambda seq: client.post(s.transfer(seq, 100, session_id=sid)), reversed(range(2, 32))))
    assert all(r.status == 200 and r.elapsed < 8 for r in results)
    ordered = [r.body for r in reversed(results)]
    assert [r["balance_after"] for r in ordered] == list(range(900, -1, -100)) + [0] * 20
    assert [r["reason_codes"] for r in ordered] == [["NONE"]] * 10 + [["INSUFFICIENT_FUNDS"]] * 20
