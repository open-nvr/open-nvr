# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Disk rotation (retention_service): the automatic floor, the proportional
margin, photos never deleted for space, the unreachable-floor verdict and
the rotation event the dashboard reads."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tests.test_system_monitoring import db  # noqa: F401 - shared in-memory DB fixture


def _svc():
    from services import retention_service as rs
    return rs


def test_the_floor_is_automatic_unless_set_and_zero_is_off(tmp_path, monkeypatch):
    rs = _svc()
    S = rs.RetentionService
    monkeypatch.setattr(S, "_get_disk_total_gb", staticmethod(lambda _p: 55.0))
    assert S.effective_min_free_gb({}, tmp_path) == 5.0, "small shared disk (a 55 GB board): 5 GB"
    monkeypatch.setattr(S, "_get_disk_total_gb", staticmethod(lambda _p: 256.0))
    assert S.effective_min_free_gb({}, tmp_path) == 12.8, "5 % of 256 GB"
    monkeypatch.setattr(S, "_get_disk_total_gb", staticmethod(lambda _p: 4000.0))
    assert S.effective_min_free_gb({"min_free_space_gb": None}, tmp_path) == 20.0, "capped: 4 TB does not need 200 GB spare"
    assert S.effective_min_free_gb({"min_free_space_gb": 10}, tmp_path) == 10.0, "the operator's value wins"
    assert S.effective_min_free_gb({"min_free_space_gb": 0}, tmp_path) is None, "0 = off"
    monkeypatch.setattr(S, "_get_disk_total_gb", staticmethod(lambda _p: None))
    assert S.effective_min_free_gb({}, tmp_path) == 5.0, "no disk reading: the fixed default"


def test_the_margin_is_a_quarter_of_the_floor_at_least_half_a_gb():
    S = _svc().RetentionService
    assert S.hysteresis_gb(2.0) == 0.5
    assert S.hysteresis_gb(1.0) == 0.5
    assert S.hysteresis_gb(10.0) == 2.5
    assert S.hysteresis_gb(80.0) == 20.0


def test_rotation_stops_at_floor_plus_margin_not_five_gb_above(db, tmp_path, monkeypatch):  # noqa: F811
    """Floor 2 GB: the purge stops once 2.5 GB are free, so one pass takes an
    hour of footage, not the whole archive."""
    from models import Recording
    rs = _svc(); S = rs.RetentionService
    now = datetime.now(UTC)
    files = []
    for i in range(20):
        f = tmp_path / "cam-1" / f"{i}.mp4"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * 10)
        files.append(f)
        db.add(Recording(filename=f.name, file_path=f"cam-1/{i}.mp4",
                         file_size=0.1 * 1024 ** 3,
                         start_time=now - timedelta(minutes=20 - i), camera_id=1))
    db.commit()
    # each deleted file "frees" 0.1 GB from a start of 1.9 GB
    def fake_free(_p):
        return 1.9 + 0.1 * sum(1 for f in files if not f.exists())
    monkeypatch.setattr(S, "_get_disk_free_space_gb", staticmethod(fake_free))
    monkeypatch.setattr(S, "_set_purge_exhausted", staticmethod(lambda *a, **k: None))
    stats = S._cleanup_by_space(db, tmp_path, min_free_space_gb=2.0, protect_flagged=True)
    assert stats["deleted_files"] == 6, "1.9 → 2.5 GB is six files, not sixty"
    assert db.query(Recording).count() == 14
    assert "exhausted" not in stats


def _age_file(path: Path, seconds_ago: float) -> None:
    """Set mtime into the past, past the purge's recent-clip safety window."""
    stamp = datetime.now(UTC).timestamp() - seconds_ago
    os.utime(path, (stamp, stamp))


def test_photos_are_never_deleted_for_space(db, tmp_path, monkeypatch):  # noqa: F811
    S = _svc().RetentionService
    ev = tmp_path / ".evidence" / "ab" / "abcdef.jpg"
    ev.parent.mkdir(parents=True)
    ev.write_bytes(b"\xff\xd8" + b"x" * 100)
    orphan = tmp_path / "cam-1" / "2026-08-17" / "10" / "00-00-000000.mp4"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"x" * 1024)
    _age_file(orphan, 3600)  # an old orphan, not one still being written
    monkeypatch.setattr(S, "_get_disk_free_space_gb", staticmethod(lambda _p: 1.0))   # never clears
    monkeypatch.setattr(S, "_set_purge_exhausted", staticmethod(lambda *a, **k: None))
    stats = S._cleanup_by_space(db, tmp_path, min_free_space_gb=2.0, protect_flagged=True)
    assert not orphan.exists(), "a filesystem-orphan clip is still fair game"
    assert ev.exists(), "the event's photo is not"
    assert stats["exhausted"] is True


