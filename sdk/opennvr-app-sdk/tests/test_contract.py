# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0

"""Contract surface tests (spec §03) — the /health /manifest /state
server, the loop-fed counters, and best-effort self-registration
against the OpenNVR app registry. Real HTTP against an ephemeral
127.0.0.1 port; the registry side is a monkeypatched ``httpx.post``."""
from __future__ import annotations

from types import SimpleNamespace

import os

import httpx
import pytest

from opennvr_app_sdk import (
    Action,
    Alert,
    AlertDispatcher,
    AppManifest,
    Detector,
    FrameApp,
    Param,
)
from opennvr_app_sdk import contract as contract_mod


class _RecorderChannel:
    name = "recorder"

    def __init__(self) -> None:
        self.alerts: list[Alert] = []

    def send(self, alert: Alert) -> bool:
        self.alerts.append(alert)
        return True


MANIFEST = AppManifest(
    id="contract-echo",
    name="Contract Echo",
    version="1.2.3",
    category="test",
    summary="Fires one alert per detection batch.",
)


class _EchoDetector(Detector):
    manifest = MANIFEST

    def on_detections(self, camera_id, detections, event):
        if detections:
            yield Alert(title="hit", description="d", camera_id=camera_id)

    def state_snapshot(self):
        return {"note": "live state"}


def _cfg(**overrides) -> SimpleNamespace:
    base = {"contract_port": 0, "contract_bind_host": "127.0.0.1"}
    base.update(overrides)
    return SimpleNamespace(**base)


def _detector(cfg=None) -> _EchoDetector:
    return _EchoDetector(cfg or _cfg(), AlertDispatcher([_RecorderChannel()]))


def _event(n: int = 1) -> dict:
    return {
        "camera_id": "cam-1",
        "result": {"detections": [{"label": "person"}] * n},
    }


def _get(port: int, path: str) -> httpx.Response:
    return httpx.get(f"http://127.0.0.1:{port}{path}", timeout=2.0, trust_env=False)


# ── The three endpoints ────────────────────────────────────────────


def test_serves_health_manifest_and_state():
    det = _detector()
    server = det.start_contract_server()
    assert server is not None
    try:
        health = _get(server.port, "/health").json()
        assert health["ready"] is True
        assert health["uptime_s"] >= 0
        assert health["events_seen"] == 0
        assert health["alerts_fired"] == 0
        assert health["last_event_age_s"] is None

        manifest = _get(server.port, "/manifest").json()
        assert manifest == MANIFEST.to_dict()

        state = _get(server.port, "/state").json()
        assert state == {"note": "live state"}
    finally:
        det.stop_contract_server()


def test_health_counters_follow_the_event_loop():
    det = _detector()
    server = det.start_contract_server()
    try:
        det.handle_event(_event(2))           # 1 event, 1 alert
        det.handle_event({"camera_id": "cam-1", "result": {"detections": []}})
        det.handle_event("not-a-dict")        # malformed still counts as seen

        health = _get(server.port, "/health").json()
        assert health["events_seen"] == 3
        assert health["alerts_fired"] == 1
        assert health["last_event_age_s"] is not None
        assert health["last_event_age_s"] >= 0
    finally:
        det.stop_contract_server()


def test_default_state_snapshot_is_empty_dict():
    class _Bare(Detector):
        manifest = MANIFEST

        def on_detections(self, camera_id, detections, event):
            return None

    det = _Bare(_cfg(), AlertDispatcher([_RecorderChannel()]))
    server = det.start_contract_server()
    try:
        assert _get(server.port, "/state").json() == {}
    finally:
        det.stop_contract_server()


def test_unknown_path_is_json_404():
    det = _detector()
    server = det.start_contract_server()
    try:
        response = _get(server.port, "/nope")
        assert response.status_code == 404
        assert "unknown path" in response.json()["error"]
    finally:
        det.stop_contract_server()


def test_server_off_without_contract_port():
    det = _detector(SimpleNamespace())
    assert det.start_contract_server() is None
    det.stop_contract_server()  # must be a safe no-op


def test_frame_app_counters_follow_handle_tick():
    class _App(FrameApp):
        manifest = MANIFEST

        def on_frame(self, camera_id, frame_bytes):
            yield Alert(title="t", description="d", camera_id=camera_id)

    class _Source:
        def get_frame(self, camera_id):
            return b"jpeg" if camera_id == "cam-1" else None

    app_obj = _App(
        SimpleNamespace(poll_interval_seconds=0.01),
        AlertDispatcher([_RecorderChannel()]),
        frame_source=_Source(),
        cameras=["cam-1", "cam-2"],
    )
    app_obj.handle_tick()
    # cam-2 produced no frame → 1 event; cam-1's rule fired 1 alert.
    assert app_obj._events_seen == 1
    assert app_obj._alerts_fired == 1


# ── Self-registration ──────────────────────────────────────────────


class _FakePost:
    def __init__(self, status_code: int = 200, raise_exc: Exception | None = None):
        self.calls: list[dict] = []
        self._status = status_code
        self._raise = raise_exc

    def __call__(self, url, *, json=None, headers=None, timeout=None, trust_env=None):
        self.calls.append(
            {"url": url, "json": json, "headers": headers or {}, "timeout": timeout}
        )
        if self._raise is not None:
            raise self._raise
        return SimpleNamespace(status_code=self._status, text="registered")


def test_registration_posts_url_manifest_and_auth_headers(monkeypatch):
    fake = _FakePost()
    monkeypatch.setattr(contract_mod.httpx, "post", fake)
    det = _detector(_cfg(
        contract_port=9200,
        contract_host="loitering",
        opennvr_url="http://opennvr:8080/",
        opennvr_token="sekrit",
    ))
    assert det.register_with_opennvr() is True

    call = fake.calls[0]
    assert call["url"] == "http://opennvr:8080/api/v1/apps/register"
    assert call["json"] == {
        "url": "http://loitering:9200",
        "manifest": MANIFEST.to_dict(),
        # Negotiation + credential bootstrap (credentials.py): the SDK
        # states its version and, holding no app key yet, asks for one.
        "sdk_version": contract_mod._sdk_version,
        "wants_key": True,
    }
    # One token, both header shapes: the registry's register route
    # accepts a user JWT (bearer) or the deployment's INTERNAL_API_KEY
    # (X-Internal-Api-Key) — the SDK can't know which kind it holds.
    assert call["headers"]["Authorization"] == "Bearer sekrit"
    assert call["headers"]["X-Internal-Api-Key"] == "sekrit"


def test_registration_token_falls_back_to_env(monkeypatch):
    """No ``opennvr_token`` in the config ⇒ the token comes from the
    ``OPENNVR_INTERNAL_API_KEY`` environment variable (the compose
    overlay's wiring)."""
    fake = _FakePost()
    monkeypatch.setattr(contract_mod.httpx, "post", fake)
    monkeypatch.setenv("OPENNVR_INTERNAL_API_KEY", "env-sekrit")
    det = _detector(_cfg(
        contract_port=9200,
        contract_host="loitering",
        opennvr_url="http://opennvr:8080",
    ))
    assert det.register_with_opennvr() is True
    headers = fake.calls[0]["headers"]
    assert headers["Authorization"] == "Bearer env-sekrit"
    assert headers["X-Internal-Api-Key"] == "env-sekrit"


