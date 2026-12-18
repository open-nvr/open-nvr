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
Authentication router for login and token management.
Handles user authentication and JWT token generation.
"""

import contextlib
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from jose import JWTError, jwt
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.auth import (
    authenticate_user,
    build_account_locked_detail,
    build_invalid_credentials_detail,
    create_access_token,
    create_refresh_token,
    get_lockout_policy,
    get_current_active_user,
    get_mfa_provisioning_uri,
    lockout_reached,
    mfa_enrolment_pending,
)
from core.config import settings
from core.database import get_db
from core.logging_config import auth_logger
from core.permission_rule import roles_of
from models import PasswordPolicy, User
from schemas import (
    FirstTimeSetupCheckResponse,
    FirstTimeSetupRequest,
    FirstTimeSetupResponse,
    FirstTimeSetupVerifyRequest,
    FirstTimeSetupVerifyResponse,
    MfaSetupResponse,
    MfaVerifyRequest,
    Token,
    UserCreate,
    UserLogin,
    UserRegister,
    UserResponse,
)
from services import mfa_service, password_lifecycle
from services.audit_service import write_audit_log
from services.first_time_setup_service import (
    close_enrolment as _close_enrolment,
    enrolment_failed as _enrolment_failed,
    enrolment_user_id as _enrolment_user_id,
    open_enrolment as _open_enrolment,
    restore as _restore_setup_token,
    verify_and_consume as _verify_setup_token,
)
from services.user_service import UserService

router = APIRouter(prefix="/auth", tags=["authentication"])


@router.post("/check-setup", response_model=FirstTimeSetupCheckResponse)
async def check_first_time_setup(db: Session = Depends(get_db)):
    """Check if first-time setup is required for admin user."""
    # Report the superuser actually waiting for setup rather than assuming it
    # is named DEFAULT_ADMIN_USERNAME: the setup page submits this name, and
    # a name with no pending account can never be activated (#632).
    pending = (
        db.query(User)
        .filter(User.is_superuser.is_(True), User.password_set.is_(False))
        .order_by(User.id)
        .first()
    )
    if pending:
        return FirstTimeSetupCheckResponse(
            setup_required=True, username=pending.username
        )

    # No users at all: startup seeding has not created the admin yet.
    if db.query(User.id).first() is None:
        return FirstTimeSetupCheckResponse(
            setup_required=True, username=settings.default_admin_username
        )

    return FirstTimeSetupCheckResponse(
        setup_required=False,
        registration_open=bool(settings.public_registration_enabled))


@router.post("/first-time-setup", response_model=FirstTimeSetupResponse)
async def first_time_setup(
    payload: FirstTimeSetupRequest,
    db: Session = Depends(get_db),
    request: Request = None,
):
    """Step 1 of first-time setup: claim the admin account.

    Sets the password and starts an authenticator enrolment; the response
    carries the secret to scan and a session for step 2
    (``/first-time-setup/verify``), where a code from the app confirms it.
    Until then the account signs in with the password alone and lands on
    the enrolment wall, which finishes the same pending enrolment.
    """
    # Gate on the one-time setup token (constant-time check + consume inside the
    # service). Done BEFORE the username lookup so this can't be used as a
    # user-existence oracle. See V-001.
    if not _verify_setup_token(payload.setup_token):
        try:
            auth_logger.log_action(
                "auth.first_time_setup_token_rejected",
                message="First-time setup attempted with missing or invalid token",
                extra_data={"username": payload.username},
                ip_address=request.client.host if request and request.client else None,
                user_agent=request.headers.get("user-agent") if request else None,
            )
        except Exception:
            pass
        # Match the post-success "wrong user" 4xx code surface so an attacker
        # cannot distinguish "no token armed" from "wrong token" from
        # "wrong username" — all three look the same.
        raise HTTPException(
            status_code=403,
            detail="First-time setup token missing or invalid.",
        )

    # The token is spent from here on. If anything below fails, put it back:
    # otherwise a wrong username or a rejected password leaves every retry
    # failing with "token missing or invalid" until a restart (issue #632).
    try:
        # Find user that needs setup
        # Only the superuser waiting for setup: any other account without
        # a password (an imported or SSO-made one) is not first-time setup's
        # to claim, and claiming it would not make a superuser anyway.
        user = (
            db.query(User)
            .filter(User.username == payload.username, User.password_set == False,  # noqa: E712
                    User.is_superuser.is_(True))
            .first()
        )

        if not user:
            raise HTTPException(
                status_code=400, detail="User not found or setup already completed"
            )

        # Enforce password policy
        UserService._enforce_password_policy(
            db, user.username, user.email, payload.password
        )

        # Set password (a first one: nothing earlier to compare with)
        password_lifecycle.set_password(db, user, payload.password)
        user.password_set = True

        # The authenticator stays pending until step 2 sees a code from it;
        # begin_totp commits the password with it.
        _factor, mfa_secret = mfa_service.begin_totp(db, user)
    except Exception:
        db.rollback()
        _restore_setup_token(payload.setup_token)
        raise

    setup_session = _open_enrolment(user.id)
    mfa_qr_uri = get_mfa_provisioning_uri(user.username, mfa_secret)

    auth_logger.log_action(
        "auth.first_time_setup_account_claimed",
        user_id=user.id,
        message=f"First-time setup: password set for user {user.username}; "
                "authenticator pending confirmation",
        extra_data={"username": user.username, "mfa_enabled": False},
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )

    return FirstTimeSetupResponse(
        message="Account created. Scan the QR code, then confirm it with a code from the app.",
        mfa_required=True,
        mfa_secret=mfa_secret,
        mfa_qr_uri=mfa_qr_uri,
        setup_session=setup_session,
    )


@router.post("/first-time-setup/verify", response_model=FirstTimeSetupVerifyResponse)
async def first_time_setup_verify(
    payload: FirstTimeSetupVerifyRequest,
    response: Response,
    db: Session = Depends(get_db),
    request: Request = None,
):
    """Step 2 of first-time setup: confirm the authenticator and finish.

    A code from the QR scanned in step 1 turns the pending enrolment into
    the account's authenticator and issues its recovery codes. The operator
    proved the password a moment ago and the authenticator now, so the
    response also signs them in; typing the same code again at the login
    page would be refused as a replay.
    """
    refused = HTTPException(
        status_code=403,
        detail="This setup session has ended. Sign in with your password to "
               "finish turning on two-step verification.",
    )
    user_id = _enrolment_user_id(payload.setup_session)
    if user_id is None:
        raise refused
    user = db.query(User).filter(User.id == user_id).first()
    if user is None or not user.password_set or not user.is_active:
        _close_enrolment()
        raise refused
    if mfa_service.has_active_factor(db, user):
        # Finished through the login enrolment wall meanwhile.
        _close_enrolment()
        raise HTTPException(
            status_code=409,
            detail="Two-step verification is already set up for this account. Sign in.",
        )

    if mfa_service.confirm_totp(db, user, payload.code) is None:
        ended = _enrolment_failed(payload.setup_session)
        try:
            auth_logger.log_action(
                "auth.first_time_setup_code_rejected",
                user_id=user.id,
                message=f"First-time setup: wrong authenticator code for {user.username}",
                extra_data={"username": user.username, "session_ended": ended},
                ip_address=request.client.host if request and request.client else None,
                user_agent=request.headers.get("user-agent") if request else None,
            )
        except Exception:
            pass
        if ended:
            raise HTTPException(
                status_code=403,
                detail="Too many wrong codes. Sign in with your password to "
                       "finish turning on two-step verification.",
            )
        raise HTTPException(
            status_code=400,
            detail="That code did not match. Wait for the app to show a new one and try again.",
        )

    codes = mfa_service.generate_recovery_codes(db, user)
    _close_enrolment()

    auth_logger.log_action(
        "auth.first_time_setup_complete",
        user_id=user.id,
        message=f"First-time setup completed for user: {user.username}",
        extra_data={"username": user.username, "mfa_enabled": True},
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )

    claims = _begin_session(db, user, request, "setup")
    access_token = create_access_token(
        data=claims,
        expires_delta=timedelta(minutes=settings.access_token_expire_minutes),
    )
    refresh_token = create_refresh_token(data=claims)
    try:
        write_audit_log(
            db,
            action="login",
            user_id=user.id,
            entity_type="user",
            entity_id=user.id,
            details={"username": user.username, "method": "first_time_setup", "mfa": True},
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception:
        pass
    device_token = _enroll_device(db, request, response, user.id)
    return FirstTimeSetupVerifyResponse(
        message="Two-step verification is on. Save your recovery codes.",
        recovery_codes=codes,
        access_token=access_token,
        refresh_token=refresh_token,
        device_token=device_token,
    )


@router.post("/register", response_model=UserResponse)
async def register_user(
    payload: UserRegister, db: Session = Depends(get_db), request: Request = None
):
    """Self-service registration (viewer role). Off unless the operator
    opted in with ``PUBLIC_REGISTRATION_ENABLED`` — accounts on an NVR
    are otherwise the administrator's to create (``POST /users``)."""
    if not settings.public_registration_enabled:
        raise HTTPException(
            status_code=403,
            detail="Self-service registration is disabled on this server; "
                   "ask an administrator for an account")
    from core.roles import VIEWER, by_key

    viewer = by_key(db, VIEWER)
    if not viewer:
        raise HTTPException(status_code=400, detail="Viewer role is not set up")
    user_create = UserCreate(
        username=payload.username,
        email=payload.email,
        password=payload.password,
        first_name=None,
        last_name=None,
        is_active=True,
        role_id=viewer.id,
    )
    user = UserService.create_user(db, user_create)
    try:
        write_audit_log(
            db,
            action="user.register",
            user_id=user.id,
            entity_type="user",
            entity_id=user.id,
            details={"username": user.username, "email": user.email},
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception:
        pass
    return user


def _enroll_device(db, request, response, user_id: int | None) -> str | None:
    """Device-firewall enrollment on successful login.

    The BROWSER is identified by a long-lived device token, not by the client IP
    (behind NAT every client shares one address, so an IP can neither
    distinguish nor re-identify a device). A browser presenting no/unknown token
    is issued a fresh one: the first on a fresh install is auto-approved, later
    ones are recorded pending for an admin to approve.

    Returns the NEW token when one was minted, so the caller can put it in the
    login response — the SPA's fetch client uses ``credentials: 'omit'``, so a
    cookie alone would be ignored by the browser and every device would look
    unenrolled. The cookie is set too, for non-SPA clients. Neither is ever
    cleared on logout: signing out must not cost an approval.

    Best-effort: enrollment failure must not fail the login.
    """
    if request is None:
        return None
    try:
        from core.client_ip import get_client_ip
        from services import device_firewall_service as _dfw

        _dev, issued = _dfw.register_authenticated_browser(
            db,
            _dfw.token_from_request(request),
            get_client_ip(request),
            request.headers.get("user-agent"),
            user_id,
        )
        if issued and response is not None:
            # Mark Secure only when the request really arrived over TLS: a plain
            # http:// dev server would silently drop a Secure cookie, leaving the
            # browser permanently unenrollable.
            proto = (
                request.headers.get("x-forwarded-proto") or request.url.scheme or ""
            ).split(",")[0].strip().lower()
            response.set_cookie(
                _dfw.DEVICE_COOKIE_NAME,
                issued,
                max_age=_dfw.DEVICE_COOKIE_MAX_AGE,
                httponly=True,  # unreadable by JS, so XSS cannot exfiltrate it
                secure=proto == "https",
                samesite="lax",
                path="/",
            )
        return issued
    except Exception:
        return None


def _refuse_if_local_login_off(db: Session, user: User | None) -> None:
    """When the site signs in through its identity provider only, a
    password login is refused — except for superusers, so a broken
    provider can never lock the operators out."""
    if user is None or user.is_superuser:
        return
    from services import oidc

    offer = oidc.login_offer(db)
    if offer["enabled"] and not offer["allow_local_login"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Password sign-in is off for this site; use '{offer['label']}'.",
        )


def _token_claims(user: User, sid: str | None = None) -> dict:
    """What every token carries: who, the password generation it was
    issued under (a reset bumps it and ends the old sessions), and the
    sign-in it belongs to (``sid``, which a logout ends; services.sessions).
    A sign-in passes no ``sid`` and gets a new one; a refresh keeps its own."""
    from services import sessions

    return {"sub": user.username, "ver": int(user.token_version or 0),
            "sid": sid or sessions.new_sid()}


def _begin_session(db: Session, user: User, request: Request | None, method: str) -> dict:
    """The claims for a new sign-in, after the single sign-in policy: other
    sessions may be ended, or (``ask``) the sign-in stops here with 409 and
    a takeover ticket (services.single_session). Call only once the person
    has fully proved who they are."""
    from services import sessions, single_session

    try:
        sid = single_session.begin(db, user, request, method)
    except single_session.SessionConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
            "error": "session_conflict",
            "message": "This account is signed in somewhere else. Sign out the other "
                       "session to continue here.",
            "sessions": [sessions.describe(o) for o in e.others],
            "takeover_token": e.ticket,
        }) from e
    return _token_claims(user, sid=sid)


