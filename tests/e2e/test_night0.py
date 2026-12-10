"""E2E-001 / IDEM: exact Night 0 replay against the live HTTP service."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.e2e import replay_night
from tests import support as s

NIGHT_PATH = Path(__file__).resolve().parents[2] / "Night_Watch_Night_0.json"


@pytest.fixture(scope="module")
def night():
    return json.loads(NIGHT_PATH.read_text(encoding="utf-8"))


def test_night0_golden_replay(client, night):
    failures = []
    responses = {}
    for step in replay_night.build_steps(night):
        for delivery, status, body, elapsed in replay_night.send_step(
            client.base_url, step, timeout=10.0
        ):
            errors = replay_night.compare_response(delivery, status, body)
            assert elapsed < 8.0, (delivery["event"]["seq"], elapsed)
            if errors:
                failures.append((delivery["event"]["seq"], errors))
            responses[delivery["event"]["seq"]] = (delivery, status, body)

    assert not failures, failures
    assert len(responses) == len(night["deliveries"])

    # The recorded wave sends seq 4 before seq 3; both must still be ACKed.
    assert responses[4][0]["event"]["type"] == "SIM_SWAP"
    assert responses[3][0]["event"]["type"] == "LOGIN"


def test_night0_money_event_exact_fields(client, night):
    responses = {}
    for step in replay_night.build_steps(night):
        for delivery, status, body, _elapsed in replay_night.send_step(
            client.base_url, step, timeout=10.0
        ):
            responses[delivery["event"]["seq"]] = (delivery, status, body)

    delivery, status, body = responses[6]
    assert status == 200
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["matched_rules"] == ["R-ATO-03"]
    assert body["actions"] == []
    assert body["balance_after"] == 65000
    assert body["facts"] == {
        "f.mins_since_sim_swap": 15,
        "counterparty.is_new": True,
        "f.out_count_10m": 0,
        "f.failed_logins_45m": 2,
    }


def test_night0_duplicates_return_exact_first_answers(client, night):
    first = {}
    for step in replay_night.build_steps(night):
        for delivery, status, body, _elapsed in replay_night.send_step(
            client.base_url, step, timeout=10.0
        ):
            first[delivery["event"]["seq"]] = (status, body)

    for step in replay_night.build_steps(night):
        for delivery in step:
            seq = delivery["event"]["seq"]
            status, body = first[seq]
            duplicate = client.post(delivery["event"])
            assert duplicate.status == status, seq
            assert duplicate.body == body, seq


def test_night0_saved_reference_matches_hold_amount(night):
    # The recorded file is the oracle; this guards the local fixture itself.
    assert night["saved_reference"] == night["saved_if_answered"] == -22500.0
    seq6 = next(d for d in night["deliveries"] if d["event"]["seq"] == 6)
    assert seq6["body"]["balance_after"] == 65000
