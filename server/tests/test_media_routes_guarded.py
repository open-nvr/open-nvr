# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Every route serving live or recorded media, alarms or visits checks the role
permission (#1155).

Signed-in users once reached live video and footage with a camera grant
alone. This walks every route of the media routers, plus the media routes
of the camera routers, and calls each as a user whose role holds only
``cameras.view`` but who IS granted the camera. Each must refuse (401/403).
A route that should answer such a user goes in EXEMPT with the reason; a
new media route that checks nothing fails here instead of shipping.

Run with:
    cd server && pytest tests/test_media_routes_guarded.py -v
"""
from __future__ import annotations

import re

import pytest
from fastapi.routing import APIRoute

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

#: Routers whose every route serves media or what is recorded.
MEDIA_ROUTERS = ("routers.recordings", "routers.streams", "routers.alerts_inbox",
                 "routers.timeline_events")
#: Routers with some media routes among others: the matching paths.
MEDIA_PATHS = re.compile(r"/(snapshot|snapshot-still|stream/urls|describe|thumbnails)\b")

#: (METHOD, path template) -> why a cameras.view-only user may call it.
EXEMPT: dict[tuple[str, str], str] = {
    ("GET", "/api/v1/recordings/status/{camera_id}"):
        "whether a camera records, as the camera list shows: cameras.view + the grant",
    ("GET", "/api/v1/alerts-inbox/ring-config"):
        "how the alarm bell rings (sound, repeat): no alarm content",
    ("GET", "/api/v1/recordings/config"):
        "the playback server's address and HLS settings: no footage",
    ("GET", "/api/v1/streams/audio-access"):
        "ids of cameras the caller may hear; checks live.audio itself",
    ("GET", "/api/v1/recordings/export"):
        "the single-use ticket is the credential, minted under recordings.view",
    **{(m, f"/api/v1/recordings/playback/hls/{{session_id}}{tail}"):
       "the session id is the credential; only recordings.view can open one"
       for m, tail in (("GET", "/index.m3u8"), ("GET", "/init.mp4"), ("GET", "/media"),
                       ("GET", "/media/{file_index}"), ("GET", "/browser.mp4"),
                       ("GET", "/segment-{segment_index}.m4s"), ("DELETE", ""))},
}

_T0 = "2026-12-01T10:00:00Z"
#: A value for every query parameter a media route requires.
QUERY = {
    "camera_id": "3", "start": _T0, "end": "2026-12-01T10:01:00Z", "at": _T0,
    "duration": "10", "path": "cam-3", "date": "2026-12-01", "flagged": "true",
    "ticket": "none", "plate": "AB12CD", "year": "2026", "month": "12",
}
PATH = {"camera_id": "3", "session_id": "none", "file_index": "0", "segment_index": "0",
        "event_id": "1", "alert_id": "1", "name": "face"}


def _media_routes(app):
    seen = set()
    for r in app.routes:
        if not isinstance(r, APIRoute):
            continue
        whole_router = r.endpoint.__module__ in MEDIA_ROUTERS
        if not (whole_router or MEDIA_PATHS.search(r.path)) or "/internal/" in r.path:
            continue
        for method in sorted(r.methods - {"HEAD", "OPTIONS"}):
            key = (method, r.path)
            if key not in seen:
                seen.add(key)
                yield key, r


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.recordings", "routers.streams", "routers.camera_settings",
           "routers.tours", "routers.alerts_inbox", "routers.timeline_events")
    _add_user(env, "nora", ["cameras.view"])
    return env


def test_every_media_route_refuses_a_grant_without_the_permission(ctx):
    routes = list(_media_routes(ctx.client.app))
    assert len(routes) > 30, "the media routers did not mount"
    open_routes, unknown = [], []
    for (method, template), route in routes:
        if (method, template) in EXEMPT:
            continue
        missing = [p.name for p in route.dependant.query_params
                   if p.field_info.is_required() and p.name not in QUERY]
        if missing:
            unknown.append(f"{method} {template}: give QUERY a value for {missing}")
            continue
        path = template
        for name, value in PATH.items():
            path = path.replace("{" + name + "}", value)
        assert "{" not in path, f"give PATH a value for {template}"
        r = ctx.client.request(method, path, params=QUERY, headers=ctx.jwt("nora"))
        if r.status_code not in (401, 403):
            open_routes.append(f"{method} {template} -> {r.status_code}")
    assert not unknown, unknown
    assert not open_routes, (
        "These media routes answer a user whose role lacks the permission "
        "(only the camera grant was checked). Require live.view / "
        "recordings.view, or add them to EXEMPT with the reason: "
        f"{open_routes}")


def test_exemptions_still_exist(ctx):
    # A stale exemption would quietly cover a route of the same name later.
    present = {key for key, _ in _media_routes(ctx.client.app)}
    assert set(EXEMPT) <= present, set(EXEMPT) - present


def test_superuser_routes_need_no_exemption(ctx):
    # Schedule, storage, retention and cloud upload are superuser-only: the
    # walk above already sees them refuse. Spot-check one so a change there
    # is noticed here too.
    r = ctx.client.get("/api/v1/recordings/retention", headers=ctx.jwt("vera"))
    assert r.status_code == 403
