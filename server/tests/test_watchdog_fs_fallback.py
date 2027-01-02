# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Watchdog cross-checks the filesystem before raising recording_stalled.

The recordings table is webhook-fed; a webhook lag while recording continues
would look like a stall. _still_stalled_on_disk must clear the suspicion when
a fresh clip exists on disk, and confirm it when it doesn't.
"""

from __future__ import annotations

import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

# A sibling test (test_segment_end_time) registers a stub 'core.logging_config'
# in sys.modules via setdefault; drop it so the REAL module loads before we
# import server code that does `from core.logging_config import recording_logger`.
sys.modules.pop("core.logging_config", None)


from services.recording_watchdog import _still_stalled_on_disk  # noqa: E402


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _force_utc_recording_tz(monkeypatch):
    """Pin the recording tz to UTC for these path-layout tests, restored after
    each test — never a global mutation that leaks into the rest of the suite.
    """
    from datetime import timezone

    import services.recording_paths as rp

    monkeypatch.setattr(rp, "get_recording_tz", lambda: timezone.utc)


def _touch(p: Path):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")


NOW = datetime(2026, 8, 15, 12, 0, tzinfo=UTC)
THRESHOLD = NOW - timedelta(seconds=4 * 60)


def test_fresh_clip_on_disk_clears_the_stall(tmp_path):
    # A clip started 1 minute ago (after threshold) -> not really stalled.
    fresh = tmp_path / "cam-1" / "2026-08-15" / "11" / "59-00-000000.mp4"
    _touch(fresh)
    assert _still_stalled_on_disk(1, tmp_path, THRESHOLD, NOW) is False


def test_only_old_clip_confirms_the_stall(tmp_path):
    # Newest clip is 20 minutes old (before threshold) -> genuinely stalled.
    old = tmp_path / "cam-1" / "2026-08-15" / "11" / "40-00-000000.mp4"
    _touch(old)
    assert _still_stalled_on_disk(1, tmp_path, THRESHOLD, NOW) is True


def test_no_files_confirms_the_stall(tmp_path):
    assert _still_stalled_on_disk(1, tmp_path, THRESHOLD, NOW) is True


def test_no_root_trusts_db_verdict():
    assert _still_stalled_on_disk(1, None, THRESHOLD, NOW) is True


def test_purge_does_not_open_recording_stalled_for_active_camera(tmp_path, monkeypatch):
    """#1280: after a disk-pressure purge removes a camera's newest clip, the
    watchdog defers its verdict instead of alarming on the gap the purge made."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from models import Camera, CameraConfig, CameraEvent, Recording
    from services import recording_watchdog as wd, retention_service as rs

    rs.reset_purge_activity()
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    for model in (Camera, CameraConfig, CameraEvent, Recording):
        model.__table__.create(engine)
    make_session = sessionmaker(bind=engine)
    now = datetime.now(UTC)
    old = now - timedelta(hours=1)
    recent = now - timedelta(minutes=1)
    old_file = tmp_path / "cam-1" / "old.mp4"
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"x" * 10)
    with make_session() as db:
        db.add(Camera(id=1, name="Front", ip_address="10.0.0.1", owner_id=1,
                      is_active=True, created_at=old))
        db.add(CameraConfig(camera_id=1, recording_enabled=True,
                            recording_segment_seconds=60))
        db.add(Recording(filename="old.mp4", file_path="cam-1/old.mp4", file_size=10,
                         start_time=recent, camera_id=1))
        db.commit()
        # Run the actual pressure purge with an unreachable floor and no
        # minimum kept: it removes the clip that closed a minute ago, the one
        # that showed the camera recording.
        monkeypatch.setattr(
            rs.RetentionService, "_get_disk_free_space_gb",
            staticmethod(lambda _p: 1.0),
        )
        monkeypatch.setattr(
            rs.RetentionService, "_set_purge_exhausted",
            staticmethod(lambda *a, **k: None),
        )
        rs.RetentionService._cleanup_by_space(
            db, tmp_path, min_free_space_gb=10.0, protect_flagged=True,
            min_retained_minutes=0,
        )
    assert not old_file.exists()
    assert rs.newest_purged_footage_at(1) is not None

    monkeypatch.setattr(wd, "SessionLocal", make_session)
    monkeypatch.setattr(wd, "get_effective_recordings_base_path",
                        lambda _db: str(tmp_path))
    monkeypatch.setattr(wd, "is_publisher", lambda _c: False)
    monkeypatch.setattr(wd, "_webcam_publishing_ids", lambda _cams, _now: set())

    # Immediately after the purge, while the next segment has not landed yet.
    result = wd.check_recording_health()
    assert result["stalled"] == 0 and result["transitions"] == []
    assert result["stalled_cameras"] == []

    # The camera keeps closing segments: no recording_stalled is ever opened.
    with make_session() as db:
        db.add(Recording(filename="new.mp4", file_path="cam-1/new.mp4", file_size=10,
                         start_time=datetime.now(UTC), camera_id=1))
        db.commit()
    result = wd.check_recording_health()
    assert result["stalled"] == 0 and result["transitions"] == []
    with make_session() as db:
        assert db.query(CameraEvent).filter(
            CameraEvent.event_type == "recording_stalled"
        ).count() == 0
    rs.reset_purge_activity()


