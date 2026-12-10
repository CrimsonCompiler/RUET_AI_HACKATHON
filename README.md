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

Set `PORT` in the deployment platform and update `app.py` if the host does
not route traffic to port 8080.

## Test

```bash
python -m unittest -v
```

The implementation is dependency-free and uses Python's standard library.
