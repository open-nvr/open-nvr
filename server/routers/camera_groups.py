# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Camera groups (RBAC P6-1): named sets of cameras that roles and people
reach per tier (view, manage, hear), like a grant on each camera in the
group, including cameras added to it later.

Changing a group changes what many people reach at once, so every write is
superuser-only (as a role's every-camera tiers are), audited, and drops the
API-token caches. Reading needs one of the permissions that administer
access (roles.view, users.view, cameras.assign).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.auth import get_current_superuser
from core.database import get_db
from core.permissions import RequireAnyPermission
from models import Camera, CameraGroup, CameraGroupAccess, CameraGroupMember, Role, User
from services.audit_service import audit_request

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


def _changed() -> None:
    from services import api_tokens

    # API tokens act with their owner's rights: drop their cached view.
    api_tokens.invalidate_caches()


def _group_or_404(db: Session, group_id: int) -> CameraGroup:
    group = db.get(CameraGroup, group_id)
    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera group not found")
    return group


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
    cams = (db.query(Camera.id, Camera.name)
            .join(CameraGroupMember, CameraGroupMember.camera_id == Camera.id)
            .filter(CameraGroupMember.group_id == group.id).order_by(Camera.name).all())
    access = db.query(CameraGroupAccess).filter(CameraGroupAccess.group_id == group.id).all()
    roles = {r.id: r.name for r in db.query(Role).filter(
        Role.id.in_([a.role_id for a in access if a.role_id] or [-1])).all()}
    users = {u.id: u.username for u in db.query(User).filter(
        User.id.in_([a.user_id for a in access if a.user_id] or [-1])).all()}

    def tiers(a):
        return {"view": bool(a.can_view), "manage": bool(a.can_manage), "hear": bool(a.can_hear)}

    return {
        "id": group.id, "name": group.name, "description": group.description,
        "cameras": [{"id": c.id, "name": c.name} for c in cams],
        "roles": sorted(({"role_id": a.role_id, "role_name": roles.get(a.role_id, ""), **tiers(a)}
                         for a in access if a.role_id), key=lambda r: r["role_name"]),
        "users": sorted(({"user_id": a.user_id, "username": users.get(a.user_id, ""), **tiers(a)}
                         for a in access if a.user_id), key=lambda u: u["username"]),
    }


@router.get("/")
def list_groups(db: Session = Depends(get_db), current_user: User = Depends(_READ)):
    """Every camera group with its cameras and who is given it. A superuser
    also gets every camera, for the group editor."""
    groups = db.query(CameraGroup).order_by(CameraGroup.name).all()
    body: dict = {"groups": [_out(db, g) for g in groups]}
    if current_user.is_superuser:
        body["cameras"] = [{"id": c.id, "name": c.name} for c in db.query(Camera.id, Camera.name)
                           .filter(Camera.deleted_at.is_(None)).order_by(Camera.name).all()]
    return body


@router.post("/", status_code=status.HTTP_201_CREATED)
def create_group(payload: GroupIn, request: Request, db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_superuser)):
    name = _check_name(db, payload.name)
    cams = _check_cameras(db, payload.camera_ids)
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
                 current_user: User = Depends(get_current_superuser)):
    group = _group_or_404(db, group_id)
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
                 current_user: User = Depends(get_current_superuser)):
    group = _group_or_404(db, group_id)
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


def _set_access(db: Session, request: Request, actor: User, group: CameraGroup, tiers: Tiers,
                *, role_id: int | None = None, user_id: int | None = None) -> dict:
    if tiers.hear and not tiers.view:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Hearing a camera needs seeing it: tick See too")
    q = db.query(CameraGroupAccess).filter(CameraGroupAccess.group_id == group.id)
    q = q.filter(CameraGroupAccess.role_id == role_id) if role_id is not None else \
        q.filter(CameraGroupAccess.user_id == user_id)
    row = q.first()
    before = ({"view": bool(row.can_view), "manage": bool(row.can_manage),
               "hear": bool(row.can_hear)} if row else {"view": False, "manage": False, "hear": False})
    after = tiers.model_dump()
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


@router.put("/{group_id}/roles/{role_id}")
def set_role_access(group_id: int, role_id: int, tiers: Tiers, request: Request,
                    db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_superuser)):
    """The tiers role ``role_id`` holds on every camera of the group (all
    false takes the group from the role)."""
    group = _group_or_404(db, group_id)
    if db.get(Role, role_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
    return _set_access(db, request, current_user, group, tiers, role_id=role_id)


@router.put("/{group_id}/users/{user_id}")
def set_user_access(group_id: int, user_id: int, tiers: Tiers, request: Request,
                    db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_superuser)):
    """The tiers person ``user_id`` holds on every camera of the group (all
    false takes the group from them)."""
    group = _group_or_404(db, group_id)
    if db.get(User, user_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return _set_access(db, request, current_user, group, tiers, user_id=user_id)
