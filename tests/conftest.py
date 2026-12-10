"""Pytest fixtures for the Night Watch suite."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.support import LiveService  # noqa: E402
from tests.support import BufferedService
from tests.e2e import replay_night


def pytest_addoption(parser):
    parser.addoption("--buffered-http", action="store_true", help="Feed HTTP requests directly to the handler when sockets are unavailable")


@pytest.fixture()
def service(request, monkeypatch):
    if request.config.getoption("--buffered-http"):
        buffered = BufferedService()
        monkeypatch.setattr(replay_night, "http_json", buffered.replay_request)
        try:
            yield buffered
        finally:
            buffered.close()
        return
    live = LiveService()
    try:
        yield live
    finally:
        live.close()


@pytest.fixture()
def client(service):
    return service
