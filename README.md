# Night Watch

Deterministic implementation of the Byte City Night Watch preliminary.

## Run

```bash
python app.py
```

The service listens on port `8080` and exposes:

```text
GET  /health
POST /decide
```

Set `PORT` to select a different port. Run one threaded process per deployment so all requests for a session share the same in-memory ledger.

## Test

```bash
python -m pytest -q
```

The service uses Python's standard library. The full test suite requires pytest and permission to bind a loopback socket.
