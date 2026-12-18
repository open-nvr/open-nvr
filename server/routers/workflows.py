# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Workflows: the files, their versions, their state and their runs (RFC #620).

The contract the Workflows UI builds against (#773). A workflow is saved
as YAML (``workflow: v1``) and checked by the SDK's validator against
this site, the same check the builder and outside tools run; a file that
cannot run is refused with ``422 {errors: [{path, message}]}``, each at
the key at fault so the editor can put it on a line. Every save is a new
version, so a run says which version decided it.

States are Off, Test and On, and new workflows start in Test (actions
are recorded as "would have"). Turning On a workflow with an action that
moves things is an admin's decision; a new version whose AI steps
changed goes back to Test, as does one that gains such an action while
On under a non-admin (RFC #620, section 7). Seeing workflows needs
``workflows.view``; changing them ``workflows.manage``.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.database import get_db
from core.permissions import RequirePermission, user_has_permission
from models import User, Workflow, WorkflowRun, WorkflowVersion
from services.audit_service import audit_request
from workflows import catalog

router = APIRouter(prefix="/workflows", tags=["workflows"])

_view = RequirePermission("workflows.view")
_manage = RequirePermission("workflows.manage")

#: The largest workflow file accepted, so a paste cannot fill the table.
MAX_YAML = 64_000


def _now() -> datetime:
    """The clock "recent alerts" are measured from. Tests pin it."""
    return datetime.now(UTC)


class WorkflowIn(BaseModel):
    yaml: str = Field(..., min_length=1, max_length=MAX_YAML)


class TryIn(BaseModel):
    #: An unsaved edit to try instead of the saved version (the editor's draft).
    yaml: str | None = Field(None, min_length=1, max_length=MAX_YAML)
    limit: int = Field(10, ge=1, le=20)
    days: int = Field(7, ge=1, le=30)


class StateIn(BaseModel):
    state: Literal["off", "test", "on"]


# ── shapes (#773) ──────────────────────────────────────────────────────


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).isoformat()


def _run_outcome(run: WorkflowRun) -> str | None:
    """The last outcome a step of the run reached, or None."""
    for step in reversed(run.steps):
        if step.outcome:
            return step.outcome
    return None


def run_summary(run: WorkflowRun) -> dict[str, Any]:
    return {"id": run.id, "workflow_id": run.workflow_id, "version": run.workflow_version,
            "test": run.test, "status": run.status, "trigger": run.trigger or {},
            "started_at": _iso(run.started_at), "finished_at": _iso(run.finished_at),
            "outcome": _run_outcome(run)}


def run_detail(run: WorkflowRun) -> dict[str, Any]:
    steps = []
    for s in run.steps:
        step: dict[str, Any] = {
            "seq": s.seq, "step_path": s.step_path, "kind": s.kind, "status": s.status,
            "outcome": s.outcome, "started_at": _iso(s.started_at),
            "finished_at": _iso(s.finished_at)}
        if s.kind == "ai":
            step.update(mode=s.mode, reason=s.reason, confidence=s.confidence,
                        unsure_reason=s.unsure_reason, rule=s.rule, fields=s.fields or {},
                        tool_calls=[{"id": c.id, "kind": c.kind, "name": c.name,
                                     "status": c.status, "args_asked": c.args_asked,
                                     "result": c.result, "ms": c.ms} for c in s.tool_calls])
        steps.append(step)
    return {**run_summary(run), "steps": steps}


def workflow_out(db: Session, wf: Workflow, warnings: list[Any] | None = None) -> dict[str, Any]:
    version = next((v for v in wf.versions if v.version == wf.current_version), None)
    last = (db.query(WorkflowRun).filter(WorkflowRun.workflow_id == wf.id)
            .order_by(WorkflowRun.id.desc()).first())
    out = {"id": wf.id, "name": wf.name, "state": wf.state,
           "needs_attention": wf.needs_attention, "version": wf.current_version,
           "yaml": version.yaml if version else "", "updated_at": _iso(wf.updated_at),
           "last_run": run_summary(last) if last else None,
           "needs": (version.needs or []) if version else [], "moves_things": wf.moves_things}
    if warnings is not None:
        out["warnings"] = [{"path": w.path, "message": w.message} for w in warnings]
    return out


def _refused(report) -> JSONResponse:
    return JSONResponse(status_code=422, content={
        "errors": [{"path": e.path, "message": e.message} for e in report.errors],
        "warnings": [{"path": w.path, "message": w.message} for w in report.warnings]})


def _workflow_or_404(db: Session, workflow_id: int) -> Workflow:
    wf = db.get(Workflow, workflow_id)
    if wf is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return wf


def _ai_steps(doc: Any) -> list[Any]:
    """Every ai: step in a parsed file, wherever it is, in order."""
    found: list[Any] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "ai" in node:
                found.append(node["ai"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(doc)
    return found


#: Steps that act on one named camera, and the camera tier their editor
#: must hold on it: a clip is kept from footage (view), a preset moves the
#: camera (manage, with ptz.control as on /cameras/{id}/ptz).
_CAMERA_STEPS = {"save_clip": "view", "ptz_preset": "manage"}


def _camera_steps(doc: Any) -> list[tuple[str, str]]:
    """``(kind, camera role)`` for every step that names a camera."""
    found: list[tuple[str, str]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for kind in _CAMERA_STEPS:
                spec = node.get(kind)
                if isinstance(spec, dict) and spec.get("camera") is not None:
                    found.append((kind, str(spec["camera"])))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(doc)
    return found


def _check_cameras(db: Session, user: User, doc: Any) -> None:
    """A workflow acts on its cameras with its editor's rights: whoever saves
    a step on a camera must reach that camera at the step's tier (D18)."""
    from models import Camera
    from services.camera_scope import explain_camera
    from workflows.engine import camera_role

    steps = _camera_steps(doc)
    if not steps:
        return
    by_role = {camera_role(c.name): c for c in db.query(Camera)
               .filter(Camera.deleted_at.is_(None)).all()}
    for kind, role in steps:
        tier = _CAMERA_STEPS[kind]
        if kind == "ptz_preset" and not user_has_permission(user, "ptz.control"):
            raise HTTPException(status_code=403, detail=(
                f"{kind} needs the ptz.control permission"))
        # "{camera}" is whichever camera the run starts from: any of them.
        targets = list(by_role.values()) if "{" in role else [by_role.get(role)]
        for cam in targets:
            if cam is None:
                continue  # the validator reports an unknown camera
            if not explain_camera(db, user, cam, tier).allowed:
                raise HTTPException(status_code=403, detail=(
                    f"You cannot use {kind} on {cam.name}: it needs the camera at the "
                    f"{tier} tier" + (" (the step names the run's camera, which can be "
                                      "any camera)" if "{" in role else "")))


def _run_visible(db: Session, user: User, run: WorkflowRun) -> bool:
    """A run started by one camera's alert is shown to those who see that
    camera; a run with no camera to whoever sees workflows."""
    from services.camera_scope import in_scope, visible_camera_ids

    handle = (run.trigger or {}).get("camera_id")
    return handle is None or in_scope(visible_camera_ids(db, user), handle)


def _is_admin(user: User) -> bool:
    """Who turns On a workflow that moves things: an administrator who also
    holds workflows.approve, so a per-user deny on it bites (#1154) while no
    one who isn't an administrator gains the right."""
    return (user_has_permission(user, "full_access")
            and user_has_permission(user, "workflows.approve"))


# ── routes ─────────────────────────────────────────────────────────────


@router.get("")
async def list_workflows(db: Session = Depends(get_db), _user: User = Depends(_view)):
    return [workflow_out(db, wf) for wf in db.query(Workflow).order_by(Workflow.name).all()]


@router.get("/templates")
async def list_templates(_user: User = Depends(_view)):
    return list(catalog.templates())


@router.get("/tries/{try_id}")
async def get_try(try_id: str, _user: User = Depends(_view)):
    """A trial's progress and results, as the engine gives them."""
    from workflows.trial import trials
    trial = trials().get(try_id)
    if trial is None:
        raise HTTPException(status_code=404, detail="Trial not found (a restart forgets them)")
    return trial


@router.get("/runs/{run_id}")
async def get_run(run_id: int, db: Session = Depends(get_db), _user: User = Depends(_view)):
    run = db.get(WorkflowRun, run_id)
    if run is None or not _run_visible(db, _user, run):
        raise HTTPException(status_code=404, detail="Run not found")
    return run_detail(run)


@router.post("")
async def create_workflow(body: WorkflowIn, request: Request, db: Session = Depends(get_db),
                          user: User = Depends(_manage)):
    report = catalog.check(body.yaml, db)
    if not report.ok:
        return _refused(report)
    _check_cameras(db, user, report.doc)
    wf = Workflow(name=str(report.doc["name"]).strip()[:200], state="test", current_version=1,
                  moves_things=report.moves_things, created_by=user.id)
    wf.versions.append(WorkflowVersion(version=1, yaml=body.yaml, created_by=user.id,
                                       needs=catalog.needs_list(report)))
    db.add(wf)
    db.commit()
    db.refresh(wf)
    audit_request(db, request, action="workflow.create", user_id=user.id,
                  entity_type="workflow", entity_id=wf.id, details={"name": wf.name})
    return workflow_out(db, wf, report.warnings)


@router.put("/{workflow_id}")
async def update_workflow(workflow_id: int, body: WorkflowIn, request: Request,
                          db: Session = Depends(get_db), user: User = Depends(_manage)):
    wf = _workflow_or_404(db, workflow_id)
    report = catalog.check(body.yaml, db)
    if not report.ok:
        return _refused(report)
    _check_cameras(db, user, report.doc)
    old = next((v for v in wf.versions if v.version == wf.current_version), None)
    ai_changed = old is None or _ai_steps(yaml.safe_load(old.yaml)) != _ai_steps(report.doc)
    version = wf.current_version + 1
    wf.versions.append(WorkflowVersion(version=version, yaml=body.yaml, created_by=user.id,
                                       needs=catalog.needs_list(report)))
    wf.current_version = version
    wf.name = str(report.doc["name"]).strip()[:200]
    wf.moves_things = report.moves_things
    back_to_test = wf.state == "on" and (
        ai_changed or (report.moves_things and not _is_admin(user)))
    if back_to_test:
        wf.state = "test"
    db.commit()
    db.refresh(wf)
    audit_request(db, request, action="workflow.update", user_id=user.id,
                  entity_type="workflow", entity_id=wf.id,
                  details={"version": version, "back_to_test": back_to_test})
    return workflow_out(db, wf, report.warnings)


@router.post("/{workflow_id}/state")
async def set_state(workflow_id: int, body: StateIn, request: Request,
                    db: Session = Depends(get_db), user: User = Depends(_manage)):
    wf = _workflow_or_404(db, workflow_id)
    if body.state == "on" and wf.moves_things and not _is_admin(user):
        raise HTTPException(status_code=403, detail=(
            "This workflow has an action that moves things; an admin turns it On"))
    before = wf.state
    wf.state = body.state
    db.commit()
    db.refresh(wf)
    audit_request(db, request, action="workflow.state", user_id=user.id,
                  entity_type="workflow", entity_id=wf.id,
                  details={"from": before, "to": body.state})
    return workflow_out(db, wf)


@router.post("/{workflow_id}/run")
async def press_button(workflow_id: int, request: Request, db: Session = Depends(get_db),
                       user: User = Depends(_manage)):
    """Start a workflow whose trigger is a button (``when: button``), as
    the person pressing it. Its if: guards and limits apply as to any
    trigger; when they hold it back, nothing starts and the answer says so."""
    from workflows.consumer import engine

    wf = _workflow_or_404(db, workflow_id)
    current = next((v for v in wf.versions if v.version == wf.current_version), None)
    doc = yaml.safe_load(current.yaml) if current else {}
    if "button" not in (doc.get("when") or {}):
        raise HTTPException(status_code=409, detail="This workflow is not started by a button")
    if wf.state == "off":
        raise HTTPException(status_code=409, detail="This workflow is Off")
    from services.owner import public_name

    runs = engine().start_from_button(wf.id, public_name(user) or str(user.id))
    if not runs:
        raise HTTPException(status_code=409, detail=(
            "Not started: its if: guards do not hold now, or a limit (cooldown, one at a "
            "time, per hour) holds it back"))
    audit_request(db, request, action="workflow.button", user_id=user.id,
                  entity_type="workflow", entity_id=wf.id, details={"run": runs[0]})
    return {"run_id": runs[0], "test": wf.state == "test"}


@router.post("/{workflow_id}/try")
async def try_workflow(workflow_id: int, body: TryIn, request: Request,
                       db: Session = Depends(get_db), user: User = Depends(_manage)):
    """Try the workflow (or the draft in ``yaml``) on recent alerts it would
    have triggered: each one through the steps as a Test run, AI steps for
    real, results only (RFC #620, "try on recent events"). Returns at once;
    poll ``GET /workflows/tries/{try_id}``."""
    from workflows.trial import MAX_EVENTS, matching_alerts, trials
    wf = _workflow_or_404(db, workflow_id)
    if body.yaml is not None:
        report = catalog.check(body.yaml, db)
        if not report.ok:
            return _refused(report)
        doc, version = report.doc, None
    else:
        current = next((v for v in wf.versions if v.version == wf.current_version), None)
        if current is None:
            raise HTTPException(status_code=404, detail="Workflow has no saved version")
        doc, version = yaml.safe_load(current.yaml), current.version
    if not isinstance((doc.get("when") or {}).get("alert"), dict):
        raise HTTPException(status_code=422, detail=(
            "Trying on recent events works for workflows started by an app's alert"))
    from services.camera_scope import in_scope, visible_camera_ids

    _check_cameras(db, user, doc)
    scope = visible_camera_ids(db, user)
    # A trial runs AI on the alerts' pictures and shows the results: only
    # alerts from cameras the caller sees (or with no camera).
    envelopes = [e for e in matching_alerts(db, doc, days=body.days,
                                            limit=min(body.limit, MAX_EVENTS), now=_now())
                 if e.get("camera_id") is None or in_scope(scope, e.get("camera_id"))]
    trial = trials().start(wf.id, version, doc, envelopes)
    audit_request(db, request, action="workflow.try", user_id=user.id,
                  entity_type="workflow", entity_id=wf.id,
                  details={"events": len(envelopes), "draft": body.yaml is not None})
    return {"try_id": trial["id"], "state": trial["state"], "total": trial["total"]}


@router.get("/{workflow_id}/runs")
async def list_runs(workflow_id: int, limit: int = Query(50, ge=1, le=200),
                    before: int | None = Query(None, description="a run id: older runs only"),
                    db: Session = Depends(get_db), _user: User = Depends(_view)):
    _workflow_or_404(db, workflow_id)
    q = db.query(WorkflowRun).filter(WorkflowRun.workflow_id == workflow_id)
    if before is not None:
        q = q.filter(WorkflowRun.id < before)
    # Only runs whose camera the caller sees. Filtered after the query, so
    # a page can come back short; "before" pages on from the last id shown.
    rows = q.order_by(WorkflowRun.id.desc()).limit(limit).all()
    return [run_summary(r) for r in rows if _run_visible(db, _user, r)]
