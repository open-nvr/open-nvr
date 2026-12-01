# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The feature gateway (routers/pro_gateway.py), with a fake plugin.

A feature core's table names is forwarded to its plugin only while the
plugin is installed, enabled and licensed; what reaches the plugin is a
clean path, core's own headers and a signed user context, never the user's
core token."""

from __future__ import annotations

import datetime as _dt

if not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.timezone.utc  # noqa: UP017

import json
import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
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

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from jose import JWTError, jwt  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.auth as core_auth  # noqa: E402
import core.database as dbmod  # noqa: E402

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
from models import InstalledApp, Permission, Role, RolePermission, User  # noqa: E402


@pytest.fixture
def env(monkeypatch):
    from routers import pro_gateway
    from services.app_keys import hash_key, mint_key

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    session_factory = sessionmaker(bind=eng, expire_on_commit=False)
    monkeypatch.setattr(dbmod, "SessionLocal", session_factory)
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
    plain, _ = mint_key("sites")
    db.add(InstalledApp(id="sites", name="Sites", version="1.0", url="http://sites:9400",
                        manifest_json={"id": "sites", "provides": ["feature:sites"], "entitlement": "license_key"},
                        config_json={}, enabled=True, api_key_hash=hash_key(plain),
                        entitlement_status="valid"))
    db.commit()
    for u in users.values():
        db.refresh(u)
        _ = [p.name for p in (u.role.permissions or [])]
        db.expunge(u)
    db.close()

    seen: list[httpx.Request] = []

    async def plugin(request: httpx.Request) -> httpx.Response:
        await request.aread()  # the body arrives streamed
        seen.append(request)
        return httpx.Response(200, json={"plugin": "ok", "path": request.url.path, "bytes": len(request.content)})

    monkeypatch.setattr(pro_gateway, "_client", httpx.AsyncClient(transport=httpx.MockTransport(plugin)))

    app = FastAPI()
    app.include_router(pro_gateway.router)

    def _db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    current = {"user": users["operator"]}
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[core_auth.get_current_active_user] = lambda: current["user"]

    def set_app(**kw):
        with session_factory() as s:
            row = s.get(InstalledApp, "sites")
            for k, v in kw.items():
                setattr(row, k, v)
            s.commit()

    with TestClient(app) as tc:
        yield SimpleNamespace(tc=tc, seen=seen, users=users, current=current, set_app=set_app,
                              key_hash=hash_key(plain), session_factory=session_factory)


# ── when it may run ──────────────────────────────────────────────────────


@pytest.mark.parametrize("change, state", [
    ({"manifest_json": {"provides": []}}, "not_installed"),
    ({"entitlement_status": "invalid"}, "unlicensed"),
    ({"entitlement_expires_at": datetime.now(UTC) - timedelta(days=1)}, "expired"),
    ({"enabled": False}, "disabled"),
])
def test_a_feature_that_cannot_run_answers_pro_required_to_users_and_404_to_others(env, change, state):
    env.set_app(**change)
    r = env.tc.get("/api/v1/sites")
    assert r.status_code == 402 and r.json()["pro_required"]["state"] == state
    assert r.json()["pro_required"]["title"] == "Remote sites"
    assert env.tc.post("/api/v1/site-agent/sync", json={}).status_code == 404
    assert env.seen == []


def test_the_feature_list_says_what_it_takes(env):
    env.set_app(entitlement_status="unverified")
    views = env.tc.get("/api/v1/features").json()
    assert views[0]["feature"] == "sites" and views[0]["state"] == "unlicensed"
    assert views[0]["licence_required"] is True
    # Never the key itself.
    assert "license_key_encrypted" not in json.dumps(views) and views[0]["licence"]["has_license_key"] is False


def test_the_feature_list_says_how_to_install_the_plugin(env, monkeypatch):
    """A plugin installs from its feature's page, not the App Catalog: the
    view carries that page and what installing takes here (its catalog
    entry's version and signer, the host command, whether one-click is on)."""
    from core.config import settings

    monkeypatch.setattr(settings, "apps_install_enabled", False)
    view = env.tc.get("/api/v1/features").json()[0]
    assert view["page"] == "/sites"
    install = view["install"]
    assert install["command"] == "docker compose up -d sites" and install["one_click"] is False
    assert install["remove_command"] == "docker compose rm -s -f sites"
    assert "opennvr-plugin-sites" in install["signed_by"]
    # The installer checks the signature only of a pinned image, so the
    # view says "pinned" exactly when the catalog entry carries a digest.
    from routers.apps import _load_apps_index

    entry = next(e for e in _load_apps_index() if e.id == "sites")
    assert install["pinned"] is bool(entry.image_digest)
    assert install["version"]
    monkeypatch.setattr(settings, "apps_install_enabled", True)
    assert env.tc.get("/api/v1/features").json()[0]["install"]["one_click"] is True


# ── what reaches the plugin ──────────────────────────────────────────────


def test_a_user_request_reaches_the_plugin_without_the_users_core_token(env):
    r = env.tc.post("/api/v1/sites/6/cameras?x=1", json={"a": 1}, headers={
        "Authorization": "Bearer core-jwt", "X-OpenNVR-User": "forged", "X-Forwarded-For": "1.2.3.4",
        "X-Internal-Api-Key": "site-key", "X-OpenNVR-Call": "forged", "Cookie": "session=x"})
    assert r.status_code == 200 and r.json()["path"] == "/api/v1/sites/6/cameras"
    req = env.seen[-1]
    assert str(req.url) == "http://sites:9400/api/v1/sites/6/cameras?x=1"
    assert json.loads(req.content) == {"a": 1}
    assert "authorization" not in req.headers and "cookie" not in req.headers
    assert "x-internal-api-key" not in req.headers
    assert req.headers["x-forwarded-for"] != "1.2.3.4"
    # Core's own: a call token and a user context the plugin can verify.
    call = jwt.decode(req.headers["x-opennvr-call"], env.key_hash, algorithms=["HS256"], audience="sites")
    assert call["purpose"] == "gateway"
    user = jwt.decode(req.headers["x-opennvr-user"], env.key_hash, algorithms=["HS256"], audience="sites")
    assert user["sub"] == str(env.users["operator"].id) and user["purpose"] == "gateway"


def test_a_public_request_keeps_its_own_bearer_and_gets_no_user(env):
    env.tc.post("/api/v1/site-agent/sync", json={}, headers={"Authorization": "Bearer site_6_secret"})
    req = env.seen[-1]
    assert req.headers["authorization"] == "Bearer site_6_secret"
    assert "x-opennvr-user" not in req.headers and "x-opennvr-call" in req.headers


def test_users_need_the_permission(env):
    env.current["user"] = env.users["viewer"]
    assert env.tc.get("/api/v1/sites").status_code == 403
    assert env.seen == []


@pytest.mark.parametrize("raw", [
    "/api/v1/site-agent/..%2Fsites",
    "/api/v1/site-agent/%2e%2e/sites",
    "/api/v1/site-agent/x%5c..%5csites",
    "/api/v1/site-agent//sites",
    "/api/v1/site-agent/%00",
    "/api/v1/site-agent/x%23y",
    "/api/v1/site-agent/x%3fy=1",
    "/api/v1/site-agent/x%252e%252e",
])
def test_paths_that_could_mean_another_path_are_refused(env, raw):
    r = env.tc.get(raw)
    assert r.status_code in (400, 404), (raw, r.status_code)
    assert env.seen == []


def test_bodies_are_limited_per_path(env):
    big = b"x" * (2 << 20)
    r = env.tc.post("/api/v1/site-agent/sync", content=big, headers={"Content-Type": "application/json"})
    assert r.status_code == 413
    r = env.tc.post("/api/v1/site-agent/rpc/r1/result", content=big, headers={"Content-Type": "application/json"})
    assert r.status_code == 200 and r.json()["bytes"] == len(big)  # streamed through whole


def test_the_device_firewall_lets_only_public_feature_paths_through():
    from middleware.device_firewall import _is_open

    assert _is_open("/api/v1/site-agent/sync")
    assert not _is_open("/api/v1/sites")
    assert not _is_open("/api/v1/cameras/")


def test_no_publish_token_while_the_feature_cannot_run(env, monkeypatch):
    """The provider API still answers an unlicensed provider (it must kick
    streams and clear alerts), but no new stream starts."""
    from routers import provider_api
    from services import pro_features

    monkeypatch.setattr(pro_features, "feature_state", lambda db, f: ("expired", None))

    class _Caller:
        id = "sites"
        feature = pro_features.FEATURES["sites"]

    with env.session_factory() as s, pytest.raises(provider_api.HTTPException) as e:
        provider_api.publish_token(1, caller=_Caller(), db=s)
    assert e.value.status_code == 402


def test_the_feature_view_carries_the_plugins_trial_terms(env):
    env.set_app(entitlement_status="unverified",
                manifest_json={"provides": ["feature:sites"], "entitlement": "license_key",
                               "trial": {"days": 30, "limits": {"sites": 1, "cameras": 4}}})
    view = env.tc.get("/api/v1/features").json()[0]
    assert view["trial"] == {"days": 30, "limits": {"sites": 1, "cameras": 4}} and view["trial_used"] is False
    # Where a longer trial is asked for comes from core's own table, never
    # from the plugin's manifest (the admin's browser opens it).
    assert view["trial_request_url"] == "https://opennvr.org/trial"
    env.set_app(entitlement_plan="trial", entitlement_status="valid",
                entitlement_expires_at=datetime.now(UTC) - timedelta(days=1))
    view = env.tc.get("/api/v1/features").json()[0]
    assert view["state"] == "expired" and view["trial_used"] is True


def test_the_plugin_gets_a_grant_only_core_can_sign(env):
    from services.app_user_context import USER_GRANT_HEADER, verify_user_grant

    env.tc.get("/api/v1/sites")
    grant = env.seen[-1].headers[USER_GRANT_HEADER.lower()]
    with env.session_factory() as s:
        claims = verify_user_grant(s.get(InstalledApp, "sites"), grant)
    assert claims and claims["sub"] == str(env.users["operator"].id)
    # Not signed with anything the plugin holds.
    with pytest.raises(JWTError):
        jwt.decode(grant, env.key_hash, algorithms=["HS256"], audience="sites")


def test_a_public_path_passes_on_only_the_plugins_own_credential(env):
    env.tc.post("/api/v1/site-agent/sync", json={}, headers={"Authorization": "Bearer eyJcore.jwt.token",
                                                             "X-Device-Token": "dev-secret"})
    req = env.seen[-1]
    assert "authorization" not in req.headers and "x-device-token" not in req.headers


def test_the_plugins_answer_cannot_set_cookies_or_serve_pages_on_cores_origin(env, monkeypatch):
    from routers import pro_gateway

    async def plugin(request):
        return httpx.Response(200, content=b"<script>x</script>", headers={
            "Content-Type": "text/html", "Set-Cookie": "access_token=evil", "Location": "https://evil",
            "Access-Control-Allow-Origin": "*", "ETag": "abc"})

    monkeypatch.setattr(pro_gateway, "_client", httpx.AsyncClient(transport=httpx.MockTransport(plugin)))
    r = env.tc.get("/api/v1/sites")
    assert "set-cookie" not in r.headers and "location" not in r.headers
    assert "access-control-allow-origin" not in r.headers
    assert r.headers["content-type"] == "application/octet-stream"
    assert r.headers["x-content-type-options"] == "nosniff" and "sandbox" in r.headers["content-security-policy"]
    assert r.headers["etag"] == "abc"


def test_a_slot_is_given_back_whatever_happens(env, monkeypatch):
    import asyncio

    from routers import pro_gateway

    async def down(request):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(pro_gateway, "_user_slots", asyncio.Semaphore(1))
    monkeypatch.setattr(pro_gateway, "_public_slots", asyncio.Semaphore(1))
    monkeypatch.setattr(pro_gateway, "_client", httpx.AsyncClient(transport=httpx.MockTransport(down)))
    for _ in range(3):
        assert env.tc.get("/api/v1/sites").status_code == 502
        assert env.tc.post("/api/v1/site-agent/sync", json={}).status_code == 502
    assert not pro_gateway._user_slots.locked() and not pro_gateway._public_slots.locked()
    assert pro_gateway._per_ip == {}


def test_one_address_cannot_take_every_public_slot(env, monkeypatch):
    from routers import pro_gateway

    monkeypatch.setattr(pro_gateway, "MAX_PUBLIC_PER_IP", 0)
    assert env.tc.post("/api/v1/site-agent/sync", json={}).status_code == 503
    # Users have a budget of their own.
    assert env.tc.get("/api/v1/sites").status_code == 200


def test_the_feature_list_says_whether_the_plugin_answers(env, monkeypatch):
    from routers import pro_gateway
    from services import pro_features

    pro_features._running.clear()
    assert env.tc.get("/api/v1/features").json()[0]["running"] is True
    assert str(env.seen[-1].url) == "http://sites:9400/health"

    async def down(request):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(pro_gateway, "_client", httpx.AsyncClient(transport=httpx.MockTransport(down)))
    assert env.tc.get("/api/v1/features").json()[0]["running"] is True  # cached a few seconds
    pro_features._running.clear()
    assert env.tc.get("/api/v1/features").json()[0]["running"] is False
    # Not installed: nothing to ask.
    env.set_app(manifest_json={"provides": []})
    pro_features.forget()
    assert env.tc.get("/api/v1/features").json()[0]["running"] is None
