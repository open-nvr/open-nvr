# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The site's two-step sign-in policy (services.mfa_policy).

- "required" (default) keeps today's behaviour: every local account enrols.
- "admins": only superusers must; "optional": nobody must.
- Changing it needs the admin's password and a current code, and is audited;
  the password-policy PUT never touches it.
- Where the policy allows, an account turns its own MFA off with password +
  code; every session ends and the answer carries a new one.
- An account without MFA confirms sensitive actions with its password (a
  short-lived ``pw:`` token), and needs the password to add an authenticator.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import types as _types
from pathlib import Path

import pyotp
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_mfa_policy_test.db")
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
from core.auth import get_password_hash  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import (  # noqa: E402
    AuditLog,
    PasswordPolicy,
    Permission,
    Role,
    User,
    UserRecoveryCode,
)
from routers import (  # noqa: E402
    auth as auth_router,
    mfa as mfa_router,
    password_policy as policy_router,
    users as users_router,
)
from services import mfa_policy, mfa_service  # noqa: E402
from utils.mfa_guard import require_mfa_code, require_reauth  # noqa: E402

PASSWORD = "Str0ng!passw0rd"


@pytest.fixture
def env(monkeypatch):
    for mod, name in ((core_auth, "auth_logger"), (auth_router, "auth_logger"),
                      (users_router, "main_logger"), (mfa_router, "main_logger")):
        monkeypatch.setattr(mod, name, _L(), raising=False)
    mfa_policy.clear_cache()

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(eng)
    session_factory = sessionmaker(bind=eng)

    app = FastAPI()
    for r in (auth_router.router, mfa_router.router, users_router.router, policy_router.router):
        app.include_router(r, prefix="/api/v1")

    def _get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _get_db
    db = session_factory()
    role = Role(name="admin", description="test role")
    db.add(role)
    db.flush()
    keys = {}

    def _user(username, *, superuser=False, enrolled=True, sso=False):
        u = User(username=username, email=f"{username}@example.com",
                 hashed_password=get_password_hash(PASSWORD), is_active=True,
                 is_superuser=superuser, password_set=True, mfa_enabled=enrolled,
                 role_id=role.id, auth_provider="oidc" if sso else None)
        if enrolled:
            keys[username] = pyotp.random_base32()
            u.mfa_secret = keys[username]
        db.add(u)
        db.commit()
        return u

    root = _user("root", superuser=True)
    alice = _user("alice")
    bob = _user("bob", enrolled=False)              # operator, never enrolled
    admin2 = _user("admin2", superuser=True, enrolled=False)
    try:
        yield _types.SimpleNamespace(client=TestClient(app), db=db, root=root, alice=alice,
                                     bob=bob, admin2=admin2, keys=keys, new_user=_user)
    finally:
        db.close()
        mfa_policy.clear_cache()


def _code(env, username):
    return pyotp.TOTP(env.keys[username]).now()


def _h(username, ver=0):
    return {"Authorization": f"Bearer {core_auth.create_access_token({'sub': username, 'ver': ver})}"}


def _row(env, username) -> User:
    env.db.expire_all()
    return env.db.query(User).filter_by(username=username).one()


def _set(env, value):
    mfa_policy.set_policy(env.db, value)


def _audits(env, action):
    env.db.expire_all()
    return env.db.query(AuditLog).filter_by(action=action).all()


# ── who must enrol ─────────────────────────────────────────────────────

def test_default_policy_is_required(env):
    assert mfa_policy.get_policy(env.db) == "required"


@pytest.mark.parametrize("policy,root,bob,admin2", [
    ("required", True, True, True),
    ("admins", True, False, True),
    # A superuser is the system administrator: it always must
    # (docs/design/single-superuser-plan.md, D4).
    ("optional", True, False, True),
])
def test_who_must_have_mfa(env, policy, root, bob, admin2):
    _set(env, policy)
    assert mfa_policy.mfa_required_for(env.db, _row(env, "root")) is root
    assert mfa_policy.mfa_required_for(env.db, _row(env, "bob")) is bob
    assert mfa_policy.mfa_required_for(env.db, _row(env, "admin2")) is admin2


def test_sso_accounts_are_outside_the_policy(env):
    carol = env.new_user("carol", enrolled=False, sso=True)
    for p in mfa_policy.POLICIES:
        _set(env, p)
        assert mfa_policy.mfa_required_for(env.db, carol) is False


