# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who may hear a camera.

Two switches, both about sound only (video, recording and detection never
change):

* ``cameras.audio_enabled``: an administrator turns a camera's audio off for
  everyone. NULL means on (cameras from before the column).
* the ``live.audio`` permission ("Listen to camera audio"): held by
  superusers and ``full_access`` roles, and by any role an administrator
  grants it to.

The dashboard mutes its players and hides their sound controls for a camera
this module says the user may not hear.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.permissions import user_has_permission
from models import Camera

LISTEN_PERMISSION = "live.audio"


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


def audible_camera_ids(db: Session, user) -> list[int]:
    """Ids of the cameras ``user`` may see AND hear, sorted."""
    from services.camera_scope import visible_camera_ids

    if user is None or not user_has_permission(user, LISTEN_PERMISSION):
        return []
    q = db.query(Camera.id).filter(Camera.deleted_at.is_(None),
                                   Camera.audio_enabled.isnot(False))
    visible = visible_camera_ids(db, user)
    if visible is not None:
        if not visible:
            return []
        q = q.filter(Camera.id.in_(visible))
    return sorted(cid for (cid,) in q.all())
