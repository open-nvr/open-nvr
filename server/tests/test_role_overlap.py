# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Roles that add nothing when held together (POST /roles/overlap).

The user dialog says so next to a role whose permissions and camera access
the person's other roles already give.

Run with:
    cd server && pytest tests/test_role_overlap.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.roles", "routers.camera_groups")
    env.big = _add_user(env, "big", ["alerts.view", "audit.view", "live.view"], cameras=())
    env.small = _add_user(env, "small", ["alerts.view"], cameras=())
    env.other = _add_user(env, "other", ["audit.view"], cameras=())
    env.wild = _add_user(env, "wild", ["full_access"], cameras=())
    return env


def _overlap(ctx, ids, who="admin"):
    return ctx.client.post("/api/v1/roles/overlap", json={"role_ids": ids}, headers=ctx.jwt(who))


def _redundant(ctx, ids):
    r = _overlap(ctx, ids)
    assert r.status_code == 200, r.text
    return {i["role_id"]: i["covered_by"] for i in r.json()["redundant"]}


def _group(ctx, name, cams, role_id, **tiers):
    gid = ctx.client.post("/api/v1/camera-groups/", json={"name": name, "camera_ids": cams},
                          headers=ctx.jwt("admin")).json()["id"]
    r = ctx.client.put(f"/api/v1/camera-groups/{gid}/roles/{role_id}", json=tiers,
                       headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text
    return gid


def test_a_role_inside_another_is_named(ctx):
    assert _redundant(ctx, [ctx.big, ctx.small]) == {ctx.small: ["role-big"]}


def test_one_role_or_unrelated_roles_add_something(ctx):
    assert _redundant(ctx, [ctx.small]) == {}
    assert _redundant(ctx, [ctx.small, ctx.other]) == {}
    assert _redundant(ctx, [ctx.small, 9999]) == {}


def test_covered_only_by_the_others_together(ctx):
    both = _add_user(ctx, "both", ["alerts.view", "audit.view"], cameras=())
    # The last role is dropped first: the two before it together cover it.
    assert _redundant(ctx, [ctx.small, ctx.other, both]) == {both: []}
    # Listed first, it is kept and covers each of the others alone.
    assert _redundant(ctx, [both, ctx.small, ctx.other]) == {
        ctx.small: ["role-both"], ctx.other: ["role-both"]}


def test_of_two_equal_roles_the_first_is_kept(ctx):
    twin = _add_user(ctx, "twin", ["alerts.view"], cameras=())
    assert _redundant(ctx, [ctx.small, twin]) == {twin: ["role-small"]}
    assert _redundant(ctx, [twin, ctx.small]) == {ctx.small: ["role-twin"]}


def test_full_access_covers_every_permission(ctx):
    assert _redundant(ctx, [ctx.wild, ctx.big]) == {ctx.big: ["role-wild"]}


def test_camera_access_counts(ctx):
    # small gives camera 1 that big does not: no longer redundant.
    _group(ctx, "Gate", [1], ctx.small, view=True)
    assert _redundant(ctx, [ctx.big, ctx.small]) == {}
    # big reaching camera 1 too makes small redundant again.
    _group(ctx, "Gate2", [1, 2], ctx.big, view=True)
    assert _redundant(ctx, [ctx.big, ctx.small]) == {ctx.small: ["role-big"]}


def test_the_all_cameras_group_covers_any_camera(ctx):
    _group(ctx, "Gate", [1], ctx.small, view=True)
    s = ctx.Session()
    try:
        from services.camera_groups import ensure_all_group

        all_id = ensure_all_group(s).id
    finally:
        s.close()
    ctx.client.put(f"/api/v1/camera-groups/{all_id}/roles/{ctx.big}", json={"view": True},
                   headers=ctx.jwt("admin"))
    assert _redundant(ctx, [ctx.big, ctx.small]) == {ctx.small: ["role-big"]}


def test_readers_only(ctx):
    assert _overlap(ctx, [ctx.big, ctx.small], who="vera").status_code == 403
