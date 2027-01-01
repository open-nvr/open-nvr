# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Raise a system alert when a background loop has silently stopped.

``core.background_tasks`` keeps an in-memory record of every periodic loop
(last completed pass) and every supervised consumer (restarts). Once a
minute this reads that record and turns a change of health into one
edge-triggered ``SystemEvent``: critical while down, info on recovery.

Where it shows, with no UI change: the Alerts page's System tab lists it
like a disk or recording alert (its type ``background_task_recording_
watchdog`` reads "Background Task Recording Watchdog · raised" there), and
the caller's bus copy is the usual toast, red while down and green on
recovery. With "Send alerts to enabled integrations" on (Configuration ->
System Health), a task going down is also sent to email / webhook / Slack /
Teams. While everything works nothing is shown, written or sent.

Cost: reading a dict of a few dozen entries per minute. The database is
touched only when a task's health changes (and once per task at startup,
to clear an alert left active by the previous run of the process).
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from core.background_tasks import task_health

EVENT_PREFIX = "background_task_"
CHECK_INTERVAL_S = 60.0
#: SystemEvent.event_type is String(50).
_MAX_SLUG = 50 - len(EVENT_PREFIX)

#: The health last written for each task. Absent = not yet reported.
_reported: dict[str, bool] = {}


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:_MAX_SLUG]


def event_type(name: str) -> str:
    return EVENT_PREFIX + _slug(name)


def label(name: str) -> str:
    """'recording-watchdog' -> 'Recording watchdog'."""
    words = re.sub(r"[-_]+", " ", name).strip()
    return words[:1].upper() + words[1:]


def _duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 120:
        return f"{seconds} s"
    if seconds < 2 * 3600:
        return f"{seconds // 60} min"
    if seconds < 2 * 86400:
        return f"{seconds // 3600} h"
    return f"{seconds // 86400} days"


def describe(t: dict[str, Any]) -> str:
    """The operator-facing sentence: the toast and the Alerts row."""
    what = label(t["name"])
    if t["up"]:
        return f"{what} is running again."
    if t["kind"] == "periodic":
        # "No completed run", not "stopped": a loop that is alive and fails
        # on every pass (the database or the media server is away) reads the
        # same here, and restarting core does not mend that.
        return (
            f"{what} has not completed a run for "
            f"{_duration(t['stalled_for_s'] or 0)} (it normally runs every "
            f"{_duration(t['interval_s'] or 0)}). Check core's log for its "
            f"error; if there is none, the task has stopped and restarting "
            f"core brings it back."
        )
    return (
        f"{what} keeps crashing: restarted {t['recent_restarts']} times in "
        f"the last hour. Check core's log for the error."
    )


def check_once(now_mono: float | None = None) -> list[dict[str, Any]]:
    """Persist each change of task health; return the rows written.

    Sync (database writes): run it in a worker thread.
    """
    from services import system_events

    written: list[dict[str, Any]] = []
    for t in task_health(now_mono):
        name, up = t["name"], t["up"]
        prev = _reported.get(name)
        if prev is not None and prev == up:
            continue
        # On a task's first look the edge write reads the last state before
        # writing, so a healthy task only clears an alert a previous run
        # of the process left active, and writes nothing otherwise.
        row = system_events.record_system_event_edge(
            event_type=event_type(name),
            active=not up,
            severity="critical",
            description=describe(t),
            data={"task": name, "kind": t["kind"], "restarts": t["restarts"]},
        )
        # None means "no change" or "write failed". On a real transition a
        # None is a failed write: leave it unreported so the next pass
        # retries rather than losing the alert.
        if row is not None or prev is None:
            _reported[name] = up
        if row is not None:
            written.append(row)
    return written


#: When each alert type last went to the integrations (wall clock).
_last_notified: dict[str, float] = {}


def _monitoring_settings():
    from core.database import SessionLocal
    from services.system_monitor_service import load_monitoring_settings

    db = SessionLocal()
    try:
        return load_monitoring_settings(db)
    finally:
        db.close()


async def notify_integrations(row: dict[str, Any], now: float | None = None) -> bool:
    """Send a stopped-task alert to the enabled integrations.

    Follows Configuration -> System Health like the CPU, memory and disk
    alerts: only when "Send alerts to enabled integrations" is on, only
    when a task goes down (not on recovery), and at most once per task per
    re-notify cooldown, so a task that keeps flapping cannot flood a
    mailbox. Runs only on a change of health, so it costs nothing while
    every task works. Returns whether a send was attempted.
    """
    if row.get("event_state") != "active":
        return False
    settings = await asyncio.to_thread(_monitoring_settings)
    if not settings.notify_integrations:
        return False
    now = time.time() if now is None else now
    kind = row["event_type"]
    if now - _last_notified.get(kind, 0.0) < settings.renotify_cooldown_minutes * 60:
        return False
    _last_notified[kind] = now

    from services.integration_service import IntegrationService

    data = row.get("data") or {}
    await IntegrationService.send_alert(
        subject=f"OpenNVR system alert: {label(data.get('task') or kind)}",
        message=row.get("description") or kind,
        payload={"event": f"system.{kind}", "severity": row.get("severity"), **data},
    )
    return True


def reset_for_tests() -> None:
    _reported.clear()
    _last_notified.clear()
