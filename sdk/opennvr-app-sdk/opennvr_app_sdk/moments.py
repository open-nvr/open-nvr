# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0

"""
The recording's frame of a past moment, fetched when it can be read.

An app that keeps a photo as evidence usually takes a live snapshot when
its rule fires. That photo is late: the detection frame is already about
a second old when the app sees it, and the snapshot takes more time, so a
person walking through a door is often out of the picture. The recording
holds the frame of the exact moment, but a moment only becomes readable
once its segment is written (measured on one install: 25 to 56 s later).

:class:`MomentFrames` holds the moments an app wants and asks for each
when it is due, a few times, then gives up::

    frames = MomentFrames(nvr)                       # nvr = OpenNVR()

    # when the rule fires
    live = nvr.snapshot(camera)                      # for the alert, now
    frames.want(camera, crossed_at, ref=incident_id)

    # on the app's own timer, every few seconds
    for incident_id, jpeg in frames.collect():
        path = nvr.save_evidence(jpeg)               # replace the live photo

A camera that is not recorded never gives a frame: the live photo stays,
and the asking ends after the last retry.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

DEFAULT_RETRY_AFTER: tuple[float, ...] = (30.0, 60.0, 120.0)
"""Seconds after the moment at which its frame is asked for."""


class MomentFrames:
    """Moments waiting for their recorded frame. Safe to use from several
    threads; :meth:`collect` makes the HTTP calls on the caller's thread,
    so call it from a worker, not from the bus handler.

    ``nvr`` is an :class:`~opennvr_app_sdk.OpenNVR`. ``retry_after`` is
    when to ask, in seconds after the moment; an empty one asks for
    nothing. At most ``max_waiting`` moments are held; a new one beyond
    that drops the oldest, so a camera that fires all day with no
    recording cannot grow the list without end.
    """

    def __init__(self, nvr: Any, *, retry_after: Sequence[float] = DEFAULT_RETRY_AFTER,
                 max_waiting: int = 500, clock: Callable[[], float] = time.time) -> None:
        self._nvr = nvr
        self._retry = sorted(float(s) for s in retry_after if float(s) >= 0)
        self._max = max(1, int(max_waiting))
        self._clock = clock
        self._lock = threading.Lock()
        # (due, tries, camera, moment, ref)
        self._waiting: list[tuple[float, int, Any, float, Any]] = []

    def __len__(self) -> int:
        with self._lock:
            return len(self._waiting)

    def want(self, camera: Any, moment: float, ref: Any = None) -> bool:
        """Ask for the frame ``camera`` recorded at ``moment`` (epoch
        seconds; use the frame's ``capture_wall_ts`` when it has one).
        ``ref`` comes back with the frame from :meth:`collect`. False when
        nothing will be asked (no retry times)."""
        if not self._retry:
            return False
        moment = float(moment)
        with self._lock:
            self._waiting.append((moment + self._retry[0], 1, camera, moment, ref))
            if len(self._waiting) > self._max:
                del self._waiting[: len(self._waiting) - self._max]
        return True

    def due(self, now: float | None = None) -> int:
        """How many moments :meth:`collect` would ask for now. Makes no
        call: use it to decide whether a worker job is worth queueing."""
        now = self._clock() if now is None else float(now)
        with self._lock:
            return sum(1 for w in self._waiting if w[0] <= now)

    def collect(self, now: float | None = None) -> list[tuple[Any, bytes]]:
        """Ask for every moment that is due. Returns ``(ref, jpeg)`` for
        each one the recording gave. One that is not readable yet waits
        for its next retry time, and is dropped after the last."""
        now = self._clock() if now is None else float(now)
        with self._lock:
            due = [w for w in self._waiting if w[0] <= now]
            self._waiting = [w for w in self._waiting if w[0] > now]
        got: list[tuple[Any, bytes]] = []
        for _due, tries, camera, moment, ref in due:
            try:
                jpeg = self._nvr.recordings(camera).frame_at(
                    datetime.fromtimestamp(moment, timezone.utc))
            except Exception:
                jpeg = None
            if jpeg:
                got.append((ref, jpeg))
            elif tries < len(self._retry):
                with self._lock:
                    self._waiting.append(
                        (moment + self._retry[tries], tries + 1, camera, moment, ref))
        return got