def _mfa_login_required(db: Session, user: User) -> bool:
    """Whether this login must present a TOTP code.

    Accounts can carry mfa_enabled=True without a secret (rows created before
    the default changed, or a provisioned bootstrap admin). No valid code can
    exist for them, so demanding one locks the account forever. Normalize the
    flag to False so the client shows the MFA-setup wall after this password
    login; /auth/mfa/verify turns it back on once enrollment completes.
    """
    if user.mfa_enabled and not mfa_service.has_active_factor(db, user):
        user.mfa_enabled = False
        db.add(user)
        db.commit()
        auth_logger.log_action(
            "auth.mfa_enrollment_pending",
            user_id=user.id,
            message=(
                f"User {user.username} flagged for MFA without an enrolled "
                "secret; allowing password login, enrollment enforced on client"
            ),
            extra_data={"username": user.username},
        )
        return False
    return user.mfa_enabled


def _refuse_if_password_expired(db: Session, user: User) -> None:
    """The password is older than the policy allows (#1253): no session.
    Called once the password and any MFA code have passed, so the answer
    carries a short-lived reset token, and the sign-in page sends the person
    to choose a new password with it (the same page an e-mailed link opens)."""
    if not password_lifecycle.expired(db, user):
        return
    from routers.sso import reset_token_for

    auth_logger.log_action(
        "auth.password_expired",
        user_id=user.id,
        message=f"Password expired for user: {user.username}",
        extra_data={"username": user.username},
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "error": "password_expired",
            "message": "Your password has expired. Choose a new one to sign in.",
            "reset_token": reset_token_for(user, password_lifecycle.reset_minutes(db)),
        },
    )


