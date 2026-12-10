#!/usr/bin/env python3
"""
Replay a recorded Night Watch night (for example Night 0 / P-03) against a
running service, honouring the delivery waves, and compare every response with
the recorded expected status + body.

Usage:
    python tests/e2e/replay_night.py --base-url http://localhost:8000
    python tests/e2e/replay_night.py --base-url https://my-service.example
    python tests/e2e/replay_night.py --base-url http://localhost:8000 \
        --night problem_set/Night_Watch_Night_0.json --duplicate-seqs 1,5,6

The script uses only the Python standard library.
Exit code 0 = every checked response matched, 1 = at least one mismatch.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Recorded expected bodies are graded field-by-field. These are the fields that
# the problem statement says are compared.
GRADED_BODY_FIELDS = (
    "decision",
    "reason_codes",
    "matched_rules",
    "actions",
    "balance_after",
    "facts",
)

# Errors are compared as status + {"error": CODE}.
ERROR_STATUSES = (400, 409, 422)


def parse_json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return raw.decode("utf-8", errors="replace")


def http_json(base_url: str, method: str, path: str, payload=None, timeout: float = 12.0):
    """Return (status, body, elapsed_seconds). status 0 means transport failure."""
    url = base_url.rstrip("/") + path
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, parse_json(raw), time.perf_counter() - started
    except urllib.error.HTTPError as error:
        raw = error.read()
        return error.code, parse_json(raw), time.perf_counter() - started
    except Exception as error:  # timeout, connection refused, DNS, TLS ...
        return 0, {"error": "TRANSPORT", "detail": str(error)}, time.perf_counter() - started


def wait_for_health(base_url: str, timeout_seconds: int, verbose: bool) -> bool:
    deadline = time.time() + timeout_seconds
    attempt = 0
    while time.time() < deadline:
        attempt += 1
        status, body, elapsed = http_json(base_url, "GET", "/health", timeout=5.0)
        if status == 200 and isinstance(body, dict) and body.get("status") == "ok":
            if verbose or attempt > 1:
                print(f"health: ok after {attempt} attempt(s), {elapsed * 1000:.0f} ms")
            return True
        if verbose:
            print(f"health: attempt {attempt}: status={status} body={body!r}")
        time.sleep(1.0)
    return False


def find_wave_order(night: dict, block: int) -> list[int]:
    """Best-effort lookup of a recorded out-of-order block's send order."""
    waves = night.get("waves") or []
    if 0 <= block < len(waves) and waves[block].get("kind") == "ooo":
        return list(waves[block].get("order") or [])
    # Fallback: the first ooo wave.
    for wave in waves:
        if wave.get("kind") == "ooo":
            return list(wave.get("order") or [])
    return []


def build_steps(night: dict) -> list[list[dict]]:
    """
    Turn the delivery list into send steps.

    - wave "seq": one delivery per step, sent after the previous response.
    - wave "ooo": all deliveries of one block are sent inside the same step,
      in the order recorded in `waves[*].order`, with a stagger of <= 100 ms.
    """
    deliveries = night.get("deliveries") or []
    blocks: dict[int, list[dict]] = {}
    for delivery in deliveries:
        if delivery.get("wave") == "ooo":
            blocks.setdefault(int(delivery.get("block", 0)), []).append(delivery)

    steps: list[list[dict]] = []
    seen_blocks: set[int] = set()
    for delivery in deliveries:
        if delivery.get("wave") != "ooo":
            steps.append([delivery])
            continue

        block = int(delivery.get("block", 0))
        if block in seen_blocks:
            continue
        seen_blocks.add(block)

        members = blocks[block]
        order = find_wave_order(night, block)
        if order:
            position = {seq: index for index, seq in enumerate(order)}
            members = sorted(members, key=lambda item: position.get(item["event"]["seq"], 10**9))
        steps.append(members)

    return steps


def compare_response(expected: dict, actual_status, actual_body) -> list[str]:
    """Compare one recorded delivery with one live response. Returns error strings."""
    errors: list[str] = []
    expected_status = expected.get("status")
    if actual_status != expected_status:
        errors.append(f"status: expected {expected_status}, got {actual_status}")

    expected_body = expected.get("body")
    if expected_status in ERROR_STATUSES:
        want = expected_body.get("error") if isinstance(expected_body, dict) else expected_body
        got = actual_body.get("error") if isinstance(actual_body, dict) else actual_body
        if got != want:
            errors.append(f"error: expected {want!r}, got {got!r}")
        return errors

    if not isinstance(actual_body, dict):
        errors.append(f"body: expected a JSON object, got {type(actual_body).__name__}: {actual_body!r}")
        return errors

    if not isinstance(expected_body, dict):
        if actual_body != expected_body:
            errors.append(f"body: expected {expected_body!r}, got {actual_body!r}")
        return errors

    for field in GRADED_BODY_FIELDS:
        if field not in expected_body:
            # balance_after is optional/null for non-money events; facts may be
            # omitted or {} for events that did not reach the rule engine.
            if field == "balance_after" and actual_body.get(field) is not None:
                errors.append(f"balance_after: expected null/omitted, got {actual_body.get(field)!r}")
            continue
        want = expected_body[field]
        got = actual_body.get(field)
        if got != want:
            errors.append(f"{field}: expected {want!r}, got {got!r}")

    return errors


