# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A role may reach every camera, per tier (P1-3, D13).

``roles.all_cameras_view`` / ``_manage`` / ``_hear`` cover every camera,
including ones added later, like a grant on each. The permission for the
action is still the route's to check. Only a superuser sets them.

Run with:
    cd server && pytest tests/test_role_all_cameras.py -v
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest import mock

import pytest
import sqlalchemy as sa

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

MIGRATION = (Path(__file__).resolve().parents[1] / "migrations" / "versions"
             / "e4f6a8b0c2d3_role_all_cameras.py")


def _set_role(ctx, username, **flags):
    m = ctx.models
    s = ctx.Session()
    try:
        role = s.query(m.User).filter_by(username=username).one().role
        for tier, on in flags.items():
            setattr(role, f"all_cameras_{tier}", on)
        s.commit()
    finally:
        s.close()


def _add_camera(ctx, cid):
    m = ctx.models
    s = ctx.Session()
    try:
        s.add(m.Camera(id=cid, name=f"c{cid}", ip_address=f"192.0.2.{cid}",
                       rtsp_url=f"rtsp://192.0.2.{cid}/s", owner_id=ctx.ids["admin"],
                       is_active=True))
        s.commit()
    finally:
        s.close()


def _scope(ctx, username):
    from services import camera_scope
    from services.camera_audio import audible_camera_ids

    s = ctx.Session()
    try:
        u = s.query(ctx.models.User).filter_by(username=username).one()
        return (camera_scope.visible_camera_ids(s, u),
                camera_scope.manageable_camera_ids(s, u),
                set(audible_camera_ids(s, u)))
    finally:
        s.close()


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.cameras")
    _mount(env, "routers.roles")
    # rhea: an operator-like role, granted camera 3 to view only.
    _add_user(env, "rhea", ["cameras.view", "cameras.manage", "live.view", "live.audio"],
              cameras=(3,))
    return env


def test_off_by_default(ctx):
    view, manage, hear = _scope(ctx, "rhea")
    assert view == {3} and manage == set() and hear == {3}


def test_all_cameras_view_covers_cameras_added_later(ctx):
    _set_role(ctx, "rhea", view=True)
    assert _scope(ctx, "rhea")[0] == {1, 2, 3}
    _add_camera(ctx, 7)
    view, manage, _ = _scope(ctx, "rhea")
    assert view == {1, 2, 3, 7} and manage == set()
    assert ctx.client.get("/api/v1/cameras/7", headers=ctx.jwt("rhea")).status_code == 200
    r = ctx.client.put("/api/v1/cameras/7", json={"name": "x"}, headers=ctx.jwt("rhea"))
    assert r.status_code == 403


def test_all_cameras_manage(ctx):
    _set_role(ctx, "rhea", manage=True)
    _add_camera(ctx, 7)
    assert _scope(ctx, "rhea")[1] == {1, 2, 3, 7}
    r = ctx.client.put("/api/v1/cameras/7", json={"name": "lobby"}, headers=ctx.jwt("rhea"))
    assert r.status_code == 200, r.text


def test_hearing_needs_sight(ctx):
    # The hear flag alone adds no camera: only those the role or a grant shows.
    _set_role(ctx, "rhea", hear=True)
    assert _scope(ctx, "rhea")[2] == {3}
    _set_role(ctx, "rhea", view=True)
    assert _scope(ctx, "rhea")[2] == {1, 2, 3}


def test_view_without_hear_is_muted_where_no_grant_allows(ctx):
    _set_role(ctx, "rhea", view=True)
    # Camera 3: her grant still allows sound; 1 and 2: seen through the role only.
    assert _scope(ctx, "rhea")[2] == {3}


def test_the_permission_layer_still_applies(ctx):
    # A role with every camera but without cameras.manage still cannot edit.
    _add_user(ctx, "val", ["cameras.view"], cameras=())
    _set_role(ctx, "val", manage=True, view=True)
    r = ctx.client.put("/api/v1/cameras/1", json={"name": "x"}, headers=ctx.jwt("val"))
    assert r.status_code == 403


