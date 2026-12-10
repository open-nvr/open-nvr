# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Search by permission (RBAC plan P3, search area).

Search, people and journeys were any signed-in user's (within their
cameras). They now need the new ``search.view``, which the upgrade gives
to every role holding ``cameras.view``, so nobody loses search. API tokens
keep reaching ``/search`` through the scopes TOKEN_ROUTES names.

Run with:
    cd server && pytest tests/test_search_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import _as, _mint, env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.search")
    _add_user(env, "finder", ["search.view", "cameras.view"], cameras=(3,))
    _add_user(env, "blind", ["live.view"], cameras=(3,))
    return env


@pytest.mark.parametrize("path", ("/api/v1/search", "/api/v1/search/summary",
                                  "/api/v1/search/people"))
def test_people_need_search_view(ctx, path):
    assert ctx.client.get(path, headers=ctx.jwt("blind")).status_code == 403, path
    assert ctx.client.get(path, headers=ctx.jwt("finder")).status_code != 403, path


def test_tokens_keep_their_own_scopes(ctx):
    tok = _mint(ctx, scopes=["recordings.view", "cameras.view"])["token"]
    assert ctx.client.get("/api/v1/search", headers=_as(tok)).status_code != 403


def test_the_upgrade_backfills_search_from_cameras_view():
    from services.permission_catalog import UPGRADE_PATH_PERMISSIONS

    new = {p.name: p for p in UPGRADE_PATH_PERMISSIONS}["search.view"]
    assert new.backfill_from == "cameras.view"