def test_unenrolled_account_is_walled_only_while_required(env):
    # bob is an operator with no authenticator.
    r = env.client.get("/api/v1/auth/mfa/factors", headers=_h("bob"))
    assert r.status_code == 200          # enrolment routes stay open
    r = env.client.get("/api/v1/users/", headers=_h("bob"))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "mfa_enrollment_required"
    _set(env, "admins")
    r = env.client.get("/api/v1/users/", headers=_h("bob"))
    assert r.status_code != 403 or "mfa_enrollment_required" not in r.text
    # an unenrolled superuser is still walled under "admins"
    r = env.client.get("/api/v1/password-policy/mfa", headers=_h("admin2"))
    assert r.status_code == 403
    _set(env, "optional")
    # ... and under "optional" too: the system administrator always must (D4).
    r = env.client.get("/api/v1/password-policy/mfa", headers=_h("admin2"))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "mfa_enrollment_required"
    r = env.client.get("/api/v1/password-policy/mfa", headers=_h("root"))
    assert r.status_code == 200 and r.json()["policy"] == "optional"
    # bob and admin2 have no second factor; an SSO account is not counted
    env.new_user("carol", enrolled=False, sso=True)
    r = env.client.get("/api/v1/password-policy/mfa", headers=_h("root"))
    assert r.json()["accounts_without_mfa"] == 2


def test_me_reports_whether_mfa_is_required(env):
    me = env.client.get("/api/v1/auth/me", headers=_h("bob")).json()
    assert me["mfa_required"] is True and me["mfa_enabled"] is False
    _set(env, "optional")
    me = env.client.get("/api/v1/auth/me", headers=_h("bob")).json()
    assert me["mfa_required"] is False


def test_an_unknown_stored_value_reads_as_required(env):
    # The startup column backfill can leave the column empty; anything that
    # is not a known policy reads as the strictest one.
    row = env.db.query(PasswordPolicy).first() or PasswordPolicy()
    env.db.add(row)
    row.mfa_policy = "garbage"
    env.db.commit()
    mfa_policy.clear_cache()
    assert mfa_policy.get_policy(env.db) == "required"


# ── changing the policy ────────────────────────────────────────────────

def test_only_a_superuser_reads_or_changes_the_policy(env):
    assert env.client.get("/api/v1/password-policy/mfa", headers=_h("alice")).status_code == 403
    r = env.client.put("/api/v1/password-policy/mfa", headers=_h("alice"),
                       json={"policy": "optional", "current_password": PASSWORD})
    assert r.status_code == 403


def test_changing_the_policy_needs_password_and_code(env):
    url = "/api/v1/password-policy/mfa"
    r = env.client.put(url, headers=_h("root"), json={"policy": "optional"})
    assert r.status_code == 401
    r = env.client.put(url, headers={**_h("root"), "X-MFA-Code": _code(env, "root")},
                       json={"policy": "optional"})
    assert r.status_code == 401          # code without password
    r = env.client.put(url, headers={**_h("root"), "X-MFA-Code": _code(env, "root")},
                       json={"policy": "optional", "current_password": PASSWORD})
    assert r.status_code == 200, r.text
    assert env.client.get(url, headers=_h("root")).json()["policy"] == "optional"
    (entry,) = _audits(env, "mfa.policy_changed")
    details = entry.details if isinstance(entry.details, dict) else json.loads(entry.details)
    assert details == {"from": "required", "to": "optional"}


def test_a_superuser_without_mfa_is_walled_even_under_optional(env):
    """A superuser without a second factor used to change the policy with
    its password under "optional". The system administrator now always
    needs one (D4), so it enrols first; the password step-up for an
    administrator without MFA returns with full_access admins (plan S4)."""
    _set(env, "optional")
    url = "/api/v1/password-policy/mfa"
    r = env.client.put(url, headers=_h("admin2"),
                       json={"policy": "required", "current_password": PASSWORD})
    assert r.status_code == 403 and r.json()["detail"]["error"] == "mfa_enrollment_required"


def test_unknown_policy_is_refused(env):
    r = env.client.put("/api/v1/password-policy/mfa",
                       headers={**_h("root"), "X-MFA-Code": _code(env, "root")},
                       json={"policy": "never", "current_password": PASSWORD})
    assert r.status_code == 422