def test_rotation_of_old_footage_does_not_hide_a_real_stall(tmp_path, monkeypatch):
    """Rotation deletes old clips of every camera on every pass. That must
    not defer the verdict for a camera that really stopped recording: only a
    purge that reached footage newer than the stall threshold does."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from models import Camera, CameraConfig, CameraEvent, Recording
    from services import recording_watchdog as wd, retention_service as rs

    rs.reset_purge_activity()
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    for model in (Camera, CameraConfig, CameraEvent, Recording):
        model.__table__.create(engine)
    make_session = sessionmaker(bind=engine)
    now = datetime.now(UTC)
    cam_dir = tmp_path / "cam-1"
    cam_dir.mkdir()
    old_file, last_file = cam_dir / "old.mp4", cam_dir / "last.mp4"
    for f in (old_file, last_file):
        f.write_bytes(b"x" * 10)
    with make_session() as db:
        db.add(Camera(id=1, name="Front", ip_address="10.0.0.1", owner_id=1,
                      is_active=True, created_at=now - timedelta(days=1)))
        db.add(CameraConfig(camera_id=1, recording_enabled=True,
                            recording_segment_seconds=60))
        db.add(Recording(filename="old.mp4", file_path="cam-1/old.mp4", file_size=1024 ** 3,
                         start_time=now - timedelta(hours=5), camera_id=1))
        # the camera's last segment: ten minutes ago, past the stall threshold
        db.add(Recording(filename="last.mp4", file_path="cam-1/last.mp4", file_size=1024 ** 3,
                         start_time=now - timedelta(minutes=10), camera_id=1))
        db.commit()
        # A reachable floor: deleting the old clip clears the target.
        monkeypatch.setattr(
            rs.RetentionService, "_get_disk_free_space_gb",
            staticmethod(lambda _p: 1.9 + (0.0 if old_file.exists() else 1.0)),
        )
        monkeypatch.setattr(
            rs.RetentionService, "_set_purge_exhausted",
            staticmethod(lambda *a, **k: None),
        )
        rs.RetentionService._cleanup_by_space(
            db, tmp_path, min_free_space_gb=2.0, protect_flagged=True,
        )
    assert not old_file.exists() and last_file.exists()

    monkeypatch.setattr(wd, "SessionLocal", make_session)
    monkeypatch.setattr(wd, "get_effective_recordings_base_path",
                        lambda _db: str(tmp_path))
    monkeypatch.setattr(wd, "is_publisher", lambda _c: False)
    monkeypatch.setattr(wd, "_webcam_publishing_ids", lambda _cams, _now: set())

    result = wd.check_recording_health()
    assert result["stalled"] == 1, "the camera stopped ten minutes ago: say so"
    assert [c["camera_id"] for c in result["stalled_cameras"]] == [1]
    rs.reset_purge_activity()


# --- #1443: the stall threshold follows the camera's segment length ---------


def test_the_threshold_grows_with_the_segment_length(monkeypatch):
    from core.config import settings
    from services import recording_watchdog as wd

    monkeypatch.setattr(settings, "recording_segment_seconds", 60)
    # The default length keeps the threshold it always had.
    assert wd.stall_threshold_seconds() == wd.STALL_THRESHOLD_SECONDS
    assert wd.stall_threshold_seconds(60) == wd.STALL_THRESHOLD_SECONDS
    # Shorter segments never go under it.
    assert wd.stall_threshold_seconds(10) == wd.STALL_THRESHOLD_SECONDS
    # A closed segment started up to two lengths ago on a healthy camera.
    assert wd.stall_threshold_seconds(600) > 2 * 600
    assert wd.stall_threshold_seconds(3600) > 2 * 3600
    # The recorder may run the global length (pause/resume writes it), so a
    # longer global length counts for a camera configured shorter.
    monkeypatch.setattr(settings, "recording_segment_seconds", 900)
    assert wd.stall_threshold_seconds(60) > 2 * 900


def _watchdog_db(tmp_path, monkeypatch, *, segment_seconds: int, last_start_age_s: int):
    """One recording camera whose newest indexed segment STARTED
    ``last_start_age_s`` ago; nothing on disk. Returns the session factory."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from core.config import settings
    from models import Camera, CameraConfig, CameraEvent, Recording
    from services import recording_watchdog as wd, retention_service as rs

    rs.reset_purge_activity()
    monkeypatch.setattr(settings, "recording_segment_seconds", 60)
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    for model in (Camera, CameraConfig, CameraEvent, Recording):
        model.__table__.create(engine)
    make_session = sessionmaker(bind=engine)
    now = datetime.now(UTC)
    with make_session() as db:
        db.add(Camera(id=1, name="Front", ip_address="10.0.0.1", owner_id=1,
                      is_active=True, created_at=now - timedelta(days=1)))
        db.add(CameraConfig(camera_id=1, recording_enabled=True,
                            recording_segment_seconds=segment_seconds))
        db.add(Recording(filename="a.mp4", file_path="cam-1/a.mp4", file_size=10,
                         start_time=now - timedelta(seconds=last_start_age_s),
                         camera_id=1))
        db.commit()
    monkeypatch.setattr(wd, "SessionLocal", make_session)
    monkeypatch.setattr(wd, "get_effective_recordings_base_path",
                        lambda _db: str(tmp_path))
    monkeypatch.setattr(wd, "is_publisher", lambda _c: False)
    monkeypatch.setattr(wd, "_webcam_publishing_ids", lambda _cams, _now: set())
    return make_session


