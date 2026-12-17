# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tell administrators, once, which ordinary accounts hold an all-access role.

Two defaults used to hand out the admin role by accident: a single sign-on
user whom no role mapping matched got the first role in the table, and the
create-user form preselected role id 1. On every install both are the admin
role. Since one hidden superuser per site (docs/design/single-superuser-plan.md,
S4) every holder of ``full_access`` is an administrator: every settings page
but mail, and every other account. That must not happen quietly.

On the first start with this check, one system event names every active
non-superuser whose primary or extra role holds ``full_access``, and marks
the likely accidents (signed up through single sign-on, or on role id 1).
Nothing is changed: an administrator decides per account. The check is kept
in ``security_settings`` so a restart never repeats it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy.orm import Session

from core.logging_config import main_logger
from models import (
    Permission,
    Role,
    RolePermission,
    SecuritySetting,
    User,
    UserExtraRole,
)

EVENT_TYPE = "all_access_accounts"
#: A new key for S4: a site told before full_access made administrators is
#: told again, once, now that it does.
_SEEN_KEY = "all_access_accounts_noticed_admins"


@dataclass(frozen=True)
class AllAccessAccount:
    id: int
    username: str
    roles: tuple[str, ...]   # the all-access roles the account holds
    single_sign_on: bool     # created by single sign-on
    first_role: bool         # holds role id 1, the old form default


def all_access_accounts(db: Session) -> list[AllAccessAccount]:
    """Active non-superusers holding a role with ``full_access``."""
    full_roles = dict(
        db.query(Role.id, Role.name)
        .join(RolePermission, RolePermission.role_id == Role.id)
        .join(Permission, Permission.id == RolePermission.permission_id)
        .filter(Permission.name == "full_access")
        .all())
    if not full_roles:
        return []
    held: dict[int, set[int]] = {}
    for uid, rid in (db.query(User.id, User.role_id)
                     .filter(User.role_id.in_(full_roles)).all()):
        held.setdefault(uid, set()).add(rid)
    for uid, rid in (db.query(UserExtraRole.user_id, UserExtraRole.role_id)
                     .filter(UserExtraRole.role_id.in_(full_roles)).all()):
        held.setdefault(uid, set()).add(rid)
    if not held:
        return []
    users = (db.query(User)
             .filter(User.id.in_(held), User.is_active == True,  # noqa: E712
                     User.is_superuser == False)  # noqa: E712
             .order_by(User.username).all())
    return [AllAccessAccount(
        id=u.id, username=u.username,
        roles=tuple(sorted(full_roles[r] for r in held[u.id])),
        single_sign_on=bool(u.oidc_subject),
        first_role=1 in held[u.id],
    ) for u in users]


def describe(accounts: list[AllAccessAccount]) -> str:
    """The notice text (system events keep 300 characters)."""
    likely = sum(1 for a in accounts if a.single_sign_on or a.first_role)
    names = ", ".join(a.username for a in accounts)
    text = (f"{len(accounts)} account(s) hold a role with full access and are now "
            f"administrators of this site ({likely} likely by accident: single "
            f"sign-on or the old new-user default). Check each under Users. "
            f"Accounts: {names}.")
    return text if len(text) <= 300 else text[:297] + "..."


def announce_once(db: Session) -> dict | None:
    """Record the notice on the first start, if any account is affected.
    Returns the event recorded. Best-effort: a failure is logged, never
    raised."""
    from services.system_events import record_system_event

    try:
        if db.query(SecuritySetting).filter(SecuritySetting.key == _SEEN_KEY).first():
            return None
        accounts = all_access_accounts(db)
        row = None
        if accounts:
            row = record_system_event(
                db, event_type=EVENT_TYPE, state="found", severity="warning",
                description=describe(accounts),
                data={"accounts": [{"id": a.id, "username": a.username,
                                    "roles": list(a.roles),
                                    "single_sign_on": a.single_sign_on,
                                    "first_role": a.first_role}
                                   for a in accounts]},
            )
            main_logger.warning(
                "%d non-superuser account(s) hold a full-access role: %s",
                len(accounts), ", ".join(a.username for a in accounts))
        db.add(SecuritySetting(key=_SEEN_KEY,
                               json_value=json.dumps([a.id for a in accounts])))
        db.commit()
        return row
    except Exception:
        main_logger.warning("All-access account notice failed", exc_info=True)
        db.rollback()
        return None