def test_the_password_policy_put_leaves_the_mfa_policy_alone(env):
    _set(env, "optional")
    current = env.client.get("/api/v1/password-policy/", headers=_h("root")).json()
    current.pop("id", None)
    for k in ("created_at", "updated_at"):
        current.pop(k, None)
    r = env.client.put("/api/v1/password-policy/", headers=_h("root"),
                       json={**current, "mfa_policy": "required"})
    assert r.status_code == 200, r.text
    mfa_policy.clear_cache()
    assert mfa_policy.get_policy(env.db) == "optional"


# ── adding an authenticator ────────────────────────────────────────────

def test_enrolment_screen_unchanged_while_required(env):
    r = env.client.post("/api/v1/auth/mfa/setup", headers=_h("bob"))
    assert r.status_code == 200
    r = env.client.post("/api/v1/auth/mfa/factors/totp", headers=_h("bob"), json={"label": "x"})
    assert r.status_code == 200


def test_first_authenticator_needs_the_password_when_mfa_is_optional(env):
    _set(env, "optional")
    r = env.client.post("/api/v1/auth/mfa/setup", headers=_h("bob"))
    assert r.status_code == 403          # the wall's route is not for this account
    r = env.client.post("/api/v1/auth/mfa/factors/totp", headers=_h("bob"), json={"label": "x"})
    assert r.status_code == 401
    r = env.client.post("/api/v1/auth/mfa/factors/totp", headers=_h("bob"),
                        json={"label": "x", "current_password": "wrong"})
    assert r.status_code == 401
    assert _row(env, "bob").failed_login_attempts == 1
    r = env.client.post("/api/v1/auth/mfa/factors/totp", headers=_h("bob"),
                        json={"label": "Phone", "current_password": PASSWORD})
    assert r.status_code == 200, r.text
    new = r.json()
    r = env.client.post(f"/api/v1/auth/mfa/factors/{new['factor_id']}/confirm", headers=_h("bob"),
                        json={"code": pyotp.TOTP(new["secret"]).now()})
    assert r.status_code == 200 and r.json()["recovery_codes"]
    assert _row(env, "bob").mfa_enabled is True


# ── turning your own MFA off ───────────────────────────────────────────

def test_cannot_turn_off_while_required(env):
    r = env.client.request("DELETE", "/api/v1/auth/mfa",
                           headers={**_h("alice"), "X-MFA-Code": _code(env, "alice")},
                           json={"current_password": PASSWORD})
    assert r.status_code == 403
    _set(env, "admins")
    r = env.client.request("DELETE", "/api/v1/auth/mfa",
                           headers={**_h("root"), "X-MFA-Code": _code(env, "root")},
                           json={"current_password": PASSWORD})
    assert r.status_code == 403          # admins still must
    assert _row(env, "root").mfa_enabled is True


def test_turning_off_needs_password_and_code(env):
    _set(env, "optional")
    url = "/api/v1/auth/mfa"
    r = env.client.request("DELETE", url, headers=_h("alice"), json={"current_password": PASSWORD})
    assert r.status_code == 401
    r = env.client.request("DELETE", url, headers={**_h("alice"), "X-MFA-Code": _code(env, "alice")},
                           json={})
    assert r.status_code == 401
    assert _row(env, "alice").mfa_enabled is True