def test_registration_cfg_token_beats_env(monkeypatch):
    """An explicit config token wins over the env fallback."""
    fake = _FakePost()
    monkeypatch.setattr(contract_mod.httpx, "post", fake)
    monkeypatch.setenv("OPENNVR_INTERNAL_API_KEY", "env-sekrit")
    det = _detector(_cfg(
        contract_port=9200,
        contract_host="loitering",
        opennvr_url="http://opennvr:8080",
        opennvr_token="cfg-sekrit",
    ))
    assert det.register_with_opennvr() is True
    assert fake.calls[0]["headers"]["X-Internal-Api-Key"] == "cfg-sekrit"


def test_registration_no_token_sends_no_auth_headers(monkeypatch):
    fake = _FakePost()
    monkeypatch.setattr(contract_mod.httpx, "post", fake)
    monkeypatch.delenv("OPENNVR_INTERNAL_API_KEY", raising=False)
    det = _detector(_cfg(
        contract_port=9200,
        contract_host="loitering",
        opennvr_url="http://opennvr:8080",
    ))
    assert det.register_with_opennvr() is True
    headers = fake.calls[0]["headers"]
    assert "Authorization" not in headers
    assert "X-Internal-Api-Key" not in headers


def test_registration_advertises_actual_ephemeral_port(monkeypatch):
    fake = _FakePost()
    monkeypatch.setattr(contract_mod.httpx, "post", fake)
    det = _detector(_cfg(
        contract_host="myapp", opennvr_url="http://opennvr:8080",
    ))
    server = det.start_contract_server()
    try:
        assert det.register_with_opennvr() is True
        assert server.port != 0
        assert fake.calls[0]["json"]["url"] == f"http://myapp:{server.port}"
    finally:
        det.stop_contract_server()


def test_registration_failure_is_nonfatal(monkeypatch, caplog):
    fake = _FakePost(raise_exc=RuntimeError("registry down"))
    monkeypatch.setattr(contract_mod.httpx, "post", fake)
    det = _detector(_cfg(contract_port=9200, opennvr_url="http://opennvr:8080"))
    with caplog.at_level("WARNING", logger="opennvr_app_sdk.contract"):
        assert det.register_with_opennvr() is False
    assert any("self-registration failed" in r.getMessage() for r in caplog.records)


def test_registration_rejection_is_nonfatal(monkeypatch, caplog):
    fake = _FakePost(status_code=400)
    monkeypatch.setattr(contract_mod.httpx, "post", fake)
    det = _detector(_cfg(contract_port=9200, opennvr_url="http://opennvr:8080"))
    with caplog.at_level("WARNING", logger="opennvr_app_sdk.contract"):
        assert det.register_with_opennvr() is False
    assert any("rejected" in r.getMessage() for r in caplog.records)


def test_registration_skipped_without_opennvr_url(monkeypatch):
    fake = _FakePost()
    monkeypatch.setattr(contract_mod.httpx, "post", fake)
    assert _detector(_cfg(contract_port=9200)).register_with_opennvr() is False
    assert fake.calls == []


def test_registration_needs_a_contract_port(monkeypatch, caplog):
    fake = _FakePost()
    monkeypatch.setattr(contract_mod.httpx, "post", fake)
    det = _detector(SimpleNamespace(opennvr_url="http://opennvr:8080"))
    with caplog.at_level("WARNING", logger="opennvr_app_sdk.contract"):
        assert det.register_with_opennvr() is False
    assert fake.calls == []
    assert any("contract_port" in r.getMessage() for r in caplog.records)


# ── run() lifecycle ────────────────────────────────────────────────


async def test_frame_app_run_starts_registers_and_stops_contract(monkeypatch):
    fake = _FakePost()
    monkeypatch.setattr(contract_mod.httpx, "post", fake)

    seen_ports: list[int] = []

    class _App(FrameApp):
        manifest = MANIFEST

        def on_frame(self, camera_id, frame_bytes):
            # Prove the contract server is live DURING the loop.
            seen_ports.append(self._contract_server.port)
            health = _get(self._contract_server.port, "/health").json()
            assert health["ready"] is True
            return None

    class _Source:
        def get_frame(self, camera_id):
            return b"jpeg"

    app_obj = _App(
        SimpleNamespace(
            poll_interval_seconds=0.01,
            contract_port=0,
            contract_bind_host="127.0.0.1",
            contract_host="pkg",
            opennvr_url="http://opennvr:8080",
        ),
        AlertDispatcher([_RecorderChannel()]),
        frame_source=_Source(),
        cameras=["cam-1"],
    )
    await app_obj.run(once=True)

    # Registered once, advertising the ephemeral port that was bound.
    assert len(fake.calls) == 1
    assert fake.calls[0]["json"]["url"] == f"http://pkg:{seen_ports[0]}"
    # And the server is torn down after run() returns.
    assert app_obj._contract_server is None
    with pytest.raises(httpx.TransportError):
        _get(seen_ports[0], "/health")


# ── Live config delivery (registry poll) ───────────────────────────


