# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Access report (RBAC plan P6-2): who can do what, and why.

Two questions an auditor asks, answered from the same rules the server
enforces (core.permission_rule.explain and services.camera_scope.
explain_camera) rather than from a second copy of them:

* ``GET /access-report/cameras/{id}``: who can see, watch, play back, hear
  or manage this camera, and what gave each person each right;
* ``GET /access-report/users/{id}``: every permission the account holds
  and the cameras it reaches, each with its source.

Both answer JSON, or CSV with ``format=csv``; the dashboard prints the same
report to PDF. Reading needs ``audit.view``, like the audit log. A CSV
export is audited.
"""
from __future__ import annotations

import contextlib
import csv
import io
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from core.database import get_db
from core.permission_catalogue import BY_NAME, CATALOGUE
from core.permission_rule import explain
from core.permissions import RequirePermission
from models import Camera, Permission, User
from services.audit_service import write_audit_log
from services.camera_scope import explain_camera

router = APIRouter(prefix="/access-report", tags=["access-report"])

_AUDIT = RequirePermission("audit.view")

#: What a person can do with one camera: the action permission (the first
#: layer) and the camera tier it needs (the second). Both must allow it.
CAMERA_ACTIONS: tuple[tuple[str, str, str], ...] = (
    ("see", "cameras.view", "view"),
    ("watch_live", "live.view", "view"),
    ("play_back", "recordings.view", "view"),
    ("hear", "live.audio", "hear"),
    ("manage", "cameras.manage", "manage"),
)


def _roles(user: User) -> list[str]:
    from core.permission_rule import roles_of

    return [getattr(r, "name", "") for r in roles_of(user)]


def _permission(user: User, name: str) -> dict[str, Any]:
    d = explain(user, name)
    return {"allowed": d.allowed, "source": d.source, "roles": list(d.roles)}


def _camera_rights(db: Session, user: User, camera: Camera) -> dict[str, Any]:
    """Each action on ``camera`` for ``user``, with both layers' sources."""
    tiers = {t: explain_camera(db, user, camera, t) for t in ("view", "manage", "hear")}
    out: dict[str, Any] = {}
    for action, perm, tier in CAMERA_ACTIONS:
        p = _permission(user, perm)
        c = tiers[tier]
        out[action] = {
            "allowed": bool(p["allowed"] and c.allowed),
            "permission": perm, "permission_source": p["source"],
            "permission_roles": p["roles"],
            "camera_tier": tier, "camera_source": c.source,
            "camera_via": getattr(c, "via", ""),
        }
    return out


def _describe_source(right: dict[str, Any]) -> str:
    """One readable line for a CSV cell: why it is allowed or refused."""
    roles = ", ".join(right["permission_roles"])
    perm = right["permission_source"] + (f" ({roles})" if roles else "")
    via = f" ({right['camera_via']})" if right.get("camera_via") else ""
    return (f"{right['permission']}: {perm}; "
            f"camera {right['camera_tier']}: {right['camera_source']}{via}")


