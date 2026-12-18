# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Camera groups (RBAC P6-1): named sets of cameras that roles and people
reach per tier (view, manage, hear), like a grant on each camera in the
group, including cameras added to it later.

The built-in group "All cameras" holds every camera and cannot be edited
or deleted. Groups are made on the Camera groups page or from cameras
selected on the Cameras page; roles and people are given groups, and roles
single cameras, on the Roles and Users pages (``/access/...`` below).

Changing a group or who holds it changes what many people reach at once,
so every write is superuser-only, audited, and drops the API-token caches.
Reading needs one of the permissions that administer access (roles.view,
users.view, cameras.assign); the group names for the Cameras page filter
need only cameras.view.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.auth import get_current_admin
from core.database import get_db
from core.permissions import RequireAnyPermission, RequirePersonPermission
from models import (
    Camera,
    CameraGroup,
    CameraGroupAccess,
    CameraGroupMember,
    Role,
    RoleCameraAccess,
    User,
)
from services import owner
from services.audit_service import audit_request
from services.camera_groups import ALL_KEY, ensure_all_group
from services.owner import is_admin as _is_admin

router = APIRouter(prefix="/camera-groups", tags=["camera-groups"])

_READ = RequireAnyPermission("roles.view", "users.view", "cameras.assign")


class GroupIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str | None = Field(None, max_length=255)
    camera_ids: list[int] = []


class GroupPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=255)
    camera_ids: list[int] | None = None


class Tiers(BaseModel):
    view: bool = False
    manage: bool = False
    hear: bool = False


class CameraIds(BaseModel):
    camera_ids: list[int] = Field(..., min_length=1)


class GroupTiers(Tiers):
    group_id: int


class CameraTiers(Tiers):
    camera_id: int


class RoleAccessIn(BaseModel):
    """Everything a role is given: groups and single cameras. Replaces what
    it held; a group or camera left out is taken from the role."""

    groups: list[GroupTiers] = []
    cameras: list[CameraTiers] = []


class UserAccessIn(BaseModel):
    """The camera groups a person is given (their single cameras are
    CameraPermission grants: routers/cameras). Replaces what they held."""

    groups: list[GroupTiers] = []


def _changed() -> None:
    from services import api_tokens

    # API tokens act with their owner's rights: drop their cached view.
    api_tokens.invalidate_caches()


def _group_or_404(db: Session, group_id: int) -> CameraGroup:
    group = db.get(CameraGroup, group_id)
    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera group not found")
    return group


def _editable_or_400(group: CameraGroup) -> CameraGroup:
    if group.key == ALL_KEY:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="All cameras is built in: it always holds every camera")
    return group


def _tiers_ok(t: Tiers) -> None:
    if t.hear and not t.view:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Hearing a camera needs seeing it: tick See too")


def _tiers(row) -> dict:
    return {"view": bool(row.can_view), "manage": bool(row.can_manage), "hear": bool(row.can_hear)}


def _live_camera_count(db: Session) -> int:
    return db.query(Camera.id).filter(Camera.deleted_at.is_(None)).count()


def _check_cameras(db: Session, ids: list[int]) -> list[int]:
    wanted = sorted(set(ids))
    found = {r[0] for r in db.query(Camera.id).filter(Camera.id.in_(wanted or [-1])).all()}
    if len(found) != len(wanted):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="One or more camera ids are invalid")
    return wanted


def _check_name(db: Session, name: str, group_id: int | None = None) -> str:
    name = name.strip()
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A group needs a name")
    q = db.query(CameraGroup).filter(CameraGroup.name == name)
    if group_id is not None:
        q = q.filter(CameraGroup.id != group_id)
    if q.first() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="A camera group with this name exists")
    return name


def _set_members(db: Session, group_id: int, camera_ids: list[int]) -> None:
    db.query(CameraGroupMember).filter(CameraGroupMember.group_id == group_id).delete()
    for cid in camera_ids:
        db.add(CameraGroupMember(group_id=group_id, camera_id=cid))


