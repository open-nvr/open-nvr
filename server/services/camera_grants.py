# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Who may give other users access to a camera, and how much (#1154, step 4).

A camera grant (``camera_permissions``) says on which cameras a user may
view, manage or hear. Giving one out is allowed for:

* a superuser;
* the person who added the camera, while they can still manage it
  (adding one gives its creator an ordinary view+manage grant);
* a holder of ``cameras.assign`` who can manage that camera.

The escalation guard: an assigner cannot give more than they hold on that
camera (no ``can_view`` on a camera they cannot see, no ``can_hear`` on one
they cannot hear), and nobody but a superuser changes their own grants.
Turning a right off is never refused once the assigner may assign there.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from models import Camera, CameraPermission, User

ASSIGN_PERMISSION = "cameras.assign"


class GrantRefusedError(Exception):
    """An assignment the requester may not make; ``status_code`` for the API."""

    def __init__(self, message: str, status_code: int = 403):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _is_token(user) -> bool:
    from services.api_tokens import is_token_principal

    return is_token_principal(user)


def assignable_camera_ids(db: Session, user) -> set[int] | None:
    """Ids of the cameras ``user`` may give access to, or ``None`` for a
    superuser (every camera)."""
    from core.permissions import user_has_permission
    from services.camera_scope import manageable_camera_ids

    if user is None or _is_token(user):
        return set()
    if user.is_superuser:
        return None
    managed = manageable_camera_ids(db, user) or set()
    if user_has_permission(user, ASSIGN_PERMISSION):
        return managed
    # Without cameras.assign: the cameras they added, while they still
    # manage them (an administrator can take that away like any grant).
    created = {cid for (cid,) in db.query(Camera.id).filter(Camera.owner_id == user.id).all()}
    return created & managed


def may_assign(db: Session, user, camera: Camera) -> bool:
    """True when ``user`` may give or take access to ``camera``."""
    ids = assignable_camera_ids(db, user)
    return ids is None or camera.id in ids


def may_assign_anywhere(db: Session, user) -> bool:
    """True when ``user`` may assign on at least one camera, so may look up
    other users to assign to."""
    ids = assignable_camera_ids(db, user)
    return ids is None or bool(ids)


@dataclass(frozen=True)
class Ceiling:
    """The most an assigner may give on one camera."""

    view: bool
    manage: bool
    hear: bool


def ceiling(db: Session, user, camera: Camera) -> Ceiling:
    """What ``user`` holds on ``camera``, which bounds what they may give.
    Call only after :func:`may_assign` passed: assigning implies managing."""
    from services.camera_audio import may_hear_camera
    from services.camera_scope import can_view_camera

    if user.is_superuser:
        return Ceiling(True, True, True)
    return Ceiling(
        view=can_view_camera(db, user, camera.id),
        manage=True,
        hear=may_hear_camera(db, user, camera),
    )


def _grant(db: Session, camera_id: int, user_id: int) -> CameraPermission | None:
    return (db.query(CameraPermission)
            .filter(CameraPermission.camera_id == camera_id,
                    CameraPermission.user_id == user_id)
            .first())


def _check_target(db: Session, requester, camera: Camera, target_user_id: int) -> User:
    if not may_assign(db, requester, camera):
        raise GrantRefusedError("Not enough permissions to assign access to this camera")
    target = db.query(User).filter(User.id == target_user_id).first()
    if target is None:
        raise GrantRefusedError("User not found", 404)
    from services import owner

    # The system administrator sees every camera; nobody grants it any.
    owner.guard_target(requester, target)
    if target.id == requester.id and not requester.is_superuser:
        raise GrantRefusedError("You cannot change your own access to a camera")
    return target


def assign(db: Session, requester, camera: Camera, target_user_id: int, *,
           can_view: bool, can_manage: bool, can_hear: bool | None) -> CameraPermission:
    """Create or update ``target``'s grant on ``camera``.

    ``can_hear=None`` keeps an existing grant's value; a new grant then gets
    hearing only if the assigner may give it."""
    _check_target(db, requester, camera, target_user_id)
    top = ceiling(db, requester, camera)
    perm = _grant(db, camera.id, target_user_id)
    before = (
        (bool(perm.can_view), bool(perm.can_manage), perm.can_hear is not False)
        if perm else (False, False, False)
    )
    if can_hear is None:
        can_hear = before[2] if perm else top.hear
    wanted = (bool(can_view), bool(can_manage), bool(can_hear))
    for (name, allowed), was, now in zip(
            (("view", top.view), ("manage", top.manage), ("hear", top.hear)),
            before, wanted, strict=True):
        # Only a right being turned on is checked: keeping what is already
        # there, or taking it away, never needs more than assigning does.
        if now and not was and not allowed:
            raise GrantRefusedError(
                f"You cannot give '{name}' on a camera you cannot {name} yourself")
    if perm is None:
        perm = CameraPermission(user_id=target_user_id, camera_id=camera.id)
        db.add(perm)
    perm.can_view, perm.can_manage, perm.can_hear = wanted
    db.commit()
    db.refresh(perm)
    return perm


def revoke(db: Session, requester, camera: Camera, target_user_id: int) -> bool:
    """Remove ``target``'s grant on ``camera``; False when there was none."""
    _check_target(db, requester, camera, target_user_id)
    perm = _grant(db, camera.id, target_user_id)
    if perm is None:
        return False
    db.delete(perm)
    db.commit()
    return True
