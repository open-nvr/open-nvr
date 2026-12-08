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
Users router for user management operations.
Handles CRUD operations for users with proper authentication and authorization.
"""

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.auth import get_current_active_user, get_current_superuser
from core.database import get_db
from core.logging_config import main_logger
from models import Camera, CameraPermission, Permission, User
from routers.mfa import factor_out
from schemas import (
    MfaAdminFactorPatch,
    MfaFactorList,
    SelfUserUpdate,
    UserCreate,
    UserList,
    UserResponse,
    UserUpdate,
)
from services import mailer, mfa_policy, mfa_service
from services.audit_service import write_audit_log
from services.user_service import UserService
from utils.mfa_guard import require_mfa_code, require_reauth

router = APIRouter(prefix="/users", tags=["users"])


_SUPERUSER_SOUND = ("A superuser holds every permission and always hears alarm sounds. "
                    "Mute this browser from the alert bell instead.")


def _active_superusers(db: Session, *, excluding: int | None = None) -> int:
    q = db.query(User).filter(User.is_superuser == True,  # noqa: E712
                              User.is_active == True)  # noqa: E712
    if excluding is not None:
        q = q.filter(User.id != excluding)
    return q.count()


@router.post("/", response_model=UserResponse)
def create_user(
    user_create: UserCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
    request: Request = None,
    mfa_code: str | None = Header(None, alias="X-MFA-Code"),
):
    """Create a new user (superuser only).

    ``is_superuser: true`` creates another superuser — the API's most
    privileged write (every permission, every camera), so it takes the
    caller's current TOTP code in ``X-MFA-Code`` like permanent deletion does.
    """
    if user_create.is_superuser:
        _require_mfa_code(current_user, mfa_code)
    user = UserService.create_user(db=db, user_create=user_create)
    try:
        write_audit_log(
            db,
            action="user.create",
            user_id=current_user.id,
            entity_type="user",
            entity_id=user.id,
            details={
                "username": user.username,
                "email": user.email,
                "role_id": user.role_id,
                "is_superuser": bool(user.is_superuser),
            },
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        main_logger.warning(f"Failed to write audit log (user.create): {e}")
    return user


@router.get("/", response_model=UserList)
def get_users(
    skip: int = 0,
    limit: int = 100,
    active_only: bool = True,
    is_active: bool | None = None,
    q: str = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Get list of users (superuser only). Optionally filter by username/email with q parameter."""
    users = UserService.get_users(
        db=db,
        skip=skip,
        limit=limit,
        active_only=active_only,
        is_active=is_active,
        q=q,
    )
    total = UserService.count_users(
        db=db, active_only=active_only, is_active=is_active, q=q
    )
    return UserList(users=users, total=total)


@router.get("/me", response_model=UserResponse)
def get_current_user_info(current_user: User = Depends(get_current_active_user)):
    """Get current user information."""
    return current_user


@router.get("/me/permissions")
def get_current_user_permissions(
    db: Session = Depends(get_db), current_user: User = Depends(get_current_active_user)
):
    """The permissions the current user holds, expanded: every name in the
    catalogue the user holds by the one rule (core.permission_rule), so the
    dashboard never has to interpret a wildcard itself."""
    from core.permission_rule import effective_permissions

    catalogue = [p.name for p in db.query(Permission).all()]
    return {
        "permissions": effective_permissions(current_user, catalogue),
        "is_superuser": bool(current_user.is_superuser),
    }