def send_single(base_url: str, delivery: dict, timeout: float):
    event = delivery["event"]
    return delivery, *http_json(base_url, "POST", "/decide", event, timeout=timeout)


def send_step(base_url: str, step: list[dict], timeout: float):
    """Send one step. Blocks overlap inside 100 ms; seq steps are single."""
    if len(step) == 1:
        return [send_single(base_url, step[0], timeout)]

    # Out-of-order wave: at most 100 ms of stagger between requests.
    def staggered(index_and_delivery):
        index, delivery = index_and_delivery
        time.sleep(index * 0.05)
        return send_single(base_url, delivery, timeout)

    with ThreadPoolExecutor(max_workers=len(step)) as pool:
        return list(pool.map(staggered, enumerate(step)))


def main(argv: list[str] | None = None) -> int:
    default_night = Path(__file__).resolve().parents[2] / "Night_Watch_Night_0.json"
    parser = argparse.ArgumentParser(description="Replay a Night Watch recorded night.")
    parser.add_argument("--base-url", required=True, help="Base URL, e.g. http://localhost:8000")
    parser.add_argument("--night", default=str(default_night), help="Path to the recorded night JSON")
    parser.add_argument("--health-timeout", type=int, default=90, help="Seconds to wait for GET /health")
    parser.add_argument("--request-timeout", type=float, default=12.0, help="HTTP client timeout in seconds")
    parser.add_argument(
        "--duplicate-seqs",
        default="",
        help="Comma separated seq values to resend after the night (empty = none, 'all' = every stored seq)",
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    night_path = Path(args.night)
    if not night_path.exists():
        print(f"error: night file not found: {night_path}", file=sys.stderr)
        return 2
    night = json.loads(night_path.read_text(encoding="utf-8"))
    deliveries = night.get("deliveries") or []

    print(f"night={night.get('night')} deliveries={len(deliveries)} base_url={args.base_url}")
    print(f"saved_reference={night.get('saved_reference')} saved_if_answered={night.get('saved_if_answered')}")

    if not wait_for_health(args.base_url, args.health_timeout, args.verbose):
        print(f"FAIL health: GET /health did not return 200 {{\"status\":\"ok\"}} in {args.health_timeout}s")
        return 1

    first_responses: dict[int, tuple] = {}
    failures = 0
    checked = 0
    slow = 0
    started_night = time.perf_counter()

    for step in build_steps(night):
        results = send_step(args.base_url, step, args.request_timeout)
        for delivery, status, body, elapsed in results:
            event = delivery["event"]
            seq = event.get("seq")
            errors = compare_response(delivery, status, body)
            checked += 1
            if errors:
                failures += 1
                label = "FAIL"
            else:
                label = "PASS"

            if elapsed > 8.0:
                slow += 1
                errors.append(f"timing: {elapsed:.2f}s exceeds the 8s /decide limit")
                failures += 1
                label = "FAIL"

            decision = body.get("decision") if isinstance(body, dict) else body
            print(
                f"{label} seq={seq:<3} type={event.get('type'):<16} "
                f"status={status} decision={decision!r} ({elapsed * 1000:.0f} ms)"
            )
            if args.verbose or errors:
                for error in errors:
                    print(f"      - {error}")

            first_responses[seq] = (delivery, status, body)

    elapsed_night = time.perf_counter() - started_night
    print(
        f"\nreplay: {checked - failures}/{checked} deliveries matched "
        f"in {elapsed_night:.2f}s (slow >8s: {slow})"
    )

    # ---------------------------------------------------------------- duplicates
    duplicate_checked = 0
    duplicate_failures = 0
    raw_duplicate_spec = (args.duplicate_seqs or "").strip()
    if raw_duplicate_spec:
        if raw_duplicate_spec.lower() == "all":
            duplicate_seqs = sorted(first_responses)
        else:
            duplicate_seqs = [int(part) for part in raw_duplicate_spec.split(",") if part.strip()]

        print(f"\nduplicates: resending seq {duplicate_seqs}")
        for seq in duplicate_seqs:
            if seq not in first_responses:
                print(f"FAIL duplicate seq={seq}: seq was never answered in this replay")
                duplicate_failures += 1
                continue
            delivery, first_status, first_body = first_responses[seq]
            status, body, elapsed = http_json(
                args.base_url, "POST", "/decide", delivery["event"], timeout=args.request_timeout
            )
            duplicate_checked += 1
            errors = []
            if status != first_status:
                errors.append(f"status: first answer {first_status}, duplicate {status}")
            if body != first_body:
                errors.append(f"body differs from first answer: first={first_body!r} duplicate={body!r}")
            if elapsed > 8.0:
                errors.append(f"timing: {elapsed:.2f}s exceeds the 8s limit")
            if errors:
                duplicate_failures += 1
                print(f"FAIL duplicate seq={seq} ({elapsed * 1000:.0f} ms)")
                for error in errors:
                    print(f"      - {error}")
            else:
                print(f"PASS duplicate seq={seq} returned the exact first answer ({elapsed * 1000:.0f} ms)")

    total_failures = failures + duplicate_failures
    print(
        f"\nsummary: deliveries={checked} delivery_failures={failures} "
        f"duplicates={duplicate_checked} duplicate_failures={duplicate_failures}"
    )
    if total_failures:
        print("RESULT: FAIL")
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
