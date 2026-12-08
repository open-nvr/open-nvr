# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Several roles per user (#1154 step 6).

A user keeps their primary role (``users.role_id``) and may hold extra
roles; they hold the permissions of all their roles added together, and
per-user overrides still win. Only a superuser sets extra roles
(``PUT /users/{id}/roles``); a role held as an extra one cannot be deleted.

Run with:
    cd server && pytest tests/test_user_extra_roles.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.users", "routers.roles")
    env.auditor = _add_user(env, "aud", ["alerts.view", "audit.view"], cameras=())
    s = env.Session()
    try:
        env.uid = {u.username: u.id for u in s.query(env.models.User).all()}
        env.rid = {r.name: r.id for r in s.query(env.models.Role).all()}
    finally:
        s.close()
    return env


def _set(ctx, who, role_ids, as_="admin"):
    return ctx.client.put(f"/api/v1/users/{ctx.uid[who]}/roles",
                          json={"extra_role_ids": role_ids}, headers=ctx.jwt(as_))


def _mine(ctx, who):
    return set(ctx.client.get("/api/v1/users/me/permissions",
                              headers=ctx.jwt(who)).json()["permissions"])


def test_an_extra_role_adds_its_permissions(ctx):
    assert "alerts.view" not in _mine(ctx, "vera")
    r = _set(ctx, "vera", [ctx.rid["role-aud"]])
    assert r.status_code == 200, r.text
    assert r.json()["extra_role_names"] == ["role-aud"]
    assert r.json()["role_name"] == "viewer"
    mine = _mine(ctx, "vera")
    assert {"alerts.view", "audit.view", "live.view"} <= mine
    # Clearing the list takes them away again.
    assert _set(ctx, "vera", []).json()["extra_role_names"] == []
    assert "alerts.view" not in _mine(ctx, "vera")


def test_an_override_still_wins_over_an_extra_role(ctx):
    _set(ctx, "vera", [ctx.rid["role-aud"]])
    r = ctx.client.put(f"/api/v1/users/{ctx.uid['vera']}/permission-overrides",
                       json={"alerts.view": "deny"}, headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text
    assert "alerts.view" not in _mine(ctx, "vera")
    assert "audit.view" in _mine(ctx, "vera")


def test_the_permissions_view_names_the_role_that_gives_each(ctx):
    _set(ctx, "vera", [ctx.rid["role-aud"]])
    body = ctx.client.get(f"/api/v1/users/{ctx.uid['vera']}/permissions",
                          headers=ctx.jwt("admin")).json()
    src = {p["name"]: p["source"] for p in body["permissions"]}
    assert body["roles"] == ["viewer", "role-aud"]
    assert src["live.view"] == "role:viewer"
    assert src["audit.view"] == "role:role-aud"


def test_the_primary_role_in_the_list_is_ignored(ctx):
    r = _set(ctx, "vera", [ctx.rid["viewer"], ctx.rid["role-aud"]])
    assert r.status_code == 200 and r.json()["extra_role_ids"] == [ctx.rid["role-aud"]]


def test_an_unknown_role_changes_nothing(ctx):
    _set(ctx, "vera", [ctx.rid["role-aud"]])
    r = _set(ctx, "vera", [ctx.rid["admin"], 9999])
    assert r.status_code == 404 and "9999" in r.text
    users = ctx.client.get("/api/v1/users/", headers=ctx.jwt("admin")).json()["users"]
    assert {u["username"]: u["extra_role_names"] for u in users}["vera"] == ["role-aud"]


def test_only_a_superuser_sets_roles(ctx):
    assert _set(ctx, "vera", [ctx.rid["role-aud"]], as_="vera").status_code == 403
    assert _set(ctx, "vera", [ctx.rid["role-aud"]], as_="aud").status_code == 403


def test_a_role_held_as_an_extra_cannot_be_deleted(ctx):
    s = ctx.Session()
    try:
        spare = ctx.models.Role(name="spare")
        s.add(spare)
        s.commit()
        spare_id = spare.id
    finally:
        s.close()
    _set(ctx, "vera", [spare_id])
    r = ctx.client.delete(f"/api/v1/roles/{spare_id}", headers=ctx.jwt("admin"))
    assert r.status_code == 400
    _set(ctx, "vera", [])
    r = ctx.client.delete(f"/api/v1/roles/{spare_id}", headers=ctx.jwt("admin"))
    assert r.status_code == 204