def test_an_extra_role_counts(ctx):
    m = ctx.models
    s = ctx.Session()
    try:
        wide = m.Role(name="every-camera", all_cameras_view=True)
        s.add(wide)
        s.flush()
        uid = s.query(m.User).filter_by(username="rhea").one().id
        s.add(m.UserExtraRole(user_id=uid, role_id=wide.id))
        s.commit()
    finally:
        s.close()
    assert _scope(ctx, "rhea")[0] == {1, 2, 3}


def test_explain_names_the_role(ctx):
    from services import camera_scope

    _set_role(ctx, "rhea", manage=True)
    s = ctx.Session()
    try:
        u = s.query(ctx.models.User).filter_by(username="rhea").one()
        cam = s.get(ctx.models.Camera, 1)
        assert camera_scope.explain_camera(s, u, cam, "manage")[:2] == (True, "role")
        assert camera_scope.explain_camera(s, u, cam, "view")[:2] == (False, "none")
    finally:
        s.close()


def test_an_api_token_stays_inside_its_allow_list(ctx):
    from types import SimpleNamespace

    from services import api_tokens, camera_scope

    _set_role(ctx, "rhea", view=True)

    s = ctx.Session()
    try:
        u = s.query(ctx.models.User).filter_by(username="rhea").one()
        token = SimpleNamespace(user=u, camera_ids=[2], token_id=1, is_superuser=False)
        orig = api_tokens.is_token_principal
        api_tokens.is_token_principal = lambda p: p is token or orig(p)
        try:
            assert camera_scope.visible_camera_ids(s, token) == {2}
        finally:
            api_tokens.is_token_principal = orig
    finally:
        s.close()


# ── setting it ─────────────────────────────────────────────────────────

def _role_id(ctx, username):
    s = ctx.Session()
    try:
        return s.query(ctx.models.User).filter_by(username=username).one().role_id
    finally:
        s.close()


def test_only_a_superuser_sets_it_and_it_is_audited(ctx):
    rid = _role_id(ctx, "rhea")
    body = {"view": True, "manage": False, "hear": True}
    assert ctx.client.put(f"/api/v1/roles/{rid}/cameras", json=body,
                          headers=ctx.jwt("rhea")).status_code == 403
    r = ctx.client.put(f"/api/v1/roles/{rid}/cameras", json=body, headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["all_cameras_view"], got["all_cameras_manage"], got["all_cameras_hear"]) == (
        True, False, True)
    listed = {x["id"]: x for x in ctx.client.get(
        "/api/v1/roles/", headers=ctx.jwt("admin")).json()["roles"]}
    assert listed[rid]["all_cameras_view"] is True
    s = ctx.Session()
    try:
        row = s.query(ctx.models.AuditLog).filter_by(action="role.cameras").one()
        assert row.entity_id == str(rid) or row.entity_id == rid
    finally:
        s.close()
    assert ctx.client.put("/api/v1/roles/99999/cameras", json=body,
                          headers=ctx.jwt("admin")).status_code == 404


# ── the migration ──────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def mig():
    spec = importlib.util.spec_from_file_location("_role_all_cameras_mig", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_adds_the_columns_off(mig):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    eng = sa.create_engine("sqlite://")
    with eng.begin() as conn:
        conn.execute(sa.text("CREATE TABLE roles (id INTEGER PRIMARY KEY, name TEXT)"))
        conn.execute(sa.text("INSERT INTO roles (id, name) VALUES (1, 'operator')"))
        ops = Operations(MigrationContext.configure(conn))
        with mock.patch.object(mig, "op", ops):
            mig.upgrade()
            mig.upgrade()           # safe to run twice
        cols = {c["name"] for c in sa.inspect(conn).get_columns("roles")}
        assert set(mig.COLUMNS) <= cols
        row = conn.execute(sa.text(
            "SELECT all_cameras_view, all_cameras_manage, all_cameras_hear FROM roles")).one()
        assert tuple(bool(v) for v in row) == (False, False, False)


def test_migration_is_on_the_graph(mig):
    assert mig.down_revision == "d3e5f7a9b1c2"
