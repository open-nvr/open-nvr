# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The permission catalogue lives in code; the API stops editing it."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from core.permission_catalogue import BY_NAME, CATALOGUE, NAMES, describe
from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _mount

SERVER = Path(__file__).resolve().parents[1]


def _seeded_names() -> set[str]:
    init_db = (SERVER / "scripts" / "init_db.py").read_text(encoding="utf-8")
    late = (SERVER / "services" / "permission_catalog.py").read_text(encoding="utf-8")
    return (set(re.findall(r'get_or_create_perm\(\s*"([a-z_.]+)"', init_db))
            | set(re.findall(r'NewPermission\(\s*"([a-z_.]+)"', late)))


def test_the_catalogue_is_exactly_what_installs_seed():
    assert _seeded_names() == NAMES


def test_every_entry_is_complete_and_unique():
    assert len(CATALOGUE) == len(BY_NAME)
    for p in CATALOGUE:
        assert p.group and p.label and p.kind in ("view", "admin", "wildcard"), p
    assert [p.name for p in CATALOGUE if p.kind == "wildcard"] == ["full_access"]


def test_a_row_opennvr_does_not_use_is_custom():
    assert describe("live.view")["builtin"] is True
    assert describe("my.own.thing") == {"group": "Custom", "label": "my.own.thing",
                                         "kind": "custom", "builtin": False}


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.permissions")
    return env


def _perm_id(ctx, name):
    s = ctx.Session()
    try:
        row = s.query(ctx.models.Permission).filter_by(name=name).first()
        if row is None:
            row = ctx.models.Permission(name=name, description=name)
            s.add(row)
            s.commit()
        return row.id
    finally:
        s.close()


def test_the_list_says_what_each_permission_is(ctx):
    _perm_id(ctx, "legacy.custom")
    rows = {p["name"]: p for p in
            ctx.client.get("/api/v1/permissions/", headers=ctx.jwt("admin")).json()["permissions"]}
    assert rows["live.view"]["group"] == "Live" and rows["live.view"]["kind"] == "view"
    assert rows["full_access"]["kind"] == "wildcard"
    assert rows["legacy.custom"]["kind"] == "custom" and rows["legacy.custom"]["builtin"] is False


def test_permissions_cannot_be_created_or_renamed(ctx):
    h = ctx.jwt("admin")
    assert ctx.client.post("/api/v1/permissions/", json={"name": "x.y"}, headers=h).status_code == 400
    pid = _perm_id(ctx, "live.view")
    r = ctx.client.put(f"/api/v1/permissions/{pid}", json={"name": "watch"}, headers=h)
    assert r.status_code == 400


def test_only_custom_rows_can_be_deleted(ctx):
    h = ctx.jwt("admin")
    assert ctx.client.delete(f"/api/v1/permissions/{_perm_id(ctx, 'live.view')}",
                             headers=h).status_code == 400
    assert ctx.client.delete(f"/api/v1/permissions/{_perm_id(ctx, 'legacy.custom')}",
                             headers=h).status_code == 204


def _role_id(ctx, name):
    s = ctx.Session()
    try:
        return s.query(ctx.models.Role).filter_by(name=name).one().id
    finally:
        s.close()


def test_the_admin_role_keeps_full_access(ctx):
    h = ctx.jwt("admin")
    admin = _role_id(ctx, "admin")
    r = ctx.client.put(f"/api/v1/permissions/roles/{admin}",
                       json={"permission_ids": [_perm_id(ctx, "live.view")]}, headers=h)
    assert r.status_code == 400 and "full_access" in r.text


def test_setting_a_roles_permissions_is_audited_and_reaches_api_tokens(ctx, monkeypatch):
    from services import api_tokens

    calls = []
    monkeypatch.setattr(api_tokens, "invalidate_caches", lambda: calls.append(1))
    audited = []
    import routers.permissions as perms_router
    monkeypatch.setattr(perms_router, "audit_request",
                        lambda db, req, **kw: audited.append(kw))
    viewer = _role_id(ctx, "viewer")
    ids = [_perm_id(ctx, "live.view"), _perm_id(ctx, "cameras.view")]
    r = ctx.client.put(f"/api/v1/permissions/roles/{viewer}", json={"permission_ids": ids},
                       headers=ctx.jwt("admin"))
    assert r.status_code == 204, r.text
    assert calls
    assert audited and audited[-1]["action"] == "role.permissions_set"
    assert "recordings.view" in audited[-1]["details"]["removed"]
