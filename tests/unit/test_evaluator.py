"""Evaluator tests: operators, ordering, stop, defaults and facts."""

from __future__ import annotations

import pytest

from rule_parser import compile_ruleset
from engine import NightWatch
from tests import support as s

MISSING = None
compare = NightWatch.compare


class FakeSession:
    def __init__(self, balance=100000, history=None):
        self.accounts = {}
        self.history = list(history or [])
        self.confirmed_fraud = set()


def run(rules, event, *, session=None, default=None):
    compiled = compile_ruleset(s.ruleset(rules, default=default))
    session = session or FakeSession()
    session.rules = compiled
    decision, reasons, matched, freeze, facts = NightWatch()._evaluate(session, event)
    return decision, reasons, matched, freeze, facts


@pytest.mark.parametrize(
    "fact_value,op,value,expected",
    [
        (True, "eq", True, True),
        (True, "eq", 1, False),
        (1, "eq", 1, True),
        (1, "neq", 2, True),
        (None, "eq", None, False),
        (MISSING, "eq", None, False),
        (MISSING, "neq", 1, False),
        (5, "gte", 5, True),
        (5, "gt", 5, False),
        (5, "lt", 6, True),
        ("x", "gte", 1, False),
        (2, "in", [1, 2, 3], True),
        (4, "in", [1, 2, 3], False),
        (4, "not_in", [1, 2, 3], True),
        (4, "in", [], False),
        (4, "not_in", [], True),
        (True, "in", [1], False),
        ("Invest bonus", "contains_any", ["Cash", "bonus"], True),
        ("invest", "contains_any", [], False),
        (None, "contains_any", ["x"], False),
        (MISSING, "is_missing", None, True),
        (None, "is_missing", None, True),
        (0, "is_missing", None, False),
        (False, "is_missing", None, False),
    ],
)
def test_comparison_semantics(fact_value, op, value, expected):
    assert compare(fact_value, op, value) is expected


def test_no_rule_match_uses_default():
    decision, reasons, matched, matched_rules, facts = run(
        [], s.transfer(2, 1000), default={"decision": "HOLD", "reason": "MULE_ACTIVITY"}
    )
    assert decision == "HOLD"
    assert reasons == ["MULE_ACTIVITY"]
    assert matched == []
    assert matched_rules is False
    assert facts == {}


def test_stop_rule_prevents_later_rules():
    rules = [
        s.rule("A", "If the amount is 100 or more, decline it as an account takeover, and don't check any further rules.", priority=10),
        s.rule("B", "If the amount is 100 or more, hold it as mule activity, and keep checking the rest.", priority=20),
    ]
    decision, reasons, matched, matched_rules, facts = run(rules, s.transfer(2, 500))
    assert decision == "DECLINE"
    assert reasons == ["ACCOUNT_TAKEOVER"]
    assert matched == ["A"]


def test_non_stop_rules_evaluate_in_priority_order():
    rules = [
        s.rule("B", "If the amount is 100 or more, hold it as mule activity, and keep checking the rest.", priority=20),
        s.rule("A", "If the amount is 100 or more, decline it as an account takeover, and keep checking the rest.", priority=10),
    ]
    decision, reasons, matched, _matched_rules, _facts = run(rules, s.transfer(2, 500))
    assert matched == ["A", "B"]
    # AMB-01: this implementation applies outcomes in evaluation order, so the
    # last matching rule wins, while reasons are collected from all matches.
    assert decision == "HOLD"
    assert reasons == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"]


def test_priority_ties_break_on_id():
    rules = [
        s.rule("B", "If the amount is 100 or more, hold it as mule activity, and keep checking the rest.", priority=10),
        s.rule("A", "If the amount is 100 or more, hold it as account takeover, and keep checking the rest.", priority=10),
    ]
    _decision, _reasons, matched, _matched_rules, _facts = run(rules, s.transfer(2, 500))
    assert matched == ["A", "B"]


def test_disabled_rule_is_skipped_completely():
    rules = [
        s.rule("A", "If the amount is 100 or more, decline it as an account takeover, and don't check any further rules.", priority=10, enabled=False),
        s.rule("B", "If the amount is 100 or more, hold it as mule activity, and keep checking the rest.", priority=20),
    ]
    decision, reasons, matched, _matched_rules, facts = run(rules, s.transfer(2, 500))
    assert decision == "HOLD"
    assert matched == ["B"]
    assert facts == {}


def test_facts_include_non_event_facts_of_enabled_rules_only():
    rules = [
        s.rule("A", "If the amount is 100 or more and the customer's SIM was swapped 60 minutes ago or less, hold it as account takeover, and keep checking the rest.", priority=10),
        s.rule("B", "If the memo contains any of these, ignoring case: \"bonus\", hold it as mule activity, and keep checking the rest.", priority=20, enabled=False),
    ]
    event = s.transfer(2, 500, memo="bonus")
    _decision, _reasons, _matched, _matched_rules, facts = run(rules, event)
    assert "event.amount" not in facts
    assert "f.mins_since_sim_swap" in facts
    assert facts["f.mins_since_sim_swap"] is None
    assert "event.memo" not in facts


def test_undefined_keyword_compiles_as_missing_fact():
    rules = [s.rule("A", "If the customer's secret risk score is 90 or more, hold it as mule activity, and keep checking the rest.", priority=10)]
    decision, reasons, matched, _matched_rules, facts = run(rules, s.transfer(2, 500))
    assert decision == "APPROVE"
    assert matched == []
    assert any(value is None for value in facts.values())