def _out(db: Session, group: CameraGroup) -> dict:
    builtin = group.key == ALL_KEY
    cams = [] if builtin else (
        db.query(Camera.id, Camera.name)
        .join(CameraGroupMember, CameraGroupMember.camera_id == Camera.id)
        .filter(CameraGroupMember.group_id == group.id, Camera.deleted_at.is_(None))
        .order_by(Camera.name).all())
    access = db.query(CameraGroupAccess).filter(CameraGroupAccess.group_id == group.id).all()
    roles = {r.id: r.name for r in db.query(Role).filter(
        Role.id.in_([a.role_id for a in access if a.role_id] or [-1])).all()}
    # A group given to the system administrator lists no one for it: the
    # account is nobody else's to see (services.owner), and holds every
    # camera anyway.
    users = {u.id: u.username for u in db.query(User).filter(
        User.id.in_([a.user_id for a in access if a.user_id] or [-1]),
        User.is_superuser.isnot(True)).all()}

    tiers = _tiers
    return {
        "id": group.id, "name": group.name, "description": group.description,
        "key": group.key, "builtin": builtin,
        "camera_count": _live_camera_count(db) if builtin else len(cams),
        "cameras": [{"id": c.id, "name": c.name} for c in cams],
        "roles": sorted(({"role_id": a.role_id, "role_name": roles.get(a.role_id, ""), **tiers(a)}
                         for a in access if a.role_id), key=lambda r: r["role_name"]),
        "users": sorted(({"user_id": a.user_id, "username": users.get(a.user_id, ""), **tiers(a)}
                         for a in access if a.user_id in users), key=lambda u: u["username"]),
    }


def _managed(db: Session, actor) -> set[int] | None:
    """Cameras ``actor`` manages, or None for the system administrator.
    Full access does not add cameras (D5): an administrator puts into
    groups, and gives, only cameras it manages itself, so it cannot widen
    its own cameras through a group, a role it holds, or another person."""
    from services.camera_scope import manageable_camera_ids

    return manageable_camera_ids(db, actor)


def _cap(db: Session, actor, camera_ids) -> None:
    scope = _managed(db, actor)
    if scope is None:
        return
    if set(camera_ids) - scope:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="You can only group or give cameras you manage yourself.")


def _group_cameras(db: Session, group_id: int) -> set[int]:
    group = db.get(CameraGroup, group_id)
    if group is not None and group.key == ALL_KEY:
        return {r[0] for r in db.query(Camera.id).filter(Camera.deleted_at.is_(None)).all()}
    return {r[0] for r in db.query(CameraGroupMember.camera_id)
            .filter(CameraGroupMember.group_id == group_id).all()}


def _not_yourself(current_user: User, user_id: int) -> None:
    """Administrators give each other camera groups, never themselves (D2)."""
    if user_id == current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="You cannot change your own camera access.")


@router.get("/")
def list_groups(db: Session = Depends(get_db), current_user: User = Depends(_READ)):
    """Every camera group with its cameras and who is given it, All cameras
    first. A superuser also gets every camera, for the group editor."""
    ensure_all_group(db)
    groups = db.query(CameraGroup).all()
    groups.sort(key=lambda g: (g.key != ALL_KEY, g.name.lower()))
    body: dict = {"groups": [_out(db, g) for g in groups]}
    if _is_admin(current_user):
        # The cameras the editor offers: an administrator's own (D5).
        scope = _managed(db, current_user)
        body["cameras"] = [
            {"id": c.id, "name": c.name, "location": c.location}
            for c in db.query(Camera.id, Camera.name, Camera.location)
            .filter(Camera.deleted_at.is_(None)).order_by(Camera.name).all()
            if scope is None or c.id in scope]
    return body


@router.get("/names")
def group_names(db: Session = Depends(get_db),
                current_user: User = Depends(RequirePersonPermission("cameras.view"))):
    """The groups for the Cameras page filter: each with how many of the
    caller's cameras it holds; groups holding none of them are left out
    (All cameras is always there). Names only, not who is given them."""
    from services.camera_scope import visible_camera_ids

    ensure_all_group(db)
    scope = visible_camera_ids(db, current_user)
    live = db.query(Camera.id).filter(Camera.deleted_at.is_(None))
    if scope is not None:
        live = live.filter(Camera.id.in_(scope or {-1}))
    mine = {r[0] for r in live.all()}
    out = []
    for g in db.query(CameraGroup).all():
        if g.key == ALL_KEY:
            count = len(mine)
        else:
            members = {r[0] for r in db.query(CameraGroupMember.camera_id)
                       .filter(CameraGroupMember.group_id == g.id).all()}
            count = len(members & mine)
            if count == 0:
                continue
        out.append({"id": g.id, "name": g.name, "key": g.key, "count": count})
    out.sort(key=lambda g: (g["key"] != ALL_KEY, g["name"].lower()))
    return {"groups": out}


