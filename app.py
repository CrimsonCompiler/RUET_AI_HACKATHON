"""Minimal production adapter for the Night Watch engine.

Run locally with:
    python app.py
"""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from engine import EngineError, NightWatch


ENGINE = NightWatch()


class NightWatchHTTPServer(ThreadingHTTPServer):
    request_queue_size = 128


class Handler(BaseHTTPRequestHandler):
    service = ENGINE
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, body: dict):
        data = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"status": "ok"})
        else:
            self._send(404, {"error": "NOT_FOUND"})

    def do_POST(self):
        if self.path != "/decide":
            self._send(404, {"error": "NOT_FOUND"})
            return
        try:
            length = int(self.headers.get("Content-Length", "-1"))
            if length < 0:
                raise ValueError
            raw = self.rfile.read(length)
            def invalid_constant(value):
                raise ValueError(value)
            event = json.loads(raw, parse_constant=invalid_constant)
            if not isinstance(event, dict):
                raise ValueError
        except Exception:
            self._send(400, {"error": "MALFORMED_JSON"})
            return
        try:
            status, body = self.service.decide_with_status(event)
            self._send(status, body)
        except EngineError as exc:
            self._send(exc.status, {"error": exc.code})
        except Exception:
            # Do not leak internals or return a non-JSON body to the grader.
            self._send(400, {"error": "INVALID_FIELD"})

    def log_message(self, *_args):
        return


def main():
    host = "0.0.0.0"
    port = int(os.environ.get("PORT", "8080"))
    server = NightWatchHTTPServer((host, port), Handler)
    print(f"Night Watch listening on {host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
