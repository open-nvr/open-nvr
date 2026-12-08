# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Alarm sound: the ``alerts.sound`` permission, and ``alarm_sound_enabled``
on the users API as a shortcut over it (#1148, #1154 step 5).

An administrator can turn an account's alarm sounds off; the dashboard then
shows that account's alerts without playing a sound. Off is a deny override
on ``alerts.sound``; on clears it, or allows it when the role lacks it. Only
a superuser can change it (``PUT /users/{id}``); an account cannot change it
for itself through ``PUT /users/me``; a superuser cannot be silenced. On
upgrade, accounts #1148's column had silenced keep their silence.

Run with:
    cd server && pytest tests/test_user_alarm_sound.py -v
"""
from __future__ import annotations

import os
import secrets
import sys
import types as _types
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HERE))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_alarm_sound_test.db")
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
from jose import jwt  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.auth as core_auth  # noqa: E402
from core.auth import create_access_token, get_password_hash  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import (  # noqa: E402
    Permission,
    Role,
    RolePermission,
    User,
    UserPermissionOverride,
)
from routers import (  # noqa: E402
    auth as auth_router,
    users as users_router,
)
from services.app_user_context import mint_user_context  # noqa: E402

PASSWORD = "Str0ng!passw0rd"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(core_auth, "auth_logger", _L(), raising=False)
    monkeypatch.setattr(users_router, "main_logger", _L(), raising=False)

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(eng)
    session_factory = sessionmaker(bind=eng)

    app = FastAPI()
    app.include_router(users_router.router, prefix="/api/v1")
    app.include_router(auth_router.router, prefix="/api/v1")

    def _get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _get_db

    db = session_factory()
    role = Role(name="operator", description="test role")
    bare = Role(name="bare", description="no alarm sound")
    sound = Permission(name="alerts.sound", description="Hear alarm sounds")
    db.add_all([role, bare, sound])
    db.flush()
    db.add(RolePermission(role_id=role.id, permission_id=sound.id))
    hashed = get_password_hash(PASSWORD)
    root = User(username="root", email="root@example.com", hashed_password=hashed,
                is_active=True, is_superuser=True, password_set=True,
                mfa_enabled=True, role_id=role.id)
    plain = User(username="plain", email="plain@example.com", hashed_password=hashed,
                 is_active=True, is_superuser=False, password_set=True, mfa_enabled=True,
                 role_id=role.id)
    other = User(username="other", email="other@example.com", hashed_password=hashed,
                 is_active=True, is_superuser=False, password_set=True, mfa_enabled=True,
                 role_id=role.id)
    quiet = User(username="quiet", email="quiet@example.com", hashed_password=hashed,
                 is_active=True, is_superuser=False, password_set=True, mfa_enabled=True,
                 role_id=bare.id)
    db.add_all([root, plain, other, quiet])
    db.commit()
    client = TestClient(app)
    try:
        yield _types.SimpleNamespace(client=client, db=db, root=root, plain=plain,
                                     other=other, quiet=quiet, role=role)
    finally:
        db.close()


def _auth(username):
    return {"Authorization": f"Bearer {create_access_token({'sub': username})}"}


def _stored(env, username) -> bool:
    """Whether the account holds alerts.sound, read fresh."""
    env.db.expire_all()
    return env.db.query(User).filter_by(username=username).one().alarm_sound_enabled


def _override(env, username):
    env.db.expire_all()
    uid = env.db.query(User).filter_by(username=username).one().id
    row = env.db.query(UserPermissionOverride).filter_by(user_id=uid).first()
    return None if row is None else row.allow


# ── default ────────────────────────────────────────────────────────────


def test_accounts_whose_role_holds_alerts_sound_hear(env):
    r = env.client.get("/api/v1/auth/me", headers=_auth("plain"))
    assert r.status_code == 200, r.text
    assert r.json()["alarm_sound_enabled"] is True
    r = env.client.get("/api/v1/users/me", headers=_auth("plain"))
    assert r.json()["alarm_sound_enabled"] is True
    assert env.client.get("/api/v1/auth/me", headers=_auth("quiet")).json()[
        "alarm_sound_enabled"] is False
    assert env.client.get("/api/v1/auth/me", headers=_auth("root")).json()[
        "alarm_sound_enabled"] is True


def test_new_account_follows_its_role(env):
    body = {"username": "fresh", "email": "fresh@example.com",
            "password": PASSWORD, "role_id": env.role.id}
    r = env.client.post("/api/v1/users/", json=body, headers=_auth("root"))
    assert r.status_code == 200, r.text
    assert r.json()["alarm_sound_enabled"] is True


def test_the_retired_column_is_not_read(env):
    env.plain.alarm_sound_column = False
    env.db.commit()
    assert _stored(env, "plain") is True


# ── administrator ──────────────────────────────────────────────────────


def test_admin_turns_a_users_sound_off_and_on(env):
    r = env.client.put(f"/api/v1/users/{env.plain.id}",
                       json={"alarm_sound_enabled": False}, headers=_auth("root"))
    assert r.status_code == 200, r.text
    assert r.json()["alarm_sound_enabled"] is False
    assert _stored(env, "plain") is False
    assert _override(env, "plain") is False
    # The account itself sees the new value on its next load.
    me = env.client.get("/api/v1/auth/me", headers=_auth("plain")).json()
    assert me["alarm_sound_enabled"] is False
    # Listed for the Users page.
    listed = env.client.get("/api/v1/users/", headers=_auth("root")).json()["users"]
    assert {u["username"]: u["alarm_sound_enabled"] for u in listed}["plain"] is False

    r = env.client.put(f"/api/v1/users/{env.plain.id}",
                       json={"alarm_sound_enabled": True}, headers=_auth("root"))
    assert r.status_code == 200, r.text
    assert r.json()["alarm_sound_enabled"] is True
    # The role gives the sound, so turning it on just clears the override.
    assert _override(env, "plain") is None


def test_turning_sound_on_where_the_role_lacks_it_allows_it(env):
    r = env.client.put(f"/api/v1/users/{env.quiet.id}",
                       json={"alarm_sound_enabled": True}, headers=_auth("root"))
    assert r.status_code == 200 and r.json()["alarm_sound_enabled"] is True
    assert _override(env, "quiet") is True


def test_a_superuser_cannot_be_silenced(env):
    for url in (f"/api/v1/users/{env.root.id}", "/api/v1/users/me"):
        r = env.client.put(url, json={"alarm_sound_enabled": False}, headers=_auth("root"))
        assert r.status_code == 400 and "superuser" in r.text
    r = env.client.put("/api/v1/users/me", json={"alarm_sound_enabled": True},
                       headers=_auth("root"))
    assert r.status_code == 200 and r.json()["alarm_sound_enabled"] is True


def test_explicit_null_is_rejected(env):
    r = env.client.put(f"/api/v1/users/{env.plain.id}",
                       json={"alarm_sound_enabled": None}, headers=_auth("root"))
    assert r.status_code == 422
    assert _stored(env, "plain") is True


# ── everyone else: 403 ─────────────────────────────────────────────────


def test_normal_user_cannot_change_another_users_sound(env):
    r = env.client.put(f"/api/v1/users/{env.other.id}",
                       json={"alarm_sound_enabled": False}, headers=_auth("plain"))
    assert r.status_code == 403
    assert _stored(env, "other") is True


def test_normal_user_cannot_change_own_sound_by_id(env):
    r = env.client.put(f"/api/v1/users/{env.plain.id}",
                       json={"alarm_sound_enabled": False}, headers=_auth("plain"))
    assert r.status_code == 403
    assert _stored(env, "plain") is True


def test_normal_user_cannot_change_own_sound_through_me(env):
    r = env.client.put("/api/v1/users/me", json={"alarm_sound_enabled": False},
                       headers=_auth("plain"))
    assert r.status_code == 403
    assert _stored(env, "plain") is True
    # Profile edits without the field still work.
    r = env.client.put("/api/v1/users/me", json={"first_name": "Pat"}, headers=_auth("plain"))
    assert r.status_code == 200, r.text


def test_normal_user_cannot_list_other_users_setting(env):
    r = env.client.get("/api/v1/users/", headers=_auth("plain"))
    assert r.status_code == 403
    r = env.client.get(f"/api/v1/users/{env.other.id}", headers=_auth("plain"))
    assert r.status_code == 403


# ── apps ───────────────────────────────────────────────────────────────


def test_app_user_context_carries_the_setting(env):
    row = _types.SimpleNamespace(id="example-app", api_key_hash="k" * 64)
    env.client.put(f"/api/v1/users/{env.plain.id}",
                   json={"alarm_sound_enabled": False}, headers=_auth("root"))
    env.db.expire_all()
    plain = env.db.query(User).filter_by(username="plain").one()
    claims = jwt.decode(mint_user_context(env.db, row, plain, purpose="ui"),
                        row.api_key_hash, algorithms=["HS256"], audience=row.id)
    assert claims["alarm_sound"] is False
    claims = jwt.decode(mint_user_context(env.db, row, env.root, purpose="ui"),
                        row.api_key_hash, algorithms=["HS256"], audience=row.id)
    assert claims["alarm_sound"] is True


# ── upgrade ────────────────────────────────────────────────────────────


def test_upgrade_keeps_silenced_accounts_silent():
    """On the boot that creates alerts.sound, roles with alerts.view get it,
    and every account #1148's column had silenced gets a deny override.
    A superuser cannot be silenced, so gets none. Once only."""
    from services.permission_catalog import seed_new_permissions

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    view = Permission(name="alerts.view", description="View security alerts")
    role = Role(name="viewer")
    db.add_all([view, role])
    db.flush()
    db.add(RolePermission(role_id=role.id, permission_id=view.id))
    users = {}
    for name, silenced, sup in (("ann", True, False), ("bob", False, False),
                                ("cy", True, True)):
        u = User(username=name, email=f"{name}@x", hashed_password="h", is_active=True,
                 is_superuser=sup, role_id=role.id, alarm_sound_column=not silenced)
        db.add(u)
        users[name] = u
    db.commit()

    created = {n: g for n, g, _s in seed_new_permissions(db)}
    assert created["alerts.sound"] == 1
    db.expire_all()
    sound = {u.username: u.alarm_sound_enabled for u in db.query(User).all()}
    assert sound == {"ann": False, "bob": True, "cy": True}
    assert db.query(UserPermissionOverride).count() == 1
    assert seed_new_permissions(db) == []
    assert db.query(UserPermissionOverride).count() == 1
    db.close()
