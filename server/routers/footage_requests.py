# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Footage approvals (RBAC P6-5): the two-person policy, the requests
waiting for a second person, and approving or denying them.

The requests themselves are made by the export and delete endpoints when
the policy is on (services.footage_approval.gate); nothing here makes one.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.auth import get_current_superuser
from core.database import get_db
from core.permissions import RequireAnyPermission, RequirePermission
from models import User
from services import footage_approval as fa

router = APIRouter(prefix="/footage-requests", tags=["footage-requests"])

_READ = RequireAnyPermission("recordings.view", fa.APPROVE_PERMISSION)
_APPROVE = RequirePermission(fa.APPROVE_PERMISSION)


class Decision(BaseModel):
    note: str | None = None


class Policy(BaseModel):
    export: bool = False
    delete: bool = False


@router.get("")
def list_requests(db: Session = Depends(get_db), user: User = Depends(_READ)):
    """The site policy, the caller's own requests, and the pending requests
    of other people that the caller may approve."""
    mine, others = fa.visible(db, user)
    return {
        "policy": fa.policy(db),
        "may_approve": bool(user.is_superuser) or bool(others) or _holds_approve(user),
        "mine": [fa.out(db, r) for r in mine],
        "to_decide": [fa.out(db, r) for r in others],
    }


def _holds_approve(user: User) -> bool:
    from core.permissions import user_has_permission

    return user_has_permission(user, fa.APPROVE_PERMISSION)


def _decide(db: Session, user: User, request_id: int, approve: bool, body: Decision,
            request: Request) -> dict:
    try:
        row = fa.decide(db, user, request_id, approve, body.note, request=request)
    except fa.ApprovalRefusedError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message) from e
    return fa.out(db, row)


@router.post("/{request_id}/approve")
def approve(request_id: int, request: Request, body: Decision | None = None,
            db: Session = Depends(get_db), user: User = Depends(_APPROVE)):
    """Approve someone else's request: they may then do exactly that, once,
    within 30 minutes."""
    return _decide(db, user, request_id, True, body or Decision(), request)


@router.post("/{request_id}/deny")
def deny(request_id: int, request: Request, body: Decision | None = None,
         db: Session = Depends(get_db), user: User = Depends(_APPROVE)):
    return _decide(db, user, request_id, False, body or Decision(), request)


@router.put("/policy")
def set_policy(body: Policy, request: Request, db: Session = Depends(get_db),
               user: User = Depends(get_current_superuser)):
    """Turn two-person approval on or off for exports and for deletions."""
    from services.audit_service import audit_request

    before = fa.policy(db)
    after = fa.set_policy(db, export=body.export, delete=body.delete)
    if before != after:
        audit_request(db, request, action="footage_request.policy", user_id=user.id,
                      entity_type="security_setting", entity_id=fa.SETTING_KEY,
                      details={"before": before, "after": after})
    return after


def raise_for(exc: Exception) -> None:
    """Turn a gate outcome into the HTTP answer every gated endpoint gives."""
    if isinstance(exc, fa.ApprovalNeededError):
        raise HTTPException(status_code=409, detail=exc.message,
                            headers={"X-Footage-Request": str(exc.request_id)}) from exc
    if isinstance(exc, fa.ApprovalRefusedError):
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    raise exc
