# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""An AI model runs on its assigned camera, so assigning one, or changing or
deleting a model assigned to one, takes the camera at the manage tier
(P1-2). Before, any byom.manage holder could point a model at any camera.

Run with:
    cd server && pytest tests/test_ai_model_camera.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.ai_model_management")
    # bo manages models, sees camera 3 and manages camera 2.
    _add_user(env, "bo", ["byom.manage", "cameras.view"], cameras=(3,))
    s = env.Session()
    try:
        m = env.models
        uid = s.query(m.User).filter_by(username="bo").one().id
        s.add(m.CameraPermission(user_id=uid, camera_id=2, can_view=True, can_manage=True))
        s.commit()
    finally:
        s.close()
    return env


def _body(cid):
    return {"name": "m", "model_name": "yolov8", "task": "detect", "source_type": "live",
            "assigned_camera_id": cid}


def _prefix(ctx):
    return next(r.path for r in ctx.client.app.routes
                if getattr(r, "path", "").endswith("/{model_id}")).rsplit("/", 1)[0]


def test_assigning_needs_the_manage_tier(ctx):
    url = _prefix(ctx)
    assert ctx.client.post(url, json=_body(3), headers=ctx.jwt("bo")).status_code == 403
    assert ctx.client.post(url, json=_body(1), headers=ctx.jwt("bo")).status_code == 403
    r = ctx.client.post(url, json=_body(2), headers=ctx.jwt("bo"))
    assert r.status_code == 200, r.text


def test_a_model_on_someone_elses_camera_stays_theirs(ctx):
    url = _prefix(ctx)
    mid = ctx.client.post(url, json=_body(1), headers=ctx.jwt("admin")).json()["id"]
    r = ctx.client.put(f"{url}/{mid}", json={"name": "x"}, headers=ctx.jwt("bo"))
    assert r.status_code == 403
    assert ctx.client.delete(f"{url}/{mid}", headers=ctx.jwt("bo")).status_code == 403
    r = ctx.client.put(f"{url}/{mid}", json={"name": "x"}, headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text


def test_moving_a_model_needs_both_cameras(ctx):
    url = _prefix(ctx)
    mid = ctx.client.post(url, json=_body(2), headers=ctx.jwt("bo")).json()["id"]
    r = ctx.client.put(f"{url}/{mid}", json={"assigned_camera_id": 1}, headers=ctx.jwt("bo"))
    assert r.status_code == 403
