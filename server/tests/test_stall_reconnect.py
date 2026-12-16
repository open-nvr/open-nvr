# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""A camera that is connected but sends no video is reconnected (#1279),
and one that is recording, offline or paused never is."""
from __future__ import annotations

import asyncio
import os
import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

from services import stall_reconnect as sr
from services.mediamtx_admin_service import MediaMtxAdminService
from services.mediamtx_startup_service import MediaMtxStartupService


def cam(camera_id=7, segment_seconds=60):
    return {"camera_id": camera_id, "camera_name": f"Cam {camera_id}",
            "ip_address": "10.0.0.7", "segment_seconds": segment_seconds}


@pytest.fixture
def site(monkeypatch):
    s = SimpleNamespace(mono=10_000.0, ready={"cam-7": 86400, "cam-8": 86400},
                        outcome="restarted", restarts=[], provisions=[],
                        provision_status="error", events=[])
    sr.reset_for_tests()
    monkeypatch.setattr(sr, "_started", 0.0)
    monkeypatch.setattr(sr, "time", SimpleNamespace(monotonic=lambda: s.mono))
    monkeypatch.setattr(sr, "PAUSE_SECONDS", 0)
    monkeypatch.setattr("core.config.settings.mediamtx_stream_prefix", "cam-")

    async def paths():
        now = datetime.now(UTC)
        return {"status": "ok", "details": {"items": [
            {"name": n, "ready": age is not None,
             "readyTime": (now - timedelta(seconds=age or 0)).isoformat()}
            for n, age in s.ready.items()]}}

    async def restart(name):
        s.restarts.append(name)
        return s.outcome

    async def provision(camera_id):
        s.provisions.append(camera_id)
        return {"status": s.provision_status}

    monkeypatch.setattr(MediaMtxAdminService, "list_active_paths", staticmethod(paths))
    monkeypatch.setattr(MediaMtxAdminService, "restart_recording_path", staticmethod(restart))
    monkeypatch.setattr(MediaMtxStartupService, "provision_camera_by_id", staticmethod(provision))
    monkeypatch.setattr(sr, "_record_event", lambda cid, text: s.events.append((cid, text)))
    s.run = lambda *cams: asyncio.run(sr.run_pass(cams))
    yield s
    sr.reset_for_tests()


def test_a_connected_stalled_camera_is_reconnected_and_recorded(site):
    assert site.run(cam()) == [7]
    assert site.restarts == ["cam-7"]
    assert site.events[0][0] == 7 and "reconnected (attempt 1)" in site.events[0][1]


def test_one_reconnect_per_backoff_step(site):
    """Watchdog passes every 2 minutes for 80 minutes."""
    at = []
    for minute in range(0, 80, 2):
        site.mono = 10_000.0 + minute * 60
        if site.run(cam()):
            at.append(minute)
    assert at == [0, 6, 16, 46, 76]


def test_recovery_starts_the_backoff_over(site):
    for _ in range(3):
        site.run(cam())
        site.mono += 3600
    site.run()  # recording again
    site.run(cam())
    assert "attempt 1" in site.events[-1][1]


@pytest.mark.parametrize("age", [None, 60])
def test_an_offline_or_just_connected_camera_is_left_alone(site, age):
    site.ready["cam-7"] = age
    assert site.run(cam()) == []
    assert site.restarts == []


def test_a_camera_still_closing_segments_is_left_alone(site):
    """The purge emptied its archive, so the alarm is false (#1280)."""
    sr.note_segment(7)
    site.mono += 120
    assert site.run(cam(7), cam(8)) == [8]


def test_long_segments_are_not_a_stall(site):
    sr.note_segment(7)
    site.mono += 3700
    assert site.run(cam(segment_seconds=3600)) == []
    site.mono += 3700
    assert site.run(cam(segment_seconds=3600)) == [7]


def test_a_core_restart_waits_one_stall_limit(site, monkeypatch):
    monkeypatch.setattr(sr, "_started", site.mono - 180)
    assert site.run(cam()) == []
    site.mono += 120
    assert site.run(cam()) == [7]


def test_a_paused_camera_costs_no_attempt(site):
    site.outcome = "skipped"
    assert site.run(cam()) == []
    assert site.events == [] and sr._attempts == {}


def test_a_path_that_could_not_be_put_back_is_provisioned_again(site):
    site.outcome = "failed"
    assert site.run(cam()) == []
    assert "reconnect failed" in site.events[0][1]
    del site.ready["cam-7"]  # it is gone from MediaMTX now
    site.mono += 301
    site.provision_status = "success"
    assert site.run(cam()) == [7]
    assert site.provisions == [7, 7] and site.restarts == ["cam-7"]


def test_one_camera_failing_does_not_stop_the_next(site, monkeypatch):
    async def restart(name):
        if name == "cam-7":
            raise RuntimeError("boom")
        return "restarted"

    monkeypatch.setattr(MediaMtxAdminService, "restart_recording_path", staticmethod(restart))
    assert site.run(cam(7), cam(8)) == [8]


# ---- what the watchdog hands over ---------------------------------------------


def test_the_watchdog_lists_every_stalled_camera_on_every_pass(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from models import Camera, CameraConfig, CameraEvent, Recording
    from services import recording_watchdog as wd

    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    for model in (Camera, CameraConfig, CameraEvent, Recording):
        model.__table__.create(engine)
    make_session = sessionmaker(bind=engine)
    old = datetime.now(UTC) - timedelta(hours=1)
    with make_session() as db:
        db.add(Camera(id=7, name="L", ip_address="10.0.0.7", owner_id=1,
                      is_active=True, created_at=old))
        db.add(CameraConfig(camera_id=7, recording_enabled=True,
                            recording_segment_seconds=300))
        db.add(Camera(id=8, name="Webcam", ip_address="10.0.0.8", owner_id=1,
                      is_active=True, created_at=old))
        db.commit()
    monkeypatch.setattr(wd, "SessionLocal", make_session)
    monkeypatch.setattr(wd, "get_effective_recordings_base_path",
                        lambda db: (_ for _ in ()).throw(RuntimeError("no disk")))
    monkeypatch.setattr(wd, "is_publisher", lambda c: c.id == 8)
    monkeypatch.setattr(wd, "_webcam_publishing_ids", lambda cams, now: {8})

    for _ in range(2):  # the alarm is raised once, the camera listed every time
        result = wd.check_recording_health()
        assert [c["camera_id"] for c in result["stalled_cameras"]] == [7]
        assert result["stalled_cameras"][0]["segment_seconds"] >= 300
    assert result["transitions"] == []
