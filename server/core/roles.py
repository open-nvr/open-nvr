# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The built-in roles, found by their stable key.

``admin``, ``operator`` and ``viewer`` are created on install with
``roles.key`` set to the same word. Nobody may rename, describe, delete or
change the permissions of a built-in role: it means the same on every site.
A site that wants something else duplicates it into a role of its own.
Upgrades still change built-in roles' permissions, the way each release
defines them (services.permission_upgrade). Code that means "the viewer
role" looks it up here by key, never by display name.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from models import Role

ADMIN = "admin"
OPERATOR = "operator"
VIEWER = "viewer"
BUILTIN_KEYS: tuple[str, ...] = (ADMIN, OPERATOR, VIEWER)

#: What an API request that tries to change a built-in role is told.
LOCKED_MESSAGE = ("Built-in roles cannot be changed. Duplicate the role to make one "
                  "of your own, then change that.")

#: Each built-in role's description.
DESCRIPTIONS: dict[str, str] = {
    ADMIN: "Administrator with full access to all features",
    OPERATOR: "Camera operator with camera management access",
    VIEWER: "Viewer with read-only access",
}

#: Each built-in role's permissions on a new install. The admin role holds
#: every permission (``None``). Upgrades give these roles permissions added
#: later through services.permission_catalog and
#: services.enforcement_migrations; keep these lists in step with them.
PERMISSIONS: dict[str, tuple[str, ...] | None] = {
    ADMIN: None,
    OPERATOR: (
        "cameras.view",
        "cameras.manage",
        "live.view",
        "recordings.view",
        # Downloading clips (the viewer role only watches).
        "recordings.export",
        "search.view",
        "settings.view",
        "network.view",
        "onvif.discover",
        "alerts.view",
        "alerts.sound",
        "ai.view",
        "apps.view",
        # App actions follow cameras.manage (RBAC P3, apps area).
        "apps.actions",
        # ptz.control is an extra requirement on top of PTZ's existing
        # ownership check (see services/permission_catalog), granted with
        # live.view so it narrows nobody.
        "ptz.control",
        # Agentic Workflows (RFC #620, section 7).
        "workflows.view",
        "workflows.manage",
        "workflows.approve",
        # Hearing camera audio, with live.view (#1149).
        "live.audio",
        # Live View tours, with cameras.manage.
        "tours.manage",
    ),
    VIEWER: (
        "cameras.view",
        "live.view",
        "recordings.view",
        # Search follows cameras.view (RBAC P3).
        "search.view",
        "ptz.control",
        "workflows.view",
        "live.audio",
        # The dashboard's alarms widget and bell; enforced since #1155
        # (existing sites: permission_enforcement_notice).
        "alerts.view",
        "alerts.sound",
    ),
}


def default_permissions(key: str, all_names) -> set[str]:
    """The permissions built-in role ``key`` holds by default, of
    ``all_names`` (every permission on this site)."""
    names = PERMISSIONS[key]
    return set(all_names) if names is None else set(names) & set(all_names)


def by_key(db: Session, key: str) -> Role | None:
    """The built-in role with ``key``. Before the keys are filled (an
    upgrade's first moments) the role still named ``key`` stands in."""
    role = db.query(Role).filter(Role.key == key).first()
    if role is None:
        role = db.query(Role).filter(Role.name == key, Role.key.is_(None)).first()
    return role


def by_keys(db: Session, keys) -> list[Role]:
    found = [by_key(db, k) for k in keys]
    return [r for r in found if r is not None]


def is_builtin(role: Role) -> bool:
    return bool(getattr(role, "key", None))


def assign_builtin_keys(db: Session) -> list[str]:
    """Give each built-in role its key if it has none yet, matching by name;
    returns the keys assigned. Idempotent; run on every start, since the
    column may have been added by the startup column backfill rather than
    by the migration that fills it."""
    assigned = []
    for key in BUILTIN_KEYS:
        if db.query(Role).filter(Role.key == key).first() is not None:
            continue
        role = db.query(Role).filter(Role.name == key, Role.key.is_(None)).first()
        if role is not None:
            role.key = key
            assigned.append(key)
    if assigned:
        db.commit()
    return assigned
