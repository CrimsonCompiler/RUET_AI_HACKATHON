"""Shared helpers for the Night Watch test suite (standard library only)."""

from __future__ import annotations

import json
from io import BytesIO
import socket
import threading
import time
import urllib.error
import urllib.request

from engine import NightWatch
from app import Handler, NightWatchHTTPServer

REPO_ROOT = None  # set by conftest

DEFAULT_TS = "2026-12-10T22:00:00+06:00"
DEFAULT_RECEIVED = "2026-12-10T22:00:00+06:00"
DEFAULT_ACCOUNT = "A-1"
DEFAULT_CUSTOMER = "C-1"

CUSTOMER = {
    "id": DEFAULT_CUSTOMER,
    "segment": "SALARIED",
    "age_band": "26-35",
    "account_age_days": 1000,
    "last_active_days": 1,
    "avg_monthly_out": 20000,
    "home_geo": "Dhaka",
}


def customer(**overrides):
    data = dict(CUSTOMER)
    data.update(overrides)
    return data


def ts(minute: int = 0, second: int = 0, hour: int = 22) -> str:
    return f"2026-12-10T{hour:02d}:{minute:02d}:{second:02d}+06:00"


def envelope(seq, event_type, *, session_id="S-TEST", minute=0, hour=22, **fields):
    event = {
        "session_id": session_id,
        "seq": seq,
        "type": event_type,
        "ts": ts(minute=minute, hour=hour),
        "received_at": ts(minute=minute, hour=hour),
    }
    event.update(fields)
    return event


def account(account_id=DEFAULT_ACCOUNT, customer_id=DEFAULT_CUSTOMER, balance=100000):
    return {
        "account_id": account_id,
        "customer_id": customer_id,
        "balance": balance,
    }


def ruleset(rules=None, *, version="T-1", decision="APPROVE", reason="NONE", default=None):
    default_block = default or {"decision": decision, "reason": reason}
    return {
        "version": version,
        "default": default_block,
        "rules": list(rules or []),
    }


def rule(rule_id, text, *, priority=10, enabled=True):
    return {
        "id": rule_id,
        "priority": priority,
        "enabled": enabled,
        "text": text,
    }


def config(
    *,
    accounts=None,
    rules=None,
    hold_capacity_per_hour=100,
    gap_timeout_ms=300,
    night_start="2026-12-10T18:00:00+06:00",
    night_end="2026-12-11T06:00:00+06:00",
):
    return {
        "night_start": night_start,
        "night_end": night_end,
        "hold_capacity_per_hour": hold_capacity_per_hour,
        "gap_timeout_ms": gap_timeout_ms,
        "accounts": list(accounts) if accounts is not None else [account()],
        "rules": rules if rules is not None else ruleset(),
    }


def session_start(
    seq=1,
    *,
    session_id="S-TEST",
    cfg=None,
    minute=0,
    hour=22,
):
    return envelope(
        seq,
        "SESSION_START",
        session_id=session_id,
        minute=minute,
        hour=hour,
        config=cfg if cfg is not None else config(),
    )


def session_end(seq, *, session_id="S-TEST", minute=None, hour=22):
    if minute is None:
        minute = seq
    return envelope(seq, "SESSION_END", session_id=session_id, minute=minute, hour=hour)


def transfer(
    seq,
    amount,
    *,
    session_id="S-TEST",
    account_id=DEFAULT_ACCOUNT,
    rail="NPSB",
    device_id="D-1",
    geo="Dhaka",
    counterparty=None,
    memo=None,
    minute=None,
    hour=22,
    cust=None,
):
    if minute is None:
        minute = seq
    if counterparty is None:
        counterparty = {
            "account_id": "X-1",
            "bank": "Other Bank",
            "name": "Payee",
            "first_seen": None,
        }
    fields = {
        "customer": cust or customer(),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": device_id,
        "geo": geo,
        "counterparty": counterparty,
    }
    if memo is not None:
        fields["memo"] = memo
    return envelope(
        seq, "TRANSFER", session_id=session_id, minute=minute, hour=hour, **fields
    )