class _FakeGet:
    """Sequenced httpx.get stub: pops canned (status, body) responses,
    repeating the last one; records every (url, headers)."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url, headers=None, timeout=None, trust_env=None):
        self.calls.append((url, dict(headers or {})))
        status, body = (
            self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        )
        request = httpx.Request("GET", url)
        return httpx.Response(status, json=body, request=request)


class _ReloadDetector(_EchoDetector):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.applied: list[dict] = []

    def on_config_update(self, config):
        self.applied.append(config)


def test_config_poll_off_without_url_or_interval():
    # No opennvr_url → unwired.
    det = _ReloadDetector(_cfg(), AlertDispatcher([_RecorderChannel()]))
    assert det.start_config_poll() is False
    # Wired but explicitly disabled.
    det2 = _ReloadDetector(
        _cfg(opennvr_url="http://reg:8000", config_poll_seconds=0),
        AlertDispatcher([_RecorderChannel()]),
    )
    assert det2.start_config_poll() is False


def test_config_poll_target_url_and_auth_headers(monkeypatch):
    monkeypatch.setenv("OPENNVR_INTERNAL_API_KEY", "env-sekrit")
    det = _ReloadDetector(
        _cfg(opennvr_url="http://reg:8000/"),
        AlertDispatcher([_RecorderChannel()]),
    )
    url, headers = det._config_poll_target()
    assert url == "http://reg:8000/api/v1/apps/contract-echo/config"
    assert headers["X-Internal-Api-Key"] == "env-sekrit"
    assert headers["Authorization"] == "Bearer env-sekrit"


def test_config_poll_applies_first_fetch_then_only_changes(monkeypatch):
    """The hook fires on the FIRST successful fetch (registry is the
    source of truth — spec §05) and again only when the config
    actually changes."""
    fake = _FakeGet([
        (200, {"id": "contract-echo", "config": {"threshold": 1}}),
        (200, {"id": "contract-echo", "config": {"threshold": 1}}),  # no change
        (200, {"id": "contract-echo", "config": {"threshold": 2}}),
    ])
    monkeypatch.setattr(contract_mod.httpx, "get", fake)
    det = _ReloadDetector(
        _cfg(opennvr_url="http://reg:8000"),
        AlertDispatcher([_RecorderChannel()]),
    )
    url, headers = det._config_poll_target()
    det._config_poll_once(url, headers)
    det._config_poll_once(url, headers)
    det._config_poll_once(url, headers)
    assert det.applied == [{"threshold": 1}, {"threshold": 2}]


def test_config_poll_tolerates_registry_failures(monkeypatch):
    """404 (not registered yet), 500, and connection errors are all
    debug-logged no-ops — delivery resumes when the registry recovers."""
    fake = _FakeGet([
        (404, {"detail": "not registered"}),
        (500, {"detail": "boom"}),
        (200, {"id": "contract-echo", "config": {"a": 1}}),
    ])
    monkeypatch.setattr(contract_mod.httpx, "get", fake)
    det = _ReloadDetector(
        _cfg(opennvr_url="http://reg:8000"),
        AlertDispatcher([_RecorderChannel()]),
    )
    url, headers = det._config_poll_target()
    det._config_poll_once(url, headers)
    det._config_poll_once(url, headers)
    assert det.applied == []
    det._config_poll_once(url, headers)
    assert det.applied == [{"a": 1}]


def test_config_poll_raising_hook_does_not_stop_delivery(monkeypatch):
    """A buggy on_config_update must not kill the poll — the NEXT edit
    still gets delivered."""

    class _Angry(_EchoDetector):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.calls = 0

        def on_config_update(self, config):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("bad hook")

    fake = _FakeGet([
        (200, {"config": {"v": 1}}),
        (200, {"config": {"v": 2}}),
    ])
    monkeypatch.setattr(contract_mod.httpx, "get", fake)
    det = _Angry(
        _cfg(opennvr_url="http://reg:8000"),
        AlertDispatcher([_RecorderChannel()]),
    )
    url, headers = det._config_poll_target()
    det._config_poll_once(url, headers)   # raises inside, swallowed
    det._config_poll_once(url, headers)   # next change still delivered
    assert det.calls == 2


def test_config_poll_thread_lifecycle(monkeypatch):
    """start_config_poll spins the daemon thread, delivers, and
    stop_config_poll joins it."""
    import time as _time

    fake = _FakeGet([(200, {"config": {"live": True}})])
    monkeypatch.setattr(contract_mod.httpx, "get", fake)
    det = _ReloadDetector(
        _cfg(opennvr_url="http://reg:8000", config_poll_seconds=0.01),
        AlertDispatcher([_RecorderChannel()]),
    )
    assert det.start_config_poll() is True
    deadline = _time.time() + 3.0
    while not det.applied and _time.time() < deadline:
        _time.sleep(0.01)
    det.stop_config_poll()
    assert det.applied and det.applied[0] == {"live": True}
    assert det._config_poll_thread is None


def test_default_hook_logs_restart_needed_once(monkeypatch, caplog):
    fake = _FakeGet([
        (200, {"config": {"v": 1}}),
        (200, {"config": {"v": 2}}),
    ])
    monkeypatch.setattr(contract_mod.httpx, "get", fake)
    det = _detector(_cfg(opennvr_url="http://reg:8000"))  # no override
    url, headers = det._config_poll_target()
    import logging as _logging

    with caplog.at_level(_logging.INFO, logger="opennvr_app_sdk.contract"):
        det._config_poll_once(url, headers)
        det._config_poll_once(url, headers)
    restarts = [r for r in caplog.records if "restart" in r.message]
    assert len(restarts) == 1  # warned once, not per change


# ── POST /actions/{name} (manifest-declared operator verbs) ────────


ACTION_MANIFEST = AppManifest(
    id="action-echo",
    name="Action Echo",
    version="1.0.0",
    category="test",
    actions=[
        Action("greet", "Greet", params=[Param("who", str, required=True)]),
        Action("boom", "Boom"),
    ],
)


class _ActionDetector(_EchoDetector):
    manifest = ACTION_MANIFEST

    def on_action(self, name, params):
        if name == "greet":
            who = str(params.get("who") or "").strip()
            if not who:
                raise ValueError("'who' must be non-empty")
            return {"results": [{"greeting": f"hello {who}"}]}
        if name == "boom":
            raise RuntimeError("kaboom")
        raise KeyError(name)


def _action_detector():
    # Key-less on purpose: these tests exercise dispatch semantics; the
    # key gate has its own test. Shield against a leaked env var.
    os.environ.pop("OPENNVR_INTERNAL_API_KEY", None)
    det = _ActionDetector(_cfg(), AlertDispatcher([_RecorderChannel()]))
    server = det.start_contract_server()
    assert server is not None
    return det, server.port


def _post(port: int, path: str, body) -> httpx.Response:
    return httpx.post(
        f"http://127.0.0.1:{port}{path}", json=body, timeout=2.0, trust_env=False
    )


def test_action_dispatches_and_returns_result():
    det, port = _action_detector()
    try:
        resp = _post(port, "/actions/greet", {"who": "ops"})
        assert resp.status_code == 200
        assert resp.json() == {"results": [{"greeting": "hello ops"}]}
    finally:
        det.stop_contract_server()


def test_undeclared_action_is_404_even_with_a_handler():
    """The manifest is the single source of truth: _dispatch_action
    refuses names the manifest doesn't declare, even though the
    subclass's on_action would happily raise KeyError anyway — and more
    importantly, even if it WOULD have handled the name."""
    det, port = _action_detector()
    try:
        resp = _post(port, "/actions/not-declared", {})
        assert resp.status_code == 404
    finally:
        det.stop_contract_server()


def test_action_value_error_is_400_and_crash_is_500():
    det, port = _action_detector()
    try:
        bad = _post(port, "/actions/greet", {"who": "  "})
        assert bad.status_code == 400
        assert "non-empty" in bad.json()["error"]
        crash = _post(port, "/actions/boom", {})
        assert crash.status_code == 500
        assert crash.json() == {"error": "internal error"}
    finally:
        det.stop_contract_server()


def test_action_body_must_be_json_object():
    det, port = _action_detector()
    try:
        resp = _post(port, "/actions/greet", ["not", "an", "object"])
        assert resp.status_code == 400
    finally:
        det.stop_contract_server()


def test_actionless_manifest_has_no_post_surface():
    """The original echo detector declares no actions — every POST 404s
    (the dispatcher's declared-set is empty)."""
    det = _detector()
    server = det.start_contract_server()
    try:
        resp = _post(server.port, "/actions/greet", {"who": "x"})
        assert resp.status_code == 404
    finally:
        det.stop_contract_server()


def test_action_post_requires_deployment_key_when_configured(monkeypatch):
    """The app's own action surface is key-gated (review M1): with the
    deployment token known, an internal-network caller WITHOUT the key
    gets 401 and the dispatcher is never reached; presenting the key
    (as the server proxy does) works."""
    monkeypatch.setenv("OPENNVR_INTERNAL_API_KEY", "deploy-sekrit")
    det = _ActionDetector(_cfg(), AlertDispatcher([_RecorderChannel()]))
    server = det.start_contract_server()
    try:
        bare = _post(server.port, "/actions/greet", {"who": "x"})
        assert bare.status_code == 401
        ok = httpx.post(
            f"http://127.0.0.1:{server.port}/actions/greet",
            json={"who": "x"},
            headers={"X-Internal-Api-Key": "deploy-sekrit"},
            timeout=2.0, trust_env=False,
        )
        assert ok.status_code == 200
        wrong = httpx.post(
            f"http://127.0.0.1:{server.port}/actions/greet",
            json={"who": "x"},
            headers={"X-Internal-Api-Key": "guess"},
            timeout=2.0, trust_env=False,
        )
        assert wrong.status_code == 401
        # Reads stay open — health polls don't need the key.
        assert _get(server.port, "/health").status_code == 200
    finally:
        det.stop_contract_server()


def test_action_body_size_cap(monkeypatch):
    """A forged/huge Content-Length is refused up front (review M2) —
    no arbitrary-size read into memory on this surface. Raw socket:
    the server answers 413 WITHOUT reading the body, which well-behaved
    HTTP clients treat as a protocol violation mid-send — exactly the
    point."""
    import socket

    monkeypatch.delenv("OPENNVR_INTERNAL_API_KEY", raising=False)
    det, port = _action_detector()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as s:
            s.sendall(
                b"POST /actions/greet HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: 524288000\r\n"
                b"\r\n"
            )
            status_line = s.recv(4096).split(b"\r\n", 1)[0]
        assert b"413" in status_line, status_line
    finally:
        det.stop_contract_server()


def test_action_body_accepts_image_sized_payload(monkeypatch):
    """A ~1MB body (a base64 face photo) is UNDER the 8MB cap and
    dispatches normally — the cap must not block face enrollment."""
    monkeypatch.delenv("OPENNVR_INTERNAL_API_KEY", raising=False)
    det, port = _action_detector()
    try:
        big = {"who": "x" * (1024 * 1024)}  # ~1 MB
        resp = _post(port, "/actions/greet", big)
        assert resp.status_code == 200
    finally:
        det.stop_contract_server()


def test_action_deeply_nested_body_is_400_not_thread_death(monkeypatch):
    """RecursionError from json.loads is the bad-body class (review L3)
    — 400, and the server keeps serving."""
    monkeypatch.delenv("OPENNVR_INTERNAL_API_KEY", raising=False)
    det, port = _action_detector()
    try:
        nested = b"[" * 10000 + b"]" * 10000
        resp = httpx.post(
            f"http://127.0.0.1:{port}/actions/greet",
            content=nested,
            headers={"Content-Type": "application/json"},
            timeout=5.0, trust_env=False,
        )
        assert resp.status_code == 400
        # Still alive after the recursion bomb.
        ok = _post(port, "/actions/greet", {"who": "ops"})
        assert ok.status_code == 200
    finally:
        det.stop_contract_server()


# ── Tier-0 bridge in handle_event (opt-in) ─────────────────────────

def _tier0_ev() -> dict:
    return {
        "schema": "opennvr.tier0.v1",
        "adapter": "tier0",
        "camera_id": "cam-1",
        "frame": {"w": 100, "h": 100},
        "tracks": [{"id": 1, "label": "person", "score": 0.9,
                    "box": [10, 10, 50, 90], "stationary": False, "best": False}],
    }


def test_tier0_ignored_and_not_counted_by_default():
    det = _detector()
    assert det.handle_event(_tier0_ev()) == []
    # Not counted as seen: per-frame tier0 traffic must not refresh
    # last_event_age_s for apps that don't consume it (adapter-stall masking).
    assert det._events_seen == 0


def test_tier0_bridged_into_on_detections_when_opted_in():
    det = _detector(_cfg(consume_tier0=True))
    fired = det.handle_event(_tier0_ev())
    assert len(fired) == 1
    assert det._events_seen == 1


def _gate_ev() -> dict:
    """The detect-pipeline's gate decision record, published on
    opennvr.inference.tier0.<camera>.gate between detection frames."""
    return {
        "schema": "opennvr.tier0.gate.v1",
        "adapter": "tier0",
        "camera_id": "cam-1",
        "frame": {"w": 100, "h": 100},
        "decisions": [], "escalated": [], "suppressed": [], "shadow": True,
    }


class _FrameRecorder(_EchoDetector):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.frames: list[list] = []

    def on_detections(self, camera_id, detections, event):
        self.frames.append(list(detections))
        return super().on_detections(camera_id, detections, event)


def test_tier0_gate_record_never_reaches_on_detections():
    """A gate record is not a frame: passed on, it read as 'nobody here'
    and reset occupancy counts to zero between every real frame."""
    det = _FrameRecorder(_cfg(consume_tier0=True), AlertDispatcher([_RecorderChannel()]))
    det.handle_event(_tier0_ev())
    assert det.handle_event(_gate_ev()) == []
    det.handle_event(_tier0_ev())
    assert [len(f) for f in det.frames] == [1, 1]
    # Not counted as seen: gate records that keep arriving must not keep
    # last_event_age_s fresh once detection frames have stopped.
    assert det._events_seen == 2


def test_tier0_gate_record_not_counted_by_default():
    det = _detector()
    assert det.handle_event(_gate_ev()) == []
    assert det._events_seen == 0


def test_tier0_later_schema_with_tracks_still_bridged():
    """The check rejects what is not a frame; it does not pin one schema
    version, so a newer pipeline does not silence apps on an older SDK."""
    ev = _tier0_ev()
    ev["schema"] = "opennvr.tier0.v2"
    det = _detector(_cfg(consume_tier0=True))
    assert len(det.handle_event(ev)) == 1


def test_tier0_unknown_record_without_tracks_skipped_and_logged_once(caplog):
    ev = {"schema": "opennvr.tier0.other.v1", "adapter": "tier0", "camera_id": "cam-1"}
    det = _FrameRecorder(_cfg(consume_tier0=True), AlertDispatcher([_RecorderChannel()]))
    with caplog.at_level("WARNING", logger="opennvr_app_sdk.detector"):
        assert det.handle_event(ev) == []
        assert det.handle_event(ev) == []
        det.handle_event(_gate_ev())
    assert det.frames == [] and det._events_seen == 0
    skipped = [r for r in caplog.records if "skipping Tier-0" in r.getMessage()]
    assert len(skipped) == 1 and "opennvr.tier0.other.v1" in skipped[0].getMessage()


def test_tier0_event_without_schema_still_bridged():
    """Older detect-pipelines sent no schema; adapter=tier0 alone still counts."""
    ev = _tier0_ev()
    del ev["schema"]
    det = _detector(_cfg(consume_tier0=True))
    assert len(det.handle_event(ev)) == 1


# ── GET /ui (RFC-0002 Phase 4 app-surface convention) ──────────────


class _UiDetector(_EchoDetector):
    def ui_html(self) -> str:
        return "<title>Echo</title><h1>hello dashboard</h1>"


class _BrokenUiDetector(_EchoDetector):
    def ui_html(self) -> str:
        raise RuntimeError("renderer bug")


def test_serves_ui_as_html_when_the_app_defines_it():
    det = _UiDetector(_cfg(), AlertDispatcher([_RecorderChannel()]))
    server = det.start_contract_server()
    try:
        resp = _get(server.port, "/ui")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/html")
        assert "hello dashboard" in resp.text
    finally:
        det.stop_contract_server()


def test_no_ui_hook_means_404_not_a_blank_page():
    det = _detector()
    server = det.start_contract_server()
    try:
        resp = _get(server.port, "/ui")
        assert resp.status_code == 404
    finally:
        det.stop_contract_server()


def test_a_raising_ui_renderer_is_a_500_never_a_crash():
    det = _BrokenUiDetector(_cfg(), AlertDispatcher([_RecorderChannel()]))
    server = det.start_contract_server()
    try:
        assert _get(server.port, "/ui").status_code == 500
        # The contract surface survives the renderer bug.
        assert _get(server.port, "/health").status_code == 200
    finally:
        det.stop_contract_server()


# ── readiness: an app that is up but cannot work ───────────────────
#
# `ready` was the constant True. Every app on the platform reported
# itself well no matter what had gone wrong — and because the server
# derives the catalog's status dot from exactly this field
# (routers/apps.py: ready → "ok" / "degraded"), an app that had been
# failing every inference for hours looked identical to one doing its
# job. The operator's only symptom was that nothing ever happened.


def test_an_app_says_nothing_is_wrong_by_default():
    """The default must not change: an app that never heard of this
    hook keeps reporting ready, and carries no extra key."""
    det = _detector()
    health = det.health_snapshot()
    assert health["ready"] is True
    assert "not_ready" not in health


def test_an_app_that_cannot_work_says_so_and_says_why():
    det = _detector()
    det.not_ready_reason = lambda: "the pose adapter is unreachable"

    health = det.health_snapshot()
    assert health["ready"] is False
    assert health["not_ready"] == "the pose adapter is unreachable"
    # Still a full health payload — a degraded app is not an excuse to
    # stop reporting the vitals that say HOW degraded.
    assert health["uptime_s"] >= 0
    assert "events_seen" in health


def test_the_verdict_reaches_the_wire():
    """Over real HTTP, because /health is what the server probes."""
    det = _detector()
    det.not_ready_reason = lambda: "no camera assigned"
    server = det.start_contract_server()
    assert server is not None
    try:
        health = _get(server.port, "/health").json()
        assert health["ready"] is False
        assert health["not_ready"] == "no camera assigned"
    finally:
        det.stop_contract_server()


def test_a_readiness_check_that_throws_does_not_take_health_with_it():
    """An app that cannot be probed AT ALL reads as 'unreachable',
    which is both less true and less useful than 'up, and here is what
    is wrong'. So a broken check degrades, it does not 500."""
    def _boom():
        raise RuntimeError("nope")

    det = _detector()
    det.not_ready_reason = _boom

    health = det.health_snapshot()
    assert health["ready"] is False
    assert health["not_ready"] == "readiness check failed"


def test_recovering_clears_the_verdict():
    """Not a latch: an app that comes back must be able to say so, or
    the dot stays amber until somebody restarts the container."""
    det = _detector()
    problem = {"why": "adapter down"}
    det.not_ready_reason = lambda: problem["why"]
    assert det.health_snapshot()["ready"] is False

    problem["why"] = None
    health = det.health_snapshot()
    assert health["ready"] is True
    assert "not_ready" not in health


# ── Tier-0: what counts as a frame (review round 3) ────────────────

import pytest as _pytest


@_pytest.mark.parametrize("tracks", [None, "missing"])
@_pytest.mark.parametrize("schema", ["opennvr.tier0.v1", "missing"])
def test_tier0_v1_null_or_missing_tracks_is_an_empty_frame(schema, tracks, caplog):
    """A publisher that sends tracks null when the scene empties: the app
    must get the empty frame (an occupancy count returns to zero), it is
    counted as seen, and nothing is logged about a skipped schema."""
    ev = _tier0_ev()
    if tracks == "missing":
        del ev["tracks"]
    else:
        ev["tracks"] = tracks
    if schema == "missing":
        del ev["schema"]
    det = _FrameRecorder(_cfg(consume_tier0=True), AlertDispatcher([_RecorderChannel()]))
    with caplog.at_level("WARNING", logger="opennvr_app_sdk.detector"):
        det.handle_event(_tier0_ev())
        det.handle_event(ev)
    assert [len(f) for f in det.frames] == [1, 0]
    assert det._events_seen == 2
    assert not [r for r in caplog.records if "skipping Tier-0" in r.getMessage()]


def test_tier0_gate_record_without_adapter_field_is_still_tier0():
    """Recognised by schema family, so it neither reaches on_detections nor
    counts as seen; and an app that does not consume Tier-0 is not kept
    looking fresh by it."""
    gate = _gate_ev()
    del gate["adapter"]
    det = _FrameRecorder(_cfg(consume_tier0=True), AlertDispatcher([_RecorderChannel()]))
    assert det.handle_event(gate) == []
    assert det.frames == [] and det._events_seen == 0
    plain = _detector()
    assert plain.handle_event(gate) == []
    assert plain._events_seen == 0


def test_tier0_frame_without_adapter_field_is_bridged():
    ev = _tier0_ev()
    del ev["adapter"]
    det = _detector(_cfg(consume_tier0=True))
    assert len(det.handle_event(ev)) == 1


def test_adapter_events_are_untouched_by_the_tier0_checks():
    """An ordinary adapter event has no Tier-0 schema or adapter name; it
    goes down the detections path and counts as seen, as before."""
    det = _FrameRecorder(_cfg(consume_tier0=True), AlertDispatcher([_RecorderChannel()]))
    det.handle_event({"camera_id": "cam-1", "adapter_name": "yolov8",
                      "result": {"detections": [{"label": "person", "score": 0.9}]}})
    assert [len(f) for f in det.frames] == [1]
    assert det._events_seen == 1


def test_tier0_stream_through_the_raw_handler_frame_gate_interleaved():
    """The whole path a NATS message takes (_handle_raw: bytes in), with the
    stream a real camera produces: a frame and a gate record per processed
    frame, then the scene empties."""
    import json as _json
    det = _FrameRecorder(_cfg(consume_tier0=True), AlertDispatcher([_RecorderChannel()]))
    two = _tier0_ev()
    two["tracks"] = two["tracks"] + [dict(two["tracks"][0], id=2)]
    stream = [
        ("opennvr.inference.tier0.cam-1.completed", two),
        ("opennvr.inference.tier0.cam-1.gate", _gate_ev()),
        ("opennvr.inference.tier0.cam-1.completed", two),
        ("opennvr.inference.tier0.cam-1.gate", _gate_ev()),
        ("opennvr.inference.tier0.cam-1.completed", _tier0_ev()),
        ("opennvr.inference.tier0.cam-1.gate", _gate_ev()),
    ]
    for subject, payload in stream:
        det._handle_raw(_json.dumps(payload).encode(), subject=subject)
    assert [len(f) for f in det.frames] == [2, 2, 1]     # never a 0 in between
    assert det._events_seen == 3



# ── Tier-0: subscribed without the gate records ────────────────────

_NARROWED = ["opennvr.inference.tier0.*.completed", "opennvr.inference.tier0.*.*.>"]


def _subjects(det_cls=_EchoDetector, **cfg):
    return det_cls(_cfg(**cfg), AlertDispatcher([_RecorderChannel()]))._nats_subjects()


def _nats_match(pattern: str, subject: str) -> bool:
    """NATS subject matching, token by token."""
    p, s = pattern.split("."), subject.split(".")
    for i, tok in enumerate(p):
        if tok == ">":
            return len(s) > i
        if i >= len(s) or (tok != "*" and tok != s[i]):
            return False
    return len(p) == len(s)


def _deliveries(patterns, subject) -> int:
    return sum(1 for p in patterns if _nats_match(p, subject))


def test_wide_tier0_subject_is_subscribed_without_the_gate_records():
    """The shipped configs name opennvr.inference.tier0.>; the gate records
    on it are dropped anyway, so the app does not ask for them."""
    assert _subjects(subject_pattern="opennvr.inference.tier0.>", consume_tier0=True) == _NARROWED
    # Whatever consume_tier0 says: with it off every Tier-0 record is dropped.
    assert _subjects(subject_pattern="opennvr.inference.tier0.>") == _NARROWED


def test_the_config_and_manifest_keep_what_the_app_asked_for():
    det = _EchoDetector(_cfg(subject_pattern="opennvr.inference.tier0.>", consume_tier0=True),
                        AlertDispatcher([_RecorderChannel()]))
    det._nats_subjects()
    assert det.cfg.subject_pattern == "opennvr.inference.tier0.>"


@_pytest.mark.parametrize("pattern", [
    "opennvr.inference.>",                       # adapters too: left alone
    "opennvr.inference.tier0.cam1.completed",    # already specific
    "opennvr.inference.tier0.cam1.>",
    "opennvr.inference.tier0.*.completed",
    "opennvr.inference.tier0.*.gate",            # someone who wants gate records
    "opennvr.inference.tier0.*.>",
    "opennvr.inference.yolov8.>",
])
def test_other_subjects_are_left_as_configured(pattern):
    assert _subjects(subject_pattern=pattern, consume_tier0=True) == [pattern]


@_pytest.mark.parametrize("subject, wide, narrowed", [
    # what the detect-pipeline publishes today
    ("opennvr.inference.tier0.cam1.completed", 1, 1),
    ("opennvr.inference.tier0.cam-dock.completed", 1, 1),
    ("opennvr.inference.tier0.cam1.gate", 1, 0),              # the one thing left out
    # a camera id with a dot (pipeline run outside core): still delivered, once
    ("opennvr.inference.tier0.front.door.completed", 1, 1),
    ("opennvr.inference.tier0.192.168.1.20.completed", 1, 1),
    ("opennvr.inference.tier0.front.door.gate", 1, 1),        # dropped in handle_event, as before
    # a subject shape a later pipeline might add: still delivered, once
    ("opennvr.inference.tier0.cam1.sub.completed", 1, 1),
    ("opennvr.inference.tier0.cam1.frame.v2", 1, 1),
    # not Tier-0
    ("opennvr.inference.yolov8.cam1.completed", 0, 0),
])
def test_what_the_narrowed_subscription_is_delivered(subject, wide, narrowed):
    """Never twice, and nothing lost but <camera>.gate."""
    assert _deliveries(["opennvr.inference.tier0.>"], subject) == wide
    assert _deliveries(_NARROWED, subject) == narrowed


def test_an_app_that_reads_events_itself_keeps_the_wide_subject():
    """It replaced a handler (an indexer, a relay, a gate-record counter):
    it may want the gate records, so what it asked for is what it gets."""
    class _Whole(_EchoDetector):
        def handle_event(self, event):
            return []

    class _CallsSuper(_EchoDetector):            # gate-controller, LPR do this
        def handle_event(self, event):
            return super().handle_event(event)

    class _Raw(_EchoDetector):
        def _handle_raw(self, data, *, subject=""):
            return []

    class _CountsSkipped(_EchoDetector):
        def _note_skipped_tier0(self, schema):
            pass

    for cls in (_Whole, _CallsSuper, _Raw, _CountsSkipped):
        assert _subjects(cls, subject_pattern="opennvr.inference.tier0.>",
                         consume_tier0=True) == ["opennvr.inference.tier0.>"], cls.__name__


def test_a_handler_wrapped_on_the_instance_also_keeps_the_wide_subject():
    det = _EchoDetector(_cfg(subject_pattern="opennvr.inference.tier0.>", consume_tier0=True),
                        AlertDispatcher([_RecorderChannel()]))
    assert det._nats_subjects() == _NARROWED
    original = det.handle_event
    det.handle_event = lambda event: original(event)
    assert det._nats_subjects() == ["opennvr.inference.tier0.>"]


def test_a_loaded_config_is_narrowed_like_a_hand_built_one(tmp_path):
    """Through the real loader, not a SimpleNamespace: the path an app takes."""
    from opennvr_app_sdk import BaseAppConfig, load_app_config
    cfg_file = tmp_path / "config.yml"
    cfg_file.write_text('nats_url: "nats://x:4222"\n'
                        'subject_pattern: "opennvr.inference.tier0.>"\nconsume_tier0: true\n')
    cfg = load_app_config(str(cfg_file), BaseAppConfig)
    cfg.contract_port, cfg.contract_bind_host = 0, "127.0.0.1"
    det = _EchoDetector(cfg, AlertDispatcher([_RecorderChannel()]))
    assert det._nats_subjects() == _NARROWED


def test_a_frame_from_a_dotted_camera_id_is_still_processed():
    """Delivered on the second subject, then handled like any frame."""
    import json as _json
    det = _FrameRecorder(_cfg(consume_tier0=True, subject_pattern="opennvr.inference.tier0.>"),
                         AlertDispatcher([_RecorderChannel()]))
    ev = _tier0_ev()
    ev["camera_id"] = "front.door"
    subject = "opennvr.inference.tier0.front.door.completed"
    assert _deliveries(det._nats_subjects(), subject) == 1
    det._handle_raw(_json.dumps(ev).encode(), subject=subject)
    assert [len(f) for f in det.frames] == [1]


def test_a_handler_patched_onto_the_base_class_also_keeps_the_wide_subject(monkeypatch):
    """A tracing wrapper or a test spy set on Detector itself: every
    instance then runs a replaced handler, and none is narrowed."""
    from opennvr_app_sdk import Detector
    original = Detector.handle_event
    monkeypatch.setattr(Detector, "handle_event", lambda self, event: original(self, event))
    assert _subjects(subject_pattern="opennvr.inference.tier0.>", consume_tier0=True) == [
        "opennvr.inference.tier0.>"]


def test_asking_for_the_subjects_is_quiet_and_repeatable(caplog):
    """It is a getter: the loop logs what it subscribed to, once."""
    det = _EchoDetector(_cfg(subject_pattern="opennvr.inference.tier0.>", consume_tier0=True),
                        AlertDispatcher([_RecorderChannel()]))
    with caplog.at_level("DEBUG", logger="opennvr_app_sdk.detector"):
        assert det._nats_subjects() == det._nats_subjects() == _NARROWED
    assert caplog.records == []


def test_what_the_narrowing_leaves_out_is_stated_exactly():
    """One or two tokens after tier0, other than <camera>.completed: not
    delivered. The docs say so; this pins it."""
    for subject in ("opennvr.inference.tier0.cam1.gate",
                    "opennvr.inference.tier0.cam1.audit",
                    "opennvr.inference.tier0.cam1.completed_v2",
                    "opennvr.inference.tier0.status"):
        assert _deliveries(["opennvr.inference.tier0.>"], subject) == 1
        assert _deliveries(_NARROWED, subject) == 0, subject


def test_the_narrowed_subjects_fit_what_the_pipeline_and_core_use():
    """The subjects the detect-pipeline publishes on, and the one core's own
    consumer subscribes to, taken from their source (neither is a dependency
    of the SDK, and the pipeline does not import without its model stack).

    The pipeline's ``*subject_for`` functions are lifted out of bus.py and
    CALLED, so renaming a parameter or building the string another way does
    not fail this; only a different subject does. Skipped outside the repo."""
    import ast
    import pathlib

    from opennvr_app_sdk import TIER0_FRAMES_SUBJECT, TIER0_LONG_SUBJECT, TIER0_SUBJECT
    assert [TIER0_FRAMES_SUBJECT, TIER0_LONG_SUBJECT] == _NARROWED
    assert TIER0_SUBJECT == "opennvr.inference.tier0.>"

    root = pathlib.Path(__file__).resolve().parents[3]
    bus = root / "detect-pipeline/detect_pipeline/bus.py"
    consumer = root / "server/services/tier0_track_consumer.py"
    if not (bus.is_file() and consumer.is_file()):
        _pytest.skip("detect-pipeline and server are not next to the SDK here")

    # Module-level string constants and the subject functions, nothing else.
    tree = ast.parse(bus.read_text())
    keep = [node for node in tree.body
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str))
            or (isinstance(node, ast.FunctionDef) and node.name.endswith("subject_for"))]
    scope: dict = {}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(bus), "exec"), scope)  # noqa: S102
    published = {name: fn("cam1") for name, fn in scope.items()
                 if callable(fn) and name.endswith("subject_for")}
    if "subject_for" not in published:
        _pytest.skip("bus.py no longer has subject_for(): this check needs rewriting")

    assert _deliveries(_NARROWED, published["subject_for"]) == 1, (
        f"a stock Detector is not sent the pipeline's frames on {published['subject_for']}")
    # Whatever else the pipeline publishes and a stock Detector is not sent
    # may only be the gate record. A new subject there fails here, on
    # purpose: decide whether apps need it, then update the SDK's subjects.
    undelivered = {s for s in published.values() if _deliveries(_NARROWED, s) == 0}
    assert undelivered <= {"opennvr.inference.tier0.cam1.gate"}, (
        f"detect-pipeline publishes on {sorted(undelivered)}, which a stock Detector "
        "does not subscribe to")
    assert all(_deliveries(_NARROWED, s) <= 1 for s in published.values())
    assert TIER0_FRAMES_SUBJECT in consumer.read_text(), (
        "core's tier0_track_consumer no longer names the SDK's frames subject")


