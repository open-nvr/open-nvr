# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""One permission rule, three callers that must agree (#1154).

``user_has_permission`` (routes), ``api_tokens._owner_has`` (a token's
owner) and ``GET /users/me/permissions`` (what the dashboard shows) used to
carry their own copy of the role rule. They now share core.permission_rule;
this pins that they give the same answer for every kind of user.

Run with:
    cd server && pytest tests/test_permission_rule.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.users")
    _add_user(env, "wilma", ["full_access"], cameras=())
    _add_user(env, "plain", ["cameras.view"], cameras=())
    _add_user(env, "nobody", [], cameras=())
    return env


@pytest.mark.parametrize("who", ["admin", "vera", "wilma", "plain", "nobody"])
def test_the_three_callers_agree(ctx, who):
    from core.permissions import user_has_permission
    from services.api_tokens import _owner_has

    s = ctx.Session()
    try:
        user = s.query(ctx.models.User).filter_by(username=who).one()
        catalogue = [p.name for p in s.query(ctx.models.Permission).all()]
        by_route = {n for n in catalogue if user_has_permission(user, n)}
        by_token_owner = {n for n in catalogue if _owner_has(user, n)}
    finally:
        s.close()
    r = ctx.client.get("/api/v1/users/me/permissions", headers=ctx.jwt(who))
    assert r.status_code == 200, r.text
    shown = set(r.json()["permissions"])
    assert by_route == by_token_owner == shown


def test_expected_answers(ctx):
    def perms(who):
        return set(ctx.client.get("/api/v1/users/me/permissions",
                                  headers=ctx.jwt(who)).json()["permissions"])

    everything = perms("admin")
    assert "full_access" in everything and "live.view" in everything
    assert perms("wilma") == everything            # full_access is a wildcard
    assert perms("plain") == {"cameras.view"}
    assert perms("nobody") == set()
    assert perms("vera") == {"cameras.view", "live.view", "recordings.view",
                             "recordings.export", "search.view", "settings.view",
                             "api_tokens.manage"}
