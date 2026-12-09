# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The built-in roles, found by their stable key.

``admin``, ``operator`` and ``viewer`` are created on install with
``roles.key`` set to the same word. An administrator may rename them (the
key stays) but not delete them. Code that means "the viewer role" looks it
up here by key, never by display name.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from models import Role

ADMIN = "admin"
OPERATOR = "operator"
VIEWER = "viewer"
BUILTIN_KEYS: tuple[str, ...] = (ADMIN, OPERATOR, VIEWER)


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
