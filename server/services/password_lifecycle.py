# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Password history, password age and the reset-link lifetime (#1253).

The password policy (``models.PasswordPolicy``) has long stored
``history_count``, ``expiration_days`` and ``reset_token_ttl_minutes``;
this module is what enforces them.

* Every place that sets an account's password calls ``set_password``. It
  refuses one of the last ``history_count`` passwords (the current one
  counts as the first), keeps the replaced hash in ``password_history``,
  and stamps ``users.password_changed_at``.
* ``expired`` says whether a password sign-in must change the password
  first. The sign-in routes check it only after the password and any MFA
  code have passed, so a stolen password alone cannot change it.
* ``reset_minutes`` is how long an e-mailed (or expiry) reset link lasts.

Single sign-on accounts never expire here: their password is a random
placeholder and their identity provider owns the real one.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from models import PasswordHistory, PasswordPolicy, User

#: Used when the policy has no row, or the value is unset.
DEFAULT_RESET_MINUTES = 15


def _policy(db: Session) -> PasswordPolicy | None:
    return db.query(PasswordPolicy).first()


def history_count(db: Session) -> int:
    """How many passwords back (the current one included) may not be reused;
    0 lets any be reused."""
    policy = _policy(db)
    return max(0, int(policy.history_count or 0)) if policy else 0


def reset_minutes(db: Session) -> int:
    policy = _policy(db)
    value = int(policy.reset_token_ttl_minutes or 0) if policy else 0
    return value if value > 0 else DEFAULT_RESET_MINUTES


def _earlier_hashes(db: Session, user: User, count: int) -> list[str]:
    """The current hash and the ``count - 1`` before it, newest first."""
    if count <= 0:
        return []
    hashes = [user.hashed_password] if user.hashed_password and user.password_set else []
    if user.id is not None and count > 1:
        rows = (db.query(PasswordHistory.hashed_password)
                .filter(PasswordHistory.user_id == user.id)
                .order_by(PasswordHistory.created_at.desc(), PasswordHistory.id.desc())
                .limit(count - 1).all())
        hashes += [h for (h,) in rows]
    return hashes[:count]


def reused(db: Session, user: User, password: str) -> bool:
    """Whether ``password`` is one of the account's last ``history_count``."""
    from core.auth import verify_password

    return any(verify_password(password, h) for h in _earlier_hashes(db, user, history_count(db)))


def set_password(db: Session, user: User, password: str, *, check_reuse: bool = True) -> None:
    """Give ``user`` this password: refuse a recent one (HTTP 400), keep the
    replaced hash, stamp the change time. The caller checks strength
    (``UserService._enforce_password_policy``) and commits; it also bumps
    ``token_version`` where sessions must end."""
    from core.auth import get_password_hash

    count = history_count(db)
    if check_reuse and count > 0 and reused(db, user, password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(f"This password was used recently. Choose one that is not among the last {count}."
                    if count > 1 else "Choose a password different from the current one."),
        )
    had = user.hashed_password if (user.id is not None and user.password_set) else None
    user.hashed_password = get_password_hash(password)
    user.password_changed_at = datetime.now(UTC)
    if had and count > 1:
        db.add(PasswordHistory(user_id=user.id, hashed_password=had))
        db.flush()
    if user.id is not None:
        _prune(db, user.id, max(0, count - 1))


def _prune(db: Session, user_id: int, keep: int) -> None:
    """Keep only the newest ``keep`` earlier passwords of the account."""
    rows = (db.query(PasswordHistory.id)
            .filter(PasswordHistory.user_id == user_id)
            .order_by(PasswordHistory.created_at.desc(), PasswordHistory.id.desc())
            .offset(keep).all())
    if rows:
        db.query(PasswordHistory).filter(PasswordHistory.id.in_([r for (r,) in rows])).delete(
            synchronize_session=False)


def expired(db: Session, user: User, now: datetime | None = None) -> bool:
    """Whether the account's password is older than the policy allows."""
    policy = _policy(db)
    days = int(policy.expiration_days or 0) if policy else 0
    if days <= 0 or getattr(user, "auth_provider", None) == "oidc":
        return False
    changed = user.password_changed_at
    if changed is None:
        return False
    if changed.tzinfo is None:  # SQLite (tests) drops the zone; stored as UTC
        changed = changed.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) - changed > timedelta(days=days)
