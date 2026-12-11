# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The provider API (routers/provider_api.py): an installed plugin that owns
cameras, calling with its own key only, touching only its own cameras, and
acting for an admin only with a fresh user context core minted for it."""

from __future__ import annotations

import datetime as _dt

if not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.timezone.utc  # noqa: UP017

import os
import secrets
import sys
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

# Some test files put a stand-in core.logging_config in sys.modules that
# lacks loggers these routes import; use the real one here.
_stub = sys.modules.get("core.logging_config")
if _stub is not None and getattr(_stub, "__file__", None) is None:
    del sys.modules["core.logging_config"]

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

# ...and import what the routes reach for now, while it is the real one:
# pytest collects every file first, and a later one may stub it again.
import middleware.device_firewall  # noqa: E402, F401
import routers.cameras  # noqa: E402
import routers.pro_gateway  # noqa: E402
import routers.provider_api  # noqa: E402, F401
import services.audit_service  # noqa: E402
import services.mediamtx_admin_service  # noqa: E402
import services.mediamtx_startup_service  # noqa: E402, F401
from core.database import Base, get_db  # noqa: E402
from models import (  # noqa: E402
    Camera,
    CameraPermission,
    InstalledApp,
    Permission,
    Role,
    RolePermission,
    User,
)


def _app_row(app_id, provides, enabled=True):
    from services.app_keys import hash_key, mint_key

    plain, _ = mint_key(app_id)
    row = InstalledApp(id=app_id, name=app_id, version="1.0", url=f"http://{app_id}:9400",
                       manifest_json={"id": app_id, "provides": provides}, config_json={},
                       enabled=enabled, api_key_hash=hash_key(plain))
    return row, plain


@pytest.fixture
def env(monkeypatch):
    from core.config import settings
    from routers import provider_api
    from services import (
        audit_service,
        event_bus_service,
        mediamtx_jwt_service as jwt_mod,
        provider_probe,
        system_events,
    )
    from services.mediamtx_admin_service import MediaMtxAdminService
    from services.mediamtx_startup_service import MediaMtxStartupService

    monkeypatch.setattr(settings, "mediamtx_path_mode", "id", raising=False)
    monkeypatch.setattr(audit_service, "audit_request", lambda *a, **k: None)
    monkeypatch.setattr(jwt_mod.MediaMtxJwtService, "create_publish_token",
                        classmethod(lambda cls, **kw: f"tok:{kw['camera_path']}:{kw.get('extra_paths')}"))
    kicked: list[list[str]] = []

    async def fake_kick(paths):
        kicked.append(list(paths))
        return {"status": "ok", "kicked": list(paths), "errors": []}

    async def fake_provision(camera_id, force=False):
        return {"status": "ok"}

    async def fake_unprovision(*a, **k):
        return {"status": "ok"}

    monkeypatch.setattr(MediaMtxAdminService, "kick_path_sessions", staticmethod(fake_kick))
    monkeypatch.setattr(MediaMtxAdminService, "unprovision_path", staticmethod(fake_unprovision))
    monkeypatch.setattr(MediaMtxStartupService, "provision_camera_by_id", staticmethod(fake_provision))
    events: list[dict] = []
    monkeypatch.setattr(system_events, "record_system_event_edge",
                        lambda **kw: events.append(kw) or {**kw, "event_state": "active" if kw["active"] else "inactive"})

    async def fake_alert(**kw):
        return None

    monkeypatch.setattr(event_bus_service, "publish_system_alert", fake_alert)
    probed: list[tuple] = []

    async def fake_probe(provider_id, context, ips, username, password):
        probed.append((provider_id, context, ips, username, password))
        return [{"ip": ip, "status": "ok"} for ip in ips]

    monkeypatch.setattr(provider_probe, "probe_devices", fake_probe)

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    session_factory = sessionmaker(bind=eng, expire_on_commit=False)
    db = session_factory()
    manage = Permission(name="cameras.manage", description="")
    role = Role(name="operator", description="")
    viewer = Role(name="viewer", description="")
    db.add_all([manage, role, viewer])
    db.flush()
    db.add(RolePermission(role_id=role.id, permission_id=manage.id))
    users = {}
    for name, r in (("operator", role), ("viewer", viewer)):
        u = User(username=name, email=f"{name}@x", hashed_password="x", is_active=True,
                 is_superuser=False, password_set=True, role_id=r.id)
        db.add(u)
        db.flush()
        users[name] = u
    sites, sites_key = _app_row("sites", ["feature:sites"])
    other, other_key = _app_row("other", ["something"])
    db.add_all([sites, other])
    hand = Camera(name="Lobby", ip_address="10.0.0.7", port=554, owner_id=users["operator"].id,
                  is_active=True, rtsp_url="rtsp://10.0.0.7/s")
    db.add(hand)
    db.commit()
    hand_id = hand.id
    db.close()

    app = FastAPI()
    app.include_router(provider_api.router, prefix="/api/v1")

    def _db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _db

    def ctx(user="operator", app_id="sites"):
        """The grant core's gateway hands a plugin with a user's request."""
        from services.app_user_context import mint_user_grant

        with session_factory() as s:
            return mint_user_grant(s.get(InstalledApp, app_id), s.get(User, users[user].id))

    with TestClient(app) as tc:
        yield SimpleNamespace(tc=tc, SessionLocal=session_factory, sites_key=sites_key, other_key=other_key,
                              ctx=ctx, kicked=kicked, events=events, probed=probed, hand_id=hand_id)


def _h(key, user_ctx=None):
    h = {"X-Internal-Api-Key": key}
    if user_ctx:
        h["X-OpenNVR-User-Grant"] = user_ctx
    return h


def _add(env, ref="site:6/cam:1", **kw):
    body = {"name": "Gate", "external_ref": ref, "external_label": "MySite", **kw}
    return env.tc.post("/api/v1/internal/provider/cameras", json=body, headers=_h(env.sites_key, env.ctx()))


# ── who may call ─────────────────────────────────────────────────────────


def test_only_a_provider_with_its_own_key_may_call(env):
    from core.config import settings

    url = "/api/v1/internal/provider/cameras"
    assert env.tc.get(url).status_code == 401
    assert env.tc.get(url, headers=_h(settings.internal_api_key)).status_code == 401  # the site key
    assert env.tc.get(url, headers=_h("oak_sites_" + "0" * 32)).status_code == 401  # forged
    assert env.tc.get(url, headers=_h(env.other_key)).status_code == 403  # provides no feature
    assert env.tc.get(url, headers=_h(env.sites_key)).status_code == 200


def test_a_disabled_provider_may_not_call(env):
    with env.SessionLocal() as s:
        s.get(InstalledApp, "sites").enabled = False
        s.commit()
    assert env.tc.get("/api/v1/internal/provider/cameras", headers=_h(env.sites_key)).status_code == 403


def test_acting_for_a_user_needs_a_fresh_context_of_a_camera_manager(env):
    url = "/api/v1/internal/provider/cameras"
    body = {"name": "Gate", "external_ref": "r1"}
    assert env.tc.post(url, json=body, headers=_h(env.sites_key)).status_code == 401
    assert env.tc.post(url, json=body, headers=_h(env.sites_key, "not.a.jwt")).status_code == 401
    # Minted for another app: not this provider's.
    assert env.tc.post(url, json=body, headers=_h(env.sites_key, env.ctx(app_id="other"))).status_code == 401
    # A viewer may not add cameras.
    assert env.tc.post(url, json=body, headers=_h(env.sites_key, env.ctx(user="viewer"))).status_code == 403


# ── cameras ──────────────────────────────────────────────────────────────


def test_a_provider_adds_and_owns_its_cameras(env):
    r = _add(env, control_via_provider=True, publisher_substream=True, username="admin", password="pw1")
    assert r.status_code == 201, r.text
    cam = r.json()
    assert cam["external_ref"] == "site:6/cam:1" and cam["control_via_provider"] and cam["publisher_substream"]
    assert cam["has_password"] and "password" not in cam and cam["sub_stream_name"]
    with env.SessionLocal() as s:
        row = s.get(Camera, cam["id"])
        assert row.managed_by == "sites" and row.source_type == "publisher"
        assert row.encrypted_password and row.encrypted_password != "pw1"
    listed = env.tc.get("/api/v1/internal/provider/cameras", headers=_h(env.sites_key)).json()
    # Only its own: not the camera added by hand.
    assert [c["id"] for c in listed] == [cam["id"]]
    assert _add(env).status_code == 409  # the same reference twice


def test_a_provider_touches_only_its_own_cameras(env):
    with env.SessionLocal() as s:
        s.get(InstalledApp, "other").manifest_json = {"provides": ["feature:sites"]}
        s.commit()
    hand = env.hand_id
    for method, path in (("post", f"/cameras/{hand}/publish-token"), ("post", f"/cameras/{hand}/kick"),
                         ("patch", f"/cameras/{hand}"), ("delete", f"/cameras/{hand}")):
        r = getattr(env.tc, method)(f"/api/v1/internal/provider{path}", headers=_h(env.sites_key, env.ctx()),
                                     **({"json": {}} if method == "patch" else {}))
        assert r.status_code == 404, (method, path, r.status_code)


def test_publish_tokens_cover_the_sub_path_only_when_it_has_one(env):
    plain = _add(env, ref="a").json()
    with_sub = _add(env, ref="b", publisher_substream=True).json()
    t1 = env.tc.post(f"/api/v1/internal/provider/cameras/{plain['id']}/publish-token", headers=_h(env.sites_key)).json()
    t2 = env.tc.post(f"/api/v1/internal/provider/cameras/{with_sub['id']}/publish-token", headers=_h(env.sites_key)).json()
    assert t1["sub_stream_name"] is None and t1["token"].endswith(":[]")
    assert t2["sub_stream_name"] == with_sub["sub_stream_name"] and with_sub["sub_stream_name"] in t2["token"]


def test_kick_ends_both_paths(env):
    cam = _add(env).json()
    env.tc.post(f"/api/v1/internal/provider/cameras/{cam['id']}/kick", headers=_h(env.sites_key))
    assert env.kicked[-1][0] == cam["stream_name"] and env.kicked[-1][1].endswith("-sub")


def test_update_and_delete_act_for_the_user(env):
    cam = _add(env).json()
    url = f"/api/v1/internal/provider/cameras/{cam['id']}"
    r = env.tc.patch(url, json={"external_label": "Shop 2", "password": ""}, headers=_h(env.sites_key, env.ctx()))
    assert r.status_code == 200 and r.json()["external_label"] == "Shop 2" and not r.json()["has_password"]
    assert env.tc.delete(url, headers=_h(env.sites_key)).status_code == 401  # no user context
    assert env.tc.delete(url, headers=_h(env.sites_key, env.ctx())).status_code == 200
    with env.SessionLocal() as s:
        assert s.get(Camera, cam["id"]).deleted_at is not None
    assert env.tc.get("/api/v1/internal/provider/cameras", headers=_h(env.sites_key)).json() == []


def test_release_hands_a_camera_back_with_its_recordings(env):
    cam = _add(env, control_via_provider=True).json()
    url = f"/api/v1/internal/provider/cameras/{cam['id']}/release"
    assert env.tc.post(url, headers=_h(env.sites_key)).status_code == 401  # for a user only
    r = env.tc.post(url, headers=_h(env.sites_key, env.ctx()))
    assert r.status_code == 200 and env.kicked[-1][0] == cam["stream_name"]
    with env.SessionLocal() as s:
        row = s.get(Camera, cam["id"])
        assert row.deleted_at is None and row.managed_by is None and not row.control_via_provider
    # No longer its own.
    assert env.tc.post(url, headers=_h(env.sites_key, env.ctx())).status_code == 404


def test_a_providers_audit_rows_are_its_own(env, monkeypatch):
    from services import audit_service

    rows = []
    monkeypatch.setattr(audit_service, "audit_request", lambda db, req, **kw: rows.append(kw))
    url = "/api/v1/internal/provider/audit"
    r = env.tc.post(url, json={"action": "site.create", "entity_type": "site", "entity_id": "6"},
                    headers=_h(env.sites_key, env.ctx()))
    assert r.status_code == 204
    assert rows[-1]["action"] == "sites.site.create" and rows[-1]["user_id"] is not None
    # Without a user: the provider's own.
    env.tc.post(url, json={"action": "site.offline"}, headers=_h(env.sites_key))
    assert rows[-1]["user_id"] is None and rows[-1]["entity_type"] == "sites"
    # A forged context is refused; an action cannot leave its namespace.
    assert env.tc.post(url, json={"action": "x"}, headers=_h(env.sites_key, "forged")).status_code == 401
    assert env.tc.post(url, json={"action": "Camera Delete"}, headers=_h(env.sites_key)).status_code == 422


# ── probe and alerts ─────────────────────────────────────────────────────


def test_probe_reaches_only_private_addresses_through_the_provider(env):
    url = "/api/v1/internal/provider/probe"
    for bad in ("8.8.8.8", "127.0.0.1", "169.254.169.254", "example.com"):
        r = env.tc.post(url, json={"context": "s6", "devices": [bad]}, headers=_h(env.sites_key, env.ctx()))
        assert r.status_code == 422, bad
    # The context is a plain word: it becomes part of a host name.
    r = env.tc.post(url, json={"context": "s6.evil", "devices": ["192.168.1.64"]}, headers=_h(env.sites_key, env.ctx()))
    assert r.status_code == 422
    r = env.tc.post(url, json={"context": "s6", "devices": ["192.168.1.64", "192.168.1.64"], "username": "admin",
                               "password": "pw"}, headers=_h(env.sites_key, env.ctx()))
    assert r.status_code == 200
    assert env.probed[-1] == ("sites", "s6", ["192.168.1.64"], "admin", "pw")


def test_a_provider_can_only_raise_its_own_alerts(env):
    url = "/api/v1/internal/provider/system-events"
    r = env.tc.post(url, json={"key": "site_offline:6", "active": True, "description": "MySite is offline"},
                    headers=_h(env.sites_key))
    assert r.status_code == 200 and env.events[-1]["event_type"] == "sites:site_offline:6"
    # A key cannot escape the provider's namespace.
    assert env.tc.post(url, json={"key": "", "active": True}, headers=_h(env.sites_key)).status_code == 422
    assert env.tc.post(url, json={"key": "Disk Full", "active": True}, headers=_h(env.sites_key)).status_code == 422



def test_a_plugin_cannot_make_up_a_user_to_act_for(env):
    """The plugin knows its own key, so it can sign a user context itself;
    core accepts only its own grant, signed with a key only core has."""
    import hashlib
    from datetime import UTC, datetime, timedelta

    from jose import jwt

    now = datetime.now(UTC)
    forged = jwt.encode({"iss": "opennvr", "aud": "sites", "sub": "1", "is_superuser": True, "purpose": "gateway",
                         "iat": now, "exp": now + timedelta(seconds=60)},
                        hashlib.sha256(env.sites_key.encode()).hexdigest(), algorithm="HS256")
    url = "/api/v1/internal/provider/cameras"
    body = {"name": "Gate", "external_ref": "x1"}
    assert env.tc.post(url, json=body, headers=_h(env.sites_key, forged)).status_code == 401
    assert env.tc.post("/api/v1/internal/provider/audit", json={"action": "x"},
                       headers=_h(env.sites_key, forged)).status_code == 401
    # And as the old header, it is not even read.
    assert env.tc.post(url, json=body, headers={"X-Internal-Api-Key": env.sites_key,
                                                "X-OpenNVR-User": forged}).status_code == 401


def test_a_scoped_manager_acts_only_on_their_own_cameras(env):
    cam = _add(env).json()  # created as operator: their creator grant
    with env.SessionLocal() as s:
        # An administrator takes the grant away: owning it gives nothing.
        s.query(CameraPermission).filter(CameraPermission.camera_id == cam["id"]).delete()
        s.commit()
    url = f"/api/v1/internal/provider/cameras/{cam['id']}"
    assert env.tc.patch(url, json={"external_label": "x"}, headers=_h(env.sites_key, env.ctx())).status_code == 403
    assert env.tc.delete(url, headers=_h(env.sites_key, env.ctx())).status_code == 403
    assert env.tc.post(url + "/release", headers=_h(env.sites_key, env.ctx())).status_code == 403


def test_new_cameras_and_changes_only_while_the_feature_may_run(env, monkeypatch):
    from services import pro_features

    cam = _add(env).json()
    monkeypatch.setattr(pro_features, "feature_state", lambda db, f: ("expired", None))
    assert _add(env, ref="later").status_code == 402
    url = f"/api/v1/internal/provider/cameras/{cam['id']}"
    assert env.tc.patch(url, json={"external_label": "x"}, headers=_h(env.sites_key, env.ctx())).status_code == 402
    # Winding down stays possible: kick, release, alerts.
    assert env.tc.post(url + "/kick", headers=_h(env.sites_key)).status_code == 200


def test_a_provider_cannot_overwrite_who_it_is_in_an_alert_or_audit(env, monkeypatch):
    from services import audit_service

    rows = []
    monkeypatch.setattr(audit_service, "audit_request", lambda db, req, **kw: rows.append(kw))
    env.tc.post("/api/v1/internal/provider/audit", json={"action": "x", "details": {"provider": "core"}},
                headers=_h(env.sites_key))
    assert rows[-1]["details"]["provider"] == "sites"
    env.tc.post("/api/v1/internal/provider/system-events",
                json={"key": "k1", "active": True, "data": {"provider": "core"}}, headers=_h(env.sites_key))
    assert env.events[-1]["data"]["provider"] == "sites"


def test_a_deleted_camera_is_told_to_its_provider(env, monkeypatch):
    from services import provider_events

    sent = []
    monkeypatch.setattr(provider_events, "send_soon", lambda pid, ev, data: sent.append((pid, ev, data)))
    cam = _add(env, ref="site:6/x").json()
    r = env.tc.delete(f"/api/v1/internal/provider/cameras/{cam['id']}", headers=_h(env.sites_key, env.ctx()))
    assert r.status_code == 200, r.text
    assert sent == [("sites", "camera.deleted", {"camera_id": cam["id"], "external_ref": "site:6/x"})]


def test_provider_events_are_signed_for_their_own_purpose():
    import asyncio

    import httpx

    from services import camera_http, provider_events

    seen = []

    async def plugin(request):
        seen.append(request)
        return httpx.Response(204)

    real = httpx.AsyncClient

    class _Client(real):
        def __init__(self, *a, **kw):
            kw["transport"] = httpx.MockTransport(plugin)
            super().__init__(*a, **kw)

    camera_http.register_provider("evtest", "http://evtest:9400", lambda purpose="relay": {"X-OpenNVR-Call": f"tok-{purpose}"})
    provider_events.httpx.AsyncClient = _Client
    try:
        ok = asyncio.run(provider_events.send("evtest", "camera.deleted", {"camera_id": 7}))
        nobody = asyncio.run(provider_events.send("not-installed", "camera.deleted", {"camera_id": 7}))
    finally:
        provider_events.httpx.AsyncClient = real
        camera_http.unregister_provider("evtest")
    assert ok and not nobody
    assert str(seen[0].url) == "http://evtest:9400/_core/events"
    assert seen[0].headers["x-opennvr-call"] == "tok-events"
    import json

    assert json.loads(seen[0].content) == {"event": "camera.deleted", "data": {"camera_id": 7}}



def test_the_provider_api_answers_as_the_contract_says(env):
    """Every answer a plugin reads has the shape docs/api/pro-features.yaml
    gives it (test_pro_features_contract.py checks the routes and requests)."""
    from tests._contract import conforms

    r = _add(env, ref="site:6/contract", publisher_substream=True)
    assert r.status_code == 201
    conforms(r.json(), "Camera")
    cid = r.json()["id"]
    conforms(env.tc.get("/api/v1/internal/provider/cameras", headers=_h(env.sites_key)).json(),
             {"type": "array", "items": {"$ref": "#/components/schemas/Camera"}})
    r = env.tc.patch(f"/api/v1/internal/provider/cameras/{cid}", json={"external_label": "y"},
                     headers=_h(env.sites_key, env.ctx()))
    conforms(r.json(), "Camera")
    conforms(env.tc.post(f"/api/v1/internal/provider/cameras/{cid}/publish-token", headers=_h(env.sites_key)).json(),
             "PublishToken")
    r = env.tc.post("/api/v1/internal/provider/system-events", json={"key": "k2", "active": True},
                    headers=_h(env.sites_key))
    conforms(r.json(), {"type": "object", "required": ["changed"]})
    r = env.tc.post("/api/v1/internal/provider/probe", json={"context": "site6", "devices": ["192.168.1.64"]},
                    headers=_h(env.sites_key, env.ctx()))
    assert r.status_code == 200, r.text
    conforms(r.json(), "ProbeOut")
    r = env.tc.post(f"/api/v1/internal/provider/cameras/{cid}/release", headers=_h(env.sites_key, env.ctx()))
    conforms(r.json(), "Released")
