# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""
Tests for the app registry (App SDK spec §05): the ``installed_apps``
table, the six ``/api/v1/apps`` routes, and the pure
``validate_app_config`` function.

Run with:

    cd server && pytest tests/test_apps_registry.py -v

Coverage:

* ``POST /apps/register`` validates the manifest (id/name/version) and
  upserts by manifest id — re-registration on app restart refreshes
  url/version/manifest but preserves the operator-owned ``enabled``
  flag and ``config_json``. Off-box URLs (public IPs, link-local cloud
  metadata, dotted FQDNs) are refused (SSRF guard, ``validate_app_url``).
* ``POST /apps/{id}/enable`` / ``/disable`` flip the flag; unknown id
  is 404.
* ``PUT /apps/{id}/config`` rejects unknown keys, missing required
  params, and type mismatches; accepts per_camera dicts and
  ``geometry.polygon`` lists; stores valid config with omitted manifest
  defaults materialized in.
* ``GET /apps/{id}/status`` degrades gracefully when the app is down
  and short-circuits (never fetches) a blocked stored URL.
* ``validate_app_config`` unit tests — the pure function the future
  SDK conformance kit reuses.
"""

from __future__ import annotations

# Python 3.10 sandbox polyfill — pyproject requires 3.11+ where
# datetime.UTC exists. No-op on 3.11+.
import datetime as _dt

if not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.timezone.utc  # noqa: UP017 — only runs where UTC is absent

import os
import secrets
import sys
import types as _types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

# Settings need to be valid for the modules under test to import.
from cryptography.fernet import Fernet  # noqa: E402

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault(
    "CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode()
)

# Stub ``core.logging_config`` — same pattern as
# test_cloud_status_configured.py. The real module wants a writable
# ``logs/`` directory; the router under test only needs no-op loggers.
_lm = _types.ModuleType("core.logging_config")


class _L:
    def info(self, *a, **kw):
        pass

    def warning(self, *a, **kw):
        pass

    def error(self, *a, **kw):
        pass

    def debug(self, *a, **kw):
        pass

    def critical(self, *a, **kw):
        pass

    def log_action(self, *a, **kw):
        pass


for _name in (
    "main_logger",
    "auth_logger",
    "camera_logger",
    "recording_logger",
    "cloud_logger",
    "ai_logger",
):
    setattr(_lm, _name, _L())
sys.modules["core.logging_config"] = _lm


# ─── App under test: the real router on an in-memory SQLite DB ──────────
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from core.auth import (  # noqa: E402
    create_access_token, get_current_active_user, get_current_superuser,
)
from core.database import Base, get_db  # noqa: E402
from models import (  # noqa: E402
    AuditLog,
    Camera,
    InstalledApp,
    PasswordPolicy,
    Permission,
    Role,
    RolePermission,
    SkillAssignment,
    User,
    UserExtraRole,
    UserMfaFactor,
    UserPermissionOverride,
)
from routers import apps as apps_router  # noqa: E402
from routers.apps import (  # noqa: E402
    get_read_principal,
    get_register_principal,
    validate_app_config,
)


class _StubUser:
    """Just enough of a User for the router + audit log. A superuser:
    camera scoping has its own module (test_apps_camera_scope)."""

    id = 1
    username = "tester"
    is_superuser = True


def _make_app():
    """The real apps router over a shared in-memory DB.

    ``StaticPool`` pins every session to one connection so all requests
    see the same ``:memory:`` database. Returns the FastAPI app plus
    the session factory (for fixtures that need to seed rows).
    """
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[
            InstalledApp.__table__,
            AuditLog.__table__,
            Role.__table__,
            # Registering as a user checks the user's permissions.
            Permission.__table__,
            RolePermission.__table__,
            User.__table__,
            # Loaded with every user: the permission rule reads them (#1154).
            UserPermissionOverride.__table__,
            UserExtraRole.__table__,
            # The app list and the config poll both report each app's
            # camera picks, which live in the claim table.
            Camera.__table__,
            SkillAssignment.__table__,
            # A user's bearer gets the same checks as everywhere else,
            # the MFA wall included, which reads the site's policy.
            PasswordPolicy.__table__,
            UserMfaFactor.__table__,
        ],
    )
    session_factory = sessionmaker(bind=engine)

    app = FastAPI()
    app.include_router(apps_router.router)

    def _override_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_db
    return app, session_factory, engine


@pytest.fixture
def client():
    """A TestClient with auth overridden — RBAC is exercised by the
    shared auth tests (and ``test_register_auth_*`` below), not
    re-proven per route."""
    app, _session_factory, engine = _make_app()
    app.dependency_overrides[get_current_active_user] = lambda: _StubUser()
    app.dependency_overrides[get_current_superuser] = lambda: _StubUser()
    app.dependency_overrides[get_register_principal] = lambda: _StubUser()
    app.dependency_overrides[get_read_principal] = lambda: _StubUser()

    with TestClient(app) as test_client:
        yield test_client
    engine.dispose()


class _AnyLogger:
    """A no-op logger accepting ANY method — whichever test module's
    logging stub won the ``sys.modules`` race, ``core.auth`` must not
    blow up on the methods it calls (``log_action`` et al.)."""

    def __getattr__(self, name):
        return lambda *a, **kw: None


@pytest.fixture
def auth_client(monkeypatch):
    """A TestClient with REAL registration auth (no
    ``get_register_principal`` override) — exercises the user-JWT and
    ``X-Internal-Api-Key`` service paths. A live user is seeded so the
    JWT path can resolve ``sub`` to a row."""
    # In full-suite runs another module's core.logging_config stub may
    # have been imported first; core.auth's bound auth_logger then
    # lacks log_action. The real logger isn't under test — replace it.
    import core.auth as core_auth

    monkeypatch.setattr(core_auth, "auth_logger", _AnyLogger())

    app, session_factory, engine = _make_app()
    # Operator routes stay overridden — only registration auth is real.
    app.dependency_overrides[get_current_active_user] = lambda: _StubUser()
    app.dependency_overrides[get_current_superuser] = lambda: _StubUser()

    session = session_factory()
    role = Role(name="admin")
    session.add(role)
    session.flush()
    session.add(
        User(
            username="operator",
            email="operator@example.com",
            hashed_password="x",  # never verified — the JWT is the credential
            is_active=True,
            # Registering an app as a user takes apps.install (a superuser has it).
            is_superuser=True,
            role_id=role.id,
            # Enrolled: an account the policy still requires to enrol is
            # walled off these routes like every other (S5).
            mfa_enabled=True,
        )
    )
    session.add(
        User(
            username="viewer",
            email="viewer@example.com",
            hashed_password="x",
            is_active=True,
            is_superuser=False,
            role_id=role.id,
            mfa_enabled=True,
        )
    )
    session.add(
        User(
            username="unenrolled",
            email="unenrolled@example.com",
            hashed_password="x",
            is_active=True,
            is_superuser=False,
            role_id=role.id,
        )
    )
    session.commit()
    session.close()

    with TestClient(app) as test_client:
        test_client.session_factory = session_factory
        yield test_client
    engine.dispose()


def _manifest(**overrides) -> dict:
    """A wire-shaped AppManifest.to_dict() (loitering, per spec §04)."""
    manifest = {
        "id": "loitering-detection",
        "name": "Loitering Detection",
        "version": "1.0.0",
        "category": "perimeter",
        "summary": "Alerts when a watched object dwells in a zone.",
        "requires_tasks": ["object_detection"],
        "subscribes": "opennvr.inference.>",
        "params": [
            {
                "name": "watch_labels",
                "required": False,
                "type": "list",
                "default": ["person"],
                "per_camera": False,
                "description": "",
            },
            {
                "name": "threshold_s",
                "required": False,
                "type": "float",
                "default": 30.0,
                "per_camera": False,
                "description": "",
            },
            {
                "name": "zones",
                "required": False,
                "type": "geometry.polygon",
                "default": None,
                "per_camera": True,
                "description": "",
            },
        ],
        "emits": [
            {"name": "loitering", "severity": "high", "description": ""}
        ],
    }
    manifest.update(overrides)
    return manifest


def _register(client, url="http://loitering:9200", **overrides):
    return client.post(
        "/apps/register", json={"url": url, "manifest": _manifest(**overrides)}
    )


# ─── POST /apps/register ────────────────────────────────────────────────


def test_register_creates_record(client):
    """Happy path: the SDK's boot-time register lands a catalog row."""
    resp = _register(client)
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == "loitering-detection"
    assert body["name"] == "Loitering Detection"
    assert body["category"] == "perimeter"
    assert body["version"] == "1.0.0"
    assert body["url"] == "http://loitering:9200"
    # On from the moment it registers: an app only gets this far because
    # somebody deployed its container, and `enabled` is now enforced —
    # a disabled app is handed no cameras and does no work, so being
    # born off would mean a stock install that silently does nothing.
    # The operator's later Disable is what the flag is for, and it
    # survives every later registration.
    assert body["enabled"] is True
    assert body["status"] == "registered"
    assert body["last_seen"] is not None
    assert body["manifest"]["params"][0]["name"] == "watch_labels"
    assert body["config"] == {}


