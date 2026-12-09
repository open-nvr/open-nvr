# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Camera groups in the camera rule (RBAC P6-1).

A role or a person given a group (``camera_group_access``) reaches every
camera in it (``camera_group_members``) at the tiers of that row, like a
grant on each camera, including cameras added to the group later. Read by
services.camera_scope; changed only through routers/camera_groups.
"""
from __future__ import annotations

from sqlalchemy import or_
from sqlalchemy.orm import Session

_COLUMN = {"view": "can_view", "manage": "can_manage", "hear": "can_hear"}


def role_ids_of(user) -> list[int]:
    """The primary role and any extra roles; [] when they cannot be read
    (a detached user: groups then give nothing, failing closed)."""
    from sqlalchemy.orm.exc import DetachedInstanceError

    try:
        ids = [getattr(user, "role_id", None)]
        ids += [getattr(r, "id", None) for r in (getattr(user, "extra_roles", None) or [])]
    except DetachedInstanceError:
        return []
    return [i for i in ids if i is not None]


def _access_rows(db: Session, user, tier: str):
    from models import CameraGroupAccess

    rids = role_ids_of(user)
    who = [CameraGroupAccess.user_id == user.id]
    if rids:
        who.append(CameraGroupAccess.role_id.in_(rids))
    return (db.query(CameraGroupAccess)
            .filter(or_(*who), getattr(CameraGroupAccess, _COLUMN[tier]).is_(True)))


def group_camera_ids(db: Session, user, tier: str) -> set[int]:
    """Cameras ``user`` reaches at ``tier`` through camera groups."""
    from models import CameraGroupMember

    groups = [row.group_id for row in _access_rows(db, user, tier).all()]
    if not groups:
        return set()
    rows = db.query(CameraGroupMember.camera_id).filter(CameraGroupMember.group_id.in_(groups))
    return {r[0] for r in rows.all()}


def group_giving(db: Session, user, camera_id: int, tier: str) -> str | None:
    """The name of a group that gives ``user`` ``tier`` on ``camera_id``."""
    from models import CameraGroup, CameraGroupMember

    groups = [row.group_id for row in _access_rows(db, user, tier).all()]
    if not groups:
        return None
    row = (db.query(CameraGroup.name)
           .join(CameraGroupMember, CameraGroupMember.group_id == CameraGroup.id)
           .filter(CameraGroupMember.camera_id == camera_id, CameraGroup.id.in_(groups))
           .order_by(CameraGroup.name).first())
    return row[0] if row else None
