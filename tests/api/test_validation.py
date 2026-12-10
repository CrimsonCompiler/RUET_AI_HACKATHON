"""HTTP validation matrix (`VAL-HTTP-001 … VAL-HTTP-044`)."""

from __future__ import annotations

import copy
import uuid

import pytest

from tests import support as s


def new_session_id():
    return "S-" + uuid.uuid4().hex[:10]


def start(client, session_id, **cfg_kwargs):
    response = client.post(s.session_start(1, session_id=session_id, cfg=s.config(**cfg_kwargs)))
    s.assert_ack(response)
    return response


def base_transfer(session_id, seq=2):
    return s.transfer(seq, 1000, session_id=session_id)


def check(client, event, status, code):
    s.assert_error(client.post(event), status, code)


# --------------------------------------------------------------------------- #
# MALFORMED_JSON
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "raw",
    ["not-json{", "[]", '"x"', "", "42", "null"],
    ids=["VAL-HTTP-001", "VAL-HTTP-002", "VAL-HTTP-003", "VAL-HTTP-004", "nonobject-number", "nonobject-null"],
)
def test_malformed_json(client, raw):
    response = client.request("POST", "/decide", raw=raw)
    s.assert_error(response, 400, "MALFORMED_JSON")


# --------------------------------------------------------------------------- #
# MISSING_FIELD
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "field",
    ["session_id", "seq", "type", "ts", "received_at"],
    ids=["VAL-HTTP-005", "VAL-HTTP-007", "VAL-HTTP-009", "VAL-HTTP-010", "VAL-HTTP-011"],
)
def test_missing_envelope_field(client, field):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    del event[field]
    check(client, event, 400, "MISSING_FIELD")


@pytest.mark.parametrize(
    "field",
    ["session_id", "seq"],
    ids=["VAL-HTTP-006", "VAL-HTTP-008"],
)
def test_null_envelope_field_is_missing(client, field):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event[field] = None
    check(client, event, 400, "MISSING_FIELD")


