# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Downloading a clip takes recordings.export as well as recordings.view.

A role can be allowed to watch recordings without taking copies away. The
upgrade gives the new permission to everyone who could download yesterday
(roles holding recordings.view, users allowed it by an override), and API
tokens keep recordings.view as their scope while the owner decides.

Run with:
    cd server && pytest tests/test_recordings_export_permission.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import _as, _mint, env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

_T0 = "2026-12-01T10:00:00Z"
EXPORT = ("POST", f"/api/v1/recordings/export/ticket?camera_id=3&start={_T0}&duration=10")
PLAYBACK = ("GET", f"/api/v1/recordings/playback/url?path=cam-3&start={_T0}&duration=10")
WATCHER = ["cameras.view", "live.view", "recordings.view", "settings.view", "api_tokens.manage"]


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.recordings", "routers.streams")
    return env


def test_watching_without_export_cannot_download(ctx):
    _add_user(ctx, "wanda", WATCHER)
    r = ctx.client.request(*EXPORT, headers=ctx.jwt("wanda"))
    assert r.status_code == 403, r.text
    assert "recordings.export" in r.json()["detail"]
    # ...but still plays back: nothing about the permission refuses it.
    r = ctx.client.request(*PLAYBACK, headers=ctx.jwt("wanda"))
    assert not (r.status_code == 403 and "recordings" in r.text), r.text


def test_export_with_view_passes_the_permission_check(ctx):
    _add_user(ctx, "ed", [*WATCHER, "recordings.export"])
    r = ctx.client.request(*EXPORT, headers=ctx.jwt("ed"))
    assert not (r.status_code == 403 and "recordings." in r.text), r.text


def test_export_without_view_is_still_refused(ctx):
    _add_user(ctx, "xena", ["cameras.view", "recordings.export"])
    r = ctx.client.request(*EXPORT, headers=ctx.jwt("xena"))
    assert r.status_code == 403 and "recordings.view" in r.json()["detail"]


def test_a_token_keeps_its_scope_and_follows_its_owner(ctx):
    # The token asks for recordings.view, as every token minted before
    # recordings.export did; the owner's role decides the download.
    _add_user(ctx, "ole", [*WATCHER, "recordings.export"])
    _add_user(ctx, "wes", WATCHER)
    scopes = ["settings.view", "cameras.view", "recordings.view"]
    ole = _mint(ctx, who="ole", scopes=scopes, camera_ids=[3])["token"]
    wes = _mint(ctx, who="wes", scopes=scopes, camera_ids=[3])["token"]
    r = ctx.client.request(*EXPORT, headers=_as(ole))
    assert not (r.status_code == 403 and "recordings." in r.text), r.text
    r = ctx.client.request(*EXPORT, headers=_as(wes))
    assert r.status_code == 403 and "recordings.export" in r.json()["detail"]


def test_upgrade_carries_allow_overrides_of_playback(ctx):
    from services.recordings_export import carry_over_view_overrides

    m = ctx.models
    _add_user(ctx, "olga", ["cameras.view"])
    _add_user(ctx, "dan", ["cameras.view", "recordings.view"])
    s = ctx.Session()
    try:
        view = s.query(m.Permission).filter_by(name="recordings.view").one()
        export = s.query(m.Permission).filter_by(name="recordings.export").one()
        olga = s.query(m.User).filter_by(username="olga").one()
        dan = s.query(m.User).filter_by(username="dan").one()
        s.add(m.UserPermissionOverride(user_id=olga.id, permission_id=view.id, allow=True))
        s.add(m.UserPermissionOverride(user_id=dan.id, permission_id=view.id, allow=False))
        s.commit()

        assert carry_over_view_overrides(s, export) == 1
        s.commit()
        rows = s.query(m.UserPermissionOverride).filter_by(permission_id=export.id).all()
        assert [(r.user_id, r.allow) for r in rows] == [(olga.id, True)]
        # Once is enough: a second run writes nothing.
        assert carry_over_view_overrides(s, export) == 0
    finally:
        s.close()
