# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""AI by permission (RBAC plan P3, AI area).

AI engine and model reads, metrics and inference were any signed-in user's;
``ai.view`` now gates them (the dashboard already hid the AI pages without
it). The capabilities the app catalogue shows need ``ai.view`` or
``apps.view``. The tier-0 gate, superuser-only before, is set with
``ai.manage``; the upgrade announces who holds it.

Run with:
    cd server && pytest tests/test_ai_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.ai_models", "routers.ai_model_management")
    _add_user(env, "seer", ["ai.view"], cameras=(3,))
    _add_user(env, "tuner", ["ai.view", "ai.manage"], cameras=(3,))
    _add_user(env, "shopper", ["apps.view"], cameras=())
    _add_user(env, "nobody", ["cameras.view", "live.view"], cameras=(3,))
    return env


READS = ("/api/v1/ai-models/tier0-gate", "/api/v1/ai-models/use-cases",
         "/api/v1/ai-models/tasks", "/api/v1/ai-model-management",
         "/api/v1/ai-model-management/inference/running")


@pytest.mark.parametrize("path", READS)
def test_ai_view_reads_them(ctx, path):
    # Not refused: use-cases reads a config file the test tree lacks.
    assert ctx.client.get(path, headers=ctx.jwt("seer")).status_code not in (401, 403), path
    assert ctx.client.get(path, headers=ctx.jwt("nobody")).status_code == 403, path


@pytest.mark.parametrize("path", ("/api/v1/ai-models/inference",
                                  "/api/v1/ai-models/inference/recording"))
def test_inference_needs_ai_view(ctx, path):
    r = ctx.client.post(path, json={"camera_id": 3, "task": "x"}, headers=ctx.jwt("nobody"))
    assert r.status_code == 403, r.status_code


def test_capabilities_take_ai_view_or_apps_view(ctx):
    from core.permissions import RequireAnyPermission
    from routers import ai_models

    route = next(r for r in ai_models.router.routes if r.path.endswith("/capabilities"))
    gate = next(d.call for d in route.dependant.dependencies
                if isinstance(d.call, RequireAnyPermission))
    assert gate.names == ("ai.view", "apps.view")
    path = "/api/v1/ai-models/capabilities"
    assert ctx.client.get(path, headers=ctx.jwt("nobody")).status_code == 403
    for who in ("seer", "shopper"):
        assert ctx.client.get(path, headers=ctx.jwt(who)).status_code != 403, who


def test_ai_manage_sets_the_tier0_gate(ctx):
    path = "/api/v1/ai-models/tier0-gate"
    assert ctx.client.put(path, json={"mode": "shadow"}, headers=ctx.jwt("seer")).status_code == 403
    r = ctx.client.put(path, json={"mode": "shadow"}, headers=ctx.jwt("tuner"))
    assert r.status_code == 200, r.text
    assert ctx.client.get(path, headers=ctx.jwt("seer")).json()["override"] == "shadow"


def test_the_upgrade_announces_ai_manage():
    from services.enforcement_migrations import MIGRATIONS

    m = {m.id: m for m in MIGRATIONS}["p3-ai-manage"]
    assert m.announce and m.permission == "ai.manage" and not m.strip


def test_the_detector_choice_is_read_with_ai_view_and_set_with_ai_manage(ctx, monkeypatch):
    import services.tier0_metrics as tm

    doc = {"available": True, "entries": [], "running": "yolox-m-qcs8275-w8a8", "managed": None}

    async def status():
        return dict(doc)

    monkeypatch.setattr(tm, "get_detector_status", status)
    path = "/api/v1/ai-models/detector"
    assert ctx.client.get(path, headers=ctx.jwt("nobody")).status_code == 403
    got = ctx.client.get(path, headers=ctx.jwt("seer")).json()
    assert got["available"] and got["override"] is None and got["pending"] is False

    assert ctx.client.put(path, json={"profile": "fast"}, headers=ctx.jwt("seer")).status_code == 403
    assert ctx.client.put(path, json={"profile": "turbo"}, headers=ctx.jwt("tuner")).status_code == 422
    r = ctx.client.put(path, json={"profile": "Fast"}, headers=ctx.jwt("tuner"))
    assert r.status_code == 200 and r.json() == {"override": "fast"}, r.text
    got = ctx.client.get(path, headers=ctx.jwt("seer")).json()
    # Chosen here, not yet picked up by the pipeline (it still reports none).
    assert got["override"] == "fast" and got["pending"] is True
    doc["managed"] = "fast"
    assert ctx.client.get(path, headers=ctx.jwt("seer")).json()["pending"] is False

    r = ctx.client.put(path, json={"profile": None}, headers=ctx.jwt("tuner"))
    assert r.status_code == 200 and r.json() == {"override": None}
    assert ctx.client.get(path, headers=ctx.jwt("seer")).json()["override"] is None


def test_the_detector_page_survives_a_pipeline_that_is_not_there(ctx, monkeypatch):
    import services.tier0_metrics as tm

    async def status():
        return {"available": False, "reason": "unreachable"}

    monkeypatch.setattr(tm, "get_detector_status", status)
    got = ctx.client.get("/api/v1/ai-models/detector", headers=ctx.jwt("seer")).json()
    assert got == {"available": False, "reason": "unreachable", "override": None,
                   "step_down": None, "pending": False}


def test_a_step_down_is_shown_and_taken_back_with_ai_manage(ctx, monkeypatch):
    import json

    import services.tier0_metrics as tm
    from models import SecuritySetting
    from routers.internal_camera_agent import DETECT_STEP_DOWN_KEY

    step = {"from": "yolox-m-qcs8275-w8a8", "to": "yolox-s-qcs8275-w8a8",
            "missed_pct": 41, "cameras": 14, "at": "2026-12-17T10:00:00+00:00"}
    doc = {"available": True, "entries": [], "managed": None, "stepped_down": step}

    async def status():
        return dict(doc)

    def store():
        with ctx.Session() as db:
            row = db.query(SecuritySetting).filter(SecuritySetting.key == DETECT_STEP_DOWN_KEY).first()
            if row is None:
                row = SecuritySetting(key=DETECT_STEP_DOWN_KEY, json_value="")
                db.add(row)
            row.json_value = json.dumps(step)
            db.commit()

    monkeypatch.setattr(tm, "get_detector_status", status)
    path = "/api/v1/ai-models/detector"
    store()
    got = ctx.client.get(path, headers=ctx.jwt("seer")).json()
    assert got["step_down"] == step and got["pending"] is False

    assert ctx.client.delete(path + "/step-down", headers=ctx.jwt("seer")).status_code == 403
    r = ctx.client.delete(path + "/step-down", headers=ctx.jwt("tuner"))
    assert r.status_code == 200 and r.json() == {"step_down": None, "cleared": True}
    got = ctx.client.get(path, headers=ctx.jwt("seer")).json()
    # Taken back here; the pipeline still runs under it until it restarts.
    assert got["step_down"] is None and got["pending"] is True
    doc["stepped_down"] = None
    assert ctx.client.get(path, headers=ctx.jwt("seer")).json()["pending"] is False

    # Choosing a profile is a new decision: the step does not outlive it.
    store()
    assert ctx.client.put(path, json={"profile": "auto"}, headers=ctx.jwt("tuner")).status_code == 200
    assert ctx.client.get(path, headers=ctx.jwt("seer")).json()["step_down"] is None
