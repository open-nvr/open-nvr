# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Delegated administration: what someone holding ``users.manage`` (and
``roles.manage``, ``permissions.manage``) but not ``full_access`` may do to
other people.

Administrators (the system administrator, and anyone whose roles give
``full_access``) are not delegated: they pass every check here whether the
switch is on or not, and may manage each other, but never themselves nor
the system administrator account (docs/design/single-superuser-plan.md, D2).

The rules for everyone else (docs/design/rbac-review-and-plan.md, 3.2):

* **Switched on by an administrator.** Until delegated administration is
  turned on, these permissions do nothing for a non-administrator, as
  before.
* **Not above me.** An actor A manages a target T only when T is not a
  superuser, holds no ``full_access``, is not A, and T's permissions and
  cameras (view and manage tiers) are within A's and not all of them: a
  peer is not manageable (D14).
* **Granting.** A gives only what A holds: a role whose permissions are all
  A's, never a role with ``full_access`` or the built-in admin role, an allow
  override only on a permission A holds; never superuser status.
* **Never on yourself.** A cannot change A's own roles, overrides or
  account through these routes.

Everything is compared on the server, from the database, with
``full_access`` expanded to the catalogue and denies subtracted.
"""
from __future__ import annotations

import json

from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session

from core.auth import get_current_active_user
from core.database import get_db
from core.permission_catalogue import NAMES, WILDCARD
from core.permission_rule import holds
from core.permissions import RequirePermission
from models import Role, SecuritySetting, User
from services.owner import is_admin as _is_admin

SETTING_KEY = "delegated_admin_enabled"
EVENT_TYPE = "delegated_admin_action"


class DelegationRefusedError(HTTPException):
    def __init__(self, message: str, status_code: int = status.HTTP_403_FORBIDDEN):
        super().__init__(status_code=status_code, detail=message)


# ── the switch ─────────────────────────────────────────────────────────

def enabled(db: Session) -> bool:
    row = db.query(SecuritySetting).filter(SecuritySetting.key == SETTING_KEY).first()
    if row is None:
        return False
    try:
        return bool(json.loads(row.json_value))
    except ValueError:
        return False


def set_enabled(db: Session, on: bool) -> None:
    row = db.query(SecuritySetting).filter(SecuritySetting.key == SETTING_KEY).first()
    if row is None:
        db.add(SecuritySetting(key=SETTING_KEY, json_value=json.dumps(bool(on))))
    else:
        row.json_value = json.dumps(bool(on))
    db.commit()


def all_access_people(db: Session) -> list[User]:
    """Active non-superusers who hold full_access through a role: the
    site's administrators. Listed on the switch's panel."""
    people = (db.query(User)
              .filter(User.is_active == True, User.is_superuser == False)  # noqa: E712
              .order_by(User.username).all())
    return [u for u in people if holds(u, WILDCARD)]


#: The names that do nothing for a non-administrator until delegation is on.
ADMINISTRATION = ("users.view", "users.manage", "roles.view", "roles.manage",
                  "permissions.manage")


def administering_people(db: Session) -> list[tuple[User, list[str]]]:
    """Active non-superusers without full_access who hold any administration
    name (through a role, an extra role or an allow override), with the
    names. Those names did nothing until now, so a role may carry one
    ticked long ago: switching delegation on gives it effect. Shown before
    switching, with :func:`all_access_people`."""
    people = (db.query(User)
              .filter(User.is_active == True, User.is_superuser == False)  # noqa: E712
              .order_by(User.username).all())
    out = []
    for u in people:
        if holds(u, WILDCARD):
            continue
        names = [n for n in ADMINISTRATION if holds(u, n)]
        if names:
            out.append((u, names))
    return out


# ── comparing rights ───────────────────────────────────────────────────

def expanded(user: User) -> frozenset[str]:
    """Every catalogue permission the user holds, full_access expanded,
    denies subtracted. A superuser holds the whole catalogue."""
    return frozenset(n for n in NAMES if n != WILDCARD and holds(user, n))


def _cameras(db: Session, user: User) -> tuple[set[int] | None, set[int] | None]:
    from services.camera_scope import manageable_camera_ids, visible_camera_ids

    return visible_camera_ids(db, user), manageable_camera_ids(db, user)


def _within(inner: set[int] | None, outer: set[int] | None) -> bool:
    if outer is None:
        return True
    if inner is None:
        return False
    return inner <= outer


def is_above_or_equal(db: Session, actor: User, target: User) -> tuple[bool, str]:
    """``(True, why)`` when ``target`` is not strictly below ``actor``."""
    if target.is_superuser:
        return True, "a superuser"
    if holds(target, WILDCARD):
        return True, "an administrator (their role has full access)"
    mine, theirs = expanded(actor), expanded(target)
    extra = sorted(theirs - mine)
    if extra:
        return True, f"holds permissions you do not: {', '.join(extra[:5])}"
    (my_view, my_manage), (their_view, their_manage) = _cameras(db, actor), _cameras(db, target)
    if not _within(their_view, my_view) or not _within(their_manage, my_manage):
        return True, "has access to cameras you do not"
    if theirs == mine and their_view == my_view and their_manage == my_manage:
        return True, "holds exactly what you hold"
    return False, ""


# ── checks the routes call ─────────────────────────────────────────────

def require(db: Session, actor: User, permission: str, *also: str) -> None:
    """The route-level gate: an administrator (the system administrator or a
    full_access holder, whatever the switch says), or a holder of
    ``permission`` (or any of ``also``) on a site where delegated
    administration is on."""
    if _is_admin(actor):
        return
    from services.api_tokens import is_token_principal

    if is_token_principal(actor):
        raise DelegationRefusedError("API tokens cannot administer users.")
    if not any(holds(actor, p) for p in (permission, *also)):
        raise DelegationRefusedError(f"This needs the {permission} permission.")
    if not enabled(db):
        raise DelegationRefusedError(
            "Delegated administration is off on this site; an administrator can turn it on "
            "under Users.")


class RequireDelegated(RequirePermission):
    """Route dependency: :func:`require` for ``permission``. A
    ``RequirePermission`` so the route-gate map reads its permission."""

    def __init__(self, permission_name: str, *also: str):
        super().__init__(permission_name)
        self.also = also
        self.__name__ = f"require_delegated[{'|'.join((permission_name, *also))}]"

    def __call__(self, db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_active_user)) -> User:
        require(db, current_user, self.permission_name, *self.also)
        return current_user


def check_target(db: Session, actor: User, target: User) -> None:
    """Refuse unless ``actor`` may act on ``target``: target strictly below
    actor. Peers are refused for every action, not only credential ones
    (D14): an equal gains nothing a delegated admin should hand out.
    The system administrator account is nobody's to act on (services.owner)."""
    from services import owner

    owner.guard_target(actor, target)
    if target.id == actor.id:
        raise DelegationRefusedError("You cannot change your own account here.")
    if _is_admin(actor):
        # Administrators manage each other (D2), never themselves.
        return
    above, why = is_above_or_equal(db, actor, target)
    if above:
        raise DelegationRefusedError(f"You cannot manage {target.username}: they are {why}.")


