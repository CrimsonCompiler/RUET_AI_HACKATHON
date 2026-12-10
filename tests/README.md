# Test suite for Night Watch

The full plan is in [`TEST_PLAN.md`](./TEST_PLAN.md). The runnable suite implements:

- **L1 unit** — rule compiler fixtures, operators, missing facts, evaluation order, built-in facts and the feature table.
- **L3 API/system** — `/health`, `/decide`, the complete 400/409/422 validation matrix, response shape, the decision pipeline, holds, capacity, freezes, verdicts and the ledger.
- **L4 end-to-end** — Night 0 golden replay, exact duplicate replay, out-of-order waves, gap timeout, stale seqs, concurrent duplicates and session isolation.

## Included artifacts

| File | Purpose |
|---|---|
| `TEST_PLAN.md` | Full test plan: objectives, quality gates, unit cases, API cases, E2E scenarios, traceability, risks. |
| `cases/rule_compilation_cases.json` | 20 English → compiled-AST fixtures. `RC-001..003` are verbatim Night 0 rules. |
| `e2e/replay_night.py` | Runnable Night 0 replay harness (standard library only). Honours `waves`/`ooo` ordering, compares every graded field, checks the 8 s limit, optional duplicate pass. |
| `support.py` | Shared fixtures: live stdlib HTTP service, request helper, event builders, response assertions. |
| `unit/` | Compiler, feature and evaluator tests. |
| `api/` | HTTP validation matrix, contract/response-shape tests, pipeline/ledger/hold/freeze/verdict tests. |
| `api/test_synthetic_cases.py` | 12 additional PDF-derived request/response scenarios. |
| `e2e/` | Night 0 golden replay plus ordering, gap, idempotency and isolation tests. |

## Run the suite

```bash
python -m pytest tests -q
```

Run one layer:

```bash
python -m pytest tests/unit -q
python -m pytest tests/api -q
python -m pytest tests/e2e -q
```

Each API/E2E test starts the real `ThreadingHTTPServer` on an ephemeral port, so no manual process is needed.

In environments that prohibit binding sockets, run `python -m pytest -q --buffered-http` to exercise the same HTTP handler with in-memory request and response streams.

## Run the Night 0 replay against a deployed service

Start the service first (example on port 8000), then:

```bash
python tests/e2e/replay_night.py --base-url http://localhost:8000
```

Exact golden replay with idempotency check:

```bash
python tests/e2e/replay_night.py --base-url http://localhost:8000 --duplicate-seqs all
```

Deployed smoke test before the submission lock:

```bash
python tests/e2e/replay_night.py --base-url https://<your-service> --duplicate-seqs 1,5,6 --verbose
```

Exit code is `0` only when every delivery matches and every duplicate is exact.

## Start the service

```bash
PORT=8000 python app.py
```

`GET /health` returns `{"status":"ok"}`. `POST /decide` accepts one event.

## Ambiguities

The spec has a few under-specified interactions. The suite records the chosen reading of each in `TEST_PLAN.md` §11 (`AMB-01` … `AMB-16`). The main ones:

- multiple non-stop matches: last matching rule's decision wins; `matched_rules` lists every match in evaluation order; `reason_codes` collects matched reasons in order and de-duplicates;
- facts: every enabled rule's non-`event.*` facts are echoed, including rules after a `stop` match;
- hold capacity is per session, per Dhaka hour of the event's `ts`, shared across accounts, and never returns;
- a stored seq always wins over `STALE_SEQ`; only an un-stored, already-passed seq is stale.
