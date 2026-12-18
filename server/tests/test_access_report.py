# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The access report (RBAC P6-2) reads the rules the server enforces.

vera's role (viewer) holds cameras.view, live.view and recordings.view, and
she is granted camera 3 for viewing; admin is a superuser and owns every
camera. An auditor holds audit.view and nothing else.
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.access_report")
    _add_user(env, "audrey", ["audit.view"], cameras=())
    return env


def _get(ctx, path, who="audrey", **params):
    return ctx.client.get(f"/api/v1/access-report{path}", headers=ctx.jwt(who), params=params)


def test_reading_needs_audit_view(ctx):
    for path in ("/subjects", "/cameras/3", f"/users/{ctx.ids['viewer']}"):
        assert _get(ctx, path, who="vera").status_code == 403, path
        assert _get(ctx, path).status_code == 200, path


def test_who_reaches_a_camera_and_why(ctx):
    body = _get(ctx, "/cameras/3").json()
    people = {p["username"]: p for p in body["people"]}
    assert set(people) == {"System administrator", "vera"}  # audrey reaches nothing;
    # admin, a superuser, is shown unnamed (services.owner)
    vera = people["vera"]["rights"]
    assert vera["see"]["allowed"] and vera["watch_live"]["allowed"] and vera["play_back"]["allowed"]
    assert vera["watch_live"]["permission_source"] == "role"
    assert vera["watch_live"]["permission_roles"] == ["viewer"]
    assert vera["watch_live"]["camera_source"] == "grant"
    # No live.audio on the role, no cameras.manage and no manage grant.
    assert not vera["hear"]["allowed"] and vera["hear"]["permission_source"] == "none"
    assert not vera["manage"]["allowed"]
    assert people["System administrator"]["rights"]["manage"]["camera_source"] == "superuser"
    assert people["System administrator"]["user_id"] is None


def test_a_camera_without_a_grant_lists_only_who_reaches_it(ctx):
    body = _get(ctx, "/cameras/1").json()
    assert [p["username"] for p in body["people"]] == ["System administrator"]
    every = _get(ctx, "/cameras/1", include_none="true").json()
    assert {p["username"] for p in every["people"]} == {"System administrator", "audrey", "vera"}


def test_what_an_account_can_do_and_why(ctx):
    body = _get(ctx, f"/users/{ctx.ids['viewer']}").json()
    perms = {p["name"]: p for p in body["permissions"]}
    assert perms["live.view"]["allowed"] and perms["live.view"]["source"] == "role"
    assert not perms["users.manage"]["allowed"]
    assert perms["live.view"]["group"] == "Live"
    assert [c["camera_id"] for c in body["cameras"]] == [3]
    assert body["user"]["roles"] == ["viewer"]


def test_csv_exports_are_audited(ctx):
    from models import AuditLog

    r = _get(ctx, "/cameras/3", format="csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    lines = r.text.strip().splitlines()
    assert lines[0].startswith("username,superuser,roles,see,see why")
    assert any(line.startswith("vera,no,viewer,yes") for line in lines[1:])
    r = _get(ctx, f"/users/{ctx.ids['viewer']}", format="csv")
    assert "permission,live.view,Watch live video,yes,role (viewer)" in r.text
    s = ctx.Session()
    try:
        rows = s.query(AuditLog).filter(AuditLog.action == "access_report.export").all()
        assert {(r.entity_type, str(r.entity_id)) for r in rows} == {
            ("camera", "3"), ("user", str(ctx.ids["viewer"]))}
    finally:
        s.close()


def test_unknown_subjects_are_404(ctx):
    assert _get(ctx, "/cameras/999").status_code == 404
    assert _get(ctx, "/users/999").status_code == 404
