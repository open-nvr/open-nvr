# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""NVR metrics: is the box healthy, are the cameras up, and are they
recording.

Prometheus exposition text for core itself, scraped from
``GET /api/v1/system/metrics`` with the site key. The AI side already
has its own scrape targets (docs/OBSERVABILITY.md); this is the
recorder's side: what the dashboard and the camera list show, in a form
Prometheus can keep a history of and alert on. Built in-process with no
new dependency, with the gauge ``search_metrics`` already renders.

Every value is read at scrape time from what core already holds; a
scrape never probes a camera or MediaMTX itself:

* the host monitor's last sample (``system_monitor_service``, every
  15 s): CPU, memory and the recordings volume, as the dashboard shows
  them;
* the connectivity tracker (``camera_status_service``): which cameras
  are online, and whether its last pass could read MediaMTX's path list;
* the database: each camera's recording state, derived exactly as the
  camera list derives it so the two never disagree, its newest segment,
  and the footage indexed in the last 24 hours;
* the alert inbox: unacknowledged alerts by severity.

The families are built afresh on every scrape rather than kept for the
life of the process, as search's are: every value here is a reading,
not a count, and a camera deleted since the last scrape must be gone
from this one, not left behind at its last value.

Unknown is left out rather than guessed. A camera the tracker has no
opinion on (switched off, or core restarted less than a reconcile ago)
has no ``opennvr_camera_online`` sample at all: exporting 0 would page
someone after every restart. The host gauges are likewise absent until
the monitor's first sample.

Cardinality is bounded by the camera count. Per-camera series carry
``camera="cam<id>"``, the handle the Tier-0 pipeline's series carry, so
the two join in PromQL without relabelling. Nothing is labelled by user.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from services.search_metrics import Gauge

#: Every value ``routers.cameras._derive_recording_state`` returns. The
#: state is exported as a state set (one series per state, 1 on the
#: current one), so a camera leaving "recording" is a value changing, not
#: a series disappearing, and ``== 1`` on any state is an alert rule.
RECORDING_STATES = ("recording", "degraded", "not_recording", "stalled", "never", "off")

#: The alert inbox's severities, reported even at zero so "no critical
#: alert open" is a sample rather than an absence.
ALERT_SEVERITIES = ("low", "medium", "high", "critical")

#: The trailing window the footage gauges cover. One day of segments,
#: read through ``ix_recordings_start_time``: bounded however long the
#: retention is, which is what makes it affordable at scrape frequency.
FOOTAGE_WINDOW = timedelta(hours=24)

#: How long one footage sample is served before a scrape takes a new one.
#: Summing a day of segments for every camera is the one scrape cost that
#: grows with cameras x segments, and a day's total does not move in five
#: minutes; every other value here stays read per scrape. No timer runs:
#: with nobody scraping, nothing is summed at all.
FOOTAGE_SAMPLE_SECONDS = 300.0


class _FootageSample:
    """The last 24 h footage sum, and when (monotonic) it was taken."""

    def __init__(self) -> None:
        self.taken_at: float | None = None
        self.covered: frozenset[int] = frozenset()
        self.by_camera: dict[int, tuple[float, float]] = {}


_footage = _FootageSample()


def _monotonic() -> float:
    # A seam for tests that moves this module's clock only.
    return time.monotonic()


def reset_for_tests() -> None:
    global _footage
    _footage = _FootageSample()


def _footage_for(db: Session, camera_ids: list[int], now: datetime
                 ) -> tuple[_FootageSample, float]:
    """The footage sample, retaken when older than FOOTAGE_SAMPLE_SECONDS.

    Returns it with its age in seconds. A camera added since the sample is
    not in ``covered``, so it is left out until the next one rather than
    reported as a day with no footage.
    """
    from models import Recording

    global _footage
    mono = _monotonic()
    sample = _footage
    if sample.taken_at is None or mono - sample.taken_at >= FOOTAGE_SAMPLE_SECONDS:
        fresh = _FootageSample()
        fresh.by_camera = {
            cid: (size, seconds)
            for cid, size, seconds in (
                db.query(
                    Recording.camera_id,
                    func.coalesce(func.sum(Recording.file_size), 0),
                    func.coalesce(func.sum(Recording.duration), 0),
                )
                .filter(
                    Recording.start_time >= now - FOOTAGE_WINDOW,
                    Recording.camera_id.in_(camera_ids),
                )
                .group_by(Recording.camera_id)
                .all()
            )
        }
        fresh.covered = frozenset(camera_ids)
        fresh.taken_at = mono
        _footage = sample = fresh
    return sample, mono - sample.taken_at


def _handle(camera_id: int) -> str:
    return f"cam{camera_id}"


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; the columns are stored UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _core(version: str, uptime_seconds: float) -> list[Gauge]:
    build = Gauge(
        "opennvr_build_info",
        "Core's version, as /system/info reports it. Always 1; the label "
        "is the payload.",
        ("version",),
    )
    build.set(1, {"version": version})
    uptime = Gauge(
        "opennvr_uptime_seconds",
        "Seconds since core started. On the monotonic clock, so a clock "
        "step does not move it; a drop is a restart.",
    )
    uptime.set(int(uptime_seconds))
    return [build, uptime]


