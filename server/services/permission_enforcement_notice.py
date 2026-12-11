# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tell administrators, once, which roles an enforced permission affects (#1155).

Signed-in users used to reach live video with a camera grant alone; the
media routes now also require the role permission (services.media_permissions).
A custom role without ``live.view`` whose users hold camera grants therefore
loses live view on upgrade. That is the point (the administrator left the
permission off), but it must not happen silently: on the first start with
the enforcement, this records one system event per enforced permission that
names the affected roles and how many of their users it reaches. Roles that
were not affected are not mentioned, and nothing is recorded when no role
is affected. Before looking, a built-in role that used what the permission
now guards without holding it is granted it (``_BUILT_IN_GRANTS``), so the
upgrade takes nothing from a default role.

What was already announced is kept in ``security_settings`` so a restart
never repeats it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy.orm import Session

from core.logging_config import main_logger
from models import (
    Camera,
    CameraPermission,
    Permission,
    Role,
    RolePermission,
    SecuritySetting,
    User,
)
from services.media_permissions import ENFORCED_PERMISSIONS

EVENT_TYPE = "permission_enforced"
_SEEN_KEY = "media_permission_enforcement_noticed"

#: What each enforced permission stops, for the notice text.
_WHAT = {
    "live.view": "watch live video",
    "recordings.view": "play back or export recordings, or see recorded visits",
    "alerts.view": "see alarms and their photos",
}

#: Built-in roles that showed what a permission now guards without holding
#: it, granted it on the boot that starts enforcing it so they keep it. The
#: Viewer role saw alarms on the dashboard and the bell (decision D5).
#: Once-only, with the notice: a later revocation by an administrator stays.
_BUILT_IN_GRANTS: dict[str, tuple[str, ...]] = {
    "alerts.view": ("viewer",),
}


@dataclass(frozen=True)
class AffectedRole:
    id: int
    name: str
    users: int   # active users of the role who hold a camera grant or own a camera


def affected_roles(db: Session, permission: str) -> list[AffectedRole]:
    """Roles without ``permission`` (and without full_access) whose active,
    non-superuser users can see a camera: they reached its media before the
    enforcement and won't after."""
    holders = (
        db.query(RolePermission.role_id)
        .join(Permission, Permission.id == RolePermission.permission_id)
        .filter(Permission.name.in_((permission, "full_access")))
    )
    with_cameras = (
        db.query(User.id)
        .filter(User.is_active == True, User.is_superuser == False)  # noqa: E712
        .filter(
            User.id.in_(db.query(CameraPermission.user_id)
                        .filter(CameraPermission.can_view == True))  # noqa: E712
            | User.id.in_(db.query(Camera.owner_id).filter(Camera.owner_id.isnot(None)))
        )
    )
    rows = (
        db.query(Role.id, Role.name, User.id)
        .join(User, User.role_id == Role.id)
        .filter(~Role.id.in_(holders), User.id.in_(with_cameras))
        .all()
    )
    counts: dict[tuple[int, str], int] = {}
    for role_id, name, _uid in rows:
        counts[(role_id, name)] = counts.get((role_id, name), 0) + 1
    return sorted((AffectedRole(rid, name, n) for (rid, name), n in counts.items()),
                  key=lambda r: r.name.lower())


def describe(permission: str, roles: list[AffectedRole]) -> str:
    """The notice text (system events keep 300 characters)."""
    users = sum(r.users for r in roles)
    names = ", ".join(r.name for r in roles)
    text = (f"Users of {len(roles)} role(s) ({users} user(s)) can no longer "
            f"{_WHAT.get(permission, 'use ' + permission)}: their role lacks "
            f"{permission}, which is now enforced. Roles: {names}. To restore "
            f"it, give the role {permission} under Access Control.")
    return text if len(text) <= 300 else text[:297] + "..."


def _grant_built_in(db: Session, permission: str) -> list[str]:
    """Give ``permission`` to the built-in roles listed for it; the names of
    the roles that gained it."""
    names = _BUILT_IN_GRANTS.get(permission, ())
    perm = db.query(Permission).filter(Permission.name == permission).first()
    if not names or perm is None:
        return []
    granted = []
    from core.roles import by_keys

    for role in by_keys(db, names):
        has = (db.query(RolePermission)
               .filter(RolePermission.role_id == role.id,
                       RolePermission.permission_id == perm.id).first())
        if has is None:
            db.add(RolePermission(role_id=role.id, permission_id=perm.id))
            granted.append(role.name)
    db.flush()
    return granted


def _load_seen(db: Session) -> list[str] | None:
    row = db.query(SecuritySetting).filter(SecuritySetting.key == _SEEN_KEY).first()
    if row is None:
        return None
    try:
        seen = json.loads(row.json_value)
        return [str(p) for p in seen] if isinstance(seen, list) else []
    except ValueError:
        return []


def _save_seen(db: Session, seen: list[str]) -> None:
    row = db.query(SecuritySetting).filter(SecuritySetting.key == _SEEN_KEY).first()
    if row is None:
        db.add(SecuritySetting(key=_SEEN_KEY, json_value=json.dumps(seen)))
    else:
        row.json_value = json.dumps(seen)
    db.commit()


def announce_once(db: Session) -> list[dict]:
    """Record one system event per newly enforced permission that affects a
    role; mark every enforced permission as announced. Returns the events
    recorded. Best-effort: a failure is logged, never raised."""
    from services.system_events import record_system_event

    try:
        seen = _load_seen(db) or []
        recorded: list[dict] = []
        for permission in ENFORCED_PERMISSIONS:
            if permission in seen:
                continue
            kept = _grant_built_in(db, permission)
            if kept:
                main_logger.info("Permission %s is now enforced; granted to built-in "
                                 "role(s) that used it: %s", permission, ", ".join(kept))
            roles = affected_roles(db, permission)
            if roles:
                row = record_system_event(
                    db, event_type=EVENT_TYPE, state=permission, severity="warning",
                    description=describe(permission, roles),
                    data={"permission": permission,
                          "roles": [{"id": r.id, "name": r.name, "users": r.users}
                                    for r in roles]},
                )
                if row:
                    recorded.append(row)
                main_logger.warning("Permission %s is now enforced; affected roles: %s",
                                    permission, ", ".join(r.name for r in roles))
            seen.append(permission)
        _save_seen(db, seen)
        return recorded
    except Exception:
        main_logger.warning("Permission enforcement notice failed", exc_info=True)
        db.rollback()
        return []
