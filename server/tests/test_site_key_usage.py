# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Who still calls core with the site key: one audit row per caller a day."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from services import site_key_usage


def _request(ip: str, path: str = "/api/v1/internal/camera-agent/cameras"):
    return SimpleNamespace(client=SimpleNamespace(host=ip), url=SimpleNamespace(path=path))


@pytest.fixture
def recorded(monkeypatch):
    calls: list[tuple[str, str]] = []
    site_key_usage.reset()
    monkeypatch.setattr(site_key_usage, "_spawn", lambda ip, path: calls.append((ip, path)))
    yield calls
    site_key_usage.reset()


def test_a_caller_is_recorded_once_a_day(recorded, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(site_key_usage.time, "monotonic", lambda: now[0])
    site_key_usage.note(_request("172.30.0.7"))
    site_key_usage.note(_request("172.30.0.7", "/api/v1/apps/register"))
    site_key_usage.note(_request("172.30.0.8"))
    assert recorded == [("172.30.0.7", "/api/v1/internal/camera-agent/cameras"),
                        ("172.30.0.8", "/api/v1/internal/camera-agent/cameras")]
    now[0] += site_key_usage.WINDOW_SECONDS
    site_key_usage.note(_request("172.30.0.7"))
    assert len(recorded) == 3


@pytest.mark.parametrize("ip", ["127.0.0.1", "::1", "testclient"])
def test_loopback_callers_are_left_out(recorded, ip):
    site_key_usage.note(_request(ip))
    assert recorded == []


def test_no_request_or_no_peer_is_ignored(recorded):
    site_key_usage.note(None)
    site_key_usage.note(SimpleNamespace(client=None, url=None))
    assert recorded == []


def test_the_record_names_the_container(monkeypatch):
    rows = []

    class _Db:
        def close(self):
            rows.append("closed")

    from services import audit_service

    monkeypatch.setattr(audit_service, "_audit_session", lambda: _Db())
    monkeypatch.setattr(audit_service, "write_audit_log", lambda db, **kw: rows.append(kw))
    monkeypatch.setattr(site_key_usage, "_reverse_name", lambda ip: "opennvr_loitering_detection.opennvr_apps")
    site_key_usage._record("172.30.0.7", "/api/v1/apps/register")
    assert rows[0]["action"] == "site_key.used"
    assert rows[0]["details"] == {"ip": "172.30.0.7", "host": "opennvr_loitering_detection.opennvr_apps",
                                  "path": "/api/v1/apps/register"}
    assert rows[-1] == "closed"


def test_a_failed_write_never_reaches_the_caller(monkeypatch):
    from services import audit_service

    class _Db:
        def close(self):
            pass

    def boom(db, **kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(audit_service, "_audit_session", lambda: _Db())
    monkeypatch.setattr(audit_service, "write_audit_log", boom)
    monkeypatch.setattr(site_key_usage, "_reverse_name", lambda ip: None)
    site_key_usage._record("172.30.0.7", "/x")  # does not raise


def test_both_site_key_doors_record_the_caller(monkeypatch):
    """The internal door and the apps registry both note an accepted site key."""
    from fastapi import FastAPI, Depends
    from fastapi.testclient import TestClient

    from core.config import settings
    from core.database import get_db
    from routers import internal_camera_agent
    from routers.apps import get_read_principal

    noted = []
    monkeypatch.setattr(site_key_usage, "note", lambda request: noted.append(request.url.path))
    monkeypatch.setattr(settings, "internal_api_key", "site-secret", raising=False)
    app = FastAPI()
    app.dependency_overrides[get_db] = lambda: None

    @app.get("/door", dependencies=[Depends(internal_camera_agent._require_internal_key)])
    def door():
        return {}

    @app.get("/registry")
    def registry(principal=Depends(get_read_principal)):
        return {}

    client = TestClient(app)
    assert client.get("/door", headers={"X-Internal-Api-Key": "site-secret"}).status_code == 200
    assert client.get("/registry", headers={"X-Internal-Api-Key": "site-secret"}).status_code == 200
    assert client.get("/door", headers={"X-Internal-Api-Key": "wrong"}).status_code == 401
    assert noted == ["/door", "/registry"]