@router.post("/", status_code=status.HTTP_201_CREATED)
def create_group(payload: GroupIn, request: Request, db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_admin)):
    name = _check_name(db, payload.name)
    cams = _check_cameras(db, payload.camera_ids)
    _cap(db, current_user, cams)
    group = CameraGroup(name=name, description=(payload.description or "").strip() or None)
    db.add(group)
    db.flush()
    _set_members(db, group.id, cams)
    db.commit()
    db.refresh(group)
    _changed()
    audit_request(db, request, action="camera_group.create", user_id=current_user.id,
                  entity_type="camera_group", entity_id=group.id,
                  details={"name": group.name, "camera_ids": cams})
    return _out(db, group)


@router.put("/{group_id}")
def update_group(group_id: int, payload: GroupPatch, request: Request,
                 db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_admin)):
    group = _editable_or_400(_group_or_404(db, group_id))
    details: dict = {"name": group.name}
    if payload.name is not None and payload.name.strip() != group.name:
        details["renamed_from"] = group.name
        group.name = _check_name(db, payload.name, group.id)
        details["name"] = group.name
    if payload.description is not None:
        group.description = payload.description.strip() or None
    if payload.camera_ids is not None:
        before = {r[0] for r in db.query(CameraGroupMember.camera_id)
                  .filter(CameraGroupMember.group_id == group.id).all()}
        after = set(_check_cameras(db, payload.camera_ids))
        _cap(db, current_user, after - before)
        scope = _managed(db, current_user)
        if scope is not None:
            # Cameras the administrator does not manage are not in its
            # editor: leaving them out of the list does not remove them.
            after |= before - scope
        _set_members(db, group.id, sorted(after))
        details["added"] = sorted(after - before)
        details["removed"] = sorted(before - after)
    db.commit()
    db.refresh(group)
    _changed()
    audit_request(db, request, action="camera_group.update", user_id=current_user.id,
                  entity_type="camera_group", entity_id=group.id, details=details)
    return _out(db, group)


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_group(group_id: int, request: Request, db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_admin)):
    group = _editable_or_400(_group_or_404(db, group_id))
    _cap(db, current_user, _group_cameras(db, group.id))
    name = group.name
    # Explicit, not only ON DELETE CASCADE: SQLite enforces foreign keys
    # only when asked to.
    db.query(CameraGroupAccess).filter(CameraGroupAccess.group_id == group.id).delete()
    db.query(CameraGroupMember).filter(CameraGroupMember.group_id == group.id).delete()
    db.delete(group)
    db.commit()
    _changed()
    audit_request(db, request, action="camera_group.delete", user_id=current_user.id,
                  entity_type="camera_group", entity_id=group_id, details={"name": name})


@router.post("/{group_id}/cameras")
def add_cameras(group_id: int, payload: CameraIds, request: Request,
                db: Session = Depends(get_db),
                current_user: User = Depends(get_current_admin)):
    """Add cameras to a group (the Cameras page's "Add to group"); ones
    already in it are left as they are."""
    group = _editable_or_400(_group_or_404(db, group_id))
    wanted = set(_check_cameras(db, payload.camera_ids))
    have = {r[0] for r in db.query(CameraGroupMember.camera_id)
            .filter(CameraGroupMember.group_id == group.id).all()}
    added = sorted(wanted - have)
    _cap(db, current_user, added)
    for cid in added:
        db.add(CameraGroupMember(group_id=group.id, camera_id=cid))
    db.commit()
    if added:
        _changed()
        audit_request(db, request, action="camera_group.update", user_id=current_user.id,
                      entity_type="camera_group", entity_id=group.id,
                      details={"name": group.name, "added": added, "removed": []})
    return _out(db, group)


def _set_access(db: Session, request: Request, actor: User, group: CameraGroup, tiers: Tiers,
                *, role_id: int | None = None, user_id: int | None = None) -> dict:
    _tiers_ok(tiers)
    q = db.query(CameraGroupAccess).filter(CameraGroupAccess.group_id == group.id)
    q = q.filter(CameraGroupAccess.role_id == role_id) if role_id is not None else \
        q.filter(CameraGroupAccess.user_id == user_id)
    row = q.first()
    before = ({"view": bool(row.can_view), "manage": bool(row.can_manage),
               "hear": bool(row.can_hear)} if row else {"view": False, "manage": False, "hear": False})
    after = tiers.model_dump()
    if any(after[k] and not before[k] for k in after):
        _cap(db, actor, _group_cameras(db, group.id))
    if not any(after.values()):
        if row is not None:
            db.delete(row)
    else:
        if row is None:
            row = CameraGroupAccess(group_id=group.id, role_id=role_id, user_id=user_id)
            db.add(row)
        row.can_view, row.can_manage, row.can_hear = tiers.view, tiers.manage, tiers.hear
    db.commit()
    if after != before:
        _changed()
        audit_request(db, request, action="camera_group.access", user_id=actor.id,
                      entity_type="camera_group", entity_id=group.id,
                      details={"group": group.name, "role_id": role_id, "user_id": user_id,
                               "from": before, "to": after})
    return _out(db, group)


