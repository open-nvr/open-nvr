# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Four routes that checked the caller was signed in and not which camera
they were asking about, or let the caller choose what the server would not:

* ``PUT /cameras/{id}`` applied a new address with none of the host checks
  that creating a camera runs, so an edit could point MediaMTX and the
  server's own probes at any host;
* ``GET /streams/token/{id}`` and ``/streams/playback-token/{id}`` minted a
  token for as long as the caller asked, and MediaMTX honours a token until
  it expires whatever has happened to the account since;
* ``GET /recordings/status/{id}`` answered for any camera id (the check
  itself came in with the permission work on main; held here too);
* ``GET /system/events`` listed recording-health events of every camera.

Run with:
    cd server && pytest tests/test_camera_scope_on_remaining_routes.py -v
"""
from __future__ import annotations

import datetime as _dt

if not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.timezone.utc  # noqa: UP017

import os
import secrets
import sys
import types as _types
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

from cryptography.fernet import Fernet  # noqa: E402

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

_lm = _types.ModuleType("core.logging_config")


class _L:
    def __getattr__(self, _n):
        return lambda *a, **k: None


_lm.__getattr__ = lambda _n: _L()
_lm.setup_logging = lambda *a, **k: None
sys.modules.setdefault("core.logging_config", _lm)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.auth as core_auth  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import (  # noqa: E402
    Camera, CameraEvent, CameraPermission, Permission, Role, RolePermission, SystemEvent, User,
)

MINE = "rtsp://192.168.1.50:554/main"


@pytest.fixture
def env(monkeypatch):
    import importlib

    # By module path: the package also exports some routers under these names.
    cameras_router, recordings_router, streams_router, system_router = (
        importlib.import_module(f"routers.{name}")
        for name in ("cameras", "recordings", "streams", "system"))
    from services import audit_service
    from services import camera_service as cs
    from services import mediamtx_jwt_service as jwt_mod

    monkeypatch.setattr(core_auth, "auth_logger", _L(), raising=False)
    monkeypatch.setattr(cameras_router, "camera_logger", _L(), raising=False)
    monkeypatch.setattr(cs, "camera_logger", _L(), raising=False)
    monkeypatch.setattr(cameras_router, "audit_request", lambda *a, **k: None)
    monkeypatch.setattr(audit_service, "audit_request", lambda *a, **k: None)
    monkeypatch.setattr(cameras_router, "_record_audit_log", lambda *a, **k: None)

    upserted: list[dict] = []

    async def _upsert_path(camera_id, camera_ip, config, transport_security=None):
        upserted.append({"camera_id": camera_id, "config": config})
        return {"status": "ok", "action": "replaced"}

    monkeypatch.setattr(cs.MediaMtxAdminService, "upsert_path", staticmethod(_upsert_path))

    minted: list[dict] = []

    def _stream_token(cls, **kw):
        minted.append(kw)
        return "tok"

    monkeypatch.setattr(jwt_mod.MediaMtxJwtService, "create_stream_token", classmethod(_stream_token))

    async def _status(camera_id, db):
        return {"recording_enabled": True}

    monkeypatch.setattr(recordings_router.MediaMtxAdminService, "get_recording_status",
                        staticmethod(_status))

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    SessionLocal = sessionmaker(bind=eng, expire_on_commit=False)
    db = SessionLocal()
    operator_role = Role(name="operator", description="")
    perms = [Permission(name=n, description="")
             for n in ("cameras.manage", "cameras.view", "live.view", "recordings.view", "alerts.view")]
    db.add_all([operator_role, *perms])
    db.flush()
    for perm in perms:
        db.add(RolePermission(role_id=operator_role.id, permission_id=perm.id))
    users = {}
    for name, superuser in (("owner", False), ("guard", False), ("stranger", False), ("root", True)):
        u = User(username=name, email=f"{name}@x", hashed_password="x", is_active=True,
                 is_superuser=superuser, password_set=True, role_id=operator_role.id)
        db.add(u)
        db.flush()
        users[name] = u
    cams = {}
    for name, owner, ip in (("gate", "owner", "192.168.1.50"), ("vault", "root", "192.168.1.60")):
        c = Camera(name=name, ip_address=ip, port=554, rtsp_url=f"rtsp://{ip}:554/main",
                   owner_id=users[owner].id, is_active=True)
        db.add(c)
        db.flush()
        cams[name] = c.id
        # Adding a camera grants its creator view+manage, as in production.
        db.add(CameraPermission(camera_id=c.id, user_id=users[owner].id,
                                can_view=True, can_manage=True))
    # The guard is granted the gate and nothing else.
    db.add(CameraPermission(camera_id=cams["gate"], user_id=users["guard"].id, can_view=True))
    for cam, kind in ((cams["gate"], "recording_stalled"), (cams["vault"], "recording_degraded")):
        db.add(CameraEvent(camera_id=cam, event_type=kind, event_state="active",
                           description=f"{kind} on camera {cam}", occurred_at=datetime.now(UTC)))
    db.add(SystemEvent(event_type="disk_pressure", event_state="active", severity="warning",
                       description="disk is filling", occurred_at=datetime.now(UTC)))
    db.commit()
    for u in users.values():
        db.refresh(u)
        _ = [p.name for p in (u.role.permissions or [])]
        db.expunge(u)
    db.close()

    app = FastAPI()
    for r in (cameras_router, streams_router, recordings_router, system_router):
        app.include_router(r.router, prefix="/api/v1")

    def _db():
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    current = {"user": users["owner"]}
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[core_auth.get_current_active_user] = lambda: current["user"]
    app.dependency_overrides[core_auth.get_current_user] = lambda: current["user"]
    with TestClient(app) as tc:
        yield SimpleNamespace(tc=tc, current=current, users=users, cams=cams, minted=minted,
                              upserted=upserted, SessionLocal=SessionLocal)


def _as(env, name):
    env.current["user"] = env.users[name]


def _row(env, name):
    s = env.SessionLocal()
    try:
        return s.get(Camera, env.cams[name])
    finally:
        s.close()


# ── editing a camera's address ─────────────────────────────────────────


@pytest.mark.parametrize("change", [
    {"rtsp_url": "rtsp://attacker.example.com:554/x"},
    {"rtsp_url": "rtsp://8.8.8.8:554/x"},
    {"rtsp_url": "rtsp://169.254.169.254/latest/meta-data"},
    {"substream_url": "rtsp://8.8.8.8:554/sub"},
    {"ip_address": "8.8.8.8"},
])
def test_an_edit_cannot_point_a_camera_at_a_host_outside_the_network(env, change):
    """Creating a camera refuses such a host; an edit used to accept it, and
    MediaMTX was then told to pull from it."""
    r = env.tc.put(f"/api/v1/cameras/{env.cams['gate']}", json=change)
    assert r.status_code == 403, r.text
    assert "non-internal address" in r.json()["detail"]
    row = _row(env, "gate")
    assert (row.rtsp_url, row.substream_url, row.ip_address) == (MINE, None, "192.168.1.50")
    assert env.upserted == [], "MediaMTX was re-provisioned by a refused edit"


def test_an_edit_inside_the_network_still_goes_through(env):
    r = env.tc.put(f"/api/v1/cameras/{env.cams['gate']}",
                   json={"rtsp_url": "rtsp://192.168.1.51:554/main"})
    assert r.status_code == 200, r.text
    assert _row(env, "gate").rtsp_url == "rtsp://192.168.1.51:554/main"


def test_a_camera_already_on_an_outside_address_can_still_be_renamed(env):
    """Only the address fields an edit changes are checked: the edit form
    re-submits the address it was filled with."""
    s = env.SessionLocal()
    s.get(Camera, env.cams["gate"]).rtsp_url = "rtsp://8.8.8.8:554/x"
    s.commit()
    s.close()
    r = env.tc.put(f"/api/v1/cameras/{env.cams['gate']}",
                   json={"name": "Front gate", "rtsp_url": "rtsp://8.8.8.8:554/x"})
    assert r.status_code == 200, r.text
    assert _row(env, "gate").name == "Front gate"


def test_creating_a_camera_checks_the_sub_stream_address_too():
    from fastapi import HTTPException

    from routers.cameras import _reject_external_camera_hosts

    ok = SimpleNamespace(ip_address="192.168.1.50", rtsp_url=MINE,
                         substream_url="rtsp://192.168.1.50:554/sub")
    _reject_external_camera_hosts(ok)
    with pytest.raises(HTTPException) as exc:
        _reject_external_camera_hosts(SimpleNamespace(
            ip_address="192.168.1.50", rtsp_url=MINE, substream_url="rtsp://8.8.8.8/sub"))
    assert exc.value.status_code == 403 and "substream_url" in exc.value.detail


# ── how long a stream token lives ──────────────────────────────────────


@pytest.mark.parametrize("route,longest", [("token", 60), ("playback-token", 30)])
def test_a_stream_token_lives_no_longer_than_the_servers_limit(env, route, longest):
    """MediaMTX never asks core whether the user still exists, so a token
    works until it expires. Ten years was there for the asking."""
    cam = env.cams["gate"]
    for asked, got in ((5256000, longest), (longest + 1, longest), (10, 10), (0, 1), (-5, 1)):
        env.minted.clear()
        r = env.tc.get(f"/api/v1/streams/{route}/{cam}", params={"expiry_minutes": asked})
        assert r.status_code == 200, r.text
        assert r.json()["expires_in_minutes"] == got, asked
        assert env.minted[-1]["expiry_minutes"] == got, asked
    env.minted.clear()
    assert env.tc.get(f"/api/v1/streams/{route}/{cam}").json()["expires_in_minutes"] == longest
    assert env.minted[-1]["expiry_minutes"] == longest


# ── recording status ───────────────────────────────────────────────────


def test_recording_status_is_for_cameras_the_caller_may_view(env):
    gate, vault = env.cams["gate"], env.cams["vault"]
    for who, cam, code in (("owner", gate, 200), ("guard", gate, 200), ("root", vault, 200),
                           ("root", gate, 200), ("guard", vault, 403), ("stranger", gate, 403),
                           ("owner", vault, 403), ("stranger", 99999, 404)):
        _as(env, who)
        r = env.tc.get(f"/api/v1/recordings/status/{cam}")
        assert r.status_code == code, (who, cam, r.text)
        if code == 200:
            assert r.json() == {"camera_id": cam, "recording_enabled": True, "status": "active"}
        else:
            assert "recording_enabled" not in r.json()


def test_recording_status_does_not_repeat_an_internal_error(env, monkeypatch):
    import importlib

    recordings_router = importlib.import_module("routers.recordings")

    async def _boom(camera_id, db):
        raise RuntimeError("connect to http://mediamtx:9997 with token abc failed")

    monkeypatch.setattr(recordings_router.MediaMtxAdminService, "get_recording_status",
                        staticmethod(_boom))
    body = env.tc.get(f"/api/v1/recordings/status/{env.cams['gate']}").json()
    assert body["status"] == "error" and "mediamtx" not in str(body) and "abc" not in str(body)


# ── recording-health events in the alert history ───────────────────────


def _event_cameras(env, who, **params):
    _as(env, who)
    r = env.tc.get("/api/v1/system/events", params=params)
    assert r.status_code == 200, r.text
    events = r.json()["events"]
    return sorted(e["camera_id"] for e in events if e["camera_id"] is not None), events


def test_system_events_list_camera_alerts_only_for_cameras_the_caller_may_view(env):
    gate, vault = env.cams["gate"], env.cams["vault"]
    assert _event_cameras(env, "root")[0] == sorted([gate, vault])
    assert _event_cameras(env, "owner")[0] == [gate]
    assert _event_cameras(env, "guard")[0] == [gate]
    cams, events = _event_cameras(env, "stranger")
    assert cams == [], "a user with no cameras saw another camera's recording alert"
    assert "vault" not in str(events) and "gate" not in str(events)
    # Host alerts are not about a camera: everyone signed in still sees them.
    assert [e["event_type"] for e in events] == ["disk_pressure"]
    assert _event_cameras(env, "root", include_camera_alerts=False)[0] == []
