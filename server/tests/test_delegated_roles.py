# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Delegated role administration (services/delegation.py).

``roles.view``, ``roles.manage`` and ``permissions.manage`` open the roles
and role-permission routes to a non-superuser once delegated administration
is on. A role is shared, so a delegate changes it only when every holder is
below them, they do not hold it, and its permissions before and after are
within their own. Single sign-on's roles keep their name.

Run with:
    cd server && pytest tests/test_delegated_roles.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

ADMIN_PERMS = ["roles.view", "roles.manage", "permissions.manage", "users.manage",
               "cameras.view", "live.view", "recordings.view"]


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.roles", "routers.permissions", "routers.delegation")
    _add_user(env, "rae", ADMIN_PERMS)
    _add_user(env, "low", ["cameras.view"], cameras=())
    _add_user(env, "wide", ["cameras.view", "settings.manage"], cameras=())
    _add_user(env, "reader", ["roles.view"], cameras=())
    s = env.Session()
    try:
        env.rid = {r.name: r.id for r in s.query(env.models.Role).all()}
        env.pid = {p.name: p.id for p in s.query(env.models.Permission).all()}
    finally:
        s.close()
    r = env.client.put("/api/v1/admin/delegation", json={"enabled": True},
                       headers=env.jwt("admin"))
    assert r.status_code == 200, r.text
    return env


def _set(ctx, role, names, as_="rae"):
    return ctx.client.put(f"/api/v1/permissions/roles/{ctx.rid[role]}", headers=ctx.jwt(as_),
                          json={"permission_ids": [ctx.pid[n] for n in names]})


def test_reading_roles_and_the_catalogue(ctx):
    for who in ("rae", "reader"):
        assert ctx.client.get("/api/v1/roles/", headers=ctx.jwt(who)).status_code == 200
        assert ctx.client.get("/api/v1/permissions/", headers=ctx.jwt(who)).status_code == 200
    assert ctx.client.get("/api/v1/roles/", headers=ctx.jwt("low")).status_code == 403
    r = ctx.client.post("/api/v1/roles/", json={"name": "x"}, headers=ctx.jwt("reader"))
    assert r.status_code == 403


def test_off_switch_closes_the_roles_routes(ctx):
    ctx.client.put("/api/v1/admin/delegation", json={"enabled": False}, headers=ctx.jwt("admin"))
    r = ctx.client.get("/api/v1/roles/", headers=ctx.jwt("rae"))
    assert r.status_code == 403 and "off on this site" in r.json()["detail"]


def test_create_rename_delete_a_custom_role(ctx):
    r = ctx.client.post("/api/v1/roles/", json={"name": "guards"}, headers=ctx.jwt("rae"))
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    r = ctx.client.put(f"/api/v1/roles/{rid}", json={"name": "night guards"},
                       headers=ctx.jwt("rae"))
    assert r.status_code == 200, r.text
    assert ctx.client.delete(f"/api/v1/roles/{rid}", headers=ctx.jwt("rae")).status_code == 204


def test_a_copy_gives_only_what_the_actor_holds(ctx):
    r = ctx.client.post("/api/v1/roles/", json={"name": "wide copy", "copy_from": ctx.rid["role-wide"]},
                        headers=ctx.jwt("rae"))
    assert r.status_code == 403 and "settings.manage" in r.json()["detail"]
    s = ctx.Session()
    try:
        assert s.query(ctx.models.Role).filter_by(name="wide copy").first() is None
    finally:
        s.close()
    r = ctx.client.post("/api/v1/roles/", json={"name": "low copy", "copy_from": ctx.rid["role-low"]},
                        headers=ctx.jwt("rae"))
    assert r.status_code == 201, r.text


def test_role_permissions_only_within_the_actor(ctx):
    assert _set(ctx, "role-low", ["cameras.view", "live.view"]).status_code == 204
    r = _set(ctx, "role-low", ["cameras.view", "settings.manage"])
    assert r.status_code == 403 and "settings.manage" in r.json()["detail"]
    r = _set(ctx, "role-low", ["full_access"])
    assert r.status_code == 403


@pytest.mark.parametrize("role, why", [
    ("role-wide", "settings.manage"),   # holds what rae lacks
    ("role-rae", "You hold"),           # her own role
    ("admin", "Only an administrator"),  # full_access
])
def test_roles_out_of_reach(ctx, role, why):
    r = _set(ctx, role, ["cameras.view"])
    assert r.status_code == 403 and why in r.json()["detail"], r.text
    r = ctx.client.put(f"/api/v1/roles/{ctx.rid[role]}", json={"description": "d"},
                       headers=ctx.jwt("rae"))
    assert r.status_code == 403


def test_a_role_held_by_someone_above_is_out_of_reach(ctx):
    # role-low is within rae, but "wide" also holds it as an extra role.
    s = ctx.Session()
    try:
        wide = s.query(ctx.models.User).filter_by(username="wide").one()
        s.add(ctx.models.UserExtraRole(user_id=wide.id, role_id=ctx.rid["role-low"]))
        s.commit()
    finally:
        s.close()
    r = _set(ctx, "role-low", ["cameras.view"])
    assert r.status_code == 403 and "wide holds it" in r.json()["detail"]


def test_single_sign_on_roles_keep_their_name(ctx, monkeypatch):
    from services import oidc

    real = oidc.load
    monkeypatch.setattr(oidc, "load", lambda db: {**real(db), "role_map": {"g": "role-low"}})
    r = ctx.client.put(f"/api/v1/roles/{ctx.rid['role-low']}", json={"name": "renamed"},
                       headers=ctx.jwt("rae"))
    assert r.status_code == 403 and "Single sign-on" in r.json()["detail"]
    # Its permissions can still change within the actor.
    assert _set(ctx, "role-low", ["cameras.view", "live.view"]).status_code == 204


def test_custom_permission_rows_stay_with_superusers(ctx):
    r = ctx.client.delete(f"/api/v1/permissions/{ctx.pid['cameras.view']}",
                          headers=ctx.jwt("rae"))
    assert r.status_code == 403
