# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing out ends the session on the server (RBAC plan P5).

Every sign-in's access and refresh tokens share a session id (``sid``) that
a refresh keeps. POST /auth/logout records it (services.sessions), and the
access-token check, /auth/refresh and the open event sockets refuse it from
then on. ``everywhere`` ends every session of the account. A signed-in
user's event socket is re-checked like an API token's: a logout, reset,
deactivation or change of what they may see closes it.
"""
from __future__ import annotations

import pytest
from sqlalchemy.orm import sessionmaker

from tests.test_mfa_admin_reset import _bearer, env  # noqa: F401 - shared fixture
from tests.test_mfa_admin_reset import _session as _password_sign_in


def _session(env, username):
    """Another sign-in, minted the way /auth/login mints one (a second real
    sign-in in the same 30 s would replay the TOTP code, which is refused)."""
    from core.auth import create_access_token, create_refresh_token
    from models import User
    from routers.auth import _token_claims

    env.db.expire_all()
    claims = _token_claims(env.db.query(User).filter_by(username=username).one())
    return {"access_token": create_access_token(data=claims),
            "refresh_token": create_refresh_token(data=claims)}


def _events():
    import importlib

    return importlib.import_module("routers.events")


def _refresh(env, tokens):
    return env.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})


def _sid(token):
    from jose import jwt

    return jwt.get_unverified_claims(token)["sid"]


def test_a_sign_in_shares_one_session_across_its_tokens_and_refreshes(env):
    tokens = _password_sign_in(env, "alice")
    assert _sid(tokens["access_token"]) == _sid(tokens["refresh_token"])
    r = _refresh(env, tokens)
    assert r.status_code == 200, r.text
    assert _sid(r.json()["access_token"]) == _sid(tokens["access_token"])
    # A second sign-in is a second session.
    assert _sid(_session(env, "alice")["access_token"]) != _sid(tokens["access_token"])


def test_logout_ends_the_session_and_its_refresh_tokens(env):
    tokens = _session(env, "alice")
    refreshed = _refresh(env, tokens).json()
    other = _session(env, "alice")              # another browser

    r = env.client.post("/api/v1/auth/logout", headers=_bearer(tokens))
    assert r.status_code == 200, r.text

    for pair in (tokens, refreshed):
        assert env.client.get("/api/v1/users/me", headers=_bearer(pair)).status_code == 401
        assert _refresh(env, pair).status_code == 401
    # The other browser is a different session and carries on.
    assert env.client.get("/api/v1/users/me", headers=_bearer(other)).status_code == 200
    assert _refresh(env, other).status_code == 200


def test_logout_everywhere_ends_every_session(env):
    one, two = _session(env, "alice"), _session(env, "alice")
    r = env.client.post("/api/v1/auth/logout", json={"everywhere": True}, headers=_bearer(one))
    assert r.status_code == 200, r.text
    for pair in (one, two):
        assert env.client.get("/api/v1/users/me", headers=_bearer(pair)).status_code == 401
        assert _refresh(env, pair).status_code == 401
    # Signing in again works.
    assert env.client.get("/api/v1/users/me",
                          headers=_bearer(_session(env, "alice"))).status_code == 200


def test_routes_that_read_the_bearer_themselves_refuse_an_ended_session(env):
    from core.auth import session_user, verify_token

    tokens = _session(env, "alice")
    assert session_user(env.db, verify_token(tokens["access_token"])) is not None
    env.client.post("/api/v1/auth/logout", headers=_bearer(tokens))
    env.db.expire_all()
    assert session_user(env.db, verify_token(tokens["access_token"])) is None


def test_ended_sessions_are_pruned_once_expired(env):
    from datetime import UTC, datetime, timedelta

    from models import RevokedSession
    from services import sessions

    env.db.add(RevokedSession(sid="old", user_id=None,
                              expires_at=datetime.now(UTC) - timedelta(days=1)))
    env.db.commit()
    sessions.revoke(env.db, "new", None)
    assert {r.sid for r in env.db.query(RevokedSession).all()} == {"new"}
    assert sessions.is_revoked(env.db, "new") and not sessions.is_revoked(env.db, None)


# ── event sockets ─────────────────────────────────────────────────────


@pytest.fixture
def ws(env, monkeypatch):
    import core.database as cdb

    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=env.db.get_bind()))
    return env


def _recheck(env, tokens):
    ev = _events()

    sid = _sid(tokens["access_token"])
    user = env.db.query(ev.User).filter_by(username="alice").one()
    allowed = ev._ws_scope_for(user, env.db)
    from services.entity_descriptors import held_scopes
    from services.media_permissions import denied_event_types

    r = ev.UserRecheck(user.id, user.username, sid, int(user.token_version or 0),
                       allowed, denied_event_types(user), held_scopes(user))
    return r


def test_a_user_socket_stays_open_while_nothing_changes(ws):
    r = _recheck(ws, _session(ws, "alice"))
    assert r._check() is True


def test_logout_closes_the_users_sockets(ws):
    tokens = _session(ws, "alice")
    r = _recheck(ws, tokens)
    ws.client.post("/api/v1/auth/logout", headers=_bearer(tokens))
    assert r._check() is False


def test_deactivation_closes_the_users_sockets(ws):
    r = _recheck(ws, _session(ws, "alice"))
    ws.alice.is_active = False
    ws.db.commit()
    assert r._check() is False


def test_a_change_in_what_the_user_sees_closes_the_socket(ws):
    r = _recheck(ws, _session(ws, "alice"))
    r.opened_with = ({-1}, *r.opened_with[1:])   # opened seeing another camera set
    assert r._check() is False


def test_a_ticket_minted_before_logout_opens_nothing(ws):
    ev = _events()

    tokens = _session(ws, "alice")
    binding = ev.WsTicketBinding(client_ip=None, device_token=None,
                                 session_id=_sid(tokens["access_token"]),
                                 token_version=int(ws.alice.token_version or 0))
    ticket, _ = ev._mint_ws_ticket("alice", binding)
    ws.client.post("/api/v1/auth/logout", headers=_bearer(tokens))
    ws.db.expire_all()
    assert ev._authenticate_ws(ticket, ws.db, binding) is None