@router.post("/login", response_model=Token)
async def login_for_access_token(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
    request: Request = None,
    response: Response = None,
):
    """Login endpoint to get access token (supports MFA if enabled)."""

    # Check if user needs first-time setup
    user_check = db.query(User).filter(User.username == form_data.username).first()
    _refuse_if_local_login_off(db, user_check)
    if user_check and not user_check.password_set:
        auth_logger.log_action(
            "auth.setup_required",
            message=f"Setup required for user: {form_data.username}",
            extra_data={"username": form_data.username, "reason": "password_not_set"},
            ip_address=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
        raise HTTPException(
            status_code=403,
            detail="First-time setup required. Please complete setup before logging in.",
            headers={"X-Setup-Required": "true"},
        )

    auth_logger.log_action(
        "auth.login_attempt",
        message=f"Login attempt for user: {form_data.username}",
        extra_data={
            "username": form_data.username,
            "method": "form",
            "mfa_required": False,
        },
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )

    user, auth_error = authenticate_user(db, form_data.username, form_data.password)
    if auth_error:
        failure_reason = auth_error.get("reason", "invalid_credentials")
        failure_status = int(auth_error.get("status_code", status.HTTP_401_UNAUTHORIZED))
        failure_detail = auth_error.get("detail", build_invalid_credentials_detail())

        if failure_reason == "account_locked":
            auth_logger.log_action(
                "auth.login_blocked_locked",
                message=f"Login blocked for user: {form_data.username} - account locked",
                extra_data={
                    "username": form_data.username,
                    "reason": "account_locked",
                    "method": "form",
                    "retry_after_seconds": failure_detail.get("retry_after_seconds", 0),
                },
                ip_address=request.client.host if request and request.client else None,
                user_agent=request.headers.get("user-agent") if request else None,
            )
        else:
            auth_logger.log_action(
                "auth.login_failed",
                message=f"Login failed for user: {form_data.username} - invalid credentials",
                extra_data={
                    "username": form_data.username,
                    "reason": "invalid_credentials",
                    "method": "form",
                    "remaining_attempts": failure_detail.get("remaining_attempts"),
                },
                ip_address=request.client.host if request and request.client else None,
                user_agent=request.headers.get("user-agent") if request else None,
            )

        raise HTTPException(
            status_code=failure_status,
            detail=failure_detail,
            headers={"WWW-Authenticate": "Bearer"}
            if failure_status == status.HTTP_401_UNAUTHORIZED
            else None,
        )

    if not user:
        auth_logger.log_action(
            "auth.login_failed",
            message=f"Login failed for user: {form_data.username} - invalid credentials",
            extra_data={
                "username": form_data.username,
                "reason": "invalid_credentials",
                "method": "form",
            },
            ip_address=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=build_invalid_credentials_detail(),
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        auth_logger.log_action(
            "auth.login_failed",
            user_id=user.id,
            message=f"Login failed for user: {form_data.username} - inactive user",
            extra_data={
                "username": form_data.username,
                "reason": "inactive_user",
                "method": "form",
            },
            ip_address=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "forbidden",
                "message": "Account is inactive.",
            },
        )

    if _mfa_login_required(db, user):
        auth_logger.log_action(
            "auth.login_mfa_required",
            user_id=user.id,
            message=f"MFA required for user: {form_data.username}",
            extra_data={
                "username": form_data.username,
                "method": "form",
                "mfa_enabled": True,
            },
            ip_address=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
        raise HTTPException(
            status_code=401, detail="MFA required. Use /auth/login-json with code"
        )

    # Reset failed attempts on successful login
    if user.failed_login_attempts > 0 or user.locked_until:
        user.failed_login_attempts = 0
        user.locked_until = None
        db.add(user)
        db.commit()

    _refuse_if_password_expired(db, user)

    access_token_expires = timedelta(minutes=settings.access_token_expire_minutes)
    claims = _begin_session(db, user, request, "password")
    access_token = create_access_token(data=claims, expires_delta=access_token_expires)
    refresh_token = create_refresh_token(data=claims)

    auth_logger.log_action(
        "auth.login_success",
        user_id=user.id,
        message=f"Login successful for user: {user.username}",
        extra_data={
            "username": user.username,
            "method": "form",
            "token_expires_minutes": settings.access_token_expire_minutes,
            "user_role": user.role.name if user.role else None,
            # Every role, not only the main one (#1334): together they are
            # what the user may do.
            "user_roles": sorted({r.name for r in roles_of(user)}),
        },
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )

    # Legacy audit log
    try:
        write_audit_log(
            db,
            action="login",
            user_id=user.id,
            entity_type="user",
            entity_id=user.id,
            details={"username": user.username, "method": "form"},
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        auth_logger.error(f"Failed to write audit log: {e}", exc_info=True)

    # Device firewall: enroll this BROWSER on successful login (issues the
    # device cookie when it has none). See _enroll_device.
    device_token = _enroll_device(db, request, response, user.id)
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "device_token": device_token,
    }


@router.post("/login-json", response_model=Token)
async def login_with_json(
    user_credentials: UserLogin,
    db: Session = Depends(get_db),
    request: Request = None,
    response: Response = None,
):
    """Alternative login endpoint using JSON body with optional TOTP code."""

    # Check if user needs first-time setup
    user_check = (
        db.query(User).filter(User.username == user_credentials.username).first()
    )
    _refuse_if_local_login_off(db, user_check)
    if user_check and not user_check.password_set:
        raise HTTPException(
            status_code=403,
            detail="First-time setup required. Please complete setup before logging in.",
            headers={"X-Setup-Required": "true"},
        )

    user, auth_error = authenticate_user(db, user_credentials.username, user_credentials.password)
    if auth_error:
        failure_status = int(auth_error.get("status_code", status.HTTP_401_UNAUTHORIZED))
        failure_detail = auth_error.get("detail", build_invalid_credentials_detail())
        raise HTTPException(
            status_code=failure_status,
            detail=failure_detail,
            headers={"WWW-Authenticate": "Bearer"}
            if failure_status == status.HTTP_401_UNAUTHORIZED
            else None,
        )

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=build_invalid_credentials_detail(),
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "forbidden",
                "message": "Account is inactive.",
            },
        )

    if _mfa_login_required(db, user):
        used = mfa_service.verify_login_code(db, user, user_credentials.code)
        if used == "recovery":
            try:
                write_audit_log(
                    db, action="mfa.recovery_code_used", user_id=user.id, entity_type="user",
                    entity_id=user.id,
                    details={"username": user.username,
                             "remaining": mfa_service.recovery_codes_remaining(db, user)},
                    ip=request.client.host if request and request.client else None,
                    user_agent=request.headers.get("user-agent") if request else None,
                )
            except Exception as e:
                auth_logger.error(f"Failed to write audit log: {e}", exc_info=True)
        if not used:
            # Handle MFA failure as a failed login attempt
            user.failed_login_attempts += 1

            max_attempts, lockout_mins = get_lockout_policy(db)

            if lockout_reached(user.failed_login_attempts, max_attempts):
                user.locked_until = datetime.now(UTC) + timedelta(minutes=lockout_mins)
                user.failed_login_attempts = 0

            db.add(user)
            db.commit()

            if user.locked_until and user.locked_until > datetime.now(UTC):
                auth_logger.log_action(
                    "auth.login_blocked_locked",
                    user_id=user.id,
                    message=f"MFA login blocked for user: {user.username} - account locked",
                    extra_data={
                        "username": user.username,
                        "reason": "account_locked",
                        "method": "json",
                        "retry_after_seconds": max(0, int((user.locked_until - datetime.now(UTC)).total_seconds())),
                    },
                    ip_address=request.client.host if request and request.client else None,
                    user_agent=request.headers.get("user-agent") if request else None,
                )
                raise HTTPException(
                    status_code=status.HTTP_423_LOCKED,
                    detail=build_account_locked_detail(user.locked_until),
                )

            # No count to show when lockout is off.
            remaining_attempts = (max(0, max_attempts - user.failed_login_attempts)
                                  if max_attempts > 0 else None)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=build_invalid_credentials_detail(
                    message="Invalid or missing MFA code",
                    remaining_attempts=remaining_attempts,
                ),
                headers={"WWW-Authenticate": "Bearer"},
            )

    # Reset failed attempts on successful login
    if user.failed_login_attempts > 0 or user.locked_until:
        user.failed_login_attempts = 0
        user.locked_until = None
        db.add(user)
        db.commit()

    _refuse_if_password_expired(db, user)

    access_token_expires = timedelta(minutes=settings.access_token_expire_minutes)
    claims = _begin_session(db, user, request, "password")
    access_token = create_access_token(data=claims, expires_delta=access_token_expires)
    refresh_token = create_refresh_token(data=claims)
    try:
        write_audit_log(
            db,
            action="login",
            user_id=user.id,
            entity_type="user",
            entity_id=user.id,
            details={
                "username": user.username,
                "method": "json",
                "mfa": bool(user_credentials.code),
            },
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception:
        pass
    # Device firewall: enroll this BROWSER on successful login (issues the
    # device cookie when it has none). See _enroll_device.
    device_token = _enroll_device(db, request, response, user.id)
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "device_token": device_token,
    }