def _recorder() -> list[Gauge]:
    from services.camera_status_service import get_camera_status_service

    up = Gauge(
        "opennvr_mediamtx_up",
        "1 if core's last camera-status pass (every 30 s) could read "
        "MediaMTX's path list, 0 if it could not. While it is 0 core "
        "cannot see stream state: every opennvr_camera_online value is "
        "the last one seen, and recording may or may not be continuing. "
        "Absent before the first pass, and when MediaMTX's admin API is "
        "not configured.",
    )
    reachable = get_camera_status_service().mediamtx_reachable()
    if reachable is not None:
        up.set(1 if reachable else 0)
    return [up]


def _host(now_ts: float) -> list[Gauge]:
    from services.system_monitor_service import get_system_monitor

    cpu = Gauge(
        "opennvr_host_cpu_percent",
        "Host CPU use over the monitor's 15 s sample, as the dashboard "
        "shows it. Measured by the host agent when it runs; otherwise by "
        "core, which on Docker Desktop sees Docker's VM, not the machine.",
    )
    mem_total = Gauge("opennvr_host_memory_total_bytes", "Host memory.")
    mem_used = Gauge(
        "opennvr_host_memory_used_bytes",
        "Host memory in use (total minus available).",
    )
    disk_total = Gauge(
        "opennvr_recordings_disk_total_bytes",
        "Size of the volume recordings are written to.",
    )
    disk_used = Gauge("opennvr_recordings_disk_used_bytes", "Space used on it.")
    disk_free = Gauge("opennvr_recordings_disk_free_bytes", "Space free on it.")
    age = Gauge(
        "opennvr_host_sample_age_seconds",
        "Age of the sample the host gauges come from. Much more than 15 "
        "means the monitor has stopped and those gauges are stale.",
    )
    families = [cpu, mem_total, mem_used, disk_total, disk_used, disk_free, age]

    sample: dict[str, Any] = get_system_monitor().latest_sample() or {}
    if not sample:
        return families
    if sample.get("cpu_percent") is not None:
        cpu.set(sample["cpu_percent"])
    memory = sample.get("memory") or {}
    if memory.get("total"):
        mem_total.set(memory["total"])
        mem_used.set(memory.get("used") or 0)
    disk = sample.get("disk") or {}
    if disk.get("total"):
        disk_total.set(disk["total"])
        disk_used.set(disk.get("used") or 0)
        disk_free.set(disk.get("free") or 0)
    if sample.get("ts") is not None:
        age.set(round(max(0.0, now_ts - float(sample["ts"])), 1))
    return families


