# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""An app's config secrets reach only those who may hold them."""
from __future__ import annotations

import datetime as _dt

if not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.timezone.utc  # noqa: UP017

import os
import secrets
import sys
import types as _types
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

_lm = _types.ModuleType("core.logging_config")


class _L:
    def __getattr__(self, _n):
        return lambda *a, **k: None


_lm.__getattr__ = lambda _n: _L()
_lm.setup_logging = lambda *a, **k: None
sys.modules.setdefault("core.logging_config", _lm)

from fastapi import Depends, FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.auth as auth_mod  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import Camera, CameraPermission, InstalledApp, Role, User  # noqa: E402
from routers import apps as apps_router  # noqa: E402
from routers.apps import get_read_principal  # noqa: E402

MANIFEST = {
    "id": "alert-notifier",
    "name": "Alert Notifier",
    "version": "1.0.0",
    "category": "notifications",
    "summary": "Sends alerts out.",
    "requires_tasks": [],
    "subscribes": "opennvr.alerts.>",
    "params": [
        {"name": "channels", "required": False, "type": "list",
         "default": None, "per_camera": False, "description": ""},
        {"name": "relay_login", "required": False, "type": "str", "secret": True,
         "default": None, "per_camera": False, "description": ""},
        {"name": "max_per_hour", "required": False, "type": "int",
         "default": 30, "per_camera": False, "description": ""},
        {"name": "zones", "required": False, "type": "geometry.polygon",
         "default": None, "per_camera": True, "description": ""},
    ],
    "emits": [],
}

BOT_TOKEN = "123456:real-bot-token"
CONFIG = {
    "channels": [{"type": "telegram", "bot_token": BOT_TOKEN, "chat_id": "42"},
                 {"type": "webhook", "url": "https://hooks.example/x", "headers": {"X-Api-Key": "k-1"}}],
    "relay_login": "hunter2",
    "max_per_hour": 30,
}


