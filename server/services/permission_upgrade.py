# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The permission work done on every startup, in the order it must run.

1. **Enforcement grants** (services.permission_enforcement_notice): when a
   permission starts being enforced, the built-in roles that relied on it get
   it (the Viewer role gets ``alerts.view``, #1155).
2. **New permissions** (services.permission_catalog): each is created with
   its backfill, which gives it to every role holding the permission it
   follows (``alerts.sound`` follows ``alerts.view``).
3. **Enforcement migrations** (services.enforcement_migrations): for each
   permission newly enforced, the grants and strips that keep yesterday's
   users working, recorded so an administrator can undo them. After step 2,
   because a migration's target may be one of the new permissions.

Step 2 reads what step 1 grants, so step 1 goes first. In the other order a
site upgrading in one jump from before #1155 got ``alerts.sound`` for every
role but Viewer, whose ``alerts.view`` only arrived afterwards: Viewers saw
alarms and no longer heard them. :func:`_repair_viewer_alarm_sound` mends
sites that already started in that order; it runs once.

Then, once, services.builtin_roles_lock puts back built-in roles a site had
changed, moving their people to a copy. Last, once,
services.admin_role_notice names the ordinary accounts that hold an
all-access role.
"""
from __future__ import annotations

import json

from sqlalchemy.orm import Session

from core.logging_config import main_logger as log

_REPAIR_KEY = "alarm_sound_viewer_repaired"


def run(db: Session) -> None:
    """Enforcement grants, then new permissions, then the one-time repair.
    Each part is best-effort: a failure is logged and the session rolled
    back, so the rest of startup can carry on."""
    from core.roles import assign_builtin_keys
    from services.permission_enforcement_notice import announce_once

    try:
        assigned = assign_builtin_keys(db)
        if assigned:
            log.info("Gave the built-in roles their stable keys: %s", ", ".join(assigned))
    except Exception:
        log.warning("Assigning the built-in role keys failed", exc_info=True)
        db.rollback()
    announce_once(db)
    try:
        from services.permission_catalog import seed_new_permissions

        for name, granted, source in seed_new_permissions(db):
            log.info("Seeded new permission %r (upgrade path)%s", name,
                     f"; granted to {granted} role(s) holding {source}"
                     if source else "")
    except Exception:
        log.warning("Upgrade-path permission seeding failed", exc_info=True)
        db.rollback()
    try:
        from services.enforcement_migrations import run_pending

        run_pending(db)
    except Exception:
        log.warning("Enforcement migrations failed", exc_info=True)
        db.rollback()
    try:
        _repair_viewer_alarm_sound(db)
    except Exception:
        log.warning("Alarm sound repair failed", exc_info=True)
        db.rollback()
    try:
        # After every grant above: it compares the built-in roles with their
        # definitions, and moves people off any a site had changed.
        from services.builtin_roles_lock import lock_once

        lock_once(db)
    except Exception:
        log.warning("Locking the built-in roles failed; it runs again next start",
                    exc_info=True)
        db.rollback()
    from services.admin_role_notice import announce_once as announce_all_access
    from services.one_superuser import announce_once as announce_one_superuser

    # Superusers moved to the admin role by the S1 upgrade; the all-access
    # notice after it names them among the administrators too.
    announce_one_superuser(db)
    announce_all_access(db)


def _repair_viewer_alarm_sound(db: Session) -> list[str]:
    """Once: give ``alerts.sound`` to the built-in roles that got
    ``alerts.view`` from the enforcement grant but missed the sound because
    the backfill ran first. Returns the roles repaired."""
    from core.roles import by_keys
    from models import Permission, RolePermission, SecuritySetting
    from services.permission_enforcement_notice import _BUILT_IN_GRANTS

    if db.query(SecuritySetting).filter(SecuritySetting.key == _REPAIR_KEY).first():
        return []
    perms = {p.name: p for p in db.query(Permission)
             .filter(Permission.name.in_(("alerts.view", "alerts.sound"))).all()}
    repaired: list[str] = []
    if len(perms) == 2:
        for role in by_keys(db, _BUILT_IN_GRANTS.get("alerts.view", ())):
            held = {rp.permission_id for rp in db.query(RolePermission)
                    .filter(RolePermission.role_id == role.id).all()}
            view, sound = perms["alerts.view"].id, perms["alerts.sound"].id
            if view in held and sound not in held:
                db.add(RolePermission(role_id=role.id, permission_id=sound))
                repaired.append(role.name)
    db.add(SecuritySetting(key=_REPAIR_KEY, json_value=json.dumps(repaired)))
    db.commit()
    if repaired:
        log.warning("Gave alerts.sound back to role(s) %s: they see alarms and "
                    "heard them before the upgrade", ", ".join(repaired))
    return repaired