@pytest.mark.parametrize("missing_field", ["id", "name", "version"])
def test_register_rejects_incomplete_manifest(client, missing_field):
    """A manifest without id/name/version is a 400 naming the field."""
    manifest = _manifest()
    del manifest[missing_field]
    resp = client.post(
        "/apps/register", json={"url": "http://x:1", "manifest": manifest}
    )
    assert resp.status_code == 400
    assert missing_field in resp.json()["detail"]


def test_reregister_preserves_enabled_and_config(client):
    """App restarts must not lose operator state.

    Re-registration refreshes url/version/manifest (the app's side of
    the row) but ``enabled`` and ``config`` belong to the operator and
    survive — the whole point of upserting by manifest id.
    """
    _register(client)
    assert client.post("/apps/loitering-detection/enable").status_code == 200
    assert (
        client.put(
            "/apps/loitering-detection/config", json={"threshold_s": 12.5}
        ).status_code
        == 200
    )

    resp = _register(client, url="http://loitering:9999", version="1.1.0")
    assert resp.status_code == 200
    body = resp.json()
    assert body["enabled"] is True                    # preserved
    # Preserved — including the materialized manifest default for the
    # omitted watch_labels param (zones defaults to None, so no entry).
    assert body["config"] == {
        "threshold_s": 12.5,
        "watch_labels": ["person"],
    }
    assert body["version"] == "1.1.0"                 # refreshed
    assert body["url"] == "http://loitering:9999"     # refreshed
    assert body["status"] == "registered"

    # And the catalog still shows exactly one row for the app.
    listing = client.get("/apps").json()
    assert [row["id"] for row in listing] == ["loitering-detection"]


@pytest.mark.parametrize(
    "url",
    [
        "http://8.8.8.8:9200",              # public IP
        "http://169.254.169.254/latest",    # link-local cloud metadata
        "http://apps.example.com:9200",     # dotted FQDN
    ],
)
def test_register_rejects_offbox_urls(url, client):
    """SSRF guard: /status server-side fetches the stored URL, so only
    on-box / private destinations may register (see validate_app_url,
    mirroring kai-c/kai_c/sovereignty.py)."""
    resp = _register(client, url=url)
    assert resp.status_code == 400
    assert "url" in resp.json()["detail"]
    # Nothing landed in the catalog.
    assert client.get("/apps").json() == []


@pytest.mark.parametrize(
    "url",
    [
        "http://loitering:9200",     # single-label Docker service name
        "http://localhost:9200",     # loopback by name
        "http://172.28.0.5:9200",    # RFC1918 (Docker bridge) IP
    ],
)
def test_register_accepts_local_urls(url, client):
    resp = _register(client, url=url)
    assert resp.status_code == 200
    assert resp.json()["url"] == url


# ─── POST /apps/register auth (service key vs user JWT) ─────────────────
#
# Registration is service-to-service: SDK apps boot with only the
# deployment's INTERNAL_API_KEY, so the route accepts EITHER a user JWT
# OR a matching ``X-Internal-Api-Key`` header (get_register_principal).
# These run against ``auth_client`` — the fixture WITHOUT the register
# auth override — so the real dependency is exercised.


def _effective_internal_key() -> str:
    from core.config import settings

    return settings.internal_api_key


def test_register_with_internal_api_key_succeeds(auth_client):
    """The SDK's boot-time register authenticates with the shared
    internal key alone — no user JWT involved."""
    resp = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest()},
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == "loitering-detection"


def test_register_with_wrong_internal_api_key_is_401(auth_client):
    resp = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest()},
        headers={"X-Internal-Api-Key": "not-the-key"},
    )
    assert resp.status_code == 401
    # Nothing landed in the catalog (read it back with the valid key).
    assert auth_client.get(
        "/apps", headers={"X-Internal-Api-Key": _effective_internal_key()}
    ).json() == []


def test_register_without_any_credential_is_401(auth_client):
    resp = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest()},
    )
    assert resp.status_code == 401
    assert auth_client.get(
        "/apps", headers={"X-Internal-Api-Key": _effective_internal_key()}
    ).json() == []


def test_register_with_user_jwt_still_works(auth_client):
    """The pre-existing operator path — a real bearer token minted for
    a live user row — keeps working alongside the service key."""
    token = create_access_token({"sub": "operator"})
    resp = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest()},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == "loitering-detection"