# ── The stock-handler check against wrappers ───────────────────────

class _Proxy:
    """A transparent wrapper in the style of wrapt's FunctionWrapper (what
    tracing libraries install): a descriptor whose bound form forwards every
    attribute, ``__func__`` included, to the function it wraps."""

    def __init__(self, wrapped, calls):
        self._wrapped, self._calls = wrapped, calls

    def __get__(self, instance, owner):
        if instance is None:
            return self
        return _BoundProxy(self._wrapped.__get__(instance, owner), self._calls)

    def __getattr__(self, name):
        return getattr(self._wrapped, name)


class _BoundProxy:
    def __init__(self, bound, calls):
        self._bound, self._calls = bound, calls

    def __call__(self, *a, **kw):
        self._calls.append(a)
        return self._bound(*a, **kw)

    def __getattr__(self, name):                 # __func__, __self__, __name__ ...
        return getattr(self._bound, name)


@_pytest.mark.parametrize("name", ["handle_event", "_handle_raw", "_note_skipped_tier0"])
def test_a_transparent_proxy_on_the_base_class_keeps_the_wide_subject(monkeypatch, name):
    """Its bound form's __func__ IS the stock function; the check must not
    take that for an untouched handler."""
    from opennvr_app_sdk import Detector
    calls: list = []
    monkeypatch.setattr(Detector, name, _Proxy(Detector.__dict__[name], calls))
    det = _EchoDetector(_cfg(subject_pattern="opennvr.inference.tier0.>", consume_tier0=True),
                        AlertDispatcher([_RecorderChannel()]))
    assert getattr(det, name).__func__ is not None          # the proxy does forward it
    assert det._nats_subjects() == ["opennvr.inference.tier0.>"]