# --- What one role or person is given (the Roles and Users pages) ---------

def _group_rows(db: Session, *, role_id: int | None = None, user_id: int | None = None):
    q = (db.query(CameraGroupAccess, CameraGroup)
         .join(CameraGroup, CameraGroup.id == CameraGroupAccess.group_id))
    q = q.filter(CameraGroupAccess.role_id == role_id) if role_id is not None else \
        q.filter(CameraGroupAccess.user_id == user_id)
    rows = q.all()
    rows.sort(key=lambda r: (r[1].key != ALL_KEY, r[1].name.lower()))
    return [{"group_id": g.id, "name": g.name, "key": g.key,
             "camera_count": _live_camera_count(db) if g.key == ALL_KEY else
             db.query(CameraGroupMember).join(Camera, Camera.id == CameraGroupMember.camera_id)
             .filter(CameraGroupMember.group_id == g.id, Camera.deleted_at.is_(None)).count(),
             "expires_at": a.expires_at.isoformat() if a.expires_at else None, **_tiers(a)}
            for a, g in rows]


def _role_cameras(db: Session, role_id: int) -> list[dict]:
    rows = (db.query(RoleCameraAccess, Camera)
            .join(Camera, Camera.id == RoleCameraAccess.camera_id)
            .filter(RoleCameraAccess.role_id == role_id, Camera.deleted_at.is_(None))
            .order_by(Camera.name).all())
    return [{"camera_id": c.id, "name": c.name, **_tiers(a)} for a, c in rows]


def _role_access(db: Session, role: Role) -> dict:
    return {"role_id": role.id, "role_name": role.name,
            "groups": _group_rows(db, role_id=role.id), "cameras": _role_cameras(db, role.id)}


def _replace_groups(db: Session, actor, wanted: list[GroupTiers], *, role_id: int | None = None,
                    user_id: int | None = None) -> tuple[dict, dict]:
    """Make the holder's group rows exactly ``wanted`` (all-false tiers =
    not given). Rows that stay keep their expiry. Returns before/after."""
    by_group: dict[int, GroupTiers] = {}
    for g in wanted:
        _tiers_ok(g)
        if g.view or g.manage or g.hear:
            by_group[g.group_id] = g
    known = {r[0] for r in db.query(CameraGroup.id)
             .filter(CameraGroup.id.in_(list(by_group) or [-1])).all()}
    if known != set(by_group):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="One or more camera groups do not exist")
    q = db.query(CameraGroupAccess)
    q = q.filter(CameraGroupAccess.role_id == role_id) if role_id is not None else \
        q.filter(CameraGroupAccess.user_id == user_id)
    rows = q.all()
    # Checked before anything changes: a pending grant to the actor's own
    # role would otherwise already count as one of its cameras.
    had = {row.group_id: _tiers(row) for row in rows}
    for gid, g in by_group.items():
        was = had.get(gid) or {}
        if any(v and not was.get(k) for k, v in
               {"view": g.view, "manage": g.manage, "hear": g.hear}.items()):
            _cap(db, actor, _group_cameras(db, gid))
    before, after = {}, {}
    for row in rows:
        before[row.group_id] = _tiers(row)
        g = by_group.get(row.group_id)
        if g is None:
            db.delete(row)
        else:
            row.can_view, row.can_manage, row.can_hear = g.view, g.manage, g.hear
    for gid, g in by_group.items():
        after[gid] = {"view": g.view, "manage": g.manage, "hear": g.hear}
        if gid not in before:
            db.add(CameraGroupAccess(group_id=gid, role_id=role_id, user_id=user_id,
                                     can_view=g.view, can_manage=g.manage, can_hear=g.hear))
    return before, after