def _cameras(db: Session, now: datetime) -> list[Gauge]:
    from models import Camera, CameraConfig, Recording
    from routers.cameras import _derive_recording_state
    from services.camera_status_service import get_camera_status_service

    registered = Gauge(
        "opennvr_cameras",
        "Cameras registered, by whether they are switched on. A camera "
        "switched off is neither streamed nor recorded.",
        ("state",),
    )
    info = Gauge(
        "opennvr_camera_info",
        "One series per camera. Always 1; the labels are the payload, to "
        "join onto the per-camera series by `camera`.",
        ("camera", "name", "ip_address"),
    )
    online = Gauge(
        "opennvr_camera_online",
        "1 if the camera's stream is up, 0 if it is down. Absent while "
        "unknown: a camera switched off, or core restarted less than a "
        "reconcile (30 s) ago.",
        ("camera",),
    )
    recording = Gauge(
        "opennvr_camera_recording_state",
        "Recording health as the camera list shows it: one series per "
        "state, 1 on the current one. `stalled` is the recording "
        "watchdog's alarm; `degraded` is segments arriving that hold no "
        "playable video; `off` is a camera not meant to be recording.",
        ("camera", "state"),
    )
    last_segment = Gauge(
        "opennvr_camera_last_recording_timestamp_seconds",
        "Unix time the camera's newest indexed segment started. Absent "
        "when nothing was ever recorded.",
        ("camera",),
    )
    footage_bytes = Gauge(
        "opennvr_camera_footage_last_24h_bytes",
        "Size of the segments that started in the last 24 hours: the "
        "footage one day of this camera costs on disk.",
        ("camera",),
    )
    footage_seconds = Gauge(
        "opennvr_camera_footage_last_24h_seconds",
        "Length of those segments. Well under 86400 on a camera meant to "
        "record all day is a day with gaps in it.",
        ("camera",),
    )
    footage_age = Gauge(
        "opennvr_camera_footage_sample_age_seconds",
        "How old the footage_last_24h values are. They are summed at most "
        "every 5 minutes, on a scrape, not on every scrape. A camera added "
        "since the last sum has no footage sample until the next.",
    )
    families = [registered, info, online, recording, last_segment,
                footage_bytes, footage_seconds, footage_age]

    cameras = (
        db.query(Camera)
        .filter(Camera.deleted_at.is_(None))
        .order_by(Camera.id)
        .all()
    )
    # NULL is_active reads as active, as in the camera list's counts.
    active = sum(1 for c in cameras if c.is_active is not False)
    registered.set(active, {"state": "active"})
    registered.set(len(cameras) - active, {"state": "inactive"})
    if not cameras:
        return families

    # The camera list's own inputs, batched the way it batches them, so
    # the state exported here is the badge an operator sees there.
    camera_ids = [c.id for c in cameras]
    status = get_camera_status_service()
    live = status.snapshot(camera_ids)
    online_since = status.online_since(camera_ids)
    latest = dict(
        db.query(Recording.camera_id, func.max(Recording.start_time))
        .filter(Recording.camera_id.in_(camera_ids))
        .group_by(Recording.camera_id)
        .all()
    )
    recording_enabled = dict(
        db.query(CameraConfig.camera_id, CameraConfig.recording_enabled)
        .filter(CameraConfig.camera_id.in_(camera_ids))
        .all()
    )
    from services.recording_watchdog import stall_thresholds

    stall_after = stall_thresholds(db, camera_ids)
    try:
        from services.segment_health import degraded_cameras

        degraded = degraded_cameras(db, camera_ids)
    except Exception:  # as in the camera list: a badge never costs the scrape
        degraded = set()
    sample, sample_age = _footage_for(db, camera_ids, now)
    footage_age.set(round(sample_age, 3))

    for cam in cameras:
        handle = {"camera": _handle(cam.id)}
        info.set(1, {**handle, "name": cam.name or "", "ip_address": cam.ip_address or ""})

        # A switched-off camera has no MediaMTX path, so the tracker never
        # sees it: unknown, exactly as the camera list reports it.
        is_online = live.get(cam.id) if cam.is_active else None
        if is_online is not None:
            online.set(1 if is_online else 0, handle)

        newest = _aware(latest.get(cam.id))
        state = _derive_recording_state(
            cam, bool(recording_enabled.get(cam.id, False)), newest, now,
            is_online, online_since.get(cam.id), degraded=cam.id in degraded,
            stall_after=stall_after.get(cam.id),
        )
        for candidate in RECORDING_STATES:
            recording.set(1 if candidate == state else 0, {**handle, "state": candidate})

        if newest is not None:
            last_segment.set(newest.timestamp(), handle)
        if cam.id in sample.covered:
            size, seconds = sample.by_camera.get(cam.id, (0, 0))
            footage_bytes.set(size or 0, handle)
            footage_seconds.set(round(float(seconds or 0), 3), handle)
    return families


def _alerts(db: Session) -> list[Gauge]:
    from models import AppAlert

    unacknowledged = Gauge(
        "opennvr_alerts_unacknowledged",
        "Alerts in the inbox nobody has acknowledged yet, by severity, "
        "on every camera.",
        ("severity",),
    )
    counts = dict(
        db.query(AppAlert.severity, func.count(AppAlert.id))
        .filter(AppAlert.acknowledged_at.is_(None))
        .group_by(AppAlert.severity)
        .all()
    )
    for severity in ALERT_SEVERITIES:
        unacknowledged.set(counts.pop(severity, 0), {"severity": severity})
    # A producer is free to send a severity outside the usual four; it is
    # still an open alert, so it is still counted.
    for severity, n in counts.items():
        unacknowledged.set(n, {"severity": str(severity)})
    return [unacknowledged]


def _tasks() -> list[Gauge]:
    """Background loops and consumers, from core.background_tasks' record."""
    from core.background_tasks import task_health

    up = Gauge(
        "opennvr_task_up",
        "1 while a background loop or consumer is working, 0 when a periodic "
        "loop has missed three passes (and at least 5 minutes) or a consumer "
        "restarted three times in an hour. The same state raises a "
        "background_task_<task> system alert.",
        ("task", "kind"),
    )
    last = Gauge(
        "opennvr_task_last_success_timestamp_seconds",
        "Unix time a periodic loop last completed a pass. Absent until its "
        "first one.",
        ("task",),
    )
    restarts = Gauge(
        "opennvr_task_restarts_total",
        "Times a supervised consumer crashed and was restarted since core "
        "started. A counter in meaning; restarts with core.",
        ("task",),
    )
    for t in task_health():
        up.set(1 if t["up"] else 0, {"task": t["name"], "kind": t["kind"]})
        if t["last_success"] is not None:
            last.set(t["last_success"], {"task": t["name"]})
        if t["kind"] == "consumer":
            restarts.set(t["restarts"], {"task": t["name"]})
    return [up, last, restarts]


def render(db: Session, *, version: str, uptime_seconds: float,
           now: datetime | None = None) -> str:
    """The whole exposition, read fresh, in a stable order."""
    now = now or datetime.now(UTC)
    families: list[Gauge] = [
        *_core(version, uptime_seconds),
        *_recorder(),
        *_host(now.timestamp()),
        *_cameras(db, now),
        *_alerts(db),
        *_tasks(),
    ]
    lines: list[str] = []
    for family in families:
        lines.extend(family.render())
    return "\n".join(lines) + "\n"
