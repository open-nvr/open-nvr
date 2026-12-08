# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Footage stored per bucket, for the playback page's hourly archive grid.

footage_buckets spreads each clip's bytes and wall seconds over the buckets
it overlaps; these pin the bucket arithmetic on a real (SQLite) query.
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

sys.modules.pop("core.logging_config", None)

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from models import Recording  # noqa: E402
from services.recording_query_service import footage_buckets  # noqa: E402

DAY = datetime(2026, 12, 3, 0, 0, 0, tzinfo=UTC)
DAY_END = DAY + timedelta(days=1)


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Recording.__table__.create(engine)
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.close()


def _clip(db, start, seconds=60.0, size=6_000_000, cam=1):
    db.add(
        Recording(
            camera_id=cam,
            filename="x.mp4",
            file_path="x.mp4",
            start_time=start,
            end_time=start + timedelta(seconds=seconds),
            duration=seconds,
            file_size=size,
        )
    )
    db.commit()


def test_one_bucket_per_two_minutes_for_a_day(db):
    out = footage_buckets(db, 1, DAY, DAY_END)
    assert len(out["bytes"]) == 720
    assert sum(out["bytes"]) == 0 and sum(out["seconds"]) == 0


def test_clip_inside_one_bucket(db):
    _clip(db, DAY + timedelta(minutes=3))  # 03:00-04:00 -> bucket 1
    out = footage_buckets(db, 1, DAY, DAY_END)
    assert out["bytes"][1] == pytest.approx(6_000_000)
    assert out["seconds"][1] == pytest.approx(60)
    assert sum(out["bytes"]) == pytest.approx(6_000_000)


def test_clip_straddling_a_boundary_is_split_by_overlap(db):
    _clip(db, DAY + timedelta(seconds=90))  # 1:30-2:30 -> 30 s each side
    out = footage_buckets(db, 1, DAY, DAY_END)
    assert out["bytes"][0] == pytest.approx(3_000_000)
    assert out["bytes"][1] == pytest.approx(3_000_000)
    assert out["seconds"][0] == pytest.approx(30)


def test_clip_from_previous_day_spills_into_first_bucket(db):
    _clip(db, DAY - timedelta(seconds=20))
    out = footage_buckets(db, 1, DAY, DAY_END)
    assert out["seconds"][0] == pytest.approx(40)
    assert out["bytes"][0] == pytest.approx(4_000_000)


def test_unknown_size_counts_seconds_not_bytes(db):
    _clip(db, DAY + timedelta(hours=5), size=None)
    out = footage_buckets(db, 1, DAY, DAY_END)
    assert out["seconds"][150] == pytest.approx(60)
    assert out["bytes"][150] == 0


def test_other_cameras_and_days_are_ignored(db):
    _clip(db, DAY + timedelta(hours=1), cam=2)
    _clip(db, DAY_END + timedelta(minutes=1))
    out = footage_buckets(db, 1, DAY, DAY_END)
    assert sum(out["seconds"]) == 0
