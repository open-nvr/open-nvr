# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Screenings under way, for the live rows on Entry Screening.

The guard-scan app publishes ``screening.progress.v1`` per camera while
someone is being screened: which surfaces are done and which one the
wand is on now. This holds the latest message per camera IN MEMORY and
nothing else:

* a screening is recorded once, when it is over, as
  ``screening.completed.v1`` (services/guardscan_event_consumer.py).
  Rows that exist only while a screening is under way would have to be
  left out of every count, export and report, and a crash would leave
  them "in progress" for ever;
* the app sends a message on every change and at least every two
  seconds while a screening is open, so a camera not heard from for
  STALE_S has nothing under way (the app stopped, or the feed went);
* a completed screening is dropped from here as it is recorded, so the
  live row and the finished one are never both shown.
"""

from __future__ import annotations

import re
import threading
import time

#: Seconds without word from a camera before its live rows are dropped.
STALE_S = 6.0
_MAX_PER_CAMERA = 8
_CAMERA_HANDLE = re.compile(r"^cam-?(\d+)$")

_lock = threading.Lock()
#: camera id -> (monotonic time heard, [screening rows])
_live: dict[int, tuple[float, list[dict]]] = {}


def _text(value: object, limit: int = 40) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def _labels(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [x[:40] for x in value[:16] if isinstance(x, str) and x]


def _row(raw: object) -> dict | None:
    """One screening from the bus, kept only as short plain data."""
    if not isinstance(raw, dict):
        return None
    session = _text(raw.get("session"))
    if not session:
        return None
    elapsed = raw.get("elapsed_s")
    return {
        "session": session,
        "started_at": _text(raw.get("started_at"), 40),
        "elapsed_s": (round(float(elapsed), 1)
                      if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool)
                      and 0 <= elapsed <= 86_400 else None),
        "done": _labels(raw.get("done")),
        "missing": _labels(raw.get("missing")),
        "current": _text(raw.get("current")),
        "flagged": raw.get("flagged") is True,
    }


def apply_progress(envelope: object, *, now: float | None = None) -> str:
    """Take one ``screening.progress.v1`` message. Never raises."""
    if not isinstance(envelope, dict):
        return "malformed"
    m = _CAMERA_HANDLE.match(str(envelope.get("camera_id") or ""))
    payload = envelope.get("payload")
    if not m or not isinstance(payload, dict):
        return "malformed"
    camera = int(m.group(1))
    rows = [r for r in (_row(x) for x in (payload.get("screenings") or [])[:_MAX_PER_CAMERA]) if r]
    with _lock:
        if rows:
            _live[camera] = (time.monotonic() if now is None else now, rows)
        else:
            _live.pop(camera, None)
    return "applied"


def forget(session_id: str, camera_id: int | None = None) -> None:
    """Drop a screening that has just been recorded as completed."""
    with _lock:
        for cam in ([camera_id] if camera_id is not None else list(_live)):
            entry = _live.get(cam)
            if not entry:
                continue
            rows = [r for r in entry[1] if r["session"] != session_id]
            if rows:
                _live[cam] = (entry[0], rows)
            else:
                _live.pop(cam, None)


def snapshot(scope: set[int] | None, *, now: float | None = None) -> list[dict]:
    """Every screening under way on the cameras in ``scope`` (None: all),
    oldest first, each with its camera id."""
    now = time.monotonic() if now is None else now
    out: list[dict] = []
    with _lock:
        for cam, (heard, rows) in list(_live.items()):
            if now - heard > STALE_S:
                _live.pop(cam, None)
                continue
            if scope is not None and cam not in scope:
                continue
            out.extend({**r, "camera_id": cam} for r in rows)
    return sorted(out, key=lambda r: r.get("started_at") or "")


def clear() -> None:
    """For tests."""
    with _lock:
        _live.clear()
