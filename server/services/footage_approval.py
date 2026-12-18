# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Two-person approval for footage export and deletion (RBAC P6-5).

A site policy, off by default, in two parts: ``export`` (clip downloads)
and ``delete`` (deleting a recording segment or a quarantined orphan
folder). When a part is on, the action needs a second person:

1. Someone asks for the action as usual. :func:`gate` finds no approval,
   records a pending :class:`models.FootageRequest` with exactly what was
   asked (camera, times, segment...) and refuses with "sent for approval".
   Asking again for the same thing reuses that request.
2. A holder of ``recordings.approve`` who is not the requester (and, for a
   camera, can see it) approves or denies it (:func:`decide`).
3. The requester asks for exactly the same action again within
   :data:`USE_WINDOW` of the approval; :func:`gate` lets it through once
   and marks the request used. That window is the short-lived ticket.

A request nobody answers expires after :data:`PENDING_TTL`. API tokens
cannot ask: there is no person to ask on behalf of. Every step is audited
(``footage_request.*``) and approvers get a system event.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from models import FootageRequest, SecuritySetting, User

SETTING_KEY = "footage_two_person"
EVENT_TYPE = "footage_request"
APPROVE_PERMISSION = "recordings.approve"
KINDS = ("export", "delete_segment", "delete_orphan")
PENDING_TTL = timedelta(hours=24)
USE_WINDOW = timedelta(minutes=30)


def available() -> bool:
    """Two-person approval is hidden for now: its page is out of the menu, so
    a site whose switches were turned on would have exports and deletions
    held for an approval nobody can give. Until it comes back, the gate acts
    only with OPENNVR_FOOTAGE_APPROVAL=1; the stored switches and requests
    are kept, so bringing it back loses nothing."""
    return os.environ.get("OPENNVR_FOOTAGE_APPROVAL", "").strip().lower() in ("1", "true", "yes", "on")


class ApprovalNeededError(Exception):
    """The action waits for a second person; ``request_id`` is the request."""

    def __init__(self, request_id: int, created: bool, message: str):
        super().__init__(message)
        self.request_id = request_id
        self.created = created
        self.message = message


class ApprovalRefusedError(Exception):
    def __init__(self, message: str, status_code: int = 403):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(UTC)


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


# ── the policy ────────────────────────────────────────────────────────

def policy(db: Session) -> dict[str, bool]:
    row = db.query(SecuritySetting).filter(SecuritySetting.key == SETTING_KEY).first()
    out = {"export": False, "delete": False}
    if row is not None:
        try:
            stored = json.loads(row.json_value) or {}
            out.update({k: bool(stored.get(k)) for k in out})
        except (ValueError, AttributeError):
            pass
    return out


def set_policy(db: Session, *, export: bool, delete: bool) -> dict[str, bool]:
    value = json.dumps({"export": bool(export), "delete": bool(delete)})
    row = db.query(SecuritySetting).filter(SecuritySetting.key == SETTING_KEY).first()
    if row is None:
        db.add(SecuritySetting(key=SETTING_KEY, json_value=value))
    else:
        row.json_value = value
    db.commit()
    return policy(db)


def required(db: Session, kind: str) -> bool:
    if not available():
        return False
    p = policy(db)
    return p["export"] if kind == "export" else p["delete"]


# ── requests ──────────────────────────────────────────────────────────

def normalise(kind: str, params: dict) -> dict:
    """The params a request is matched on, in one spelling."""
    if kind == "export":
        return {"start": str(params["start"]), "duration": round(float(params["duration"]), 3)}
    if kind == "delete_segment":
        return {"segment": str(params["segment"])}
    return {"orphan_id": str(params["orphan_id"])}


def expire_stale(db: Session) -> None:
    """Pending requests past PENDING_TTL and approvals past use_by expire."""
    now = _now()
    changed = False
    for r in db.query(FootageRequest).filter(FootageRequest.state.in_(("pending", "approved"))):
        if (r.state == "pending" and _utc(r.created_at) and _utc(r.created_at) + PENDING_TTL < now) or (r.state == "approved" and _utc(r.use_by) and _utc(r.use_by) < now):
            r.state, changed = "expired", True
    if changed:
        db.commit()


def _matching(db: Session, user: User, kind: str, camera_id: int | None, params: dict,
              state: str) -> FootageRequest | None:
    rows = (db.query(FootageRequest)
            .filter(FootageRequest.requested_by == user.id, FootageRequest.kind == kind,
                    FootageRequest.camera_id == camera_id if camera_id is not None
                    else FootageRequest.camera_id.is_(None),
                    FootageRequest.state == state)
            .order_by(FootageRequest.id.desc()).all())
    return next((r for r in rows if r.params == params), None)


def _audit(db: Session, request, action: str, actor_id: int | None, row: FootageRequest,
           **extra) -> None:
    from services.audit_service import audit_request

    audit_request(db, request, action=action, user_id=actor_id,
                  entity_type="footage_request", entity_id=row.id,
                  details={"kind": row.kind, "camera_id": row.camera_id, "params": row.params,
                           "requested_by": row.requested_by, **extra})