@router.post("/mfa/setup", response_model=MfaSetupResponse)
async def mfa_setup(
    current_user: User = Depends(get_current_active_user), db: Session = Depends(get_db)
):
    """Generate and return provisioning URI + secret for TOTP; store secret disabled until verify.

    Only for an account that has not enrolled yet (the enrolment wall). On an
    enrolled account this would replace the authenticator and switch MFA off
    on the strength of a session alone, so it is refused.
    """
    if not mfa_service.has_active_factor(db, current_user) and not mfa_enrolment_pending(
            current_user, db):
        # The enrolment screen is for accounts the site requires MFA of. One
        # the site lets go without it adds an authenticator from Settings,
        # which asks for the password (routers/mfa.begin_totp).
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Add an authenticator under Settings > Two-factor sign-in.",
        )
    if mfa_service.has_active_factor(db, current_user):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Two-factor sign-in is already set up for this account. "
                   "Add another authenticator under Settings > Two-factor sign-in.",
        )
    # The same pending enrolment comes back until it expires, so reloading the
    # enrolment screen does not invalidate a QR code already scanned.
    _factor, secret = mfa_service.begin_totp(db, current_user)
    otpauth_url = get_mfa_provisioning_uri(
        current_user.username, secret, issuer="OpenNVR Surveillance"
    )
    return MfaSetupResponse(otpauth_url=otpauth_url, secret=secret)