def test_a_proxy_on_a_subclass_or_instance_keeps_the_wide_subject():
    from opennvr_app_sdk import Detector

    class _Traced(_EchoDetector):
        handle_event = _Proxy(Detector.__dict__["handle_event"], [])

    assert _subjects(_Traced, subject_pattern="opennvr.inference.tier0.>",
                     consume_tier0=True) == ["opennvr.inference.tier0.>"]
    det = _EchoDetector(_cfg(subject_pattern="opennvr.inference.tier0.>", consume_tier0=True),
                        AlertDispatcher([_RecorderChannel()]))
    det._handle_raw = _BoundProxy(det._handle_raw, [])
    assert det._nats_subjects() == ["opennvr.inference.tier0.>"]


def test_an_ordinary_subclass_is_still_narrowed():
    """on_detections, setup, state_snapshot, extra methods: none of them is
    a handler, so every real detector app keeps the saving."""
    class _App(_EchoDetector):
        def setup(self):
            self.n = 0

        def on_detections(self, camera_id, detections, event):
            return []

        def helper(self):
            return 1

    class _Deeper(_App):
        pass

    for cls in (_App, _Deeper):
        assert _subjects(cls, subject_pattern="opennvr.inference.tier0.>",
                         consume_tier0=True) == _NARROWED