def test_a_user_bearer_gets_the_same_checks_as_everywhere_else(auth_client):
    """The registry reads the Authorization header itself; it must still
    refuse what get_current_user refuses: a session from before a password
    reset, and an account that has yet to enrol MFA."""
    session = auth_client.session_factory()
    session.query(User).filter(User.username == "viewer").update({"token_version": 3})
    session.commit()
    session.close()
    stale = create_access_token({"sub": "viewer", "ver": 2})
    assert auth_client.get("/apps", headers={"Authorization": f"Bearer {stale}"}).status_code == 401
    current = create_access_token({"sub": "viewer", "ver": 3})
    assert auth_client.get("/apps", headers={"Authorization": f"Bearer {current}"}).status_code == 200
    walled = create_access_token({"sub": "unenrolled"})
    r = auth_client.get("/apps", headers={"Authorization": f"Bearer {walled}"})
    assert r.status_code == 403 and r.json()["detail"]["error"] == "mfa_enrollment_required"


def test_register_jwt_wins_when_key_header_does_not_match(auth_client):
    """The SDK sends its one token as BOTH headers (Authorization +
    X-Internal-Api-Key). When that token is a user JWT, the key check
    misses but the bearer path must still authenticate the call."""
    token = create_access_token({"sub": "operator"})
    resp = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest()},
        headers={
            "Authorization": f"Bearer {token}",
            "X-Internal-Api-Key": token,  # not the internal key
        },
    )
    assert resp.status_code == 200


def test_register_with_garbage_bearer_is_401(auth_client):
    resp = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest()},
        headers={"Authorization": "Bearer not-a-jwt"},
    )
    assert resp.status_code == 401


def test_write_routes_do_not_accept_internal_api_key(auth_client):
    """enable/disable/config are operator actions — NEITHER service-key
    dependency may open them. They stay strictly ``get_current_active_user``
    so the service key can never toggle or reconfigure an app. Verified on
    the real router's dependency graph (the fixture bypasses the user
    dependency only for register)."""
    from routers.apps import router as apps_router_obj

    # register accepts the key via get_register_principal; the read
    # routes accept it via get_read_principal — both are intended. The
    # check is per (path, METHOD): /apps/{app_id}/config carries a GET
    # (read — the app's live-config poll, service key OK) AND a PUT
    # (write — operator only), so path-only matching would be wrong in
    # both directions.
    service_principals = {"get_register_principal", "get_read_principal"}
    write_routes = {("/apps/{app_id}/enable", "POST"),
                    ("/apps/{app_id}/disable", "POST"),
                    ("/apps/{app_id}/config", "PUT")}
    checked = set()
    for route in apps_router_obj.routes:
        for method in route.methods or ():
            if (route.path, method) not in write_routes:
                continue
            checked.add((route.path, method))
            dependency_names = {
                dep.call.__name__ for dep in route.dependant.dependencies
            }
            assert not (service_principals & dependency_names), (
                route.path, method,
            )
    assert checked == write_routes         # all three write routes exist


def test_read_routes_are_read_only(auth_client):
    """list + status accept the service key (get_read_principal) but expose
    no write dependency — they can only READ. No mutation path is reachable
    through the read principal."""
    from routers.apps import router as apps_router_obj

    read_routes = {
        ("/apps", "GET"),
        ("/apps/{app_id}/status", "GET"),
        # Live config delivery: the running app polls its own config
        # with the internal key it already holds for registration.
        ("/apps/{app_id}/config", "GET"),
    }
    checked: set[tuple[str, str]] = set()
    for route in apps_router_obj.routes:
        if (route.path, "GET") not in read_routes or "GET" not in route.methods:
            continue
        checked.add((route.path, "GET"))
        dependency_names = {
            dep.call.__name__ for dep in route.dependant.dependencies
        }
        assert "get_read_principal" in dependency_names, route.path
        # The register/write service identity is never wired here.
        assert "get_register_principal" not in dependency_names, route.path
    # Guard against vacuous passes: if the read routes are ever renamed or
    # removed, the loop body would simply never run — fail instead.
    assert checked == read_routes, f"read routes not found: {read_routes - checked}"


# ─── Read routes accept the internal key (service reads for the agent) ──


def test_list_apps_with_internal_api_key_succeeds(auth_client):
    """The OpenNVR Agent lists the catalog with the shared internal key
    alone — no user JWT — so it can surface installed apps as skills."""
    # Seed a row via the service key, then read it back with the key.
    reg = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest()},
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    assert reg.status_code == 200
    resp = auth_client.get(
        "/apps", headers={"X-Internal-Api-Key": _effective_internal_key()}
    )
    assert resp.status_code == 200
    assert [row["id"] for row in resp.json()] == ["loitering-detection"]