@router.post("/mfa/verify")
async def mfa_verify(
    payload: MfaVerifyRequest,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
    request: Request = None,
):
    """Verify a code from the pending enrolment to turn it into the account's
    authenticator (the enrolment wall's second step)."""
    if not mfa_service.factors(db, current_user, include_pending=True):
        raise HTTPException(status_code=400, detail="MFA not initialized")
    first = not mfa_service.has_active_factor(db, current_user)
    if mfa_service.confirm_totp(db, current_user, payload.code) is None:
        raise HTTPException(status_code=400, detail="Invalid code")
    codes = mfa_service.generate_recovery_codes(db, current_user) if first else None
    try:
        write_audit_log(
            db,
            action="mfa.enable",
            user_id=current_user.id,
            entity_type="user",
            entity_id=current_user.id,
            details={"username": current_user.username},
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception:
        pass
    # Recovery codes: shown this once, for signing in without the phone.
    return {"message": "MFA enabled", "recovery_codes": codes}


@router.post("/mfa/disable")
async def mfa_disable(current_user: User = Depends(get_current_active_user)):
    """Retired. MFA is mandatory, and turning it off on a session alone undid
    the second factor; an administrator resets a user's two-factor sign-in."""
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="Two-factor sign-in can no longer be switched off. "
               "Ask an administrator to reset it.",
    )


