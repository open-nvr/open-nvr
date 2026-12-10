# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Camera groups and role camera grants in the camera rule.

A role or a person given a group (``camera_group_access``) reaches every
camera in it (``camera_group_members``) at the tiers of that row, like a
grant on each camera, including cameras added to the group later. The
built-in group "All cameras" (``key == "all"``) has no member rows: it holds
every camera there is. A role may also be given single cameras
(``role_camera_access``), like a person's CameraPermission grant.

Read by services.camera_scope; changed only through routers/camera_groups
and routers/camera_access.
"""
from __future__ import annotations

from sqlalchemy import or_
from sqlalchemy.orm import Session

_COLUMN = {"view": "can_view", "manage": "can_manage", "hear": "can_hear"}

#: The built-in group holding every camera.
ALL_KEY = "all"
ALL_NAME = "All cameras"
ALL_DESCRIPTION = "Every camera, including cameras added later"


def ensure_all_group(db: Session):
    """The All cameras group, made if missing (a database built by
    create_all, which skips the migration that adds it). Commits when it
    makes it."""
    from models import CameraGroup

    group = db.query(CameraGroup).filter(CameraGroup.key == ALL_KEY).first()
    if group is not None:
        return group
    clash = db.query(CameraGroup).filter(CameraGroup.name == ALL_NAME).first()
    if clash is not None:
        clash.name = f"{ALL_NAME} (custom)"
    group = CameraGroup(name=ALL_NAME, description=ALL_DESCRIPTION, key=ALL_KEY)
    db.add(group)
    db.commit()
    db.refresh(group)
    return group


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


def _given_groups(db: Session, user, tier: str) -> tuple[list[int], str | None]:
    """The groups giving ``user`` ``tier``, and the All cameras group's
    name when it is one of them."""
    from models import CameraGroup

    groups = [row.group_id for row in _access_rows(db, user, tier).all()]
    if not groups:
        return [], None
    everything = (db.query(CameraGroup.name)
                  .filter(CameraGroup.id.in_(groups), CameraGroup.key == ALL_KEY).first())
    return groups, (everything[0] if everything else None)


def wide_tiers(db: Session, user) -> frozenset[str]:
    """The tiers ``user`` holds on EVERY camera: the All cameras group given
    to them or one of their roles."""
    return frozenset(t for t in _COLUMN if _given_groups(db, user, t)[1] is not None)


def group_camera_ids(db: Session, user, tier: str) -> set[int]:
    """Cameras ``user`` reaches at ``tier`` through camera groups."""
    from models import Camera, CameraGroupMember

    groups, everything = _given_groups(db, user, tier)
    if not groups:
        return set()
    if everything is not None:
        return {r[0] for r in db.query(Camera.id).all()}
    rows = db.query(CameraGroupMember.camera_id).filter(CameraGroupMember.group_id.in_(groups))
    return {r[0] for r in rows.all()}


def group_giving(db: Session, user, camera_id: int, tier: str) -> str | None:
    """The name of a group that gives ``user`` ``tier`` on ``camera_id``."""
    from models import CameraGroup, CameraGroupMember

    groups, everything = _given_groups(db, user, tier)
    if not groups:
        return None
    if everything is not None:
        return everything
    row = (db.query(CameraGroup.name)
           .join(CameraGroupMember, CameraGroupMember.group_id == CameraGroup.id)
           .filter(CameraGroupMember.camera_id == camera_id, CameraGroup.id.in_(groups))
           .order_by(CameraGroup.name).first())
    return row[0] if row else None


def _role_grants(db: Session, user, tier: str):
    from models import RoleCameraAccess

    rids = role_ids_of(user)
    if not rids:
        return None
    return db.query(RoleCameraAccess).filter(
        RoleCameraAccess.role_id.in_(rids),
        getattr(RoleCameraAccess, _COLUMN[tier]).is_(True))


def role_camera_ids(db: Session, user, tier: str) -> set[int]:
    """Cameras ``user`` reaches at ``tier`` because one of their roles was
    given the camera itself."""
    q = _role_grants(db, user, tier)
    return set() if q is None else {row.camera_id for row in q.all()}


def role_giving(db: Session, user, camera_id: int, tier: str) -> str | None:
    """The name of a role of ``user`` given ``tier`` on ``camera_id``."""
    from models import Role, RoleCameraAccess

    q = _role_grants(db, user, tier)
    if q is None:
        return None
    row = (q.filter(RoleCameraAccess.camera_id == camera_id)
           .join(Role, Role.id == RoleCameraAccess.role_id)
           .with_entities(Role.name).order_by(Role.name).first())
    return row[0] if row else None
