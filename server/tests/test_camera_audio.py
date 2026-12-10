# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Camera audio control: a per-camera audio switch (administrators only),
the ``live.audio`` permission (may hear at all) and ``can_hear`` on camera
grants (on which cameras). A user hears a camera only when both allow it.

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


def _add_user(env, username, perms, hear=None):
    """A non-superuser with a role holding exactly ``perms``, granted
    cameras 1-3. ``hear`` maps a camera id to its grant's ``can_hear``
    (unset = the column's default)."""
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
            extra = {"can_hear": hear[cid]} if hear and cid in hear else {}
            s.add(m.CameraPermission(user_id=user.id, camera_id=cid, can_view=True,
                                     can_manage=bool({"cameras.manage", "full_access"} & set(perms)),
                                     **extra))
        s.commit()
    finally:
        s.close()


def _give_camera(env, username, cid):
    """Make ``username`` the camera's creator, as adding it does in
    production: ``owner_id`` plus a view+manage grant (its ``can_hear``
    kept). Editing a camera needs that grant (or superuser)."""
    m = env.models
    s = env.Session()
    try:
        uid = s.query(m.User).filter_by(username=username).one().id
        s.query(m.Camera).filter_by(id=cid).update({"owner_id": uid})
        row = s.query(m.CameraPermission).filter_by(user_id=uid, camera_id=cid).first()
        if row is None:
            s.add(m.CameraPermission(user_id=uid, camera_id=cid, can_view=True, can_manage=True))
        else:
            row.can_view, row.can_manage = True, True
        s.commit()
    finally:
        s.close()


def _user_id(env, username):
    s = env.Session()
    try:
        return s.query(env.models.User).filter_by(username=username).one().id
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


def _give_role_perm(env, username, perm):
    m = env.models
    s = env.Session()
    try:
        user = s.query(m.User).filter_by(username=username).one()
        p = s.query(m.Permission).filter_by(name=perm).first()
        if p is None:
            p = m.Permission(name=perm, description=perm)
            s.add(p)
            s.flush()
        s.add(m.RolePermission(role_id=user.role_id, permission_id=p.id))
        s.commit()
    finally:
        s.close()


def test_hearing_needs_the_permission_and_the_grant(env):
    # vera is granted camera 3 (a grant from before can_hear: yes) but her
    # role lacks live.audio, so she hears nothing until it is given.
    _with_streams(env)
    assert _audio_ids(env, "vera") == []
    _give_role_perm(env, "vera", "live.audio")
    assert _audio_ids(env, "vera") == [3]


def test_can_hear_is_set_per_camera(env):
    _with_streams(env)
    _add_user(env, "lena", ["cameras.view", "live.view", "live.audio"], hear={2: False})
    assert _audio_ids(env, "lena") == [1, 3]
    env.client.put("/api/v1/cameras/3", json={"audio_enabled": False},
                   headers=env.jwt("admin"))
    assert _audio_ids(env, "lena") == [1]
    s = env.Session()
    try:
        s.query(env.models.CameraPermission).filter_by(camera_id=1).delete()
        s.commit()
    finally:
        s.close()
    assert _audio_ids(env, "lena") == []


def test_null_can_hear_reads_as_yes(env):
    _with_streams(env)
    _add_user(env, "nina", ["cameras.view", "live.audio"], hear={1: None, 2: None, 3: None})
    assert _audio_ids(env, "nina") == [1, 2, 3]


def test_owner_without_the_permission_hears_nothing(env):
    _with_streams(env)
    _add_user(env, "pia", ["cameras.view"])
    _give_camera(env, "pia", 1)
    assert _audio_ids(env, "pia") == []


def test_a_creators_sound_follows_their_grant(env):
    # Owning a camera is an ordinary grant now (P1-3): a creator whose
    # can_hear was turned off hears nothing there, like anyone else.
    _with_streams(env)
    _add_user(env, "omar", ["cameras.view", "live.audio"], hear={1: False, 2: False, 3: False})
    assert _audio_ids(env, "omar") == []
    _give_camera(env, "omar", 2)
    assert _audio_ids(env, "omar") == []


def test_full_access_role_hears_whatever_the_grant(env):
    _with_streams(env)
    _add_user(env, "fay", ["full_access"], hear={1: False, 2: False, 3: False})
    assert _audio_ids(env, "fay") == [1, 2, 3]


def test_assigning_a_grant_sets_can_hear(env):
    _with_streams(env)
    _add_user(env, "gus", ["cameras.view", "live.audio"])
    uid = _user_id(env, "gus")
    r = env.client.post("/api/v1/cameras/1/permissions",
                        json={"user_id": uid, "can_view": True, "can_hear": False},
                        headers=env.jwt("admin"))
    assert r.status_code == 200, r.text
    assert r.json()["can_hear"] is False
    assert _audio_ids(env, "gus") == [2, 3]
    rows = env.client.get("/api/v1/cameras/1/permissions", headers=env.jwt("admin")).json()
    assert next(x for x in rows if x["user_id"] == uid)["can_hear"] is False
    # Re-assigning without can_hear (a client that does not know the field,
    # or a change to can_manage only) keeps the restriction.
    r = env.client.post("/api/v1/cameras/1/permissions",
                        json={"user_id": uid, "can_view": True, "can_manage": False},
                        headers=env.jwt("admin"))
    assert r.status_code == 200 and r.json()["can_hear"] is False
    assert _audio_ids(env, "gus") == [2, 3]
    # Only an explicit true gives it back.
    r = env.client.post("/api/v1/cameras/1/permissions",
                        json={"user_id": uid, "can_view": True, "can_hear": True},
                        headers=env.jwt("admin"))
    assert r.status_code == 200 and r.json()["can_hear"] is True
    assert _audio_ids(env, "gus") == [1, 2, 3]


def test_a_new_grant_without_can_hear_may_hear(env):
    _with_streams(env)
    _add_user(env, "hal", ["cameras.view", "live.audio"])
    uid = _user_id(env, "hal")
    s = env.Session()
    try:
        s.query(env.models.CameraPermission).filter_by(user_id=uid, camera_id=2).delete()
        s.commit()
    finally:
        s.close()
    assert _audio_ids(env, "hal") == [1, 3]
    r = env.client.post("/api/v1/cameras/2/permissions",
                        json={"user_id": uid, "can_view": True},
                        headers=env.jwt("admin"))
    assert r.status_code == 200 and r.json()["can_hear"] is True
    assert _audio_ids(env, "hal") == [1, 2, 3]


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


def test_permission_follows_live_view_on_upgrade():
    # Hearing came with watching live: on upgrade every role that can watch
    # live gets live.audio, so nobody loses sound.
    from services.permission_catalog import UPGRADE_PATH_PERMISSIONS

    audio = {p.name: p for p in UPGRADE_PATH_PERMISSIONS}["live.audio"]
    assert audio.backfill_from == "live.view"
    assert audio.description == "Hear camera audio in the dashboard"