@router.post("/refresh", response_model=Token)
async def refresh_access_token(
    refresh_token: str = Body(..., embed=True),
    db: Session = Depends(get_db),
):
    """Exchange a valid refresh token for a new access token and refresh token pair."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired refresh token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(
            refresh_token, settings.secret_key, algorithms=[settings.algorithm]
        )
        if payload.get("type") != "refresh":
            raise credentials_exception
        username: str = payload.get("sub")
        if not username:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    user = db.query(User).filter(User.username == username, User.is_active == True).first()
    if not user:
        raise credentials_exception
    if int(payload.get("ver") or 0) != int(user.token_version or 0):
        raise credentials_exception                   # password changed since (no ver = 0): sign in again
    from services import sessions

    ended = sessions.revoked_reason(db, payload.get("sid"))
    if ended == sessions.REPLACED:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Signed out: this account signed in somewhere else.",
            headers={"WWW-Authenticate": "Bearer", "X-Session-Ended": "replaced"},
        )
    if ended:
        raise credentials_exception                   # signed out of this session
    sessions.touch(db, payload.get("sid"))

    # The same sign-in carries on: a logout of it ends the new pair too.
    claims = _token_claims(user, sid=payload.get("sid"))
    new_access_token = create_access_token(data=claims)
    new_refresh_token = create_refresh_token(data=claims)
    return {
        "access_token": new_access_token,
        "refresh_token": new_refresh_token,
        "token_type": "bearer",
    }


class TakeoverRequest(BaseModel):
    takeover_token: str


@router.post("/session-takeover", response_model=Token)
async def session_takeover(
    body: TakeoverRequest,
    db: Session = Depends(get_db),
    request: Request = None,
    response: Response = None,
):
    """Finish a sign-in that the single sign-in policy stopped (409
    ``session_conflict``): sign the account's other sessions out and issue
    this one's tokens. The ticket is single-use and lasts a few minutes;
    the password and code were already checked when it was issued."""
    from services import single_session

    try:
        user, method = single_session.redeem(db, body.takeover_token)
    except single_session.TakeoverRefusedError as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(e)) from e
    sid = single_session.begin(db, user, request, method, end_others=True)
    claims = _token_claims(user, sid=sid)
    access_token = create_access_token(
        data=claims, expires_delta=timedelta(minutes=settings.access_token_expire_minutes))
    refresh_token = create_refresh_token(data=claims)
    with contextlib.suppress(Exception):
        write_audit_log(
            db, action="login", user_id=user.id, entity_type="user", entity_id=user.id,
            details={"username": user.username, "method": method, "took_over": True},
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    device_token = _enroll_device(db, request, response, user.id)
    return {"access_token": access_token, "refresh_token": refresh_token,
            "token_type": "bearer", "device_token": device_token}


class LogoutRequest(BaseModel):
    # End every session of the account (every browser and device), not
    # just this one. API tokens are not sessions and keep working.
    everywhere: bool = False


@router.post("/logout")
async def logout(
    body: LogoutRequest | None = Body(None),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
    request: Request = None,
):
    """End this sign-in: its access and refresh tokens are refused from now
    on, and its event sockets close (services.sessions). With
    ``everywhere`` every sign-in of the account ends (``token_version``)."""
    from services import sessions

    everywhere = bool(body and body.everywhere)
    if everywhere:
        current_user.token_version = int(current_user.token_version or 0) + 1
        db.commit()
    sid = getattr(current_user, "auth_session_id", None)
    if sid:
        sessions.revoke(db, sid, current_user.id)
    try:
        write_audit_log(
            db,
            action="logout",
            user_id=current_user.id,
            entity_type="user",
            entity_id=current_user.id,
            details={"username": current_user.username, "everywhere": everywhere},
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception:
        pass
    return {"message": "Logged out"}


@router.get("/me", response_model=UserResponse)
async def read_users_me(current_user: User = Depends(get_current_active_user)):
    """Get current user information."""
    try:
        auth_logger.debug("/me endpoint called for user_id=%s", current_user.id)
        return current_user
    except Exception:
        # Don't print() to stdout (pollutes the audit/stdout stream and can
        # leak detail); log at ERROR with a stack trace via the logger.
        auth_logger.error("error in /me endpoint", exc_info=True)
        raise
