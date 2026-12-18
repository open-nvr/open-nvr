# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The per-user permissions API (#1154, step 3).

GET /users/{id}/permissions lists every permission with its result and its
source; PUT /users/{id}/permission-overrides sets allow / deny / inherit.
Both are superuser-only. A PUT with any refused entry changes nothing.

Run with:
    cd server && pytest tests/test_permission_overrides_api.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.users")
    _add_user(env, "plain", ["cameras.view"], cameras=())
    _add_user(env, "wilma", ["full_access"], cameras=())
    s = env.Session()
    try:
        env.uid = {u.username: u.id for u in s.query(env.models.User).all()}
    finally:
        s.close()
    return env


def _get(ctx, who, as_="admin"):
    return ctx.client.get(f"/api/v1/users/{ctx.uid[who]}/permissions", headers=ctx.jwt(as_))


def _put(ctx, who, changes, as_="admin"):
    return ctx.client.put(f"/api/v1/users/{ctx.uid[who]}/permission-overrides",
                          json=changes, headers=ctx.jwt(as_))


def _row(body, name):
    return next(p for p in body["permissions"] if p["name"] == name)


def test_get_lists_every_permission_with_its_source(ctx):
    r = _get(ctx, "plain")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["role"] == "role-plain" and body["is_superuser"] is False
    assert _row(body, "cameras.view") == {
        "name": "cameras.view", "description": "cameras.view", "effective": True,
        "source": "role:role-plain", "override": "inherit"}
    assert _row(body, "live.view")["effective"] is False
    assert _row(body, "live.view")["source"] == "none"
    admin = _get(ctx, "admin").json()
    assert all(p["effective"] and p["source"] == "superuser" for p in admin["permissions"])


def test_put_allow_deny_inherit(ctx):
    r = _put(ctx, "plain", {"live.view": "allow", "cameras.view": "deny"})
    assert r.status_code == 200, r.text
    body = r.json()
    live = _row(body, "live.view")
    assert (live["effective"], live["source"], live["override"]) == (
        True, "override:allow", "allow")
    assert _row(body, "cameras.view")["effective"] is False
    assert _row(body, "cameras.view")["source"] == "override:deny"
    body = _put(ctx, "plain", {"cameras.view": "inherit"}).json()
    assert _row(body, "cameras.view")["source"] == "role:role-plain"
    assert _row(body, "cameras.view")["override"] == "inherit"


def test_deny_on_a_full_access_role_shows_as_the_override(ctx):
    body = _put(ctx, "wilma", {"recordings.view": "deny"}).json()
    assert _row(body, "recordings.view")["source"] == "override:deny"
    assert _row(body, "live.view")["source"] == "role:role-wilma"
    assert _row(body, "full_access")["effective"] is True


def test_the_users_list_counts_overrides(ctx):
    _put(ctx, "plain", {"live.view": "allow", "cameras.view": "deny"})
    users = ctx.client.get("/api/v1/users/", headers=ctx.jwt("admin")).json()["users"]
    counts = {u["username"]: u["permission_override_count"] for u in users}
    assert counts["plain"] == 2 and counts["wilma"] == 0


@pytest.mark.parametrize(("changes", "status", "words"), [
    ({"full_access": "allow"}, 400, "administrator role"),
    ({"live.view": "allow", "no.such": "deny"}, 404, "no.such"),
    ({"live.view": "maybe"}, 422, "allow, deny or inherit"),
    ({}, 400, "No changes"),
])
def test_a_refused_put_changes_nothing(ctx, changes, status, words):
    r = _put(ctx, "plain", changes)
    assert r.status_code == status and words in r.text, r.text
    assert _row(_get(ctx, "plain").json(), "live.view")["override"] == "inherit"


def test_overrides_on_a_superuser_are_refused(ctx):
    # On itself: locked (services.owner). The refusal does not say "superuser".
    r = _put(ctx, "admin", {"live.view": "deny"})
    assert r.status_code == 403 and "superuser" not in r.text, r.text


def test_only_administrators_see_or_set_permissions(ctx):
    assert _get(ctx, "wilma", as_="plain").status_code == 403
    assert _put(ctx, "wilma", {"live.view": "allow"}, as_="plain").status_code == 403


def test_a_full_access_holder_administers_others_not_themselves(ctx):
    """full_access makes an administrator (single-superuser plan, S4)."""
    assert _get(ctx, "plain", as_="wilma").status_code == 200
    assert _put(ctx, "plain", {"live.view": "allow"}, as_="wilma").status_code == 200
    assert _put(ctx, "wilma", {"live.view": "deny"}, as_="wilma").status_code == 403


def test_unknown_user_is_404(ctx):
    r = ctx.client.get("/api/v1/users/9999/permissions", headers=ctx.jwt("admin"))
    assert r.status_code == 404
