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
Permissions router: the permission catalogue and what each role holds.

Permissions are defined in code (core.permission_catalogue); the API no
longer creates or renames them. A row that an administrator created through
the old API, and that OpenNVR does not use, is listed as ``custom`` and can
only be deleted. Reading the catalogue and a role's permissions needs
``roles.view`` (or ``roles.manage``, ``permissions.manage``, ``users.manage``);
setting a role's permissions needs ``permissions.manage``; both are open to
a non-superuser only under delegated administration (services/delegation).
Deleting a custom row stays superuser-only.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from core.auth import get_current_admin
from core.database import get_db
from core.permission_catalogue import WILDCARD, is_builtin
from models import Permission, Role, RolePermission
from schemas import (
    PermissionCreate,
    PermissionList,
    PermissionResponse,
    PermissionUpdate,
    RolePermissionsSet,
)
from services import delegation
from services.audit_service import audit_request
from services.delegation import RequireDelegated

router = APIRouter(prefix="/permissions", tags=["permissions"])

_DEFINED_BY_OPENNVR = ("Permissions are defined by OpenNVR and cannot be created or "
                       "renamed. Give a role the permissions it needs instead.")

#: The built-in role that holds full_access on every install.
ADMIN_ROLE = "admin"


@router.get("/", response_model=PermissionList)
async def list_permissions(
    skip: int = 0,
    limit: int = 200,
    db: Session = Depends(get_db),
    current_user=Depends(RequireDelegated("roles.view", "roles.manage", "permissions.manage",
                                          "users.manage")),
):
    perms: list[Permission] = (db.query(Permission).order_by(Permission.name)
                               .offset(skip).limit(limit).all())
    total: int = db.query(Permission).count()
    return PermissionList(permissions=perms, total=total)


@router.post(
    "/", response_model=PermissionResponse, status_code=status.HTTP_201_CREATED
)
async def create_permission(
    payload: PermissionCreate,
    current_user=Depends(get_current_admin),
):
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_DEFINED_BY_OPENNVR)


@router.put("/{permission_id}", response_model=PermissionResponse)
async def update_permission(
    permission_id: int,
    payload: PermissionUpdate,
    current_user=Depends(get_current_admin),
):
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_DEFINED_BY_OPENNVR)


@router.delete("/{permission_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_permission(
    permission_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin),
):
    """Delete a custom permission row (one OpenNVR does not use)."""
    perm = db.query(Permission).filter(Permission.id == permission_id).first()
    if not perm:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Permission not found"
        )
    if is_builtin(perm.name):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"{perm.name} is defined by OpenNVR and cannot be deleted.")
    name = perm.name
    # Deleting a permission will cascade delete RolePermission rows due to model config
    db.delete(perm)
    db.commit()
    _rbac_changed()
    audit_request(db, request, action="permission.delete", user_id=current_user.id,
                  entity_type="permission", entity_id=permission_id,
                  details={"name": name})
    return None


@router.get("/roles/{role_id}", response_model=PermissionList)
async def list_role_permissions(
    role_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(RequireDelegated("roles.view", "roles.manage", "permissions.manage",
                                          "users.manage")),
):
    role = db.query(Role).filter(Role.id == role_id).first()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Role not found"
        )
    # role.permissions via relationship
    perms: list[Permission] = role.permissions
    return PermissionList(permissions=perms, total=len(perms))


@router.put("/roles/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def set_role_permissions(
    role_id: int,
    payload: RolePermissionsSet,
    request: Request,
    db: Session = Depends(get_db),
    current_user=Depends(RequireDelegated("permissions.manage")),
):
    role = db.query(Role).filter(Role.id == role_id).first()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Role not found"
        )
    from core.roles import LOCKED_MESSAGE, is_builtin

    if is_builtin(role):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=LOCKED_MESSAGE)
    wanted = set(payload.permission_ids or [])
    found = {p.id: p.name for p in
             db.query(Permission).filter(Permission.id.in_(wanted or {-1})).all()}
    if len(found) != len(wanted):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="One or more permission IDs are invalid",
        )
    before = {rp.permission.name for rp in
              db.query(RolePermission).filter(RolePermission.role_id == role_id).all()
              if rp.permission is not None}
    after = set(found.values())
    delegation.check_role_permissions(db, current_user, role, after)
    if role.name == ADMIN_ROLE and WILDCARD in before and WILDCARD not in after:
        # Without it no one but a superuser administers anything, and the
        # admin role's holders lose every ability at once.
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="The admin role always keeps full_access.")
    db.query(RolePermission).filter(RolePermission.role_id == role_id).delete()
    for pid in sorted(wanted):
        db.add(RolePermission(role_id=role_id, permission_id=pid))
    db.commit()
    _rbac_changed()
    if before != after:
        audit_request(db, request, action="role.permissions_set", user_id=current_user.id,
                      entity_type="role", entity_id=role_id,
                      details={"role": role.name,
                               "added": sorted(after - before),
                               "removed": sorted(before - after)})
    return None


@router.get("/enforcement-migrations")
async def list_enforcement_migrations(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin),
):
    """What each enforcement migration gave or took on this site
    (services.enforcement_migrations), newest first."""
    from services.enforcement_migrations import listing

    return {"migrations": listing(db)}


@router.post("/enforcement-migrations/{migration_id}/revert")
async def revert_enforcement_migration(
    migration_id: str,
    request: Request,
    change: int | None = None,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin),
):
    """Undo one change of an enforcement migration (``?change=<n>``), or all
    of its changes not yet undone. Only what the migration did is undone,
    and only while it is still as the migration left it."""
    from core.roles import LOCKED_MESSAGE
    from services.enforcement_migrations import BuiltInRole, NotFound, revert

    try:
        undone = revert(db, migration_id, change, actor_id=current_user.id)
    except NotFound:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="No such migration or change") from None
    except BuiltInRole:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail=LOCKED_MESSAGE) from None
    if undone:
        audit_request(db, request, action="permission.migration_reverted",
                      user_id=current_user.id, entity_type="enforcement_migration",
                      entity_id=migration_id,
                      details={"changes": [{k: c.get(k) for k in
                                            ("n", "kind", "role", "user", "permission",
                                             "revert_skipped") if c.get(k) is not None}
                                           for c in undone]})
    return {"undone": undone}


def _rbac_changed() -> None:
    """What any RBAC write must do: API tokens act with their owner's rights,
    so their cached view of those rights goes."""
    from services import api_tokens

    api_tokens.invalidate_caches()
