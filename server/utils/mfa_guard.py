# Copyright (c) 2026 OpenNVR
# This file is part of OpenNVR.
#
# OpenNVR is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# OpenNVR is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.

"""Shared TOTP re-verification guard for destructive endpoints.

Sensitive actions (user delete/activate, camera hard delete) require the
caller to present a *current* TOTP code from one of their authenticators in
the X-MFA-Code header on top of a valid session — proof of presence, not just
a live token. Changes to the account's own second factors also ask for the
account password (``require_reauth``). A single sign-on account, which has
no authenticator here, sends ``sso:<token>`` instead: proof that it signed
in at its identity provider again a few minutes ago (services.oidc).

A local account the site lets go without a second factor
(services.mfa_policy), and that has none, confirms with its password:
directly where the password is asked for anyway, elsewhere by exchanging it
for a short-lived token sent as ``pw:<token>`` (``issue_password_step_up``),
so the password never travels in a header.

A wrong code or password counts toward the account lockout exactly like a
wrong one at sign-in, and a locked account is refused here too: otherwise a
live session could guess the six digits without limit.
"""

from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from jose import JWTError, jwt
from sqlalchemy.orm import object_session

from core.auth import build_account_locked_detail, get_lockout_policy, lockout_reached, verify_password
from core.config import settings
from models import User
from services import mfa_policy, mfa_service

PASSWORD_STEP_UP_PREFIX = "pw:"
PASSWORD_STEP_UP_TTL_SECONDS = 300


def _locked_until(user: User) -> datetime | None:
    """The lock's end while it is still in force, else None."""
    until = user.locked_until
    if until is None:
        return None
    if until.tzinfo is None:          # a backend that drops the zone (SQLite)
        until = until.replace(tzinfo=UTC)
    return until if until > datetime.now(UTC) else None


def _session_of(user: User):
    try:
        return object_session(user)
    except Exception:   # not a mapped User (an API-token principal)
        return None


def _refuse_if_locked(user: User) -> None:
    if until := _locked_until(user):
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail=build_account_locked_detail(until),
        )


def _count_failure(db, user: User) -> None:
    max_attempts, lockout_mins = get_lockout_policy(db)
    user.failed_login_attempts = int(user.failed_login_attempts or 0) + 1
    if lockout_reached(user.failed_login_attempts, max_attempts):
        user.locked_until = datetime.now(UTC) + timedelta(minutes=lockout_mins)
        user.failed_login_attempts = 0
    db.commit()
    _refuse_if_locked(user)


def _clear_failures(db, user: User) -> None:
    if user.failed_login_attempts or user.locked_until:
        user.failed_login_attempts = 0
        user.locked_until = None
    db.commit()


def _sso_step_up(db, user: User, mfa_code: str | None) -> bool:
    """A single sign-on account confirms by signing in at its provider again
    (services.oidc), which yields a step-up token sent as ``sso:<token>``.
    True when one is valid. Without one, an account that has no authenticator
    of its own is told to confirm that way (it can never enter a code).

    A bad token does not count toward the lockout: it is signed, so there is
    nothing to guess, and an expired one is not an attack."""
    from services import oidc

    code = (mfa_code or "").strip()
    if code.startswith(oidc.STEP_UP_PREFIX):
        _refuse_if_locked(user)
        if oidc.verify_step_up_token(user, code[len(oidc.STEP_UP_PREFIX):]):
            _clear_failures(db, user)
            return True
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your single sign-on confirmation has expired. Confirm with single sign-on again.",
        )
    if not mfa_service.has_active_factor(db, user):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Confirm with single sign-on before performing this action.",
        )
    return False


def password_only(db, user: User) -> bool:
    """A local account with no working authenticator that the site's policy
    lets go without one: it confirms sensitive actions with its password."""
    return (db is not None
            and not mfa_service.is_sso_account(user)
            and not mfa_service.has_active_factor(db, user)
            and not mfa_policy.mfa_required_for(db, user))


def _check_password(db, user: User, password: str | None) -> None:
    """The account password, counted toward the lockout like a sign-in."""
    _refuse_if_locked(user)
    if not password:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Your password is required.")
    if verify_password(password, user.hashed_password):
        _clear_failures(db, user)
        return
    _count_failure(db, user)
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong password.")


def issue_password_step_up(db, user: User, password: str | None) -> str:
    """Exchange the password of a password-only account for a step-up token
    (sent as ``pw:<token>`` in X-MFA-Code for the next few minutes). Bound to
    the account and its token version, and of its own type, so it is never a
    session token. Refused to an account that has, or must have, an
    authenticator: that account confirms with a code."""
    if not password_only(db, user):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Confirm with a code from your authenticator app.",
        )
    _check_password(db, user, password)
    now = datetime.now(UTC)
    return jwt.encode({"type": "pw_step_up", "sub": user.username, "uid": user.id,
                       "ver": int(user.token_version or 0), "iat": now,
                       "exp": now + timedelta(seconds=PASSWORD_STEP_UP_TTL_SECONDS)},
                      settings.secret_key, algorithm=settings.algorithm)


def _password_step_up_valid(user: User, token: str) -> bool:
    try:
        p = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
    except JWTError:
        return False
    return (p.get("type") == "pw_step_up"
            and p.get("uid") == user.id
            and p.get("sub") == user.username
            and p.get("ver") == int(user.token_version or 0))


def _password_only_reauth(db, user: User, mfa_code: str | None, password: str | None,
                          need_password: bool) -> None:
    if need_password:
        _check_password(db, user, password)
        return
    code = (mfa_code or "").strip()
    _refuse_if_locked(user)
    if code.startswith(PASSWORD_STEP_UP_PREFIX):
        # Signed: nothing to guess, so a bad one does not count toward the lockout.
        if _password_step_up_valid(user, code[len(PASSWORD_STEP_UP_PREFIX):]):
            return
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your password confirmation has expired. Confirm with your password again.",
        )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Confirm with your password before performing this action.",
    )


def require_mfa_code(current_user: User, mfa_code: str | None) -> None:
    """Verify the caller's current TOTP code for sensitive actions."""
    require_reauth(current_user, mfa_code)


def require_reauth(current_user: User, mfa_code: str | None, *,
                   password: str | None = None, need_password: bool = False,
                   allow_recovery: bool = False) -> None:
    """A current code from one of the caller's authenticators, and with
    ``need_password`` their account password as well. ``allow_recovery`` also
    takes (and uses up) a recovery code: only for the account's own
    two-factor settings, never for destructive actions."""
    db = _session_of(current_user)
    if db is not None and mfa_service.is_sso_account(current_user) and not need_password:
        if _sso_step_up(db, current_user, mfa_code):
            return
    if password_only(db, current_user):
        _password_only_reauth(db, current_user, mfa_code, password, need_password)
        return
    if db is None or not mfa_service.has_active_factor(db, current_user):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Set up MFA before performing this action.",
        )
    _refuse_if_locked(current_user)
    if not mfa_code or not mfa_code.strip() or (need_password and not password):
        # Nothing entered is a client that skipped the prompt, not a guess.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your password and a current MFA code are required."
            if need_password else "Invalid or missing MFA code.",
        )
    ok = (not need_password) or verify_password(password, current_user.hashed_password)
    # Password first: a wrong password must not use up a recovery code.
    ok = ok and mfa_service.verify_step_up(db, current_user, mfa_code.strip(),
                                           allow_recovery=allow_recovery)
    if ok:
        _clear_failures(db, current_user)
        return
    _count_failure(db, current_user)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Wrong password or MFA code." if need_password else "Invalid or missing MFA code.",
    )
