# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Authorization on the IP-keyed ONVIF routes (CWE-862 / CWE-639).

Reported by Furkan Arslan: every ``/camera/{ip}/...`` route and
``/connect`` in routers/onvif.py checked only that the IP lay inside the
camera LAN, so any authenticated user — one with no cameras at all —
could PTZ, read the stream URI of, or relay credentials at ANY camera on
the LAN, while the sibling ``/cameras/{id}/ptz/...`` routes correctly
required ownership. The routes now require ownership, a CameraPermission
grant (can_view for reads, can_manage for control) or superuser on a
registered camera; onboarding an UNREGISTERED device (the Add Camera
wizard's connect → profiles → stream-uri) needs ``onvif.discover`` (it
probes an arbitrary LAN address), and PTZ against an unregistered IP is
refused.
"""

from __future__ import annotations

import os
import secrets
import sys
import types as _types
from datetime import datetime, timezone
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HERE))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_onvif_authz.db")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

_lm = _types.ModuleType("core.logging_config")


class _L:
    def __getattr__(self, _n):
        return lambda *a, **k: None


for _name in ("main_logger", "api_logger", "auth_logger"):
    setattr(_lm, _name, _L())
_lm.__getattr__ = lambda _n: _L()
_lm.setup_logging = lambda *a, **k: None
sys.modules.setdefault("core.logging_config", _lm)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import joinedload, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from core.auth import get_current_active_user, get_current_superuser  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import (  # noqa: E402
    Camera,
    CameraPermission,
    Permission,
    Role,
    RolePermission,
    User,
)
from routers import onvif as onvif_router  # noqa: E402

OWNER, VIEWER, MANAGER, STRANGER, ROOT = 1, 2, 3, 4, 5
CAM_IP = "10.0.0.7"
NEW_IP = "10.0.0.99"           # nobody has registered this device


@pytest.fixture()
def harness(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    s = factory()
    # Every user holds ptz.control: the PTZ routes gate on that RBAC
    # permission (as /cameras/{id}/ptz/* does) BEFORE the per-camera grant
    # under test, so without it every PTZ call would be a 403 for the
    # permission and the ownership/grant assertions would prove nothing.
    s.add(Role(id=1, name="admin"))
    s.add(Permission(id=1, name="ptz.control", description="ptz"))
    s.add(RolePermission(role_id=1, permission_id=1))
    for uid, name in ((OWNER, "owner"), (VIEWER, "viewer"), (MANAGER, "manager"),
                      (STRANGER, "stranger")):
        s.add(User(id=uid, username=name, email=f"{name}@x",
                   hashed_password="x", role_id=1))
    s.add(User(id=ROOT, username="root", email="root@x", hashed_password="x",
               role_id=1, is_superuser=True))
    s.add(Camera(id=1, name="Gate", ip_address=CAM_IP, owner_id=OWNER,
                 is_active=True, rtsp_url="rtsp://gate/stream"))
    # The owner added the camera, which grants its creator view+manage.
    s.add(CameraPermission(user_id=OWNER, camera_id=1, can_view=True,
                           can_manage=True))
    s.add(CameraPermission(user_id=VIEWER, camera_id=1, can_view=True,
                           can_manage=False))
    s.add(CameraPermission(user_id=MANAGER, camera_id=1, can_view=True,
                           can_manage=True))
    s.commit()
    s.close()

    # The camera LAN check is a network rule, not what is under test;
    # the ONVIF calls themselves are stubbed — no device is contacted.
    monkeypatch.setattr(onvif_router, "_assert_ip_in_camera_lan",
                        lambda ip, db: None)

    async def _ok(*a, **k):
        return {"ok": True}

    for fn in ("ptz_continuous_move", "ptz_stop", "ptz_presets",
               "connect_and_get_profiles", "fetch_profiles_digest",
               "fetch_profiles", "get_stream_uri_digest", "get_stream_uri",
               "get_system_datetime"):
        monkeypatch.setattr(onvif_router, fn, _ok)

    app = FastAPI()
    app.include_router(onvif_router.router)
    state = {"uid": STRANGER}

    def _db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    def _user():
        # The User outlives this session, and RequirePermission reads
        # user.role.permissions: load them eagerly, or the lazy load on a
        # closed session raises DetachedInstanceError.
        session = factory()
        try:
            return (session.query(User)
                    .options(joinedload(User.role).joinedload(Role.permissions))
                    .filter(User.id == state["uid"]).one())
        finally:
            session.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_active_user] = _user
    with TestClient(app) as client:
        yield client, state, factory


_CREDS = {"username": "admin", "password": "secret", "profileToken": "p0"}


def _as(state, uid):
    state["uid"] = uid


def test_stranger_is_refused_everything_on_a_registered_camera(harness):
    client, state, _ = harness
    _as(state, STRANGER)
    assert client.post(f"/camera/{CAM_IP}/ptz/move", params={**_CREDS, "x": 0.5}).status_code == 403
    assert client.post(f"/camera/{CAM_IP}/ptz/stop", params=_CREDS).status_code == 403
    assert client.post(f"/camera/{CAM_IP}/ptz/preset",
                       params={**_CREDS, "action": "getPresets"}).status_code == 403
    assert client.get(f"/camera/{CAM_IP}/stream-uri", params=_CREDS).status_code == 403
    assert client.get(f"/camera/{CAM_IP}/profiles", params=_CREDS).status_code == 403
    assert client.get(f"/camera/{CAM_IP}/time").status_code == 403
    assert client.post("/connect", params={"ip": CAM_IP, "username": "a",
                                          "password": "b"}).status_code == 403


def test_creator_and_superuser_pass(harness):
    client, state, _ = harness
    for uid in (OWNER, ROOT):
        _as(state, uid)
        assert client.post(f"/camera/{CAM_IP}/ptz/move", params={**_CREDS, "x": 0.5}).status_code == 200
        assert client.get(f"/camera/{CAM_IP}/stream-uri", params=_CREDS).status_code == 200
        assert client.post("/connect", params={"ip": CAM_IP, "username": "a",
                                              "password": "b"}).status_code == 200


def test_grants_are_tiered_view_versus_manage(harness):
    client, state, _ = harness
    _as(state, VIEWER)
    assert client.get(f"/camera/{CAM_IP}/profiles", params=_CREDS).status_code == 200
    assert client.get(f"/camera/{CAM_IP}/time").status_code == 200
    assert client.post(f"/camera/{CAM_IP}/ptz/move", params={**_CREDS, "x": 0.5}).status_code == 403
    assert client.post(f"/camera/{CAM_IP}/ptz/preset",
                       params={**_CREDS, "action": "setPreset", "name": "x"}).status_code == 403
    _as(state, MANAGER)
    assert client.post(f"/camera/{CAM_IP}/ptz/move", params={**_CREDS, "x": 0.5}).status_code == 200
    assert client.post(f"/camera/{CAM_IP}/ptz/preset",
                       params={**_CREDS, "action": "setPreset", "name": "x"}).status_code == 200


def _grant_discover(factory):
    session = factory()
    session.add(Permission(id=2, name="onvif.discover", description="discover"))
    session.add(RolePermission(role_id=1, permission_id=2))
    session.commit()
    session.close()


def test_onboarding_an_unregistered_device_needs_onvif_discover(harness):
    """Probing a device nobody has registered is discovery: without
    onvif.discover a signed-in user cannot make core talk to an arbitrary
    LAN address."""
    client, state, _ = harness
    _as(state, STRANGER)
    assert client.post("/connect", params={"ip": NEW_IP, "username": "a",
                                          "password": "b"}).status_code == 403
    assert client.get(f"/camera/{NEW_IP}/profiles", params=_CREDS).status_code == 403
    assert client.get(f"/camera/{NEW_IP}/stream-uri", params=_CREDS).status_code == 403


def test_onboarding_an_unregistered_device_still_works_but_not_ptz(harness):
    """The Add Camera wizard: connect → profiles → stream-uri on a device
    nobody has registered yet keeps working for a user with onvif.discover.
    Driving its PTZ is not onboarding."""
    client, state, factory = harness
    _grant_discover(factory)
    _as(state, STRANGER)
    assert client.post("/connect", params={"ip": NEW_IP, "username": "a",
                                          "password": "b"}).status_code == 200
    assert client.get(f"/camera/{NEW_IP}/profiles", params=_CREDS).status_code == 200
    assert client.get(f"/camera/{NEW_IP}/stream-uri", params=_CREDS).status_code == 200
    assert client.post(f"/camera/{NEW_IP}/ptz/move", params={**_CREDS, "x": 0.5}).status_code == 403
    assert client.post(f"/camera/{NEW_IP}/ptz/preset",
                       params={**_CREDS, "action": "getPresets"}).status_code == 403



def test_scanning_the_lan_needs_onvif_discover(harness, monkeypatch):
    """The Add Camera dialog's Discover tab: the sweep, its plan and the
    host agent's multicast probe are what onvif.discover grants. They were
    superuser-only, so an Operator (who holds onvif.discover and
    cameras.manage) got "Not enough permissions" on opening the dialog."""
    client, state, factory = harness
    # Nothing to scan: /discover answers 400, which is past the gate.
    monkeypatch.setattr(onvif_router, "get_camera_lan_subnets", lambda db: [])
    monkeypatch.setattr(onvif_router, "detect_local_subnets", lambda: [])
    routes = ("/discover/plan", "/discover/agent?refresh=false", "/discover")
    _as(state, STRANGER)
    for path in routes:
        assert client.get(path).status_code == 403, path

    def _passes():
        assert client.get("/discover/plan").json()["scan_cidrs"] == []
        assert client.get("/discover/agent?refresh=false").status_code == 200
        assert client.get("/discover").status_code == 400

    _as(state, ROOT)          # a superuser, before anyone holds the permission
    _passes()
    _grant_discover(factory)
    _as(state, STRANGER)
    _passes()


def test_the_upgrade_announces_who_now_scans():
    """onvif.discover already meant something (probing an unregistered
    device), so the upgrade takes nothing and names who now scans."""
    from services.enforcement_migrations import MIGRATIONS

    by_id = {m.id: m for m in MIGRATIONS}
    m = by_id["onvif-discover-scan"]
    assert m.announce and m.permission == "onvif.discover" and not m.strip

def test_a_deleted_camera_does_not_grant_or_block(harness):
    """Soft-deleted rows are not registered cameras: the IP behaves as
    unregistered (onboarding allowed, PTZ refused) even for the old owner."""
    client, state, factory = harness
    session = factory()
    session.get(Camera, 1).deleted_at = datetime.now(timezone.utc)
    session.commit()
    session.close()
    _as(state, OWNER)
    assert client.post(f"/camera/{CAM_IP}/ptz/move", params={**_CREDS, "x": 0.5}).status_code == 403
    _as(state, STRANGER)
    assert client.get(f"/camera/{CAM_IP}/profiles", params=_CREDS).status_code == 403
    _grant_discover(factory)
    assert client.get(f"/camera/{CAM_IP}/profiles", params=_CREDS).status_code == 200


def test_every_per_camera_onvif_route_is_authorized_structurally():
    """Reporter's suggestion: walk the real router and prove every route
    that names a camera (``{ip}`` in its path, or /connect) either gates
    on superuser or calls the per-camera authorization — so a future
    route cannot regress to "logged in is enough" unnoticed."""
    # No late imports here: an earlier test module may have swapped
    # sys.modules entries, and importing core.* mid-suite re-instantiates
    # Settings against the shipped MediaMTX hostnames (V-015 outside
    # Docker). Everything this test needs is imported at module top.
    import inspect

    checked = 0
    for route in onvif_router.router.routes:
        path = getattr(route, "path", "")
        if "{ip}" not in path and path != "/connect":
            continue
        checked += 1
        endpoint = route.endpoint
        deps = {d.call for d in getattr(route, "dependant", None).dependencies} \
            if getattr(route, "dependant", None) else set()
        src = inspect.getsource(endpoint)
        assert (get_current_superuser in deps
                or "_authorize_camera_ip(db, current_user, ip" in src), (
            f"{path} is reachable by any authenticated user with no "
            "per-camera authorization")
    assert checked >= 8, f"expected the per-camera routes to be found, saw {checked}"


def test_setting_the_camera_clock_is_a_device_write(harness, monkeypatch):
    """POST /camera/{ip}/time/sync was superuser-only. It now takes what
    its id-keyed twin (/cameras/{id}/time/sync-manual) takes:
    camera_device.write AND the manage tier on the camera at that address.
    Nobody may set the clock of a device nobody has registered."""
    client, state, factory = harness

    async def _set(*a, **k):
        return {"ok": True}

    monkeypatch.setattr(onvif_router, "set_system_datetime", _set)

    def sync(ip):
        return client.post(f"/camera/{ip}/time/sync",
                           params={"username": "a", "password": "b"}).status_code

    _as(state, ROOT)
    assert sync(CAM_IP) == 200 and sync(NEW_IP) == 200
    _as(state, MANAGER)
    assert sync(CAM_IP) == 403             # manages the camera, no device write
    session = factory()
    session.add(Permission(id=3, name="camera_device.write", description="device"))
    session.add(RolePermission(role_id=1, permission_id=3))
    session.commit()
    session.close()
    assert sync(CAM_IP) == 200
    _as(state, VIEWER)
    assert sync(CAM_IP) == 403             # views it only
    _as(state, STRANGER)
    assert sync(NEW_IP) == 403             # nobody registered this device