def test_an_unreachable_floor_is_named_as_such(db, tmp_path, monkeypatch):  # noqa: F811
    """8 GB free, no recordings, floor 10: no rotation can help; the verdict
    says the space is taken by other data."""
    S = _svc().RetentionService
    monkeypatch.setattr(S, "_get_disk_free_space_gb", staticmethod(lambda _p: 8.0))
    seen = {}
    monkeypatch.setattr(S, "_set_purge_exhausted",
                        staticmethod(lambda active, free, target, description=None: seen.update(d=description)))
    stats = S._cleanup_by_space(db, tmp_path, min_free_space_gb=10.0, protect_flagged=True)
    assert stats["exhausted"] is True and stats["unreachable"] is True
    assert "taken by other data" in seen["d"] and "8.0 GB free" in seen["d"]


def test_rotation_state_reports_the_effective_retention(db, tmp_path, monkeypatch):  # noqa: F811
    from models import Recording
    S = _svc().RetentionService
    now = datetime.now(UTC)
    db.add(Recording(filename="a.mp4", file_path="cam-1/a.mp4", file_size=1024 ** 3,
                     start_time=now - timedelta(hours=9), camera_id=1))
    db.add(Recording(filename="b.mp4", file_path="cam-1/b.mp4", file_size=1024 ** 3,
                     start_time=now - timedelta(hours=1), camera_id=1))
    db.commit()
    monkeypatch.setattr(S, "_get_disk_free_space_gb", staticmethod(lambda _p: 2.1))
    st = S.rotation_state(db, tmp_path, 2.0)
    assert st["effective_retention_hours"] == 9.0 and st["recordings_gb"] == 2.0
    assert st["unreachable"] is False and st["min_free_gb"] == 2.0


def test_check_disk_pressure_raises_and_clears_the_rotation_event(db, tmp_path, monkeypatch):  # noqa: F811
    rs = _svc(); S = rs.RetentionService
    monkeypatch.setattr("services.retention_service.get_effective_recordings_base_path", lambda _db: str(tmp_path))
    monkeypatch.setattr(S, "_get_retention_settings", staticmethod(lambda _db: {"protect_flagged": True}))
    monkeypatch.setattr(S, "_get_disk_total_gb", staticmethod(lambda _p: 55.0))
    events = []
    import services.system_events as se
    monkeypatch.setattr(se, "record_system_event_edge", lambda **kw: events.append(kw))
    monkeypatch.setattr(S, "_set_purge_exhausted", staticmethod(lambda *a, **k: None))
    from models import Recording
    files = []
    for name, hours in (("a", 5), ("b", 1)):
        f = tmp_path / "cam-1" / f"{name}.mp4"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * 10)
        files.append(f)
        db.add(Recording(filename=f.name, file_path=f"cam-1/{name}.mp4", file_size=3 * 1024 ** 3,
                         start_time=datetime.now(UTC) - timedelta(hours=hours), camera_id=1))
    db.commit()
    # below the automatic 5 GB floor (55 GB disk) with recordings worth
    # rotating: the oldest goes, the target (floor + 1.25 GB margin) clears,
    # and rotation is raised with the retention the surviving footage gives
    monkeypatch.setattr(S, "_get_disk_free_space_gb",
                        staticmethod(lambda _p: 4.0 if all(f.exists() for f in files) else 6.5))
    stats = S.check_disk_pressure(db)
    assert stats["deleted_files"] == 1 and not files[0].exists() and files[1].exists()
    assert stats is not None
    rot = [e for e in events if e["event_type"] == rs.ROTATION_EVENT]
    assert rot and rot[-1]["active"] is True and "rotating" in rot[-1]["description"]
    # back above floor + margin: cleared
    monkeypatch.setattr(S, "_get_disk_free_space_gb", staticmethod(lambda _p: 6.5))
    assert S.check_disk_pressure(db) is None
    rot = [e for e in events if e["event_type"] == rs.ROTATION_EVENT]
    assert rot[-1]["active"] is False


