# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Setting and clearing per-user permission overrides (#1154).

An override sets one permission for one user over their role: allow or
deny (core.permission_rule decides with it). This is the only writer, so its
refusals hold everywhere:

* a superuser, or a delegated administrator (services.delegation) on a
  user below them, and then only to give what they hold themselves;
* never on a superuser: they hold everything regardless, so an override
  would be a setting that does nothing;
* never an allow on ``full_access``: making someone an administrator goes
  through their role or superuser status, where it is visible as such.

Every change is audited (``user.permission_override.set`` / ``.clear``, with
the value before and after) and drops the API-token caches, so a deny
reaches the user's tokens at once.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from core.permission_rule import WILDCARD
from models import Permission, User, UserPermissionOverride
from services.owner import is_admin as _is_admin


class OverrideRefusedError(ValueError):
    """The change is not allowed; the message says why, for the caller."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class OverrideView:
    permission: str
    allow: bool


def list_overrides(user: User) -> list[OverrideView]:
    """The user's overrides, by permission name."""
    rows = [o for o in (user.permission_overrides or []) if o.permission is not None]
    return sorted((OverrideView(o.permission.name, bool(o.allow)) for o in rows),
                  key=lambda v: v.permission)


def set_override(db: Session, actor: User, user: User, permission: str,
                 allow: bool | None, *, request=None) -> OverrideView | None:
    """Set ``permission`` for ``user``: ``True`` allows, ``False`` denies,
    ``None`` clears it (the role decides again). Returns the override now in
    force, or ``None`` when there is none. Raises ``OverrideRefusedError``."""
    from services import delegation, owner

    # The system administrator holds every permission and its own are locked.
    owner.guard_target(actor, user)
    delegated = not _is_admin(actor)
    try:
        if delegated:
            delegation.require(db, actor, "users.manage")
        # Refuses yourself for everyone, administrators included (D2).
        delegation.check_target(db, actor, user)
    except delegation.DelegationRefusedError as e:
        raise OverrideRefusedError(e.detail, 403) from e
    perm = db.query(Permission).filter(Permission.name == permission).first()
    if perm is None:
        raise OverrideRefusedError(f"No such permission: {permission}", 404)
    if allow is True and permission == WILDCARD:
        raise OverrideRefusedError(
            "Full access cannot be granted to one user; give them an "
            "administrator role instead.")

    row = (db.query(UserPermissionOverride)
           .filter(UserPermissionOverride.user_id == user.id,
                   UserPermissionOverride.permission_id == perm.id).first())
    before = None if row is None else bool(row.allow)
    if delegated:
        try:
            delegation.check_override(actor, permission, allow, before)
        except delegation.DelegationRefusedError as e:
            raise OverrideRefusedError(e.detail, 403) from e
    if before == allow:
        return None if allow is None else OverrideView(permission, allow)

    if allow is None:
        db.delete(row)
    elif row is None:
        db.add(UserPermissionOverride(user_id=user.id, permission_id=perm.id,
                                      allow=allow, created_by=actor.id))
    else:
        row.allow = allow
        row.created_by = actor.id
    db.commit()
    db.expire(user, ["permission_overrides"])

    from services import api_tokens
    from services.audit_service import audit_request

    api_tokens.invalidate_caches()
    audit_request(
        db, request,
        action="user.permission_override.clear" if allow is None
        else "user.permission_override.set",
        user_id=actor.id, entity_type="user", entity_id=user.id,
        details={"permission": permission, "before": _word(before), "after": _word(allow)},
    )
    return None if allow is None else OverrideView(permission, allow)


def _word(value: bool | None) -> str:
    return {True: "allow", False: "deny", None: "inherit"}[value]
