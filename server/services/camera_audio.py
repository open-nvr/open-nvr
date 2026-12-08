# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who may hear a camera.

Two switches, both about sound only (video, recording and detection never
change):

* ``cameras.audio_enabled``: an administrator turns a camera's audio off for
  everyone. NULL means on (cameras from before the column).
* ``camera_permissions.can_hear``: per user and per camera, next to
  ``can_view`` and ``can_manage``. A user granted a camera hears it unless
  the grant says ``can_hear = false``. NULL means yes (grants from before
  the column), so nobody loses audio on upgrade.

Superusers and ``full_access`` roles hear every camera they can see, and a
camera's owner always hears it. An API token hears what its owner hears,
narrowed to the cameras the token may see.

The dashboard mutes its players and hides their sound controls for a camera
this module says the user may not hear.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.permissions import user_has_permission
from models import Camera, CameraPermission


def is_audio_admin(user) -> bool:
    """Who may turn a camera's audio on or off: superusers and full_access
    roles. An API token never may (it is limited to its camera fields)."""
    from services.api_tokens import is_token_principal

    if user is None or is_token_principal(user):
        return False
    return user_has_permission(user, "full_access")


def camera_audio_on(camera) -> bool:
    """The camera's own switch; NULL reads as on."""
    return getattr(camera, "audio_enabled", True) is not False


def _hearable_ids(db: Session, user) -> set[int] | None:
    """Cameras a signed-in user may hear before the camera's own switch:
    ``None`` for administrators (every camera they can see), otherwise the
    cameras they own plus grants that allow viewing and hearing."""
    if user_has_permission(user, "full_access"):
        return None
    owned = db.query(Camera.id).filter(Camera.owner_id == user.id)
    granted = db.query(CameraPermission.camera_id).filter(
        CameraPermission.user_id == user.id,
        CameraPermission.can_view == True,  # noqa: E712
        CameraPermission.can_hear.isnot(False),
    )
    return {cid for (cid,) in owned.all()} | {cid for (cid,) in granted.all()}


def audible_camera_ids(db: Session, user) -> list[int]:
    """Ids of the cameras ``user`` may see AND hear, sorted."""
    from services.api_tokens import is_token_principal
    from services.camera_scope import visible_camera_ids

    if user is None:
        return []
    person = user.user if is_token_principal(user) else user
    hearable = _hearable_ids(db, person)
    visible = visible_camera_ids(db, user)
    q = db.query(Camera.id).filter(Camera.deleted_at.is_(None),
                                   Camera.audio_enabled.isnot(False))
    for scope in (hearable, visible):
        if scope is not None:
            if not scope:
                return []
            q = q.filter(Camera.id.in_(scope))
    return sorted(cid for (cid,) in q.all())
