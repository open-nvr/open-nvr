# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""GET /system/metrics: the NVR's own Prometheus exposition.

Pinned here:

* the door is the site key, and an app's key is refused: the numbers
  cover every camera, not an app's roster;
* the recording state is the camera list's own, camera for camera, so a
  Prometheus alert and the badge an operator looks at never disagree;
* unknown is absent, never 0: a camera the tracker has not seen has no
  online sample, and the host gauges wait for the monitor's first sample;
* footage counts the last 24 hours only, and a camera that recorded
  nothing reads 0;
* unacknowledged alerts are counted by severity, the usual four even at
  zero;
* the output parses with the parser core already reads the Tier-0
  pipeline's metrics with.

Run with:

    cd server && pytest tests/test_nvr_metrics.py -v
"""

from __future__ import annotations

import importlib
import os
import secrets
import sys
import types as _types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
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

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import services.camera_status_service as css  # noqa: E402
import services.system_monitor_service as sms  # noqa: E402
from core.auth import get_current_active_user  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import AppAlert, Camera, CameraConfig, Recording, Role, User  # noqa: E402
from routers import (  # noqa: E402
    cameras as cameras_router,
    internal_camera_agent as internal,
)
from services import nvr_metrics  # noqa: E402
from services.app_keys import AppPrincipal  # noqa: E402
from services.camera_status_service import CameraStatusService  # noqa: E402
from services.tier0_metrics import parse_prometheus_text  # noqa: E402

# routers/__init__ re-exports the ROUTER as `system`; take the module.
system_router = importlib.import_module("routers.system")

class _Monitor:
    def __init__(self, sample):
        self._sample = sample

    def latest_sample(self):
        return self._sample


@pytest.fixture
def now():
    """The wall clock, read per test. The route reads the real clock too, so
    an instant taken at import would go stale over a long suite run and turn
    "two minutes ago" into a stalled camera."""
    return datetime.now(UTC).replace(microsecond=0)


@pytest.fixture
def tracker(monkeypatch):
    """A fresh connectivity tracker, swapped in for the singleton both the
    camera list and the metrics read through the accessor."""
    svc = CameraStatusService()
    monkeypatch.setattr(css, "_service", svc)
    return svc


@pytest.fixture
def monitor(monkeypatch):
    """The host monitor before its first sample; tests hand it one."""
    mon = _Monitor(None)
    monkeypatch.setattr(sms, "get_system_monitor", lambda: mon)
    return mon


@pytest.fixture
def db(tracker, monitor):
    # The footage sum is cached across scrapes; each test is a new database.
    nvr_metrics.reset_for_tests()
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    session = sessionmaker(bind=eng)()
    session.add(Role(id=1, name="admin", description="test"))
    session.commit()
    session.add(User(id=1, username="owner", email="o@x.test", hashed_password="x",
                     is_superuser=True, is_active=True, role_id=1))
    session.commit()
    yield session
    session.close()
    eng.dispose()


@pytest.fixture
def client(db, monkeypatch):
    """The metrics route behind its real site-key door, beside the camera
    list (auth stubbed to the superuser) to compare the two."""
    monkeypatch.setattr(cameras_router, "camera_logger", _L(), raising=False)
    monkeypatch.setattr(system_router, "_server_version", lambda: "9.8.7")
    app = FastAPI()
    app.include_router(system_router.router, prefix="/api/v1")
    app.include_router(cameras_router.router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_active_user] = lambda: db.get(User, 1)
    with TestClient(app) as c:
        yield c


def _site_key() -> dict[str, str]:
    from core.config import settings

    # The key the dependency compares against at call time, not the one the
    # environment happened to carry when this module was imported.
    return {"X-Internal-Api-Key": settings.internal_api_key}


def _scrape(client) -> list:
    resp = client.get("/api/v1/system/metrics", headers=_site_key())
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/plain")
    return parse_prometheus_text(resp.text)


def _value(samples, metric, /, **labels):
    found = [s.value for s in samples
             if s.name == metric and all(s.labels.get(k) == v for k, v in labels.items())]
    assert len(found) <= 1, f"{metric} {labels} matched {len(found)} series"
    return found[0] if found else None


def _camera(db, cid: int, name: str, *, active: bool = True, recording: bool = True,
            deleted: bool = False) -> Camera:
    created = datetime.now(UTC) - timedelta(days=2)  # past the new-camera grace
    cam = Camera(id=cid, name=name, ip_address=f"10.0.0.{cid}", owner_id=1,
                 is_active=active, created_at=created,
                 deleted_at=created if deleted else None)
    db.add(cam)
    db.add(CameraConfig(camera_id=cid, recording_enabled=recording))
    db.commit()
    return cam


def _segment(db, cid: int, started: datetime, size: float | None = 1000.0,
             duration: float | None = 60.0) -> None:
    name = f"{started:%Y-%m-%d_%H-%M-%S}.mp4"
    db.add(Recording(camera_id=cid, filename=name, file_path=f"cam{cid}/{name}",
                     file_size=size, duration=duration, start_time=started,
                     end_time=started + timedelta(seconds=duration or 0)))
    db.commit()


# ── the door ─────────────────────────────────────────────────────────


def test_the_metrics_door_is_the_site_key(client):
    assert client.get("/api/v1/system/metrics").status_code == 401
    assert client.get(
        "/api/v1/system/metrics", headers={"X-Internal-Api-Key": "wrong"}
    ).status_code == 401
    assert client.get("/api/v1/system/metrics", headers=_site_key()).status_code == 200


def test_an_app_key_is_refused(client):
    """An app sees its own cameras through its key; this lists every one."""
    client.app.dependency_overrides[internal._require_internal_key] = (
        lambda: AppPrincipal(app_id="some-app"))
    assert client.get("/api/v1/system/metrics").status_code == 403


# ── core and recorder ────────────────────────────────────────────────


def test_core_reports_its_version_and_uptime(client):
    s = _scrape(client)
    assert _value(s, "opennvr_build_info", version="9.8.7") == 1
    assert _value(s, "opennvr_uptime_seconds") >= 0


def test_mediamtx_up_is_the_last_reconcile_pass(client, tracker):
    # Before the first pass (or with no admin API to ask): unknown, absent.
    assert _value(_scrape(client), "opennvr_mediamtx_up") is None
    tracker._mediamtx_reachable = True
    assert _value(_scrape(client), "opennvr_mediamtx_up") == 1
    tracker._mediamtx_reachable = False
    assert _value(_scrape(client), "opennvr_mediamtx_up") == 0


# ── host ─────────────────────────────────────────────────────────────


def test_host_gauges_wait_for_the_first_sample(client):
    s = _scrape(client)
    for name in ("opennvr_host_cpu_percent", "opennvr_host_memory_used_bytes",
                 "opennvr_recordings_disk_free_bytes", "opennvr_host_sample_age_seconds"):
        assert _value(s, name) is None, name


def test_host_gauges_are_the_monitor_sample(client, monitor, now):
    monitor._sample = {
        "ts": now.timestamp() - 10,
        "cpu_percent": 37.5,
        "memory": {"total": 8_000_000_000, "used": 3_000_000_000, "percent": 37.5},
        "disk": {"path": "/recordings", "total": 2_000_000_000_000,
                 "used": 500_000_000_000, "free": 1_500_000_000_000, "percent": 25.0},
    }
    s = _scrape(client)
    assert _value(s, "opennvr_host_cpu_percent") == 37.5
    assert _value(s, "opennvr_host_memory_total_bytes") == 8_000_000_000
    assert _value(s, "opennvr_host_memory_used_bytes") == 3_000_000_000
    assert _value(s, "opennvr_recordings_disk_total_bytes") == 2_000_000_000_000
    assert _value(s, "opennvr_recordings_disk_used_bytes") == 500_000_000_000
    assert _value(s, "opennvr_recordings_disk_free_bytes") == 1_500_000_000_000
    assert 10 <= _value(s, "opennvr_host_sample_age_seconds") < 60


def test_an_unreadable_disk_leaves_only_the_disk_out(client, monitor, now):
    monitor._sample = {"ts": now.timestamp(), "cpu_percent": 5.0,
                       "memory": None, "disk": None, "disk_error": "stale NFS handle"}
    s = _scrape(client)
    assert _value(s, "opennvr_host_cpu_percent") == 5
    assert _value(s, "opennvr_host_memory_total_bytes") is None
    assert _value(s, "opennvr_recordings_disk_free_bytes") is None


# ── cameras ──────────────────────────────────────────────────────────


def test_cameras_are_counted_and_described(client, db):
    _camera(db, 1, 'Gate "north"')
    _camera(db, 2, "Yard", active=False)
    _camera(db, 3, "Old dock", deleted=True)

    text = client.get("/api/v1/system/metrics", headers=_site_key()).text
    s = parse_prometheus_text(text)
    assert _value(s, "opennvr_cameras", state="active") == 1
    assert _value(s, "opennvr_cameras", state="inactive") == 1
    # A name is free text: quotes are escaped as the exposition format wants.
    assert ('opennvr_camera_info{camera="cam1",name="Gate \\"north\\"",'
            'ip_address="10.0.0.1"} 1') in text.splitlines()
    assert _value(s, "opennvr_camera_info", camera="cam2", name="Yard") == 1
    # A deleted camera is gone from every per-camera series.
    assert not [x for x in s if x.labels.get("camera") == "cam3"]


def test_online_is_absent_while_unknown(client, db, tracker):
    _camera(db, 1, "Up")
    _camera(db, 2, "Down")
    _camera(db, 3, "Never seen")
    _camera(db, 4, "Switched off", active=False)
    tracker._status.update({1: True, 2: False, 4: True})

    s = _scrape(client)
    assert _value(s, "opennvr_camera_online", camera="cam1") == 1
    assert _value(s, "opennvr_camera_online", camera="cam2") == 0
    # Unknown is not offline: exporting 0 would page after every restart.
    assert _value(s, "opennvr_camera_online", camera="cam3") is None
    # A switched-off camera has no path; whatever the tracker held is stale.
    assert _value(s, "opennvr_camera_online", camera="cam4") is None


def test_recording_state_is_the_camera_lists(client, db, tracker, now):
    """Same inputs, same derivation: every camera's exported state is the
    badge GET /cameras/ shows, and exactly one state is set per camera."""
    _camera(db, 1, "Recording")
    _segment(db, 1, now - timedelta(minutes=2))
    _camera(db, 2, "Stalled")
    _segment(db, 2, now - timedelta(hours=2))
    _camera(db, 3, "Never")
    _camera(db, 4, "Off", active=False)
    _camera(db, 5, "Not meant to record", recording=False)
    tracker._status.update({1: True, 2: False})
    tracker._online_since[1] = now - timedelta(hours=1)

    listed = client.get("/api/v1/cameras/", params={"status": "all"}).json()["cameras"]
    badges = {c["id"]: c["recording_state"] for c in listed}
    assert badges == {1: "recording", 2: "stalled", 3: "never", 4: "off", 5: "off"}

    s = _scrape(client)
    for cid, state in badges.items():
        current = [x.labels["state"] for x in s
                   if x.name == "opennvr_camera_recording_state"
                   and x.labels["camera"] == f"cam{cid}" and x.value == 1]
        assert current == [state], cid


def test_the_state_set_is_every_state_the_camera_list_returns():
    """A state added to the derivation and not here would leave a camera
    with no series at 1: every alert on the state set would go quiet."""
    import ast
    import inspect
    import textwrap

    from services.nvr_metrics import RECORDING_STATES

    tree = ast.parse(textwrap.dedent(inspect.getsource(cameras_router._derive_recording_state)))
    returned = {
        node.value
        for ret in ast.walk(tree) if isinstance(ret, ast.Return)
        for node in ast.walk(ret)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert returned == set(RECORDING_STATES)


def test_every_recording_state_is_a_series(client, db):
    from services.nvr_metrics import RECORDING_STATES

    _camera(db, 1, "Gate")
    s = _scrape(client)
    states = {x.labels["state"]: x.value for x in s
              if x.name == "opennvr_camera_recording_state"}
    assert set(states) == set(RECORDING_STATES)
    assert sorted(states.values()) == [0] * (len(RECORDING_STATES) - 1) + [1]


def test_footage_counts_the_last_24_hours(client, db, now):
    _camera(db, 1, "Gate")
    _segment(db, 1, now - timedelta(minutes=2), size=500, duration=60)
    _segment(db, 1, now - timedelta(hours=1), size=1000, duration=60)
    _segment(db, 1, now - timedelta(hours=23), size=2000, duration=59.5)
    _segment(db, 1, now - timedelta(hours=30), size=8000, duration=60)  # yesterday's
    _segment(db, 1, now - timedelta(hours=3), size=None, duration=None)  # not yet sized
    _camera(db, 2, "Quiet")

    s = _scrape(client)
    assert _value(s, "opennvr_camera_footage_last_24h_bytes", camera="cam1") == 3500
    assert _value(s, "opennvr_camera_footage_last_24h_seconds", camera="cam1") == 179.5
    # Recording nothing is a value, not an unknown.
    assert _value(s, "opennvr_camera_footage_last_24h_bytes", camera="cam2") == 0
    assert _value(s, "opennvr_camera_footage_last_24h_seconds", camera="cam2") == 0


def test_footage_is_summed_at_most_every_five_minutes(client, db, now, monkeypatch):
    """The day's footage sum is the one scrape cost that grows with
    cameras x segments; a scrape inside the window serves the last sum, says
    how old it is, and a camera added since is left out, not read as 0."""
    clock = [1000.0]
    monkeypatch.setattr(nvr_metrics, "_monotonic", lambda: clock[0])
    _camera(db, 1, "Gate")
    _segment(db, 1, now - timedelta(minutes=2), size=500, duration=60)

    s = _scrape(client)
    assert _value(s, "opennvr_camera_footage_last_24h_bytes", camera="cam1") == 500
    assert _value(s, "opennvr_camera_footage_sample_age_seconds") == 0

    _segment(db, 1, now - timedelta(minutes=1), size=700, duration=60)
    _camera(db, 2, "Added since")
    clock[0] += 60
    s = _scrape(client)
    assert _value(s, "opennvr_camera_footage_last_24h_bytes", camera="cam1") == 500
    assert _value(s, "opennvr_camera_footage_last_24h_bytes", camera="cam2") is None
    assert _value(s, "opennvr_camera_footage_sample_age_seconds") == 60

    clock[0] += nvr_metrics.FOOTAGE_SAMPLE_SECONDS
    s = _scrape(client)
    assert _value(s, "opennvr_camera_footage_last_24h_bytes", camera="cam1") == 1200
    assert _value(s, "opennvr_camera_footage_last_24h_bytes", camera="cam2") == 0
    assert _value(s, "opennvr_camera_footage_sample_age_seconds") == 0


def test_the_newest_segment_is_a_timestamp(client, db, now):
    _camera(db, 1, "Gate")
    _segment(db, 1, now - timedelta(hours=5))
    _segment(db, 1, now - timedelta(minutes=3))
    _camera(db, 2, "Never recorded")

    s = _scrape(client)
    newest = (now - timedelta(minutes=3)).timestamp()
    assert _value(s, "opennvr_camera_last_recording_timestamp_seconds", camera="cam1") == newest
    assert _value(s, "opennvr_camera_last_recording_timestamp_seconds", camera="cam2") is None


# ── alerts ───────────────────────────────────────────────────────────


def test_unacknowledged_alerts_by_severity(client, db, now):
    for n, (severity, acked) in enumerate(
        [("critical", False), ("critical", False), ("high", True), ("notice", False)]
    ):
        db.add(AppAlert(alert_id=f"a{n}", fired_at=now, severity=severity, title="t",
                        acknowledged_at=now if acked else None))
    db.commit()

    s = _scrape(client)
    assert _value(s, "opennvr_alerts_unacknowledged", severity="critical") == 2
    # Acknowledged is no longer open, and the usual severities read 0, not absent.
    assert _value(s, "opennvr_alerts_unacknowledged", severity="high") == 0
    assert _value(s, "opennvr_alerts_unacknowledged", severity="low") == 0
    # An unusual severity is still an open alert.
    assert _value(s, "opennvr_alerts_unacknowledged", severity="notice") == 1


# ── the exposition ───────────────────────────────────────────────────


def test_every_family_is_described(client, db):
    _camera(db, 1, "Gate")
    text = client.get("/api/v1/system/metrics", headers=_site_key()).text
    names = {line.split()[2] for line in text.splitlines() if line.startswith("# TYPE ")}
    helped = {line.split()[2] for line in text.splitlines() if line.startswith("# HELP ")}
    assert names == helped
    assert all(n.startswith("opennvr_") for n in names)
    # Every sample belongs to a declared family.
    assert {s.name for s in parse_prometheus_text(text)} <= names