def test_transfer_without_amount(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    del event["amount"]
    check(client, event, 400, "MISSING_FIELD")


def test_transfer_without_counterparty_first_seen_key(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    del event["counterparty"]["first_seen"]
    check(client, event, 400, "MISSING_FIELD")


def test_session_start_without_config(client):
    sid = new_session_id()
    event = s.session_start(1, session_id=sid)
    del event["config"]
    check(client, event, 400, "MISSING_FIELD")


def test_rules_update_without_rules(client):
    sid = new_session_id()
    start(client, sid)
    event = s.rules_update(2, s.ruleset(), session_id=sid)
    del event["rules"]
    check(client, event, 400, "MISSING_FIELD")


def test_login_without_success(client):
    sid = new_session_id()
    start(client, sid)
    event = s.login(2, session_id=sid)
    del event["success"]
    check(client, event, 400, "MISSING_FIELD")


def test_card_txn_without_card_id(client):
    sid = new_session_id()
    start(client, sid)
    event = s.money_event(
        2,
        "CARD_TXN",
        100,
        session_id=sid,
        card_id="C-1",
        merchant={"id": "M-1", "category": "GROCERY", "country": "BD"},
        entry_mode="ONLINE",
    )
    del event["card_id"]
    check(client, event, 400, "MISSING_FIELD")


def test_beneficiary_add_without_beneficiary(client):
    sid = new_session_id()
    start(client, sid)
    event = s.envelope(
        2,
        "BENEFICIARY_ADD",
        session_id=sid,
        minute=2,
        customer=s.customer(),
        beneficiary={"account_id": "X-9", "bank": "B", "name": "P"},
    )
    del event["beneficiary"]
    check(client, event, 400, "MISSING_FIELD")


def test_customer_block_missing_field(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    del event["customer"]["segment"]
    check(client, event, 400, "MISSING_FIELD")


# --------------------------------------------------------------------------- #
# INVALID_FIELD
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "amount",
    [0, -5, 1.5, "100", True],
    ids=["VAL-HTTP-019", "VAL-HTTP-020", "VAL-HTTP-021", "VAL-HTTP-022", "bool-amount"],
)
def test_invalid_amount(client, amount):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event["amount"] = amount
    check(client, event, 400, "INVALID_FIELD")


def test_invalid_rail(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event["rail"] = "SWIFT"
    check(client, event, 400, "INVALID_FIELD")


@pytest.mark.parametrize(
    "bad_ts",
    [
        "2026-12-10 23:20:00",
        "2026-12-10T23:20:00",
        "2026-12-10T23:20:00.123+06:00",
        "2026-12-10T23:20:00+07:00",
    ],
    ids=["space", "no-offset", "millis", "wrong-offset"],
)
def test_invalid_timestamp(client, bad_ts):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event["ts"] = bad_ts
    check(client, event, 400, "INVALID_FIELD")


def test_invalid_entry_mode(client):
    sid = new_session_id()
    start(client, sid)
    event = s.money_event(
        2,
        "CARD_TXN",
        100,
        session_id=sid,
        card_id="C-1",
        merchant={"id": "M-1", "category": "GROCERY", "country": "BD"},
        entry_mode="ATM",
    )
    check(client, event, 400, "INVALID_FIELD")


def test_invalid_verdict(client):
    sid = new_session_id()
    start(client, sid)
    check(client, s.analyst_verdict(2, 1, "BAD", session_id=sid), 400, "INVALID_FIELD")


def test_invalid_success_type(client):
    sid = new_session_id()
    start(client, sid)
    check(client, s.login(2, success="false", session_id=sid), 400, "INVALID_FIELD")


def test_invalid_segment(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event["customer"]["segment"] = "VIP"
    check(client, event, 400, "INVALID_FIELD")


def test_invalid_age_band(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event["customer"]["age_band"] = "70+"
    check(client, event, 400, "INVALID_FIELD")


def test_invalid_seq(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event["seq"] = 0
    check(client, event, 400, "INVALID_FIELD")


# --------------------------------------------------------------------------- #
# UNKNOWN_TYPE / UNKNOWN_SESSION / UNKNOWN_ACCOUNT
# --------------------------------------------------------------------------- #

def test_unknown_type(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event["type"] = "REFUND"
    check(client, event, 400, "UNKNOWN_TYPE")


def test_unknown_session(client):
    check(client, base_transfer(new_session_id()), 400, "UNKNOWN_SESSION")


def test_money_event_unknown_account(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event["account_id"] = "A-999"
    check(client, event, 400, "UNKNOWN_ACCOUNT")


def test_internal_transfer_unknown_counterparty(client):
    sid = new_session_id()
    start(client, sid)
    event = s.transfer(
        2,
        1000,
        session_id=sid,
        rail="INTERNAL",
        counterparty={"account_id": "A-999", "bank": "B", "name": "P", "first_seen": None},
    )
    check(client, event, 400, "UNKNOWN_ACCOUNT")


# --------------------------------------------------------------------------- #
# 409 family
# --------------------------------------------------------------------------- #

def test_payload_mismatch(client):
    sid = new_session_id()
    start(client, sid)
    original = base_transfer(sid)
    first = client.post(original)
    assert first.status == 200
    changed = copy.deepcopy(original)
    changed["amount"] += 1
    check(client, changed, 409, "PAYLOAD_MISMATCH")


def test_stale_seq(client):
    sid = new_session_id()
    start(client, sid, gap_timeout_ms=100)
    # seq 3 arrives while seq 2 is missing; after the gap timeout seq 2 is given up.
    ahead = s.transfer(3, 1000, session_id=sid)
    assert client.post(ahead).status == 200
    late = s.transfer(2, 1000, session_id=sid)
    check(client, late, 409, "STALE_SEQ")


# --------------------------------------------------------------------------- #
# Valid optional / extra / duplicate behaviour
# --------------------------------------------------------------------------- #

def test_memo_may_be_null(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event["memo"] = None
    assert client.post(event).status == 200


def test_memo_may_be_absent(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event.pop("memo", None)
    assert client.post(event).status == 200


def test_unknown_extra_keys_are_ignored(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event["x"] = 1
    event["customer"]["x"] = {"nested": True}
    assert client.post(event).status == 200


def test_duplicate_after_rules_update_returns_cached_body(client):
    sid = new_session_id()
    start(client, sid)
    money = base_transfer(sid)
    first = client.post(money)
    assert first.status == 200
    update = s.rules_update(
        3,
        s.ruleset(
            [
                s.rule(
                    "R-DECLINE",
                    "If the amount is 1 or more, decline it as mule activity, and keep checking the rest.",
                )
            ]
        ),
        session_id=sid,
    )
    s.assert_ack(client.post(update))
    again = client.post(money)
    assert again.status == 200
    assert again.body == first.body


def test_duplicate_failed_session_start_returns_same_422(client):
    sid = new_session_id()
    broken = s.ruleset(
        [s.rule("R-BAD", "If the amount is 100 or more.", priority=1)]
    )
    event = s.session_start(1, session_id=sid, cfg=s.config(rules=broken))
    s.assert_error(client.post(event), 422, "COMPILATION_FAILED")
    s.assert_error(client.post(event), 422, "COMPILATION_FAILED")


def test_duplicate_failed_rules_update_returns_same_422(client):
    sid = new_session_id()
    start(client, sid)
    broken = s.ruleset([s.rule("R-BAD", "If the amount is 100 or more.", priority=1)])
    event = s.rules_update(2, broken, session_id=sid)
    s.assert_error(client.post(event), 422, "COMPILATION_FAILED")
    s.assert_error(client.post(event), 422, "COMPILATION_FAILED")


def test_invalid_event_then_valid_reuses_seq(client):
    sid = new_session_id()
    start(client, sid)
    invalid = base_transfer(sid)
    del invalid["amount"]
    s.assert_error(client.post(invalid), 400, "MISSING_FIELD")
    valid = base_transfer(sid)
    response = client.post(valid)
    assert response.status == 200
    assert response.body["decision"] == "APPROVE"


def test_huge_amount_never_500s(client):
    sid = new_session_id()
    start(client, sid)
    event = base_transfer(sid)
    event["amount"] = 2**40
    response = client.post(event)
    assert response.status == 200
    assert response.body["decision"] in {"APPROVE", "DECLINE"}


def test_invalid_future_event_leaves_gap_and_slot_intact(client):
    sid = new_session_id()
    start(client, sid, gap_timeout_ms=50)
    invalid = s.transfer(3, 0, session_id=sid)
    check(client, invalid, 400, "INVALID_FIELD")
    s.assert_ack(client.post(s.login(2, session_id=sid)))
    assert client.post(s.transfer(3, 100, session_id=sid)).status == 200


def test_failed_start_uses_declared_default(client):
    sid = new_session_id()
    rules = s.ruleset([s.rule("BAD", "incomplete")], decision="HOLD", reason="MULE_ACTIVITY")
    check(client, s.session_start(session_id=sid, cfg=s.config(rules=rules)), 422, "COMPILATION_FAILED")
    held = client.post(s.transfer(2, 100, session_id=sid)).body
    assert held["decision"] == "HOLD" and held["reason_codes"] == ["MULE_ACTIVITY"]


def test_verdict_about_future_event_is_acknowledged(client):
    sid = new_session_id()
    start(client, sid)
    s.assert_ack(client.post(s.analyst_verdict(2, 3, "FRAUD", session_id=sid)))
    assert client.post(s.transfer(3, 100, session_id=sid)).body["balance_after"] == 99900


def test_duplicate_payload_distinguishes_boolean_from_number(client):
    sid = new_session_id()
    start(client, sid)
    event = s.login(2, session_id=sid, success=True)
    s.assert_ack(client.post(event))
    check(client, dict(event, success=1), 409, "PAYLOAD_MISMATCH")
