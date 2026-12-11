# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Giving other users access to a camera (#1154, step 4).

Allowed for a superuser, the camera's owner, or a holder of
``cameras.assign`` who manages that camera. Nobody gives more than they
hold on the camera, and nobody but a superuser changes their own access.

Run with:
    cd server && pytest tests/test_camera_rights.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


def _grant(ctx, username, cid, *, view=True, manage=False, hear=True):
    m = ctx.models
    s = ctx.Session()
    try:
        uid = s.query(m.User).filter_by(username=username).one().id
        s.query(m.CameraPermission).filter_by(user_id=uid, camera_id=cid).delete()
        s.add(m.CameraPermission(user_id=uid, camera_id=cid, can_view=view,
                                 can_manage=manage, can_hear=hear))
        s.commit()
    finally:
        s.close()


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.users")
    # A full_access administrator (not a superuser) managing camera 1 and
    # only viewing camera 2.
    _add_user(env, "mia", ["full_access"], cameras=())
    _grant(env, "mia", 1, manage=True)
    _grant(env, "mia", 2)
    # A delegated assigner who manages camera 1 but may not hear it.
    _add_user(env, "max", ["cameras.view", "cameras.manage", "cameras.assign",
                           "live.view", "live.audio"], cameras=())
    _grant(env, "max", 1, manage=True, hear=False)
    # Manages camera 1 without cameras.assign.
    _add_user(env, "otto", ["cameras.view", "cameras.manage"], cameras=())
    _grant(env, "otto", 1, manage=True)
    # Added camera 3 (so holds its creator grant), nothing else.
    _add_user(env, "olga", ["cameras.view"], cameras=())
    # The user access is given to.
    _add_user(env, "tess", ["cameras.view", "live.audio"], cameras=())
    s = env.Session()
    try:
        env.uid = {u.username: u.id for u in s.query(env.models.User).all()}
        s.query(env.models.Camera).filter_by(id=3).update({"owner_id": env.uid["olga"]})
        s.add(env.models.CameraPermission(user_id=env.uid["olga"], camera_id=3,
                                          can_view=True, can_manage=True))
        s.commit()
    finally:
        s.close()
    return env


def _assign(ctx, as_, cid, who, **flags):
    body = {"user_id": ctx.uid[who], "can_view": True, **flags}
    return ctx.client.post(f"/api/v1/cameras/{cid}/permissions", json=body,
                           headers=ctx.jwt(as_))


def _revoke(ctx, as_, cid, who):
    return ctx.client.delete(f"/api/v1/cameras/{cid}/permissions/{ctx.uid[who]}",
                             headers=ctx.jwt(as_))


def test_full_access_non_owner_can_assign_where_they_manage(ctx):
    r = _assign(ctx, "mia", 1, "tess", can_manage=True)
    assert r.status_code == 200, r.text
    assert r.json()["can_manage"] is True
    assert ctx.client.get("/api/v1/cameras/1/permissions",
                          headers=ctx.jwt("mia")).status_code == 200
    assert _revoke(ctx, "mia", 1, "tess").status_code == 200


@pytest.mark.parametrize("cid", [2, 3])
def test_no_assigning_on_a_camera_one_only_views_or_cannot_see(ctx, cid):
    assert _assign(ctx, "mia", cid, "tess").status_code == 403
    assert ctx.client.get(f"/api/v1/cameras/{cid}/permissions",
                          headers=ctx.jwt("mia")).status_code == 403


def test_managing_without_cameras_assign_is_not_enough(ctx):
    assert _assign(ctx, "otto", 1, "tess").status_code == 403
    _assign(ctx, "admin", 1, "tess")
    assert _revoke(ctx, "otto", 1, "tess").status_code == 403


def test_the_creator_still_assigns_without_cameras_assign(ctx):
    r = _assign(ctx, "olga", 3, "tess", can_hear=False)
    assert r.status_code == 200, r.text
    assert _assign(ctx, "olga", 1, "tess").status_code == 403


