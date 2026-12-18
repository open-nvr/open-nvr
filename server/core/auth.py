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

"""
Authentication and authorization utilities.
Handles JWT token creation, validation, and password hashing.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pyotp
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy.orm import Session

from core.config import settings
from core.database import get_db
from core.logging_config import auth_logger
from models import PasswordPolicy, User
from schemas import TokenData

# Password hashing context
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# JWT token bearer scheme
security = HTTPBearer()


def get_lockout_policy(db: Session) -> tuple[int, int]:
    """Return `(max_attempts, lockout_minutes)` with safe defaults.

    ``max_attempts`` 0 means no lockout (see ``lockout_reached``)."""
    policy = db.query(PasswordPolicy).first()
    if not policy:
        return 5, 3

    max_attempts = policy.max_failed_attempts if policy.max_failed_attempts is not None else 5
    lockout_mins = policy.lockout_minutes if policy.lockout_minutes is not None else 3
    return max_attempts, lockout_mins


def lockout_reached(failed_attempts: int, max_attempts: int) -> bool:
    """Whether ``failed_attempts`` wrong passwords or codes in a row lock the
    account. ``max_attempts`` 0 turns lockout off: it used to lock at the
    first failure, since any count is ``>= 0`` (#1252)."""
    return max_attempts > 0 and failed_attempts >= max_attempts


def build_account_locked_detail(locked_until: datetime) -> dict:
    """Build a consistent account lock response body."""
    retry_after_seconds = max(0, int((locked_until - datetime.now(UTC)).total_seconds()))
    return {
        "error": "account_locked",
        "message": "Too many failed login attempts. Please try again later.",
        "retry_after_seconds": retry_after_seconds,
    }


def build_invalid_credentials_detail(
    message: str = "Incorrect username or password", remaining_attempts: int | None = None
) -> dict:
    """Build a consistent 401 invalid-credentials response body."""
    detail = {
        "error": "invalid_credentials",
        "message": message,
    }
    if remaining_attempts is not None:
        detail["remaining_attempts"] = max(0, remaining_attempts)
    return detail


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plain password against its hash."""
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    """Generate password hash from plain password."""
    return pwd_context.hash(password)


def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    """Create JWT access token with enhanced security claims (jti, iat, nbf)."""
    to_encode = data.copy()
    now = datetime.now(UTC)

    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.access_token_expire_minutes)

    to_encode.update({"exp": expire, "iat": now, "nbf": now, "jti": str(uuid.uuid4()), "type": "access"})

    encoded_jwt = jwt.encode(
        to_encode, settings.secret_key, algorithm=settings.algorithm
    )

    auth_logger.log_action(
        "auth.token_created",
        message=f"Access token created for user: {data.get('sub', 'unknown')}",
        extra_data={
            "username": data.get("sub"),
            "expires_in_minutes": settings.access_token_expire_minutes,
            "algorithm": settings.algorithm,
        },
    )

    return encoded_jwt


def create_refresh_token(data: dict) -> str:
    """Create a long-lived JWT refresh token used to obtain new access tokens."""
    to_encode = data.copy()
    now = datetime.now(UTC)
    expire = now + timedelta(days=settings.refresh_token_expire_days)
    to_encode.update({"exp": expire, "iat": now, "jti": str(uuid.uuid4()), "type": "refresh"})
    return jwt.encode(to_encode, settings.secret_key, algorithm=settings.algorithm)


def session_user(db, token_data: TokenData | None):
    """The active user a verified access token still stands for, or None:
    the account exists and is active, the token is from its current password
    generation (``token_version``) and its sign-in was not ended by a logout
    (services.sessions). For the routes that read a bearer token themselves
    rather than through get_current_user."""
    from services import sessions

    if token_data is None or not token_data.username:
        return None
    user = db.query(User).filter(User.username == token_data.username).first()
    if user is None or not user.is_active:
        return None
    if int(token_data.ver or 0) != int(user.token_version or 0):
        return None
    if sessions.is_revoked(db, token_data.sid):
        return None
    user.auth_session_id = token_data.sid
    return user


def verify_token(token: str) -> TokenData | None:
    """Verify and decode JWT token."""
    try:
        # Enforce algorithm validation to prevent "none" algorithm attacks
        # Only allow the specifically configured algorithm (e.g., HS256)
        payload = jwt.decode(
            token, settings.secret_key, algorithms=[settings.algorithm]
        )
        # Only ACCESS tokens may authenticate a request. Refresh tokens are
        # long-lived (30 days) and must be exchanged at /auth/refresh, never
        # presented as a bearer token — otherwise a leaked refresh token
        # becomes a 30-day API session. A missing/other type fails closed.
        token_type = payload.get("type")
        if token_type != "access":
            auth_logger.log_action(
                "auth.token_verify_failed",
                message="Token verification failed: non-access token presented",
                extra_data={"reason": "wrong_token_type", "token_type": token_type},
            )
            return None
        username: str = payload.get("sub")
        if username is None:
            auth_logger.log_action(
                "auth.token_verify_failed",
                message="Token verification failed: missing username in payload",
                extra_data={"reason": "missing_username"},
            )
            return None

        token_data = TokenData(username=username, ver=payload.get("ver"),
                               sid=payload.get("sid"))
        auth_logger.log_action(
            "auth.token_verify_success",
            message=f"Token verified successfully for user: {username}",
            extra_data={"username": username},
        )
        return token_data

    except JWTError as e:
        auth_logger.log_action(
            "auth.token_verify_failed",
            message=f"Token verification failed: {type(e).__name__}",
            extra_data={"error": str(e), "error_type": type(e).__name__},
        )
        return None


# What a password-only session of a local account that has not enrolled a
# second factor may reach: itself, and the enrolment calls (everything under
# /auth/mfa/). Matched against the route template FastAPI resolved, never the
# raw URL.
_ENROLMENT_ROUTES = frozenset({
    "/auth/me", "/auth/logout", "/users/me", "/users/me/permissions",
})
_ENROLMENT_PREFIX = "/auth/mfa/"


def mfa_enrolment_pending(user: User, db: Session | None = None) -> bool:
    """A local account the site's policy requires to have a second factor,
    and that has not enrolled one (services.mfa_policy). Single sign-on
    accounts are exempt: their identity provider owns MFA."""
    if user.mfa_enabled:
        return False
    from services.mfa_policy import mfa_required_for

    if db is None:
        from sqlalchemy.orm import object_session

        db = object_session(user)
    return mfa_required_for(db, user)


def _refuse_until_enrolled(request: Request, user: User, db: Session | None = None) -> None:
    """Server-side half of the MFA wall: until the account enrols, its session
    reaches only the routes above. The SPA routes such a session to the
    enrolment screen anyway; this stops the API being used around it. The
    check reads the database on every request, so a reset bites at once and
    no token can carry a stale "enrolled" claim."""
    if not mfa_enrolment_pending(user, db):
        return
    route = request.scope.get("route")
    path = getattr(route, "path", None) or request.url.path
    prefix = settings.api_prefix.rstrip("/")
    if path.startswith(prefix):
        path = path[len(prefix):]
    if path in _ENROLMENT_ROUTES and request.method in ("GET", "POST"):
        return
    if path.startswith(_ENROLMENT_PREFIX):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "error": "mfa_enrollment_required",
            "message": "Set up two-factor sign-in before using OpenNVR.",
        },
    )


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
) -> User:
    """Get the current principal: a user from a JWT, or, for an ``onvr_`` API
    token, a read-only TokenPrincipal acting for the token's owner (HA-101).

    A token principal is never a superuser, may only reach the routes in
    services.api_tokens.TOKEN_ROUTES, and is checked against its scopes, its
    owner's permissions and its camera allow-list before the route runs.
    """
    return principal_for_bearer(request, db, credentials.credentials)


def principal_for_bearer(request: Request, db: Session, token: str):
    """The one check of a bearer credential, for every route that reads the
    Authorization header itself as well as through :func:`get_current_user`:
    an API token goes through its route table and scopes; a JWT must name an
    existing, active user at the account's current token version, and that
    user must have enrolled MFA if the site requires it. Raises 401 (or 400
    for an inactive account, 403 for the MFA wall); never returns None."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    from services import api_tokens

    if api_tokens.looks_like_token(token):
        return api_tokens.authorize_request(request, db, token)
    token_data = verify_token(token)
    if token_data is None:
        auth_logger.log_action(
            "auth.user_auth_failed",
            message="User authentication failed: invalid token",
            extra_data={"reason": "invalid_token"},
        )
        raise credentials_exception

    user = db.query(User).filter(User.username == token_data.username).first()
    if user is None:
        auth_logger.log_action(
            "auth.user_auth_failed",
            message=f"User authentication failed: user not found - {token_data.username}",
            extra_data={"username": token_data.username, "reason": "user_not_found"},
        )
        raise credentials_exception

    if int(token_data.ver or 0) != int(user.token_version or 0):
        # The password was changed or reset after this token was issued. A
        # token from before versions existed counts as version 0, so the
        # first reset after an upgrade ends those sessions too.
        auth_logger.log_action(
            "auth.user_auth_failed",
            user_id=user.id,
            message=f"User authentication failed: stale token version - {user.username}",
            extra_data={"username": user.username, "reason": "token_version"},
        )
        raise credentials_exception
    from services import sessions

    ended = sessions.revoked_reason(db, token_data.sid)
    if ended:
        # Signed out: this sign-in's tokens end with it.
        auth_logger.log_action(
            "auth.user_auth_failed",
            user_id=user.id,
            message=f"User authentication failed: session ended - {user.username}",
            extra_data={"username": user.username, "reason": "session_revoked", "why": ended},
        )
        if ended == sessions.REPLACED:
            # Single sign-in: say why, so the login page can.
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Signed out: this account signed in somewhere else.",
                headers={"WWW-Authenticate": "Bearer", "X-Session-Ended": "replaced"},
            )
        raise credentials_exception
    # The session this request signed in with: logout ends it, and the
    # event sockets remember it (not a column).
    user.auth_session_id = token_data.sid
    sessions.touch(db, token_data.sid, user)
    if not user.is_active:
        auth_logger.log_action(
            "auth.user_auth_failed",
            user_id=user.id,
            message=f"User authentication failed: inactive user - {user.username}",
            extra_data={"username": user.username, "reason": "user_inactive"},
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Inactive user"
        )
    _refuse_until_enrolled(request, user, db)

    auth_logger.log_action(
        "auth.user_auth_success",
        user_id=user.id,
        message=f"User authenticated successfully: {user.username}",
        extra_data={"username": user.username, "user_id": user.id},
    )

    return user