def test_turning_off_removes_everything_and_reissues_the_session(env):
    _set(env, "optional")
    mfa_service.generate_recovery_codes(env.db, _row(env, "alice"))
    old = _h("alice")
    r = env.client.request("DELETE", "/api/v1/auth/mfa",
                           headers={**old, "X-MFA-Code": _code(env, "alice")},
                           json={"current_password": PASSWORD})
    assert r.status_code == 200, r.text
    body = r.json()
    alice = _row(env, "alice")
    assert alice.mfa_enabled is False
    assert not mfa_service.has_active_factor(env.db, alice)
    assert env.db.query(UserRecoveryCode).filter_by(user_id=alice.id).count() == 0
    assert env.client.get("/api/v1/auth/me", headers=old).status_code == 401
    me = env.client.get("/api/v1/auth/me",
                        headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200 and me.json()["mfa_enabled"] is False
    assert _audits(env, "mfa.self_disabled")
    # Signing in now needs no code.
    r = env.client.post("/api/v1/auth/login-json",
                        json={"username": "alice", "password": PASSWORD})
    assert r.status_code == 200, r.text


def test_a_recovery_code_stands_in_for_the_code(env):
    _set(env, "optional")
    code = mfa_service.generate_recovery_codes(env.db, _row(env, "alice"))[0]
    r = env.client.request("DELETE", "/api/v1/auth/mfa",
                           headers={**_h("alice"), "X-MFA-Code": code},
                           json={"current_password": PASSWORD})
    assert r.status_code == 200, r.text


def test_sso_accounts_cannot_use_it(env):
    _set(env, "optional")
    env.new_user("carol", sso=True)
    r = env.client.request("DELETE", "/api/v1/auth/mfa",
                           headers={**_h("carol"), "X-MFA-Code": _code(env, "carol")},
                           json={"current_password": PASSWORD})
    assert r.status_code == 400


def test_the_old_disable_route_stays_gone(env):
    _set(env, "optional")
    assert env.client.post("/api/v1/auth/mfa/disable", headers=_h("alice")).status_code == 410


# ── confirming sensitive actions without MFA ───────────────────────────

def _step_up(env, username, password=PASSWORD, ver=0):
    return env.client.post("/api/v1/auth/mfa/step-up", headers=_h(username, ver),
                           json={"password": password})


def test_password_step_up_token(env):
    _set(env, "optional")
    r = _step_up(env, "bob", "wrong")
    assert r.status_code == 401 and _row(env, "bob").failed_login_attempts == 1
    r = _step_up(env, "bob")
    assert r.status_code == 200, r.text
    tok = "pw:" + r.json()["token"]
    assert r.json()["expires_in"] == 300
    bob = _row(env, "bob")
    assert bob.failed_login_attempts == 0
    require_mfa_code(bob, tok)
    require_mfa_code(bob, tok)           # reusable until it expires, like the SSO one
    with pytest.raises(HTTPException) as e:
        require_mfa_code(bob, None)
    assert e.value.status_code == 401 and "password" in e.value.detail
    with pytest.raises(HTTPException):
        require_mfa_code(_row(env, "admin2"), tok)       # another account's token
    with pytest.raises(HTTPException):
        require_reauth(bob, tok, need_password=True)     # never stands in for the password


def test_step_up_token_dies_with_the_sessions(env):
    _set(env, "optional")
    tok = "pw:" + _step_up(env, "bob").json()["token"]
    bob = _row(env, "bob")
    bob.token_version = 1
    env.db.commit()
    with pytest.raises(HTTPException):
        require_mfa_code(_row(env, "bob"), tok)


def test_step_up_refused_to_accounts_that_use_codes(env):
    _set(env, "optional")
    assert _step_up(env, "alice").status_code == 400     # has an authenticator
    _set(env, "admins")
    assert _step_up(env, "admin2").status_code == 400    # must enrol: confirms with a code


def test_accounts_with_mfa_still_need_their_code(env):
    _set(env, "optional")
    with pytest.raises(HTTPException) as e:
        require_mfa_code(_row(env, "alice"), None)
    assert e.value.status_code == 401
    require_mfa_code(_row(env, "alice"), _code(env, "alice"))


def _full_access_admin(env, username):
    """An administrator by role (full_access), not the system administrator,
    without a second factor."""
    role = Role(name="everything", description="test role")
    role.permissions.append(Permission(name="full_access", description="all"))
    env.db.add(role)
    env.db.flush()
    u = env.new_user(username, enrolled=False)
    u.role_id = role.id
    env.db.commit()
    return u


def test_sensitive_action_with_a_password_token_end_to_end(env):
    # The system administrator always has a second factor (D4); an
    # administrator by role need not, under the "optional" policy.
    _set(env, "optional")
    _full_access_admin(env, "fa")
    r = env.client.post(f"/api/v1/users/{env.alice.id}/mfa/reset", headers=_h("fa"))
    assert r.status_code == 401
    tok = _step_up(env, "fa").json()["token"]
    r = env.client.post(f"/api/v1/users/{env.alice.id}/mfa/reset",
                        headers={**_h("fa"), "X-MFA-Code": f"pw:{tok}"})
    assert r.status_code == 200, r.text
    # alice is not sent back to the enrolment screen
    assert core_auth.mfa_enrolment_pending(_row(env, "alice"), env.db) is False
    r = env.client.post("/api/v1/auth/login-json", json={"username": "alice", "password": PASSWORD})
    assert r.status_code == 200
