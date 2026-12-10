# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Camera groups (RBAC P6-1).

A role or a person given a group reaches every camera in it at the ticked
tiers, including cameras added later; hearing needs sight; only superusers
change groups; the access report names the group.

From the shared fixture: admin (superuser), vera (viewer role: cameras.view,
live.view, recordings.view; granted camera 3), cameras 1-3.
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.camera_groups", "routers.access_report", "routers.cameras")
    _add_user(env, "rae", ["roles.view", "audit.view"], cameras=())
    return env


def _as(ctx, who):
    return ctx.jwt(who)


def _create(ctx, name, cams, who="admin"):
    return ctx.client.post("/api/v1/camera-groups/", json={"name": name, "camera_ids": cams},
                           headers=_as(ctx, who))


def _visible(ctx, who):
    from models import User
    from services.camera_scope import manageable_camera_ids, visible_camera_ids

    s = ctx.Session()
    try:
        u = s.query(User).filter_by(username=who).one()
        return visible_camera_ids(s, u), manageable_camera_ids(s, u)
    finally:
        s.close()


def test_only_superusers_change_groups_and_readers_read(ctx):
    assert _create(ctx, "Gate", [1], who="rae").status_code == 403
    r = _create(ctx, "Gate", [1])
    assert r.status_code == 201, r.text
    gid = r.json()["id"]
    body = ctx.client.get("/api/v1/camera-groups/", headers=_as(ctx, "rae")).json()
    assert [g["name"] for g in body["groups"]] == ["All cameras", "Gate"]  # the built-in group first
    assert "cameras" not in body                     # the editor's list is for superusers
    assert ctx.client.get("/api/v1/camera-groups/", headers=_as(ctx, "vera")).status_code == 403
    assert ctx.client.put(f"/api/v1/camera-groups/{gid}/roles/{ctx.ids['viewer_role']}",
                          json={"view": True}, headers=_as(ctx, "rae")).status_code == 403


def test_a_role_given_a_group_reaches_its_cameras_and_later_ones(ctx):
    gid = _create(ctx, "Entrances", [1]).json()["id"]
    assert _visible(ctx, "vera")[0] == {3}
    r = ctx.client.put(f"/api/v1/camera-groups/{gid}/roles/{ctx.ids['viewer_role']}",
                       json={"view": True}, headers=_as(ctx, "admin"))
    assert r.status_code == 200, r.text
    assert _visible(ctx, "vera") == ({1, 3}, set())
    # A camera added to the group later is covered at once.
    ctx.client.put(f"/api/v1/camera-groups/{gid}", json={"camera_ids": [1, 2]},
                   headers=_as(ctx, "admin"))
    assert _visible(ctx, "vera")[0] == {1, 2, 3}
    # Through the API too.
    r = ctx.client.get("/api/v1/cameras/", headers=_as(ctx, "vera"))
    assert {c["id"] for c in r.json()["cameras"]} == {1, 2, 3}
    # All tiers off takes the group away.
    ctx.client.put(f"/api/v1/camera-groups/{gid}/roles/{ctx.ids['viewer_role']}",
                   json={}, headers=_as(ctx, "admin"))
    assert _visible(ctx, "vera")[0] == {3}


def test_a_person_given_a_group_with_manage(ctx):
    gid = _create(ctx, "Yard", [2]).json()["id"]
    ctx.client.put(f"/api/v1/camera-groups/{gid}/users/{ctx.ids['viewer']}",
                   json={"view": True, "manage": True}, headers=_as(ctx, "admin"))
    assert _visible(ctx, "vera") == ({2, 3}, {2})


def test_hearing_needs_sight(ctx):
    gid = _create(ctx, "Hall", [1]).json()["id"]
    r = ctx.client.put(f"/api/v1/camera-groups/{gid}/users/{ctx.ids['viewer']}",
                       json={"hear": True}, headers=_as(ctx, "admin"))
    assert r.status_code == 400


def test_explain_and_the_access_report_name_the_group(ctx):
    from models import Camera, User
    from services.camera_scope import explain_camera

    gid = _create(ctx, "Lobby", [1]).json()["id"]
    ctx.client.put(f"/api/v1/camera-groups/{gid}/roles/{ctx.ids['viewer_role']}",
                   json={"view": True, "hear": True}, headers=_as(ctx, "admin"))
    s = ctx.Session()
    try:
        vera = s.query(User).filter_by(username="vera").one()
        cam = s.get(Camera, 1)
        assert explain_camera(s, vera, cam, "view") == (True, "group", "Lobby")
        assert explain_camera(s, vera, cam, "hear") == (True, "group", "Lobby")
        assert explain_camera(s, vera, cam, "manage").allowed is False
    finally:
        s.close()
    body = ctx.client.get("/api/v1/access-report/cameras/1", headers=_as(ctx, "rae")).json()
    vera_row = next(p for p in body["people"] if p["username"] == "vera")
    assert vera_row["rights"]["watch_live"]["camera_source"] == "group"
    assert vera_row["rights"]["watch_live"]["camera_via"] == "Lobby"


def test_names_are_unique_cameras_must_exist_and_writes_are_audited(ctx):
    from models import AuditLog

    assert _create(ctx, "Dup", [1]).status_code == 201
    assert _create(ctx, "Dup", [2]).status_code == 409
    assert _create(ctx, "Ghost", [999]).status_code == 400
    gid = _create(ctx, "Gone", [1]).json()["id"]
    assert ctx.client.delete(f"/api/v1/camera-groups/{gid}",
                             headers=_as(ctx, "admin")).status_code == 204
    s = ctx.Session()
    try:
        actions = {a.action for a in s.query(AuditLog).all()}
    finally:
        s.close()
    assert {"camera_group.create", "camera_group.delete"} <= actions
