"""FastAPI adapter for the Night Watch engine."""
import json
import os

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from engine import EngineError, NightWatch


def reject_constant(value: str):
    raise ValueError(value)


def create_app() -> FastAPI:
    service = NightWatch()
    api = FastAPI(title="Night Watch", redirect_slashes=False)

    @api.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if exc.status_code == 404:
            return JSONResponse({"error": "NOT_FOUND"}, status_code=404)
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    @api.get("/health")
    async def health():
        return {"status": "ok"}

    @api.post("/decide")
    async def decide(request: Request):
        try:
            event = json.loads(await request.body(), parse_constant=reject_constant)
            if not isinstance(event, dict):
                raise ValueError
        except (ValueError, UnicodeError):
            return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)

        try:
            # Sequence gaps can block the synchronous engine. Keep those waits off the event loop.
            status, body = await run_in_threadpool(service.decide_with_status, event)
            return JSONResponse(body, status_code=status)
        except EngineError as exc:
            return JSONResponse({"error": exc.code}, status_code=exc.status)
        except Exception:
            return JSONResponse({"error": "INVALID_FIELD"}, status_code=400)

    return api


app = create_app()


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), workers=1)
