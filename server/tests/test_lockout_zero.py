# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Maximum failed attempts = 0 turns lockout off (#1252).

It used to lock an account at the first wrong password, since any count is
``>= 0``. Password sign-in, the MFA code at sign-in and step-up codes all
count failures, so all three are covered.

Run with:
    cd server && pytest tests/test_lockout_zero.py -v
"""
from __future__ import annotations

import pyotp
import pytest
from fastapi import HTTPException

from core.auth import lockout_reached
from models import PasswordPolicy, User
from tests.test_login_mfa_wall import (  # noqa: F401 - shared fixture
    PASSWORD,
    _login_json,
    env,
)
from utils.mfa_guard import require_mfa_code


def _policy(env, max_attempts):
    env.db.add(PasswordPolicy(max_failed_attempts=max_attempts, lockout_minutes=15))
    env.db.commit()


def _user(env, username) -> User:
    env.db.expire_all()
    return env.db.query(User).filter(User.username == username).first()


def _wrong(code: str) -> str:
    return "000000" if code != "000000" else "111111"


def test_zero_never_reaches_the_limit():
    assert not lockout_reached(1, 0)
    assert not lockout_reached(50, 0)
    assert not lockout_reached(2, 3)
    assert lockout_reached(3, 3)
    assert lockout_reached(1, 1)


def test_wrong_passwords_never_lock_with_zero(env):
    _policy(env, 0)
    for _ in range(8):
        resp = _login_json(env.client, "enrolled", "wrong-" + PASSWORD)
        assert resp.status_code == 401, resp.text
        # No "attempts left" when there is no limit.
        assert "remaining_attempts" not in resp.text
    assert _user(env, "enrolled").locked_until is None
    resp = _login_json(env.client, "enrolled", PASSWORD, code=pyotp.TOTP(env.totp_secret).now())
    assert resp.status_code == 200, resp.text


def test_wrong_mfa_codes_at_sign_in_never_lock_with_zero(env):
    _policy(env, 0)
    bad = _wrong(pyotp.TOTP(env.totp_secret).now())
    for _ in range(6):
        resp = _login_json(env.client, "enrolled", PASSWORD, code=bad)
        assert resp.status_code == 401, resp.text
    assert _user(env, "enrolled").locked_until is None


def test_wrong_step_up_codes_never_lock_with_zero(env):
    _policy(env, 0)
    bad = _wrong(pyotp.TOTP(env.totp_secret).now())
    for _ in range(6):
        with pytest.raises(HTTPException) as exc:
            require_mfa_code(_user(env, "enrolled"), bad)
        assert exc.value.status_code == 401
    assert _user(env, "enrolled").locked_until is None


def test_one_still_locks_at_the_first_wrong_code(env):
    # Through a step-up code: the test database (SQLite) drops time zones,
    # which the sign-in route's own lock check trips over after a lock.
    _policy(env, 1)
    with pytest.raises(HTTPException) as exc:
        require_mfa_code(_user(env, "enrolled"), _wrong(pyotp.TOTP(env.totp_secret).now()))
    assert exc.value.status_code == 423
    assert _user(env, "enrolled").locked_until is not None
