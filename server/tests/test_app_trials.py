# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""A licensed app's trial: what the app view says, and the trial that
starts by itself when a running app's new version needs a licence."""

from __future__ import annotations

import datetime as _dt

if not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.timezone.utc  # noqa: UP017

import asyncio
import json
import os
import secrets
import sys
import types as _types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

from cryptography.fernet import Fernet  # noqa: E402

SITE_KEY = secrets.token_urlsafe(48)
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", SITE_KEY)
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

import core.auth as auth_mod  # noqa: E402
from core.config import settings  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import AuditLog, InstalledApp, Role, SecuritySetting, User  # noqa: E402
from routers import apps as apps_router  # noqa: E402
from services import app_entitlements as ent  # noqa: E402

TRIAL = {"days": 14, "limits": {"cameras": 4}}


def _manifest(app_id="attendly", version="1.6.0", licensed=True, trial=TRIAL):
    m = {"id": app_id, "name": app_id.title(), "version": version, "category": "attendance",
         "summary": "", "requires_tasks": [], "subscribes": None, "params": [], "emits": []}
    if licensed:
        m.update(pricing="paid", entitlement="license_key", trial=trial)
    return m


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(settings, "internal_api_key", SITE_KEY, raising=False)
    monkeypatch.setattr(auth_mod, "auth_logger", _L(), raising=False)
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    s = session_factory()
    role = Role(name="admin")
    s.add(role)
    s.flush()
    admin = User(username="admin", email="a@x", hashed_password="x", role_id=role.id,
                 is_superuser=True, is_active=True)
    s.add(admin)
    s.commit()
    s.close()

    spawned: list[str] = []

    def fake_spawn(coro, *, name=None):
        spawned.append(name or "")
        coro.close()        # not run here; verify_soon has its own test

    import core.background_tasks as bg

    monkeypatch.setattr(bg, "spawn_background", fake_spawn)

    app = FastAPI()
    app.include_router(apps_router.router)

    def _db():
        sess = session_factory()
        try:
            yield sess
        finally:
            sess.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[auth_mod.get_current_superuser] = lambda: admin
    with TestClient(app) as tc:
        yield tc, session_factory, spawned


def _register(tc, manifest, url="http://attendly:9300"):
    return tc.post("/apps/register", json={"url": url, "manifest": manifest},
                   headers={"X-Internal-Api-Key": SITE_KEY})


def _row(session_factory, app_id="attendly"):
    with session_factory() as s:
        row = s.get(InstalledApp, app_id)
        s.expunge(row)
        return row


def _audits(session_factory, action):
    with session_factory() as s:
        return [a for a in s.query(AuditLog).all() if a.action == action]


# ── the upgrade that brings a licence ────────────────────────────────────


def test_a_running_app_that_becomes_licensed_starts_its_trial(env):
    tc, sf, spawned = env
    assert _register(tc, _manifest(version="1.5.0", licensed=False)).status_code == 200
    assert _row(sf).enabled is True                     # a free app: on
    r = _register(tc, _manifest())                      # the licensed upgrade
    assert r.status_code == 200
    row = _row(sf)
    assert row.enabled is True and row.license_key_encrypted
    assert ent._stored_key(row) == "trial" and row.entitlement_status == "unverified"
    assert spawned == ["licence-verify-attendly"]
    assert len(_audits(sf, "app.license.trial_auto")) == 1
    # It happens once: the next registration (a restart) changes nothing.
    _register(tc, _manifest())
    assert spawned == ["licence-verify-attendly"] and len(_audits(sf, "app.license.trial_auto")) == 1


@pytest.mark.parametrize("case", ["new install", "disabled", "trial used", "key stored", "no trial terms", "free"])
def test_no_trial_starts_by_itself_otherwise(env, case):
    tc, sf, spawned = env
    if case == "new install":
        _register(tc, _manifest())
        row = _row(sf)
        assert row.enabled is False and not row.license_key_encrypted   # the admin starts it
        assert spawned == []
        return
    _register(tc, _manifest(version="1.5.0", licensed=False))
    with sf() as s:
        row = s.get(InstalledApp, "attendly")
        if case == "disabled":
            row.enabled = False
        elif case == "trial used":
            s.add(SecuritySetting(key="trial_used:attendly",
                                  json_value=json.dumps({"until": (datetime.now(UTC) - timedelta(days=1)).isoformat()})))
        elif case == "key stored":
            ent.store_license_key(row, "onvl1.x.y")
        s.commit()
    manifest = _manifest(licensed=case != "free", trial=None if case == "no trial terms" else TRIAL)
    _register(tc, manifest)
    assert spawned == []
    assert _audits(sf, "app.license.trial_auto") == []
    if case != "key stored":
        assert ent._stored_key(_row(sf)) is None


def test_registering_one_app_never_starts_anothers_trial(env):
    tc, sf, spawned = env
    _register(tc, _manifest("attendly", version="1.5.0", licensed=False))
    _register(tc, _manifest("society", version="0.0.9", licensed=False), url="http://society:9310")
    _register(tc, _manifest("society"), url="http://society:9310")
    assert spawned == ["licence-verify-society"]
    assert ent._stored_key(_row(sf, "attendly")) is None


