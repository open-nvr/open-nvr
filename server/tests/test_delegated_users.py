# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Delegated user administration (services/delegation.py).

``users.view`` and ``users.manage`` open the users routes to a non-superuser
once a superuser switches delegated administration on, and then only on
people strictly below them, giving only what they hold. Permanent deletion
and superuser status stay with superusers.

Run with:
    cd server && pytest tests/test_delegated_users.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

DELEGATE = ["users.view", "users.manage", "cameras.view", "live.view", "recordings.view"]


@pytest.fixture
def ctx(env, monkeypatch):  # noqa: F811 - the shared fixture
    import routers.users as users_router

    monkeypatch.setattr(users_router, "require_mfa_code", lambda *a, **k: None)
    _mount(env, "routers.users", "routers.delegation")
    _add_user(env, "dee", DELEGATE)
    _add_user(env, "low", ["cameras.view"], cameras=())
    _add_user(env, "peer", DELEGATE)
    _add_user(env, "wide", ["cameras.view", "settings.manage"], cameras=())
    _add_user(env, "wilma", ["full_access"], cameras=())
    s = env.Session()
    try:
        env.uid = {u.username: u.id for u in s.query(env.models.User).all()}
        env.rid = {r.name: r.id for r in s.query(env.models.Role).all()}
    finally:
        s.close()
    return env


