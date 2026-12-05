# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Camera audio control: a per-camera audio switch (administrators only) and
the ``live.audio`` permission ("Listen to camera audio").

Only the sound is controlled: these tests also check that the switch leaves
the rest of the camera alone.

Run with:
    cd server && pytest tests/test_camera_audio.py -v
"""
from __future__ import annotations

import importlib

from tests.test_api_tokens import _as, _mint, _reachable_get_dbs, env  # noqa: F401 - shared fixture


def _with_streams(env):
    """The shared fixture has no streams router: mount it on the same app."""
    streams = importlib.import_module("routers.streams")
    app = env.client.app
    app.include_router(streams.router, prefix="/api/v1")
    override = next(iter(app.dependency_overrides.values()))
    for g in _reachable_get_dbs([streams]):
        app.dependency_overrides[g] = override
    return env


def _add_user(env, username, perms):
    """A non-superuser with a role holding exactly ``perms``."""
    m = env.models
    s = env.Session()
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
        for cid in (1, 2, 3):
            s.add(m.CameraPermission(user_id=user.id, camera_id=cid, can_view=True,
                                     can_manage=bool({"cameras.manage", "full_access"} & set(perms))))
        s.commit()
    finally:
        s.close()


def _give_camera(env, username, cid):
    """Editing a camera needs ownership (or superuser), as in production."""
    m = env.models
    s = env.Session()
    try:
        uid = s.query(m.User).filter_by(username=username).one().id
        s.query(m.Camera).filter_by(id=cid).update({"owner_id": uid})
        s.commit()
    finally:
        s.close()


def _camera(env, cid):
    s = env.Session()
    try:
        return s.query(env.models.Camera).filter_by(id=cid).one()
    finally:
        s.close()


def _audio_ids(env, who):
    r = env.client.get("/api/v1/streams/audio-access", headers=env.jwt(who))
    assert r.status_code == 200, r.text
    return r.json()["camera_ids"]


# ── the camera switch ─────────────────────────────────────────────────


def test_existing_cameras_keep_audio_on(env):
    r = env.client.get("/api/v1/cameras/1", headers=env.jwt("admin"))
    assert r.status_code == 200, r.text
    assert r.json()["audio_enabled"] is True
    assert _camera(env, 1).audio_enabled is not False


def test_admin_turns_a_cameras_audio_off_and_on(env):
    r = env.client.put("/api/v1/cameras/2", json={"audio_enabled": False},
                       headers=env.jwt("admin"))
    assert r.status_code == 200, r.text
    assert r.json()["audio_enabled"] is False
    cam = _camera(env, 2)
    assert cam.audio_enabled is False
    # Sound only: the camera keeps streaming, recording and detecting.
    assert cam.is_active is True and cam.detection_enabled is not False

    r = env.client.put("/api/v1/cameras/2", json={"audio_enabled": True},
                       headers=env.jwt("admin"))
    assert r.status_code == 200 and r.json()["audio_enabled"] is True


def test_camera_manager_who_is_not_an_admin_gets_403(env):
    _add_user(env, "olly", ["cameras.view", "cameras.manage", "live.view"])
    _give_camera(env, "olly", 1)
    r = env.client.put("/api/v1/cameras/1", json={"audio_enabled": False},
                       headers=env.jwt("olly"))
    assert r.status_code == 403, r.text
    assert _camera(env, 1).audio_enabled is not False
    # Their other camera edits work as before.
    r = env.client.put("/api/v1/cameras/1", json={"location": "Gate"},
                       headers=env.jwt("olly"))
    assert r.status_code == 200, r.text


def test_full_access_role_counts_as_admin(env):
    _add_user(env, "ada", ["full_access"])
    _give_camera(env, "ada", 1)
    r = env.client.put("/api/v1/cameras/1", json={"audio_enabled": False},
                       headers=env.jwt("ada"))
    assert r.status_code == 200, r.text


def test_api_token_cannot_switch_audio(env):
    tok = _mint(env, scopes=["cameras.view", "cameras.manage", "live.view"])["token"]
    r = env.client.put("/api/v1/cameras/1", json={"audio_enabled": False},
                       headers=_as(tok))
    assert r.status_code == 403, r.text
    assert _camera(env, 1).audio_enabled is not False


# ── who may hear ──────────────────────────────────────────────────────


def test_superuser_hears_every_camera_with_audio_on(env):
    _with_streams(env)
    assert _audio_ids(env, "admin") == [1, 2, 3]
    env.client.put("/api/v1/cameras/2", json={"audio_enabled": False},
                   headers=env.jwt("admin"))
    assert _audio_ids(env, "admin") == [1, 3]


def test_user_without_the_permission_hears_nothing(env):
    _with_streams(env)
    # vera can view camera 3 and watch live, but holds no live.audio.
    assert _audio_ids(env, "vera") == []


def test_granted_role_hears_only_cameras_it_can_see_with_audio_on(env):
    _with_streams(env)
    _add_user(env, "lena", ["cameras.view", "live.view", "live.audio"])
    assert _audio_ids(env, "lena") == [1, 2, 3]
    env.client.put("/api/v1/cameras/3", json={"audio_enabled": False},
                   headers=env.jwt("admin"))
    assert _audio_ids(env, "lena") == [1, 2]
    s = env.Session()
    try:
        s.query(env.models.CameraPermission).filter_by(camera_id=1).delete()
        s.commit()
    finally:
        s.close()
    assert _audio_ids(env, "lena") == [2]


def test_null_column_reads_as_on(env):
    # Cameras from before the column (or added by the startup backfill) hold
    # NULL: they keep their audio.
    _with_streams(env)
    s = env.Session()
    try:
        s.query(env.models.Camera).filter_by(id=1).update({"audio_enabled": None})
        s.commit()
    finally:
        s.close()
    assert env.client.get("/api/v1/cameras/1", headers=env.jwt("admin")).json()["audio_enabled"] is True
    assert 1 in _audio_ids(env, "admin")


def test_audio_access_needs_sign_in(env):
    _with_streams(env)
    assert env.client.get("/api/v1/streams/audio-access").status_code == 401


# ── the permission ────────────────────────────────────────────────────


def test_permission_is_seeded_for_admins_only():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from core.database import Base
    from models import Permission, Role, RolePermission
    from services.permission_catalog import NEW_PERMISSIONS_AUDIO, seed_new_permissions

    assert [p.name for p in NEW_PERMISSIONS_AUDIO] == ["live.audio"]
    assert NEW_PERMISSIONS_AUDIO[0].backfill_from is None
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng, tables=[Role.__table__, Permission.__table__,
                                          RolePermission.__table__])
    db = sessionmaker(bind=eng)()
    live = Permission(name="live.view", description="live")
    operator = Role(name="operator")
    db.add_all([live, operator])
    db.flush()
    db.add(RolePermission(role_id=operator.id, permission_id=live.id))
    db.commit()

    created = {name for name, _g, _s in seed_new_permissions(db)}
    assert "live.audio" in created
    audio = db.query(Permission).filter_by(name="live.audio").one()
    assert audio.description == "Listen to camera audio"
    # Watching live no longer means hearing: nobody is granted it on upgrade.
    assert db.query(RolePermission).filter_by(permission_id=audio.id).count() == 0
    db.close()
    eng.dispose()