def test_purge_deletes_indexed_file_but_keeps_current_unindexed_segment(db, tmp_path, monkeypatch):  # noqa: F811
    """#1280: the segment MediaMTX is still writing has no DB row yet; the
    purge must delete the indexed clip and leave the current unindexed one."""
    from models import Recording
    from services.recording_paths import get_recording_tz

    S = _svc().RetentionService
    now = datetime.now(UTC)
    indexed = tmp_path / "cam-1" / "2026-01-01" / "00" / "00-00-000000.mp4"
    indexed.parent.mkdir(parents=True)
    indexed.write_bytes(b"x" * 1024)
    local = now.astimezone(get_recording_tz())
    current_dir = tmp_path / "cam-1" / local.strftime("%Y-%m-%d") / local.strftime("%H")
    current_dir.mkdir(parents=True, exist_ok=True)
    in_progress = current_dir / "59-00-000000.mp4"
    in_progress.write_bytes(b"x" * 1024)
    db.add(Recording(
        filename=indexed.name,
        file_path=str(indexed.relative_to(tmp_path)),
        file_size=1024 ** 3,
        start_time=now - timedelta(hours=2),
        camera_id=1,
    ))
    db.commit()
    monkeypatch.setattr(
        S, "_get_disk_free_space_gb",
        staticmethod(lambda _p: 3.0 if not indexed.exists() else 1.9),
    )
    monkeypatch.setattr(S, "_set_purge_exhausted", staticmethod(lambda *a, **k: None))

    stats = S._cleanup_by_space(db, tmp_path, min_free_space_gb=2.0, protect_flagged=True)
    assert not indexed.exists(), "the indexed recording rotates normally"
    assert db.query(Recording).count() == 0
    assert in_progress.exists(), "the current unindexed segment is still being written"
    assert stats.get("exhausted") is not True


def test_unindexed_purge_never_touches_newest_file_in_current_hour_dir(db, tmp_path, monkeypatch):  # noqa: F811
    S = _svc().RetentionService
    from services.recording_paths import get_recording_tz

    now = datetime.now(UTC)
    local = now.astimezone(get_recording_tz())
    hour_dir = tmp_path / "cam-1" / local.strftime("%Y-%m-%d") / local.strftime("%H")
    hour_dir.mkdir(parents=True)
    older = hour_dir / "01-00-000000.mp4"
    newest = hour_dir / "02-00-000000.mp4"
    older.write_bytes(b"x" * 1024)
    newest.write_bytes(b"x" * 1024)
    _age_file(older, 1200)
    _age_file(newest, 600)  # old enough to pass the safety window, still newest
    monkeypatch.setattr(S, "_get_disk_free_space_gb", staticmethod(lambda _p: 1.0))

    stats = {"deleted_files": 0, "deleted_records": 0, "freed_space_mb": 0}
    S._purge_unindexed_by_space(db, tmp_path, target_gb=10.0, purge_orphaned=False, stats=stats)
    assert newest.exists(), "the newest file in the current hour dir is protected"
    assert not older.exists(), "older unindexed clips remain eligible"
    assert stats["deleted_files"] == 1


