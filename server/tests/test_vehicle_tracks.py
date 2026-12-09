# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Vehicle tracks: the vehicle.pose.v1 consumer, the track, and geotagged detections."""

from __future__ import annotations

import os
import secrets
import sys
import types as _types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HERE))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_vehicles_test.db")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

_lm = _types.ModuleType("core.logging_config")


class _L:
    def __getattr__(self, _n):
        return lambda *a, **k: None


_lm.__getattr__ = lambda _n: _L()
_lm.setup_logging = lambda *a, **k: None
sys.modules.setdefault("core.logging_config", _lm)

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.database as cdb  # noqa: E402
import models  # noqa: E402
import services.vehicle_pose_consumer as vpc  # noqa: E402
from routers import vehicles as rv  # noqa: E402

T0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)


def pose(camera, t, *, lat=17.6, lon=78.12, rel=30.0, **payload):
    p = {"vehicle": "survey-drone", "kind": "air", "frame": "wgs84",
         "observed_at": t.isoformat(), "lat": lat, "lon": lon, "alt_m": rel + 500,
         "rel_alt_m": rel, "depth_m": None, "heading_deg": 90.0, "ground_speed_mps": 8.0,
         "fix": "3d", "armed": True, "mode": "AUTO", "battery_pct": 80}
    p.update(payload)
    return {"id": "evt_1", "schema": "vehicle.pose.v1", "correlation_id": None,
            "camera_id": camera, "ts": t.isoformat(), "producer": "app:mavlink-bridge",
            "payload": p}


def run(coro):
    import asyncio
    return asyncio.run(coro)


@pytest.fixture()
def db(monkeypatch):
    monkeypatch.setitem(sys.modules, "core.database", cdb)
    monkeypatch.setitem(sys.modules, "models", models)
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    models.Base.metadata.create_all(eng)
    session_local = sessionmaker(bind=eng)
    monkeypatch.setattr(cdb, "SessionLocal", session_local)
    s = session_local()
    role = models.Role(name="admin")
    s.add(role)
    s.commit()
    # Seeing cameras needs cameras.view and a grant (RBAC P3, P1-3a).
    view = models.Permission(name="cameras.view", description="")
    s.add(view)
    s.flush()
    s.add(models.RolePermission(role_id=role.id, permission_id=view.id))
    s.commit()
    users = {}
    for name in ("alice", "bob"):
        u = models.User(username=name, email=f"{name}@x", hashed_password="x",
                        role_id=role.id)
        s.add(u)
        s.commit()
        users[name] = u
    cams = {}
    for name, owner in (("hall", "alice"), ("lot", "bob")):
        c = models.Camera(name=name, ip_address="10.0.0.9",
                          owner_id=users[owner].id)
        s.add(c)
        s.commit()
        s.add(models.CameraPermission(user_id=users[owner].id, camera_id=c.id, can_view=True))
        s.commit()
        cams[name] = c
    yield s, users, cams
    s.close()


# ── The consumer's decision core ────────────────────────────────────



# ── the consumer ──────────────────────────────────────────────────────


def test_a_pose_is_stored_on_its_camera(db):
    s, _u, cams = db
    cam = cams["hall"].id
    assert vpc.apply_pose_event(pose(f"cam{cam}", T0)) == "applied"
    row = s.query(models.VehiclePose).one()
    assert (row.camera_id, row.vehicle, row.kind, row.lat, row.lon, row.rel_alt_m,
            row.armed, row.mode, row.battery_pct) == (
        cam, "survey-drone", "air", 17.6, 78.12, 30.0, True, "AUTO", 80)
    assert rv._aware(row.ts) == T0


def test_off_contract_poses_are_refused(db):
    s, _u, cams = db
    cam = f"cam{cams['hall'].id}"
    assert vpc.apply_pose_event("nope") == "malformed"
    assert vpc.apply_pose_event({"payload": {}}) == "malformed"
    assert vpc.apply_pose_event(pose(cam, T0, vehicle="")) == "malformed"
    assert vpc.apply_pose_event(pose(cam, T0, armed="yes")) == "malformed"
    assert vpc.apply_pose_event(pose("drone-1", T0)) == "bad-camera"
    assert s.query(models.VehiclePose).count() == 0


def test_nonsense_values_are_dropped_not_stored(db):
    s, _u, cams = db
    cam = f"cam{cams['hall'].id}"
    vpc.apply_pose_event(pose(cam, T0, lat=95.0, battery_pct=140, heading_deg=-5,
                              kind="spaceship"))
    vpc.apply_pose_event(pose(cam, T0 + timedelta(seconds=1), lat=17.6, lon=None))
    a, b = s.query(models.VehiclePose).order_by(models.VehiclePose.id).all()
    assert (a.lat, a.lon, a.battery_pct, a.heading_deg, a.kind) == (
        None, None, None, None, "unknown")
    assert (b.lat, b.lon) == (None, None)            # half a position is no position


def test_old_poses_are_pruned(db, monkeypatch):
    s, _u, cams = db
    cam = f"cam{cams['hall'].id}"
    now = datetime.now(UTC)
    vpc.apply_pose_event(pose(cam, now - timedelta(days=40)))
    monkeypatch.setattr(vpc, "_PRUNE_EVERY", 1)
    monkeypatch.setattr(vpc, "_applies_since_prune", 0)
    vpc.apply_pose_event(pose(cam, now))
    assert s.query(models.VehiclePose).count() == 1


# ── the track ─────────────────────────────────────────────────────────


