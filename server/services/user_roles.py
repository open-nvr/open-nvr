# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Several roles per user (#1154 step 6).

``users.role_id`` stays the user's primary role: shown in the users list,
set by single sign-on role mapping and by the default-role setting. A user
may also hold extra roles (``user_extra_roles``); they hold the permissions
of all their roles added together (core.permission_rule), and per-user
overrides apply on top.

A superuser changes a user's extra roles, or a delegated administrator
(services.delegation) on a user below them, adding only roles whose
permissions they hold; each change is audited and reaches the user's API
tokens at once.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from models import Role, User, UserExtraRole


class RolesRefusedError(ValueError):
    """The change is not allowed; the message says why, for the caller."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def set_extra_roles(db: Session, actor: User, user: User, role_ids: list[int], *,
                    request=None) -> list[str]:
    """Make ``role_ids`` the user's extra roles, exactly. The primary role in
    the list is ignored (it is held already). Returns the extra role names
    now in force. Raises ``RolesRefusedError``."""
    from services import delegation

    delegated = not getattr(actor, "is_superuser", False)
    if delegated:
        try:
            delegation.require(db, actor, "users.manage")
            delegation.check_target(db, actor, user)
        except delegation.DelegationRefusedError as e:
            raise RolesRefusedError(e.detail, 403) from e
    wanted = {int(r) for r in role_ids} - {user.role_id}
    found = {r.id: r for r in db.query(Role).filter(Role.id.in_(wanted or {-1})).all()}
    missing = sorted(wanted - set(found))
    if missing:
        raise RolesRefusedError(f"No such role: {', '.join(map(str, missing))}", 404)

    rows = db.query(UserExtraRole).filter(UserExtraRole.user_id == user.id).all()
    have = {row.role_id for row in rows}
    if delegated:
        try:
            for rid in sorted(wanted - have):
                delegation.check_role_assignable(db, actor, found[rid])
        except delegation.DelegationRefusedError as e:
            raise RolesRefusedError(e.detail, 403) from e
    before = sorted(r.name for r in user.extra_roles or [])
    if have == wanted:
        return before
    for row in rows:
        if row.role_id not in wanted:
            db.delete(row)
    for rid in sorted(wanted - have):
        db.add(UserExtraRole(user_id=user.id, role_id=rid, created_by=actor.id))
    db.commit()
    db.expire(user, ["extra_roles"])
    after = sorted(found[rid].name for rid in wanted)

    from services import api_tokens
    from services.audit_service import audit_request

    api_tokens.invalidate_caches()
    audit_request(
        db, request, action="user.roles.set", user_id=actor.id,
        entity_type="user", entity_id=user.id,
        details={"primary": user.role_name, "before": before, "after": after},
    )
    return after


def users_holding(db: Session, role_id: int) -> int:
    """How many users hold ``role_id``, as their primary role or an extra one."""
    primary = {uid for (uid,) in db.query(User.id).filter(User.role_id == role_id).all()}
    extra = {uid for (uid,) in db.query(UserExtraRole.user_id)
             .filter(UserExtraRole.role_id == role_id).all()}
    return len(primary | extra)
