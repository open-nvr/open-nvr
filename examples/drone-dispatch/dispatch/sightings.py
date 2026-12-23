# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where on the ground the fixed cameras last saw each person.

Fed with the detector's live tracks (Tier-0 frames), read when a drone is
sent and while it follows. Only cameras with a surveyed ground count.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

from dispatch.ground import Ground

#: A person counts as in view this long after the last box.
IN_VIEW_S = 2.0
#: Where the alert's own person was last seen is still worth flying to for
#: this long: a guard takes a while to answer.
KEEP_S = 120.0
#: A box that reaches the bottom of the frame hides the feet.
FRAME_BOTTOM = 0.99


@dataclass(frozen=True)
class Seen:
    track: str
    label: str
    at: tuple[float, float]
    t: float


def track_key(value: Any) -> str | None:
    """A track id as given with a dispatch, or None when there is none: a
    workflow leaves ``{track_id}`` as written when the alert had no track,
    and an app without a tracker names a ``label:person``."""
    text = str(value if value is not None else "").strip()
    return None if not text or text.startswith(("{", "label:")) else text


class Sightings:
    def __init__(self, grounds: dict[str, Ground], labels: tuple[str, ...] = ("person",)) -> None:
        self.grounds = grounds                      # by camera handle ("cam3")
        self._labels = {x.lower() for x in labels}
        self._seen: dict[str, dict[str, Seen]] = {c: {} for c in grounds}
        self._lock = threading.Lock()               # written by the bus, read by the drone's thread

    def update(self, payload: dict[str, Any], now: float) -> None:
        """Take in one Tier-0 frame. Anything malformed is skipped."""
        camera = str(payload.get("camera_id") or "")
        ground = self.grounds.get(camera)
        frame, tracks = payload.get("frame"), payload.get("tracks")
        if ground is None or not isinstance(frame, dict) or not isinstance(tracks, list):
            return
        fresh = []
        for t in tracks:
            try:
                if str(t["label"]).lower() not in self._labels:
                    continue
                # A track the detector looked for and did not find coasts on
                # at its old box; it has not been seen there now.
                if int(t.get("misses") or 0) > 0:
                    continue
                x1, _, x2, y2 = (float(v) for v in t["box"])
                u, v = (x1 + x2) / 2 / float(frame["w"]), y2 / float(frame["h"])
                key = str(t["id"])
            except (AttributeError, KeyError, TypeError, ValueError, ZeroDivisionError):
                continue
            at = ground.locate(u, v) if v < FRAME_BOTTOM else None      # the feet, on the ground
            if at is not None:
                fresh.append(Seen(key, str(t["label"]).lower(), at, now))
        with self._lock:
            kept = {k: s for k, s in self._seen[camera].items() if now - s.t <= KEEP_S}
            self._seen[camera] = kept | {s.track: s for s in fresh}

    def last(self, camera: str, track: str, now: float) -> Seen | None:
        """Where that one person was last seen, if not too long ago."""
        with self._lock:
            s = self._seen.get(camera, {}).get(track)
        return s if s is not None and now - s.t <= KEEP_S else None

    def in_view(self, camera: str, now: float) -> list[Seen]:
        """Everyone the camera sees now."""
        with self._lock:
            return [s for s in self._seen.get(camera, {}).values() if now - s.t <= IN_VIEW_S]
