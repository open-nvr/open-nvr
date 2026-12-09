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
from sqlalchemy.orm import Session

from core.auth import get_current_superuser
from core.database import get_db
from models import Role, User
from schemas import RoleCameras, RoleCreate, RoleList, RoleResponse, RoleUpdate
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
    role = Role(name=payload.name, description=payload.description)
    db.add(role)
    db.commit()
    db.refresh(role)
    audit_request(db, request, action="role.create", user_id=current_user.id,
                  entity_type="role", entity_id=role.id, details={"name": role.name})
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
        # A built-in role keeps its key, so code and single sign-on maps
        # that use the key or the id still find it.
        audit_request(db, request, action="role.rename", user_id=current_user.id,
                      entity_type="role", entity_id=role.id,
                      details={"from": old_name, "to": role.name, "key": role.key})
    return role


@router.put("/{role_id}/cameras", response_model=RoleResponse)
async def set_role_cameras(
    role_id: int,
    payload: RoleCameras,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_superuser),
):
    """Which tiers the role holds on EVERY camera, including ones added
    later (superuser only): like a grant on each. The permission for the
    action (live.view, cameras.manage, ...) still comes from the role."""
    role = db.query(Role).filter(Role.id == role_id).first()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Role not found"
        )
    before = {t: bool(getattr(role, f"all_cameras_{t}")) for t in ("view", "manage", "hear")}
    after = {"view": payload.view, "manage": payload.manage, "hear": payload.hear}
    for tier, on in after.items():
        setattr(role, f"all_cameras_{tier}", on)
    db.commit()
    db.refresh(role)
    if after != before:
        from services import api_tokens

        # API tokens act with their owner's rights: drop their cached view.
        api_tokens.invalidate_caches()
        audit_request(db, request, action="role.cameras", user_id=current_user.id,
                      entity_type="role", entity_id=role.id,
                      details={"name": role.name, "from": before, "to": after})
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
            detail="Built-in roles cannot be deleted; rename the role instead.",
        )
    delegation.check_role_editable(db, current_user, role, renaming=True)
    # Prevent deleting if any users hold it, as their primary role or an
    # extra one (#1154 step 6): deleting it would silently take permissions.
    from services.user_roles import users_holding

    assigned_count = users_holding(db, role_id)
    if assigned_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete role assigned to users",
        )
    name = role.name
    db.delete(role)
    db.commit()
    audit_request(db, request, action="role.delete", user_id=current_user.id,
                  entity_type="role", entity_id=role_id, details={"name": name})
    return None
