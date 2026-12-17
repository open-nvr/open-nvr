# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Time-limited access (RBAC P6-4): an end date on what one person was given.

Five kinds of access can carry an end date:

* ``role``          the user's main role (``users.role_expires_at``, key: role id)
* ``override``      a per-user permission allow or deny (key: permission name)
* ``extra_role``    a role held besides the main one (key: role id)
* ``camera``        a per-camera grant (key: camera id)
* ``camera_group``  a person's tiers on a camera group (key: group id)

When the main role ends, another of the user's roles takes its place (one
with no end date first, else the one that ends last); a user with no other
role is deactivated, since an account always has a role.

No row ever lapses at read time: :func:`sweep` deletes the expired rows,
audits each one (``user.access_expired``) and drops the token caches. The
server runs it at startup and every :data:`SWEEP_INTERVAL_S` seconds, so
access ends within that long of its end date; open event sockets then
close on their next recheck, like any other change of access.

Who may set an end date. Ending access sooner only takes away, so it needs
only the right to change that row. Ending it later, or never, keeps access
that would have ended, so it needs what giving the row would need. A deny
override is the other way round: when a deny ends, the permission comes
back, so giving a deny an end date (or an earlier one) is a grant.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from models import (
    Camera,
    CameraGroup,
    CameraGroupAccess,
    CameraPermission,
    Permission,
    Role,
    User,
    UserExtraRole,
    UserPermissionOverride,
)
from services.owner import is_admin as _is_admin

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_S = 30
KINDS = ("role", "override", "extra_role", "camera", "camera_group")


class ExpiryRefusedError(ValueError):
    """A change the actor may not make; ``status_code`` for the API."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def now_utc() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime | None) -> datetime | None:
    """Stored values come back naive on SQLite; they were written in UTC."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    value = as_utc(value)
    return value.isoformat() if value else None


@dataclass(frozen=True)
class Entry:
    kind: str
    key: str
    label: str
    detail: str
    expires_at: str | None

    def as_dict(self) -> dict:
        return {"kind": self.kind, "key": self.key, "label": self.label,
                "detail": self.detail, "expires_at": self.expires_at}


def _tiers(row) -> str:
    out = [name for name, on in (("view", row.can_view), ("manage", row.can_manage),
                                 ("hear", row.can_hear)) if on]
    return ", ".join(out) or "none"


def list_for(db: Session, user: User) -> list[Entry]:
    """Everything ``user`` was given that can carry an end date."""
    out: list[Entry] = []
    main = db.get(Role, user.role_id) if user.role_id else None
    if main is not None and not user.is_superuser:
        out.append(Entry("role", str(main.id), main.name, "role", _iso(user.role_expires_at)))
    for row in (db.query(UserPermissionOverride, Permission)
                .join(Permission, Permission.id == UserPermissionOverride.permission_id)
                .filter(UserPermissionOverride.user_id == user.id)
                .order_by(Permission.name).all()):
        o, p = row
        out.append(Entry("override", p.name, p.name, "allow" if o.allow else "deny",
                         _iso(o.expires_at)))
    for link, role in (db.query(UserExtraRole, Role)
                       .join(Role, Role.id == UserExtraRole.role_id)
                       .filter(UserExtraRole.user_id == user.id)
                       .order_by(Role.name).all()):
        out.append(Entry("extra_role", str(role.id), role.name, "extra role",
                         _iso(link.expires_at)))
    for grant, cam in (db.query(CameraPermission, Camera)
                       .join(Camera, Camera.id == CameraPermission.camera_id)
                       .filter(CameraPermission.user_id == user.id)
                       .order_by(Camera.name).all()):
        out.append(Entry("camera", str(cam.id), cam.name, _tiers(grant),
                         _iso(grant.expires_at)))
    for acc, group in (db.query(CameraGroupAccess, CameraGroup)
                       .join(CameraGroup, CameraGroup.id == CameraGroupAccess.group_id)
                       .filter(CameraGroupAccess.user_id == user.id)
                       .order_by(CameraGroup.name).all()):
        out.append(Entry("camera_group", str(group.id), group.name, _tiers(acc),
                         _iso(acc.expires_at)))
    return out


class _MainRole:
    """The main role's end date, read and written like a row's."""

    def __init__(self, user: User):
        self.user = user

    @property
    def expires_at(self):
        return self.user.role_expires_at

    @expires_at.setter
    def expires_at(self, value):
        self.user.role_expires_at = value