def test_status_with_internal_api_key_succeeds(auth_client, monkeypatch):
    """The agent probes an app's live state with the internal key alone."""

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    class _LiveClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            if url.endswith("/health"):
                return _Resp({"ready": True})
            return _Resp({"active_tracks": 1})

    auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest()},
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _LiveClient)

    resp = auth_client.get(
        "/apps/loitering-detection/status",
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["health"]["ready"] is True
    assert body["state"] == {"active_tracks": 1}


def test_read_with_wrong_internal_api_key_and_no_user_is_401(auth_client):
    """A bad key with no bearer to fall back to is refused on both read
    routes — the service key is the only credential and it doesn't match."""
    for path in ("/apps", "/apps/anything/status"):
        resp = auth_client.get(path, headers={"X-Internal-Api-Key": "not-the-key"})
        assert resp.status_code == 401, path


def test_read_without_any_credential_is_401(auth_client):
    """No bearer, no key → 401 on the read routes (get_read_principal)."""
    for path in ("/apps", "/apps/anything/status"):
        assert auth_client.get(path).status_code == 401, path


def test_list_apps_with_user_jwt_still_works(auth_client):
    """The pre-existing operator path — a real bearer token for a live
    user row — keeps reading the catalog alongside the service key."""
    token = create_access_token({"sub": "operator"})
    auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest()},
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    resp = auth_client.get("/apps", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert [row["id"] for row in resp.json()] == ["loitering-detection"]


# ─── enable / disable ───────────────────────────────────────────────────


def test_enable_then_disable_flips_flag(client):
    _register(client)
    assert client.post("/apps/loitering-detection/enable").json()["enabled"] is True
    assert (
        client.post("/apps/loitering-detection/disable").json()["enabled"] is False
    )


def test_enable_unknown_app_is_404(client):
    assert client.post("/apps/ghost/enable").status_code == 404
    assert client.post("/apps/ghost/disable").status_code == 404


# ─── PUT /apps/{id}/config ──────────────────────────────────────────────


def test_config_rejects_unknown_key(client):
    _register(client)
    resp = client.put(
        "/apps/loitering-detection/config", json={"not_a_param": 1}
    )
    assert resp.status_code == 400
    assert "not_a_param" in resp.json()["detail"]


def test_config_rejects_wrong_type(client):
    _register(client)
    resp = client.put(
        "/apps/loitering-detection/config", json={"threshold_s": "thirty"}
    )
    assert resp.status_code == 400
    assert "threshold_s" in resp.json()["detail"]


def test_config_missing_required_param(client):
    """required=True + no default + absent from config ⇒ 400."""
    params = [
        {
            "name": "api_key",
            "required": True,
            "type": "str",
            "default": None,
            "per_camera": False,
            "description": "",
        }
    ]
    _register(client, id="keyed-app", params=params)
    resp = client.put("/apps/keyed-app/config", json={})
    assert resp.status_code == 400
    assert "api_key" in resp.json()["detail"]
    # Providing it satisfies the requirement.
    assert (
        client.put("/apps/keyed-app/config", json={"api_key": "s3cr3t"}).status_code
        == 200
    )


def test_config_valid_payload_is_stored(client):
    """A fully valid config — per_camera geometry included — persists."""
    _register(client)
    config = {
        "watch_labels": ["person", "car"],
        "threshold_s": 45,                       # int accepted for float
        "zones": {"cam-1": [[0, 0], [1, 0], [1, 1]]},  # per-camera polygon
    }
    resp = client.put("/apps/loitering-detection/config", json=config)
    assert resp.status_code == 200
    assert resp.json()["config"] == config
    # Round-trips through the catalog listing.
    assert client.get("/apps").json()[0]["config"] == config


def test_config_materializes_manifest_defaults(client):
    """Omitted optional params with a non-None manifest default land in
    the stored config; provided values are never overwritten — so
    config_json IS the effective config (spec §05)."""
    _register(client)
    resp = client.put(
        "/apps/loitering-detection/config", json={"threshold_s": 12.5}
    )
    assert resp.status_code == 200
    config = resp.json()["config"]
    assert config["threshold_s"] == 12.5              # provided value wins
    assert config["watch_labels"] == ["person"]       # default filled in
    assert "zones" not in config                      # default None ⇒ absent
    # Round-trips through the catalog listing.
    assert client.get("/apps").json()[0]["config"] == config


def test_config_save_drops_the_backfill_switch_cache(client, monkeypatch):
    """Footage Search's "Backfill history" is read by the enrichment
    backfill through a 30 s cache; a save must apply at once, so the PUT
    drops that cache."""
    import routers.apps as apps_router
    dropped = []
    monkeypatch.setattr(apps_router, "forget_backfill_switch", lambda: dropped.append(1))
    _register(client)                                     # some other app
    resp = client.put("/apps/loitering-detection/config", json={"threshold_s": 12.5})
    assert resp.status_code == 200
    assert dropped == []                                  # not its switch
    _register(client, url="http://footage-search:9200", id="footage-search",
              name="Footage Search", params=[{
                  "name": "backfill_history", "required": False, "type": "bool",
                  "default": False, "per_camera": False, "description": ""}])
    resp = client.put("/apps/footage-search/config", json={"backfill_history": True})
    assert resp.status_code == 200, resp.text
    assert resp.json()["config"] == {"backfill_history": True}
    assert dropped == [1]


def test_config_per_camera_param_must_be_dict(client):
    """zones is per_camera — a bare polygon (not keyed by camera) is 400."""
    _register(client)
    resp = client.put(
        "/apps/loitering-detection/config", json={"zones": [[0, 0], [1, 1]]}
    )
    assert resp.status_code == 400
    assert "per_camera" in resp.json()["detail"]


# ─── GET /apps/{id}/status ──────────────────────────────────────────────


def test_status_unreachable_app_degrades_gracefully(client, monkeypatch):
    """A dead app yields a 200 with an unreachable health stanza —
    never a 5xx — and the stored row status flips for the catalog dot."""
    import httpx

    class _DeadClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            raise httpx.ConnectError("connection refused")

    _register(client)
    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _DeadClient)

    resp = client.get("/apps/loitering-detection/status")
    assert resp.status_code == 200
    assert resp.json() == {"health": {"status": "unreachable"}, "state": None}
    assert client.get("/apps").json()[0]["status"] == "unreachable"


def test_status_healthy_app_proxies_health_and_state(client, monkeypatch):
    """A live app's /health + /state are proxied through verbatim and
    the row flips to ok with a fresh last_seen."""

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    class _LiveClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            if url.endswith("/health"):
                return _Resp({"ready": True, "uptime_s": 12, "events_seen": 3})
            return _Resp({"active_tracks": 2})

    _register(client)
    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _LiveClient)

    resp = client.get("/apps/loitering-detection/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["health"]["ready"] is True
    # The SDK's health_snapshot() never sets `status`, so core normalises
    # its own verdict onto the payload. Without this the catalog chip read
    # health["status"], found nothing, and rendered every SDK-built app
    # "unknown" — a healthy app could not show healthy.
    assert body["health"]["status"] == "ok"
    assert body["state"] == {"active_tracks": 2}

    row = client.get("/apps").json()[0]
    assert row["status"] == "ok"
    assert row["last_seen"] is not None


def test_status_not_ready_app_reports_degraded(client, monkeypatch):
    """Reachable but ready=false is 'degraded' — distinct from the
    unreachable case, so an operator can tell 'starting up / broken
    inside' from 'nothing is listening'."""

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    class _NotReadyClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            if url.endswith("/health"):
                return _Resp({"ready": False, "uptime_s": 1})
            return _Resp({})

    _register(client)
    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _NotReadyClient)

    body = client.get("/apps/loitering-detection/status").json()
    assert body["health"]["status"] == "degraded"
    # The LIST has to make the same distinction. It used to record
    # "unreachable" here, which is what this test asserted — the one
    # place an operator scanning their apps would look, saying "nothing
    # is listening" about an app that had just answered and explained
    # itself. Whoever went to check found a perfectly healthy container.
    assert client.get("/apps").json()[0]["status"] == "degraded"


def test_status_app_declaring_its_own_status_is_left_alone(client, monkeypatch):
    """A hand-written app (the camera-agent) that already emits a status
    string keeps it — core normalises only when the field is missing."""

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    class _OwnStatusClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            if url.endswith("/health"):
                return _Resp({"status": "starting", "ready": True})
            return _Resp({})

    _register(client)
    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _OwnStatusClient)

    body = client.get("/apps/loitering-detection/status").json()
    assert body["health"]["status"] == "starting"


def test_status_non_object_health_does_not_500(client, monkeypatch):
    """An app answering 200 with a non-object body must not crash the
    probe — the dict access behind `ready` would raise otherwise."""

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    class _ListClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            if url.endswith("/health"):
                return _Resp(["not", "an", "object"])
            return _Resp({})

    _register(client)
    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _ListClient)

    resp = client.get("/apps/loitering-detection/status")
    assert resp.status_code == 200
    assert resp.json()["health"]["body"] == ["not", "an", "object"]