def test_a_facade_app_is_narrowed(tmp_path):
    """The App facade compiles to a Detector subclass; it is how most apps
    are written, so it must get the narrowed subjects through its own
    config loader and default subject."""
    from opennvr_app_sdk import App
    app = App("subject-check", name="Subject Check")

    cfg_file = tmp_path / "config.yml"
    cfg_file.write_text('nats_url: "nats://x:4222"\n')
    cfg = app.load_config(str(cfg_file))
    assert cfg.subject_pattern == "opennvr.inference.tier0.>"      # what it asks for
    cfg.contract_port, cfg.contract_bind_host = 0, "127.0.0.1"
    det = app.detector_class()(cfg, AlertDispatcher([_RecorderChannel()]))
    assert det._nats_subjects() == _NARROWED
    assert app.manifest().subscribes == "opennvr.inference.tier0.>"


# ── Randomized: the two subjects against the wide one ──────────────

def test_narrowed_delivery_equals_wide_minus_short_non_frame_subjects():
    """For any subject: never delivered twice; delivered exactly when the
    wide subject would deliver it and it is not a one- or two-token subject
    other than <camera>.completed."""
    import random
    rng = random.Random(1136)
    tokens = ["cam1", "cam22", "front", "door", "completed", "gate", "audit", "sub",
              "v2", "192", "168", "completed_v2", "a-b", "x_y"]
    prefixes = ["opennvr.inference.tier0", "opennvr.inference.yolov8", "opennvr.inference",
                "opennvr.tier0", "opennvr.alerts.app"]
    checked = 0
    for _ in range(4000):
        prefix = rng.choice(prefixes)
        tail = [rng.choice(tokens) for _ in range(rng.randint(0, 5))]
        subject = ".".join([prefix] + tail)
        wide = _deliveries(["opennvr.inference.tier0.>"], subject)
        narrowed = _deliveries(_NARROWED, subject)
        assert narrowed <= 1, subject
        after = subject.split(".")[3:] if subject.startswith("opennvr.inference.tier0.") else None
        if not wide:
            assert narrowed == 0, subject
            continue
        short_non_frame = len(after) <= 2 and not (len(after) == 2 and after[1] == "completed")
        assert narrowed == (0 if short_non_frame else 1), subject
        checked += 1
    assert checked > 500


