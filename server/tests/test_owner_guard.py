# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The system administrator account is nobody's to act on, its own included.

docs/design/single-superuser-plan.md, step S2. A superuser is the
deployment's system administrator: anyone else asking about or changing that
account gets 404, exactly what an unknown id gets; the account itself may
read its own records but changes only its password and two-factor sign-in.
Until sites keep a single superuser, a second superuser counts as "anyone
else".

Run with:
    cd server && pytest tests/test_owner_guard.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.users", "routers.camera_groups", "routers.cameras",
           "routers.api_tokens")
    m = env.models
    s = env.Session()
    try:
        admin = s.query(m.User).filter_by(username="admin").one()
        admin.email, admin.first_name = "owner@example.com", "Own"
        other = m.User(mfa_enabled=True, username="root2", email="r2@x", hashed_password="h",
                       is_active=True, is_superuser=True, role_id=admin.role_id)
        s.add(other)
        s.commit()
        env.owner_id, env.other_id = admin.id, other.id
        env.vera_id = s.query(m.User).filter_by(username="vera").one().id
    finally:
        s.close()
    return env


def _r(ctx, who, method, path, body=None):
    kwargs = {"json": body} if body is not None else {}
    return getattr(ctx.client, method)(path, headers=ctx.jwt(who), **kwargs)


def _routes(uid):
    u = f"/api/v1/users/{uid}"
    return [
        ("get", u, None),
        ("put", u, {"first_name": "x"}),
        ("delete", u, None),
        ("delete", u + "/permanent", None),
        ("post", u + "/activate", None),
        ("get", u + "/permissions", None),
        ("put", u + "/permission-overrides", {"live.view": "deny"}),
        ("put", u + "/roles", {"extra_role_ids": []}),
        ("get", u + "/access-expiry", None),
        ("get", u + "/cameras", None),
        ("get", u + "/mfa/factors", None),
        ("get", f"/api/v1/camera-groups/access/users/{uid}", None),
        ("put", f"/api/v1/camera-groups/access/users/{uid}", {"groups": []}),
    ]


def test_another_account_finds_no_superuser_there(ctx):
    for method, path, body in _routes(ctx.owner_id):
        r = _r(ctx, "root2", method, path, body)
        assert r.status_code == 404, (method, path, r.status_code, r.text)
        assert r.json()["detail"] == "User not found", path


def test_camera_access_cannot_be_given_to_a_superuser(ctx):
    r = _r(ctx, "root2", "post", "/api/v1/cameras/1/permissions",
           {"user_id": ctx.owner_id, "can_view": True})
    assert r.status_code == 404, r.text


def test_the_superuser_reads_its_own_records_but_changes_none(ctx):
    u = f"/api/v1/users/{ctx.owner_id}"
    for path in (u, u + "/permissions", u + "/access-expiry", u + "/mfa/factors"):
        assert _r(ctx, "admin", "get", path).status_code == 200, path
    for method, path, body in (
        ("put", u, {"first_name": "x"}),
        ("put", u + "/permission-overrides", {"live.view": "deny"}),
        ("put", u + "/roles", {"extra_role_ids": []}),
        ("put", f"/api/v1/camera-groups/access/users/{ctx.owner_id}", {"groups": []}),
    ):
        r = _r(ctx, "admin", method, path, body)
        assert r.status_code == 403, (path, r.status_code, r.text)
        assert "system administrator" in r.json()["detail"], path
    # Deleting yourself was refused before; it still is.
    assert _r(ctx, "admin", "delete", u).status_code == 400


def test_the_superuser_profile_is_locked_but_unchanged_values_pass(ctx):
    r = _r(ctx, "admin", "put", "/api/v1/users/me", {"first_name": "Someone"})
    assert r.status_code == 403 and "system administrator" in r.json()["detail"]
    r = _r(ctx, "admin", "put", "/api/v1/users/me", {"email": "elsewhere@example.com"})
    assert r.status_code == 403
    # Blanking is a change too.
    for body in ({"first_name": None}, {"email": None, "first_name": "Own"}):
        r = _r(ctx, "admin", "put", "/api/v1/users/me", body)
        assert r.status_code == 403, (body, r.text)
    # A form sending back what it read changes nothing, so it passes.
    r = _r(ctx, "admin", "put", "/api/v1/users/me",
           {"email": "OWNER@example.com", "first_name": "Own"})
    assert r.status_code == 200, r.text
    # Other people's profiles are untouched by the rule.
    assert _r(ctx, "vera", "put", "/api/v1/users/me", {"first_name": "Vera"}).status_code == 200


def test_ordinary_accounts_are_still_managed(ctx):
    r = _r(ctx, "admin", "get", f"/api/v1/users/{ctx.vera_id}")
    assert r.status_code == 200
    r = _r(ctx, "admin", "put", f"/api/v1/users/{ctx.vera_id}", {"first_name": "V"})
    assert r.status_code == 200, r.text


def test_another_superusers_tokens_are_theirs_alone(ctx):
    made = _r(ctx, "admin", "post", "/api/v1/api-tokens",
              {"name": "ha", "scopes": ["cameras.view"]})
    assert made.status_code == 201, made.text
    tid = made.json()["id"]
    listed = _r(ctx, "root2", "get", "/api/v1/api-tokens").json()["tokens"]
    assert tid not in [t["id"] for t in listed]
    assert _r(ctx, "root2", "delete", f"/api/v1/api-tokens/{tid}").status_code == 404
    assert _r(ctx, "admin", "delete", f"/api/v1/api-tokens/{tid}").status_code == 200


def test_the_system_administrator_always_needs_two_factor(ctx, monkeypatch):
    from services import mfa_policy

    monkeypatch.setattr(mfa_policy, "get_policy", lambda db: "optional")
    s = ctx.Session()
    try:
        m = ctx.models
        admin = s.query(m.User).filter_by(username="admin").one()
        vera = s.query(m.User).filter_by(username="vera").one()
        assert mfa_policy.mfa_required_for(s, admin) is True
        assert mfa_policy.mfa_required_for(s, vera) is False
    finally:
        s.close()