def gate(db: Session, user: User, kind: str, camera_id: int | None, params: dict, *,
         request=None) -> None:
    """Let the action through, or raise ApprovalNeededError / ApprovalRefusedError.

    Call after every other check on the action has passed: a refused
    action must not leave a request behind."""
    if not required(db, kind):
        return
    from services.api_tokens import is_token_principal

    if user is None or is_token_principal(user):
        raise ApprovalRefusedError("Footage needs a second person's approval on this site; "
                              "an API token cannot ask for it.")
    params = normalise(kind, params)
    expire_stale(db)
    approved = _matching(db, user, kind, camera_id, params, "approved")
    if approved is not None:
        approved.state, approved.used_at = "used", _now()
        db.commit()
        _audit(db, request, "footage_request.use", user.id, approved)
        return
    pending = _matching(db, user, kind, camera_id, params, "pending")
    if pending is not None:
        raise ApprovalNeededError(pending.id, False, (
            f"Still waiting for a second person to approve this (request {pending.id}). "
            "See Footage approvals."))
    row = FootageRequest(kind=kind, camera_id=camera_id, params=params,
                         requested_by=user.id, state="pending")
    db.add(row)
    db.commit()
    db.refresh(row)
    _audit(db, request, "footage_request.create", user.id, row)
    from services.system_events import record_system_event

    what = {"export": "export footage", "delete_segment": "delete a recording",
            "delete_orphan": "delete orphaned footage"}[kind]
    record_system_event(db, event_type=EVENT_TYPE, state="pending", severity="info",
                        # Read by every signed-in user: the system administrator
                        # asks under no name (services.owner).
                        description=f"{_public_name(user)} asks to {what} (request {row.id})"[:300],
                        data={"request_id": row.id, "kind": kind, "camera_id": camera_id})
    raise ApprovalNeededError(row.id, True, (
        f"This site needs a second person to approve this. Request {row.id} was sent; "
        "once it is approved, do the same again within 30 minutes. See Footage approvals."))


def _may_decide_on(db: Session, approver: User, row: FootageRequest) -> bool:
    if approver.is_superuser:
        return True
    if row.camera_id is None:
        return True
    from services.camera_scope import can_view_camera

    return can_view_camera(db, approver, row.camera_id)


def decide(db: Session, approver: User, request_id: int, approve: bool, note: str | None, *,
           request=None) -> FootageRequest:
    expire_stale(db)
    row = db.get(FootageRequest, request_id)
    if row is None:
        raise ApprovalRefusedError("Request not found", 404)
    if row.requested_by == approver.id:
        raise ApprovalRefusedError("You cannot approve your own request: it needs a second person.")
    if not _may_decide_on(db, approver, row):
        raise ApprovalRefusedError("Not permitted for this camera")
    if row.state != "pending":
        raise ApprovalRefusedError(f"Already {row.state}", 409)
    now = _now()
    row.state = "approved" if approve else "denied"
    row.decided_by, row.decided_at = approver.id, now
    row.note = (note or "").strip()[:300] or None
    row.use_by = now + USE_WINDOW if approve else None
    db.commit()
    db.refresh(row)
    _audit(db, request, "footage_request.approve" if approve else "footage_request.deny",
           approver.id, row, note=row.note)
    return row


def visible(db: Session, user: User) -> tuple[list[FootageRequest], list[FootageRequest]]:
    """(the user's own requests, other people's pending ones they may decide)."""
    from core.permissions import user_has_permission

    expire_stale(db)
    mine = (db.query(FootageRequest).filter(FootageRequest.requested_by == user.id)
            .order_by(FootageRequest.id.desc()).limit(100).all())
    others: list[FootageRequest] = []
    if user.is_superuser or user_has_permission(user, APPROVE_PERMISSION):
        rows = (db.query(FootageRequest)
                .filter(FootageRequest.state == "pending", FootageRequest.requested_by != user.id)
                .order_by(FootageRequest.id).limit(200).all())
        others = [r for r in rows if _may_decide_on(db, user, r)]
    return mine, others


def _public_name(user) -> str | None:
    from services.owner import public_name

    return public_name(user)


def out(db: Session, row: FootageRequest) -> dict:
    from models import Camera

    cam = db.get(Camera, row.camera_id) if row.camera_id else None
    who = db.get(User, row.requested_by)
    decider = db.get(User, row.decided_by) if row.decided_by else None

    def iso(v):
        v = _utc(v)
        return v.isoformat() if v else None

    return {
        "id": row.id, "kind": row.kind, "camera_id": row.camera_id,
        "camera_name": cam.name if cam else None, "params": row.params,
        "requested_by": _public_name(who), "state": row.state,
        "decided_by": _public_name(decider), "note": row.note,
        "created_at": iso(row.created_at), "decided_at": iso(row.decided_at),
        "use_by": iso(row.use_by), "used_at": iso(row.used_at),
    }