def get_current_active_user(current_user: User = Depends(get_current_user)) -> User:
    """Get current active user."""
    if not current_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Inactive user"
        )
    return current_user


def get_current_admin(current_user: User = Depends(get_current_user)) -> User:
    """An administrator: the system administrator, or a person holding
    ``full_access`` (services.owner.is_admin). API tokens never pass."""
    from services.owner import is_admin

    if not is_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions"
        )
    return current_user


def get_current_owner(current_user: User = Depends(get_current_user)) -> User:
    """The system administrator only: the few settings an administrator
    could use to take that account over (the mail relay its password
    reset link travels through)."""
    from services.owner import is_owner

    if not is_owner(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Only the system administrator can do this."
        )
    return current_user


def authenticate_user(db: Session, username: str, password: str) -> tuple[User | None, dict | None]:
    """
    Authenticate user with username and password.
    Mitigates timing attacks by always performing password verification.
    Enforces account lockout policy.
    """
    user = db.query(User).filter(User.username == username).first()

    if not user:
        # TIMING ATTACK PREVENTION:
        # Always verify against a dummy hash so the response time is identical
        # to when a user exists. This prevents username enumeration.
        verify_password(password, settings.dummy_password_hash)
        return None, {
            "status_code": status.HTTP_401_UNAUTHORIZED,
            "reason": "invalid_credentials",
            "detail": build_invalid_credentials_detail(),
        }

    # Check for account lockout
    if user.locked_until:
        if user.locked_until > datetime.now(UTC):
            # Account is locked.
            # To prevent enumeration via timing analysis, we perform a dummy check
            verify_password(password, settings.dummy_password_hash)
            return None, {
                "status_code": status.HTTP_423_LOCKED,
                "reason": "account_locked",
                "detail": build_account_locked_detail(user.locked_until),
            }
        else:
            # Lock expired, reset
            user.locked_until = None
            user.failed_login_attempts = 0
            db.add(user)
            db.commit()

    if not verify_password(password, user.hashed_password):
        # Handle failed attempt
        user.failed_login_attempts += 1

        max_attempts, lockout_mins = get_lockout_policy(db)

        if lockout_reached(user.failed_login_attempts, max_attempts):
            user.locked_until = datetime.now(UTC) + timedelta(minutes=lockout_mins)
            user.failed_login_attempts = 0
            auth_logger.log_action(
                "auth.account_locked",
                user_id=user.id,
                message=f"Account locked after failed login attempts: {user.username}",
                extra_data={
                    "username": user.username,
                    "lockout_minutes": lockout_mins,
                    "max_attempts": max_attempts,
                },
            )

        db.add(user)
        db.commit()

        if user.locked_until and user.locked_until > datetime.now(UTC):
            return None, {
                "status_code": status.HTTP_423_LOCKED,
                "reason": "account_locked",
                "detail": build_account_locked_detail(user.locked_until),
            }

        # No count to show when lockout is off.
        remaining_attempts = (max(0, max_attempts - user.failed_login_attempts)
                              if max_attempts > 0 else None)
        return None, {
            "status_code": status.HTTP_401_UNAUTHORIZED,
            "reason": "invalid_credentials",
            "detail": build_invalid_credentials_detail(
                remaining_attempts=remaining_attempts
            ),
        }

    # Authentication successful (Password Verified)
    # Note: We do NOT reset failed_login_attempts here immediately if MFA is enabled.
    # The caller (router) is responsible for resetting the counter upon full successful login.

    return user, None


# MFA helpers


def generate_mfa_secret() -> str:
    """Generate a base32 secret for TOTP."""
    return pyotp.random_base32()


def get_mfa_provisioning_uri(
    username: str, secret: str, issuer: str = "OpenNVR Surveillance"
) -> str:
    """Build otpauth provisioning URI for QR code apps (Google Authenticator, etc.)."""
    totp = pyotp.TOTP(secret)
    return totp.provisioning_uri(name=username, issuer_name=issuer)


def verify_totp_code(secret: str, code: str) -> bool:
    """Verify a TOTP code against a secret."""
    totp = pyotp.TOTP(secret)
    return totp.verify(code, valid_window=1)
