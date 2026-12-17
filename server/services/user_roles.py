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
from services.owner import is_admin as _is_admin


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
    from services import delegation, owner

    owner.guard_target(actor, user)
    delegated = not _is_admin(actor)
    try:
        if delegated:
            delegation.require(db, actor, "users.manage")
        # Refuses yourself for everyone, administrators included (D2).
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


def _role_reach(db: Session, role: Role) -> dict:
    """What holding ``role`` gives: its permission names, and per camera
    tier the cameras it reaches (``ALL`` for the All cameras group, which
    also covers cameras added later)."""
    from models import CameraGroup, CameraGroupAccess, CameraGroupMember, RoleCameraAccess
    from services.camera_groups import _COLUMN, ALL_KEY

    reach: dict = {"perms": frozenset(p.name for p in (role.permissions or []))}
    for tier, column in _COLUMN.items():
        groups = [gid for (gid,) in db.query(CameraGroupAccess.group_id).filter(
            CameraGroupAccess.role_id == role.id,
            getattr(CameraGroupAccess, column).is_(True)).all()]
        if groups and db.query(CameraGroup.id).filter(
                CameraGroup.id.in_(groups), CameraGroup.key == ALL_KEY).first():
            reach[tier] = "ALL"
            continue
        cams = {cid for (cid,) in db.query(CameraGroupMember.camera_id)
                .filter(CameraGroupMember.group_id.in_(groups)).all()} if groups else set()
        cams |= {cid for (cid,) in db.query(RoleCameraAccess.camera_id).filter(
            RoleCameraAccess.role_id == role.id,
            getattr(RoleCameraAccess, column).is_(True)).all()}
        reach[tier] = frozenset(cams)
    return reach


def _covers(reaches: list[dict], target: dict) -> bool:
    """Whether ``reaches`` together give everything ``target`` gives."""
    from core.permission_rule import WILDCARD
    from services.camera_groups import _COLUMN

    perms = frozenset().union(*(r["perms"] for r in reaches))
    if WILDCARD not in perms and not target["perms"] <= perms:
        return False
    for tier in _COLUMN:
        if any(r[tier] == "ALL" for r in reaches):
            continue
        if target[tier] == "ALL":
            return False
        if not target[tier] <= frozenset().union(*(r[tier] for r in reaches)):
            return False
    return True


def redundant_roles(db: Session, role_ids: list[int]) -> list[dict]:
    """Which of ``role_ids``, held together, add nothing over the others:
    no permission and no camera access the rest do not give already.

    Returns ``[{"role_id", "covered_by"}]`` in the order given:
    ``covered_by`` names each kept role that alone gives everything, empty
    when only the kept roles together do. Of two roles giving the same, the
    earlier is kept. Unknown ids are ignored. With one role, or none,
    nothing is redundant."""
    ids = list(dict.fromkeys(int(r) for r in role_ids))
    roles = {r.id: r for r in db.query(Role).filter(Role.id.in_(ids)).all()} if ids else {}
    ids = [rid for rid in ids if rid in roles]
    if len(ids) < 2:
        return []
    reach = {rid: _role_reach(db, roles[rid]) for rid in ids}
    # From the last role back, so the earlier one stays when two give the
    # same (the main role comes first), and a role flagged is no longer
    # counted as covering the others.
    kept, found = list(ids), {}
    for rid in reversed(ids):
        others = [o for o in kept if o != rid]
        if not _covers([reach[o] for o in others], reach[rid]):
            continue
        kept.remove(rid)
        found[rid] = sorted(roles[o].name for o in others if _covers([reach[o]], reach[rid]))
    return [{"role_id": rid, "covered_by": found[rid]} for rid in ids if rid in found]


def users_holding(db: Session, role_id: int) -> int:
    """How many users hold ``role_id``, as their primary role or an extra one.

    The system administrator is not counted: it holds every permission
    whatever its roles, and nobody else may learn which ones it has
    (services.owner). :func:`release_superusers` lets go of them."""
    people = db.query(User.id).filter(User.is_superuser.isnot(True))
    primary = {uid for (uid,) in people.filter(User.role_id == role_id).all()}
    extra = {uid for (uid,) in db.query(UserExtraRole.user_id)
             .join(User, User.id == UserExtraRole.user_id)
             .filter(UserExtraRole.role_id == role_id, User.is_superuser.isnot(True)).all()}
    return len(primary | extra)


def release_superusers(db: Session, role_id: int) -> None:
    """Take ``role_id`` off every superuser, before the role is deleted: an
    extra role is dropped, a primary one becomes the built-in admin role.
    Their permissions do not change (a superuser holds all of them)."""
    from core.roles import ADMIN, by_key

    supers = db.query(User).filter(User.is_superuser.is_(True)).all()
    if not supers:
        return
    ids = [u.id for u in supers]
    db.query(UserExtraRole).filter(UserExtraRole.role_id == role_id,
                                   UserExtraRole.user_id.in_(ids)).delete(
        synchronize_session=False)
    admin = by_key(db, ADMIN)
    for user in supers:
        if user.role_id == role_id and admin is not None and admin.id != role_id:
            user.role_id = admin.id