def _seen(client, app_id="loitering-detection"):
    """last_seen for one row, as an aware datetime."""
    from datetime import UTC, datetime

    row = next(r for r in client.get("/apps").json() if r["id"] == app_id)
    dt = datetime.fromisoformat(str(row["last_seen"]))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _backdate_last_seen(client, *, hours):
    """Age every row's last_seen, so a heartbeat is unmistakable."""
    from datetime import UTC, datetime, timedelta

    from core.database import get_db
    from models import InstalledApp

    db = next(client.app.dependency_overrides[get_db]())
    try:
        for row in db.query(InstalledApp).all():
            row.last_seen = datetime.now(UTC) - timedelta(hours=hours)
        db.commit()
    finally:
        db.close()


def test_config_poll_from_the_app_is_a_heartbeat(client):
    """The SDK polls GET /{id}/config every ~10s from the running app.
    That is the platform's best liveness signal and core used to discard
    it, so `last_seen` froze at boot and the skill badge decayed to
    "no recent contact" for an app that had been talking to us all
    along."""
    from datetime import UTC, datetime, timedelta

    from services.app_keys import AppPrincipal

    _register(client)
    # Age the row past every freshness window.
    _backdate_last_seen(client, hours=3)
    assert datetime.now(UTC) - _seen(client) > timedelta(hours=2)

    client.app.dependency_overrides[apps_router.get_read_principal] = (
        lambda: AppPrincipal(app_id="loitering-detection")
    )
    assert client.get("/apps/loitering-detection/config").status_code == 200

    client.app.dependency_overrides[apps_router.get_read_principal] = (
        lambda: _StubUser()
    )
    assert datetime.now(UTC) - _seen(client) < timedelta(minutes=1)


def test_config_poll_by_a_user_is_not_a_heartbeat(client):
    """A person opening the config form says nothing about whether the
    app process is alive — only the app's own key refreshes last_seen.
    The site's internal key is held by companion services too, so it
    must not count either."""
    from datetime import UTC, datetime, timedelta

    _register(client)
    _backdate_last_seen(client, hours=3)

    # The default override IS a user principal.
    assert client.get("/apps/loitering-detection/config").status_code == 200
    assert datetime.now(UTC) - _seen(client) > timedelta(hours=2)

    # And the bare internal-key path (principal None) is not a heartbeat.
    client.app.dependency_overrides[apps_router.get_read_principal] = (
        lambda: None
    )
    assert client.get("/apps/loitering-detection/config").status_code == 200
    client.app.dependency_overrides[apps_router.get_read_principal] = (
        lambda: _StubUser()
    )
    assert datetime.now(UTC) - _seen(client) > timedelta(hours=2)


def test_another_apps_key_is_not_a_heartbeat(client):
    """An app key may only touch its own row (_own_app_only), so it can
    never refresh someone else's liveness."""
    from services.app_keys import AppPrincipal

    _register(client)
    client.app.dependency_overrides[apps_router.get_read_principal] = (
        lambda: AppPrincipal(app_id="some-other-app")
    )
    resp = client.get("/apps/loitering-detection/config")
    client.app.dependency_overrides[apps_router.get_read_principal] = (
        lambda: _StubUser()
    )
    assert resp.status_code == 403


def test_status_unknown_app_is_404(client):
    assert client.get("/apps/ghost/status").status_code == 404


def test_status_short_circuits_blocked_stored_url(client, monkeypatch):
    """Defense in depth: a row whose URL predates the register-time SSRF
    guard is refused at fetch time — no outbound request is made."""
    # Sneak a bad URL past registration, as a pre-guard row would have.
    with monkeypatch.context() as m:
        m.setattr(apps_router, "validate_app_url", lambda url: None)
        assert _register(client, url="http://169.254.169.254").status_code == 200

    class _MustNotFetch:
        def __init__(self, *args, **kwargs):
            raise AssertionError("blocked URL must never be fetched")

    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _MustNotFetch)

    resp = client.get("/apps/loitering-detection/status")
    assert resp.status_code == 200
    assert resp.json() == {"health": {"status": "blocked_url"}, "state": None}
    assert client.get("/apps").json()[0]["status"] == "blocked_url"


# ─── validate_app_config (pure function, conformance-kit surface) ───────


def _param(name, type_name, *, required=False, default=None, per_camera=False):
    return {
        "name": name,
        "required": required,
        "type": type_name,
        "default": default,
        "per_camera": per_camera,
        "description": "",
    }


def test_a_picked_colour_range_is_accepted_and_a_degree_one_is_not():
    """The colour picker writes OpenCV's 8-bit HSV — hue 0-179, not
    0-360. A range written in degrees would sail through a looser check
    and then match nothing at all on the camera, with no error anywhere
    to say why the guard was never recognised.
    """
    manifest = {"params": [_param("uniform_hsv", "color.hsv_range", default={})]}

    assert validate_app_config(
        manifest, {"uniform_hsv": {"low": [95, 80, 60],
                                   "high": [115, 255, 255]}}) == []
    # Unset is always fine: the app falls back to whatever else is set.
    assert validate_app_config(manifest, {"uniform_hsv": {}}) == []

    for bad in ({"low": [220, 80, 60], "high": [240, 255, 255]},   # degrees
                {"low": [95, 80], "high": [115, 255, 255]},        # short
                {"low": [95, 80, 60]},                             # no high
                "blue"):
        assert validate_app_config(manifest, {"uniform_hsv": bad}) != [], bad


def test_a_colour_sampled_per_camera_validates_each_camera():
    """Guard Scan samples the uniform colour per camera (lighting differs),
    so the stored value is a map of ranges — each one held to the same
    0-179 hue rule."""
    manifest = {"params": [_param("uniform_hsv", "color.hsv_range", per_camera=True)]}
    good = {"low": [95, 80, 60], "high": [115, 255, 255]}

    assert validate_app_config(manifest, {"uniform_hsv": {"3": good, "4": {}}}) == []
    assert validate_app_config(
        manifest, {"uniform_hsv": {"3": good,
                                   "4": {"low": [220, 80, 60], "high": [240, 255, 255]}}}) != []
    # A single site-wide range is no longer the shape.
    assert validate_app_config(manifest, {"uniform_hsv": good}) != []


def _choice_param(name, type_name, choices, default=None):
    p = _param(name, type_name, default=default)
    p["choices"] = [{"value": v, "label": str(v)} for v in choices]
    return p


def test_a_value_outside_a_declared_choice_set_is_refused():
    """The form renders a select, but the API is the real boundary — an
    app handed a value it never declared ignores it at best, and falls
    over on a worker thread nobody is watching at worst."""
    manifest = {"params": [_choice_param("order_weight", "float",
                                         [0.0, 0.3, 1.0], default=0.0)]}
    assert validate_app_config(manifest, {"order_weight": 0.3}) == []
    errors = validate_app_config(manifest, {"order_weight": 0.7})
    assert errors and "must be one of" in errors[0]


