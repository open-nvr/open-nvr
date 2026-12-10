# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Single sign-in: one open session per account, as a site policy.

Off by default. A superuser turns it on for everyone or for chosen roles
(a person is covered when their primary role or an extra role is chosen),
in one of two modes:

* ``newest_wins`` (the default once on): a new sign-in works, and every
  other open session of the account ends at once. Its next request is
  refused with "signed in somewhere else" (``revoked_sessions.reason``).
* ``ask``: a new sign-in is stopped, after the password and any second
  factor passed, while another session is open. The answer lists those
  sessions (device, address, when started and last used) and carries a
  short-lived, single-use takeover ticket; redeeming it signs the other
  sessions out and finishes this sign-in, without typing the password or
  code again (a code is single-use).

"Open" means used within ``sessions.ACTIVE_IDLE``: a browser closed
without signing out stops counting after that, so nobody is locked out.
API tokens are not sessions and are never affected.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from models import Role, SecuritySetting, User
from services import sessions

SETTING_KEY = "single_session"
MODES = ("off", "newest_wins", "ask")
TAKEOVER_TTL = timedelta(minutes=3)

_used_tickets: dict[str, float] = {}
_lock = threading.Lock()


class SessionConflictError(Exception):
    """``ask`` mode found other open sessions; the caller offers takeover."""

    def __init__(self, user: User, others: list, ticket: str):
        super().__init__("This account is signed in somewhere else.")
        self.user = user
        self.others = others
        self.ticket = ticket


class TakeoverRefusedError(Exception):
    pass


# ── the policy ────────────────────────────────────────────────────────

def policy(db: Session) -> dict:
    row = db.query(SecuritySetting).filter(SecuritySetting.key == SETTING_KEY).first()
    out = {"mode": "off", "role_ids": []}
    if row is not None:
        try:
            stored = json.loads(row.json_value) or {}
        except ValueError:
            stored = {}
        if stored.get("mode") in MODES:
            out["mode"] = stored["mode"]
        out["role_ids"] = sorted({int(r) for r in stored.get("role_ids") or []})
    return out


def set_policy(db: Session, mode: str, role_ids: list[int]) -> dict:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    wanted = sorted({int(r) for r in role_ids or []})
    found = {r for (r,) in db.query(Role.id).filter(Role.id.in_(wanted or [-1])).all()}
    missing = sorted(set(wanted) - found)
    if missing:
        raise ValueError(f"No such role: {', '.join(map(str, missing))}")
    value = json.dumps({"mode": mode, "role_ids": wanted})
    row = db.query(SecuritySetting).filter(SecuritySetting.key == SETTING_KEY).first()
    if row is None:
        db.add(SecuritySetting(key=SETTING_KEY, json_value=value))
    else:
        row.json_value = value
    db.commit()
    return policy(db)


def mode_for(db: Session, user: User) -> str:
    """The mode that applies to ``user``: ``off`` when the policy is off or
    names roles the person holds none of."""
    p = policy(db)
    if p["mode"] == "off":
        return "off"
    if p["role_ids"]:
        held = {getattr(user, "role_id", None),
                *(getattr(r, "id", None) for r in (getattr(user, "extra_roles", None) or []))}
        if not held & set(p["role_ids"]):
            return "off"
    return p["mode"]


# ── signing in ────────────────────────────────────────────────────────

def begin(db: Session, user: User, request=None, method: str = "password", *,
          end_others: bool = False) -> str:
    """Start a sign-in for ``user`` and return its new ``sid``.

    Applies the policy: ends the other open sessions (``newest_wins``, or a
    redeemed takeover), or raises SessionConflictError (``ask``)."""
    mode = mode_for(db, user)
    if mode != "off":
        others = sessions.open_sessions(db, user)
        if others and mode == "ask" and not end_others:
            _audit(db, request, user, "session.conflict",
                   {"method": method, "open": [sessions.describe(o) for o in others]})
            raise SessionConflictError(user, others, _ticket(user, method))
        if others:
            for o in others:
                sessions.revoke(db, o.sid, user.id, reason=sessions.REPLACED)
            _audit(db, request, user, "session.replaced",
                   {"method": method, "mode": mode, "ended": [sessions.describe(o) for o in others]})
    sid = sessions.new_sid()
    sessions.register(db, user, sid, request, method)
    return sid


def _audit(db: Session, request, user: User, action: str, details: dict) -> None:
    from services.audit_service import audit_request

    audit_request(db, request, action=action, user_id=user.id, entity_type="user",
                  entity_id=user.id, details={"username": user.username, **details})


# ── takeover tickets (``ask`` mode) ───────────────────────────────────

def _ticket(user: User, method: str) -> str:
    from jose import jwt

    from core.config import settings

    now = datetime.now(UTC)
    return jwt.encode({"type": "session_takeover", "sub": user.username,
                       "ver": int(user.token_version or 0), "method": method,
                       "jti": secrets.token_urlsafe(12),
                       "iat": int(now.timestamp()),
                       "exp": int((now + TAKEOVER_TTL).timestamp())},
                      settings.secret_key, algorithm=settings.algorithm)


def redeem(db: Session, ticket: str) -> tuple[User, str]:
    """The person and sign-in method a takeover ticket stands for; usable
    once, within TAKEOVER_TTL, and only while the password is unchanged."""
    from jose import JWTError, jwt

    from core.config import settings

    try:
        claims = jwt.decode(ticket, settings.secret_key, algorithms=[settings.algorithm])
    except JWTError as e:
        raise TakeoverRefusedError("This sign-in has expired; sign in again.") from e
    if claims.get("type") != "session_takeover" or not claims.get("jti"):
        raise TakeoverRefusedError("Not a sign-in ticket.")
    now = time.time()
    with _lock:
        for jti in [j for j, exp in _used_tickets.items() if exp < now]:
            _used_tickets.pop(jti, None)
        if claims["jti"] in _used_tickets:
            raise TakeoverRefusedError("This sign-in was already used; sign in again.")
        _used_tickets[claims["jti"]] = float(claims.get("exp") or now)
    user = db.query(User).filter(User.username == claims.get("sub"), User.is_active.is_(True)).first()
    if user is None or int(claims.get("ver") or 0) != int(user.token_version or 0):
        raise TakeoverRefusedError("This sign-in has expired; sign in again.")
    return user, str(claims.get("method") or "password")
