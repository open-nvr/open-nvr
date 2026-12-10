# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An app's own key on KAI-C's inference routes (kai_c/app_keys.py)."""
from __future__ import annotations

import asyncio
import importlib
import sys

import httpx
import pytest

from kai_c.app_keys import AppKeyVerifier

KEY = "oak_my-app_" + "a" * 32


class _Core:
    """Core's POST /api/v1/apps/keys/introspect, counted."""

    def __init__(self, answer=None, status=200):
        self.answer = answer if answer is not None else {"active": True, "app_id": "my-app", "enabled": True}
        self.status = status
        self.calls = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return httpx.Response(self.status, json=self.answer)


def _verifier(core, clock=lambda: 0.0):
    return AppKeyVerifier("http://core:8000", "site-secret", transport=httpx.MockTransport(core),
                          clock=clock)


def test_a_live_key_is_its_apps_and_core_is_asked_with_the_site_key():
    core = _Core()
    assert asyncio.run(_verifier(core).app_id_for(KEY)) == "my-app"
    req = core.calls[0]
    assert req.url.path == "/api/v1/apps/keys/introspect"
    assert req.headers["x-internal-api-key"] == "site-secret"


def test_answers_are_cached_then_asked_again():
    now = [0.0]
    core = _Core()
    v = _verifier(core, clock=lambda: now[0])
    asyncio.run(v.app_id_for(KEY))
    asyncio.run(v.app_id_for(KEY))
    assert len(core.calls) == 1
    now[0] = 61.0
    asyncio.run(v.app_id_for(KEY))
    assert len(core.calls) == 2


@pytest.mark.parametrize("answer", [
    {"active": False, "app_id": None},
    {"active": True, "app_id": "my-app", "enabled": False},
])
def test_a_dead_or_disabled_key_is_refused(answer):
    assert asyncio.run(_verifier(_Core(answer)).app_id_for(KEY)) is None


def test_core_unreachable_or_refusing_is_a_refusal_not_remembered():
    core = _Core(status=500)
    v = _verifier(core)
    assert asyncio.run(v.app_id_for(KEY)) is None
    assert asyncio.run(v.app_id_for(KEY)) is None
    assert len(core.calls) == 2


def test_anything_but_an_app_key_never_reaches_core():
    core = _Core()
    v = _verifier(core)
    for value in (None, "", "site-secret", "oak_" + "x" * 300):
        assert asyncio.run(v.app_id_for(value)) is None
    assert core.calls == []


# ── the routes ─────────────────────────────────────────────────────────


@pytest.fixture
def kaic(monkeypatch, tmp_path):
    monkeypatch.setenv("AI_SOVEREIGNTY", "local_only")
    monkeypatch.setenv("ADAPTER_URL", "http://127.0.0.1:9100")
    monkeypatch.setenv("KAI_C_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("INTERNAL_API_KEY", "site-secret")
    monkeypatch.delenv("KAI_C_ALLOW_ANONYMOUS", raising=False)
    if "main" in sys.modules:
        importlib.reload(sys.modules["main"])
    import main as kaic_main

    core = _Core()
    kaic_main._app_key_verifier = _verifier(core)
    from fastapi.testclient import TestClient

    with TestClient(kaic_main.app) as client:
        yield client, core


def test_an_app_key_reads_capabilities_and_reaches_inference(kaic):
    client, _ = kaic
    assert client.get("/api/v1/ai/capabilities", headers={"X-Internal-Api-Key": KEY}).status_code == 200
    # Past auth: the adapter is unknown, not the caller.
    r = client.post("/api/v1/infer/nope", json={}, headers={"X-Internal-Api-Key": KEY})
    assert r.status_code == 404


def test_an_app_key_does_not_manage_adapters(kaic):
    client, core = kaic
    for method, path, body in [
        ("POST", "/api/v1/adapters/register", {"name": "x", "url": "http://127.0.0.1:9100"}),
        ("DELETE", "/api/v1/adapters/x", None),
        ("GET", "/api/v1/adapters", None),
        ("POST", "/api/v1/adapters/refresh", None),
        ("GET", "/api/v1/audit", None),
    ]:
        kwargs = {"json": body} if body is not None else {}
        r = client.request(method, path, headers={"X-Internal-Api-Key": KEY}, **kwargs)
        assert r.status_code == 401, (method, path, r.status_code)
    assert core.calls == []


def test_a_key_core_does_not_know_is_refused(kaic):
    client, core = kaic
    core.answer = {"active": False, "app_id": None}
    r = client.get("/api/v1/ai/capabilities", headers={"X-Internal-Api-Key": "oak_other_" + "b" * 32})
    assert r.status_code == 401


def test_the_site_key_still_works_and_does_not_ask_core(kaic):
    client, core = kaic
    assert client.get("/api/v1/ai/capabilities", headers={"X-Internal-Api-Key": "site-secret"}).status_code == 200
    assert core.calls == []