def test_choices_compare_across_int_and_float_but_not_bool():
    """0 and 0.0 are the same choice — JSON does not preserve which one
    the operator's browser sent, so a float param declaring 0.0 must
    accept a bare 0.

    `True` is NOT 1, though Python says it is: a boolean slipping
    through an integer choice set is exactly the kind of thing that only
    shows up in production.
    """
    floats = {"params": [_choice_param("order_weight", "float",
                                       [0.0, 0.3, 1.0], default=0.0)]}
    assert validate_app_config(floats, {"order_weight": 0}) == []

    ints = {"params": [_choice_param("level", "int", [0, 1, 2], default=0)]}
    assert validate_app_config(ints, {"level": 2}) == []
    assert validate_app_config(ints, {"level": True}) != []


def test_a_param_with_no_choices_is_unconstrained():
    """Declaring nothing must not start rejecting things."""
    manifest = {"params": [_param("threshold_s", "float", default=30.0)]}
    assert validate_app_config(manifest, {"threshold_s": 99.0}) == []


def test_validate_empty_config_against_optional_params_is_clean():
    manifest = {"params": [_param("threshold_s", "float", default=30.0)]}
    assert validate_app_config(manifest, {}) == []


def test_validate_lists_all_unknown_keys():
    manifest = {"params": [_param("a", "int")]}
    errors = validate_app_config(manifest, {"b": 1, "c": 2, "a": 3})
    assert len(errors) == 1
    assert "b" in errors[0] and "c" in errors[0]


def test_validate_missing_required_without_default():
    manifest = {"params": [_param("api_key", "str", required=True)]}
    errors = validate_app_config(manifest, {})
    assert errors and "api_key" in errors[0]


def test_validate_required_with_default_is_satisfied():
    """required + a usable default ⇒ absence is fine (the default rules)."""
    manifest = {
        "params": [_param("labels", "list", required=True, default=["person"])]
    }
    assert validate_app_config(manifest, {}) == []


def test_validate_type_checks_primitives():
    manifest = {
        "params": [
            _param("s", "str"),
            _param("i", "int"),
            _param("f", "float"),
            _param("b", "bool"),
            _param("l", "list"),
        ]
    }
    good = {"s": "x", "i": 3, "f": 0.5, "b": True, "l": [1]}
    assert validate_app_config(manifest, good) == []
    # int is acceptable where float is declared (JSON numbers).
    assert validate_app_config(manifest, {"f": 2}) == []
    # bool must not satisfy int/float despite bool ⊂ int in Python.
    assert validate_app_config(manifest, {"i": True}) != []
    assert validate_app_config(manifest, {"f": False}) != []
    assert validate_app_config(manifest, {"s": 1}) != []
    assert validate_app_config(manifest, {"l": "not-a-list"}) != []


def test_validate_geometry_passthrough():
    """Geometry types are checked for the shape the editor writes and
    the SDK reads — a polygon is a list of [x, y] points (any count:
    the editor saves mid-draw), a tripwire is {a, b, count_direction}."""
    manifest = {"params": [_param("zone", "geometry.polygon")]}
    assert validate_app_config(manifest, {"zone": [[0, 0], [1, 1], [1, 0]]}) == []
    assert validate_app_config(manifest, {"zone": [[0.2, 0.3]]}) == []       # mid-draw
    assert validate_app_config(manifest, {"zone": []}) == []                  # cleared
    assert validate_app_config(manifest, {"zone": "not-a-list"}) != []
    assert validate_app_config(manifest, {"zone": [[0, 0], "x"]}) != []


def test_validate_tripwire_is_a_dict_not_a_list():
    """The occupancy app's entry_line: the catalog editor writes
    {a, b, count_direction} per camera; the old validator demanded a
    list for every dotted type and rejected every tripwire ever drawn
    ("must be of type geometry.tripwire")."""
    manifest = {"params": [_param("entry_line", "geometry.tripwire", per_camera=True)]}
    wire = {"a": [0.3, 0.4], "b": [0.5, 0.4], "count_direction": "both"}
    assert validate_app_config(manifest, {"entry_line": {"1": wire}}) == []
    assert validate_app_config(manifest, {"entry_line": {"1": {**wire, "count_direction": "a_to_b"}}}) == []
    assert validate_app_config(manifest, {"entry_line": {"1": {"a": [0.3, 0.4], "b": [0.5, 0.4]}}}) == []
    assert validate_app_config(manifest, {"entry_line": {"1": None}}) == []          # cleared
    assert validate_app_config(manifest, {"entry_line": {"1": [[0, 0], [1, 1]]}}) != []   # a list is not a wire
    assert validate_app_config(manifest, {"entry_line": {"1": {"a": [0.3], "b": [0.5, 0.4]}}}) != []
    assert validate_app_config(manifest, {"entry_line": {"1": {**wire, "count_direction": "up"}}}) != []


def test_validate_per_camera_requires_dict_of_typed_values():
    manifest = {
        "params": [_param("dwell", "float", per_camera=True)]
    }
    # Must be a dict keyed by camera id …
    assert validate_app_config(manifest, {"dwell": 3.0}) != []
    # … whose values pass the type check.
    assert validate_app_config(manifest, {"dwell": {"cam-1": 3.0, "cam-2": 5}}) == []
    errors = validate_app_config(manifest, {"dwell": {"cam-1": "slow"}})
    assert errors and "cam-1" in errors[0]


def test_validate_unknown_type_name_is_not_blocking():
    """A manifest with a type name we don't know shouldn't brick config."""
    manifest = {"params": [_param("x", "quaternion")]}
    assert validate_app_config(manifest, {"x": object()}) == []