def test_ten_minute_segments_are_not_stalled_between_closes(tmp_path, monkeypatch):
    """#1443: with 600 s segments the newest indexed segment started 10 to 20
    minutes ago on a healthy camera. The fixed 4-minute threshold alarmed on
    every one of them."""
    from services import recording_watchdog as wd

    # Closed 9 minutes ago; the next segment closes in a minute.
    _watchdog_db(tmp_path, monkeypatch, segment_seconds=600, last_start_age_s=19 * 60)
    result = wd.check_recording_health()
    assert result["stalled"] == 0 and result["transitions"] == []
    assert result["stalled_cameras"] == []


def test_ten_minute_segments_still_alarm_when_one_goes_missing(tmp_path, monkeypatch):
    from services import recording_watchdog as wd

    _watchdog_db(tmp_path, monkeypatch, segment_seconds=600, last_start_age_s=25 * 60)
    result = wd.check_recording_health()
    assert result["stalled"] == 1
    assert [c["camera_id"] for c in result["stalled_cameras"]] == [1]
    assert result["stalled_cameras"][0]["segment_seconds"] == 600


def test_one_minute_segments_keep_the_four_minute_alarm(tmp_path, monkeypatch):
    from services import recording_watchdog as wd

    _watchdog_db(tmp_path, monkeypatch, segment_seconds=60, last_start_age_s=5 * 60)
    assert wd.check_recording_health()["stalled"] == 1


def test_a_nonsense_segment_length_cannot_silence_the_alarm(monkeypatch):
    """The threshold grows with the stored segment length, so that length is
    bounded: at the API, and here for a row written before the bound."""
    import pytest
    from pydantic import ValidationError

    from core.config import settings
    from schemas import (
        MAX_RECORDING_SEGMENT_SECONDS,
        CameraConfigCreate,
        CameraConfigResponse,
        CameraConfigUpdate,
    )
    from services import recording_watchdog as wd

    monkeypatch.setattr(settings, "recording_segment_seconds", 60)
    assert wd.MAX_SEGMENT_SECONDS == MAX_RECORDING_SEGMENT_SECONDS == 86_400

    for bad in (0, -5, 86_401, 10**9):
        with pytest.raises(ValidationError):
            CameraConfigUpdate(recording_segment_seconds=bad)
        with pytest.raises(ValidationError):
            CameraConfigCreate(camera_id=1, recording_segment_seconds=bad)
    for good in (1, 60, 600, 86_400):
        assert CameraConfigUpdate(recording_segment_seconds=good).recording_segment_seconds == good
        assert CameraConfigCreate(camera_id=1, recording_segment_seconds=good)
    assert CameraConfigUpdate().recording_segment_seconds is None

    # A row from before the bound is still readable...
    assert "recording_segment_seconds" in CameraConfigResponse.model_fields
    assert not CameraConfigResponse.model_fields["recording_segment_seconds"].metadata
    # ...and cannot push the threshold past two days.
    assert wd.effective_segment_seconds(10**9) == 86_400
    assert wd.stall_threshold_seconds(10**9) == 2 * 86_400 + 120