def test_nobody_changes_their_own_access(ctx):
    r = _assign(ctx, "mia", 1, "mia", can_manage=True)
    assert r.status_code == 403 and "your own" in r.text
    assert _revoke(ctx, "mia", 1, "mia").status_code == 403


def test_cannot_give_hearing_one_lacks(ctx):
    r = _assign(ctx, "max", 1, "tess", can_hear=True)
    assert r.status_code == 403 and "'hear'" in r.text
    # Left out, a new grant gets no hearing from someone who cannot hear.
    r = _assign(ctx, "max", 1, "tess")
    assert r.status_code == 200 and r.json()["can_hear"] is False


def test_keeping_or_removing_a_right_needs_no_more_than_assigning(ctx):
    _assign(ctx, "admin", 1, "tess", can_hear=True)
    # max cannot hear camera 1, but may leave tess's hearing as it is...
    r = _assign(ctx, "max", 1, "tess", can_hear=True, can_manage=True)
    assert r.status_code == 200 and r.json()["can_hear"] is True
    # ...and take it away, but not give it back.
    assert _assign(ctx, "max", 1, "tess", can_hear=False).status_code == 200
    assert _assign(ctx, "max", 1, "tess", can_hear=True).status_code == 403


def test_unknown_target_is_404(ctx):
    r = ctx.client.post("/api/v1/cameras/1/permissions",
                        json={"user_id": 9999, "can_view": True}, headers=ctx.jwt("mia"))
    assert r.status_code == 404


def test_user_cameras_shows_grant_and_effective_rights(ctx):
    _assign(ctx, "admin", 1, "tess", can_manage=True, can_hear=False)
    body = ctx.client.get(f"/api/v1/users/{ctx.uid['tess']}/cameras",
                          headers=ctx.jwt("admin")).json()
    rows = {c["camera_id"]: c for c in body["cameras"]}
    assert set(rows) == {1, 2, 3}
    one = rows[1]
    assert one["grant"] == {"can_view": True, "can_manage": True, "can_hear": False}
    # tess's role lacks live.view and cameras.manage: the grant alone is not enough.
    assert one["effective"] == {"view": True, "live": False, "manage": False, "hear": False}
    assert one["editable"] is True
    assert rows[2]["grant"] is None and rows[2]["effective"]["view"] is False


def test_user_cameras_lists_only_what_the_caller_may_assign(ctx):
    r = ctx.client.get(f"/api/v1/users/{ctx.uid['tess']}/cameras", headers=ctx.jwt("max"))
    assert r.status_code == 200
    (row,) = r.json()["cameras"]
    assert row["camera_id"] == 1
    assert row["may_give"] == {"view": True, "manage": True, "hear": False}
    own = ctx.client.get(f"/api/v1/users/{ctx.uid['max']}/cameras", headers=ctx.jwt("max"))
    assert [c["editable"] for c in own.json()["cameras"]] == [False]
    assert ctx.client.get(f"/api/v1/users/{ctx.uid['max']}/cameras",
                          headers=ctx.jwt("tess")).status_code == 403


def test_assignable_users_for_assigners_only(ctx):
    r = ctx.client.get("/api/v1/users/assignable", params={"q": "te"}, headers=ctx.jwt("max"))
    assert r.status_code == 200
    assert [u["username"] for u in r.json()["users"]] == ["tess"]
    names = [u["username"] for u in ctx.client.get(
        "/api/v1/users/assignable", headers=ctx.jwt("olga")).json()["users"]]
    assert "olga" not in names and "tess" in names
    assert set(ctx.client.get("/api/v1/users/assignable",
                              headers=ctx.jwt("olga")).json()["users"][0]) == {
        "id", "username", "first_name", "last_name"}
    assert ctx.client.get("/api/v1/users/assignable",
                          headers=ctx.jwt("tess")).status_code == 403