# ── The real subscribe loop over a broker that matches like NATS ───

class _Broker:
    """An in-process stand-in for the NATS server: subscriptions, and
    delivery by NATS subject matching. One message per matching
    subscription, as the server does."""

    def __init__(self):
        self.subs: list = []
        self.subscribed: list[str] = []

    async def connect(self, **kwargs):
        return _BrokerClient(self)

    async def publish(self, subject: str, data: bytes):
        for pattern, cb in list(self.subs):
            if _nats_match(pattern, subject):
                await cb(SimpleNamespace(subject=subject, data=data))


class _BrokerClient:
    def __init__(self, broker):
        self._broker = broker
        self.is_closed = False

    async def subscribe(self, subject, cb=None, **kwargs):
        self._broker.subs.append((subject, cb))
        self._broker.subscribed.append(subject)
        return SimpleNamespace(unsubscribe=lambda: None)

    async def drain(self):
        self.is_closed = True

    async def close(self):
        self.is_closed = True


def _run_loop_over_broker(det_cls, stream, monkeypatch, **cfg):
    """Run det_cls's real _run_nats_loop against a _Broker, publish
    ``stream`` ([(subject, payload)]), return (detector, broker)."""
    import asyncio
    import json as _json
    import sys as _sys

    broker = _Broker()
    monkeypatch.setitem(_sys.modules, "nats", SimpleNamespace(connect=broker.connect))
    det = det_cls(_cfg(nats_url="nats://broker:4222", nats_token=None, **cfg),
                  AlertDispatcher([_RecorderChannel()]))

    async def scenario():
        loop_task = asyncio.create_task(det._run_nats_loop(once=False))
        for _ in range(200):                      # until the app has subscribed
            if broker.subs:
                break
            await asyncio.sleep(0.005)
        assert broker.subs, "the loop never subscribed"
        for subject, payload in stream:
            await broker.publish(subject, _json.dumps(payload).encode())
        for _ in range(200):                      # let the loop drain its queue
            await asyncio.sleep(0.005)
            if getattr(det, "_drained", lambda: True)():
                break
        await asyncio.sleep(0.05)
        det.stop()
        loop_task.cancel()
        try:
            await loop_task
        except BaseException:                     # noqa: BLE001
            pass

    asyncio.run(scenario())
    return det, broker


