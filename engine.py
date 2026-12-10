"""Night Watch deterministic event engine.

The module is intentionally framework-independent.  ``NightWatch`` exposes a
single ``decide`` method that the HTTP adapter can call and can also be used
directly by tests.
"""
from __future__ import annotations

import copy
import re
import unicodedata
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from itertools import chain
from datetime import datetime, date, timedelta
from typing import Any, Callable

from rule_parser import Bail, compile_ruleset, ruleset_facts_read


MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY = MONEY_IN | MONEY_OUT
OUTGOING = MONEY_OUT
EVENT_FIELDS = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "RULES_UPDATE": ("rules",),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SESSION_END": (),
    "SIM_SWAP": ("customer",),
    "TRANSFER": ("customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"),
}


@dataclass(frozen=True)
class Feature:
    types: set[str]
    key: str
    window: int | None = None
    operation: str = "count"
    field: str | None = None
    include: bool = False
    predicate: Callable | None = None


ACCOUNT, CUSTOMER, PAYEE = "account_id", "customer.id", "counterparty.account_id"
TRANSFER, LOGIN = {"TRANSFER"}, {"LOGIN"}
CARD, CASH = {"CARD_TXN"}, {"MFS_CASHOUT"}


def failed(event):
    return event.get("success") is False


FEATURES = {
    **{f"f.failed_logins_{w}m": Feature(LOGIN, CUSTOMER, w, predicate=failed) for w in (20, 30, 45, 60)},
    **{f"f.out_count_{w}m": Feature(OUTGOING, ACCOUNT, w) for w in (10, 15, 20, 25, 30)},
    **{f"f.out_sum_{w}m": Feature(OUTGOING, ACCOUNT, w, "sum", "amount") for w in (15, 30, 60, 90)},
    "f.failed_25m": Feature(LOGIN, CUSTOMER, 25, predicate=failed),
    "f.out_cnt_60m": Feature(OUTGOING, ACCOUNT, 60),
    "f.out_sum_30m_inc": Feature(OUTGOING, ACCOUNT, 30, "sum", "amount", True),
    "f.out_new_sum_90m": Feature(TRANSFER, ACCOUNT, 90, "sum", "amount", predicate=lambda e: _path(e,"counterparty.first_seen") is None),
    "f.cust_amt_60m": Feature(TRANSFER | LOGIN, CUSTOMER, 60, "sum", "amount"),
    "f.dev_fail_30m": Feature(LOGIN, "device_id", 30, predicate=failed),
    "f.devices_60m": Feature(LOGIN, CUSTOMER, 60, "distinct", "device_id"),
    "f.dev_people_60m": Feature(TRANSFER | LOGIN, "device_id", 60, "distinct", CUSTOMER),
    "f.dev_big_60m": Feature(TRANSFER | CASH, "device_id", 60, predicate=lambda e: e["amount"] >= 10000),
    "f.tr_max_60m": Feature(TRANSFER, ACCOUNT, 60, "max", "amount"),
    "f.bills_20m": Feature({"BILL_PAY"}, ACCOUNT, 20),
    "f.card_cnt_5m": Feature(CARD, "card_id", 5),
    "f.card_count_10m": Feature(CARD, "card_id", 10),
    "f.card_txn_15m": Feature(CARD, "card_id", 15),
    "f.card_30m": Feature(CARD, "card_id", 30),
    "f.small_card_10m": Feature(CARD, "card_id", 10, predicate=lambda e: e["amount"] <= 100),
    "f.card_max_30m": Feature(CARD, "card_id", 30, "max", "amount"),
    "f.card_max_120m": Feature(CARD, "card_id", 120, "max", "amount", True),
    "f.cashouts_10m": Feature(CASH, ACCOUNT, 10),
    "f.cash_count_60m": Feature(CASH, CUSTOMER, 60),
    "f.cash_max_45m": Feature(CASH, ACCOUNT, 45, "max", "amount"),
    "f.agents_90m": Feature(CASH, ACCOUNT, 90, "distinct", "agent_id", True),
    "f.cp_senders_30m": Feature(TRANSFER, PAYEE, 30, "distinct", ACCOUNT, True),
    "f.payers_60m": Feature(TRANSFER, PAYEE, 60, "distinct", ACCOUNT),
    "f.senders_15m": Feature(TRANSFER, PAYEE, 15, "distinct", ACCOUNT, True),
    "f.senders_to_cp_60m": Feature(TRANSFER, PAYEE, 60, "distinct", ACCOUNT, True),
    "f.mins_since_out": Feature(OUTGOING, ACCOUNT, operation="minutes"),
    "f.mins_since_login": Feature(LOGIN, CUSTOMER, operation="minutes", predicate=lambda e: e["success"] is True),
    "f.mins_since_fail": Feature(LOGIN, CUSTOMER, operation="minutes", predicate=failed),
    "f.mins_since_reset": Feature({"PASSWORD_RESET"}, CUSTOMER, operation="minutes"),
    "f.mins_since_sim_swap": Feature({"SIM_SWAP"}, CUSTOMER, operation="minutes"),
    "f.mins_since_device_change": Feature({"DEVICE_CHANGE"}, CUSTOMER, operation="minutes"),
    "f.new_device": Feature({"DEVICE_CHANGE"}, CUSTOMER, operation="latest", field="new_device_id"),
    "f.last_reset_method": Feature({"PASSWORD_RESET"}, CUSTOMER, operation="latest", field="method"),
    "f.last_memo": Feature(TRANSFER, ACCOUNT, operation="latest", field="memo"),
    "f.last_out_memo": Feature(TRANSFER | CASH, ACCOUNT, operation="latest", field="memo"),
}