def test_unreachable_floor_keeps_minimum_recent_footage(db, tmp_path, monkeypatch):  # noqa: F811
    """#1280: an unreachable floor no longer wipes the archive every pass; it
    keeps the configured minimum of recent footage and the alert is
    edge-triggered (a second pass deletes nothing)."""
    from sqlalchemy.orm import sessionmaker

    import services.system_events as se
    from models import Recording, SystemEvent

    S = _svc().RetentionService
    now = datetime.now(UTC)
    old_files, recent_files = [], []
    for group, count, age, base in (
        (old_files, 3, timedelta(hours=3), 0),
        (recent_files, 2, timedelta(minutes=5), 10),
    ):
        for i in range(count):
            f = tmp_path / "cam-1" / "2026-01-01" / f"{base + i:02d}" / "00-00-000000.mp4"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"x" * 10)
            group.append(f)
            db.add(Recording(
                filename=f.name,
                file_path=str(f.relative_to(tmp_path)),
                file_size=10,
                start_time=now - age + timedelta(seconds=i),
                camera_id=1,
            ))
    db.commit()
    event_session = sessionmaker(bind=db.get_bind())
    monkeypatch.setattr(se, "SessionLocal", event_session)
    monkeypatch.setattr(S, "_get_disk_free_space_gb", staticmethod(lambda _p: 1.0))  # unreachable

    stats = S._cleanup_by_space(
        db, tmp_path, min_free_space_gb=10.0, protect_flagged=True,
        min_retained_minutes=30,
    )
    assert stats["exhausted"] is True and stats["unreachable"] is True
    for f in old_files:
        assert not f.exists()
    for f in recent_files:
        assert f.exists(), "recent footage is kept when the floor is unreachable"
    assert db.query(Recording).count() == len(recent_files)

    # A second pass over the same state deletes nothing and the edge-triggered
    # condition is still reported once.
    stats2 = S._cleanup_by_space(
        db, tmp_path, min_free_space_gb=10.0, protect_flagged=True,
        min_retained_minutes=30,
    )
    assert stats2["deleted_files"] == 0 and stats2["deleted_records"] == 0
    for f in recent_files:
        assert f.exists()
    active = (
        db.query(SystemEvent)
        .filter(SystemEvent.event_type == "disk_purge_exhausted",
                SystemEvent.event_state == "active")
        .count()
    )
    assert active == 1, "disk_purge_exhausted is raised once, not every pass"


