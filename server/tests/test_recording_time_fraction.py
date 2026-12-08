# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""A recording's start keeps the fraction of a second in its name.

The frame "at" an instant is found by seeking (instant - start) into the
file, so a start cut to the whole second put every looked-up frame up to a
second late in the footage: an app reading the picture of a moment saw what
happened after it.
"""
from __future__ import annotations

import os
import secrets
import sys
from datetime import UTC, datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

# A sibling test registers a stub 'core.logging_config'; load the real one.
sys.modules.pop("core.logging_config", None)

import pytest  # noqa: E402

import services.recording_paths as rp  # noqa: E402
from services.recording_paths import parse_recording_time  # noqa: E402


@pytest.fixture(autouse=True)
def _utc_names(monkeypatch):
    monkeypatch.setattr(rp, "get_recording_tz", lambda: timezone.utc)


def test_the_current_layout_keeps_the_microseconds():
    got = parse_recording_time("cam-54/2026-12-08/13/06-32-365867.mp4")
    assert got == datetime(2026, 12, 8, 13, 6, 32, 365867, tzinfo=UTC)


def test_an_absolute_path_reads_the_same():
    got = parse_recording_time(Path("/app/recordings/cam-54/2026-12-08/13/06-32-365867.mp4"))
    assert got == datetime(2026, 12, 8, 13, 6, 32, 365867, tzinfo=UTC)


def test_both_legacy_layouts_keep_the_microseconds():
    flat = parse_recording_time("cam-2/2026/08/15/11-30-00-250000.mp4")
    nested = parse_recording_time("cam-2/2026/08/14/10-00-00-750000/cam-2.mp4")
    assert flat == datetime(2026, 8, 15, 11, 30, 0, 250000, tzinfo=UTC)
    assert nested == datetime(2026, 8, 14, 10, 0, 0, 750000, tzinfo=UTC)


@pytest.mark.parametrize(
    "name, micro",
    [
        ("06-32-5.mp4", 500000),          # a short field is still a fraction: half a second
        ("06-32-1234567.mp4", 123456),    # a long one is cut to microseconds
        ("06-32-abc.mp4", 0),             # unreadable: the whole seconds still date the file
        ("06-32.mp4", 0),                 # no fraction at all
    ],
)
def test_odd_fractions_never_lose_the_file(name, micro):
    got = parse_recording_time(f"cam-1/2026-12-08/13/{name}")
    assert got == datetime(2026, 12, 8, 13, 6, 32, micro, tzinfo=UTC)
