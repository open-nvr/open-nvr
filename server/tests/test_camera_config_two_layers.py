# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Camera configuration routes take the camera at the manage tier (P1-2).

Device settings, zones, masks, detection settings and evidence escalation
accepted the camera's owner only and ignored a ``can_manage`` grant. They now
take the camera through ``RequireCamera``: ``manage`` (owner, can_manage
grant, superuser) to change it, ``view`` for the current still, alongside
the route's permission.

Run with:
    cd server && pytest tests/test_camera_config_two_layers.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

WRITES = [
    ("post", "/api/v1/cameras/{cid}/zones", {"name": "door", "points": [[0, 0], [1, 0], [1, 1]]}),
    ("post", "/api/v1/cameras/{cid}/masks", {"name": "sky", "points": [[0, 0], [1, 0], [1, 1]]}),
    ("put", "/api/v1/cameras/{cid}/detection-settings", {}),
    ("post", "/api/v1/cameras/{cid}/escalation/reset", None),
]


def _grant(ctx, username, camera_id, **flags):
    m = ctx.models
    s = ctx.Session()
    try:
        uid = s.query(m.User).filter_by(username=username).one().id
        row = s.query(m.CameraPermission).filter_by(user_id=uid, camera_id=camera_id).first()
        if row is None:
            row = m.CameraPermission(user_id=uid, camera_id=camera_id)
            s.add(row)
        for k, v in flags.items():
            setattr(row, k, v)
        s.commit()
    finally:
        s.close()


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.zones", "routers.masks", "routers.detection_settings",
           "routers.evidence_escalation", "routers.camera_settings")
    _add_user(env, "mona", ["cameras.view", "cameras.manage", "live.view"], cameras=(3,))
    _grant(env, "mona", 2, can_view=True, can_manage=True)
    return env


def _call(ctx, method, path, body, cid, who="mona"):
    kw = {"headers": ctx.jwt(who)}
    if body is not None:
        kw["json"] = body
    return getattr(ctx.client, method)(path.format(cid=cid), **kw)


@pytest.mark.parametrize("method, path, body", WRITES)
def test_a_view_grant_does_not_change_the_camera(ctx, method, path, body):
    r = _call(ctx, method, path, body, 3)
    assert r.status_code == 403, (path, r.status_code, r.text)


@pytest.mark.parametrize("method, path, body", WRITES)
def test_a_manage_grant_passes_the_camera_check(ctx, method, path, body):
    # Camera 2 is not mona's; her can_manage grant reaches it. The route may
    # still refuse the body (422) or the work, never on the camera.
    r = _call(ctx, method, path, body, 2)
    assert r.status_code != 403, (path, r.status_code, r.text)
    assert r.status_code != 404, (path, r.text)


def test_device_settings_take_the_manage_tier(ctx):
    r = ctx.client.get("/api/v1/cameras/3/capabilities", headers=ctx.jwt("mona"))
    assert r.status_code == 403
    r = ctx.client.get("/api/v1/cameras/1/capabilities", headers=ctx.jwt("vera"))
    assert r.status_code == 403


def test_the_current_still_takes_the_view_tier(ctx):
    r = ctx.client.get("/api/v1/cameras/3/snapshot-still", headers=ctx.jwt("vera"))
    assert r.status_code != 403 or "live.view" not in r.text, r.text
    assert not (r.status_code == 403 and "for this camera" in r.text), r.text
    r = ctx.client.get("/api/v1/cameras/1/snapshot-still", headers=ctx.jwt("vera"))
    assert r.status_code == 403
