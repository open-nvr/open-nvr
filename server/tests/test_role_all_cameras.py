# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A role may reach every camera, per tier (P1-3, D13).

The built-in camera group "All cameras", given to a role, covers every
camera, including ones added later, like a grant on each (it replaced the
``roles.all_cameras_*`` ticks, migration a7c9e1b3d5f8). A role may also be
given single cameras. The permission for the action is still the route's
to check. Only a superuser gives them.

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


def _give_all(s, m, role_id, **flags):
    from services.camera_groups import ensure_all_group

    group = ensure_all_group(s)
    row = s.query(m.CameraGroupAccess).filter_by(group_id=group.id, role_id=role_id).first()
    if row is None:
        row = m.CameraGroupAccess(group_id=group.id, role_id=role_id)
        s.add(row)
    for tier, on in flags.items():
        setattr(row, f"can_{tier}", on)
    s.commit()


def _set_role(ctx, username, **flags):
    m = ctx.models
    s = ctx.Session()
    try:
        _give_all(s, m, s.query(m.User).filter_by(username=username).one().role_id, **flags)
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
    _mount(env, "routers.camera_groups")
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
        wide = m.Role(name="every-camera")
        s.add(wide)
        s.flush()
        uid = s.query(m.User).filter_by(username="rhea").one().id
        s.add(m.UserExtraRole(user_id=uid, role_id=wide.id))
        s.commit()
        _give_all(s, m, wide.id, view=True)
    finally:
        s.close()
    assert _scope(ctx, "rhea")[0] == {1, 2, 3}


