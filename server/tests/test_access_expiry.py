# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Time-limited access (RBAC P6-4).

An end date on an override, an extra role, a camera grant or a person's
camera-group access; the sweeper removes what has ended and audits it;
only someone who may change the item sets the date, and keeping access
longer needs what giving it needs (a deny ending sooner is a grant).

From the shared fixture: admin (superuser), vera (viewer role; granted
camera 3), cameras 1-3.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.users", "routers.camera_groups")
    _add_user(env, "rae", ["users.view", "roles.view"], cameras=())
    return env


def _put(ctx, who, user_id, kind, key, when):
    return ctx.client.put(f"/api/v1/users/{user_id}/access-expiry",
                          json={"kind": kind, "key": str(key),
                                "expires_at": when.isoformat() if when else None},
                          headers=ctx.jwt(who))


def _items(ctx, user_id, who="admin"):
    r = ctx.client.get(f"/api/v1/users/{user_id}/access-expiry", headers=ctx.jwt(who))
    assert r.status_code == 200, r.text
    return {(i["kind"], i["key"]): i for i in r.json()["items"]}


def _visible(ctx, who):
    from models import User
    from services.camera_scope import visible_camera_ids

    s = ctx.Session()
    try:
        return visible_camera_ids(s, s.query(User).filter_by(username=who).one())
    finally:
        s.close()


def _sweep(ctx, now):
    from services.access_expiry import sweep

    s = ctx.Session()
    try:
        return sweep(s, now=now)
    finally:
        s.close()


def test_an_end_date_on_a_camera_grant_ends_it(ctx):
    vera = ctx.ids["viewer"]
    soon = datetime.now(UTC) + timedelta(days=7)
    r = _put(ctx, "admin", vera, "camera", 3, soon)
    assert r.status_code == 200, r.text
    assert r.json()["expires_at"].startswith(soon.isoformat()[:16])
    assert _items(ctx, vera)[("camera", "3")]["expires_at"]
    # Before the date nothing goes; after it the grant is gone, and audited.
    assert _sweep(ctx, soon - timedelta(minutes=1)) == 0
    assert _visible(ctx, "vera") == {3}
    assert _sweep(ctx, soon + timedelta(seconds=1)) == 1
    assert _visible(ctx, "vera") == set()
    from models import AuditLog

    s = ctx.Session()
    try:
        actions = [a.action for a in s.query(AuditLog).all()]
    finally:
        s.close()
    assert "user.access_expiry.set" in actions
    assert "user.access_expired" in actions


def test_every_kind_is_swept_and_open_ended_rows_stay(ctx):
    from models import (
        CameraGroup,
        CameraGroupAccess,
        CameraPermission,
        Permission,
        Role,
        UserExtraRole,
        UserPermissionOverride,
    )

    vera = ctx.ids["viewer"]
    past = datetime.now(UTC) - timedelta(minutes=5)
    s = ctx.Session()
    try:
        perm = s.query(Permission).filter_by(name="live.view").one()
        s.add(UserPermissionOverride(user_id=vera, permission_id=perm.id, allow=False,
                                     expires_at=past))
        extra = Role(name="contractor")
        group = CameraGroup(name="Dock")
        s.add_all([extra, group])
        s.flush()
        s.add(UserExtraRole(user_id=vera, role_id=extra.id, expires_at=past))
        s.add(CameraGroupAccess(group_id=group.id, user_id=vera, can_view=True, expires_at=past))
        s.add(CameraPermission(user_id=vera, camera_id=1, can_view=True, expires_at=past))
        s.commit()
        extra_id, group_id = extra.id, group.id
    finally:
        s.close()
    assert set(_items(ctx, vera)) >= {("override", "live.view"), ("extra_role", str(extra_id)),
                                      ("camera_group", str(group_id)), ("camera", "1")}
    assert _sweep(ctx, None) == 4
    left = _items(ctx, vera)
    assert set(left) == {("camera", "3")}            # the open-ended grant stays
    assert left[("camera", "3")]["expires_at"] is None


def test_dates_must_be_ahead_and_items_must_exist(ctx):
    vera = ctx.ids["viewer"]
    past = datetime.now(UTC) - timedelta(hours=1)
    assert _put(ctx, "admin", vera, "camera", 3, past).status_code == 400
    assert _put(ctx, "admin", vera, "camera", 2, past + timedelta(days=2)).status_code == 404
    assert _put(ctx, "admin", vera, "nonsense", 3, None).status_code == 422
    # Clearing an end date makes the grant open-ended again.
    soon = datetime.now(UTC) + timedelta(days=1)
    assert _put(ctx, "admin", vera, "camera", 3, soon).status_code == 200
    r = _put(ctx, "admin", vera, "camera", 3, None)
    assert r.status_code == 200 and r.json()["expires_at"] is None


def test_readers_cannot_set_dates_and_tokens_never_do(ctx):
    vera = ctx.ids["viewer"]
    from services import delegation

    s = ctx.Session()
    try:
        delegation.set_enabled(s, True)
    finally:
        s.close()
    soon = datetime.now(UTC) + timedelta(days=1)
    assert _items(ctx, vera, who="rae")              # users.view reads
    assert _put(ctx, "rae", vera, "camera", 3, soon).status_code == 403
    assert _put(ctx, "vera", vera, "camera", 3, None).status_code == 403   # not her own


def test_a_deny_ending_sooner_is_a_grant():
    from services.access_expiry import _widens

    now = datetime.now(UTC)
    allow, deny = SimpleNamespace(allow=True), SimpleNamespace(allow=False)
    later, sooner = now + timedelta(days=9), now + timedelta(days=1)
    assert _widens("override", allow, sooner, later)
    assert _widens("override", allow, sooner, None)
    assert not _widens("override", allow, later, sooner)
    assert _widens("override", deny, None, sooner)        # the permission comes back
    assert _widens("override", deny, later, sooner)
    assert not _widens("override", deny, sooner, None)
    assert _widens("camera", SimpleNamespace(), sooner, later)
    assert not _widens("camera", SimpleNamespace(), None, sooner)
