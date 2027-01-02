# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Recording names are read in the zone the recorder wrote them in (#1446).

MediaMTX (Go) takes ``TZ`` as an IANA name and falls back to UTC when the
name does not load. Core's C library reads the same value as a POSIX string,
where ``UTC+8`` is eight hours WEST of UTC. Core followed the C library, so
with ``TZ=UTC+8`` every recording was stored eight hours off and playback
found nothing. Core now reads ``TZ`` the way the recorder does.
"""

from __future__ import annotations

import logging
import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from cryptography.fernet import Fernet

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

import services.recording_paths as rp  # noqa: E402
from core.config import settings  # noqa: E402

try:
    ZoneInfo("Asia/Shanghai")
    HAVE_ZONES = True
except Exception:  # a host with no timezone database
    HAVE_ZONES = False

needs_zones = pytest.mark.skipif(not HAVE_ZONES, reason="no timezone database on this host")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(settings, "recording_timezone", None)
    monkeypatch.setattr(rp, "_tz_env_cache", {})
    monkeypatch.setattr(rp, "_zoneinfo_works", None)
    monkeypatch.delenv("TZ", raising=False)


@needs_zones
@pytest.mark.parametrize("bad", ["UTC+8", "GMT+5:30", "IST", "Asia/Nowhere", "+08:00"])
def test_a_tz_the_recorder_cannot_load_is_read_as_utc(monkeypatch, bad, caplog):
    monkeypatch.setenv("TZ", bad)
    with caplog.at_level(logging.ERROR, logger=rp.__name__):
        assert rp.get_recording_tz() is UTC
        rp.get_recording_tz()
    # Said once, with the fix in it, not on every file that is parsed.
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 1 and bad in lines[0] and "IANA" in lines[0]


@needs_zones
def test_a_recording_named_by_the_recorder_under_utc_plus_8_keeps_its_time(monkeypatch, tmp_path):
    """The reported case: names are UTC wall clock, and were read as UTC-8."""
    monkeypatch.setenv("TZ", "UTC+8")
    clip = tmp_path / "cam-1" / "2026-12-30" / "12" / "00-00-000000.mp4"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(b"x")
    assert rp.parse_recording_time(clip) == datetime(2026, 12, 30, 12, 0, tzinfo=UTC)


@needs_zones
def test_an_iana_name_in_tz_is_used(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Shanghai")
    tz = rp.get_recording_tz()
    assert datetime(2026, 12, 30, 12, 0, tzinfo=tz).utcoffset() == timedelta(hours=8)
    assert rp.recording_tz_report() == ("Recording timezone: Asia/Shanghai (TZ='Asia/Shanghai')", [])


@pytest.mark.parametrize("value", ["UTC", "", ":UTC"])
def test_utc_and_empty_mean_utc(monkeypatch, value):
    monkeypatch.setenv("TZ", value)
    assert rp.get_recording_tz() is UTC
    assert rp.recording_tz_report()[1] == []


@needs_zones
def test_recording_timezone_outranks_tz(monkeypatch):
    monkeypatch.setenv("TZ", "UTC+8")
    monkeypatch.setattr(settings, "recording_timezone", "Asia/Kolkata")
    assert str(rp.get_recording_tz()) == "Asia/Kolkata"
    line, problems = rp.recording_tz_report()
    assert line == "Recording timezone: Asia/Kolkata (RECORDING_TIMEZONE)" and problems == []


@needs_zones
def test_the_startup_report_names_a_bad_tz_and_a_bad_override(monkeypatch):
    monkeypatch.setenv("TZ", "UTC+8")
    monkeypatch.setattr(settings, "recording_timezone", "UTC+8")
    line, problems = rp.recording_tz_report()
    assert line == "Recording timezone: UTC (TZ='UTC+8')"
    assert len(problems) == 2
    assert "RECORDING_TIMEZONE='UTC+8'" in problems[0]
    assert "TZ='UTC+8'" in problems[1] and "Asia/Shanghai" in problems[1]


def test_without_tz_the_process_zone_is_used():
    assert rp.get_recording_tz() == datetime.now().astimezone().tzinfo
    assert rp.recording_tz_report()[1] == []


def test_no_timezone_database_is_not_read_as_a_bad_name(monkeypatch):
    """A host with no database resolves no name at all; that says nothing
    about the name, so the process zone stands, as before."""
    monkeypatch.setattr(rp, "_zoneinfo_works", False)
    monkeypatch.setenv("TZ", "Asia/Shanghai")
    assert rp._tz_env_zone() == (None, "")


def test_compose_hands_core_the_recording_timezone():
    """docker-compose.yml has no env_file: RECORDING_TIMEZONE in .env did
    nothing, because core never received it."""
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "- RECORDING_TIMEZONE=${RECORDING_TIMEZONE:-}" in compose
    assert "RECORDING_TIMEZONE" in (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