# NOTE: registered BEFORE the ``/{user_id}`` routes on purpose. Starlette
# matches in declaration order, and ``PUT /users/me`` declared after
# ``PUT /users/{user_id}`` was captured by the latter — its superuser
# dependency ran first, so every non-superuser's own profile edit was
# a 403 (and a superuser's became a 422 on ``user_id="me"``).
@router.get("/assignable")
def get_assignable_users(
    q: str | None = None,
    limit: int = 10,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Active users someone may give camera access to: id and name only.
    For superusers, camera owners and holders of cameras.assign, who could
    not search the full user list (superuser-only) to pick a user (#1154)."""
    from services.camera_grants import may_assign_anywhere

    if not may_assign_anywhere(db, current_user):
        raise HTTPException(status_code=403, detail="Not enough permissions")
    query = db.query(User).filter(User.is_active.is_(True), User.id != current_user.id)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(User.username.ilike(like) | User.first_name.ilike(like)
                             | User.last_name.ilike(like))
    rows = query.order_by(User.username.asc()).limit(max(1, min(limit, 50))).all()
    return {"users": [{"id": u.id, "username": u.username,
                       "first_name": u.first_name, "last_name": u.last_name}
                      for u in rows]}


def _check_self_credentials_change(db: Session, user: User, update: SelfUserUpdate,
                                   mfa_code: str | None) -> None:
    """Refuse a self-service change of what identifies or unlocks the
    account unless the caller proves they are its owner."""
    fields = update.model_fields_set
    if "username" in fields and update.username not in (None, user.username):
        # Sessions and stream tokens name the user by username; until they
        # carry the account id a rename is an administrator's change.
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Ask an administrator to change your username.")
    changes = []
    if "password" in fields and update.password:
        changes.append("password")
    if "email" in fields and update.email and             str(update.email).lower() != (user.email or "").lower():
        changes.append("email")
    if not changes:
        return
    if mfa_service.is_sso_account(user):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Your password and e-mail address are managed by your "
                                   "identity provider.")
    require_reauth(user, mfa_code, password=update.current_password, need_password=True)


@router.put("/me", response_model=UserResponse)
def update_current_user(
    user_update: SelfUserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    request: Request = None,
    mfa_code: str | None = Header(None, alias="X-MFA-Code"),
):
    """Update the caller's own account. Names change freely; a new password
    or e-mail address needs ``current_password`` and, once the account has
    an authenticator, ``X-MFA-Code``. The username is not changed here."""
    _check_self_credentials_change(db, current_user, user_update, mfa_code)
    # The alarm sound is an administrator's choice for the account, not a
    # profile preference: refuse it outright rather than drop it silently.
    if "alarm_sound_enabled" in user_update.model_fields_set:
        if not current_user.is_superuser:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only an administrator can change the alarm sound setting.",
            )
        if user_update.alarm_sound_enabled is False:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail=_SUPERUSER_SOUND)
    # Drop the fields only an administrator may set — role, active flag,
    # superuser — rather than nulling them: a nulled field is still "set"
    # to Pydantic, so the old ``x = None`` dance wrote NULL into the row
    # (``{"is_active": false}`` locked the caller out of their own
    # account, ``{"role_id": 1}`` hit the NOT NULL constraint).
    user_update = UserUpdate(**user_update.model_dump(
        exclude_unset=True,
        exclude={"role_id", "is_active", "is_superuser", "alarm_sound_enabled", "current_password"}))

    user = UserService.update_user(
        db=db, user_id=current_user.id, user_update=user_update
    )
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    try:
        write_audit_log(
            db,
            action="user.update",
            user_id=current_user.id,
            entity_type="user",
            entity_id=current_user.id,
            details={
                "self_update": True,
                "updated_fields": [
                    k for k in user_update.dict(exclude_unset=True).keys()
                ]
            },
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        main_logger.warning(f"Failed to write audit log (self user.update): {e}")
    return user


@router.get("/{user_id}", response_model=UserResponse)
def get_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Get user by ID (superuser only)."""
    user = UserService.get_user_by_id(db=db, user_id=user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    return user


@router.put("/{user_id}", response_model=UserResponse)
def update_user(
    user_id: int,
    user_update: UserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
    request: Request = None,
    mfa_code: str | None = Header(None, alias="X-MFA-Code"),
):
    """Update user information (superuser only).

    Changing ``is_superuser`` (promote or demote) requires the caller's
    current TOTP code in ``X-MFA-Code``; you cannot demote yourself, and
    the last active superuser cannot be demoted or deactivated.
    """
    # Deactivating yourself is the same lockout as self-deletion (issue #176).
    if user_id == current_user.id and user_update.is_active is False:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot deactivate your own account.",
        )
    if user_update.is_superuser is not None:
        target = db.query(User).filter(User.id == user_id).first()
        if target is not None and bool(target.is_superuser) != user_update.is_superuser:
            _require_mfa_code(current_user, mfa_code)
            if not user_update.is_superuser:
                if user_id == current_user.id:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="You cannot remove your own superuser status.",
                    )
                if _active_superusers(db, excluding=user_id) == 0:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Cannot demote the last active superuser.",
                    )
    if user_update.password:
        # A reset is as sensitive as a promotion: whoever holds the admin
        # session could otherwise take over any account. Audited below.
        _require_mfa_code(current_user, mfa_code)
    if user_update.is_active is False:
        target = db.query(User).filter(User.id == user_id).first()
        if target is not None and target.is_superuser \
                and _active_superusers(db, excluding=user_id) == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot deactivate the last active superuser.",
            )
    # Reactivation is MFA-gated via /users/{id}/activate; without this guard
    # the plain update would be a bypass around that check.
    if user_update.is_active is True:
        target = db.query(User).filter(User.id == user_id).first()
        if target and not target.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Reactivating a user requires an MFA code — use the Activate action.",
            )
    # The alarm sound is the alerts.sound permission (#1154 step 5): set
    # through an override after the plain fields, refused up front for a
    # superuser, who holds every permission.
    sound = (user_update.alarm_sound_enabled
             if "alarm_sound_enabled" in user_update.model_fields_set else None)
    if sound is not None:
        target = db.query(User).filter(User.id == user_id).first()
        if target is not None and target.is_superuser and sound is False:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                detail=_SUPERUSER_SOUND)
        user_update = UserUpdate(**user_update.model_dump(
            exclude_unset=True, exclude={"alarm_sound_enabled"}))
    user = UserService.update_user(db=db, user_id=user_id, user_update=user_update)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    if sound is not None and not user.is_superuser:
        from services.alarm_sound import set_alarm_sound
        from services.permission_overrides import OverrideRefusedError

        try:
            set_alarm_sound(db, current_user, user, sound, request=request)
        except OverrideRefusedError as e:
            raise HTTPException(status_code=e.status_code, detail=str(e)) from e
        db.refresh(user)
    try:
        write_audit_log(
            db,
            action="user.update",
            user_id=current_user.id,
            entity_type="user",
            entity_id=user.id,
            details={
                "password_reset": bool(user_update.password),
                "updated_fields": [
                    k for k in user_update.dict(exclude_unset=True).keys()
                ] + (["alarm_sound_enabled"] if sound is not None else [])
            },
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        main_logger.warning(f"Failed to write audit log (user.update): {e}")
    return user


def _require_mfa_code(current_user: User, mfa_code: str | None) -> None:
    """Verify the caller's current TOTP code for sensitive user actions."""
    require_mfa_code(current_user, mfa_code)


@router.delete("/{user_id}")
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
    request: Request = None,
):
    """Delete a user (soft delete, superuser only).

    This is reversible deactivation. Permanent deletion is a separate,
    MFA-gated operation. A user can never deactivate their own account.
    """
    if user_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot delete your own account.",
        )

    target = db.query(User).filter(User.id == user_id).first()
    if target is not None and target.is_superuser and target.is_active \
            and _active_superusers(db, excluding=user_id) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete the last active superuser.",
        )

    success = UserService.delete_user(db=db, user_id=user_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    try:
        write_audit_log(
            db,
            action="user.delete",
            user_id=current_user.id,
            entity_type="user",
            entity_id=user_id,
            details=None,
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        main_logger.warning(f"Failed to write audit log (user.delete): {e}")
    return {"message": "User deleted successfully"}


@router.delete("/{user_id}/permanent")
def permanently_delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
    request: Request = None,
    mfa_code: str | None = Header(None, alias="X-MFA-Code"),
):
    """Permanently delete a user when no required records still reference them."""
    if user_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot delete your own account.",
        )

    _require_mfa_code(current_user, mfa_code)

    target = db.query(User).filter(User.id == user_id).first()
    if target is not None and target.is_superuser and target.is_active \
            and _active_superusers(db, excluding=user_id) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete the last active superuser.",
        )

    username = target.username if target else None
    references = UserService.permanently_delete_user(db=db, user_id=user_id)
    if references is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    if references:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Cannot permanently delete this user while required records "
                f"still reference them: {', '.join(references)}. "
                "Resolve those references first."
            ),
        )
    try:
        write_audit_log(
            db,
            action="user.permanent_delete",
            user_id=current_user.id,
            entity_type="user",
            entity_id=user_id,
            details={"username": username},
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        main_logger.warning(f"Failed to write audit log (user.permanent_delete): {e}")
    return {"message": "User permanently deleted successfully"}


@router.post("/{user_id}/activate", response_model=UserResponse)
def activate_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
    request: Request = None,
    mfa_code: str | None = Header(None, alias="X-MFA-Code"),
):
    """Reactivate a soft-deleted user (superuser only).

    Undoes a deactivation: the account can log in again. Requires the
    caller's current TOTP code in the X-MFA-Code header.
    """
    _require_mfa_code(current_user, mfa_code)

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    user.is_active = True
    db.commit()
    db.refresh(user)
    try:
        write_audit_log(
            db,
            action="user.activate",
            user_id=current_user.id,
            entity_type="user",
            entity_id=user.id,
            details={"username": user.username},
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        main_logger.warning(f"Failed to write audit log (user.activate): {e}")
    return user


@router.post("/{user_id}/mfa/reset")
async def reset_user_mfa(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
    request: Request = None,
    mfa_code: str | None = Header(None, alias="X-MFA-Code"),
):
    """Reset another user's two-factor sign-in (superuser only).

    For a user who lost, or is moving away from, their authenticator app:
    their second factor is removed and every browser session of theirs ends;
    at their next password sign-in they enrol a new authenticator, and until
    they do their session reaches nothing else. Requires the caller's current
    TOTP code in X-MFA-Code. Not for your own account (sign-in would no longer
    need your second factor); a locked-out administrator uses
    ``scripts/disable_mfa.py`` on the host. The user is e-mailed when mail is
    configured.
    """
    if user_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot reset your own two-factor sign-in. Ask another administrator.",
        )
    _require_mfa_code(current_user, mfa_code)

    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    try:
        details = mfa_service.reset_mfa(db, target)
    except mfa_service.MfaResetRefused as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    try:
        write_audit_log(
            db,
            action="mfa.admin_reset",
            user_id=current_user.id,
            entity_type="user",
            entity_id=target.id,
            details=details,
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        main_logger.warning(f"Failed to write audit log (mfa.admin_reset): {e}")

    notified = False
    if target.email:
        try:
            if mailer.is_configured(mailer.load(db)):
                await mailer.send(
                    db, target.email, "Your OpenNVR two-factor sign-in was reset",
                    f"Hello {target.first_name or target.username},\n\n"
                    f"An OpenNVR administrator ({current_user.username}) reset the two-factor "
                    f"sign-in for your account '{target.username}'. You have been signed out.\n\n"
                    + ("The next time you sign in with your password, OpenNVR asks you to set up "
                       "an authenticator app again.\n\n"
                       if mfa_policy.mfa_required_for(db, target) else
                       "This site does not require two-step sign-in for your account, so you now "
                       "sign in with your password alone. You can set up an authenticator app "
                       "again under Settings > Two-factor sign-in.\n\n")
                    + "If you did not ask for this, tell your administrator straight away.\n",
                )
                notified = True
        except Exception as e:
            main_logger.warning(f"MFA reset notice to {target.email} failed: {e}")
    return {"message": "Two-factor sign-in reset", "notified": notified}


def _mfa_target(db: Session, user_id: int, current_user: User) -> User:
    if user_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Manage your own authenticators under Settings > Two-factor sign-in.",
        )
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return target


