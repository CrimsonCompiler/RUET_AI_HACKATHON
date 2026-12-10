# Night Watch

Night Watch is a deterministic real-time fraud-rule engine for the Byte City AI Hackathon.

## Technology stack

- Python 3.11+
- Python standard library HTTP server
- JSON-based event and ruleset processing
- Pytest for automated testing
- No database or external AI service required

## How it was built

1. Parse and compile the spoken English rules into a structured rule tree.
2. Validate every incoming event against the API contract.
3. Keep an isolated state for each `session_id`.
4. Buffer out-of-order events and process them by sequence number.
5. Calculate built-in facts and historical features from the session history.
6. Evaluate rules and apply balance, hold, freeze, and analyst-verdict logic.
7. Return the decision synchronously through the HTTP API.
8. Test the parser, ledger, validation, concurrency, ordering, duplicates, and Night 0.

## Project structure

| File or directory | Purpose |
|---|---|
| `app.py` | HTTP server and API endpoints |
| `engine.py` | Session state, rules, features, ledger, and decisions |
| `rule_parser.py` | English rule compiler |
| `Night_Watch_Night_0.json` | Provided practice night |
| `tests/` | Unit, API, and end-to-end tests |

## Run locally

```bash
cd /home/prof3ssor/Work/hakathon/problem_set
python app.py
```

The server listens on port `8080`. Use another port with:

```bash
PORT=8000 python app.py
```

Endpoints:

```text
GET  /health
POST /decide
```

## Test

Install the test dependency if needed:

```bash
python -m pip install pytest
```

Run the complete suite:

```bash
python -m pytest -q --buffered-http
```

Replay the provided Night 0 file against a running service:

```bash
python tests/e2e/replay_night.py \
  --base-url http://localhost:8080 \
  --duplicate-seqs all
```

For deployment, expose the service through a public HTTPS URL and keep one running process for the evaluation period.