def _switch(ctx, on: bool):
    r = ctx.client.put("/api/v1/admin/delegation", json={"enabled": on}, headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text
    return r.json()


def _put(ctx, who, body, as_="dee"):
    return ctx.client.put(f"/api/v1/users/{ctx.uid[who]}", json=body, headers=ctx.jwt(as_))


# ── the switch ─────────────────────────────────────────────────────────

def test_off_by_default_the_permissions_do_nothing(ctx):
    r = ctx.client.get("/api/v1/users/", headers=ctx.jwt("dee"))
    assert r.status_code == 403
    assert "off on this site" in r.json()["detail"]
    assert _put(ctx, "low", {"first_name": "L"}).status_code == 403


def test_switch_is_superuser_only_and_lists_all_access_people(ctx):
    assert ctx.client.get("/api/v1/admin/delegation", headers=ctx.jwt("dee")).status_code == 403
    assert ctx.client.put("/api/v1/admin/delegation", json={"enabled": True},
                          headers=ctx.jwt("dee")).status_code == 403
    view = ctx.client.get("/api/v1/admin/delegation", headers=ctx.jwt("admin")).json()
    assert view["enabled"] is False
    assert "wilma" in [p["username"] for p in view["all_access_people"]]
    assert "admin" not in [p["username"] for p in view["all_access_people"]]
    assert _switch(ctx, True)["enabled"] is True


def test_switch_lists_who_gains_administration_with_it(ctx):
    """users.*, roles.* and permissions.manage did nothing for these people
    until now; the superuser sees who holds them, and which, before turning
    delegation on. Full-access holders are listed separately."""
    view = ctx.client.get("/api/v1/admin/delegation", headers=ctx.jwt("admin")).json()
    held = {p["username"]: p["permissions"] for p in view["administering_people"]}
    assert held["dee"] == ["users.view", "users.manage"]
    assert held["peer"] == ["users.view", "users.manage"]
    assert "low" not in held and "wide" not in held
    assert "wilma" not in held and "admin" not in held


# ── reading ────────────────────────────────────────────────────────────

def test_users_view_lists_people(ctx):
    _switch(ctx, True)
    r = ctx.client.get("/api/v1/users/", headers=ctx.jwt("dee"))
    assert r.status_code == 200, r.text
    assert ctx.client.get(f"/api/v1/users/{ctx.uid['low']}/permissions",
                          headers=ctx.jwt("dee")).status_code == 200
    # Without the permission, nothing, switch or not.
    assert ctx.client.get("/api/v1/users/", headers=ctx.jwt("low")).status_code == 403


# ── whom ───────────────────────────────────────────────────────────────

def test_the_superuser_does_not_exist_for_a_delegated_admin(ctx):
    """The system administrator account answers 404, as an unknown id does
    (services.owner): the refusal never says who or what it is."""
    _switch(ctx, True)
    r = _put(ctx, "admin", {"first_name": "X"})
    assert r.status_code == 404 and r.json()["detail"] == "User not found", r.text
    r = ctx.client.delete(f"/api/v1/users/{ctx.uid['admin']}", headers=ctx.jwt("dee"))
    assert r.status_code == 404, r.text


@pytest.mark.parametrize("who, why", [
    ("wilma", "full access"), ("peer", "exactly what you hold"),
    ("wide", "settings.manage"), ("dee", "your own account"),
])
def test_never_above_equal_or_self(ctx, who, why):
    _switch(ctx, True)
    r = _put(ctx, who, {"first_name": "X"})
    assert r.status_code == 403, r.text
    assert why in r.json()["detail"]
    r = ctx.client.delete(f"/api/v1/users/{ctx.uid[who]}", headers=ctx.jwt("dee"))
    assert r.status_code in (400, 403), r.text


def test_wider_cameras_are_above(ctx):
    _switch(ctx, True)
    _add_user(ctx, "eyes", ["cameras.view"], cameras=(1, 2))
    s = ctx.Session()
    try:
        uid = s.query(ctx.models.User).filter_by(username="eyes").one().id
    finally:
        s.close()
    r = ctx.client.put(f"/api/v1/users/{uid}", json={"first_name": "E"}, headers=ctx.jwt("dee"))
    assert r.status_code == 403 and "cameras" in r.json()["detail"]


def test_someone_below_can_be_edited_deactivated_and_reactivated(ctx):
    _switch(ctx, True)
    assert _put(ctx, "low", {"first_name": "Lo", "email": "lo@example.com"}).status_code == 200
    r = ctx.client.delete(f"/api/v1/users/{ctx.uid['low']}", headers=ctx.jwt("dee"))
    assert r.status_code == 200, r.text
    r = ctx.client.post(f"/api/v1/users/{ctx.uid['low']}/activate", headers=ctx.jwt("dee"))
    assert r.status_code == 200, r.text
    s = ctx.Session()
    try:
        from models import SystemEvent

        import json

        states = [json.loads(e.data)["action"] for e in s.query(SystemEvent).filter_by(
            event_type="delegated_admin_action")]
    finally:
        s.close()
    assert {"user.update", "user.deactivate", "user.activate"} <= set(states)


# ── what ───────────────────────────────────────────────────────────────

def test_superuser_status_username_and_permanent_delete_stay_with_superusers(ctx):
    _switch(ctx, True)
    # A site has one superuser: nobody is made one (422, not merely refused).
    assert _put(ctx, "low", {"is_superuser": True}).status_code == 422
    assert _put(ctx, "low", {"username": "lowly"}).status_code == 403
    r = ctx.client.delete(f"/api/v1/users/{ctx.uid['low']}/permanent", headers=ctx.jwt("dee"))
    assert r.status_code == 403
    r = ctx.client.post("/api/v1/users/", headers=ctx.jwt("dee"), json={
        "username": "boss", "email": "boss@example.com", "password": "Passw0rdXyz!",
        "role_id": ctx.rid["role-low"], "is_superuser": True})
    assert r.status_code == 422


def test_roles_given_must_be_within_the_actor(ctx):
    _switch(ctx, True)
    assert _put(ctx, "low", {"role_id": ctx.rid["role-wilma"]}).status_code == 403
    assert _put(ctx, "low", {"role_id": ctx.rid["role-wide"]}).status_code == 403
    assert _put(ctx, "low", {"role_id": ctx.rid["admin"]}).status_code == 403
    r = ctx.client.put(f"/api/v1/users/{ctx.uid['low']}/roles", headers=ctx.jwt("dee"),
                       json={"extra_role_ids": [ctx.rid["role-wide"]]})
    assert r.status_code == 403 and "settings.manage" in r.json()["detail"]
    _add_user(ctx, "tmp", ["live.view"], cameras=())
    s = ctx.Session()
    try:
        small = s.query(ctx.models.Role).filter_by(name="role-tmp").one().id
    finally:
        s.close()
    r = ctx.client.put(f"/api/v1/users/{ctx.uid['low']}/roles", headers=ctx.jwt("dee"),
                       json={"extra_role_ids": [small]})
    assert r.status_code == 200, r.text


def test_overrides_give_only_what_the_actor_holds(ctx):
    _switch(ctx, True)
    url = f"/api/v1/users/{ctx.uid['low']}/permission-overrides"
    r = ctx.client.put(url, json={"settings.manage": "allow"}, headers=ctx.jwt("dee"))
    assert r.status_code == 403 and "settings.manage" in r.json()["detail"]
    r = ctx.client.put(url, json={"live.view": "allow"}, headers=ctx.jwt("dee"))
    assert r.status_code == 200, r.text
    r = ctx.client.put(url, json={"cameras.view": "deny"}, headers=ctx.jwt("dee"))
    assert r.status_code == 200, r.text
    r = ctx.client.put(url, json={"full_access": "deny"}, headers=ctx.jwt("dee"))
    assert r.status_code == 403


def test_create_with_a_role_within_the_actor(ctx):
    _switch(ctx, True)
    body = {"username": "newbie", "email": "newbie@example.com", "password": "Passw0rdXyz!"}
    r = ctx.client.post("/api/v1/users/", headers=ctx.jwt("dee"),
                        json={**body, "role_id": ctx.rid["role-wilma"]})
    assert r.status_code == 403
    r = ctx.client.post("/api/v1/users/", headers=ctx.jwt("dee"),
                        json={**body, "role_id": ctx.rid["role-low"]})
    assert r.status_code == 200, r.text


def test_superuser_unchanged_with_the_switch_off(ctx):
    r = ctx.client.put(f"/api/v1/users/{ctx.uid['wilma']}", json={"first_name": "W"},
                       headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text


def test_my_permissions_says_whether_delegation_is_on(ctx):
    me = ctx.client.get("/api/v1/users/me/permissions", headers=ctx.jwt("dee")).json()
    assert me["delegated_admin"] is False and "users.manage" in me["permissions"]
    _switch(ctx, True)
    me = ctx.client.get("/api/v1/users/me/permissions", headers=ctx.jwt("dee")).json()
    assert me["delegated_admin"] is True
