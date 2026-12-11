# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Password history, password age and the reset-link lifetime (#1253).

The password policy stored all three; nothing enforced them.

Run with:
    cd server && pytest tests/test_password_lifecycle.py -v
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pyotp
import pytest
from fastapi import HTTPException
from jose import jwt

from core.config import settings
from models import PasswordHistory, PasswordPolicy, User
from services import password_lifecycle
from tests.test_login_mfa_wall import PASSWORD, _login_json, env  # noqa: F401 - shared fixture

A, B, C, D = "Alpha!pass0rd1", "Bravo!pass0rd2", "Charl!pass0rd3", "Delta!pass0rd4"


def _policy(env, **kw):
    env.db.add(PasswordPolicy(**kw))
    env.db.commit()


def _user(env, username="enrolled") -> User:
    env.db.expire_all()
    return env.db.query(User).filter(User.username == username).first()


def _set(env, password, user=None):
    user = user or _user(env)
    password_lifecycle.set_password(env.db, user, password)
    env.db.commit()


def _history(env, username="enrolled") -> int:
    uid = _user(env, username).id
    return env.db.query(PasswordHistory).filter(PasswordHistory.user_id == uid).count()


# ── history ─────────────────────────────────────────────────────────

def test_the_last_n_passwords_are_refused(env):
    _policy(env, history_count=3)
    _set(env, A)
    _set(env, B)           # current B; remembered A, PASSWORD
    for old in (B, A, PASSWORD):
        with pytest.raises(HTTPException) as exc:
            _set(env, old)
        assert exc.value.status_code == 400
    _set(env, C)           # current C; remembered B, A (PASSWORD drops out)
    assert _history(env) == 2
    _set(env, PASSWORD)    # three back now: allowed again


def test_one_refuses_only_the_current_password(env):
    _policy(env, history_count=1)
    with pytest.raises(HTTPException) as exc:
        _set(env, PASSWORD)
    assert "different from the current" in exc.value.detail
    _set(env, A)
    _set(env, PASSWORD)
    assert _history(env) == 0     # nothing to keep with 1


def test_zero_allows_any_password_again(env):
    _policy(env, history_count=0)
    _set(env, PASSWORD)
    _set(env, A)
    _set(env, PASSWORD)
    assert _history(env) == 0


def test_lowering_the_count_prunes_the_kept_hashes(env):
    _policy(env, history_count=5)
    for p in (A, B, C, D):
        _set(env, p)
    assert _history(env) == 4
    env.db.query(PasswordPolicy).update({"history_count": 2})
    env.db.commit()
    _set(env, A)           # allowed: only D (current) and C are remembered now
    assert _history(env) == 1


def test_a_recovery_reset_may_reuse(env):
    _policy(env, history_count=3)
    user = _user(env)
    password_lifecycle.set_password(env.db, user, PASSWORD, check_reuse=False)
    env.db.commit()


# ── expiry ──────────────────────────────────────────────────────────

def _age(env, days, username="enrolled"):
    user = _user(env, username)
    user.password_changed_at = datetime.now(UTC) - timedelta(days=days)
    env.db.commit()


def _code(env):
    return pyotp.TOTP(env.totp_secret).now()


def test_an_old_password_must_be_changed_before_signing_in(env):
    from routers import sso

    env.client.app.include_router(sso.router, prefix="/api/v1")
    _policy(env, expiration_days=30)
    _age(env, 31)
    resp = _login_json(env.client, "enrolled", PASSWORD, code=_code(env))
    assert resp.status_code == 403, resp.text
    detail = resp.json()["detail"]
    assert detail["error"] == "password_expired"
    # The token sets a new password through the ordinary reset route...
    resp = env.client.post("/api/v1/auth/reset", json={"token": detail["reset_token"], "password": A})
    assert resp.status_code == 200, resp.text
    # ...which starts the clock again, so sign-in works (with the next code:
    # a code already used is refused).
    nxt = pyotp.TOTP(env.totp_secret).at(datetime.now(UTC) + timedelta(seconds=30))
    resp = _login_json(env.client, "enrolled", A, code=nxt)
    assert resp.status_code == 200, resp.text


def test_the_expiry_reset_refuses_the_same_password(env):
    from routers import sso

    env.client.app.include_router(sso.router, prefix="/api/v1")
    _policy(env, expiration_days=30, history_count=1)
    _age(env, 31)
    token = _login_json(env.client, "enrolled", PASSWORD, code=_code(env)).json()["detail"]["reset_token"]
    resp = env.client.post("/api/v1/auth/reset", json={"token": token, "password": PASSWORD})
    assert resp.status_code == 400, resp.text


def test_expiry_is_checked_only_after_the_password_and_code(env):
    _policy(env, expiration_days=30)
    _age(env, 31)
    # A wrong password learns nothing about expiry.
    assert _login_json(env.client, "enrolled", "wrong-" + PASSWORD).status_code == 401
    # No code yet: asked for the code first, no reset token handed out.
    resp = _login_json(env.client, "enrolled", PASSWORD)
    assert resp.status_code == 401, resp.text
    assert "reset_token" not in resp.text


@pytest.mark.parametrize("days, age", [(0, 400), (None, 400), (30, 29)])
def test_no_expiry_when_off_or_recent(env, days, age):
    _policy(env, expiration_days=days)
    _age(env, age)
    assert _login_json(env.client, "enrolled", PASSWORD, code=_code(env)).status_code == 200


def test_an_unknown_change_time_and_single_sign_on_never_expire(env):
    _policy(env, expiration_days=1)
    user = _user(env)
    user.password_changed_at = None
    env.db.commit()
    assert not password_lifecycle.expired(env.db, _user(env))
    _age(env, 400)
    user = _user(env)
    user.auth_provider = "oidc"
    assert not password_lifecycle.expired(env.db, user)


def test_setting_a_password_starts_the_clock(env):
    _policy(env, expiration_days=30)
    _age(env, 31)
    assert password_lifecycle.expired(env.db, _user(env))
    _set(env, A)
    assert not password_lifecycle.expired(env.db, _user(env))


# ── reset-link lifetime ─────────────────────────────────────────────

def test_reset_links_last_as_long_as_the_policy_says(env):
    from routers.sso import reset_token_for

    assert password_lifecycle.reset_minutes(env.db) == password_lifecycle.DEFAULT_RESET_MINUTES
    _policy(env, reset_token_ttl_minutes=45)
    minutes = password_lifecycle.reset_minutes(env.db)
    assert minutes == 45
    claims = jwt.decode(reset_token_for(_user(env), minutes), settings.secret_key,
                        algorithms=[settings.algorithm], options={"verify_exp": False})
    assert claims["exp"] - claims["iat"] == 45 * 60
