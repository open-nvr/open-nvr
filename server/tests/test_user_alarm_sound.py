# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""``alarm_sound_enabled`` on the users API.

An administrator can turn an account's alarm sounds off; the dashboard then
shows that account's alerts without playing a sound. Every account starts
with sound on, only a superuser can change it (``PUT /users/{id}``), and an
account cannot change it for itself through ``PUT /users/me``.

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
from models import Role, User  # noqa: E402
from routers import (  # noqa: E402
    auth as auth_router,
    users as users_router,
)
from schemas import UserResponse  # noqa: E402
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
    db.add(role)
    db.flush()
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
    db.add_all([root, plain, other])
    db.commit()
    client = TestClient(app)
    try:
        yield _types.SimpleNamespace(client=client, db=db, root=root, plain=plain,
                                     other=other, role=role)
    finally:
        db.close()


def _auth(username):
    return {"Authorization": f"Bearer {create_access_token({'sub': username})}"}


def _stored(env, username) -> bool:
    env.db.expire_all()
    return env.db.query(User).filter_by(username=username).one().alarm_sound_enabled


# ── default ────────────────────────────────────────────────────────────


def test_existing_accounts_default_to_sound_on(env):
    r = env.client.get("/api/v1/auth/me", headers=_auth("plain"))
    assert r.status_code == 200, r.text
    assert r.json()["alarm_sound_enabled"] is True
    r = env.client.get("/api/v1/users/me", headers=_auth("plain"))
    assert r.json()["alarm_sound_enabled"] is True


def test_new_account_defaults_to_sound_on(env):
    body = {"username": "fresh", "email": "fresh@example.com",
            "password": PASSWORD, "role_id": env.role.id}
    r = env.client.post("/api/v1/users/", json=body, headers=_auth("root"))
    assert r.status_code == 200, r.text
    assert r.json()["alarm_sound_enabled"] is True
    assert _stored(env, "fresh") is True


def test_null_column_reads_as_on(env):
    # The startup backfill adds the column nullable and without its default,
    # so existing rows may hold NULL there.
    row = UserResponse.model_validate(env.plain).model_dump()
    row["alarm_sound_enabled"] = None
    assert UserResponse.model_validate(row).alarm_sound_enabled is True


# ── administrator ──────────────────────────────────────────────────────


def test_admin_turns_a_users_sound_off_and_on(env):
    r = env.client.put(f"/api/v1/users/{env.plain.id}",
                       json={"alarm_sound_enabled": False}, headers=_auth("root"))
    assert r.status_code == 200, r.text
    assert r.json()["alarm_sound_enabled"] is False
    assert _stored(env, "plain") is False
    # The account itself sees the new value on its next load.
    me = env.client.get("/api/v1/auth/me", headers=_auth("plain")).json()
    assert me["alarm_sound_enabled"] is False
    # Listed for the Users page.
    listed = env.client.get("/api/v1/users/", headers=_auth("root")).json()["users"]
    assert {u["username"]: u["alarm_sound_enabled"] for u in listed}["plain"] is False

    r = env.client.put(f"/api/v1/users/{env.plain.id}",
                       json={"alarm_sound_enabled": True}, headers=_auth("root"))
    assert r.status_code == 200, r.text
    assert _stored(env, "plain") is True


def test_admin_can_change_own_setting_through_me(env):
    r = env.client.put("/api/v1/users/me", json={"alarm_sound_enabled": False},
                       headers=_auth("root"))
    assert r.status_code == 200, r.text
    assert _stored(env, "root") is False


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
    env.plain.alarm_sound_enabled = False
    env.db.commit()
    claims = jwt.decode(mint_user_context(env.db, row, env.plain, purpose="ui"),
                        row.api_key_hash, algorithms=["HS256"], audience=row.id)
    assert claims["alarm_sound"] is False
    claims = jwt.decode(mint_user_context(env.db, row, env.root, purpose="ui"),
                        row.api_key_hash, algorithms=["HS256"], audience=row.id)
    assert claims["alarm_sound"] is True