def _find(db: Session, user: User, kind: str, key: str):
    """The row and a label for it, or 404."""
    try:
        if kind == "role":
            if user.is_superuser:
                raise ExpiryRefusedError("A superuser's role does not end.", 422)
            row = _MainRole(user) if str(user.role_id) == str(int(key)) else None
        elif kind == "override":
            row = (db.query(UserPermissionOverride)
                   .join(Permission, Permission.id == UserPermissionOverride.permission_id)
                   .filter(UserPermissionOverride.user_id == user.id, Permission.name == key)
                   .first())
        elif kind == "extra_role":
            row = (db.query(UserExtraRole)
                   .filter(UserExtraRole.user_id == user.id, UserExtraRole.role_id == int(key))
                   .first())
        elif kind == "camera":
            row = (db.query(CameraPermission)
                   .filter(CameraPermission.user_id == user.id,
                           CameraPermission.camera_id == int(key))
                   .first())
        elif kind == "camera_group":
            row = (db.query(CameraGroupAccess)
                   .filter(CameraGroupAccess.user_id == user.id,
                           CameraGroupAccess.group_id == int(key))
                   .first())
        else:
            raise ExpiryRefusedError(f"kind must be one of {', '.join(KINDS)}", 422)
    except ValueError as e:
        if isinstance(e, ExpiryRefusedError):
            raise
        raise ExpiryRefusedError("key must be a number for this kind", 422) from e
    if row is None:
        raise ExpiryRefusedError(f"{user.username} has no such {kind.replace('_', ' ')}", 404)
    return row


def _widens(kind: str, row, before: datetime | None, after: datetime | None) -> bool:
    """True when the change leaves the person with more access over time."""
    later = (after is None and before is not None) or (
        after is not None and before is not None and after > before)
    sooner = (after is not None and before is None) or (
        after is not None and before is not None and after < before)
    if kind == "override" and row.allow is False:
        return sooner          # a deny ending sooner gives the permission back sooner
    return later


def _check(db: Session, actor: User, user: User, kind: str, key: str, row, widens: bool) -> None:
    from services import camera_grants, delegation, owner

    owner.guard_target(actor, user)
    if _is_admin(actor):
        # Administrators manage each other, never themselves (D2).
        if user.id == actor.id:
            raise ExpiryRefusedError("You cannot change your own account here.", 403)
        return
    try:
        if kind == "camera_group":
            raise ExpiryRefusedError("Only a superuser changes camera group access.", 403)
        if kind == "camera":
            camera = db.get(Camera, int(key))
            try:
                camera_grants._check_target(db, actor, camera, user.id)
            except camera_grants.GrantRefusedError as e:
                raise ExpiryRefusedError(e.message, e.status_code) from e
            if widens:
                top = camera_grants.ceiling(db, actor, camera)
                for name, held, allowed in (("view", row.can_view, top.view),
                                            ("manage", row.can_manage, top.manage),
                                            ("hear", row.can_hear is not False, top.hear)):
                    if held and not allowed:
                        raise ExpiryRefusedError(
                            f"You cannot keep '{name}' on a camera you cannot {name} yourself",
                            403)
            return
        delegation.require(db, actor, "users.manage")
        delegation.check_target(db, actor, user)
        if not widens:
            return
        if kind == "override":
            if row.allow:
                delegation.check_override(actor, key, True, None)
            else:
                delegation.check_override(actor, key, None, False)
        elif kind in ("role", "extra_role"):
            delegation.check_role_assignable(db, actor, db.get(Role, int(key)))
    except delegation.DelegationRefusedError as e:
        raise ExpiryRefusedError(e.detail, 403) from e


def set_expiry(db: Session, actor: User, user: User, kind: str, key: str,
               expires_at: datetime | None, *, request=None) -> Entry:
    """Set (or clear, with ``None``) when one row of ``user``'s access ends."""
    after = as_utc(expires_at)
    if after is not None and after <= now_utc():
        raise ExpiryRefusedError("The end date must be in the future; to end access "
                                 "now, remove it instead.")
    row = _find(db, user, kind, key)
    before = as_utc(row.expires_at)
    _check(db, actor, user, kind, key, row, _widens(kind, row, before, after))
    if before != after:
        row.expires_at = after
        db.commit()
        from services import api_tokens
        from services.audit_service import audit_request

        api_tokens.invalidate_caches()
        audit_request(db, request, action="user.access_expiry.set", user_id=actor.id,
                      entity_type="user", entity_id=user.id,
                      details={"kind": kind, "key": key, "before": _iso(before),
                               "after": _iso(after)})
    return next(e for e in list_for(db, user) if e.kind == kind and e.key == key)