def check_role_assignable(db: Session, actor: User, role: Role) -> None:
    """Refuse a role ``actor`` may not hand out."""
    if _is_admin(actor):
        return
    names = {p.name for p in (role.permissions or [])}
    if WILDCARD in names or getattr(role, "key", None) == "admin":
        raise DelegationRefusedError(f"Only an administrator can give the {role.name} role.")
    missing = sorted(names - expanded(actor))
    if missing:
        raise DelegationRefusedError(
            f"You cannot give the {role.name} role: it holds permissions you do not "
            f"({', '.join(missing[:5])}).")


def check_override(actor: User, permission: str, allow: bool | None, before: bool | None) -> None:
    """An allow, or clearing a deny, is a grant: ``actor`` must hold it."""
    if _is_admin(actor):
        return
    if permission == WILDCARD:
        raise DelegationRefusedError("Only an administrator can change full access.")
    grants = allow is True or (allow is None and before is False)
    if grants and permission not in expanded(actor):
        raise DelegationRefusedError(f"You cannot give {permission}: you do not hold it.")


def notify(db: Session, actor: User, action: str, target: User) -> None:
    """Tell superusers about a delegated credential action, not only audit it."""
    if getattr(actor, "is_superuser", False):
        return
    from services.system_events import record_system_event

    record_system_event(
        db, event_type=EVENT_TYPE, state=None, severity="info",  # state is 20 chars
        description=f"{actor.username} ({action}) on {target.username}"[:300],
        data={"actor_id": actor.id, "target_id": target.id, "action": action},
    )


# ── roles (roles.manage, permissions.manage) ──────────────────────────

def role_holders(db: Session, role: Role) -> list[User]:
    """Everyone holding ``role``, as their primary role or an extra one."""
    from models import UserExtraRole

    extra = {uid for (uid,) in db.query(UserExtraRole.user_id)
             .filter(UserExtraRole.role_id == role.id).all()}
    q = db.query(User).filter((User.role_id == role.id) | (User.id.in_(extra or {-1})))
    return q.all()


def sso_references(db: Session, role: Role) -> bool:
    """True when single sign-on gives ``role``: as the default role or a
    role-map target (by id, key or name, as services.oidc resolves them)."""
    from services import oidc

    cfg = oidc.load(db)
    if cfg.get("default_role_id") == role.id:
        return True
    for target in (cfg.get("role_map") or {}).values():
        found = oidc._mapped_role(db, Role, target)
        if found is not None and found.id == role.id:
            return True
    return False


def check_role_editable(db: Session, actor: User, role: Role, *, renaming: bool = False) -> None:
    """Refuse unless ``actor`` may change ``role`` (rename, delete, set its
    permissions). A role is shared: every holder must be strictly below the
    actor, the actor must not hold it, and its permissions must be within
    the actor's. Single sign-on's roles keep their name (D-section 3.2).
    Administrators may change any role."""
    if _is_admin(actor):
        return
    check_role_assignable(db, actor, role)
    # The system administrator holds every permission whatever its roles,
    # so a role it holds changes nothing for it, and nobody else may learn
    # which roles those are (services.owner).
    holders = [u for u in role_holders(db, role) if getattr(u, "is_superuser", False) is not True]
    if any(u.id == actor.id for u in holders):
        raise DelegationRefusedError(f"You hold the {role.name} role, so you cannot change it.")
    for holder in holders:
        above, why = is_above_or_equal(db, actor, holder)
        if above:
            raise DelegationRefusedError(
                f"You cannot change the {role.name} role: {holder.username} holds it and "
                f"they are {why}.")
    if renaming and sso_references(db, role):
        raise DelegationRefusedError(
            f"Single sign-on gives the {role.name} role; only an administrator can rename or "
            "delete it.")


def check_role_permissions(db: Session, actor: User, role: Role, after: set[str]) -> None:
    """Refuse setting ``role``'s permissions to ``after`` unless the role is
    editable and ``after`` is within what ``actor`` holds."""
    if _is_admin(actor):
        return
    check_role_editable(db, actor, role)
    if WILDCARD in after:
        raise DelegationRefusedError("Only an administrator can give a role full access.")
    missing = sorted(after - expanded(actor))
    if missing:
        raise DelegationRefusedError(
            f"You cannot give the {role.name} role permissions you do not hold "
            f"({', '.join(missing[:5])}).")
