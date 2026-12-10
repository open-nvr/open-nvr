# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The cameras router decides camera rights one way (P1-2).

Every per-camera route takes the permission for the action AND the camera
at a tier (services.camera_scope.require_camera): ``view`` (owner, can_view
grant) for reading, ``manage`` (owner, can_manage grant) for configuring
and PTZ. Before, edit, delete, PTZ, the stream URLs, the snapshot and the
transport settings accepted the owner only, ignoring grants, and the
camera's details ignored an API token's camera allow-list.

Run with:
    cd server && pytest tests/test_cameras_two_layers.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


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
    _mount(env, "routers.cameras")
    # Manager: may manage cameras and steer them, granted camera 2 to manage
    # and camera 3 to view only. Owns nothing.
    _add_user(env, "mona", ["cameras.view", "cameras.manage", "ptz.control", "live.view"],
              cameras=(3,))
    _grant(env, "mona", 2, can_view=True, can_manage=True)
    return env


def test_details_follow_the_view_grant(ctx):
    assert ctx.client.get("/api/v1/cameras/3", headers=ctx.jwt("vera")).status_code == 200
    assert ctx.client.get("/api/v1/cameras/1", headers=ctx.jwt("vera")).status_code == 403
    assert ctx.client.get("/api/v1/cameras/99", headers=ctx.jwt("vera")).status_code == 404


def test_a_manage_grant_edits_a_camera_it_does_not_own(ctx):
    r = ctx.client.put("/api/v1/cameras/2", json={"name": "lobby"}, headers=ctx.jwt("mona"))
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "lobby"


def test_a_view_grant_does_not_edit_or_delete(ctx):
    r = ctx.client.put("/api/v1/cameras/3", json={"name": "x"}, headers=ctx.jwt("mona"))
    assert r.status_code == 403
    assert ctx.client.delete("/api/v1/cameras/3", headers=ctx.jwt("mona")).status_code == 403


def test_the_permission_layer_still_applies(ctx):
    # vera holds a view grant but not cameras.manage: refused before the camera.
    r = ctx.client.put("/api/v1/cameras/3", json={"name": "x"}, headers=ctx.jwt("vera"))
    assert r.status_code == 403
    r = ctx.client.post("/api/v1/cameras/3/probe-transport", headers=ctx.jwt("vera"))
    assert r.status_code == 403


def test_ptz_needs_the_manage_tier(ctx):
    r = ctx.client.get("/api/v1/cameras/3/ptz/presets", headers=ctx.jwt("mona"))
    assert r.status_code == 403
    # Camera 2 is managed: the camera check passes; the fixture camera has
    # no ONVIF credentials, which is the next refusal.
    r = ctx.client.get("/api/v1/cameras/2/ptz/presets", headers=ctx.jwt("mona"))
    assert r.status_code == 400 and "credentials" in r.json()["detail"]


def test_stream_urls_follow_the_view_grant(ctx):
    r = ctx.client.get("/api/v1/cameras/3/stream/urls", headers=ctx.jwt("vera"))
    assert r.status_code != 403, r.text
    r = ctx.client.get("/api/v1/cameras/1/stream/urls", headers=ctx.jwt("vera"))
    assert r.status_code == 403


def test_permission_check_route_matches(ctx):
    def check(who, cam, manage):
        r = ctx.client.get(f"/api/v1/cameras/{cam}/permissions/check",
                           params={"require_manage": manage}, headers=ctx.jwt(who))
        return r.json()["allowed"]

    assert check("mona", 2, True) is True
    assert check("mona", 3, True) is False
    assert check("mona", 3, False) is True
    assert check("vera", 1, False) is False


def test_a_token_stays_inside_its_camera_list(ctx):
    from tests.test_api_tokens import _as, _mint

    _mount(ctx, "routers.api_tokens")
    tok = _mint(ctx, camera_ids=[1])
    token = tok["token"]
    assert ctx.client.get("/api/v1/cameras/1", headers=_as(token)).status_code == 200
    assert ctx.client.get("/api/v1/cameras/2", headers=_as(token)).status_code == 403
