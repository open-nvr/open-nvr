# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""recordings.view is enforced for signed-in users on recorded footage (#1155).

Like live view, playing back takes the role permission AND the camera grant.
A user whose role lacks recordings.view gets 403 from every route that hands
out footage or a way to it, whatever cameras they are granted. The events
socket is left alone: the event types filed under recordings.view carry
health alerts and motion events, not footage.

Run with:
    cd server && pytest tests/test_recordings_view_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

_T0 = "2026-12-01T10:00:00Z"
PLAYBACK_ROUTES = [
    ("GET", f"/api/v1/recordings/playback/url?path=cam-3&start={_T0}&duration=10"),
    ("GET", f"/api/v1/recordings/playback/hls?camera_id=3&start={_T0}"
            "&end=2026-12-01T10:01:00Z"),
    ("GET", f"/api/v1/recordings/frame?camera_id=3&at={_T0}"),
    ("POST", f"/api/v1/recordings/export/ticket?camera_id=3&start={_T0}&duration=10"),
    ("GET", "/api/v1/streams/playback-token/3"),
]


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.recordings", "routers.streams")
    return env


@pytest.mark.parametrize(("method", "path"), PLAYBACK_ROUTES)
def test_granted_camera_without_recordings_view_is_refused(ctx, method, path):
    _add_user(ctx, "rita", ["cameras.view", "live.view"])
    r = ctx.client.request(method, path, headers=ctx.jwt("rita"))
    assert r.status_code == 403, (path, r.status_code, r.text)
    assert "recordings.view" in r.json()["detail"]


@pytest.mark.parametrize(("method", "path"), PLAYBACK_ROUTES)
def test_recordings_view_and_the_grant_pass_the_permission_check(ctx, method, path):
    # vera's role holds recordings.view and she is granted camera 3. The route
    # may still fail further on (no footage in the test), never on the
    # permission.
    r = ctx.client.request(method, path, headers=ctx.jwt("vera"))
    assert not (r.status_code == 403 and "recordings.view" in r.text), (path, r.text)


def test_recordings_view_without_the_grant_is_still_refused(ctx):
    _add_user(ctx, "rob", ["cameras.view", "recordings.view"], cameras=())
    r = ctx.client.request(*PLAYBACK_ROUTES[1], headers=ctx.jwt("rob"))
    assert r.status_code in (403, 404), r.text
    assert "recordings.view" not in r.text


def test_socket_keeps_health_and_motion_events_without_recordings_view(ctx):
    from services.media_permissions import denied_event_types

    m = ctx.models
    _add_user(ctx, "rita", ["cameras.view", "live.view"])
    s = ctx.Session()
    try:
        rita = s.query(m.User).filter_by(username="rita").one()
        denied = denied_event_types(rita) or frozenset()
        assert "camera_event" not in denied and "media_ready" not in denied
    finally:
        s.close()


def test_notice_for_recordings_view_reaches_a_site_already_told_about_live(ctx):
    # A site that ran the live.view enforcement first has only that marked
    # as announced; the recordings.view notice still comes, once.
    from services import permission_enforcement_notice as notice

    _add_user(ctx, "rita", ["cameras.view", "live.view"])
    s = ctx.Session()
    try:
        notice._save_seen(s, ["live.view"])
        recorded = [r for r in notice.announce_once(s)
                    if r["event_state"] != "alerts.view"]
        assert [r["event_state"] for r in recorded] == ["recordings.view"]
        assert "role-rita" in recorded[0]["description"]
        assert "play back or export recordings" in recorded[0]["description"]
        assert notice._load_seen(s) == ["live.view", "recordings.view", "alerts.view"]
        assert notice.announce_once(s) == []
    finally:
        s.close()


def _set(ctx, username, **values):
    s = ctx.Session()
    try:
        s.query(ctx.models.User).filter_by(username=username).update(values)
        s.commit()
    finally:
        s.close()


def test_recordings_routes_check_a_bearer_like_every_other_route(ctx):
    """The recordings router reads the Authorization header itself; it must
    refuse what get_current_user refuses (S5): a session from before a
    password reset, and an account that has yet to enrol MFA."""
    from core.auth import create_access_token

    path = PLAYBACK_ROUTES[1]
    _add_user(ctx, "pat", ["cameras.view", "recordings.view"])
    _set(ctx, "pat", token_version=2)
    stale = {"Authorization": f"Bearer {create_access_token({'sub': 'pat', 'ver': 1})}"}
    assert ctx.client.request(*path, headers=stale).status_code == 401
    current = {"Authorization": f"Bearer {create_access_token({'sub': 'pat', 'ver': 2})}"}
    assert ctx.client.request(*path, headers=current).status_code not in (401, 403)

    _set(ctx, "pat", mfa_enabled=False)
    r = ctx.client.request(*path, headers=current)
    assert r.status_code == 403 and r.json()["detail"]["error"] == "mfa_enrollment_required"
