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


def is_revoked(db: Session, sid: str | None) -> bool:
    """Whether this session was ended. Tokens from before sessions existed
    carry no sid and can only be ended with the account's token_version."""
    if not sid:
        return False
    from models import RevokedSession

    return db.get(RevokedSession, sid) is not None


def revoke(db: Session, sid: str, user_id: int | None) -> None:
    """End the session ``sid``: its tokens are refused from now on."""
    from core.config import settings
    from models import RevokedSession

    now = datetime.now(UTC)
    db.query(RevokedSession).filter(RevokedSession.expires_at < now).delete(
        synchronize_session=False)
    if db.get(RevokedSession, sid) is None:
        db.add(RevokedSession(
            sid=sid, user_id=user_id,
            expires_at=now + timedelta(days=int(settings.refresh_token_expire_days) + 1)))
    db.commit()