def test_a_reachable_floor_with_an_unreachable_target_keeps_recent_footage(db, tmp_path, monkeypatch):  # noqa: F811
    """4.0 GB free and 1.1 GB of recordings, floor 5 GB, target 6.25 GB: the
    floor could be reached, the target the purge deletes towards could not.
    Without the minimum the purge takes every recording and still fails."""
    from models import Recording

    S = _svc().RetentionService
    now = datetime.now(UTC)
    files = []
    for i, age in enumerate([180, 170, 160, 150, 140, 130, 120, 110, 20, 10, 5]):
        f = tmp_path / "cam-1" / f"{i}.mp4"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * 10)
        files.append(f)
        db.add(Recording(filename=f.name, file_path=f"cam-1/{i}.mp4", file_size=0.1 * 1024 ** 3,
                         start_time=now - timedelta(minutes=age), camera_id=1))
    db.commit()
    monkeypatch.setattr(S, "_set_purge_exhausted", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(S, "_get_disk_free_space_gb",
                        staticmethod(lambda _p: 4.0 + 0.1 * sum(not f.exists() for f in files)))

    stats = S._cleanup_by_space(db, tmp_path, min_free_space_gb=5.0, protect_flagged=True,
                                min_retained_minutes=30)
    assert stats["deleted_records"] == 8 and stats["exhausted"] is True
    assert stats["unreachable"] is False, "the FLOOR was reachable; the name keeps its meaning"
    assert [f.exists() for f in files] == [False] * 8 + [True] * 3


def test_the_kept_minimum_is_a_rolling_window(db, tmp_path, monkeypatch):  # noqa: F811
    """While the target stays out of reach each pass deletes what has aged
    past the kept minutes: the site holds about that much footage."""
    from models import Recording

    S = _svc().RetentionService
    now = datetime.now(UTC)
    for name, age in (("a.mp4", 29), ("b.mp4", 5)):
        f = tmp_path / "cam-1" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * 10)
        db.add(Recording(filename=name, file_path=f"cam-1/{name}", file_size=10,
                         start_time=now - timedelta(minutes=age), camera_id=1))
    db.commit()
    monkeypatch.setattr(S, "_set_purge_exhausted", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(S, "_get_disk_free_space_gb", staticmethod(lambda _p: 1.0))
    kw = {"min_free_space_gb": 10.0, "protect_flagged": True, "min_retained_minutes": 30}

    assert S._cleanup_by_space(db, tmp_path, **kw)["deleted_records"] == 0
    for r in db.query(Recording).all():           # five minutes pass
        r.start_time = r.start_time - timedelta(minutes=5)
    db.commit()
    assert S._cleanup_by_space(db, tmp_path, **kw)["deleted_records"] == 1
    assert [r.filename for r in db.query(Recording).all()] == ["b.mp4"]


def test_protected_rows_at_the_old_end_do_not_end_the_purge(db, tmp_path, monkeypatch):  # noqa: F811
    """With a size kept per camera, a camera whose kept footage is all old
    fills the first batch with protected rows. The purge must go on to the
    other cameras' deletable rows behind them."""
    from models import Recording

    S = _svc().RetentionService
    monkeypatch.setattr(S, "DELETE_BATCH_SIZE", 3)
    now = datetime.now(UTC)

    def add(cam, name, age_min):
        f = tmp_path / f"cam-{cam}" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * 10)
        db.add(Recording(filename=name, file_path=f"cam-{cam}/{name}", file_size=0.1 * 1024 ** 3,
                         start_time=now - timedelta(minutes=age_min), camera_id=cam))
        return f

    idle = [add(1, f"{i}.mp4", 600 - i) for i in range(3)]        # 0.3 GB, all kept
    busy = [add(2, f"{i}.mp4", 300 - i) for i in range(6)]        # 0.6 GB, newest 0.3 kept
    db.commit()
    monkeypatch.setattr(S, "_set_purge_exhausted", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(S, "_get_disk_free_space_gb", staticmethod(lambda _p: 1.0))

    stats = S._cleanup_by_space(db, tmp_path, min_free_space_gb=10.0, protect_flagged=True,
                                min_retained_minutes=0, min_retained_gb_per_camera=0.25)
    assert all(f.exists() for f in idle)
    assert [f.exists() for f in busy] == [False] * 3 + [True] * 3
    assert stats["deleted_records"] == 3


# ── The operator's view of a disk full of other data (#1280, item 4) ──


def _full_of_other_data(db, tmp_path, monkeypatch, *, free_gb=4.4, used_gb=50.0):  # noqa: F811
    """A 55 GB disk as in #1280: 4.4 GB free, a little video, a pile of
    event photos, the rest someone else's."""
    import shutil as _shutil
    from collections import namedtuple

    from models import Recording
    rs = _svc(); S = rs.RetentionService
    rs.reset_purge_activity()
    now = datetime.now(UTC)
    f = tmp_path / "cam-1" / "a.mp4"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x" * 10)
    db.add(Recording(filename="a.mp4", file_path="cam-1/a.mp4", file_size=0.2 * 1024 ** 3,
                     start_time=now - timedelta(minutes=5), camera_id=1))
    db.commit()
    photos = tmp_path / ".evidence" / "ab"
    photos.mkdir(parents=True)
    (photos / "1.jpg").write_bytes(b"x" * 1000)
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(_shutil, "disk_usage",
                        lambda _p: usage(55 * 1024 ** 3, int(used_gb * 1024 ** 3), int(free_gb * 1024 ** 3)))
    # the photos are 13.8 GB on that site; a test cannot write that
    monkeypatch.setattr(rs, "_tree_gb", lambda root: 13.8 if root.name == ".evidence" else 0.0)
    return rs, S


def test_a_disk_full_of_other_data_says_how_little_is_kept_and_what_takes_the_space(db, tmp_path, monkeypatch):  # noqa: F811
    _rs, S = _full_of_other_data(db, tmp_path, monkeypatch)
    st = S.rotation_state(db, tmp_path, 5.0, {"min_retained_minutes": 30}, measure=True)
    assert st["unreachable"] is True and st["target_unreachable"] is True
    assert st["kept_minutes"] == 30
    assert st["consumers"] == {"recordings_gb": 0.2, "evidence_gb": 13.8,
                               "quarantine_gb": 0.0, "other_gb": 36.0}
    text = S.rotation_description(st)
    assert "only about the last 30 minutes of recordings are kept per camera" in text
    assert "other data 36 GB, event photos 13.8 GB, recordings 0.2 GB" in text
    assert "Free space on the volume" in text
    assert len(text) <= 300, "a system event description is cut at 300 characters"


def test_the_volume_is_measured_by_the_purge_only_and_at_most_once_an_hour(db, tmp_path, monkeypatch):  # noqa: F811
    rs, S = _full_of_other_data(db, tmp_path, monkeypatch)
    walks = []
    monkeypatch.setattr(rs, "_tree_gb", lambda root: walks.append(root.name) or 1.0)
    # a request (measure off) before any purge: no figures, no walk
    assert S.rotation_state(db, tmp_path, 5.0)["consumers"] is None and walks == []
    S.rotation_state(db, tmp_path, 5.0, measure=True)
    assert len(walks) == 2                              # photos and quarantine, once
    S.rotation_state(db, tmp_path, 5.0, measure=True)
    assert S.rotation_state(db, tmp_path, 5.0)["consumers"]["evidence_gb"] == 1.0
    assert len(walks) == 2, "inside the hour the held figures are used"


def test_ordinary_rotation_keeps_its_sentence_and_measures_nothing(db, tmp_path, monkeypatch):  # noqa: F811
    _rs, S = _full_of_other_data(db, tmp_path, monkeypatch, free_gb=4.9, used_gb=50.0)
    from models import Recording
    db.query(Recording).update({Recording.file_size: 30 * 1024 ** 3})
    db.commit()
    st = S.rotation_state(db, tmp_path, 5.0, measure=True)
    assert st["target_unreachable"] is False and st["kept_minutes"] is None and st["consumers"] is None
    assert S.rotation_description(st).startswith("Disk full: rotating recordings to keep 5 GB free")


def test_a_pass_with_nothing_to_delete_is_said_once(db, tmp_path, monkeypatch):  # noqa: F811
    """The site of #1280 logged three warnings and raised an alert every
    five minutes. The first such pass says it; the following ones are marked
    idle (no alert) and logged at debug, until a pass deletes again."""
    import logging

    from sqlalchemy.orm import sessionmaker

    import services.system_events as se

    rs, S = _full_of_other_data(db, tmp_path, monkeypatch)
    monkeypatch.setattr(se, "SessionLocal", sessionmaker(bind=db.get_bind()))
    monkeypatch.setattr(rs, "get_effective_recordings_base_path", lambda _db: str(tmp_path))
    monkeypatch.setattr(S, "_get_retention_settings",
                        staticmethod(lambda _db: {"min_free_space_gb": 5, "protect_flagged": True,
                                                  "min_retained_minutes": 30}))

    seen: list[int] = []

    class Log:
        def log(self, level, _msg, *a, **k):
            seen.append(level)

        def debug(self, *a, **k): self.log(logging.DEBUG, "")
        def info(self, *a, **k): self.log(logging.INFO, "")
        def warning(self, *a, **k): self.log(logging.WARNING, "")
        def error(self, *a, **k): self.log(logging.ERROR, "")

    monkeypatch.setattr(rs, "recording_logger", Log())

    def warnings_of_a_pass():
        seen.clear()
        stats = S.check_disk_pressure(db)
        return stats, [level for level in seen if level >= logging.WARNING]

    first, said = warnings_of_a_pass()
    assert first["exhausted"] is True and first.get("idle") is True
    assert len(said) == 2, "the first pass says what is wrong"
    second, said = warnings_of_a_pass()
    assert second.get("idle") is True and said == []
    # footage aged past the kept window: the pass deletes, and says so again
    from models import Recording
    for r in db.query(Recording).all():
        r.start_time = r.start_time - timedelta(hours=1)
    db.commit()
    third, said = warnings_of_a_pass()
    assert third["deleted_records"] == 1 and "idle" not in third and said


def test_the_dashboard_gets_the_rotation_state_as_it_is_now(db, tmp_path, monkeypatch):  # noqa: F811
    """/system/resources: the stored event marks that rotation is on; its
    data is JSON text (it used to be splatted as if it were a dict, which
    raised and hid rotation from the dashboard altogether)."""
    import asyncio
    import importlib

    from sqlalchemy.orm import sessionmaker

    import services.system_events as se

    system_router = importlib.import_module("routers.system")

    rs, S = _full_of_other_data(db, tmp_path, monkeypatch)
    monkeypatch.setattr(se, "SessionLocal", sessionmaker(bind=db.get_bind()))
    monkeypatch.setattr(rs, "get_effective_recordings_base_path", lambda _db: str(tmp_path))
    monkeypatch.setattr(S, "_get_retention_settings",
                        staticmethod(lambda _db: {"min_free_space_gb": 5, "protect_flagged": True,
                                                  "min_retained_minutes": 30}))
    S.check_disk_pressure(db)

    out = asyncio.run(system_router.get_system_resources(db=db, current_user=None))
    rot = out["rotation"]
    assert rot and rot["active"] is True
    assert rot["kept_minutes"] == 30 and rot["consumers"]["evidence_gb"] == 13.8
    assert "only about the last 30 minutes" in rot["description"]