def sweep(db: Session, now: datetime | None = None) -> int:
    """Delete every expired row, audit each, and return how many went."""
    now = as_utc(now) or now_utc()
    gone: list[tuple[int, str, str, str | None]] = []
    for kind, model, key_of in (
        ("override", UserPermissionOverride,
         lambda r: r.permission.name if r.permission is not None else str(r.permission_id)),
        ("extra_role", UserExtraRole, lambda r: str(r.role_id)),
        ("camera", CameraPermission, lambda r: str(r.camera_id)),
        ("camera_group", CameraGroupAccess, lambda r: str(r.group_id)),
    ):
        q = db.query(model).filter(model.expires_at.isnot(None), model.expires_at <= now)
        if kind == "camera_group":
            q = q.filter(CameraGroupAccess.user_id.isnot(None))
        for row in q.all():
            gone.append((row.user_id, kind, key_of(row), _iso(row.expires_at)))
            db.delete(row)
    db.flush()
    deactivated: list[int] = []
    for user in (db.query(User).filter(User.role_expires_at.isnot(None),
                                       User.role_expires_at <= now).all()):
        gone.append((user.id, "role", str(user.role_id), _iso(user.role_expires_at)))
        if not _replace_main_role(db, user):
            deactivated.append(user.id)
    if not gone:
        return 0
    db.commit()
    db.expire_all()

    from services import api_tokens
    from services.audit_service import write_audit_log

    api_tokens.invalidate_caches()
    for user_id, kind, key, ended in gone:
        try:
            write_audit_log(db, action="user.access_expired", user_id=None,
                            entity_type="user", entity_id=user_id,
                            details={"kind": kind, "key": key, "expires_at": ended})
        except Exception:  # the removal stands even if the audit row fails
            db.rollback()
            logger.exception("access expiry: audit row failed for user %s", user_id)
    for user_id in deactivated:
        try:
            write_audit_log(db, action="user.deactivated", user_id=None, entity_type="user",
                            entity_id=user_id, details={"reason": "their only role ended"})
        except Exception:
            db.rollback()
            logger.exception("access expiry: audit row failed for user %s", user_id)
    logger.info("access expiry: removed %d expired item(s)", len(gone))
    return len(gone)


def _replace_main_role(db: Session, user: User) -> bool:
    """Put another of ``user``'s roles in place of the main role that ended:
    one with no end date first, else the one that ends last, keeping its
    end date. False, with the account deactivated, when there is none."""
    rows = (db.query(UserExtraRole).filter(UserExtraRole.user_id == user.id,
                                           UserExtraRole.role_id != user.role_id).all())
    if not rows:
        user.role_expires_at = None
        user.is_active = False
        user.token_version = int(user.token_version or 0) + 1   # sessions end now
        return False
    far = datetime.max.replace(tzinfo=UTC)
    pick = max(rows, key=lambda row: as_utc(row.expires_at) or far)
    user.role_id, user.role_expires_at = pick.role_id, pick.expires_at
    db.delete(pick)
    return True


def carry_role_end_dates(db: Session, user: User, new_role_id: int) -> None:
    """Before ``user``'s main role becomes ``new_role_id``: the new main role
    keeps the end date it had as an extra role, and an old main role with
    an end date stays, as an extra role, until then. Neither end date is
    lost, so changing which role is main never makes access last longer."""
    if new_role_id == user.role_id:
        return
    row = (db.query(UserExtraRole).filter(UserExtraRole.user_id == user.id,
                                          UserExtraRole.role_id == new_role_id).first())
    new_end = row.expires_at if row is not None else None
    if row is not None:
        db.delete(row)
    old_end = user.role_expires_at
    if old_end is not None and user.role_id:
        db.add(UserExtraRole(user_id=user.id, role_id=user.role_id, expires_at=old_end))
    user.role_expires_at = new_end


async def run_forever() -> None:
    """Sweep at startup, then every SWEEP_INTERVAL_S seconds."""
    import asyncio

    from core.database import SessionLocal

    def _once() -> int:
        with SessionLocal() as db:
            return sweep(db)

    while True:
        try:
            await asyncio.to_thread(_once)
        except Exception:  # try again next round
            logger.exception("access expiry sweep failed")
        await asyncio.sleep(SWEEP_INTERVAL_S)
