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
        # Owning a camera grants nothing since RBAC P1-3a: each owner is
        # given their own camera, as the upgrade does for existing owners.
        s.add(models.CameraPermission(user_id=users[owner].id, camera_id=c.id,
                                      can_view=True, can_manage=True))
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


# ── the mission report ────────────────────────────────────────────────


def mission(cam, *, before=3, flying=11, after=3, start=T0):
    """Parked, then armed and flying north, then disarmed: one pose a second."""
    t = start
    for i in range(before + flying + after):
        armed = before <= i < before + flying
        k = min(max(i - before, 0), flying - 1)
        vpc.apply_pose_event(pose(f"cam{cam}", t, lat=17.6 + k * 0.0001, rel=20.0 + k,
                                  armed=armed, mode="AUTO" if armed else "LOITER"))
        t += timedelta(seconds=1)


def test_the_last_flight_is_found_from_arm_to_disarm(db):
    s, _u, cams = db
    cam = cams["hall"].id
    mission(cam)                                                        # an earlier flight
    mission(cam, start=T0 + timedelta(minutes=10), flying=6)            # the last one
    start, end = rv.last_flight(s, cam, T0 + timedelta(minutes=20))
    assert start == T0 + timedelta(minutes=10, seconds=3)
    assert end == T0 + timedelta(minutes=10, seconds=9)                 # first pose after disarm
    assert rv.last_flight(s, cam, T0 + timedelta(days=2)) is None       # nothing in 24 h


def test_a_vehicle_still_flying_reports_up_to_now(db):
    s, _u, cams = db
    cam = cams["hall"].id
    mission(cam, after=0)
    start, end = rv.last_flight(s, cam, T0 + timedelta(minutes=1))
    assert (start, end) == (T0 + timedelta(seconds=3), T0 + timedelta(seconds=13))


def test_the_report_is_the_last_flight_with_its_findings(db):
    s, users, cams = db
    cam = cams["hall"].id
    mission(cam)
    detection(s, cam, T0 + timedelta(seconds=8))                        # during the flight
    detection(s, cam, T0 + timedelta(seconds=1), label="car")           # before take-off
    got = rv.mission_report(s, users["alice"], cam, None, None,
                            now=T0 + timedelta(minutes=5))
    assert got["flight"] is True and got["vehicle"] == "survey-drone"
    assert got["summary"]["poses"] == 12 and 105 < got["summary"]["distance_m"] < 115
    assert got["findings"]["labels"] == {"person": 1}
    assert got["findings"]["findings"][0]["where"]["rel_alt_m"] == 25.0


def test_the_html_report_is_self_contained_and_escaped(db, tmp_path, monkeypatch):
    import services.evidence_store as es
    s, users, cams = db
    cam = cams["hall"].id
    mission(cam)
    jpg = tmp_path / "e.jpg"
    jpg.write_bytes(b"\\xff\\xd8fakejpeg")
    monkeypatch.setattr(es, "resolve_evidence", lambda rel: jpg)
    detection(s, cam, T0 + timedelta(seconds=8), label="<script>x</script>",
              evidence_path="ab/e.jpg")
    admin = models.User(username="root", email="r@x", hashed_password="x",
                        role_id=users["alice"].role_id, is_superuser=True)
    s.add(admin)
    s.commit()
    resp = run(rv.vehicle_report(cam, start=T0, end=T0 + timedelta(seconds=20), format="html",
                                 db=s, user=admin))
    page = resp.body.decode()
    assert resp.headers["content-security-policy"].startswith("default-src 'none'")
    assert "<svg" in page and "<polyline" in page and "&lt;script&gt;" in page
    assert "<script>" not in page and "http" not in page.split("<body>")[1]
    assert "data:image/jpeg;base64," in page
    # Without recordings.view, no pictures.
    plain = run(rv.vehicle_report(cam, start=T0, end=T0 + timedelta(seconds=20),
                                  format="html", db=s, user=users["alice"])).body.decode()
    assert "data:image/jpeg" not in plain and "&lt;script&gt;" in plain


def test_an_rov_report_draws_depth_when_there_is_no_position(db):
    from services.mission_report import render_html
    s, users, cams = db
    cam = cams["hall"].id
    for i in range(10):
        vpc.apply_pose_event(pose(f"cam{cam}", T0 + timedelta(seconds=i), lat=None, lon=None,
                                  kind="underwater", depth_m=float(i), rel=-float(i)))
    report = rv.mission_report(s, users["alice"], cam, T0, T0 + timedelta(seconds=20))
    assert report["summary"]["max_depth_m"] == 9.0 and report["summary"]["distance_m"] == 0
    page = render_html(report)
    assert 'aria-label="Depth over time"' in page and "9.0 m deep" in page


def test_someone_elses_report_is_not_found(db):
    from fastapi import HTTPException
    s, users, cams = db
    mission(cams["lot"].id)
    with pytest.raises(HTTPException) as e:
        run(rv.vehicle_report(cams["lot"].id, start=None, end=None, format="json", db=s,
                              user=users["alice"]))
    assert e.value.status_code == 404