def test_get_config_with_internal_api_key_succeeds(auth_client):
    """Live config delivery: the RUNNING APP polls its own config with
    the deployment's internal key (the same credential it registers
    with) — no user JWT in a headless container."""
    reg = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest()},
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    assert reg.status_code == 200

    resp = auth_client.get(
        "/apps/loitering-detection/config",
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == "loitering-detection"
    assert isinstance(body["config"], dict)

    # And it reflects a PUT (user-JWT path) — the registry is the
    # single source of truth the app converges to.
    put = auth_client.put(
        "/apps/loitering-detection/config",
        json={"watch_labels": ["person", "car"]},
    )
    assert put.status_code == 200
    resp2 = auth_client.get(
        "/apps/loitering-detection/config",
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    assert resp2.json()["config"]["watch_labels"] == ["person", "car"]


def test_get_config_requires_a_credential(auth_client):
    """No JWT, no internal key → 401; wrong key → 401."""
    import httpx as _httpx  # noqa: F401 — parity with sibling tests

    reg = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest()},
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    assert reg.status_code == 200
    bare = auth_client.get(
        "/apps/loitering-detection/config", headers={"Authorization": ""}
    )
    assert bare.status_code in (401, 403)
    wrong = auth_client.get(
        "/apps/loitering-detection/config",
        headers={"X-Internal-Api-Key": "not-the-key"},
    )
    assert wrong.status_code in (401, 403)


# ── Manifest-declared actions (user-JWT-only proxy) ─────────────────


def _manifest_with_action(**overrides) -> dict:
    m = _manifest(**overrides)
    m["actions"] = [
        {
            "name": "search",
            "label": "Search footage",
            "params": [
                {"name": "query", "type": "str", "required": True,
                 "default": None, "per_camera": False, "description": ""},
                {"name": "limit", "type": "int", "required": False,
                 "default": 10, "per_camera": False, "description": ""},
            ],
            "description": "", "confirm": False,
        }
    ]
    return m


def _register_action_app(auth_client, enabled=True):
    reg = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest_with_action()},
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    assert reg.status_code == 200
    # Registering enables it; the disabled case has to ask for that.
    if not enabled:
        off = auth_client.post("/apps/loitering-detection/disable")
        assert off.status_code == 200
    return reg


class _ActionClient:
    """Fake httpx.AsyncClient recording the proxied POST."""

    calls: list = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None, headers=None):
        type(self).calls.append((url, json, dict(headers or {})))

        class _R:
            status_code = 200

            def json(self):
                return {"results": [{"camera": "cam-1", "caption": "red truck"}]}

        return _R()


def test_action_invoke_happy_path(auth_client, monkeypatch):
    _register_action_app(auth_client)
    _ActionClient.calls = []
    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _ActionClient)

    resp = auth_client.post(
        "/apps/loitering-detection/actions/search",
        json={"query": "red truck", "limit": 5},
    )
    assert resp.status_code == 200
    assert resp.json()["results"][0]["caption"] == "red truck"
    # Proxied to the app's contract surface with the validated params
    # AND the deployment key (the app's action POST is key-gated).
    assert len(_ActionClient.calls) == 1
    url, payload, headers = _ActionClient.calls[0]
    assert url == "http://loitering:9200/actions/search"
    assert payload == {"query": "red truck", "limit": 5}
    assert headers.get("X-Internal-Api-Key") == _effective_internal_key()
    # Audited with param KEYS only — never operator search terms.
    s = auth_client.session_factory()
    try:
        audits = [
            a for a in s.query(AuditLog).all()
            if a.action == "app.action.invoke"
        ]
    finally:
        s.close()
    assert len(audits) == 1
    details = audits[0].details
    if isinstance(details, str):
        import json as _json
        details = _json.loads(details)
    assert details["param_keys"] == ["limit", "query"]
    assert "red truck" not in str(audits[0].details)


def test_action_internal_key_cannot_invoke(monkeypatch):
    """GOVERNANCE: actions are operator verbs — the service key (which
    the OpenNVR Agent holds) must NEVER invoke one. A prompt-injected
    agent must not be able to act on an app. Uses a client with REAL
    auth (no get_current_active_user override): the key alone bounces
    at the door, before any registry lookup or proxying."""
    _ActionClient.calls = []
    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _ActionClient)
    app, _sf, engine = _make_app()
    with TestClient(app) as tc:
        resp = tc.post(
            "/apps/loitering-detection/actions/search",
            json={"query": "x"},
            headers={"X-Internal-Api-Key": _effective_internal_key()},
        )
    engine.dispose()
    assert resp.status_code in (401, 403)
    assert _ActionClient.calls == []  # never reached the app


def test_action_undeclared_is_404(auth_client, monkeypatch):
    _register_action_app(auth_client)
    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _ActionClient)
    resp = auth_client.post(
        "/apps/loitering-detection/actions/enroll-face", json={}
    )
    assert resp.status_code == 404
    assert "declares no action" in resp.json()["detail"]


def test_action_bad_params_is_400(auth_client, monkeypatch):
    _register_action_app(auth_client)
    _ActionClient.calls = []
    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _ActionClient)
    resp = auth_client.post(
        "/apps/loitering-detection/actions/search",
        json={"query": "x", "limit": "ten"},
    )
    assert resp.status_code == 400
    assert _ActionClient.calls == []


def test_action_disabled_app_is_409(auth_client, monkeypatch):
    _register_action_app(auth_client, enabled=False)
    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _ActionClient)
    resp = auth_client.post(
        "/apps/loitering-detection/actions/search", json={"query": "x"}
    )
    assert resp.status_code == 409


# ─── A plugin's first registration, with its bootstrap token ──────────────


@pytest.fixture
def plugin_token(tmp_path, monkeypatch):
    """services/pro_features.py writes one token per feature in core's
    table; the plugin's container mounts only its own folder."""
    from services import pro_features

    monkeypatch.setenv("OPENNVR_PLUGIN_KEYS_DIR", str(tmp_path))
    pro_features.ensure_bootstrap_tokens()
    return (tmp_path / "sites" / "token").read_text().strip()


def _register_plugin(client, token, app_id="sites"):
    return client.post(
        "/apps/register",
        json={"url": f"http://{app_id}:9400", "wants_key": True,
              "manifest": _manifest(id=app_id, name=app_id, provides=["feature:sites"])},
        headers={"X-OpenNVR-Plugin-Token": token},
    )


def test_a_plugin_registers_with_its_bootstrap_token_and_gets_its_own_key(auth_client, plugin_token):
    resp = _register_plugin(auth_client, plugin_token)
    assert resp.status_code == 200, resp.text
    assert resp.json().get("api_key", "").startswith("oak_sites_")


def test_a_registered_plugin_is_not_listed_as_an_app(auth_client, plugin_token):
    """A plugin registers like an app (its own key, its licence), but it is
    part of OpenNVR, not an app: GET /apps (the App Catalog's Installed
    group, the nav, the Agent's skills) leaves it out; GET /api/v1/features
    shows it."""
    assert _register_plugin(auth_client, plugin_token).status_code == 200
    listing = auth_client.get("/apps", headers={"X-Internal-Api-Key": _effective_internal_key()})
    assert listing.status_code == 200, listing.text
    assert "sites" not in {a["id"] for a in listing.json()}


def test_a_bootstrap_token_registers_nothing_else(auth_client, plugin_token, tmp_path):
    # Another app id: not the one core's table gives this token.
    assert _register_plugin(auth_client, plugin_token, app_id="loitering-detection").status_code == 401
    # A wrong token.
    assert _register_plugin(auth_client, "not-the-token").status_code == 401
    # Token files are written once and kept.
    from services import pro_features

    pro_features.ensure_bootstrap_tokens()
    assert (tmp_path / "sites" / "token").read_text().strip() == plugin_token