@pytest.fixture()
def env():
    engine = create_engine("sqlite:///:memory:",
                           connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    s = SessionLocal()
    role = Role(name="admin")
    s.add(role)
    s.flush()
    admin = User(username="admin", email="a@x", hashed_password="x",
                 role_id=role.id, is_superuser=True)
    guard = User(username="guard", email="g@x", hashed_password="x", role_id=role.id)
    s.add_all([admin, guard])
    s.flush()
    yard = Camera(name="Yard", ip_address="10.0.0.2", owner_id=admin.id)
    s.add(yard)
    s.flush()
    s.add(CameraPermission(user_id=guard.id, camera_id=yard.id, can_view=True, can_manage=True))
    cfg = dict(CONFIG, zones={f"cam{yard.id}": [[0, 0], [1, 0], [1, 1]]})
    s.add(InstalledApp(id="alert-notifier", name="Alert Notifier", version="1.0.0",
                       url="http://alert-notifier:9200", manifest_json=MANIFEST,
                       enabled=True, config_json=cfg))
    s.add(InstalledApp(id="loitering-detection", name="Loitering", version="1.0.0",
                       url="http://loitering:9200", manifest_json={"id": "loitering-detection"},
                       enabled=True, config_json={"threshold_s": 30}))
    s.commit()
    yard_key = f"cam{yard.id}"
    s.close()

    app = FastAPI()
    app.include_router(apps_router.router)

    def _db():
        sess = SessionLocal()
        try:
            yield sess
        finally:
            sess.close()

    current = {"principal": guard}

    def _who(db=Depends(get_db)):
        # A user as the real dependencies give it: loaded in the request's
        # own session, so its role and permissions can be read.
        who = current["principal"]
        return db.get(User, who.id) if isinstance(who, User) else who

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[auth_mod.get_current_active_user] = _who
    app.dependency_overrides[get_read_principal] = _who
    with TestClient(app) as tc:
        yield tc, current, admin, guard, yard_key, SessionLocal
    engine.dispose()


def _listed(tc, app_id):
    return next(a for a in tc.get("/apps").json() if a["id"] == app_id)


def _assert_masked(cfg):
    assert cfg["channels"][0]["bot_token"] == apps_router.SECRET_MASK
    assert cfg["channels"][0]["chat_id"] == "42"                 # not a secret
    assert cfg["channels"][1]["headers"]["X-Api-Key"] == apps_router.SECRET_MASK
    assert cfg["channels"][1]["url"] == "https://hooks.example/x"
    assert cfg["relay_login"] == apps_router.SECRET_MASK          # declared secret
    assert cfg["max_per_hour"] == 30


def test_a_user_who_is_not_a_superuser_never_reads_an_apps_secrets(env):
    tc, current, admin, guard, yard, _ = env
    _assert_masked(_listed(tc, "alert-notifier")["config"])
    _assert_masked(tc.get("/apps/alert-notifier/config").json()["config"])
    assert BOT_TOKEN not in tc.get("/apps").text
    assert "hunter2" not in tc.get("/apps/alert-notifier/config").text


def test_a_superuser_and_the_site_key_read_them(env):
    tc, current, admin, guard, yard, _ = env
    for principal in (admin, None):
        current["principal"] = principal
        cfg = _listed(tc, "alert-notifier")["config"]
        assert cfg["channels"][0]["bot_token"] == BOT_TOKEN
        assert cfg["relay_login"] == "hunter2"


def test_an_app_key_reads_its_own_config_and_no_other_apps(env):
    from services.app_keys import AppPrincipal

    tc, current, admin, guard, yard, _ = env
    current["principal"] = AppPrincipal(app_id="loitering-detection")
    listing = {a["id"]: a for a in tc.get("/apps").json()}
    assert listing["alert-notifier"]["config"] == {}
    assert listing["loitering-detection"]["config"] == {"threshold_s": 30}
    assert BOT_TOKEN not in tc.get("/apps").text
    # The notifier itself still gets its secrets: it needs them to send.
    current["principal"] = AppPrincipal(app_id="alert-notifier")
    own = _listed(tc, "alert-notifier")["config"]
    assert own["channels"][0]["bot_token"] == BOT_TOKEN


def test_saving_the_masked_form_back_changes_no_secret(env):
    """A non-superuser edits their camera's zone and sends the form back,
    masked secrets included: that is no change to a site-wide setting."""
    tc, current, admin, guard, yard, SessionLocal = env
    shown = tc.get("/apps/alert-notifier/config").json()["config"]
    tri = [[0, 0], [2, 0], [2, 2]]
    r = tc.put("/apps/alert-notifier/config", json=dict(shown, zones={yard: tri}))
    assert r.status_code == 200, r.text
    _assert_masked(r.json()["config"])
    with SessionLocal() as s:
        stored = s.get(InstalledApp, "alert-notifier").config_json
    assert stored["channels"][0]["bot_token"] == BOT_TOKEN
    assert stored["relay_login"] == "hunter2"
    assert stored["zones"][yard] == tri
    # Changing a secret is still a superuser's call.
    r = tc.put("/apps/alert-notifier/config", json=dict(shown, relay_login="mine"))
    assert r.status_code == 403


def test_secret_looking_keys_are_masked_at_any_depth():
    out = apps_router._redact_config({}, {
        "password": "p", "nested": {"api_key": "a", "list": [{"private_key": "k"}]},
        "token_ttl": 60, "empty_secret": "", "name": "front",
    })
    m = apps_router.SECRET_MASK
    assert out == {"password": m, "nested": {"api_key": m, "list": [{"private_key": m}]},
                   "token_ttl": 60, "empty_secret": "", "name": "front"}


def _give_apps_manage(SessionLocal, user):
    from models import Permission, RolePermission

    with SessionLocal() as s:
        role = Role(name="app-manager")
        perm = Permission(name="apps.manage")
        s.add_all([role, perm])
        s.flush()
        s.add(RolePermission(role_id=role.id, permission_id=perm.id))
        s.get(User, user.id).role_id = role.id
        s.commit()


def test_a_holder_of_apps_manage_sets_secrets_but_never_reads_them(env):
    """apps.manage lets a user who is not a superuser set every site-wide
    setting. Secrets stay write-only for them: they are shown masks, saving
    the form keeps the stored values, and a new value they type is stored."""
    tc, current, admin, guard, yard, SessionLocal = env
    _give_apps_manage(SessionLocal, guard)
    shown = tc.get("/apps/alert-notifier/config").json()["config"]
    _assert_masked(shown)
    _assert_masked(_listed(tc, "alert-notifier")["config"])
    assert BOT_TOKEN not in tc.get("/apps").text
    r = tc.put("/apps/alert-notifier/config", json=dict(shown, max_per_hour=10))
    assert r.status_code == 200, r.text
    with SessionLocal() as s:
        stored = s.get(InstalledApp, "alert-notifier").config_json
    assert stored["channels"][0]["bot_token"] == BOT_TOKEN
    assert stored["relay_login"] == "hunter2" and stored["max_per_hour"] == 10
    r = tc.put("/apps/alert-notifier/config", json=dict(shown, relay_login="new-login"))
    assert r.status_code == 200, r.text
    with SessionLocal() as s:
        assert s.get(InstalledApp, "alert-notifier").config_json["relay_login"] == "new-login"


def test_a_mask_saved_back_is_never_stored_whoever_saves_it(env):
    """A form opened by someone who saw masks and saved by someone who may
    change everything: the mask is not a value."""
    tc, current, admin, guard, yard, SessionLocal = env
    masked = tc.get("/apps/alert-notifier/config").json()["config"]
    _assert_masked(masked)
    for who in ("superuser", "apps.manage"):
        if who == "superuser":
            current["principal"] = admin
        else:
            _give_apps_manage(SessionLocal, guard)
            current["principal"] = guard
        r = tc.put("/apps/alert-notifier/config", json=dict(masked, max_per_hour=5))
        assert r.status_code == 200, (who, r.text)
        with SessionLocal() as s:
            stored = s.get(InstalledApp, "alert-notifier").config_json
        assert stored["channels"][0]["bot_token"] == BOT_TOKEN, who
        assert stored["channels"][1]["headers"]["X-Api-Key"] == "k-1", who
        assert stored["relay_login"] == "hunter2", who


def test_restoring_a_mask_with_nothing_stored_leaves_it_empty():
    out = apps_router._restore_masked(
        {}, {"password": "p"},
        {"password": apps_router.SECRET_MASK, "api_key": apps_router.SECRET_MASK,
         "name": apps_router.SECRET_MASK})
    assert out == {"password": "p", "api_key": "", "name": apps_router.SECRET_MASK}


def test_an_apps_manage_save_keeps_the_zones_of_cameras_they_cannot_see(env):
    """An apps.manage holder reads per-camera entries only for cameras they
    can see. Their save must not erase, or set, another camera's entry."""
    tc, current, admin, guard, yard, SessionLocal = env
    with SessionLocal() as s:
        gate = Camera(name="Gate", ip_address="10.0.0.3", owner_id=admin.id)
        s.add(gate)
        s.flush()
        gate_key = f"cam{gate.id}"
        row = s.get(InstalledApp, "alert-notifier")
        row.config_json = dict(row.config_json,
                               zones=dict(row.config_json["zones"], **{gate_key: [[5, 5], [6, 5], [6, 6]]}))
        s.commit()
    _give_apps_manage(SessionLocal, guard)
    shown = tc.get("/apps/alert-notifier/config").json()["config"]
    assert set(shown["zones"]) == {yard}
    assert gate_key not in _listed(tc, "alert-notifier")["config"]["zones"]
    tri = [[0, 0], [3, 0], [3, 3]]
    r = tc.put("/apps/alert-notifier/config", json=dict(shown, zones={yard: tri}))
    assert r.status_code == 200, r.text
    r = tc.put("/apps/alert-notifier/config",
               json=dict(shown, zones={yard: tri, gate_key: [[9, 9], [8, 9], [8, 8]]}))
    assert r.status_code == 200, r.text
    with SessionLocal() as s:
        zones = s.get(InstalledApp, "alert-notifier").config_json["zones"]
    assert zones == {yard: tri, gate_key: [[5, 5], [6, 5], [6, 6]]}