def test_the_scale_bar_is_a_round_quarter_of_the_drawing():
    from services.mission_report import nice_length
    assert [nice_length(x) for x in (0.4, 3, 7, 33, 130 / 4, 260, 999)] == [
        1.0, 2, 5, 20, 20, 200, 500]


def test_start_and_end_are_drawn_over_the_findings():
    from services.mission_report import track_svg
    track = [{"lat": 17.6, "lon": 78.12}, {"lat": 17.601, "lon": 78.12}]
    f = [{"label": "car", "where": {"lat": 17.6, "lon": 78.12}}]
    svg = track_svg(track, f)
    assert svg.index('class="n"') < svg.index('class="start"') < svg.index('class="end"')


# ── the app door ──────────────────────────────────────────────────────


def test_an_app_reads_the_track_and_findings_of_its_own_camera(db, monkeypatch):
    from fastapi import HTTPException

    from routers import app_platform as ap
    s, _users, cams = db
    mine, other = cams["hall"].id, cams["lot"].id
    monkeypatch.setattr(ap, "_app_roster", lambda _db, _p: {mine})
    for i in range(10):
        vpc.apply_pose_event(pose(f"cam{mine}", T0 + timedelta(seconds=i), lat=None,
                                  lon=None, kind="underwater", depth_m=float(i),
                                  rel=-float(i)))
    bottle = detection(s, mine, T0 + timedelta(seconds=4), label="bottle")
    bare = s.query(models.TimelineEvent).filter_by(id=bottle.id).one()
    bare.evidence_path = "2026/12/09/x.jpg"
    net = detection(s, mine, T0 + timedelta(seconds=7), label="net")
    s.commit()
    window = dict(start=T0 - timedelta(minutes=1), end=T0 + timedelta(minutes=1))

    track = run(ap.app_vehicle_track(mine, **window, limit=100, newest=False, principal=object(), db=s))
    assert (track["kind"], track["summary"]["poses"], track["summary"]["max_depth_m"]) == (
        "underwater", 10, 9.0)
    assert track["poses"][3]["depth_m"] == 3.0

    got = run(ap.app_vehicle_findings(mine, **window, label=None, newest=False, principal=object(), db=s))
    assert (got["count"], got["labels"]) == (2, {"bottle": 1, "net": 1})
    by_id = {f["event_id"]: f for f in got["findings"]}
    assert by_id[bottle.id]["where"]["depth_m"] == 4.0
    # A picture is read by event id; the operator's URL is not handed out.
    assert by_id[bottle.id]["has_evidence"] is True
    assert by_id[net.id]["has_evidence"] is False
    assert all("evidence" not in f for f in got["findings"])

    # A camera not selected for the app is not found, track or findings.
    for call in (ap.app_vehicle_track(other, **window, limit=100, newest=False, principal=object(), db=s),
                 ap.app_vehicle_findings(other, **window, label=None, newest=False, principal=object(),
                                         db=s)):
        with pytest.raises(HTTPException) as err:
            run(call)
        assert err.value.status_code == 404


def test_a_window_with_more_than_one_answer_holds_says_so(db, monkeypatch):
    """An app reads a long dive in parts. It can only do that if the
    answer says it was cut, and if it can ask for the newest part first."""
    from routers import app_platform as ap
    s, _users, cams = db
    cam = cams["hall"].id
    monkeypatch.setattr(ap, "_app_roster", lambda _db, _p: {cam})
    monkeypatch.setattr(rv, "MAX_FINDINGS", 3)
    fly(cam, n=10)
    ids = [detection(s, cam, T0 + timedelta(seconds=i), label="bottle").id for i in range(5)]
    window = dict(start=T0 - timedelta(minutes=1), end=T0 + timedelta(minutes=1),
                  principal=object(), db=s)

    def seconds(track):
        return [datetime.fromisoformat(p["t"]).second for p in track["poses"]]

    oldest = run(ap.app_vehicle_track(cam, limit=4, newest=False, **window))
    newest = run(ap.app_vehicle_track(cam, limit=4, newest=True, **window))
    whole = run(ap.app_vehicle_track(cam, limit=10, newest=True, **window))
    assert (seconds(oldest), oldest["truncated"]) == ([0, 1, 2, 3], True)
    assert (seconds(newest), newest["truncated"]) == ([6, 7, 8, 9], True)
    assert (len(whole["poses"]), whole["truncated"]) == (10, False)

    first = run(ap.app_vehicle_findings(cam, label=None, newest=False, **window))
    last = run(ap.app_vehicle_findings(cam, label=None, newest=True, **window))
    assert ([f["event_id"] for f in first["findings"]], first["truncated"]) == (ids[:3], True)
    assert ([f["event_id"] for f in last["findings"]], last["truncated"]) == (ids[2:], True)
    monkeypatch.setattr(rv, "MAX_FINDINGS", 5)
    assert run(ap.app_vehicle_findings(cam, label=None, newest=True,
                                       **window))["truncated"] is False