@router.get("/access/roles/{role_id}")
def get_role_access(role_id: int, db: Session = Depends(get_db),
                    current_user: User = Depends(_READ)):
    """The camera groups and single cameras role ``role_id`` is given."""
    role = db.get(Role, role_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
    ensure_all_group(db)
    return _role_access(db, role)


@router.put("/access/roles/{role_id}")
def set_role_access_all(role_id: int, payload: RoleAccessIn, request: Request,
                        db: Session = Depends(get_db),
                        current_user: User = Depends(get_current_admin)):
    """Set everything role ``role_id`` is given: its camera groups and its
    single cameras. What is left out is taken from the role."""
    role = db.get(Role, role_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
    cams: dict[int, CameraTiers] = {}
    for c in payload.cameras:
        _tiers_ok(c)
        if c.view or c.manage or c.hear:
            cams[c.camera_id] = c
    _check_cameras(db, list(cams))
    had = {row.camera_id: _tiers(row) for row in
           db.query(RoleCameraAccess).filter(RoleCameraAccess.role_id == role.id).all()}
    _cap(db, current_user, [cid for cid, c in cams.items()
                            if any(v and not (had.get(cid) or {}).get(k) for k, v in
                                   {"view": c.view, "manage": c.manage, "hear": c.hear}.items())])
    groups_before, groups_after = _replace_groups(db, current_user, payload.groups,
                                                  role_id=role.id)
    cams_before: dict[int, dict] = {}
    for row in db.query(RoleCameraAccess).filter(RoleCameraAccess.role_id == role.id).all():
        cams_before[row.camera_id] = _tiers(row)
        c = cams.get(row.camera_id)
        if c is None:
            db.delete(row)
        else:
            row.can_view, row.can_manage, row.can_hear = c.view, c.manage, c.hear
    for cid, c in cams.items():
        if cid not in cams_before:
            db.add(RoleCameraAccess(role_id=role.id, camera_id=cid, can_view=c.view,
                                    can_manage=c.manage, can_hear=c.hear))
    cams_after = {cid: {"view": c.view, "manage": c.manage, "hear": c.hear}
                  for cid, c in cams.items()}
    db.commit()
    if (groups_before, cams_before) != (groups_after, cams_after):
        _changed()
        audit_request(db, request, action="role.camera_access", user_id=current_user.id,
                      entity_type="role", entity_id=role.id,
                      details={"name": role.name,
                               "groups": {"from": groups_before, "to": groups_after},
                               "cameras": {"from": cams_before, "to": cams_after}})
    return _role_access(db, role)


def _user_access(db: Session, user: User) -> dict:
    from services.camera_groups import role_ids_of

    roles = db.query(Role).filter(Role.id.in_(role_ids_of(user) or [-1])).order_by(Role.name).all()
    return {
        "user_id": user.id, "username": user.username,
        "groups": _group_rows(db, user_id=user.id),
        # What their roles give them, shown beside their own (not editable
        # here: it belongs to the role).
        "from_roles": [{"role_id": r.id, "role_name": r.name,
                        "groups": _group_rows(db, role_id=r.id),
                        "cameras": _role_cameras(db, r.id)} for r in roles],
    }


@router.get("/access/users/{user_id}")
def get_user_access(user_id: int, db: Session = Depends(get_db),
                    current_user: User = Depends(_READ)):
    """The camera groups person ``user_id`` is given, and what their roles
    give them."""
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    owner.guard_target(current_user, user, self_ok=True)
    ensure_all_group(db)
    return _user_access(db, user)


@router.put("/access/users/{user_id}")
def set_user_access_all(user_id: int, payload: UserAccessIn, request: Request,
                        db: Session = Depends(get_db),
                        current_user: User = Depends(get_current_admin)):
    """Set the camera groups person ``user_id`` is given. What is left out
    is taken from them."""
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    owner.guard_target(current_user, user)
    _not_yourself(current_user, user.id)
    before, after = _replace_groups(db, current_user, payload.groups, user_id=user.id)
    db.commit()
    if before != after:
        _changed()
        audit_request(db, request, action="user.camera_groups", user_id=current_user.id,
                      entity_type="user", entity_id=user.id,
                      details={"username": user.username, "from": before, "to": after})
    db.refresh(user)
    return _user_access(db, user)


# Registered after /access/...: FastAPI matches routes in order, and
# "/access/roles/5" would otherwise read as group "access".
@router.put("/{group_id}/roles/{role_id}")
def set_role_access(group_id: int, role_id: int, tiers: Tiers, request: Request,
                    db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_admin)):
    """The tiers role ``role_id`` holds on every camera of the group (all
    false takes the group from the role)."""
    group = _group_or_404(db, group_id)
    if db.get(Role, role_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
    return _set_access(db, request, current_user, group, tiers, role_id=role_id)


@router.put("/{group_id}/users/{user_id}")
def set_user_access(group_id: int, user_id: int, tiers: Tiers, request: Request,
                    db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_admin)):
    """The tiers person ``user_id`` holds on every camera of the group (all
    false takes the group from them)."""
    group = _group_or_404(db, group_id)
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    owner.guard_target(current_user, target)
    _not_yourself(current_user, user_id)
    return _set_access(db, request, current_user, group, tiers, user_id=user_id)

