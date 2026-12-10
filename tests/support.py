"""Shared helpers for the Night Watch test suite (standard library only)."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import httpx
import uvicorn

from app import create_app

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
        listener = socket.socket()
        try:
            listener.bind(("127.0.0.1", 0))
        except OSError:
            listener.close()
            raise
        self.base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        self.server = uvicorn.Server(uvicorn.Config(create_app(), log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [listener]}, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 5
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() >= deadline:
                self.close()
                listener.close()
                raise RuntimeError("Uvicorn did not start")
            time.sleep(0.01)

    def close(self):
        self.server.should_exit = True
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
    """Exercise the ASGI application without a TCP listener."""

    base_url = "http://buffered.test"

    def __init__(self):
        self.app = create_app()

    def close(self):
        pass

    def request(self, method, path, payload=None, *, raw=None, timeout=10.0):
        data = raw if raw is not None else json.dumps(payload)
        start = time.monotonic()
        async def send():
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url=self.base_url) as client:
                request = asyncio.create_task(
                    client.request(method, path, content=data, headers={"Content-Type": "application/json"})
                )
                # Restricted sandboxes can suppress the loop's socket wakeups.
                deadline = time.monotonic() + timeout
                while not request.done() and time.monotonic() < deadline:
                    await asyncio.wait({request}, timeout=0.01)
                if not request.done():
                    request.cancel()
                    raise TimeoutError(path)
                return request.result()

        result = asyncio.run(send())
        return Response(result.status_code, result.json(), time.monotonic() - start, result.headers["Content-Type"])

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
