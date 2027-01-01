# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Background-task health: a loop that silently stopped becomes an alert.

Pinned here:

* a periodic loop is healthy while it completes a pass within three of
  its intervals, counted from when the first pass was due, so a loop that
  never completes one is caught too;
* never sooner than five minutes, so a short loop held up by a busy
  minute does not raise and clear an alert on its own;
* a supervised consumer is down only while it keeps crashing (three
  restarts in an hour): one crash is restarted and is not an alert, and a
  clean return is "disabled", not down;
* the alert reads as an operator sentence, and its type renders as words
  on the Alerts page;
* the checker writes one system event per change of health, nothing while
  the health stays the same, and a recovery event when it comes back;
* a failed write on a real transition is retried on the next pass;
* the metrics endpoint carries the same state.

Run with:

    cd server && pytest tests/test_task_health.py -v
"""

from __future__ import annotations

import asyncio
import os
import secrets
import sys
import types as _types
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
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

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.background_tasks as bg  # noqa: E402
from core.database import Base  # noqa: E402
from models import SystemEvent  # noqa: E402
from services import system_events, task_health_watch as thw  # noqa: E402


@pytest.fixture(autouse=True)
def _clean():
    bg.reset_health_for_tests()
    thw.reset_for_tests()
    yield
    bg.reset_health_for_tests()
    thw.reset_for_tests()


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(bg, "_monotonic", lambda: now[0])
    return now


@pytest.fixture
def session_factory(monkeypatch):
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng)
    monkeypatch.setattr(system_events, "SessionLocal", factory)
    yield factory
    eng.dispose()


def _health(name):
    return next((t for t in bg.task_health() if t["name"] == name), None)


def _events(session_factory):
    db = session_factory()
    try:
        return [
            (e.event_type, e.event_state, e.severity)
            for e in db.query(SystemEvent).order_by(SystemEvent.id)
        ]
    finally:
        db.close()


# ── the registry ─────────────────────────────────────────────────────


def test_periodic_loop_is_stale_after_three_missed_intervals(clock):
    bg.register_periodic("watchdog", 120, first_due_s=180)
    clock[0] += 180 + 3 * 120  # exactly at the limit: still fine
    assert _health("watchdog")["up"] is True
    clock[0] += 1  # never completed a pass, and three intervals are gone
    assert _health("watchdog")["up"] is False

    bg.mark_success("watchdog")
    assert _health("watchdog")["up"] is True
    assert _health("watchdog")["last_success"] is not None
    clock[0] += 3 * 120 + 1
    h = _health("watchdog")
    assert h["up"] is False
    assert "expected every 120 s" in h["reason"]


def test_a_loop_whose_one_pass_runs_long_has_its_own_allowance(clock):
    # A disk purge under pressure: one pass can outlast three intervals, and
    # a pass in progress is not a loop that stopped.
    bg.register_periodic("disk-pressure", 300, stale_after_s=2 * 3600)
    bg.mark_success("disk-pressure")
    clock[0] += 3 * 300 + 1  # the usual rule would call it stale here
    assert _health("disk-pressure")["up"] is True
    clock[0] += 2 * 3600 - 3 * 300 - 1  # exactly at the allowance: still fine
    assert _health("disk-pressure")["up"] is True
    clock[0] += 1
    assert _health("disk-pressure")["up"] is False
    # An allowance shorter than the usual rule never makes a loop stale sooner.
    bg.register_periodic("quick", 600, stale_after_s=60)
    bg.mark_success("quick")
    clock[0] += 3 * 600
    assert _health("quick")["up"] is True


def test_a_short_loop_is_never_stale_before_five_minutes(clock):
    bg.register_periodic("system-monitor", 15)
    bg.mark_success("system-monitor")
    clock[0] += 3 * 15 + 60  # well past three intervals, inside the floor
    assert _health("system-monitor")["up"] is True
    clock[0] += bg.STALE_FLOOR_SECONDS
    assert _health("system-monitor")["up"] is False


def test_one_crash_is_not_an_alert(clock):
    calls = []

    async def factory():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")

    asyncio.run(bg.run_consumer_forever("alerts", factory, restart_delay=0))
    h = _health("alerts")
    assert h["restarts"] == 1
    assert h["up"] is True


def test_the_alert_reads_as_a_sentence():
    down = {
        "name": "recording-watchdog",
        "kind": "periodic",
        "up": False,
        "stalled_for_s": 3 * 3600,
        "interval_s": 120,
        "recent_restarts": 0,
    }
    assert thw.describe(down) == (
        "Recording watchdog has not completed a run for 3 h (it normally runs "
        "every 2 min). Check core's log for its error; if there is none, the "
        "task has stopped and restarting core brings it back."
    )
    crashing = {
        "name": "Alerts inbox consumer",
        "kind": "consumer",
        "up": False,
        "stalled_for_s": None,
        "interval_s": None,
        "recent_restarts": 4,
    }
    assert thw.describe(crashing) == (
        "Alerts inbox consumer keeps crashing: restarted 4 times in the last "
        "hour. Check core's log for the error."
    )
    assert thw.describe({**down, "up": True}) == "Recording watchdog is running again."
    # The Alerts page shows the type with "_" as spaces, capitalised.
    assert thw.event_type("recording-watchdog") == "background_task_recording_watchdog"
    assert thw.event_type("Tier-0 track consumer") == "background_task_tier_0_track_consumer"


def test_mark_success_on_an_unregistered_name_is_ignored():
    bg.mark_success("nobody")
    assert bg.task_health() == []


def test_consumer_crash_restart_and_disable(clock):
    calls = []

    async def factory():
        calls.append(1)
        if len(calls) <= 3:
            raise RuntimeError("boom")
        # a clean return: the consumer chose to stop

    states = []

    async def main():
        task = asyncio.create_task(bg.run_consumer_forever("alerts", factory, restart_delay=0))
        while not task.done():
            h = _health("alerts")
            if h is not None:
                states.append(h["state"])
            await asyncio.sleep(0)
        await task

    asyncio.run(main())
    h = _health("alerts")
    assert "crashed" in states
    assert h["state"] == "disabled"
    assert h["restarts"] == 3
    # three restarts inside the hour is down, even though it is not crashed
    assert h["up"] is False
    assert "restarted 3 times" in h["reason"]
    clock[0] += bg.RESTART_WINDOW_SECONDS + 1
    assert _health("alerts")["up"] is True


# ── the checker ──────────────────────────────────────────────────────


def test_checker_writes_only_on_a_change_of_health(clock, session_factory):
    bg.register_periodic("retention", 60)
    assert thw.check_once() == []  # healthy at first look: nothing written
    assert _events(session_factory) == []

    clock[0] += bg.STALE_FLOOR_SECONDS + 1
    rows = thw.check_once()
    assert [r["event_state"] for r in rows] == ["active"]
    assert _events(session_factory) == [("background_task_retention", "active", "critical")]

    clock[0] += 60
    assert thw.check_once() == []  # still down: no second alert
    assert len(_events(session_factory)) == 1

    bg.mark_success("retention")
    rows = thw.check_once()
    assert [r["event_state"] for r in rows] == ["inactive"]
    assert _events(session_factory)[-1] == ("background_task_retention", "inactive", "info")


def test_a_new_process_clears_an_alert_the_last_one_left_active(clock, session_factory):
    system_events.record_system_event(
        event_type="background_task_retention", state="active", severity="critical"
    )
    bg.register_periodic("retention", 60)
    rows = thw.check_once()
    assert [r["event_state"] for r in rows] == ["inactive"]


def test_a_failed_write_is_retried_next_pass(clock, session_factory, monkeypatch):
    bg.register_periodic("retention", 60)
    thw.check_once()
    clock[0] += bg.STALE_FLOOR_SECONDS + 1
    real = system_events.record_system_event_edge
    monkeypatch.setattr(
        system_events, "record_system_event_edge", lambda **kw: None
    )  # the database is away
    assert thw.check_once() == []
    monkeypatch.setattr(system_events, "record_system_event_edge", real)
    rows = thw.check_once()
    assert [r["event_state"] for r in rows] == ["active"]


def test_event_type_fits_the_column():
    assert len(thw.event_type("x" * 200)) == 50


# ── the metrics ──────────────────────────────────────────────────────


def test_metrics_carry_task_health(clock):
    from services import nvr_metrics
    from services.tier0_metrics import parse_prometheus_text

    bg.register_periodic("camera-status", 30)
    bg.mark_success("camera-status")
    bg._consumer("alerts").restarts = 2

    lines = []
    for family in nvr_metrics._tasks():
        lines.extend(family.render())
    samples = parse_prometheus_text("\n".join(lines) + "\n")

    def value(name, **labels):
        found = [
            s.value
            for s in samples
            if s.name == name and all(s.labels.get(k) == v for k, v in labels.items())
        ]
        return found[0] if found else None

    assert value("opennvr_task_up", task="camera-status", kind="periodic") == 1
    assert value("opennvr_task_last_success_timestamp_seconds", task="camera-status") is not None
    assert value("opennvr_task_restarts_total", task="alerts") == 2
    assert value("opennvr_task_restarts_total", task="camera-status") is None


# ── the dashboard's health bar ───────────────────────────────────────


def test_resources_lists_only_stopped_tasks(clock, session_factory, monkeypatch):
    """GET /system/resources carries what the health bar's Background chip
    shows: nothing while every loop runs (so the bar looks as before), the
    operator sentence for each loop that stopped."""
    import importlib
    import types

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import services.system_monitor_service as sms
    from core.auth import get_current_active_user
    from core.database import get_db

    system_router = importlib.import_module("routers.system")
    monkeypatch.setattr(
        sms, "get_system_monitor", lambda: types.SimpleNamespace(snapshot=lambda _s: {})
    )
    monkeypatch.setattr(sms, "load_monitoring_settings", lambda _db: None)

    app = FastAPI()
    app.include_router(system_router.router, prefix="/api/v1")
    db = session_factory()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_active_user] = lambda: object()
    c = TestClient(app)

    bg.register_periodic("recording-watchdog", 120)
    bg.mark_success("recording-watchdog")
    body = c.get("/api/v1/system/resources").json()
    assert body["background_tasks"] == {"stopped": []}

    clock[0] += 3 * 120 + 1  # three missed watchdog passes
    stopped = c.get("/api/v1/system/resources").json()["background_tasks"]["stopped"]
    assert [s["name"] for s in stopped] == ["recording-watchdog"]
    assert stopped[0]["label"] == "Recording watchdog"
    assert stopped[0]["description"].startswith("Recording watchdog has not completed a run")
    db.close()


# ── integrations (email / webhook / Slack / Teams) ───────────────────


@pytest.fixture
def sent(monkeypatch):
    """Monitoring settings with the integrations toggle on, and a fake send."""
    from services.integration_service import IntegrationService
    from services.system_monitor_service import SystemMonitoringSettings

    settings = SystemMonitoringSettings(notify_integrations=True, renotify_cooldown_minutes=60)
    monkeypatch.setattr(thw, "_monitoring_settings", lambda: settings)
    calls = []

    async def fake_send(**kw):
        calls.append(kw)

    monkeypatch.setattr(IntegrationService, "send_alert", staticmethod(fake_send))
    return types_ns(settings=settings, calls=calls)


def types_ns(**kw):
    return _types.SimpleNamespace(**kw)


def _row(state="active", task="recording-watchdog"):
    return {
        "event_type": thw.event_type(task),
        "event_state": state,
        "severity": "critical",
        "description": f"{thw.label(task)} has not completed a run for ...",
        "data": {"task": task, "kind": "periodic", "restarts": 0},
    }


def test_a_stopped_task_goes_to_the_integrations(sent):
    assert asyncio.run(thw.notify_integrations(_row(), now=10_000.0)) is True
    (call,) = sent.calls
    assert call["subject"] == "OpenNVR system alert: Recording watchdog"
    assert call["message"].startswith("Recording watchdog has not completed a run")
    assert call["payload"]["event"] == "system.background_task_recording_watchdog"
    assert call["payload"]["severity"] == "critical"


def test_recovery_is_not_sent(sent):
    assert asyncio.run(thw.notify_integrations(_row("inactive"), now=10_000.0)) is False
    assert sent.calls == []


def test_nothing_is_sent_while_the_toggle_is_off(sent):
    sent.settings.notify_integrations = False
    assert asyncio.run(thw.notify_integrations(_row(), now=10_000.0)) is False
    assert sent.calls == []


def test_a_flapping_task_is_sent_once_per_cooldown(sent):
    asyncio.run(thw.notify_integrations(_row(), now=10_000.0))
    asyncio.run(thw.notify_integrations(_row(), now=10_000.0 + 59 * 60))
    # Another task is not held back by the first one's cooldown.
    asyncio.run(thw.notify_integrations(_row(task="disk-pressure"), now=10_000.0 + 60))
    asyncio.run(thw.notify_integrations(_row(), now=10_000.0 + 61 * 60))
    assert [c["subject"] for c in sent.calls] == [
        "OpenNVR system alert: Recording watchdog",
        "OpenNVR system alert: Disk pressure",
        "OpenNVR system alert: Recording watchdog",
    ]