def _audit_mfa(db, request, current_user: User, target: User, action: str, details: dict) -> None:
    try:
        write_audit_log(
            db, action=action, user_id=current_user.id, entity_type="user", entity_id=target.id,
            details=details,
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        main_logger.warning(f"Failed to write audit log ({action}): {e}")


@router.get("/{user_id}/mfa/factors", response_model=MfaFactorList)
def list_user_mfa_factors(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Another user's authenticators: names, state, last use. Never secrets."""
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    rows = mfa_service.factors(db, target)
    db.commit()
    return MfaFactorList(factors=[factor_out(f) for f in rows])


@router.patch("/{user_id}/mfa/factors/{factor_id}", response_model=MfaFactorList)
def set_user_mfa_factor(
    user_id: int,
    factor_id: int,
    body: MfaAdminFactorPatch,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
    mfa_code: str | None = Header(None, alias="X-MFA-Code"),
):
    """Turn one of another user's authenticators off (a phone that went
    missing) or back on. Turning off their last working one is a reset:
    they are signed out and enrol again. Needs your own MFA code."""
    target = _mfa_target(db, user_id, current_user)
    _require_mfa_code(current_user, mfa_code)
    try:
        details = mfa_service.admin_set_enabled(db, target, factor_id, body.enabled)
    except mfa_service.MfaChangeRefused as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    action = ("mfa.admin_reset" if details.get("via") else
              "mfa.admin_factor_enabled" if body.enabled else "mfa.admin_factor_disabled")
    _audit_mfa(db, request, current_user, target, action, details)
    return MfaFactorList(factors=[factor_out(f) for f in mfa_service.factors(db, target)])


@router.delete("/{user_id}/mfa/factors/{factor_id}", response_model=MfaFactorList)
def remove_user_mfa_factor(
    user_id: int,
    factor_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
    mfa_code: str | None = Header(None, alias="X-MFA-Code"),
):
    """Remove one of another user's authenticators. Removing their last
    working one is a reset. Needs your own MFA code."""
    target = _mfa_target(db, user_id, current_user)
    _require_mfa_code(current_user, mfa_code)
    try:
        details = mfa_service.admin_remove(db, target, factor_id)
    except mfa_service.MfaChangeRefused as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    action = "mfa.admin_reset" if details.get("via") else "mfa.admin_factor_removed"
    _audit_mfa(db, request, current_user, target, action, details)
    return MfaFactorList(factors=[factor_out(f) for f in mfa_service.factors(db, target)])


# ── per-user permission overrides (#1154) ─────────────────────────────────


def _permissions_view(db: Session, target: User) -> dict:
    """Every catalogue permission for ``target``: whether they hold it and
    why (``superuser``, ``override:allow``, ``override:deny``, ``role:<name>``
    or ``none``), with the override in force, if any."""
    from core.permission_rule import (
        WILDCARD,
        holds,
        overrides,
        role_permission_names,
        roles_of,
    )

    def _giving_role(name: str) -> str:
        """The first role (primary first) that gives ``name``."""
        for r in roles:
            names = {p.name for p in r.permissions or []}
            if name in names:
                return r.name
        for r in roles:
            if WILDCARD in {p.name for p in r.permissions or []}:
                return r.name
        return target.role_name or ""

    own = overrides(target)
    roles = roles_of(target)
    from_role = role_permission_names(target)
    out = []
    for perm in db.query(Permission).order_by(Permission.name).all():
        name = perm.name
        if target.is_superuser:
            source = "superuser"
        elif name in own and not (name == WILDCARD and own[name]):
            source = "override:allow" if own[name] else "override:deny"
        elif name in from_role or (WILDCARD in from_role and own.get(WILDCARD) is not False):
            source = f"role:{_giving_role(name)}"
        else:
            source = "none"
        out.append({
            "name": name,
            "description": perm.description,
            "effective": holds(target, name),
            "source": source,
            "override": ({True: "allow", False: "deny"}[own[name]] if name in own else "inherit"),
        })
    return {"user_id": target.id, "is_superuser": bool(target.is_superuser),
            "role": target.role_name, "roles": [r.name for r in roles],
            "permissions": out}


def _override_target(db: Session, user_id: int) -> User:
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return target


@router.get("/{user_id}/permissions")
def get_user_permissions(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Every permission for one user: the result after their role and their
    overrides, and where it comes from (superuser only)."""
    return _permissions_view(db, _override_target(db, user_id))


_OVERRIDE_WORDS = {"allow": True, "deny": False, "inherit": None}


@router.put("/{user_id}/permission-overrides")
def set_user_permission_overrides(
    user_id: int,
    changes: dict[str, str],
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Set one user's permissions over their role (superuser only): a map of
    permission name to ``allow``, ``deny`` or ``inherit`` (clear). Every entry
    is checked before any is applied, so a refused entry changes nothing.
    Each change is audited. Returns the user's permissions as GET does."""
    from core.permission_rule import WILDCARD
    from services.permission_overrides import OverrideRefusedError, set_override

    target = _override_target(db, user_id)
    if not changes:
        raise HTTPException(status_code=400, detail="No changes given.")
    bad = {k: v for k, v in changes.items() if v not in _OVERRIDE_WORDS}
    if bad:
        raise HTTPException(status_code=422, detail=(
            f"Each value must be allow, deny or inherit; got {bad}"))
    known = {p.name for p in db.query(Permission.name).filter(Permission.name.in_(changes))}
    unknown = sorted(set(changes) - known)
    if unknown:
        raise HTTPException(status_code=404, detail=f"No such permission: {', '.join(unknown)}")
    if target.is_superuser:
        raise HTTPException(status_code=400, detail=(
            "This account is a superuser and holds every permission; "
            "an override on it would have no effect."))
    if changes.get(WILDCARD) == "allow":
        raise HTTPException(status_code=400, detail=(
            "Full access cannot be granted to one user; give them an "
            "administrator role instead."))
    try:
        for name, word in sorted(changes.items()):
            set_override(db, current_user, target, name, _OVERRIDE_WORDS[word], request=request)
    except OverrideRefusedError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    db.refresh(target)
    return _permissions_view(db, target)


@router.get("/{user_id}/cameras")
def get_user_cameras(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """One user's access to each camera (#1154, step 4): their grant and
    what they can actually do once their permissions are counted too.

    Superusers see every camera; a camera owner or a holder of
    cameras.assign sees the cameras they may give access to. ``may_give``
    is the most the caller may turn on there."""
    from core.permissions import user_has_permission
    from services.camera_audio import audible_camera_ids
    from services.camera_grants import (
        assignable_camera_ids,
        ceiling,
        may_assign_anywhere,
    )
    from services.camera_scope import manageable_camera_ids, visible_camera_ids

    if not may_assign_anywhere(db, current_user):
        raise HTTPException(status_code=403, detail="Not enough permissions")
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    mine = assignable_camera_ids(db, current_user)
    q = db.query(Camera).filter(Camera.deleted_at.is_(None))
    if mine is not None:
        q = q.filter(Camera.id.in_(mine or {-1}))
    cameras = q.order_by(Camera.name.asc(), Camera.id.asc()).all()

    grants = {g.camera_id: g for g in
              db.query(CameraPermission).filter(CameraPermission.user_id == target.id)}
    visible = visible_camera_ids(db, target)
    manageable = manageable_camera_ids(db, target)
    audible = set(audible_camera_ids(db, target))
    may_see = user_has_permission(target, "cameras.view")
    may_live = user_has_permission(target, "live.view")
    may_manage = user_has_permission(target, "cameras.manage")
    own = target.id == current_user.id and not current_user.is_superuser

    rows = []
    for c in cameras:
        g = grants.get(c.id)
        view = may_see and (visible is None or c.id in visible)
        top = ceiling(db, current_user, c)
        rows.append({
            "camera_id": c.id,
            "name": c.name,
            "is_owner": c.owner_id == target.id,
            "grant": None if g is None else {
                "can_view": bool(g.can_view), "can_manage": bool(g.can_manage),
                "can_hear": g.can_hear is not False},
            "effective": {
                "view": view,
                "live": view and may_live,
                "manage": may_manage and (manageable is None or c.id in manageable),
                "hear": c.id in audible,
            },
            "editable": not own and not target.is_superuser and c.owner_id != target.id,
            "may_give": {"view": top.view, "manage": top.manage, "hear": top.hear},
        })
    return {
        "user_id": target.id,
        "username": target.username,
        "is_superuser": bool(target.is_superuser),
        "cameras": rows,
    }


# ── several roles per user (#1154 step 6) ───────────────────────────────


class _ExtraRoles(BaseModel):
    extra_role_ids: list[int]


@router.put("/{user_id}/roles", response_model=UserResponse)
def set_user_extra_roles(
    user_id: int,
    body: _ExtraRoles,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
    request: Request = None,
):
    """Set the roles ``user_id`` holds besides their primary one, exactly.
    They hold the permissions of all their roles added together."""
    from services.user_roles import RolesRefusedError, set_extra_roles

    target = _override_target(db, user_id)
    try:
        set_extra_roles(db, current_user, target, body.extra_role_ids, request=request)
    except RolesRefusedError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e)) from e
    db.refresh(target)
    return target
