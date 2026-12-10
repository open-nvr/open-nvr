# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Owning a camera is an ordinary grant (P1-3, D5).

``cameras.owner_id`` used to give full rights in some checks and none in
others. Now it only records who added the camera: adding one writes its
creator a view+manage grant, an administrator can take that away like any
other grant, and migration ``d3e5f7a9b1c2`` gives every existing owner the
grant they had in effect so nobody loses access on upgrade.

Run with:
    cd server && pytest tests/test_camera_owner_grants.py -v
"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from unittest import mock

import pytest
import sqlalchemy as sa

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

MIGRATION = (Path(__file__).resolve().parents[1] / "migrations" / "versions"
             / "d3e5f7a9b1c2_camera_owner_grants.py")


# ── the migration ──────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def mig():
    spec = importlib.util.spec_from_file_location("_owner_grants_mig", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _schema(conn):
    conn.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
    conn.execute(sa.text(
        "CREATE TABLE cameras (id INTEGER PRIMARY KEY, owner_id INTEGER, deleted_at TEXT)"))
    conn.execute(sa.text(
        "CREATE TABLE camera_permissions (id INTEGER PRIMARY KEY, user_id INTEGER, "
        "camera_id INTEGER, can_view BOOLEAN, can_manage BOOLEAN, can_hear BOOLEAN)"))


def _grants(conn):
    return {(u, c): (bool(v), bool(m), h) for u, c, v, m, h in conn.execute(sa.text(
        "SELECT user_id, camera_id, can_view, can_manage, can_hear FROM camera_permissions"))}


def test_migration_gives_every_owner_the_grant_they_had(mig):
    eng = sa.create_engine("sqlite://")
    conn = eng.connect()
    with conn.begin():
        _schema(conn)
        conn.execute(sa.text("INSERT INTO users (id) VALUES (1), (2), (3)"))
        conn.execute(sa.text(
            "INSERT INTO cameras (id, owner_id, deleted_at) VALUES "
            "(10, 1, NULL),"          # owner with no grant row
            "(11, 2, NULL),"          # owner holding a view-only, muted row
            "(12, 3, '2026-12-01'),"  # binned: history outlives the camera
            "(13, 99, NULL),"         # owner's user row is gone
            "(14, NULL, NULL)"))      # nobody owns it
        conn.execute(sa.text(
            "INSERT INTO camera_permissions (user_id, camera_id, can_view, can_manage, can_hear) "
            "VALUES (2, 11, 1, 0, 0), (1, 14, 1, 0, NULL)"))

    with mock.patch.object(mig.op, "get_bind", return_value=conn):
        with conn.begin():
            mig.upgrade()
            first = _grants(conn)
        with conn.begin():
            mig.upgrade()           # safe to run twice
            second = _grants(conn)
    conn.close()

    assert first[(1, 10)] == (True, True, 1)
    assert first[(2, 11)] == (True, True, 1)
    assert first[(3, 12)] == (True, True, 1)
    assert (99, 13) not in first
    assert first[(1, 14)] == (True, False, None)     # not an owner: untouched
    assert len(first) == 4
    assert second == first


def test_migration_tolerates_a_database_without_the_tables(mig):
    eng = sa.create_engine("sqlite://")
    conn = eng.connect()
    with mock.patch.object(mig.op, "get_bind", return_value=conn):
        with conn.begin():
            mig.upgrade()
    conn.close()


def test_migration_is_on_the_graph(mig):
    assert mig.down_revision == "c9d2e4f6a8b1"


# ── the running system ─────────────────────────────────────────────────

@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.cameras")
    # otto adds cameras; no cameras.assign. Camera 4 is his, with the grant
    # adding it gave him. Camera 5 names him as owner but his grant was taken.
    _add_user(env, "otto", ["cameras.view", "cameras.manage", "live.view"], cameras=())
    m = env.models
    s = env.Session()
    try:
        otto = s.query(m.User).filter_by(username="otto").one()
        for cid in (4, 5):
            s.add(m.Camera(id=cid, name=f"c{cid}", ip_address=f"192.0.2.{cid}",
                           rtsp_url=f"rtsp://192.0.2.{cid}/s", owner_id=otto.id,
                           is_active=True))
        s.flush()
        s.add(m.CameraPermission(user_id=otto.id, camera_id=4, can_view=True, can_manage=True))
        s.commit()
    finally:
        s.close()
    return env


def _user(ctx, s, name):
    return s.query(ctx.models.User).filter_by(username=name).one()


def test_owning_alone_gives_nothing(ctx):
    h = ctx.jwt("otto")
    assert ctx.client.get("/api/v1/cameras/4", headers=h).status_code == 200
    assert ctx.client.get("/api/v1/cameras/5", headers=h).status_code == 403
    r = ctx.client.put("/api/v1/cameras/5", json={"name": "x"}, headers=h)
    assert r.status_code == 403
    assert ctx.client.delete("/api/v1/cameras/5", headers=h).status_code == 403


def test_the_cameras_list_follows_grants_not_ownership(ctx):
    r = ctx.client.get("/api/v1/cameras/", headers=ctx.jwt("otto"))
    assert r.status_code == 200, r.text
    body = r.json()
    items = body["cameras"] if isinstance(body, dict) else body
    assert {c["id"] for c in items} == {4}


def test_a_creator_assigns_only_while_they_manage(ctx):
    from services.camera_grants import assignable_camera_ids

    s = ctx.Session()
    try:
        otto = _user(ctx, s, "otto")
        assert assignable_camera_ids(s, otto) == {4}
        # An administrator lowers his grant on 4 to view: he no longer manages
        # it, so he can no longer hand it out.
        row = s.query(ctx.models.CameraPermission).filter_by(user_id=otto.id, camera_id=4).one()
        row.can_manage = False
        s.commit()
        s.expire_all()
        assert assignable_camera_ids(s, _user(ctx, s, "otto")) == set()
    finally:
        s.close()


def test_the_permissions_list_shows_grant_rows_only(ctx):
    r = ctx.client.get("/api/v1/cameras/5/permissions", headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text
    assert r.json() == []          # owner without a grant: no invented row
    r = ctx.client.get("/api/v1/cameras/4/permissions", headers=ctx.jwt("admin"))
    rows = r.json()
    assert [(e["username"], e["is_owner"], e["can_manage"]) for e in rows] == [
        ("otto", True, True)]


def test_an_administrator_can_take_the_creators_grant_away(ctx):
    r = ctx.client.delete("/api/v1/cameras/4/permissions/"
                          f"{_id(ctx, 'otto')}", headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text
    assert ctx.client.get("/api/v1/cameras/4", headers=ctx.jwt("otto")).status_code == 403


def test_the_bin_lists_cameras_the_user_was_granted(ctx):
    from datetime import UTC, datetime

    m = ctx.models
    s = ctx.Session()
    try:
        for cid in (4, 5):
            s.get(m.Camera, cid).deleted_at = datetime.now(UTC)
        s.commit()
    finally:
        s.close()
    r = ctx.client.get("/api/v1/cameras/deleted", headers=ctx.jwt("otto"))
    assert r.status_code == 200, r.text
    assert {c["id"] for c in r.json()["cameras"]} == {4}


def _id(ctx, name):
    s = ctx.Session()
    try:
        return _user(ctx, s, name).id
    finally:
        s.close()


def test_adding_a_camera_grants_its_creator(ctx, monkeypatch):
    import services.camera_identity as ci
    from schemas import CameraCreate
    from services.camera_service import CameraService
    from services.mediamtx_admin_service import MediaMtxAdminService

    async def _no_push(**_kw):
        raise RuntimeError("no media server in this test")

    monkeypatch.setattr(MediaMtxAdminService, "push_rtsp_stream", staticmethod(_no_push))
    monkeypatch.setattr(ci, "protect_camera_dir", lambda *a, **k: None)

    otto_id = _id(ctx, "otto")
    s = ctx.Session()
    try:
        cam = asyncio.run(CameraService.create_camera(
            s, CameraCreate(name="new", ip_address="192.0.2.50", port=554,
                            rtsp_url="rtsp://192.0.2.50/s"), otto_id))
        cid = cam.id
    finally:
        s.close()

    s = ctx.Session()
    try:
        row = s.query(ctx.models.CameraPermission).filter_by(
            user_id=otto_id, camera_id=cid).one()
        assert (row.can_view, row.can_manage) == (True, True)
    finally:
        s.close()
    assert ctx.client.get(f"/api/v1/cameras/{cid}", headers=ctx.jwt("otto")).status_code == 200
