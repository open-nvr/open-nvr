# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signed-in sessions, so a logout ends one.

Every sign-in mints a session id (``sid``) that its access and refresh
tokens carry, and a refresh keeps it. Logging out records the sid in
``revoked_sessions``; the access-token check, ``/auth/refresh`` and the
open event sockets refuse it from then on. A row is kept only until the
session's refresh token would have expired anyway.

Ending every session of an account ("sign out everywhere", a password or
MFA reset) bumps ``users.token_version`` instead.
"""
from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session


def new_sid() -> str:
    return secrets.token_urlsafe(16)


#: Why a session ended, when it was not a plain sign-out: another sign-in
#: of the same account replaced it (services.single_session).
REPLACED = "replaced"

#: A session that has made no request for this long counts as gone (a
#: closed browser never signs out), so it no longer blocks a new sign-in.
ACTIVE_IDLE = timedelta(minutes=10)
#: How often a busy session's last-seen time is written.
_TOUCH_EVERY = timedelta(minutes=2)
_touched: dict[str, datetime] = {}


def revoked_reason(db: Session, sid: str | None) -> str | None:
    """Why this session ended (``signed_out`` or :data:`REPLACED`), or None
    while it is live. Tokens from before sessions existed carry no sid and
    can only be ended with the account's token_version."""
    if not sid:
        return None
    from models import RevokedSession

    row = db.get(RevokedSession, sid)
    if row is None:
        return None
    return getattr(row, "reason", None) or "signed_out"


def is_revoked(db: Session, sid: str | None) -> bool:
    """Whether this session was ended."""
    return revoked_reason(db, sid) is not None


def revoke(db: Session, sid: str, user_id: int | None, reason: str | None = None) -> None:
    """End the session ``sid``: its tokens are refused from now on."""
    from core.config import settings
    from models import RevokedSession

    now = datetime.now(UTC)
    db.query(RevokedSession).filter(RevokedSession.expires_at < now).delete(
        synchronize_session=False)
    if db.get(RevokedSession, sid) is None:
        db.add(RevokedSession(
            sid=sid, user_id=user_id, reason=reason,
            expires_at=now + timedelta(days=int(settings.refresh_token_expire_days) + 1)))
    db.commit()
    _touched.pop(sid, None)


# ── the sessions an account has open (single sign-in, RBAC follow-up) ──

def _client(request) -> tuple[str | None, str | None]:
    if request is None:
        return None, None
    try:
        from core.client_ip import get_client_ip

        ip = get_client_ip(request)
    except Exception:  # the address is a courtesy, never a failure
        ip = request.client.host if getattr(request, "client", None) else None
    return ip, (request.headers.get("user-agent") or "")[:300] or None


def register(db: Session, user, sid: str, request=None, method: str = "password") -> None:
    """Record a new sign-in, so the account's open sessions can be listed
    (and, under the single sign-in policy, ended or asked about)."""
    from core.config import settings
    from models import UserSession

    now = datetime.now(UTC)
    db.query(UserSession).filter(
        UserSession.last_seen_at < now - timedelta(days=int(settings.refresh_token_expire_days) + 1)
    ).delete(synchronize_session=False)
    ip, agent = _client(request)
    db.add(UserSession(sid=sid, user_id=user.id, token_version=int(user.token_version or 0),
                       method=method[:20], ip=ip, user_agent=agent, created_at=now,
                       last_seen_at=now))
    db.commit()
    _touched[sid] = now


def touch(db: Session, sid: str | None, user=None) -> None:
    """Note that the session is in use (written at most every couple of
    minutes; a failure is ignored). A session from before sessions were
    recorded is recorded now, when ``user`` is given."""
    if not sid:
        return
    now = datetime.now(UTC)
    last = _touched.get(sid)
    if last is not None and now - last < _TOUCH_EVERY:
        return
    _touched[sid] = now
    try:
        from models import UserSession

        n = db.query(UserSession).filter(UserSession.sid == sid).update(
            {UserSession.last_seen_at: now}, synchronize_session=False)
        if not n and user is not None:
            db.add(UserSession(sid=sid, user_id=user.id,
                               token_version=int(user.token_version or 0), method="earlier",
                               created_at=now, last_seen_at=now))
        db.commit()
    except Exception:  # bookkeeping must never fail a request
        db.rollback()


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def open_sessions(db: Session, user, *, except_sid: str | None = None) -> list:
    """The account's sessions that are still live: not signed out, not
    ended by a password or MFA reset, and used within ACTIVE_IDLE."""
    from models import RevokedSession, UserSession

    since = datetime.now(UTC) - ACTIVE_IDLE
    rows = (db.query(UserSession)
            .outerjoin(RevokedSession, RevokedSession.sid == UserSession.sid)
            .filter(UserSession.user_id == user.id, RevokedSession.sid.is_(None),
                    UserSession.token_version == int(user.token_version or 0),
                    UserSession.last_seen_at >= since)
            .order_by(UserSession.last_seen_at.desc()).all())
    return [r for r in rows if r.sid != except_sid]


def describe(row) -> dict:
    """What a person sees about one of their sessions."""
    def iso(v):
        v = _utc(v)
        return v.isoformat() if v else None

    return {"device": device_label(row.user_agent), "ip": row.ip, "method": row.method,
            "started_at": iso(row.created_at), "last_seen_at": iso(row.last_seen_at)}


def device_label(agent: str | None) -> str:
    """A short "Browser on System" from a User-Agent; "Unknown device" when
    it says nothing useful."""
    a = agent or ""
    browser = next((name for key, name in (
        ("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"),
        ("Safari/", "Safari"), ("python-requests", "Script"), ("curl/", "curl"),
    ) if key in a), None)
    system = next((name for key, name in (
        ("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"),
        ("Mac OS X", "macOS"), ("Linux", "Linux"),
    ) if key in a), None)
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or "Unknown device"
