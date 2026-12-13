# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""/streams/{id}/info: live for live.view, recorded playback only with
recordings.view; binned cameras keep the camera check."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest
from jose import jwt as jose_jwt

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.streams")
    return env


def _actions(r) -> set[str]:
    assert r.status_code == 200, r.text
    claims = jose_jwt.get_unverified_claims(r.json()["token"])
    return {p["action"] for p in claims["mediamtx_permissions"]}


def test_live_view_alone_gets_a_live_only_token(ctx):
    _add_user(ctx, "lena", ["cameras.view", "live.view"])
    assert _actions(ctx.client.get("/api/v1/streams/3/info", headers=ctx.jwt("lena"))) == {"read"}


def test_recordings_view_adds_playback(ctx):
    _add_user(ctx, "ravi", ["cameras.view", "live.view", "recordings.view"])
    assert _actions(ctx.client.get("/api/v1/streams/3/info", headers=ctx.jwt("ravi"))) == {
        "read", "playback"}


def _bin(ctx, camera_id):
    s = ctx.Session()
    try:
        s.get(ctx.models.Camera, camera_id).deleted_at = datetime.now(UTC)
        s.commit()
    finally:
        s.close()


def test_a_binned_camera_still_needs_a_grant(ctx):
    _add_user(ctx, "nina", ["cameras.view", "live.view", "recordings.view"], cameras=(3,))
    _bin(ctx, 2)                 # nina has no grant on camera 2
    r = ctx.client.get("/api/v1/streams/2/info", headers=ctx.jwt("nina"))
    assert r.status_code == 403, r.text
    r = ctx.client.get("/api/v1/streams/playback-token/2", headers=ctx.jwt("nina"))
    assert r.status_code == 403, r.text


def test_a_binned_camera_stays_reachable_with_its_grant(ctx):
    _add_user(ctx, "omar", ["cameras.view", "live.view", "recordings.view"], cameras=(3,))
    _bin(ctx, 3)
    r = ctx.client.get("/api/v1/streams/playback-token/3", headers=ctx.jwt("omar"))
    assert r.status_code != 403, r.text
