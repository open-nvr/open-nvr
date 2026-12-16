# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Reconnect a camera that stays connected but stopped sending video (#1279).

After a burst of packet loss a camera can keep its RTSP session open and go
on sending audio only. MediaMTX sees data, so it never times the source out;
its recorder waits for a video keyframe, so the open segment never closes.
The recording watchdog raises ``recording_stalled``, and until now nothing
acted on it: one site lost 17 hours of a camera this way. A new RTSP session
is what brings the video back.

A reconnect costs a few seconds of live view and recording, so it must never
hit a camera that is recording. The alarm alone does not prove a stall: the
disk-pressure purge can delete the rows and files it is judged on (#1280),
and segments may be configured up to an hour long, far over the alarm's
fixed threshold. So a camera is reconnected only when

* the watchdog says it is stalled, and it is not a webcam (no source to dial),
* MediaMTX has the path ready, and has had for longer than the stall limit,
* no segment-complete hook arrived within that limit, and
* the path's live config records (a paused camera is left alone).

Attempts back off, so a camera that is really broken is not hammered. State
is in memory: a core restart only means waiting one stall limit again.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from core.logging_config import recording_logger

EVENT_TYPE = "recording_reconnect"

#: Wait after the 1st, 2nd, and every later reconnect of one stall.
BACKOFF_SECONDS = (5 * 60, 10 * 60, 30 * 60)
#: Between two cameras in one pass, so a site-wide stall is not a burst of
#: MediaMTX config reloads.
PAUSE_SECONDS = 1.0

_started = time.monotonic()
_last_segment: dict[int, float] = {}
#: camera id -> (reconnects in this stall, when the next one is allowed)
_attempts: dict[int, tuple[int, float]] = {}
#: Cameras whose path was removed and could not be put back. Such a path is
#: never "ready" again by itself, so it is provisioned without that check.
_missing: set[int] = set()


def note_segment(camera_id: int) -> None:
    """The recorder closed a segment for this camera (segment-complete hook)."""
    _last_segment[int(camera_id)] = time.monotonic()


def stall_limit_seconds(segment_seconds: int) -> int:
    """How long without a closed segment means the recorder is stuck. A
    healthy one closes a segment every ``segment_seconds`` plus up to a
    keyframe interval."""
    from services.recording_watchdog import STALL_THRESHOLD_SECONDS

    return max(STALL_THRESHOLD_SECONDS, 2 * int(segment_seconds) + 120)


async def _ready_since() -> dict[str, datetime]:
    """Ready MediaMTX paths and when their source came up."""
    from services.camera_status_service import _parse_ready_time
    from services.mediamtx_admin_service import MediaMtxAdminService

    result = await MediaMtxAdminService.list_active_paths()
    if result.get("status") != "ok":
        return {}
    ready: dict[str, datetime] = {}
    for item in (result.get("details") or {}).get("items") or []:
        since = _parse_ready_time(item.get("readyTime"))
        if item.get("ready") and item.get("name") and since is not None:
            ready[item["name"]] = since
    return ready


def _record_event(camera_id: int, description: str) -> None:
    from core.database import SessionLocal
    from models import CameraEvent

    with SessionLocal() as db:
        db.add(CameraEvent(camera_id=camera_id, event_type=EVENT_TYPE,
                           description=description[:200], occurred_at=datetime.now(UTC)))
        db.commit()


async def _reconnect(camera_id: int, path: str) -> str:
    """``restarted``, ``failed`` or ``skipped`` (gone, or not recording)."""
    from services.mediamtx_admin_service import MediaMtxAdminService

    outcome = (
        "failed" if camera_id in _missing
        else await MediaMtxAdminService.restart_recording_path(path)
    )
    if outcome == "failed":
        # The path may be gone from MediaMTX: build it again from the
        # database rather than leave the camera without one.
        from services.mediamtx_startup_service import MediaMtxStartupService

        result = await MediaMtxStartupService.provision_camera_by_id(camera_id)
        if result.get("status") == "success":
            outcome = "restarted"
    return outcome


async def run_pass(stalled: Iterable[dict[str, Any]]) -> list[int]:
    """Reconnect the cameras of one watchdog pass that are due.

    ``stalled`` is ``check_recording_health()["stalled_cameras"]``: every
    camera stalled right now, not only new alarms. Returns the ids
    reconnected."""
    from core.config import settings
    from services.stream_service import _build_stream_name

    cameras = {int(c["camera_id"]): c for c in stalled}
    # Recording again: the next stall starts from the first step.
    for camera_id in [c for c in _attempts if c not in cameras]:
        del _attempts[camera_id]
        _missing.discard(camera_id)

    def quiet(camera_id: int, limit: int) -> bool:
        last = _last_segment.get(camera_id, _started)
        _, not_before = _attempts.get(camera_id, (0, 0.0))
        now = time.monotonic()
        return now - last >= limit and now >= not_before

    due = {
        cid: stall_limit_seconds(c["segment_seconds"]) for cid, c in cameras.items()
    }
    due = {cid: limit for cid, limit in due.items() if quiet(cid, limit)}
    if not due:
        return []

    ready = await _ready_since()
    done: list[int] = []
    for camera_id, limit in due.items():
        camera = cameras[camera_id]
        path = _build_stream_name(
            settings.mediamtx_stream_prefix, camera_id, camera["ip_address"])
        since = ready.get(path)
        if camera_id not in _missing and (
            since is None or (datetime.now(UTC) - since).total_seconds() < limit
        ):
            continue  # offline (MediaMTX is already retrying), or only just up
        if not quiet(camera_id, limit):
            continue  # a segment closed while earlier cameras were handled
        if done:
            await asyncio.sleep(PAUSE_SECONDS)

        count = _attempts.get(camera_id, (0, 0.0))[0]
        try:
            outcome = await _reconnect(camera_id, path)
        except Exception as e:
            recording_logger.error(
                f"Reconnecting stalled camera {camera_id} failed: {e}", exc_info=True)
            outcome = "failed"
        if outcome == "skipped":
            continue
        wait = BACKOFF_SECONDS[min(count, len(BACKOFF_SECONDS) - 1)]
        _attempts[camera_id] = (count + 1, time.monotonic() + wait)

        if outcome == "restarted":
            done.append(camera_id)
            _missing.discard(camera_id)
            text = f"Connected but no video was being recorded: camera reconnected (attempt {count + 1})"
        else:
            _missing.add(camera_id)
            text = f"Connected but no video was being recorded: reconnect failed (attempt {count + 1})"
        recording_logger.warning(
            f"Camera {camera_id} ({camera.get('camera_name') or 'unnamed'}): {text}; "
            f"next attempt in {wait // 60} min if it stays stalled")
        try:
            await asyncio.to_thread(_record_event, camera_id, text)
        except Exception as e:
            recording_logger.error(f"Could not store the reconnect event: {e}")
    return done


def reset_for_tests() -> None:
    _last_segment.clear()
    _missing.clear()
    _attempts.clear()
