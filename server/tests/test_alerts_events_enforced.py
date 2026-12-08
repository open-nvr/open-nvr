# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Alarms need alerts.view and recorded visits need recordings.view (#1155, D5/D6).

The alert inbox (list, photos, acknowledge) and the visit routes (the
event list, plate statistics and every evidence photo) answered a signed-in
user on the camera grant alone; API tokens already needed the permission.
The built-in Viewer role showed alarms on the dashboard without holding
alerts.view, so it gets the permission once, on the boot that starts
enforcing it; custom roles that lose alarms are announced instead.

Run with:
    cd server && pytest tests/test_alerts_events_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

ALERT_ROUTES = [
    ("GET", "/api/v1/alerts-inbox"),
    ("GET", "/api/v1/alerts-inbox/1/images/face"),
    ("POST", "/api/v1/alerts-inbox/ack"),
]
EVENT_ROUTES = [
    ("GET", "/api/v1/events"),
    ("GET", "/api/v1/events/1/evidence"),
    ("GET", "/api/v1/events/1/plate-evidence"),
    ("GET", "/api/v1/events/1/scene-evidence"),
    ("GET", "/api/v1/events/1/plate-frame"),
    ("GET", "/api/v1/events/plate-stats"),
]


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.alerts_inbox", "routers.timeline_events")
    s = env.Session()
    s.add(env.models.Permission(name="alerts.view", description="alerts.view"))
    s.commit()
    s.close()
    return env


def _call(ctx, method, path, who):
    body = {"ids": [1]} if method == "POST" else None
    return ctx.client.request(method, path, json=body, headers=ctx.jwt(who))


@pytest.mark.parametrize(("method", "path"), ALERT_ROUTES)
def test_alarms_need_alerts_view(ctx, method, path):
    _add_user(ctx, "ana", ["cameras.view", "live.view", "recordings.view"])
    _add_user(ctx, "al", ["cameras.view", "alerts.view"])
    r = _call(ctx, method, path, "ana")
    assert r.status_code == 403 and "alerts.view" in r.text, (path, r.text)
    r = _call(ctx, method, path, "al")
    assert not (r.status_code == 403 and "alerts.view" in r.text), (path, r.text)


@pytest.mark.parametrize(("method", "path"), EVENT_ROUTES)
def test_visits_need_recordings_view(ctx, method, path):
    _add_user(ctx, "liv", ["cameras.view", "live.view", "alerts.view"])
    r = _call(ctx, method, path, "liv")
    assert r.status_code == 403 and "recordings.view" in r.text, (path, r.text)
    r = _call(ctx, method, path, "vera")
    assert not (r.status_code == 403 and "recordings.view" in r.text), (path, r.text)


def test_alarm_feed_is_withheld_on_the_socket(ctx):
    from services.media_permissions import denied_event_types

    m = ctx.models
    _add_user(ctx, "ana", ["cameras.view", "live.view", "recordings.view"])
    _add_user(ctx, "al", ["cameras.view", "live.view", "alerts.view"])
    s = ctx.Session()
    try:
        assert denied_event_types(s.query(m.User).filter_by(username="ana").one()) == {"app_alert"}
        assert denied_event_types(s.query(m.User).filter_by(username="al").one()) is None
    finally:
        s.close()


def _role_perms(s, m, role_name):
    role = s.query(m.Role).filter_by(name=role_name).one()
    return {p.name for p in
            s.query(m.Permission).join(m.RolePermission,
                                       m.RolePermission.permission_id == m.Permission.id)
            .filter(m.RolePermission.role_id == role.id)}


def test_viewer_keeps_alarms_and_custom_roles_are_announced(ctx):
    from services import permission_enforcement_notice as notice

    m = ctx.models
    _add_user(ctx, "ana", ["cameras.view", "live.view", "recordings.view"])
    s = ctx.Session()
    try:
        assert "alerts.view" not in _role_perms(s, m, "viewer")
        recorded = notice.announce_once(s)
        # The built-in Viewer gained it; only the custom role is announced.
        assert "alerts.view" in _role_perms(s, m, "viewer")
        alarms = [r for r in recorded if r["event_state"] == "alerts.view"]
        assert len(alarms) == 1
        assert "role-ana" in alarms[0]["description"]
        assert "viewer" not in alarms[0]["description"]
        assert "see alarms and their photos" in alarms[0]["description"]
    finally:
        s.close()


def test_viewer_grant_is_once_only(ctx):
    # An administrator who later takes alerts.view off Viewer is not
    # overruled on the next boot.
    from services import permission_enforcement_notice as notice

    m = ctx.models
    s = ctx.Session()
    try:
        notice.announce_once(s)
        role = s.query(m.Role).filter_by(name="viewer").one()
        perm = s.query(m.Permission).filter_by(name="alerts.view").one()
        s.query(m.RolePermission).filter_by(role_id=role.id, permission_id=perm.id).delete()
        s.commit()
        assert notice.announce_once(s) == []
        assert "alerts.view" not in _role_perms(s, m, "viewer")
    finally:
        s.close()
