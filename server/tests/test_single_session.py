# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Single sign-in: one open session per account, as a site policy.

Off by default. ``newest_wins`` ends the other sessions at sign-in (they
are refused with "signed in somewhere else"); ``ask`` stops the new
sign-in, after the password, with the other sessions listed and a
single-use takeover ticket. Idle (closed-browser) and signed-out sessions
do not count; role scoping limits who it covers.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.test_mfa_admin_reset import (
    PASSWORD,
    _bearer,
    env as _env,  # noqa: F401 - shared fixture
)


@pytest.fixture
def env(_env, monkeypatch):  # noqa: F811
    from sqlalchemy.orm import sessionmaker

    from services import audit_service

    # audit_request writes through its own session: point it at the test DB.
    monkeypatch.setattr(audit_service, "_audit_session",
                        sessionmaker(bind=_env.db.get_bind()))
    _env.new_user("bob", enrolled=False)
    _env.db.commit()
    return _env


def _sign_in(env, user="bob", agent="Mozilla/5.0 (Windows NT 10.0) Chrome/120.0 Safari/537.36"):
    return env.client.post("/api/v1/auth/login-json",
                           json={"username": user, "password": PASSWORD},
                           headers={"User-Agent": agent})


def _policy(env, mode, role_ids=()):
    from services import single_session

    single_session.set_policy(env.db, mode, list(role_ids))


def _me(env, tokens):
    return env.client.get("/api/v1/users/me", headers=_bearer(tokens))


def _audits(env):
    from models import AuditLog

    env.db.expire_all()
    return [a.action for a in env.db.query(AuditLog).all()]


def test_off_by_default_both_sign_ins_work(env):
    one, two = _sign_in(env).json(), _sign_in(env).json()
    assert _me(env, one).status_code == 200
    assert _me(env, two).status_code == 200


def test_newest_wins_ends_the_other_session_and_says_why(env):
    _policy(env, "newest_wins")
    one = _sign_in(env).json()
    assert _me(env, one).status_code == 200
    two = _sign_in(env)
    assert two.status_code == 200, two.text
    r = _me(env, one)
    assert r.status_code == 401
    assert r.headers.get("X-Session-Ended") == "replaced"
    ref = env.client.post("/api/v1/auth/refresh", json={"refresh_token": one["refresh_token"]})
    assert ref.status_code == 401 and ref.headers.get("X-Session-Ended") == "replaced"
    assert _me(env, two.json()).status_code == 200
    assert "session.replaced" in _audits(env)


def test_ask_stops_the_second_sign_in_and_takeover_finishes_it(env):
    _policy(env, "ask")
    one = _sign_in(env).json()
    r = _sign_in(env, agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Safari/604.1")
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["error"] == "session_conflict"
    assert detail["sessions"][0]["device"] == "Chrome on Windows"
    assert detail["sessions"][0]["started_at"] and detail["sessions"][0]["last_seen_at"]
    # Nothing ended yet: the first browser carries on.
    assert _me(env, one).status_code == 200
    took = env.client.post("/api/v1/auth/session-takeover",
                           json={"takeover_token": detail["takeover_token"]})
    assert took.status_code == 200, took.text
    assert _me(env, took.json()).status_code == 200
    assert _me(env, one).status_code == 401
    # The ticket is single-use.
    again = env.client.post("/api/v1/auth/session-takeover",
                            json={"takeover_token": detail["takeover_token"]})
    assert again.status_code == 401
    assert {"session.conflict", "session.replaced"} <= set(_audits(env))


def test_a_wrong_password_never_reveals_the_other_sessions(env):
    _policy(env, "ask")
    _sign_in(env)
    r = env.client.post("/api/v1/auth/login-json", json={"username": "bob", "password": "nope"})
    assert r.status_code == 401
    assert "takeover_token" not in r.text


def test_idle_and_signed_out_sessions_do_not_block(env):
    from models import UserSession

    _policy(env, "ask")
    one = _sign_in(env).json()
    assert env.client.post("/api/v1/auth/logout", headers=_bearer(one)).status_code == 200
    two = _sign_in(env)
    assert two.status_code == 200, two.text          # the signed-out one does not count
    # A browser closed without signing out stops counting once idle.
    env.db.query(UserSession).update(
        {UserSession.last_seen_at: datetime.now(UTC) - timedelta(minutes=30)})
    env.db.commit()
    assert _sign_in(env).status_code == 200


def test_the_policy_covers_only_the_chosen_roles(env):
    from models import Role

    other = Role(name="guards")
    env.db.add(other)
    env.db.commit()
    _policy(env, "ask", [other.id])
    _sign_in(env)
    assert _sign_in(env).status_code == 200          # bob's role is not chosen
    _policy(env, "ask", [env.role.id])
    assert _sign_in(env).status_code == 409


def test_unknown_roles_and_modes_are_refused(env):
    from services import single_session

    with pytest.raises(ValueError):
        single_session.set_policy(env.db, "ask", [9999])
    with pytest.raises(ValueError):
        single_session.set_policy(env.db, "sometimes", [])
    assert single_session.policy(env.db) == {"mode": "off", "role_ids": []}


def test_device_labels():
    from services.sessions import device_label

    assert device_label("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) Firefox/120.0") == "Firefox on macOS"
    assert device_label("Mozilla/5.0 (Linux; Android 14) Chrome/120.0 Mobile") == "Chrome on Android"
    assert device_label(None) == "Unknown device"