def test_features_and_catalog_apps_have_a_token_and_nothing_else(plugin_token, tmp_path):
    from services import pro_features

    from routers.apps import _load_apps_index

    catalog = {e.id for e in _load_apps_index()}
    expected = {f.app_id for f in pro_features.FEATURES.values()} | catalog
    assert {p.name for p in tmp_path.iterdir()} == expected
    assert "loitering-detection" in catalog
    assert not pro_features.bootstrap_token_ok("loitering-detection", plugin_token)
    assert not pro_features.bootstrap_token_ok("not-in-the-catalog", "anything")


def test_an_id_that_could_leave_the_keys_folder_gets_no_token(monkeypatch, tmp_path):
    from services import pro_features

    monkeypatch.setenv("OPENNVR_PLUGIN_KEYS_DIR", str(tmp_path / "keys"))
    monkeypatch.setattr(pro_features, "_catalog_app_ids", lambda: {"../escape", "Upper", "ok-app"})
    pro_features.ensure_bootstrap_tokens()
    assert "ok-app" in pro_features.bootstrap_app_ids()
    assert not (tmp_path / "escape").exists()
    assert not (tmp_path / "keys" / "Upper").exists()
    assert (tmp_path / "keys" / "ok-app" / "token").is_file()


# ─── A catalog app's registration, with its own bootstrap token ──────────


def _register_catalog_app(client, token, app_id="loitering-detection", wants_key=True):
    return client.post(
        "/apps/register",
        json={"url": f"http://{app_id}:9200", "wants_key": wants_key,
              "manifest": _manifest(id=app_id, name=app_id)},
        headers={"X-OpenNVR-Plugin-Token": token},
    )


def test_a_catalog_app_registers_with_its_own_token_not_the_site_key(auth_client, plugin_token, tmp_path):
    token = (tmp_path / "loitering-detection" / "token").read_text().strip()
    resp = _register_catalog_app(auth_client, token)
    assert resp.status_code == 200, resp.text
    assert resp.json()["api_key"].startswith("oak_loitering-detection_")
    with auth_client.session_factory() as s:
        row = (s.query(AuditLog).filter(AuditLog.action == "app.register")
               .order_by(AuditLog.id.desc()).first())
        assert '"registered_by": "bootstrap:loitering-detection"' in row.details


def test_a_catalog_apps_token_registers_only_that_app(auth_client, plugin_token, tmp_path):
    token = (tmp_path / "loitering-detection" / "token").read_text().strip()
    assert _register_catalog_app(auth_client, token, app_id="line-crossing").status_code == 401
    assert _register_catalog_app(auth_client, token, app_id="sites").status_code == 401
    with auth_client.session_factory() as s:
        assert s.query(InstalledApp).count() == 0


def test_a_recreated_catalog_app_gets_a_fresh_key_with_its_token(auth_client, plugin_token, tmp_path):
    """Most app containers keep no key across a recreate: the token, not the
    site key, gets the new one, and the old key stops working."""
    token = (tmp_path / "loitering-detection" / "token").read_text().strip()
    first = _register_catalog_app(auth_client, token).json()["api_key"]
    second = _register_catalog_app(auth_client, token)
    assert second.status_code == 200, second.text
    fresh = second.json()["api_key"]
    assert fresh != first
    old = auth_client.get("/apps/loitering-detection/status", headers={"X-Internal-Api-Key": first})
    assert old.status_code == 401
    # Asking for no key keeps the one it has.
    again = _register_catalog_app(auth_client, token, wants_key=False)
    assert again.status_code == 200 and "api_key" not in again.json()



def test_registering_an_app_as_a_user_needs_apps_install(auth_client):
    """A registration replaces an app's address and manifest and can hand
    out its key: a signed-in user without apps.install may not."""
    token = create_access_token({"sub": "viewer"})
    resp = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest(), "wants_key": True},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403
    with auth_client.session_factory() as s:
        assert s.query(InstalledApp).count() == 0


def test_a_features_plugin_registers_only_as_itself(auth_client, plugin_token):
    """Neither the site key nor an administrator may (re)register the app a
    feature's plugin is: that would hand its key, and the feature, over."""
    body = {"url": "http://sites:9400", "wants_key": True,
            "manifest": _manifest(id="sites", name="sites", provides=["feature:sites"])}
    assert auth_client.post("/apps/register", json=body,
                            headers={"X-Internal-Api-Key": _effective_internal_key()}).status_code == 403
    admin = create_access_token({"sub": "operator"})
    assert auth_client.post("/apps/register", json=body,
                            headers={"Authorization": f"Bearer {admin}"}).status_code == 403
    # Its bootstrap token works once, while it has no key; then it is refused.
    first = _register_plugin(auth_client, plugin_token)
    assert first.status_code == 200
    assert _register_plugin(auth_client, plugin_token).status_code == 409
    # Its own key keeps working.
    own = auth_client.post("/apps/register", json={"url": "http://sites:9400", "manifest": body["manifest"]},
                           headers={"X-Internal-Api-Key": first.json()["api_key"]})
    assert own.status_code == 200


def test_a_bootstrap_token_that_is_not_text_is_refused_cleanly(auth_client, plugin_token):
    resp = auth_client.post("/apps/register", json={"url": "http://sites:9400", "manifest": _manifest(id="sites")},
                            headers={"X-OpenNVR-Plugin-Token": "töken".encode("latin-1")})
    assert resp.status_code == 401


# ─── KAI-C asks core whose an app key is ────────────────────────────────


def _site_registered_key(client) -> str:
    resp = client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest(), "wants_key": True},
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["api_key"]


def test_registration_tells_the_app_kaic_takes_its_key(auth_client):
    resp = auth_client.post(
        "/apps/register",
        json={"url": "http://loitering:9200", "manifest": _manifest(), "wants_key": True},
        headers={"X-Internal-Api-Key": _effective_internal_key()},
    )
    assert resp.json()["registry"]["kaic"] == {"auth": "app_key"}


def test_introspect_answers_whose_key_it_is(auth_client):
    key = _site_registered_key(auth_client)
    site = {"X-Internal-Api-Key": _effective_internal_key()}
    live = auth_client.post("/apps/keys/introspect", json={"key": key}, headers=site)
    assert live.status_code == 200
    assert live.json() == {"active": True, "app_id": "loitering-detection", "enabled": True}
    for other in ("oak_loitering-detection_" + "0" * 32, "not-a-key"):
        dead = auth_client.post("/apps/keys/introspect", json={"key": other}, headers=site)
        assert dead.json()["active"] is False


def test_only_the_site_key_may_introspect(auth_client):
    key = _site_registered_key(auth_client)
    for headers in ({}, {"X-Internal-Api-Key": key}, {"X-Internal-Api-Key": "wrong"},
                    {"Authorization": f"Bearer {create_access_token({'sub': 'operator'})}"}):
        resp = auth_client.post("/apps/keys/introspect", json={"key": key}, headers=headers)
        assert resp.status_code == 401, headers