def money_event(
    seq,
    event_type,
    amount,
    *,
    session_id="S-TEST",
    account_id=DEFAULT_ACCOUNT,
    minute=None,
    hour=22,
    cust=None,
    **fields,
):
    if minute is None:
        minute = seq
    payload = {
        "customer": cust or customer(),
        "account_id": account_id,
        "amount": amount,
    }
    payload.update(fields)
    return envelope(
        seq, event_type, session_id=session_id, minute=minute, hour=hour, **payload
    )


def login(
    seq,
    *,
    success=True,
    device_id="D-1",
    geo="Dhaka",
    session_id="S-TEST",
    minute=None,
    hour=22,
    cust=None,
):
    if minute is None:
        minute = seq
    return envelope(
        seq,
        "LOGIN",
        session_id=session_id,
        minute=minute,
        hour=hour,
        customer=cust or customer(),
        device_id=device_id,
        geo=geo,
        success=success,
    )


def sim_swap(seq, *, session_id="S-TEST", minute=None, hour=22, cust=None):
    if minute is None:
        minute = seq
    return envelope(
        seq,
        "SIM_SWAP",
        session_id=session_id,
        minute=minute,
        hour=hour,
        customer=cust or customer(),
    )


def rules_update(seq, rules, *, session_id="S-TEST", minute=None, hour=22):
    if minute is None:
        minute = seq
    return envelope(
        seq, "RULES_UPDATE", session_id=session_id, minute=minute, hour=hour, rules=rules
    )


def analyst_verdict(
    seq, ref_seq, verdict, *, session_id="S-TEST", minute=None, hour=22
):
    if minute is None:
        minute = seq
    return envelope(
        seq,
        "ANALYST_VERDICT",
        session_id=session_id,
        minute=minute,
        hour=hour,
        ref_seq=ref_seq,
        verdict=verdict,
    )


class LiveService:
    """Run the real HTTP handler on an ephemeral port for a test."""

    def __init__(self):
        handler = type("TestHandler", (Handler,), {"service": NightWatch()})
        self.httpd = NightWatchHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.httpd.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.service = handler.service

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, payload=None, *, raw=None, timeout=10.0):
        url = self.base_url + path
        data = None
        headers = {"Accept": "application/json"}
        if raw is not None:
            data = raw if isinstance(raw, bytes) else raw.encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
                status = response.status
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as error:
            body = error.read()
            status = error.code
            content_type = error.headers.get("Content-Type", "")
        elapsed = time.perf_counter() - started
        try:
            parsed = json.loads(body.decode("utf-8"))
        except Exception:
            parsed = body.decode("utf-8", errors="replace")
        return Response(status, parsed, elapsed, content_type)

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, payload, **kwargs):
        return self.request("POST", "/decide", payload, **kwargs)


class Response:
    def __init__(self, status, body, elapsed, content_type):
        self.status = status
        self.body = body
        self.elapsed = elapsed
        self.content_type = content_type

    def __repr__(self):
        return f"Response(status={self.status!r}, body={self.body!r})"


class BufferedService(LiveService):
    """Exercise request parsing, handler, and response framing without a TCP listener."""

    def __init__(self):
        self.handler = type("BufferedHandler", (Handler,), {"service": NightWatch()})
        self.base_url = "http://buffered.test"

    def request(self, method, path, payload=None, *, raw=None, timeout=10.0):
        data = raw if raw is not None else json.dumps(payload)
        if isinstance(data, str):
            data = data.encode()
        headers = (f"{method} {path} HTTP/1.1\r\nHost: buffered.test\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n")
        handler = self.handler.__new__(self.handler)
        handler.rfile = BytesIO(headers.encode() + data)
        handler.wfile = BytesIO()
        start = time.monotonic()
        handler.handle()
        head, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        lines = head.decode().splitlines()
        headers = dict(line.split(": ", 1) for line in lines[1:])
        assert len(body) == int(headers["Content-Length"])
        return Response(int(lines[0].split()[1]), json.loads(body), time.monotonic() - start, headers["Content-Type"])

    def replay_request(self, base_url, method, path, payload=None, timeout=10.0):
        response = self.request(method, path, payload, timeout=timeout)
        return response.status, response.body, response.elapsed


def assert_ack(response):
    assert response.status == 200, response
    assert response.body == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }, response.body


def assert_error(response, status, code):
    assert response.status == status, response
    assert response.body == {"error": code}, response.body