def _ts(value: str) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+06:00", value):
        raise ValueError("Expected a whole-second Bangladesh timestamp")
    return datetime.fromisoformat(value)


def _path(obj: dict, path: str) -> Any:
    cur: Any = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur or cur[part] is None:
            return None
        cur = cur[part]
    return cur


def _same(a: Any, b: Any) -> bool:
    # Python considers True == 1; the rule language does not.
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _minutes_between(later: datetime, earlier: datetime) -> int:
    return max(0, int((later - earlier).total_seconds() // 60))


class EngineError(Exception):
    def __init__(self, status: int, code: str):
        self.status, self.code = status, code
        super().__init__(code)


class Session:
    def __init__(self, event: dict):
        self.lock = threading.RLock()
        self.cv = threading.Condition(self.lock)
        self.config = event["config"]
        self.accounts = {
            a["account_id"]: {
                "balance": a["balance"],
                "customer_id": a["customer_id"],
            }
            for a in self.config["accounts"]
        }
        self.customer_accounts = {v["customer_id"]: k for k, v in self.accounts.items()}
        self.frozen: set[str] = set()
        self.holds: dict[int, dict] = {}
        self.hold_capacity = self.config["hold_capacity_per_hour"]
        self.holds_used: defaultdict[tuple, int] = defaultdict(int)
        self.confirmed_fraud: set[str] = set()
        self.rules = {"default": self.config["rules"]["default"], "rules": []}
        self.pending: dict[int, dict] = {}
        self.gap_seq = self.gap_deadline = None
        self.responses: dict[int, tuple[dict, dict, int]] = {}
        self.history: list[dict] = []
        self.next_seq = 1
        self.ended = False


class NightWatch:
    def __init__(self):
        self.sessions: dict[str, Session] = {}
        self.sessions_lock = threading.RLock()

    def decide(self, event: dict) -> dict:
        """Process an event and return only its JSON body."""
        return self.decide_with_status(event)[1]

    def decide_with_status(self, event: dict) -> tuple[int, dict]:
        """Process an event and return ``(http_status, json_body)``."""
        self._validate_envelope(event)
        sid = event["session_id"]
        with self.sessions_lock:
            session = self.sessions.get(sid)
            if session is None and event["type"] == "SESSION_START":
                self._validate_start(event)
                session = self.sessions[sid] = Session(event)
        if session is None:
            raise EngineError(400, "UNKNOWN_SESSION")

        with session.cv:
            seq = event["seq"]
            if seq in session.responses:
                old, old_payload, old_status = session.responses[seq]
                if not _same(old_payload, event):
                    raise EngineError(409, "PAYLOAD_MISMATCH")
                return old_status, copy.deepcopy(old)
            if seq < session.next_seq:
                raise EngineError(409, "STALE_SEQ")
            if seq in session.pending:
                if not _same(session.pending[seq], event):
                    raise EngineError(409, "PAYLOAD_MISMATCH")
            else:
                if event["type"] == "SESSION_START" and seq != 1:
                    raise EngineError(400, "INVALID_FIELD")
                if event["type"] != "SESSION_START":
                    self._validate_event(session, event)
                session.pending[seq] = copy.deepcopy(event)
                session.cv.notify_all()

            while seq not in session.responses:
                if session.next_seq in session.pending:
                    self._process_next(session)
                    session.cv.notify_all()
                    continue
                if session.pending and min(session.pending) > session.next_seq:
                    if session.gap_seq != session.next_seq:
                        session.gap_seq = session.next_seq
                        session.gap_deadline = time.monotonic() + self._gap_timeout(session)
                    remaining = session.gap_deadline - time.monotonic()
                    if remaining <= 0:
                        session.next_seq = min(session.pending)
                        continue
                    session.cv.wait(timeout=remaining)
                    continue
                # A valid request with a future sequence should normally have
                # a pending entry, but this also protects against spurious wakeups.
                session.cv.wait()
            return session.responses[seq][2], copy.deepcopy(session.responses[seq][0])

    @staticmethod
    def _gap_timeout(session: Session) -> float:
        return max(0, session.config.get("gap_timeout_ms", 1500)) / 1000.0

    @staticmethod
    def _validate_envelope(event: Any):
        if not isinstance(event, dict):
            raise EngineError(400, "MALFORMED_JSON")
        for field in ("session_id", "seq", "type", "ts", "received_at"):
            if field not in event or event[field] is None:
                raise EngineError(400, "MISSING_FIELD")
        if not isinstance(event["session_id"], str) or not isinstance(event["seq"], int) or isinstance(event["seq"], bool):
            raise EngineError(400, "INVALID_FIELD")
        if event["seq"] < 1 or not isinstance(event["type"], str):
            raise EngineError(400, "INVALID_FIELD")
        try:
            happened = _ts(event["ts"])
            received = _ts(event["received_at"])
            if received < happened:
                raise ValueError
        except Exception:
            raise EngineError(400, "INVALID_FIELD")

    def _process_next(self, s: Session):
        event = s.pending.pop(s.next_seq)
        seq = event["seq"]
        typ = event["type"]
        fields = EVENT_FIELDS.get(typ, ("config",))
        allowed = {"session_id", "seq", "type", "ts", "received_at", *fields}
        if typ in ("TRANSFER", "MFS_CASHOUT"):
            allowed.add("memo")
        response, status = self._process(s, {k:v for k,v in event.items() if k in allowed})
        s.responses[seq] = (response, event, status)
        s.next_seq += 1

    def _process(self, s: Session, e: dict) -> tuple[dict, int]:
        typ = e["type"]
        if typ == "SESSION_START":
            try:
                s.rules = compile_ruleset(e["config"]["rules"])
            except (Bail, KeyError, TypeError, ValueError):
                self._record_history(s, e)
                return {"error": "COMPILATION_FAILED"}, 422
            self._record_history(s, e)
            return self._ack(), 200

        if typ == "RULES_UPDATE":
            try:
                compiled = compile_ruleset(e["rules"])
            except (Bail, KeyError, TypeError, ValueError):
                self._record_history(s, e)
                return {"error": "COMPILATION_FAILED"}, 422
            s.rules = compiled
            self._record_history(s, e)
            return self._ack(), 200

        if typ == "ANALYST_VERDICT":
            response = self._analyst_verdict(s, e)
            self._record_history(s, e)
            return response, 200

        if typ == "SESSION_END":
            s.ended = True
            self._record_history(s, e)
            return self._ack(), 200

        if typ not in MONEY:
            self._record_history(s, e)
            return self._ack(), 200

        response = self._money(s, e)
        self._record_history(s, e)
        return response, 200

    @staticmethod
    def _ack():
        return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

    @staticmethod
    def _validate_start(event):
        config = event.get("config")
        if config is None:
            raise EngineError(400, "MISSING_FIELD")
        if not isinstance(config, dict) or event["seq"] != 1:
            raise EngineError(400, "INVALID_FIELD")
        required_config = ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules")
        if any(k not in config or config[k] is None for k in required_config):
            raise EngineError(400, "MISSING_FIELD")
        try:
            if _ts(config["night_end"]) < _ts(config["night_start"]):
                raise ValueError
        except ValueError:
            raise EngineError(400, "INVALID_FIELD")
        if any(type(config[k]) is not int or config[k] < 0 for k in ("gap_timeout_ms", "hold_capacity_per_hour")):
            raise EngineError(400, "INVALID_FIELD")
        if not isinstance(config["rules"], dict) or not isinstance(config["rules"].get("default"), dict):
            raise EngineError(400, "INVALID_FIELD")
        if not isinstance(config["accounts"], list):
            raise EngineError(400, "INVALID_FIELD")
        for account in config["accounts"]:
            if isinstance(account, dict) and any(account.get(k) is None for k in ("account_id","customer_id","balance")):
                raise EngineError(400, "MISSING_FIELD")
            if (not isinstance(account, dict) or
                not all(k in account and account[k] is not None for k in ("account_id", "customer_id", "balance")) or
                not isinstance(account["account_id"], str) or not isinstance(account["customer_id"], str) or
                type(account["balance"]) is not int or account["balance"] < 0):
                raise EngineError(400, "INVALID_FIELD")

    def _validate_event(self, s: Session, e: dict):
        typ = e["type"]
        required = EVENT_FIELDS
        if typ not in required:
            raise EngineError(400, "UNKNOWN_TYPE")
        for key in required[typ]:
            if key not in e or e[key] is None:
                raise EngineError(400, "MISSING_FIELD")
        for key in {"customer", "counterparty", "beneficiary", "merchant", "rules"}.intersection(required[typ]):
            if not isinstance(e[key], dict):
                raise EngineError(400, "INVALID_FIELD")
        if "customer" in required[typ]:
            customer = e["customer"]
            customer_keys = ("id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo")
            if not isinstance(customer, dict) or any(k not in customer or customer[k] is None for k in customer_keys):
                raise EngineError(400, "MISSING_FIELD")
        if typ == "TRANSFER":
            cp = e["counterparty"]
            if "first_seen" not in cp or any(cp.get(k) is None for k in ("account_id", "bank", "name")):
                raise EngineError(400, "MISSING_FIELD")
        if typ == "BENEFICIARY_ADD":
            b = e["beneficiary"]
            if not isinstance(b, dict) or any(k not in b or b[k] is None for k in ("account_id", "bank", "name")):
                raise EngineError(400, "MISSING_FIELD")
        for block, fields in (("merchant", ("id", "category", "country")),):
            if block in required[typ]:
                value = e[block]
                if not isinstance(value, dict) or any(k not in value or value[k] is None for k in fields):
                    raise EngineError(400, "MISSING_FIELD")
        if typ == "CARD_TXN" and e["entry_mode"] not in ("ONLINE", "POS"):
            raise EngineError(400, "INVALID_FIELD")
        if typ == "TRANSFER" and e["rail"] not in ("NPSB", "BEFTN", "RTGS", "INTERNAL"):
            raise EngineError(400, "INVALID_FIELD")
        if typ == "LOGIN" and not isinstance(e["success"], bool):
            raise EngineError(400, "INVALID_FIELD")
        self._validate_types({k:e[k] for k in required[typ]} | ({"memo":e.get("memo")} if typ in ("TRANSFER","MFS_CASHOUT") else {}), typ)
        if typ in MONEY:
            if not isinstance(e["amount"], int) or isinstance(e["amount"], bool) or e["amount"] <= 0:
                raise EngineError(400, "INVALID_FIELD")
            if e["account_id"] not in s.accounts:
                raise EngineError(400, "UNKNOWN_ACCOUNT")
            if s.accounts[e["account_id"]]["customer_id"] != e["customer"]["id"]:
                raise EngineError(400, "INVALID_FIELD")
            if typ == "TRANSFER" and e.get("rail") == "INTERNAL":
                cp = e.get("counterparty") or {}
                if cp.get("account_id") not in s.accounts:
                    raise EngineError(400, "UNKNOWN_ACCOUNT")
        if typ == "ANALYST_VERDICT":
            if type(e["ref_seq"]) is not int or e["ref_seq"] < 1 or e["verdict"] not in ("FRAUD", "LEGIT"):
                raise EngineError(400, "INVALID_FIELD")

    @staticmethod
    def _validate_types(e: dict, typ: str):
        c = e.get("customer")
        if c is not None:
            if not isinstance(c.get("id"), str) or c.get("segment") not in ("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"):
                raise EngineError(400, "INVALID_FIELD")
            if c.get("age_band") not in ("18-25", "26-35", "36-45", "46-59", "60+"):
                raise EngineError(400, "INVALID_FIELD")
            for key in ("account_age_days", "last_active_days", "avg_monthly_out"):
                if not isinstance(c.get(key), int) or isinstance(c.get(key), bool) or c[key] < 0:
                    raise EngineError(400, "INVALID_FIELD")
            if not isinstance(c.get("home_geo"), str):
                raise EngineError(400, "INVALID_FIELD")
        for key in ("account_id", "device_id", "old_device_id", "new_device_id", "geo", "agent_id", "card_id", "biller_category", "source", "source_country", "method"):
            if key in e and not isinstance(e[key], str):
                raise EngineError(400, "INVALID_FIELD")
        if "memo" in e and e["memo"] is not None and not isinstance(e["memo"], str):
            raise EngineError(400, "INVALID_FIELD")
        if typ == "TRANSFER":
            cp = e["counterparty"]
            if not isinstance(cp.get("account_id"), str) or not isinstance(cp.get("bank"), str) or not isinstance(cp.get("name"), str):
                raise EngineError(400, "INVALID_FIELD")
            if cp.get("first_seen") is not None:
                try:
                    if date.fromisoformat(cp["first_seen"]).isoformat() != cp["first_seen"]:
                        raise ValueError
                except Exception: raise EngineError(400, "INVALID_FIELD")
        if typ == "BENEFICIARY_ADD":
            b = e["beneficiary"]
            if not all(isinstance(b.get(k), str) for k in ("account_id", "bank", "name")):
                raise EngineError(400, "INVALID_FIELD")
        if typ == "CARD_TXN":
            m = e["merchant"]
            if not all(isinstance(m.get(k), str) for k in ("id", "category", "country")):
                raise EngineError(400, "INVALID_FIELD")

    def _record_history(self, s: Session, e: dict):
        s.history.append(copy.deepcopy(e))

    def _money(self, s: Session, e: dict) -> dict:
        typ, account_id, amount = e["type"], e["account_id"], e["amount"]
        if typ in MONEY_IN:
            s.accounts[account_id]["balance"] += amount
            return self._money_response("APPROVE", ["NONE"], [], [], s.accounts[account_id]["balance"], {}, "Incoming money approved.")

        if account_id in s.frozen:
            return self._money_response("DECLINE", ["ACCOUNT_FROZEN"], [], [], s.accounts[account_id]["balance"], {}, "The account is frozen.")
        if s.accounts[account_id]["balance"] < amount:
            return self._money_response("DECLINE", ["INSUFFICIENT_FUNDS"], [], [], s.accounts[account_id]["balance"], {}, "Insufficient available funds.")

        decision, reasons, matched, freeze, facts = self._evaluate(s, e)
        hour_key = (_ts(e["ts"]).date(), _ts(e["ts"]).hour)
        if decision == "HOLD" and s.holds_used[hour_key] >= s.hold_capacity:
            decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
        actions = []
        if decision == "DECLINE" and freeze:
            s.frozen.add(account_id)
            actions = [{"type": "FREEZE", "account_id": account_id}]
        if decision == "APPROVE":
            s.accounts[account_id]["balance"] -= amount
            self._credit_internal_if_needed(s, e, approved=True)
        elif decision == "HOLD":
            s.accounts[account_id]["balance"] -= amount
            s.holds[e["seq"]] = {"event": copy.deepcopy(e), "amount": amount, "account_id": account_id}
            s.holds_used[hour_key] += 1
        actor = ", ".join(matched) if matched else "default"
        reason_text = ", ".join(reasons)
        fact_text = ", ".join(
            f"{k}={str(v).lower() if isinstance(v, bool) else v}"
            for k, v in facts.items() if v is not None
        )
        explanation = f"{decision} ({reason_text}). Rules: {actor}."
        if fact_text:
            explanation += f" Facts: {fact_text}."
        return self._money_response(decision, reasons, matched, actions, s.accounts[account_id]["balance"], facts, explanation)

    @staticmethod
    def _money_response(decision, reasons, matched, actions, balance, facts, explanation):
        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched,
                "actions": actions, "balance_after": balance, "facts": facts, "explanation": explanation}

    def _credit_internal_if_needed(self, s: Session, e: dict, approved: bool):
        if e["type"] == "TRANSFER" and e.get("rail") == "INTERNAL" and approved:
            target = e["counterparty"]["account_id"]
            s.accounts[target]["balance"] += e["amount"]

    def _analyst_verdict(self, s: Session, e: dict) -> dict:
        hold = s.holds.pop(e["ref_seq"], None)
        if hold:
            if e["verdict"] == "FRAUD":
                s.accounts[hold["account_id"]]["balance"] += hold["amount"]
                original = hold["event"]
                if original["type"] == "TRANSFER":
                    s.confirmed_fraud.add(original["counterparty"]["account_id"])
            else:
                original = hold["event"]
                if original["type"] == "TRANSFER":
                    self._credit_internal_if_needed(s, original, approved=True)
        elif e["verdict"] == "FRAUD":
            original = self._event_by_seq(s, e["ref_seq"])
            if original and original.get("type") == "TRANSFER":
                s.confirmed_fraud.add(original["counterparty"]["account_id"])
        return self._ack()

    def _event_by_seq(self, s: Session, seq: int):
        for e in s.history:
            if e.get("seq") == seq:
                return e
        return None

    def _evaluate(self, s: Session, e: dict):
        facts_needed = ruleset_facts_read(s.rules) if s.rules else set()
        # Event fields can be read by rules but are explicitly not echoed in
        # the response facts object.
        facts = {name: self._fact(s, e, name) for name in sorted(facts_needed)}
        matched, matched_reasons, final = [], [], None
        freeze = False
        if s.rules:
            for rule in s.rules["rules"]:
                if self._condition(rule["when"], facts):
                    matched.append(rule["id"])
                    matched_reasons.append(rule["then"]["reason"])
                    final = rule["then"]
                    if rule["then"].get("decision") == "DECLINE" and rule["then"].get("freeze"):
                        freeze = True
                    if rule["stop"]:
                        break
            if final is None:
                final = {"decision": s.rules["default"]["decision"], "reason": s.rules["default"]["reason"], "freeze": False}
        else:
            final = {"decision": "APPROVE", "reason": "NONE", "freeze": False}
        reasons = matched_reasons if matched else ([final["reason"]] if final["reason"] else ["NONE"])
        reported = {k:v for k,v in facts.items() if not k.startswith("event.")}
        reasons = list(dict.fromkeys(r for r in reasons if r != "NONE")) or ["NONE"]
        return final["decision"], reasons, matched, freeze, reported

    def _condition(self, c: dict, facts: dict) -> bool:
        if "all" in c:
            return all(self._condition(x, facts) for x in c["all"])
        if "any" in c:
            return any(self._condition(x, facts) for x in c["any"])
        if "not" in c:
            return not self._condition(c["not"], facts)
        return self.compare(facts.get(c["fact"]), c["op"], c.get("value"))

    @staticmethod
    def compare(value, op, expected):
        if op == "is_missing":
            return value is None
        if value is None:
            return False
        if op == "eq": return _same(value, expected)
        if op == "neq": return _same(value, expected) is False if type(value) is type(expected) else False
        if op in ("gt", "gte", "lt", "lte"):
            if isinstance(value, bool) or not isinstance(value, int) or not isinstance(expected, int) or isinstance(expected, bool): return False
            return {"gt": value > expected, "gte": value >= expected, "lt": value < expected, "lte": value <= expected}[op]
        if op in ("in", "not_in"):
            result = any(_same(value, x) for x in expected)
            return result if op == "in" else not result
        if op == "contains_any":
            if not isinstance(value, str): return False
            normalize = lambda text: unicodedata.normalize("NFC", text).lower()
            normalized = normalize(value)
            return any(isinstance(x, str) and normalize(x) in normalized for x in expected)
        return False

    def _fact(self, s: Session, e: dict, name: str):
        if name.startswith("event."):
            return _path(e, name[6:])
        if e["type"] not in MONEY_OUT and name.startswith(("txn.", "account.", "counterparty.")):
            return None
        if name == "account.balance":
            return s.accounts[e["account_id"]]["balance"] if e.get("account_id") in s.accounts else None
        now = _ts(e["ts"])
        if name == "txn.hour": return now.hour
        if name == "txn.geo_is_home":
            return e.get("geo") == _path(e, "customer.home_geo") if "geo" in e else None
        if name == "txn.amount_pct_of_monthly_avg":
            return e["amount"] * 100 // max(1, _path(e, "customer.avg_monthly_out")) if "amount" in e else None
        if name == "counterparty.is_new":
            return _path(e, "counterparty.first_seen") is None if e.get("type") == "TRANSFER" else None
        if name == "counterparty.first_seen_days":
            d = _path(e, "counterparty.first_seen")
            return (now.date() - date.fromisoformat(d)).days if d else None
        if name == "counterparty.confirmed_fraud":
            cp = _path(e, "counterparty.account_id")
            return cp in s.confirmed_fraud if e.get("type") == "TRANSFER" else None
        if name == "counterparty.mins_since_beneficiary_add":
            if e.get("type") != "TRANSFER": return None
            customer, cp = _path(e, "customer.id"), _path(e, "counterparty.account_id")
            candidates = [x for x in s.history if x.get("type") == "BENEFICIARY_ADD" and _path(x, "customer.id") == customer and _path(x, "beneficiary.account_id") == cp]
            return _minutes_between(now, max((_ts(x["ts"]) for x in candidates), default=now)) if candidates else None
        if name.startswith("f."):
            return self._feature(s, e, name)
        return None

    def _feature(self, s: Session, event: dict, name: str):
        spec = FEATURES.get(name)
        if spec is None:
            return None
        group = _path(event, spec.key)
        if group is None:
            return None
        now = _ts(event["ts"])
        start = now - timedelta(minutes=spec.window) if spec.window is not None else None
        count = total = 0
        maximum = None
        distinct = set()
        candidates = reversed(s.history)
        if spec.include:
            candidates = chain((event,), candidates)
        for past in candidates:
            stamp = _ts(past["ts"])
            if start is not None and stamp < start:
                break  # history is ordered by seq, hence by ts
            if stamp > now or past["type"] not in spec.types or _path(past, spec.key) != group:
                continue
            if spec.predicate and not spec.predicate(past):
                continue
            value = _path(past, spec.field) if spec.field else None
            if spec.operation == "latest":
                return value
            if spec.operation == "minutes":
                return _minutes_between(now, stamp)
            count += 1
            if value is None:
                continue
            if spec.operation == "distinct":
                distinct.add((type(value), value))
            elif spec.operation == "sum":
                total += value
            elif spec.operation == "max":
                maximum = value if maximum is None else max(value, maximum)
        return {"count": count, "sum": total, "distinct": len(distinct), "max": maximum}.get(spec.operation)