def fly(cam, n=11):
    """A straight line north, one pose a second, about 11 m apart."""
    for i in range(n):
        vpc.apply_pose_event(pose(f"cam{cam}", T0 + timedelta(seconds=i),
                                  lat=17.6 + i * 0.0001, rel=20.0 + i))


def test_a_track_and_what_it_adds_up_to(db):
    s, users, cams = db
    cam = cams["hall"].id
    fly(cam)
    got = run(rv.vehicle_track(cam, start=T0 - timedelta(minutes=1),
                               end=T0 + timedelta(minutes=1), limit=100, db=s,
                               user=users["alice"]))
    summary = got["summary"]
    assert (got["vehicle"], got["kind"], summary["poses"], summary["duration_s"]) == (
        "survey-drone", "air", 11, 10.0)
    assert 110 < summary["distance_m"] < 112             # 10 x 0.0001 deg of latitude
    assert summary["max_rel_alt_m"] == 30.0
    assert summary["bounds"]["south"] == 17.6 and summary["bounds"]["north"] > 17.6009
    assert got["poses"][0]["t"] == T0.isoformat()


def test_a_bad_fix_is_not_counted_as_distance(db):
    s, users, cams = db
    cam = cams["hall"].id
    vpc.apply_pose_event(pose(f"cam{cam}", T0, lat=17.6))
    vpc.apply_pose_event(pose(f"cam{cam}", T0 + timedelta(seconds=1), lat=18.6))   # 111 km
    vpc.apply_pose_event(pose(f"cam{cam}", T0 + timedelta(seconds=2), lat=18.6001))
    got = run(rv.vehicle_track(cam, start=T0 - timedelta(minutes=1),
                               end=T0 + timedelta(minutes=1), limit=100, db=s,
                               user=users["alice"]))
    assert got["summary"]["distance_m"] < 20


def test_someone_elses_vehicle_is_not_found(db):
    from fastapi import HTTPException
    s, users, cams = db
    fly(cams["lot"].id)
    with pytest.raises(HTTPException) as e:
        run(rv.vehicle_track(cams["lot"].id, start=None, end=None, limit=10, db=s,
                             user=users["alice"]))
    assert e.value.status_code == 404
    listed = run(rv.list_vehicles(db=s, user=users["alice"]))
    assert listed == []
    listed = run(rv.list_vehicles(db=s, user=users["bob"]))
    assert [(v["camera_id"], v["vehicle"]) for v in listed] == [
        (cams["lot"].id, "survey-drone")]
    assert listed[0]["last"]["t"] == (T0 + timedelta(seconds=10)).isoformat()


def test_a_window_must_make_sense(db):
    from fastapi import HTTPException
    s, users, cams = db
    for start, end in ((T0, T0 - timedelta(seconds=1)), (T0 - timedelta(days=8), T0)):
        with pytest.raises(HTTPException) as e:
            run(rv.vehicle_track(cams["hall"].id, start=start, end=end, limit=10, db=s,
                                 user=users["alice"]))
        assert e.value.status_code == 422


# ── the findings ──────────────────────────────────────────────────────


def detection(s, cam, at, label="person", **kw):
    e = models.TimelineEvent(camera_id=cam, source="tier0", event_type="track",
                             label=label, score=0.9, track_id=str(at.timestamp()),
                             started_at=at, **kw)
    s.add(e)
    s.commit()
    return e


def test_each_detection_says_where_it_was_seen(db):
    s, users, cams = db
    cam = cams["hall"].id
    fly(cam)
    person = detection(s, cam, T0 + timedelta(seconds=4, milliseconds=400))
    car = detection(s, cam, T0 + timedelta(seconds=9), label="car")
    late = detection(s, cam, T0 + timedelta(seconds=30))            # drone long gone
    got = run(rv.vehicle_findings(cam, start=T0 - timedelta(minutes=1),
                                  end=T0 + timedelta(minutes=1), label=None, db=s,
                                  user=users["alice"]))
    assert (got["count"], got["geotagged"], got["labels"]) == (
        3, 2, {"person": 2, "car": 1})
    by_id = {f["event_id"]: f for f in got["findings"]}
    assert by_id[person.id]["where"]["lat"] == pytest.approx(17.6004)
    assert by_id[person.id]["where"]["pose_offset_s"] == -0.4
    assert by_id[car.id]["where"]["rel_alt_m"] == 29.0
    assert by_id[late.id]["where"] is None


def test_a_plate_read_is_placed_by_when_it_was_seen(db):
    s, users, cams = db
    cam = cams["hall"].id
    fly(cam)
    # The visit started at 0 s, but the plate was read at 8 s.
    e = detection(s, cam, T0, label="car", plate_text="TS09AB1234",
                  observed_at=T0 + timedelta(seconds=8))
    got = run(rv.vehicle_findings(cam, start=T0 - timedelta(minutes=1),
                                  end=T0 + timedelta(minutes=1), label="car", db=s,
                                  user=users["alice"]))
    (f,) = got["findings"]
    assert f["event_id"] == e.id and f["plate_text"] == "TS09AB1234"
    assert f["where"]["rel_alt_m"] == 28.0


def test_nearest_pose_respects_the_tolerance():
    p = [models.VehiclePose(ts=T0), models.VehiclePose(ts=T0 + timedelta(seconds=10))]
    times = [x.ts for x in p]
    assert rv.nearest_pose(p, times, T0 + timedelta(seconds=2)) is p[0]
    assert rv.nearest_pose(p, times, T0 + timedelta(seconds=9)) is p[1]
    assert rv.nearest_pose(p, times, T0 + timedelta(seconds=5)) is None
    assert rv.nearest_pose([], [], T0) is None
