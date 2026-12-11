# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workflows and AI models take the camera layer (P1-2, D18).

* Saving or trying a workflow with a ``ptz_preset`` step needs ptz.control
  and the camera at the manage tier; a ``save_clip`` step the view tier. A
  step naming the run's camera (``"{camera}"``) can act on any camera, so
  it needs the tier on every one.
* A run started by a camera's alert is shown only to those who see that
  camera.
* Assigning an AI model to a camera, or changing or deleting one assigned
  to it, needs the camera at the manage tier.

Run with:
    cd server && pytest tests/test_workflows_camera_scope.py -v
"""
from __future__ import annotations

import pytest

from tests.test_workflows_api import OPERATOR, VIEWER, _User, env  # noqa: F401
from models import Camera, CameraPermission, WorkflowRun


def flow(step: str) -> str:
    return ("workflow: v1\nname: Desk\nwhen:\n  alert: { app: intrusion-detection }\n"
            f"then:\n  - {step}\n")


PTZ = flow('ptz_preset: { camera: lobby, preset: door }')
CLIP = flow('save_clip: { camera: lobby, before: 1m, after: 1m }')
CLIP_ANY = flow('save_clip: { camera: "{camera}", before: 1m, after: 1m }')


@pytest.fixture()
def site(env):  # noqa: F811 - the shared fixture
    env.db.add_all([Camera(id=5, name="Lobby", ip_address="192.0.2.5", owner_id=1),
                    Camera(id=6, name="Yard", ip_address="192.0.2.6", owner_id=1)])
    env.db.commit()
    return env


def _grant(env, uid, cid, **flags):
    env.db.add(CameraPermission(user_id=uid, camera_id=cid, **flags))
    env.db.commit()


def _save(env, text):
    return env.client.post("/api/v1/workflows", json={"yaml": text})


def test_ptz_preset_needs_ptz_control(site):
    r = _save(site, PTZ)
    assert r.status_code == 403 and "ptz.control" in r.json()["detail"], r.text


def test_ptz_preset_needs_the_manage_tier(site):
    site.who["user"] = _User(2, {"workflows.view", "workflows.manage", "ptz.control"})
    _grant(site, 2, 5, can_view=True, can_manage=False)
    r = _save(site, PTZ)
    assert r.status_code == 403 and "manage tier" in r.json()["detail"], r.text
    site.db.query(CameraPermission).update({"can_manage": True})
    site.db.commit()
    assert _save(site, PTZ).status_code == 200


def test_save_clip_needs_the_view_tier(site):
    assert _save(site, CLIP).status_code == 403
    _grant(site, 2, 5, can_view=True)
    assert _save(site, CLIP).status_code == 200


def test_the_runs_camera_means_every_camera(site):
    _grant(site, 2, 5, can_view=True)
    r = _save(site, CLIP_ANY)
    assert r.status_code == 403 and "Yard" in r.json()["detail"], r.text
    _grant(site, 2, 6, can_view=True)
    assert _save(site, CLIP_ANY).status_code == 200


def test_runs_follow_the_triggering_camera(site):
    site.who["user"] = OPERATOR
    _grant(site, 2, 5, can_view=True)
    assert _save(site, flow('log: "x"')).status_code == 200
    wf_id = site.client.get("/api/v1/workflows").json()[0]["id"]
    for i, trigger in enumerate(({"camera_id": "cam5"}, {"camera_id": "cam6"}, {})):
        site.db.add(WorkflowRun(workflow_id=wf_id, workflow_version=1, test=True,
                                status="done", correlation_id=f"c{i}", trigger=trigger))
    site.db.commit()
    runs = site.client.get(f"/api/v1/workflows/{wf_id}/runs").json()
    assert {r["trigger"].get("camera_id") for r in runs} == {"cam5", None}
    hidden = site.db.query(WorkflowRun).filter(WorkflowRun.correlation_id == "c1").one()
    assert site.client.get(f"/api/v1/workflows/runs/{hidden.id}").status_code == 404
    site.who["user"] = VIEWER
    runs = site.client.get(f"/api/v1/workflows/{wf_id}/runs").json()
    assert [r["trigger"].get("camera_id") for r in runs] == [None]

