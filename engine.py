"""Night Watch deterministic event engine.

The module is intentionally framework-independent.  ``NightWatch`` exposes a
single ``decide`` method that the HTTP adapter can call and can also be used
directly by tests.
"""
from __future__ import annotations

import copy
import threading
import time
from collections import defaultdict
from datetime import datetime, date
from typing import Any

from rule_parser import Bail, compile_ruleset, ruleset_facts_read


MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY = MONEY_IN | MONEY_OUT
OUTGOING = MONEY_OUT


def _ts(value: str) -> datetime:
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
    return type(a) is type(b) and a == b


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
        self.rules = None
        self.pending: dict[int, dict] = {}
        self.responses: dict[int, tuple[dict, dict, int]] = {}
        self.skipped: set[int] = set()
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
        if event["type"] == "SESSION_START":
            config = event.get("config")
            if not isinstance(config, dict):
                raise EngineError(400, "MISSING_FIELD")
            required_config = ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules")
            if any(k not in config or config[k] is None for k in required_config):
                raise EngineError(400, "MISSING_FIELD")
            if not isinstance(config["accounts"], list) or not config["accounts"]:
                raise EngineError(400, "INVALID_FIELD")
            for account in config["accounts"]:
                if (not isinstance(account, dict) or
                    not all(k in account and account[k] is not None for k in ("account_id", "customer_id", "balance")) or
                    not isinstance(account["account_id"], str) or not isinstance(account["customer_id"], str) or
                    not isinstance(account["balance"], int) or isinstance(account["balance"], bool)):
                    raise EngineError(400, "INVALID_FIELD")
            with self.sessions_lock:
                if sid not in self.sessions:
                    self.sessions[sid] = Session(event)
        with self.sessions_lock:
            session = self.sessions.get(sid)
        if session is None:
            raise EngineError(400, "UNKNOWN_SESSION")

        with session.cv:
            seq = event["seq"]
            if seq in session.responses:
                old, old_payload, old_status = session.responses[seq]
                if old_payload != event:
                    raise EngineError(409, "PAYLOAD_MISMATCH")
                return old_status, copy.deepcopy(old)
            if seq < session.next_seq:
                raise EngineError(409, "STALE_SEQ")
            if seq in session.pending:
                if session.pending[seq] != event:
                    raise EngineError(409, "PAYLOAD_MISMATCH")
            else:
                session.pending[seq] = copy.deepcopy(event)
                session.cv.notify_all()

            deadline = time.monotonic() + self._gap_timeout(session)
            while seq not in session.responses:
                if session.next_seq in session.pending:
                    self._process_next(session)
                    session.cv.notify_all()
                    continue
                if session.pending and min(session.pending) > session.next_seq:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        session.skipped.add(session.next_seq)
                        session.next_seq += 1
                        continue
                    session.cv.wait(timeout=remaining)
                    continue
                # A valid request with a future sequence should normally have
                # a pending entry, but this also protects against spurious wakeups.
                session.cv.wait(timeout=max(0.001, deadline - time.monotonic()))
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
        response, status = self._process(s, event)
        if status == 422:
            # 422 consumes the sequence slot but remains cached for duplicates.
            s.responses[seq] = (copy.deepcopy(response), copy.deepcopy(event), status)
        else:
            s.responses[seq] = (copy.deepcopy(response), copy.deepcopy(event), status)
        s.next_seq += 1

    def _process(self, s: Session, e: dict) -> tuple[dict, int]:
        typ = e["type"]
        if typ == "SESSION_START":
            self._validate_start(s, e)
            try:
                s.rules = compile_ruleset(e["config"]["rules"])
            except (Bail, KeyError, TypeError, ValueError):
                self._record_history(s, e)
                return {"error": "COMPILATION_FAILED"}, 422
            self._record_history(s, e)
            return self._ack(), 200

        self._validate_event(s, e)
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

    def _validate_start(self, s: Session, e: dict):
        if e["seq"] != 1 or not isinstance(e.get("config"), dict):
            raise EngineError(400, "INVALID_FIELD")
        c = e["config"]
        required = ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules")
        if any(k not in c or c[k] is None for k in required):
            raise EngineError(400, "MISSING_FIELD")

    def _validate_event(self, s: Session, e: dict):
        typ = e["type"]
        known = {"ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN",
                 "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT",
                 "SESSION_END", "SIM_SWAP", "TRANSFER"}
        if typ not in known:
            raise EngineError(400, "UNKNOWN_TYPE")
        required = {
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
        for key in required[typ]:
            if key not in e or e[key] is None:
                raise EngineError(400, "MISSING_FIELD")
        if "customer" in required[typ]:
            customer = e["customer"]
            customer_keys = ("id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo")
            if not isinstance(customer, dict) or any(k not in customer or customer[k] is None for k in customer_keys):
                raise EngineError(400, "MISSING_FIELD")
        if typ == "TRANSFER":
            cp = e["counterparty"]
            if not isinstance(cp, dict) or any(k not in cp for k in ("account_id", "bank", "name", "first_seen")):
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
        if typ == "ANALYST_VERDICT" and e["ref_seq"] >= e["seq"]:
            raise EngineError(400, "INVALID_FIELD")
        self._validate_types(e, typ)
        if typ in MONEY:
            if not isinstance(e["amount"], int) or isinstance(e["amount"], bool) or e["amount"] <= 0:
                raise EngineError(400, "INVALID_FIELD")
            if e["account_id"] not in s.accounts:
                raise EngineError(400, "UNKNOWN_ACCOUNT")
            if typ == "TRANSFER" and e.get("rail") == "INTERNAL":
                cp = e.get("counterparty") or {}
                if cp.get("account_id") not in s.accounts:
                    raise EngineError(400, "UNKNOWN_ACCOUNT")
        if typ == "ANALYST_VERDICT":
            if not isinstance(e["ref_seq"], int) or e["ref_seq"] < 1 or e["verdict"] not in ("FRAUD", "LEGIT"):
                raise EngineError(400, "INVALID_FIELD")

    @staticmethod
    def _validate_types(e: dict, typ: str):
        c = e.get("customer")
        if c is not None:
            if not isinstance(c.get("id"), str) or c.get("segment") not in {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}:
                raise EngineError(400, "INVALID_FIELD")
            if c.get("age_band") not in {"18-25", "26-35", "36-45", "46-59", "60+"}:
                raise EngineError(400, "INVALID_FIELD")
            for key in ("account_age_days", "last_active_days", "avg_monthly_out"):
                if not isinstance(c.get(key), int) or isinstance(c.get(key), bool) or c[key] < 0:
                    raise EngineError(400, "INVALID_FIELD")
            if not isinstance(c.get("home_geo"), str):
                raise EngineError(400, "INVALID_FIELD")
        for key in ("account_id", "device_id", "geo", "agent_id", "card_id", "biller_category", "source", "source_country", "method"):
            if key in e and not isinstance(e[key], str):
                raise EngineError(400, "INVALID_FIELD")
        if "memo" in e and e["memo"] is not None and not isinstance(e["memo"], str):
            raise EngineError(400, "INVALID_FIELD")
        if typ == "TRANSFER":
            cp = e["counterparty"]
            if not isinstance(cp.get("account_id"), str) or not isinstance(cp.get("bank"), str) or not isinstance(cp.get("name"), str):
                raise EngineError(400, "INVALID_FIELD")
            if cp.get("first_seen") is not None:
                try: date.fromisoformat(cp["first_seen"])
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
            response = self._money_response("APPROVE", ["NONE"], [], [], s.accounts[account_id]["balance"], {}, "Incoming money approved.")
            if typ == "TRANSFER":
                self._credit_internal_if_needed(s, e, approved=True)
            return response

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
        actor = matched[-1] if matched else "default"
        reason_text = reasons[0] if reasons else "NONE"
        fact_text = ", ".join(
            f"{k}={str(v).lower() if isinstance(v, bool) else v}"
            for k, v in facts.items() if v is not None
        )
        explanation = f"{decision} by {actor} ({reason_text}); facts: {fact_text}."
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
        facts = {name: self._fact(s, e, name) for name in facts_needed if not name.startswith("event.")}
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
        return final["decision"], reasons, matched, freeze, facts

    def _condition(self, c: dict, facts: dict) -> bool:
        if "all" in c:
            return all(self._condition(x, facts) for x in c["all"])
        if "any" in c:
            return any(self._condition(x, facts) for x in c["any"])
        if "not" in c:
            return not self._condition(c["not"], facts)
        value = facts.get(c["fact"])
        op, expected = c["op"], c.get("value")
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
            normalized = value.casefold()
            return any(isinstance(x, str) and x.casefold() in normalized for x in expected)
        return False

    def _fact(self, s: Session, e: dict, name: str):
        if name.startswith("event."):
            return _path(e, name[6:])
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

    def _earlier(self, s: Session, e: dict, minutes: int, types: set[str], key=None, include=False):
        now = _ts(e["ts"])
        result = [x for x in s.history if x.get("type") in types and _ts(x["ts"]) >= now - __import__('datetime').timedelta(minutes=minutes)]
        if key:
            result = [x for x in result if key(x) is not None and key(x) == key(e)]
        if include and e.get("type") in types and (not key or key(e) is not None):
            result.append(e)
        return result

    def _feature(self, s: Session, e: dict, name: str):
        typ, customer, account = e.get("type"), _path(e, "customer.id"), e.get("account_id")
        card, device, cp = e.get("card_id"), e.get("device_id"), _path(e, "counterparty.account_id")
        if name == "f.cust_amt_60m":
            return sum(x["amount"] for x in self._earlier(s, e, 60, {"TRANSFER", "LOGIN"}, lambda x: _path(x, "customer.id")) if isinstance(x.get("amount"), int)) if customer is not None else None
        if name == "f.failed_25m": return sum(1 for x in self._earlier(s,e,25,{"LOGIN"},lambda x:_path(x,"customer.id")) if x.get("success") is False)
        if name.startswith("f.failed_logins_"):
            w = int(name.split("_")[-1][:-1]); return sum(1 for x in self._earlier(s,e,w,{"LOGIN"},lambda x:_path(x,"customer.id")) if x.get("success") is False)
        if name == "f.dev_fail_30m": return sum(1 for x in self._earlier(s,e,30,{"LOGIN"},lambda x:x.get("device_id")) if x.get("success") is False) if device is not None else None
        if name == "f.devices_60m": return len({x.get("device_id") for x in self._earlier(s,e,60,{"LOGIN"},lambda x:_path(x,"customer.id"))})
        if name == "f.dev_people_60m": return len({(_path(x,"customer.id"),type(_path(x,"customer.id"))) for x in self._earlier(s,e,60,{"LOGIN","TRANSFER"},lambda x:x.get("device_id"))})
        if name == "f.dev_big_60m": return sum(1 for x in self._earlier(s,e,60,{"TRANSFER","MFS_CASHOUT"},lambda x:x.get("device_id")) if x.get("amount",0)>=10000)
        if name.startswith("f.out_count_") or name == "f.out_cnt_60m":
            w = 60 if name == "f.out_cnt_60m" else int(name.split("_")[-1][:-1]); return len(self._earlier(s,e,w,OUTGOING,lambda x:x.get("account_id")))
        if name.startswith("f.out_sum_"):
            inc = name.endswith("_inc"); w = 30 if inc else int(name.split("_")[-1][:-1]); return sum(x.get("amount",0) for x in self._earlier(s,e,w,OUTGOING,lambda x:x.get("account_id"),inc))
        if name == "f.out_new_sum_90m": return sum(x.get("amount",0) for x in self._earlier(s,e,90,{"TRANSFER"},lambda x:x.get("account_id")) if _path(x,"counterparty.first_seen") is None)
        if name == "f.tr_max_60m":
            xs = [x.get("amount") for x in self._earlier(s,e,60,{"TRANSFER"},lambda x:x.get("account_id")) if isinstance(x.get("amount"),int)]; return max(xs) if xs else None
        if name in {"f.card_cnt_5m","f.card_count_10m","f.card_txn_15m","f.card_30m","f.small_card_10m","f.card_max_30m","f.card_max_120m"}:
            w = {"f.card_cnt_5m":5,"f.card_count_10m":10,"f.card_txn_15m":15,"f.card_30m":30,"f.small_card_10m":10,"f.card_max_30m":30,"f.card_max_120m":120}[name]
            xs = self._earlier(s,e,w,{"CARD_TXN"},lambda x:x.get("card_id"),name == "f.card_max_120m")
            if name == "f.small_card_10m": return sum(1 for x in xs if x.get("amount",0)<=100)
            if "max" in name: return max((x.get("amount") for x in xs), default=None)
            return len(xs)
        if name == "f.bills_20m": return len(self._earlier(s,e,20,{"BILL_PAY"},lambda x:x.get("account_id")))
        if name in {"f.cashouts_10m","f.cash_count_60m","f.cash_max_45m","f.agents_90m"}:
            w = {"f.cashouts_10m":10,"f.cash_count_60m":60,"f.cash_max_45m":45,"f.agents_90m":90}[name]
            key = (lambda x:x.get("account_id")) if name != "f.cash_count_60m" else (lambda x:_path(x,"customer.id"))
            xs = self._earlier(s,e,w,{"MFS_CASHOUT"},key,name == "f.agents_90m")
            if name == "f.cash_max_45m": return max((x.get("amount") for x in xs), default=None)
            if name == "f.agents_90m": return len({x.get("agent_id") for x in xs})
            return len(xs)
        if name in {"f.cp_senders_30m","f.payers_60m","f.senders_15m","f.senders_to_cp_60m"}:
            w = {"f.cp_senders_30m":30,"f.payers_60m":60,"f.senders_15m":15,"f.senders_to_cp_60m":60}[name]
            inc = name in {"f.cp_senders_30m","f.senders_15m","f.senders_to_cp_60m"}
            xs = self._earlier(s,e,w,{"TRANSFER"},lambda x:_path(x,"counterparty.account_id"),inc)
            return len({(x.get("account_id"),type(x.get("account_id"))) for x in xs})
        if name in {"f.mins_since_sim_swap","f.mins_since_fail","f.mins_since_login","f.mins_since_reset","f.mins_since_device_change","f.mins_since_out"}:
            types = {"f.mins_since_sim_swap":{"SIM_SWAP"},"f.mins_since_fail":{"LOGIN"},"f.mins_since_login":{"LOGIN"},"f.mins_since_reset":{"PASSWORD_RESET"},"f.mins_since_device_change":{"DEVICE_CHANGE"},"f.mins_since_out":OUTGOING}[name]
            xs = [x for x in s.history if x.get("type") in types and
                  ((_path(x, "customer.id") == customer) if name != "f.mins_since_out" else x.get("account_id") == account)]
            if name == "f.mins_since_fail": xs = [x for x in xs if x.get("success") is False]
            if name == "f.mins_since_login": xs = [x for x in xs if x.get("success") is True]
            if not xs: return None
            return _minutes_between(_ts(e["ts"]), _ts(max(xs,key=lambda x:_ts(x["ts"]))['ts']))
        if name in {"f.last_memo","f.last_out_memo","f.last_reset_method","f.new_device"}:
            types = {"f.last_memo":{"TRANSFER"},"f.last_out_memo":{"TRANSFER","MFS_CASHOUT"},"f.last_reset_method":{"PASSWORD_RESET"},"f.new_device":{"DEVICE_CHANGE"}}[name]
            xs = [x for x in s.history if x.get("type") in types and _path(x,"customer.id") == customer and x.get("account_id",account)==account]
            if name == "f.new_device": xs = [x for x in xs if x.get("new_device_id") is not None]
            if name in {"f.last_memo","f.last_out_memo"}: xs = [x for x in xs if x.get("memo") is not None]
            if name == "f.last_reset_method": xs = [x for x in xs if x.get("method") is not None]
            if not xs: return None
            x = max(xs,key=lambda x:_ts(x["ts"]))
            return {"f.last_memo":x.get("memo"),"f.last_out_memo":x.get("memo"),"f.last_reset_method":x.get("method"),"f.new_device":x.get("new_device_id")}[name]
        return None
