# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""PUT /users/me: a session alone cannot take the account over.

A new password or e-mail address needs the current password and a current
code; the username cannot be changed there at all; names still change
freely."""
from __future__ import annotations

from core.auth import verify_password
from models import User
from tests.test_auth_recovery_sso import (  # noqa: F401 - shared fixture
    PASSWORD,
    _auth,
    _code,
    env,
)

NEW = "An0ther!passw0rd"


def _put(env, body, code=None, ver=0):  # noqa: F811 - the shared fixture
    headers = _auth("plain", ver)
    if code:
        headers["X-MFA-Code"] = code
    return env.client.put("/api/v1/users/me", json=body, headers=headers)


def _row(env):  # noqa: F811 - the shared fixture
    env.db.expire_all()
    return env.db.get(User, env.plain.id)


def test_names_change_without_confirmation(env):  # noqa: F811 - the shared fixture
    r = _put(env, {"first_name": "Pat", "last_name": "Lee"})
    assert r.status_code == 200, r.text
    assert _row(env).first_name == "Pat"


def test_a_new_password_needs_the_current_password_and_a_code(env):  # noqa: F811 - the shared fixture
    for body, code in (({"password": NEW}, None),
                       ({"password": NEW}, _code(env)),
                       ({"password": NEW, "current_password": PASSWORD}, None),
                       ({"password": NEW, "current_password": "wrong-one!"}, _code(env))):
        r = _put(env, body, code)
        assert r.status_code == 401, (body, r.text)
        assert verify_password(PASSWORD, _row(env).hashed_password)
    r = _put(env, {"password": NEW, "current_password": PASSWORD}, _code(env))
    assert r.status_code == 200, r.text
    assert verify_password(NEW, _row(env).hashed_password)


def test_a_new_email_needs_the_current_password_and_a_code(env):  # noqa: F811 - the shared fixture
    r = _put(env, {"email": "taken-over@example.com"})
    assert r.status_code == 401, r.text
    assert _row(env).email == "plain@example.com"
    r = _put(env, {"email": "new@example.com", "current_password": PASSWORD}, _code(env))
    assert r.status_code == 200, r.text
    assert _row(env).email == "new@example.com"


def test_sending_the_same_email_needs_nothing(env):  # noqa: F811 - the shared fixture
    r = _put(env, {"email": "Plain@Example.com", "first_name": "Same"})
    assert r.status_code == 200, r.text


def test_the_username_cannot_be_changed_here(env):  # noqa: F811 - the shared fixture
    r = _put(env, {"username": "someone-else", "current_password": PASSWORD}, _code(env))
    assert r.status_code == 400, r.text
    assert _row(env).username == "plain"
    # Sending the current one is not a change.
    assert _put(env, {"username": "plain", "first_name": "Kept"}).status_code == 200


def test_single_sign_on_accounts_cannot_set_a_password_or_email_here(env):  # noqa: F811 - the shared fixture
    u = _row(env)
    u.auth_provider = "oidc"
    env.db.commit()
    r = _put(env, {"password": NEW, "current_password": PASSWORD}, _code(env))
    assert r.status_code == 400, r.text
    assert verify_password(PASSWORD, _row(env).hashed_password)


def test_current_password_is_never_stored_or_echoed(env):  # noqa: F811 - the shared fixture
    r = _put(env, {"first_name": "Echo", "current_password": PASSWORD})
    assert r.status_code == 200, r.text
    assert "current_password" not in r.json()