def test_explain_names_the_group(ctx):
    from services import camera_scope

    _set_role(ctx, "rhea", manage=True)
    s = ctx.Session()
    try:
        u = s.query(ctx.models.User).filter_by(username="rhea").one()
        cam = s.get(ctx.models.Camera, 1)
        assert tuple(camera_scope.explain_camera(s, u, cam, "manage")) == (
            True, "group", "All cameras")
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
    got = ctx.client.get(f"/api/v1/camera-groups/access/roles/{rid}",
                         headers=ctx.jwt("admin")).json()
    assert got["groups"] == [] and got["cameras"] == []
    groups = ctx.client.get("/api/v1/camera-groups/", headers=ctx.jwt("admin")).json()["groups"]
    everything = groups[0]
    assert everything["key"] == "all" and everything["builtin"] is True
    body = {"groups": [{"group_id": everything["id"], "view": True, "hear": True}],
            "cameras": [{"camera_id": 1, "manage": True}]}
    url = f"/api/v1/camera-groups/access/roles/{rid}"
    assert ctx.client.put(url, json=body, headers=ctx.jwt("rhea")).status_code == 403
    r = ctx.client.put(url, json=body, headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text
    got = r.json()
    assert [(g["name"], g["view"], g["manage"], g["hear"]) for g in got["groups"]] == [
        ("All cameras", True, False, True)]
    assert [(c["camera_id"], c["manage"]) for c in got["cameras"]] == [(1, True)]
    _add_camera(ctx, 7)
    view, manage, _ = _scope(ctx, "rhea")
    assert view == {1, 2, 3, 7} and manage == {1}
    s = ctx.Session()
    try:
        row = s.query(ctx.models.AuditLog).filter_by(action="role.camera_access").one()
        assert str(row.entity_id) == str(rid)
    finally:
        s.close()
    # Leaving everything out takes it all back.
    r = ctx.client.put(url, json={}, headers=ctx.jwt("admin"))
    assert r.json()["groups"] == [] and r.json()["cameras"] == []
    assert _scope(ctx, "rhea")[:2] == ({3}, set())
    assert ctx.client.put("/api/v1/camera-groups/access/roles/99999", json=body,
                          headers=ctx.jwt("admin")).status_code == 404


def test_hearing_needs_seeing_when_given(ctx):
    rid = _role_id(ctx, "rhea")
    r = ctx.client.put(f"/api/v1/camera-groups/access/roles/{rid}",
                       json={"cameras": [{"camera_id": 1, "hear": True}]},
                       headers=ctx.jwt("admin"))
    assert r.status_code == 400


def test_a_role_given_one_camera(ctx):
    from services import camera_scope

    m = ctx.models
    s = ctx.Session()
    try:
        rid = s.query(m.User).filter_by(username="rhea").one().role_id
        s.add(m.RoleCameraAccess(role_id=rid, camera_id=2, can_view=True, can_hear=True))
        s.commit()
    finally:
        s.close()
    view, manage, hear = _scope(ctx, "rhea")
    assert view == {2, 3} and manage == set() and hear == {2, 3}
    s = ctx.Session()
    try:
        u = s.query(m.User).filter_by(username="rhea").one()
        d = camera_scope.explain_camera(s, u, s.get(m.Camera, 2), "view")
        assert (d.allowed, d.source, d.via) == (True, "role", u.role.name)
    finally:
        s.close()


def test_the_all_cameras_group_cannot_be_changed(ctx):
    groups = ctx.client.get("/api/v1/camera-groups/", headers=ctx.jwt("admin")).json()["groups"]
    gid = groups[0]["id"]
    h = ctx.jwt("admin")
    assert ctx.client.put(f"/api/v1/camera-groups/{gid}", json={"name": "x"},
                          headers=h).status_code == 400
    assert ctx.client.delete(f"/api/v1/camera-groups/{gid}", headers=h).status_code == 400
    assert ctx.client.post(f"/api/v1/camera-groups/{gid}/cameras", json={"camera_ids": [1]},
                           headers=h).status_code == 400
    # Its name is taken.
    assert ctx.client.post("/api/v1/camera-groups/", json={"name": "All cameras"},
                           headers=h).status_code == 409


def test_add_cameras_and_filter_the_camera_list(ctx):
    h = ctx.jwt("admin")
    g = ctx.client.post("/api/v1/camera-groups/", json={"name": "Gate", "camera_ids": [1]},
                        headers=h).json()
    r = ctx.client.post(f"/api/v1/camera-groups/{g['id']}/cameras",
                        json={"camera_ids": [1, 2]}, headers=h)
    assert r.status_code == 200, r.text
    assert sorted(c["id"] for c in r.json()["cameras"]) == [1, 2]
    listed = ctx.client.get(f"/api/v1/cameras/?group_id={g['id']}&status=all", headers=h).json()
    assert sorted(c["id"] for c in listed["cameras"]) == [1, 2]
    # rhea sees camera 3 only: Gate holds none of hers, so she is not shown it.
    names = ctx.client.get("/api/v1/camera-groups/names", headers=ctx.jwt("rhea")).json()
    assert [(x["name"], x["count"]) for x in names["groups"]] == [("All cameras", 1)]
    names = ctx.client.get("/api/v1/camera-groups/names", headers=h).json()
    assert [(x["name"], x["count"]) for x in names["groups"]] == [("All cameras", 3), ("Gate", 2)]


def test_a_person_given_groups_keeps_expiry_on_save(ctx):
    from datetime import UTC, datetime, timedelta

    m = ctx.models
    h = ctx.jwt("admin")
    g = ctx.client.post("/api/v1/camera-groups/", json={"name": "Gate", "camera_ids": [1]},
                        headers=h).json()
    s = ctx.Session()
    try:
        uid = s.query(m.User).filter_by(username="rhea").one().id
    finally:
        s.close()
    url = f"/api/v1/camera-groups/access/users/{uid}"
    r = ctx.client.put(url, json={"groups": [{"group_id": g["id"], "view": True}]}, headers=h)
    assert r.status_code == 200, r.text
    ends = datetime.now(UTC) + timedelta(days=3)
    s = ctx.Session()
    try:
        s.query(m.CameraGroupAccess).filter_by(user_id=uid).one().expires_at = ends
        s.commit()
    finally:
        s.close()
    r = ctx.client.put(url, json={"groups": [{"group_id": g["id"], "view": True,
                                              "manage": True}]}, headers=h)
    got = r.json()["groups"][0]
    assert got["manage"] is True and got["expires_at"] is not None
    assert _scope(ctx, "rhea")[1] == {1}
    assert "from_roles" in r.json()


def test_deleting_a_role_clears_its_cameras(ctx):
    m = ctx.models
    s = ctx.Session()
    try:
        role = m.Role(name="temp")
        s.add(role)
        s.flush()
        s.add(m.RoleCameraAccess(role_id=role.id, camera_id=1, can_view=True))
        s.commit()
        _give_all(s, m, role.id, view=True)
        rid = role.id
    finally:
        s.close()
    r = ctx.client.delete(f"/api/v1/roles/{rid}", headers=ctx.jwt("admin"))
    assert r.status_code == 204, r.text
    s = ctx.Session()
    try:
        assert s.query(m.RoleCameraAccess).filter_by(role_id=rid).count() == 0
        assert s.query(m.CameraGroupAccess).filter_by(role_id=rid).count() == 0
    finally:
        s.close()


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


# ── the All cameras migration ──────────────────────────────────────────

GROUP_MIGRATION = MIGRATION.parent / "a7c9e1b3d5f8_all_cameras_group.py"


@pytest.fixture(scope="module")
def gmig():
    spec = importlib.util.spec_from_file_location("_all_cameras_group_mig", GROUP_MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _old_schema(conn):
    for ddl in (
        "CREATE TABLE roles (id INTEGER PRIMARY KEY, name TEXT, all_cameras_view BOOLEAN "
        "NOT NULL DEFAULT 0, all_cameras_manage BOOLEAN NOT NULL DEFAULT 0, "
        "all_cameras_hear BOOLEAN NOT NULL DEFAULT 0)",
        "CREATE TABLE users (id INTEGER PRIMARY KEY)",
        "CREATE TABLE cameras (id INTEGER PRIMARY KEY)",
        "CREATE TABLE camera_groups (id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL "
        "UNIQUE, description VARCHAR(255), created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE camera_group_access (id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL, "
        "role_id INTEGER, user_id INTEGER, can_view BOOLEAN NOT NULL DEFAULT 0, "
        "can_manage BOOLEAN NOT NULL DEFAULT 0, can_hear BOOLEAN NOT NULL DEFAULT 0, "
        "expires_at DATETIME)",
    ):
        conn.execute(sa.text(ddl))
    conn.execute(sa.text("INSERT INTO roles VALUES (1, 'operator', 1, 0, 1), "
                         "(2, 'viewer', 0, 0, 0), (3, 'site', 0, 1, 0)"))
    conn.execute(sa.text("INSERT INTO camera_groups (id, name) VALUES (5, 'All cameras')"))


def test_group_migration_moves_role_ticks_into_the_group(gmig):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    eng = sa.create_engine("sqlite://")
    with eng.begin() as conn:
        _old_schema(conn)
        ops = Operations(MigrationContext.configure(conn))
        with mock.patch.object(gmig, "op", ops):
            gmig.upgrade()
            gmig.upgrade()          # safe to run twice
        groups = dict(conn.execute(sa.text("SELECT name, key FROM camera_groups")).all())
        assert groups == {"All cameras (custom)": None, "All cameras": "all"}
        gid = conn.execute(sa.text("SELECT id FROM camera_groups WHERE key = 'all'")).scalar()
        rows = conn.execute(sa.text(
            "SELECT role_id, can_view, can_manage, can_hear FROM camera_group_access "
            "WHERE group_id = :g ORDER BY role_id"), {"g": gid}).all()
        assert [tuple(int(v) for v in r) for r in rows] == [(1, 1, 0, 1), (3, 0, 1, 0)]
        assert sa.inspect(conn).has_table("role_camera_access")

        conn.execute(sa.text("UPDATE camera_group_access SET can_manage = 1 WHERE role_id = 1"))
        with mock.patch.object(gmig, "op", ops):
            gmig.downgrade()
        assert conn.execute(sa.text(
            "SELECT all_cameras_view, all_cameras_manage, all_cameras_hear FROM roles "
            "WHERE id = 1")).one() == (1, 1, 1)
        assert conn.execute(sa.text("SELECT count(*) FROM camera_group_access")).scalar() == 0
        assert not sa.inspect(conn).has_table("role_camera_access")
        assert "key" not in {c["name"] for c in sa.inspect(conn).get_columns("camera_groups")}


def test_group_migration_is_on_the_graph(gmig):
    assert gmig.down_revision == "f3c5e7a9b1d2"
