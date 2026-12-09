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

from typing import TypeVar

from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session

from core.auth import get_current_active_user
from core.database import get_db
from models import Camera, User

T = TypeVar("T")


class PermissionChecker:
    """
    Reusable dependency for checking ownership and permissions.
    Reduces code duplication in routers.
    """

    def __init__(self, model_class: type[T], ownership_field: str = "owner_id"):
        self.model_class = model_class
        self.ownership_field = ownership_field

    def check(self, resource_id: int, current_user: User, db: Session) -> T:
        resource = (
            db.query(self.model_class)
            .filter(self.model_class.id == resource_id)
            .first()
        )

        if not resource:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{self.model_class.__name__} not found",
            )

        # An API token is judged by its OWNER's rights (a token of an admin
        # reaches the cameras the admin can), narrowed to its allow-list.
        # The token's scopes are checked separately (RequirePermission).
        from services.api_tokens import is_token_principal

        subject = current_user
        if is_token_principal(current_user):
            allow = current_user.camera_ids
            if allow is not None and resource_id not in allow:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This API token is not allowed to use that camera",
                )
            subject = current_user.user

        # Superuser bypass
        if subject.is_superuser:
            return resource

        # Check ownership
        if getattr(resource, self.ownership_field) != subject.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions"
            )

        return resource


# Specific dependency for Camera (matches "camera_id" path parameter)
def get_camera_or_403(
    camera_id: int,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> Camera:
    checker = PermissionChecker(Camera)
    camera = checker.check(camera_id, current_user, db)
    # A soft-deleted (binned) camera is dead to every per-camera endpoint that
    # goes through this dependency — edit, delete, permissions, PTZ, snapshot.
    # Only the bin's own endpoints (which do their own lookup) may touch it.
    if camera.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Camera not found",
        )
    return camera


class RequireCamera:
    """Dependency: the ``camera_id`` path parameter's camera, if the caller
    reaches it at ``tier`` (services.camera_scope.require_camera). Pair it
    with ``RequirePermission`` for the action: both layers apply.

        camera: Camera = Depends(RequireCamera("manage"))
    """

    def __init__(self, tier: str = "view", *, include_binned: bool = False):
        from services.camera_scope import TIERS

        if tier not in TIERS:
            raise ValueError(f"unknown camera tier {tier!r}")
        self.tier = tier
        self.include_binned = include_binned
        self.__name__ = f"require_camera[{tier}]"

    def __call__(
        self,
        camera_id: int,
        current_user: User = Depends(get_current_active_user),
        db: Session = Depends(get_db),
    ) -> Camera:
        from services.camera_scope import require_camera

        return require_camera(db, current_user, camera_id, self.tier,
                              include_binned=self.include_binned)


def user_has_permission(user: User, permission_name: str) -> bool:
    """True if ``user`` holds ``permission_name``. Superusers and roles with the
    ``full_access`` wildcard hold every permission; otherwise the named
    permission must be on the user's role.

    For an API token (HA-101) the permission must be in the token's scopes
    AND held by its owner.
    """
    from core.permission_rule import holds
    from services.api_tokens import is_token_principal, token_has_permission

    if is_token_principal(user):
        return token_has_permission(user, permission_name)
    return holds(user, permission_name)


class RequirePermission:
    """FastAPI dependency factory gating a route on a named RBAC permission.

    Usage: ``user = Depends(RequirePermission("apps.install"))``.
    Returns the authenticated User, or 403 if the permission is absent
    (401 first if unauthenticated).
    """

    def __init__(self, permission_name: str):
        self.permission_name = permission_name
        # __name__ so FastAPI (and tests) introspect it like a plain function.
        self.__name__ = f"require_permission[{permission_name}]"

    def __call__(
        self,
        current_user: User = Depends(get_current_active_user),
    ) -> User:
        if not user_has_permission(current_user, self.permission_name):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Requires the '{self.permission_name}' permission"
                ),
            )
        return current_user

class RequirePersonPermission(RequirePermission):
    """Like :class:`RequirePermission`, for people only. An API token passes
    through: tokens reach a route only through ``TOKEN_ROUTES``, which names
    the scope each one needs, so a new person-side name (``search.view``)
    does not strand the tokens Home Assistant already holds."""

    def __call__(
        self,
        current_user: User = Depends(get_current_active_user),
    ) -> User:
        from services.api_tokens import is_token_principal

        if is_token_principal(current_user):
            return current_user
        return super().__call__(current_user)


class RequireAnyPermission(RequirePermission):
    """Like :class:`RequirePermission`, but any one of ``names`` will do.

    For a read two areas share, such as the AI capabilities the app
    catalogue shows (``ai.view`` or ``apps.view``)."""

    def __init__(self, *names: str):
        super().__init__("|".join(names))
        self.names = names

    def __call__(
        self,
        current_user: User = Depends(get_current_active_user),
    ) -> User:
        if not any(user_has_permission(current_user, n) for n in self.names):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Requires one of: " + ", ".join(f"'{n}'" for n in self.names),
            )
        return current_user
