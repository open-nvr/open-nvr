# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Core against the feature-plugin contract (docs/api/pro-features.yaml).

Core serves every "provider" operation with the request fields the contract
names, and what core sends a plugin ("plugin" operations) fits the
contract's request schemas. A plugin checks the other half in its own tests,
against the same file, so neither side can drift from it unnoticed.
Response shapes are checked where the provider API is exercised
(test_provider_api.py)."""

from __future__ import annotations

import datetime as _dt

if not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.timezone.utc  # noqa: UP017

import asyncio
import json
import os
import secrets
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

from cryptography.fernet import Fernet  # noqa: E402

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

# Some test files put a stand-in core.logging_config in sys.modules that
# lacks loggers these routes import; use the real one here.
_stub = sys.modules.get("core.logging_config")
if _stub is not None and getattr(_stub, "__file__", None) is None:
    del sys.modules["core.logging_config"]

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402

import routers.apps  # noqa: E402
import routers.provider_api  # noqa: E402
from tests._contract import conforms, contract, operations, request_schema  # noqa: E402


@pytest.fixture(scope="module")
def core_openapi() -> dict:
    app = FastAPI()
    app.include_router(routers.apps.router, prefix="/api/v1")
    app.include_router(routers.provider_api.router, prefix="/api/v1")
    return app.openapi()


def _component(spec: dict, s: dict) -> dict:
    ref = s.get("$ref")
    return spec["components"]["schemas"][ref.rsplit("/", 1)[-1]] if ref else s


@pytest.mark.parametrize("method, path, op", operations("provider"), ids=lambda v: v if isinstance(v, str) else "")
def test_core_serves_every_provider_operation_as_the_contract_says(core_openapi, method, path, op):
    served = core_openapi["paths"].get(path, {})
    assert method.lower() in served, f"core does not serve {method} {path}"
    want = request_schema(op)
    if want is None:
        return
    body = served[method.lower()]["requestBody"]["content"]["application/json"]["schema"]
    have = _component(core_openapi, body)
    # The same fields, and the same ones required: a plugin sends exactly
    # what the contract lists.
    assert set(have.get("properties", {})) == set(want.get("properties", {})), f"{method} {path}"
    assert set(have.get("required", [])) == set(want.get("required", [])), f"{method} {path}"


def test_every_contract_schema_is_used():
    text = json.dumps(contract()["paths"])
    for name in contract()["components"]["schemas"]:
        assert f"#/components/schemas/{name}" in text, f"{name} is defined but no operation uses it"


# ── what core sends a plugin ─────────────────────────────────────────────


@pytest.fixture
def plugin(monkeypatch):
    """A plugin at http://ctest:9400 that records what core sends it."""
    from services import camera_http

    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/_core/relay/http":
            return httpx.Response(200, json={"status": 200, "headers": {"Content-Type": ["text/xml"]},
                                             "body_b64": ""})
        if request.url.path == "/_core/relay/rtsp":
            return httpx.Response(200, json={"body_b64": ""})
        return httpx.Response(204)

    real = httpx.AsyncClient

    class _Client(real):
        def __init__(self, *a, **kw):
            kw.setdefault("transport", httpx.MockTransport(handler))
            super().__init__(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    camera_http.register_provider("ctest", "http://ctest:9400", lambda purpose="relay": {"X-OpenNVR-Call": purpose})
    try:
        yield seen
    finally:
        camera_http.unregister_provider("ctest")


def _op(path: str) -> dict:
    return next(op for _m, p, op in operations("plugin") if p == path)


def test_a_camera_request_core_relays_fits_the_contract(plugin):
    from services import camera_http

    host = camera_http.device_host("ctest", "192.168.1.64", "site6")

    async def go():
        async with camera_http.camera_http_client(timeout=5) as c:
            return await c.post(f"http://{host}:80/onvif/device_service", content=b"<soap/>")

    asyncio.run(go())
    sent = plugin[-1]
    assert sent.url.path == "/_core/relay/http" and sent.headers["x-opennvr-call"] == "relay"
    conforms(json.loads(sent.content), request_schema(_op("/_core/relay/http")))


def test_an_rtsp_request_core_relays_fits_the_contract(plugin):
    from services import camera_http

    host = camera_http.device_host("ctest", "192.168.1.64", "site6")
    asyncio.run(camera_http.rtsp_exchange(host, 554, b"DESCRIBE rtsp://x/ RTSP/1.0\r\nCSeq: 1\r\n\r\n"))
    sent = plugin[-1]
    assert sent.url.path == "/_core/relay/rtsp"
    conforms(json.loads(sent.content), request_schema(_op("/_core/relay/rtsp")))


def test_an_event_core_sends_fits_the_contract(plugin):
    from services import provider_events

    assert asyncio.run(provider_events.send("ctest", "camera.deleted", {"camera_id": 7, "external_ref": "x"}))
    sent = plugin[-1]
    assert sent.url.path == "/_core/events" and sent.headers["x-opennvr-call"] == "events"
    conforms(json.loads(sent.content), request_schema(_op("/_core/events")))
