# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The switch for delegated administration (services.delegation).

Superuser-only. Off on every site until a superuser turns it on, having
seen who already holds an all-access role: those people become real
administrators when it is on.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.auth import get_current_superuser
from core.database import get_db
from services import delegation
from services.audit_service import audit_request

router = APIRouter(prefix="/admin/delegation", tags=["users"])


class DelegationSwitch(BaseModel):
    enabled: bool


def _view(db: Session) -> dict:
    return {
        "enabled": delegation.enabled(db),
        "all_access_people": [{"id": u.id, "username": u.username,
                               "role": u.role_name, "single_sign_on": bool(u.oidc_subject)}
                              for u in delegation.all_access_people(db)],
        # Hold users.*, roles.* or permissions.manage without full access:
        # those names start acting when this is on.
        "administering_people": [{"id": u.id, "username": u.username, "role": u.role_name,
                                  "permissions": names}
                                 for u, names in delegation.administering_people(db)],
    }


@router.get("")
def get_delegation(db: Session = Depends(get_db), _=Depends(get_current_superuser)):
    return _view(db)


@router.put("")
def put_delegation(body: DelegationSwitch, request: Request, db: Session = Depends(get_db),
                   current_user=Depends(get_current_superuser)):
    before = delegation.enabled(db)
    delegation.set_enabled(db, body.enabled)
    if before != body.enabled:
        audit_request(db, request, action="delegation.set", user_id=current_user.id,
                      entity_type="setting", entity_id=delegation.SETTING_KEY,
                      details={"enabled": body.enabled,
                               "all_access_people": [u.username for u in
                                                     delegation.all_access_people(db)],
                               "administering_people": [u.username for u, _ in
                                                        delegation.administering_people(db)]})
    return _view(db)
