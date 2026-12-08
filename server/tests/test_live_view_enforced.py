# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""live.view is enforced for signed-in users on live media (#1155).

Watching live takes the role permission AND the camera grant. A user whose
role lacks live.view gets 403 from every route that hands out a live stream
or the camera's current picture, and the events socket does not send them
the live detection feeds, whatever cameras they are granted. Administrators
are told once which roles that affects.

Run with:
    cd server && pytest tests/test_live_view_enforced.py -v
"""
from __future__ import annotations

import importlib

import pytest

from tests.test_api_tokens import _reachable_get_dbs, env  # noqa: F401 - shared fixture

LIVE_ROUTES = [
    "/api/v1/streams/token/3",
    "/api/v1/streams/webrtc/3",
    "/api/v1/streams/hls/3",
    "/api/v1/streams/3/info",
    "/api/v1/cameras/3/stream/urls",
    "/api/v1/cameras/3/snapshot",
    "/api/v1/cameras/3/snapshot-still",
]


def _mount(ctx, *modules):
    app = ctx.client.app
    mods = [importlib.import_module(m) for m in modules]
    for mod in mods:
        app.include_router(mod.router, prefix="/api/v1")
    override = next(iter(app.dependency_overrides.values()))
    for g in _reachable_get_dbs(mods):
        app.dependency_overrides[g] = override


def _add_user(ctx, username, perms, cameras=(3,)):
    """An active non-superuser whose role holds exactly ``perms``, granted
    ``cameras`` for viewing."""
    m = ctx.models
    s = ctx.Session()
    try:
        role = m.Role(name=f"role-{username}")
        s.add(role)
        s.flush()
        for name in perms:
            p = s.query(m.Permission).filter_by(name=name).first()
            if p is None:
                p = m.Permission(name=name, description=name)
                s.add(p)
                s.flush()
            s.add(m.RolePermission(role_id=role.id, permission_id=p.id))
        user = m.User(mfa_enabled=True, username=username, email=f"{username}@x",
                      hashed_password="h", is_active=True, is_superuser=False,
                      role_id=role.id)
        s.add(user)
        s.flush()
        for cid in cameras:
            s.add(m.CameraPermission(user_id=user.id, camera_id=cid, can_view=True))
        s.commit()
        return role.id
    finally:
        s.close()


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.streams", "routers.camera_settings")
    return env


@pytest.mark.parametrize("path", LIVE_ROUTES)
def test_granted_camera_without_live_view_is_refused(ctx, path):
    _add_user(ctx, "archie", ["cameras.view", "recordings.view"])
    r = ctx.client.get(path, headers=ctx.jwt("archie"))
    assert r.status_code == 403, (path, r.status_code, r.text)
    assert "live.view" in r.json()["detail"]


@pytest.mark.parametrize("path", LIVE_ROUTES)
def test_live_view_and_the_grant_pass_the_permission_check(ctx, path):
    # vera's role holds live.view and she is granted camera 3. The route may
    # still fail further on (no MediaMTX or camera in the test), but never on
    # the permission.
    r = ctx.client.get(path, headers=ctx.jwt("vera"))
    assert not (r.status_code == 403 and "live.view" in r.text), (path, r.text)


def test_live_view_without_the_grant_is_still_refused(ctx):
    # The second layer still applies: live.view alone opens no camera.
    _add_user(ctx, "lou", ["cameras.view", "live.view"], cameras=())
    r = ctx.client.get("/api/v1/streams/token/3", headers=ctx.jwt("lou"))
    assert r.status_code in (403, 404), r.text


# ── the events socket ─────────────────────────────────────────────────


def test_user_without_live_view_is_denied_the_live_feeds(ctx):
    from services.media_permissions import denied_event_types

    m = ctx.models
    _add_user(ctx, "archie", ["cameras.view", "recordings.view"])
    s = ctx.Session()
    try:
        archie = s.query(m.User).filter_by(username="archie").one()
        vera = s.query(m.User).filter_by(username="vera").one()
        admin = s.query(m.User).filter_by(username="admin").one()
        # Neither role here holds alerts.view, so app_alert goes too (1d).
        denied = denied_event_types(archie)
        assert denied == {"tracks", "inference_result", "inference_error", "app_alert"}
        assert denied_event_types(vera) == {"app_alert"}
        assert denied_event_types(admin) is None
    finally:
        s.close()


def test_the_bus_drops_denied_types_and_keeps_the_rest():
    from services.event_bus_service import _Subscriber

    sub = _Subscriber(queue_size=4, camera_id=None, tasks=None,
                      denied_event_types=frozenset({"tracks"}))
    assert not sub.matches({"event_type": "tracks", "camera_id": 3})
    # Types that need no enforced permission keep flowing, unlike a token's
    # allow-list.
    assert sub.matches({"event_type": "camera_status", "camera_id": 3})
    assert sub.matches({"event_type": "system_alert", "site_wide": True})
    assert sub.matches({"event_type": "some_future_type", "camera_id": 3})


# ── the one-time notice ───────────────────────────────────────────────


def test_notice_names_affected_roles_once(ctx):
    from services import permission_enforcement_notice as notice

    _add_user(ctx, "archie", ["cameras.view", "recordings.view"])
    _add_user(ctx, "lou", ["cameras.view"], cameras=())    # no camera: unaffected
    s = ctx.Session()
    try:
        roles = notice.affected_roles(s, "live.view")
        assert [(r.name, r.users) for r in roles] == [("role-archie", 1)]

        recorded = [r for r in notice.announce_once(s) if r["event_state"] == "live.view"]
        assert len(recorded) == 1
        row = recorded[0]
        assert row["event_type"] == "permission_enforced"
        assert row["event_state"] == "live.view"
        assert row["severity"] == "warning"
        assert "role-archie" in row["description"]
        assert "watch live video" in row["description"]
        assert row["data"]["roles"] == [{"id": roles[0].id, "name": "role-archie", "users": 1}]

        # A restart does not repeat it.
        assert notice.announce_once(s) == []
        n = (s.query(ctx.models.SystemEvent)
             .filter_by(event_type="permission_enforced", event_state="live.view").count())
        assert n == 1
    finally:
        s.close()


def test_no_notice_when_no_role_is_affected(ctx):
    # vera's viewer role holds live.view and recordings.view and is granted
    # alerts.view on the way (1d); the admin is a superuser.
    from services import permission_enforcement_notice as notice

    s = ctx.Session()
    try:
        s.add(ctx.models.Permission(name="alerts.view", description="alerts.view"))
        s.commit()
        assert notice.affected_roles(s, "live.view") == []
        assert notice.announce_once(s) == []
        assert s.query(ctx.models.SystemEvent).filter_by(
            event_type="permission_enforced").count() == 0
        # Marked as announced all the same: a role losing live.view later is
        # an administrator's own change, not this upgrade's.
        assert notice._load_seen(s) == ["live.view", "recordings.view", "alerts.view"]
    finally:
        s.close()


def test_notice_text_fits_a_system_event():
    from services.permission_enforcement_notice import AffectedRole, describe

    roles = [AffectedRole(i, f"a-very-long-custom-role-name-{i}", 3) for i in range(40)]
    assert len(describe("live.view", roles)) <= 300
