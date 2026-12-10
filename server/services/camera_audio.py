# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who may hear a camera.

Two switches, both about sound only (video, recording and detection never
change):

* ``cameras.audio_enabled``: an administrator turns a camera's audio off for
  everyone. NULL means on (cameras from before the column).
* who may hear, in two layers, like managing a camera:
  - the ``live.audio`` permission ("Hear camera audio") says whether the
    user may hear camera audio at all. On upgrade every role with
    ``live.view`` gets it, so nobody loses sound.
  - ``camera_permissions.can_hear`` says on which cameras: per user and per
    camera, next to ``can_view`` and ``can_manage``. A grant allows hearing
    unless it says ``can_hear = false``; NULL means yes (grants from before
    the column).

A user hears a camera only when both say yes. ``full_access`` roles pass
the second layer on every camera they can see;
superusers and ``full_access`` roles hold ``live.audio`` implicitly.

The dashboard mutes its players and hides their sound controls for a camera
this module says the user may not hear.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.permissions import user_has_permission
from models import Camera, CameraPermission

LISTEN_PERMISSION = "live.audio"


def is_audio_admin(user) -> bool:
    """Who may turn a camera's audio on or off: superusers and full_access
    roles that also hold cameras.manage, so a per-user deny on it bites
    (#1154). An API token never may (it is limited to its camera fields)."""
    from services.api_tokens import is_token_principal

    if user is None or is_token_principal(user):
        return False
    return (user_has_permission(user, "full_access")
            and user_has_permission(user, "cameras.manage"))


def camera_audio_on(camera) -> bool:
    """The camera's own switch; NULL reads as on."""
    return getattr(camera, "audio_enabled", True) is not False


def _hearable_ids(db: Session, user) -> set[int] | None:
    """Cameras a signed-in user may hear before the camera's own switch:
    ``None`` for administrators (every camera they can see), otherwise the
    grants that allow viewing and hearing, and cameras or groups given to
    them or a role with hearing. The All cameras group given with hearing
    hears every camera they can see, like an administrator."""
    from services.camera_groups import group_camera_ids, role_camera_ids, wide_tiers

    if user_has_permission(user, "full_access") or "hear" in wide_tiers(db, user):
        return None
    granted = db.query(CameraPermission.camera_id).filter(
        CameraPermission.user_id == user.id,
        CameraPermission.can_view == True,  # noqa: E712
        CameraPermission.can_hear.isnot(False),
    )
    return ({cid for (cid,) in granted.all()} | role_camera_ids(db, user, "hear")
            | group_camera_ids(db, user, "hear"))


def may_hear_camera(db: Session, user, camera) -> bool:
    """Both layers for hearing ``camera``, leaving out the camera's own audio
    switch: what an assigner may pass on (services/camera_grants)."""
    from services.camera_scope import can_view_camera

    if user is None or not user_has_permission(user, LISTEN_PERMISSION):
        return False
    if user.is_superuser:
        return True
    hearable = _hearable_ids(db, user)
    if hearable is not None and camera.id not in hearable:
        return False
    return can_view_camera(db, user, camera.id)


def audible_camera_ids(db: Session, user) -> list[int]:
    """Ids of the cameras ``user`` may see AND hear, sorted."""
    from services.api_tokens import is_token_principal
    from services.camera_scope import visible_camera_ids

    if user is None or not user_has_permission(user, LISTEN_PERMISSION):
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