# ── what the app view says ───────────────────────────────────────────────


def test_the_app_view_carries_the_trial_and_the_catalogs_request_page(env, monkeypatch):
    tc, sf, _ = env
    entry = apps_router.IndexEntry(id="attendly", name="Attendly", summary="", category="attendance",
                                   version="1.6.0", kind="external", external_url="https://example.org",
                                   docs_url="https://example.org", trial_request_url="https://opennvr.org/trial")
    monkeypatch.setattr(apps_router, "_load_apps_index", lambda: [entry])
    out = _register(tc, _manifest()).json()
    assert out["trial"] == TRIAL and out["trial_used"] is False
    assert out["trial_request_url"] == "https://opennvr.org/trial"
    with sf() as s:
        row = s.get(InstalledApp, "attendly")
        row.entitlement_plan = "trial"
        s.commit()
    body = tc.get("/apps", headers={"X-Internal-Api-Key": SITE_KEY}).json()
    apps = body["apps"] if isinstance(body, dict) else body
    listed = [a for a in apps if a["id"] == "attendly"][0]
    assert listed["trial_used"] is True


def test_the_catalogs_request_page_must_be_https():
    base = dict(id="x", name="X", summary="", category="c", version="1", kind="external",
                external_url="https://example.org", docs_url="https://example.org")
    with pytest.raises(ValueError, match="trial_request_url"):
        apps_router.IndexEntry(**base, trial_request_url="http://example.org/trial")
    with pytest.raises(ValueError, match="trial_request_url"):
        apps_router.IndexEntry(**base, trial_request_url="javascript:alert(1)")
    assert apps_router.IndexEntry(**base).trial_request_url is None


# ── a trial still running after a reinstall ──────────────────────────────


def _listed(tc):
    body = tc.get("/apps", headers={"X-Internal-Api-Key": SITE_KEY}).json()
    return [a for a in (body["apps"] if isinstance(body, dict) else body) if a["id"] == "attendly"][0]


@pytest.mark.parametrize("key,days,resumable", [
    ("trial", 13, True),            # the built-in trial, still running
    ("trial", -1, False),           # ended
    ("onvl1.x.y", 25, False),       # extended: only its own key brings it back
])
def test_a_reinstalled_app_can_resume_a_trial_that_still_runs(env, monkeypatch, key, days, resumable):
    tc, sf, _ = env
    _register(tc, _manifest())
    until = datetime.now(UTC) + timedelta(days=days)

    class _Answer:
        status_code = 200

        def json(self):
            return {"valid": days > 0, "plan": "trial", "expires_at": until.isoformat()}

    async def fake_post(self, url, **kw):
        return _Answer()

    monkeypatch.setattr(ent.httpx.AsyncClient, "post", fake_post)
    with sf() as s:
        row = s.get(InstalledApp, "attendly")
        ent.store_license_key(row, key)
        asyncio.run(ent.verify_with_app(row))
        s.commit()
        s.delete(row)               # uninstalled: the key goes with the row
        s.commit()
    _register(tc, _manifest())
    app = _listed(tc)
    assert app["entitlement"]["has_license_key"] is False
    assert app["trial_used"] is True and app["trial_until"] == until.isoformat()
    assert app["trial_resumable"] is resumable


def test_resuming_never_replaces_a_licence_that_works(env):
    tc, sf, _ = env
    _register(tc, _manifest())
    with sf() as s:
        # A record from before core kept which kind of trial it was.
        s.add(SecuritySetting(key="trial_used:attendly",
                              json_value=json.dumps({"until": (datetime.now(UTC) + timedelta(days=5)).isoformat()})))
        s.commit()
    assert _listed(tc)["trial_resumable"] is True
    for status in ("unverified", "valid"):
        with sf() as s:
            row = s.get(InstalledApp, "attendly")
            ent.store_license_key(row, "onvl1.x.y")
            row.entitlement_status = status
            s.commit()
        assert _listed(tc)["trial_resumable"] is False


# ── asking once the app answers ──────────────────────────────────────────


def test_verify_soon_asks_until_the_app_answers(env, monkeypatch):
    tc, sf, _ = env
    _register(tc, _manifest(version="1.5.0", licensed=False))
    _register(tc, _manifest())
    answers = iter([None, None, "valid"])      # starting, starting, answered

    async def fake_verify(row):
        status = next(answers)
        if status:
            row.entitlement_status = status
            row.entitlement_plan = "trial"
        return {}

    monkeypatch.setattr(ent, "verify_with_app", fake_verify)
    status = asyncio.run(ent.verify_soon("attendly", session_factory=sf, delays=(0, 0, 0, 0)))
    assert status == "valid" and _row(sf).entitlement_plan == "trial"


def test_verify_soon_gives_up_quietly_on_an_app_that_never_answers(env, monkeypatch):
    tc, sf, _ = env
    _register(tc, _manifest(version="1.5.0", licensed=False))
    _register(tc, _manifest())

    async def unreachable(row):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(ent, "verify_with_app", unreachable)
    assert asyncio.run(ent.verify_soon("attendly", session_factory=sf, delays=(0, 0))) is None
    assert asyncio.run(ent.verify_soon("gone", session_factory=sf, delays=(0,))) is None