def _csv(filename: str, header: list[str], rows: list[list[Any]]) -> Response:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return Response(content=buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _audit_export(db: Session, request: Request, actor: User, entity: str, entity_id: int) -> None:
    # The export itself must not fail on the audit row.
    with contextlib.suppress(Exception):
        write_audit_log(db, action="access_report.export", user_id=actor.id,
                        entity_type=entity, entity_id=entity_id,
                        details={"format": "csv"},
                        ip=request.client.host if request.client else None,
                        user_agent=request.headers.get("user-agent"))


@router.get("/subjects")
def subjects(db: Session = Depends(get_db), _actor: User = Depends(_AUDIT)):
    """The users and cameras a report can be about, for the pickers (the
    report does not ask for users.view or a grant on every camera). The
    system administrator is no subject for anyone else (services.owner)."""
    from services import owner

    users = owner.visible_users(db.query(User), _actor).order_by(User.username).all()
    cameras = db.query(Camera).filter(Camera.deleted_at.is_(None)).order_by(Camera.name).all()
    return {
        "users": [{"id": u.id, "username": u.username, "is_active": bool(u.is_active)}
                  for u in users],
        "cameras": [{"id": c.id, "name": c.name} for c in cameras],
    }


@router.get("/cameras/{camera_id}")
def camera_report(
    camera_id: int,
    request: Request,
    format: str = Query("json", pattern="^(json|csv)$"),
    include_none: bool = Query(False, description="Also list accounts that reach nothing"),
    db: Session = Depends(get_db),
    actor: User = Depends(_AUDIT),
):
    """Who can see, watch, play back, hear or manage camera ``camera_id``,
    and why: for each active account, each action with the permission's
    source (superuser, role, wildcard, override...) and the camera tier's
    source (superuser, owner, grant, role...)."""
    camera = db.query(Camera).filter(Camera.id == camera_id).first()
    if camera is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found")
    from services import owner

    hidden = owner.hidden_ids(db, actor)
    people = []
    for user in db.query(User).filter(User.is_active.is_(True)).order_by(User.username).all():
        rights = _camera_rights(db, user, camera)
        if not include_none and not any(r["allowed"] for r in rights.values()):
            continue
        if user.id in hidden:
            # The report stays complete, the account stays anonymous: the
            # system administrator reaches every camera, under no name.
            people.append({"user_id": None, "username": owner.DISPLAY_NAME,
                           "is_superuser": True, "roles": [], "rights": rights})
            continue
        people.append({"user_id": user.id, "username": user.username,
                       "is_superuser": bool(user.is_superuser), "roles": _roles(user),
                       "rights": rights})
    if format == "csv":
        _audit_export(db, request, actor, "camera", camera.id)
        header = ["username", "superuser", "roles"]
        for action, _p, _t in CAMERA_ACTIONS:
            header += [action, f"{action} why"]
        rows = []
        for p in people:
            row = [p["username"], "yes" if p["is_superuser"] else "no", "; ".join(p["roles"])]
            for action, _p, _t in CAMERA_ACTIONS:
                r = p["rights"][action]
                row += ["yes" if r["allowed"] else "no", _describe_source(r)]
            rows.append(row)
        return _csv(f"access_camera_{camera.id}.csv", header, rows)
    return {"camera": {"id": camera.id, "name": camera.name},
            "actions": [a for a, _p, _t in CAMERA_ACTIONS], "people": people}


@router.get("/users/{user_id}")
def user_report(
    user_id: int,
    request: Request,
    format: str = Query("json", pattern="^(json|csv)$"),
    db: Session = Depends(get_db),
    actor: User = Depends(_AUDIT),
):
    """What account ``user_id`` can do, and why: every permission in the
    catalogue (and any custom row) with its deciding source, and every
    camera the account reaches with each action's sources."""
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    from services import owner

    owner.guard_target(actor, user, self_ok=True)
    names = [p.name for p in CATALOGUE]
    names += sorted({p.name for p in db.query(Permission).all()} - set(names))
    permissions = []
    for name in names:
        entry = BY_NAME.get(name)
        permissions.append({"name": name, "group": entry.group if entry else "Custom",
                            "label": entry.label if entry else name, **_permission(user, name)})
    cameras = []
    for camera in db.query(Camera).filter(Camera.deleted_at.is_(None)).order_by(Camera.name).all():
        rights = _camera_rights(db, user, camera)
        if any(r["allowed"] for r in rights.values()):
            cameras.append({"camera_id": camera.id, "name": camera.name, "rights": rights})
    if format == "csv":
        _audit_export(db, request, actor, "user", user.id)
        rows: list[list[Any]] = []
        for p in permissions:
            roles = ", ".join(p["roles"])
            rows.append(["permission", p["name"], p["label"], "yes" if p["allowed"] else "no",
                         p["source"] + (f" ({roles})" if roles else "")])
        for c in cameras:
            for action, _p, _t in CAMERA_ACTIONS:
                r = c["rights"][action]
                rows.append(["camera", f"{c['name']} (#{c['camera_id']})", action,
                             "yes" if r["allowed"] else "no", _describe_source(r)])
        return _csv(f"access_user_{user.id}.csv", ["kind", "subject", "right", "allowed", "why"],
                    rows)
    return {"user": {"id": user.id, "username": user.username,
                     "is_active": bool(user.is_active),
                     "is_superuser": bool(user.is_superuser), "roles": _roles(user)},
            "permissions": permissions, "cameras": cameras,
            "actions": [a for a, _p, _t in CAMERA_ACTIONS]}