def _camera_stream():
    """What three cameras put on the bus: a frame and a gate record per
    processed frame. cam1 and cam2 as core names them, plus a dotted id."""
    def frame(cam, n):
        ev = _tier0_ev()
        ev["camera_id"] = cam
        ev["tracks"] = [dict(ev["tracks"][0], id=i) for i in range(n)]
        return ev

    def gate(cam):
        ev = _gate_ev()
        ev["camera_id"] = cam
        return ev

    stream = []
    for cam, counts in (("cam1", [2, 2, 2, 1, 1]), ("cam2", [3, 3]), ("front.door", [1, 1, 1])):
        for n in counts:
            stream.append((f"opennvr.inference.tier0.{cam}.completed", frame(cam, n)))
            stream.append((f"opennvr.inference.tier0.{cam}.gate", gate(cam)))
    # Other traffic on the bus that a Tier-0-only app must not be sent.
    stream.append(("opennvr.inference.yolov8.cam1.completed", _event(4)))
    return stream


class _PerCamera(_EchoDetector):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.series: dict = {}
        self.delivered: list[str] = []

    def on_detections(self, camera_id, detections, event):
        self.series.setdefault(camera_id, []).append(len(detections))
        return []


def test_real_loop_narrowed_gets_every_frame_once_and_no_core_gate_record(monkeypatch):
    stream = _camera_stream()
    det, broker = _run_loop_over_broker(
        _PerCamera, stream, monkeypatch,
        subject_pattern="opennvr.inference.tier0.>", consume_tier0=True)
    assert broker.subscribed == _NARROWED
    # Every frame, in order, once; never an empty frame from a gate record.
    assert det.series == {"cam1": [2, 2, 2, 1, 1], "cam2": [3, 3], "front.door": [1, 1, 1]}
    assert det._events_seen == 10
    # What the broker sent the app: 10 frames + the 3 gate records of the
    # dotted camera id, out of 21 published.
    sent = [s for s, _ in stream if _deliveries(broker.subscribed, s)]
    assert len(sent) == 13
    assert not [s for s in sent if s.endswith(".gate") and ".front.door." not in s]


def test_real_loop_same_results_narrowed_and_wide(monkeypatch):
    """An app that replaces handle_event (and calls the stock one) stays on
    the wide subject: it is sent everything, and ends with the same counts."""
    class _Wide(_PerCamera):
        def handle_event(self, event):
            return super().handle_event(event)

    stream = _camera_stream()
    narrowed, nb = _run_loop_over_broker(
        _PerCamera, stream, monkeypatch,
        subject_pattern="opennvr.inference.tier0.>", consume_tier0=True)
    wide, wb = _run_loop_over_broker(
        _Wide, stream, monkeypatch,
        subject_pattern="opennvr.inference.tier0.>", consume_tier0=True)
    assert wb.subscribed == ["opennvr.inference.tier0.>"]
    assert narrowed.series == wide.series
    assert narrowed._events_seen == wide._events_seen == 10
    assert sum(_deliveries(wb.subscribed, s) for s, _ in stream) == 20     # all of Tier-0
    assert sum(_deliveries(nb.subscribed, s) for s, _ in stream) == 13


def test_real_loop_other_subjects_behave_as_before(monkeypatch):
    """The wide inference subject is not touched: adapter events and Tier-0
    both arrive, gate records are dropped in handle_event."""
    stream = _camera_stream()
    det, broker = _run_loop_over_broker(
        _PerCamera, stream, monkeypatch,
        subject_pattern="opennvr.inference.>", consume_tier0=True)
    assert broker.subscribed == ["opennvr.inference.>"]
    assert det.series["cam1"] == [2, 2, 2, 1, 1]
    assert det.series["cam-1"] == [4]                        # the adapter event too
    assert det._events_seen == 11
