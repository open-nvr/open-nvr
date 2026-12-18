# Copyright (c) 2026 OpenNVR
# This file is part of OpenNVR.
# 
# OpenNVR is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# 
# OpenNVR is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
# 
# You should have received a copy of the GNU Affero General Public License
# along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.

"""
Roles router for listing and retrieving roles.
Primarily used by admin UI to populate role selectors.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.database import get_db
from core.roles import LOCKED_MESSAGE, is_builtin
from models import Role, User
from schemas import RoleCreate, RoleList, RoleResponse, RoleUpdate
from services import delegation
from services.audit_service import audit_request
from services.delegation import RequireDelegated

router = APIRouter(prefix="/roles", tags=["roles"])

# A superuser, or (delegated administration on, services/delegation.py) a
# holder of the permission. Reading roles is also open to users.manage, who
# picks a role for a person.
_VIEW = RequireDelegated("roles.view", "roles.manage", "users.manage")
_MANAGE = RequireDelegated("roles.manage")


@router.get("/", response_model=RoleList)
async def list_roles(
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user: User = Depends(_VIEW),
):
    """Return a paginated list of roles (superuser, or delegated)."""
    roles: list[Role] = db.query(Role).offset(skip).limit(limit).all()
    total: int = db.query(Role).count()
    # Pydantic will convert ORM objects via from_attributes
    return RoleList(roles=roles, total=total)


@router.get("/{role_id}", response_model=RoleResponse)
async def get_role(
    role_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(_VIEW),
):
    """Return a single role by ID (superuser, or delegated)."""
    role = db.query(Role).filter(Role.id == role_id).first()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Role not found"
        )
    return role


class RoleOverlapRequest(BaseModel):
    role_ids: list[int] = Field(default_factory=list, max_length=50)


class RoleOverlapItem(BaseModel):
    role_id: int
    covered_by: list[str]


class RoleOverlapResponse(BaseModel):
    redundant: list[RoleOverlapItem]


@router.post("/overlap", response_model=RoleOverlapResponse)
async def role_overlap(
    payload: RoleOverlapRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(_VIEW),
):
    """Which of these roles, held together by one person, add nothing over
    the others (no permission or camera access they lack). The user dialog
    uses it to say so next to a role."""
    from services.user_roles import redundant_roles

    return RoleOverlapResponse(redundant=redundant_roles(db, payload.role_ids))


@router.post("/", response_model=RoleResponse, status_code=status.HTTP_201_CREATED)
async def create_role(
    payload: RoleCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(_MANAGE),
):
    """Create a new role (superuser, or delegated)."""
    existing = db.query(Role).filter(Role.name == payload.name).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Role name already exists"
        )
    source = None
    if payload.copy_from is not None:
        source = db.query(Role).filter(Role.id == payload.copy_from).first()
        if source is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                                detail="The role to copy was not found")
    role = Role(name=payload.name, description=payload.description)
    db.add(role)
    db.flush()
    copied: list[str] = []
    if source is not None:
        from models import RolePermission

        rows = db.query(RolePermission).filter(RolePermission.role_id == source.id).all()
        copied = sorted({rp.permission.name for rp in rows if rp.permission is not None})
        # Only what the actor may give: a delegated administrator copies
        # no permission they do not hold themselves.
        delegation.check_role_permissions(db, current_user, role, set(copied))
        for rp in rows:
            db.add(RolePermission(role_id=role.id, permission_id=rp.permission_id))
    db.commit()
    db.refresh(role)
    details = {"name": role.name}
    if source is not None:
        details.update(copied_from=source.name, permissions=copied)
    audit_request(db, request, action="role.create", user_id=current_user.id,
                  entity_type="role", entity_id=role.id, details=details)
    if source is not None:
        from services import api_tokens

        api_tokens.invalidate_caches()
    return role


@router.put("/{role_id}", response_model=RoleResponse)
async def update_role(
    role_id: int,
    payload: RoleUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(_MANAGE),
):
    """Update an existing role (superuser, or delegated)."""
    role = db.query(Role).filter(Role.id == role_id).first()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Role not found"
        )
    if is_builtin(role):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=LOCKED_MESSAGE)
    old_name = role.name
    delegation.check_role_editable(
        db, current_user, role, renaming=bool(payload.name and payload.name != role.name))
    # If renaming, ensure unique
    if payload.name and payload.name != role.name:
        exists = db.query(Role).filter(Role.name == payload.name).first()
        if exists:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Role name already exists",
            )
        role.name = payload.name
    if payload.description is not None:
        role.description = payload.description
    db.commit()
    db.refresh(role)
    if role.name != old_name:
        audit_request(db, request, action="role.rename", user_id=current_user.id,
                      entity_type="role", entity_id=role.id,
                      details={"from": old_name, "to": role.name, "key": role.key})
    return role


@router.delete("/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_role(
    role_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(_MANAGE),
):
    """Delete a role (superuser, or delegated). Prevent deletion if assigned to any user."""
    role = db.query(Role).filter(Role.id == role_id).first()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Role not found"
        )
    if role.key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Built-in roles cannot be deleted.",
        )
    delegation.check_role_editable(db, current_user, role, renaming=True)
    # Prevent deleting if any users hold it, as their primary role or an
    # extra one (#1154 step 6): deleting it would silently take permissions.
    from services.user_roles import release_superusers, users_holding

    assigned_count = users_holding(db, role_id)
    if assigned_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete role assigned to users",
        )
    name = role.name
    # The system administrator's roles change nothing it may do, and an
    # administrator who sees nobody holding the role may delete it.
    release_superusers(db, role_id)
    # Its camera groups and cameras: explicit, as SQLite enforces ON
    # DELETE CASCADE only when asked to.
    from models import CameraGroupAccess, RoleCameraAccess

    db.query(CameraGroupAccess).filter(CameraGroupAccess.role_id == role_id).delete()
    db.query(RoleCameraAccess).filter(RoleCameraAccess.role_id == role_id).delete()
    db.delete(role)
    db.commit()
    audit_request(db, request, action="role.delete", user_id=current_user.id,
                  entity_type="role", entity_id=role_id, details={"name": name})
    return None
