# Night Watch

Deterministic real-time fraud decision engine built for the Byte City AI Hackathon.

Night Watch receives financial events, evaluates natural-language fraud rules, maintains session state, and returns an immediate decision through an HTTP API.

## Features

- English rule parsing and compilation
- Approve, hold, and decline decisions
- Account freezes and hold-capacity limits
- Balance and internal-transfer ledger handling
- Analyst fraud/legitimate verdicts
- Out-of-order event buffering and sequence validation
- Exact duplicate replay responses
- Built-in facts and historical transaction features

## Technology Stack

- Python 3.11+
- FastAPI served by Uvicorn
- JSON request/response format
- Pytest test suite
- No database or external service required

## Project Structure

```text
.
├── app.py                         # HTTP server and API endpoints
├── engine.py                      # Session state, ledger, features, decisions
├── rule_parser.py                 # English rule compiler
├── Night_Watch_Night_0.json       # Provided reference test data
├── requirements.txt               # Deployment and test dependencies
└── tests/
    ├── api/                       # API and scenario tests
    ├── unit/                      # Parser, evaluator, and feature tests
    └── e2e/                       # Night 0 replay and ordering tests
```

## How It Works

1. `POST /decide` receives one event.
2. The event is validated against the API contract.
3. Events are ordered by `session_id` and `seq`.
4. Session history is used to calculate facts and features.
5. Enabled rules are evaluated in priority order.
6. The ledger applies balances, holds, freezes, and verdicts.
7. A deterministic JSON response is returned.

## Run Locally

```bash
git clone https://github.com/CrimsonCompiler/RUET_AI_HACKATHON.git
cd RUET_AI_HACKATHON
python -m pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8080
```

The service starts on port `8080`.

To use another port:

```bash
uvicorn app:app --host 0.0.0.0 --port 8000
```

Health check:

```bash
curl http://localhost:8080/health
```

## API

Endpoint:

```text
POST /decide
Content-Type: application/json
```

The endpoint accepts one event at a time. A money event returns fields such as `decision`, `reason_codes`, `matched_rules`, `actions`, `balance_after`, `facts`, and `explanation`.

## Test

Run the full suite:

```bash
python -m pytest -q --buffered-http
```

Run the newly added synthetic scenarios:

```bash
python -m pytest -q --buffered-http tests/api/test_synthetic_cases.py
```

Replay Night 0 against a running service:

```bash
python tests/e2e/replay_night.py \
  --base-url http://localhost:8080 \
  --duplicate-seqs all
```

## Deployment on Render

Use these settings:

```text
Build Command: pip install -r requirements.txt
Start Command: uvicorn app:app --host 0.0.0.0 --port $PORT
```

Run one worker on one instance because session state lives in memory. Requests run concurrently within that worker, and the engine coordinates events for each session.
