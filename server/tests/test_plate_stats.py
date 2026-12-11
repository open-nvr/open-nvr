# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Vehicles-page aggregates: plate reads over a window, owner-scoped."""

from __future__ import annotations

import os
import secrets
import sys
import types as _types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HERE))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_pstats_test.db")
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

import models  # noqa: E402
from services.timeline_service import plate_stats  # noqa: E402
from services.camera_scope import visible_camera_ids  # noqa: E402

NOW = datetime(2026, 8, 29, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    models.Base.metadata.create_all(eng)
    SessionLocal = sessionmaker(bind=eng)
    s = SessionLocal()
    role = models.Role(name="admin"); s.add(role); s.commit()
    users = {}
    for name in ("alice", "bob"):
        u = models.User(username=name, email=f"{name}@x", hashed_password="x",
                        role_id=role.id)
        s.add(u); s.commit()
        users[name] = u
    cams = {}
    for name, owner in (("gate", "alice"), ("yard", "alice"), ("lot", "bob")):
        c = models.Camera(name=name, ip_address="10.0.0.9",
                          owner_id=users[owner].id)
        s.add(c); s.commit()
        # Adding a camera grants its creator view+manage, as in production.
        s.add(models.CameraPermission(user_id=users[owner].id, camera_id=c.id,
                                      can_view=True, can_manage=True))
        s.commit()
        cams[name] = c
    def visit(cam, plate, *, age_hours=1.0):
        s.add(models.TimelineEvent(
            camera_id=cams[cam].id, source="tier0", event_type="track",
            label="car", plate_text=plate,
            started_at=NOW - timedelta(hours=age_hours)))
        s.commit()
    visit("gate", "AAA111")
    visit("gate", "AAA111", age_hours=2)
    visit("yard", "BBB222", age_hours=5)
    visit("lot", "CCC333")                      # bob's camera
    visit("gate", "OLD999", age_hours=24 * 30)  # outside any window
    # A plateless visit must never count.
    s.add(models.TimelineEvent(camera_id=cams["gate"].id, source="tier0",
                               event_type="track", label="person",
                               started_at=NOW - timedelta(hours=1)))
    s.commit()
    yield s, users, cams
    s.close()


def test_counts_window_and_uniques(db):
    s, users, cams = db
    stats = plate_stats(s, days=7, scope=None, now=NOW)
    assert stats["total_reads"] == 4            # OLD999 + plateless excluded
    assert stats["unique_plates"] == 3
    per_cam = {e["camera_id"]: e["reads"] for e in stats["per_camera"]}
    assert per_cam == {cams["gate"].id: 2, cams["yard"].id: 1,
                       cams["lot"].id: 1}
    assert sum(d["reads"] for d in stats["per_day"]) == 4


def test_owner_scoping(db):
    s, users, cams = db
    stats = plate_stats(s, days=7, scope=visible_camera_ids(s, users["alice"]), now=NOW)
    assert stats["total_reads"] == 3            # bob's lot excluded
    assert all(e["camera_id"] != cams["lot"].id for e in stats["per_camera"])


def test_window_days(db):
    s, users, _ = db
    wide = plate_stats(s, days=90, scope=None, now=NOW)
    assert wide["total_reads"] == 5             # OLD999 now inside


# ── plate_summary (the per-plate history drill-down) ────────────────


def test_plate_summary_all_time_counts_and_range(db):
    from services.timeline_service import plate_summary

    s, users, cams = db
    got = plate_summary(s, plate="aaa 111", scope=visible_camera_ids(s, users["alice"]))
    assert got["plate"] == "AAA111"
    assert got["total_reads"] == 2
    assert got["per_camera"] == [{"camera_id": cams["gate"].id, "reads": 2}]
    # first/last seen span the two visits (2h ago .. 1h ago)
    assert got["first_seen"] < got["last_seen"]
    # ALL-time: the 30-day-old read of another plate is still visible
    old = plate_summary(s, plate="OLD999", scope=visible_camera_ids(s, users["alice"]))
    assert old["total_reads"] == 1


def test_plate_summary_owner_scoped_and_unknown_plate(db):
    from services.timeline_service import plate_summary

    s, users, _cams = db
    # bob's camera read is invisible to alice…
    assert plate_summary(s, plate="CCC333",
                         scope=visible_camera_ids(s, users["alice"]))["total_reads"] == 0
    # …and visible fleet-wide (scope=None = superuser)
    assert plate_summary(s, plate="CCC333", scope=None)["total_reads"] == 1
    # A plate never seen: zeroes, not an error.
    none = plate_summary(s, plate="ZZ00XX", scope=None)
    assert none == {"plate": "ZZ00XX", "total_reads": 0,
                    "first_seen": None, "last_seen": None, "per_camera": []}


# ── plate_sessions + gate_occupancy (gate in / gate out) ────────────


def test_plate_sessions_pairs_in_and_out(db):
    from services.timeline_service import plate_sessions

    s, users, cams = db
    # Existing fixture: AAA111 read on gate 2h ago and 1h ago (both IN).
    # Add an OUT read on yard 30 min ago → the 1h-ago entry closes.
    s.add(models.TimelineEvent(
        camera_id=cams["yard"].id, source="tier0", event_type="track",
        label="car", plate_text="AAA111",
        started_at=NOW - timedelta(minutes=30)))
    s.commit()
    got = plate_sessions(
        s, plate="AAA111",
        in_cameras=[cams["gate"].id], out_cameras=[cams["yard"].id],
        scope=visible_camera_ids(s, users["alice"]))
    assert got["inside_now"] is False
    assert len(got["sessions"]) == 2  # newest first
    closed = got["sessions"][0]
    assert closed["entry_camera_id"] == cams["gate"].id
    assert closed["exit_camera_id"] == cams["yard"].id
    assert closed["duration_seconds"] == 30 * 60
    # The older entry (2h ago) had no exit before the next entry →
    # closed with a missed exit.
    missed = got["sessions"][1]
    assert missed["exited_at"] is None


def test_plate_sessions_open_session_means_inside(db):
    from services.timeline_service import plate_sessions

    s, users, cams = db
    got = plate_sessions(
        s, plate="AAA111",
        in_cameras=[cams["gate"].id], out_cameras=[cams["yard"].id],
        scope=visible_camera_ids(s, users["alice"]))
    # No OUT reads in the base fixture: latest entry is still open.
    assert got["inside_now"] is True
    assert got["sessions"][0]["exited_at"] is None


def test_gate_occupancy_counts_last_direction(db):
    from services.timeline_service import gate_occupancy

    s, users, cams = db
    # AAA111 last gate read = IN (1h ago) → inside. Add BBB222: IN 3h
    # ago then OUT 1h ago → not inside.
    s.add(models.TimelineEvent(
        camera_id=cams["gate"].id, source="tier0", event_type="track",
        label="car", plate_text="BBB222",
        started_at=NOW - timedelta(hours=3)))
    s.add(models.TimelineEvent(
        camera_id=cams["yard"].id, source="tier0", event_type="track",
        label="car", plate_text="BBB222",
        started_at=NOW - timedelta(hours=1)))
    s.commit()
    got = gate_occupancy(
        s, in_cameras=[cams["gate"].id], out_cameras=[cams["yard"].id],
        hours=24, scope=visible_camera_ids(s, users["alice"]), now=NOW)
    assert got["inside"] == 1
    assert got["plates"] == ["AAA111"]
    # `entries` carries WHEN, which the count and the plate list cannot.
    # Without it an overstay check has to keep its own ledger of
    # arrivals to subtract from — which is what license-plate-recognition
    # did, in memory, losing every open visit on restart.
    entry = got["entries"][0]
    assert len(got["entries"]) == 1
    assert entry["plate"] == "AAA111"
    assert entry["camera_id"] == cams["gate"].id
    # Emitted exactly as stored, like every other timestamp on these
    # routes — which on SQLite means NAIVE. Normalising here would make
    # this one field disagree with `plate_sessions` next to it; the
    # caller does it, and license-plate-recognition's parser assumes UTC
    # for a naive value rather than raising halfway through a sweep.
    assert entry["entered_at"].startswith(
        (NOW - timedelta(hours=1)).replace(tzinfo=None).isoformat())


def test_gate_occupancy_needs_both_directions(db):
    from services.timeline_service import gate_occupancy

    s, users, cams = db
    got = gate_occupancy(s, in_cameras=[cams["gate"].id], out_cameras=[],
                         scope=visible_camera_ids(s, users["alice"]))
    assert got == {"inside": 0, "plates": []}, (
        "the no-gates early return must keep its shape; a caller reading "
        "entries on it should get a KeyError it can see, not an empty "
        "list that reads as 'nobody is inside'")


# ── vehicle_report (the printable monthly report) ───────────────────


def test_vehicle_report_month_window_and_rollups(db):
    from services.timeline_service import vehicle_report

    s, users, cams = db
    # Fixture reads are around NOW (2026-08-29): AAA111 ×2 on gate,
    # BBB222 on yard, CCC333 on bob's lot, OLD999 ~30 days back
    # (2026-07-30 — the PREVIOUS month), plus a plateless row.
    got = vehicle_report(s, year=2026, month=8, scope=None)
    assert got["total_reads"] == 4          # OLD999 + plateless excluded
    assert got["unique_plates"] == 3
    plates = {p["plate"]: p for p in got["per_plate"]}
    assert plates["AAA111"]["reads"] == 2
    assert plates["AAA111"]["per_camera"] == [
        {"camera_id": cams["gate"].id, "reads": 2}]
    assert plates["AAA111"]["first_seen"] < plates["AAA111"]["last_seen"]
    assert sum(d["reads"] for d in got["per_day"]) == 4
    # July catches the old read.
    july = vehicle_report(s, year=2026, month=7, scope=None)
    assert {p["plate"] for p in july["per_plate"]} == {"OLD999"}


def test_vehicle_report_owner_scoped(db):
    from services.timeline_service import vehicle_report

    s, users, _cams = db
    got = vehicle_report(s, year=2026, month=8, scope=visible_camera_ids(s, users["alice"]))
    assert {p["plate"] for p in got["per_plate"]} == {"AAA111", "BBB222"}
    assert got["total_reads"] == 3


# ── the aggregations date a read by observed_at (#451) ─────────────
#
# The fixture above sets only started_at, so every test before this
# point already pins the fallback for rows written before the column
# existed. These pin the other half: when a read knows when it was
# SEEN, that is the time the aggregations use.


def _read(s, cams, cam, plate, *, started, observed=None):
    s.add(models.TimelineEvent(
        camera_id=cams[cam].id, source="tier0", event_type="track",
        label="car", plate_text=plate,
        started_at=started, observed_at=observed))
    s.commit()


def test_dwell_time_is_measured_between_reads_not_visit_starts(db):
    """The headline case. Both visits began well before their plates
    were read, and by different amounts — a duration built from
    started_at would silently include the difference between two OCR
    lags, and that difference is largest when a gate is busiest."""
    from services.timeline_service import plate_sessions

    s, users, cams = db
    # In: visit opened at 10:00, plate read at 10:05 (5 min of track).
    _read(s, cams, "gate", "DWELL1",
          started=NOW - timedelta(hours=2),
          observed=NOW - timedelta(hours=2) + timedelta(minutes=5))
    # Out: visit opened at 11:00, plate read at 11:01 (1 min of track).
    _read(s, cams, "yard", "DWELL1",
          started=NOW - timedelta(hours=1),
          observed=NOW - timedelta(hours=1) + timedelta(minutes=1))
    got = plate_sessions(
        s, plate="DWELL1",
        in_cameras=[cams["gate"].id], out_cameras=[cams["yard"].id],
        scope=visible_camera_ids(s, users["alice"]))
    closed = got["sessions"][0]
    # Read to read: 10:05 -> 11:01 = 56 minutes. Visit start to visit
    # start would have said 60 — four minutes of our own OCR lag,
    # reported to the operator as time the vehicle was on site.
    assert closed["duration_seconds"] == 56 * 60
    assert closed["entered_at"].startswith("2026-08-29T10:05")
    assert closed["exited_at"].startswith("2026-08-29T11:01")


def test_first_and_last_seen_use_the_read_time(db):
    from services.timeline_service import plate_summary

    s, users, cams = db
    _read(s, cams, "gate", "SEEN01",
          started=NOW - timedelta(hours=3),
          observed=NOW - timedelta(hours=3) + timedelta(minutes=7))
    got = plate_summary(s, plate="SEEN01",
                        scope=visible_camera_ids(s, users["alice"]))
    assert got["total_reads"] == 1
    assert got["first_seen"].startswith("2026-08-29T09:07")
    assert got["last_seen"].startswith("2026-08-29T09:07")


def test_a_row_with_no_read_time_still_falls_back(db):
    """Mixed estates are the normal case during a rollout: rows written
    before the column sit beside rows written after it."""
    from services.timeline_service import plate_summary

    s, users, cams = db
    _read(s, cams, "gate", "MIX001", started=NOW - timedelta(hours=4))
    _read(s, cams, "gate", "MIX001",
          started=NOW - timedelta(hours=1),
          observed=NOW - timedelta(minutes=50))
    got = plate_summary(s, plate="MIX001",
                        scope=visible_camera_ids(s, users["alice"]))
    assert got["total_reads"] == 2
    assert got["first_seen"].startswith("2026-08-29T08:00")   # fallback
    assert got["last_seen"].startswith("2026-08-29T11:10")    # observed


def test_the_window_and_day_series_bucket_by_the_read_time(db):
    """Also the type check: coalesce() must hand back a real datetime,
    not a string — the day bucketing calls .date() on it."""
    s, users, cams = db
    # Visit opened just OUTSIDE the 24h window; the plate was read just
    # inside it. The read is what happened in the window.
    scope = visible_camera_ids(s, users["alice"])
    before = plate_stats(s, days=1, scope=scope, now=NOW)["total_reads"]
    _read(s, cams, "gate", "EDGE01",
          started=NOW - timedelta(hours=25),
          observed=NOW - timedelta(hours=23))
    got = plate_stats(s, days=1, scope=scope, now=NOW)
    # The visit start is 25h old, so a started_at window would have
    # dropped this read entirely.
    assert got["total_reads"] == before + 1
    # NOW is the 29th at noon, so 23h earlier is the 28th — and EDGE01
    # is the only read that far back. The bucket proves it was dated by
    # the read rather than by the visit start (which is the 28th too,
    # but an hour earlier and outside the window altogether).
    by_day = {d["day"]: d["reads"] for d in got["per_day"]}
    assert by_day.get("2026-08-28") == 1


def test_the_monthly_report_dates_reads_by_when_they_happened(db):
    """A read at 00:20 on the 1st, from a visit that opened at 23:50 on
    the last day of the previous month, belongs to the new month."""
    from services.timeline_service import vehicle_report

    s, users, cams = db
    _read(s, cams, "gate", "MONTH1",
          started=datetime(2026, 7, 31, 23, 50, tzinfo=timezone.utc),
          observed=datetime(2026, 8, 1, 0, 20, tzinfo=timezone.utc))
    got = vehicle_report(s, year=2026, month=8,
                         scope=visible_camera_ids(s, users["alice"]))
    plates = {p["plate"] for p in got["per_plate"]}
    assert "MONTH1" in plates
    row = next(p for p in got["per_plate"] if p["plate"] == "MONTH1")
    assert row["first_seen"].startswith("2026-08-01T00:20")
    assert "2026-08-01" in {d["day"] for d in got["per_day"]}


def test_the_read_time_window_still_seeks_the_index(db):
    """SEEN_AT is coalesce(observed_at, started_at), and an expression
    cannot use the plain (camera_id, started_at) index: the planner
    matched camera_id and then tested the range against every row the
    camera ever recorded — and this table holds every track, people
    included. ix_events_cam_seen exists to restore the seek, so pin it.
    """
    from sqlalchemy import text as sa_text

    from models import TimelineEvent
    from services.timeline_service import SEEN_AT

    s, users, cams = db
    q = (
        s.query(TimelineEvent)
        .filter(TimelineEvent.plate_text.isnot(None))
        .filter(TimelineEvent.camera_id.in_([cams["gate"].id]))
        .filter(SEEN_AT >= NOW - timedelta(days=1))
    )
    sql = str(q.statement.compile(
        s.get_bind(), compile_kwargs={"literal_binds": True}))
    plan = " ".join(
        str(r[-1]) for r in s.execute(sa_text("EXPLAIN QUERY PLAN " + sql))
    )
    assert "ix_events_cam_seen" in plan, plan
    # Not merely "the index was opened": the range must be part of the
    # seek. Without it the plan says (camera_id=?) alone and the window
    # degrades to a filter over that camera's whole history.
    assert "camera_id=? AND" in plan, plan
