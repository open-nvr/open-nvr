# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Publishing Tier-0 results onto OpenNVR's existing inference event bus.

Reuses the subject convention adapters already use
(``opennvr.inference.<adapter>.<camera_id>.completed``) with adapter ``tier0``,
so existing consumers (``ai_detection_results``, inference listeners) pick these
up with no change. The sink only builds the subject + JSON and hands it to an
injected ``publish(subject, data)`` — the async NATS connection lives in the
entrypoint, keeping this pure and testable.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable

from .captime import capture_wall
from .pipeline import FrameResult

# publish(subject: str, data: bytes) -> None  (best-effort; never raises upward)
# Returns True/False when the transport can tell (the NATS publisher does);
# None means "delivered as far as this transport knows" and is treated as
# published, which keeps simple fakes and no-op sinks working. Only an
# explicit False counts as "did not reach the bus".
PublishFn = Callable[[str, bytes], "bool | None"]

ADAPTER = "tier0"
SCHEMA = "opennvr.tier0.v1"


# Subjects are a contract with subscribers. The App SDK subscribes a stock
# Detector to "<camera>.completed" plus every subject three or more tokens
# long after "tier0" (opennvr_app_sdk/tier0.py: TIER0_FRAMES_SUBJECT,
# TIER0_LONG_SUBJECT), and core's track consumer to "*.completed". A new
# record kind on "<camera>.<something>" reaches neither until those are
# updated; the gate record below is left out on purpose.
def subject_for(camera_id: str) -> str:
    return f"opennvr.inference.{ADAPTER}.{camera_id}.completed"


def _capture_wall_ts(frame) -> float | None:
    mono = getattr(frame, "ts", None)
    if isinstance(mono, bool) or not isinstance(mono, (int, float)):
        return None
    return round(capture_wall(mono), 3)


def build_payload(camera_id: str, result: FrameResult, frame) -> dict:
    return {
        "schema": SCHEMA,
        "adapter": ADAPTER,
        "camera_id": camera_id,
        "seq": getattr(frame, "seq", None),
        # ``ts`` is the frame's time.monotonic() reading — fine for measuring
        # intervals, USELESS as a date: it counts from an arbitrary origin
        # (typically boot), so a consumer storing it as a timestamp would file
        # every event near 1970. ``wall_ts`` is the epoch-seconds stamp
        # consumers need to answer "what happened at 3am"; both ship so
        # nothing that already reads ``ts`` changes meaning.
        "ts": getattr(frame, "ts", None),
        "wall_ts": time.time(),
        # When the frame was decoded, as wall clock (captime.py). ``wall_ts``
        # is publish time, after inference — late by the detector's
        # latency, which shows when boxes are drawn over recorded video.
        # Additive (EVENT_CONTRACTS.md); None when the frame has no stamp.
        "capture_wall_ts": _capture_wall_ts(frame),
        # Frame size lets consumers normalize the pixel-space track boxes into
        # the contract's NormalizedBBox (x/y/w/h in 0-1) — see the App SDK's
        # tier0_to_detections bridge.
        "frame": {
            "w": getattr(frame, "width", None),
            "h": getattr(frame, "height", None),
        },
        "calibrating": result.calibrating,
        "tracks": [
            {
                "id": t.id,
                "label": t.label,
                "score": round(float(t.score), 4),
                "box": list(t.box),
                "stationary": t.stationary,
                # a best-frame crop is retained + fetchable for this track (a
                # consumer can pull it instead of grabbing an arbitrary live frame)
                "best": getattr(t, "best_crop", None) is not None,
                # Detected in THIS frame, or coasting at its last box?
                # Additive (EVENT_CONTRACTS.md); a live overlay draws only
                # matched tracks, presence consumers use both.
                "matched": bool(getattr(t, "matched_now", True)),
                # Consecutive frames the detector LOOKED for this track and
                # did not find it. Stays 0 while a stationary track is being
                # skipped on purpose (re-verified every Nth frame), so a
                # renderer can keep drawing it — it is present, just not
                # re-scanned — and drop it the moment a re-verification
                # misses. Additive (EVENT_CONTRACTS.md).
                "misses": int(getattr(t, "misses", 0) or 0),
                # Seconds since this track was last positively matched.
                "since_match_s": round(float(getattr(t, "since_match_s", 0.0) or 0.0), 3),
            }
            for t in result.tracks
        ],
    }


class EventSink:
    """ResultSink that publishes to the inference bus via an injected publish fn."""

    def __init__(self, publish: PublishFn, *, publish_empty: bool = False) -> None:
        self._publish = publish
        # By default only publish frames that produced tracks — a 5 fps stream of
        # empty results would be pure noise on the bus.
        self.publish_empty = publish_empty

    def publish(self, camera_id: str, result: FrameResult, frame) -> bool:
        """Publish the frame's detections. Returns True iff something was actually
        put on the bus (so callers can count *real* events, not no-op frames)."""
        if not result.tracks and not self.publish_empty:
            return False
        payload = build_payload(camera_id, result, frame)
        # Propagate the transport's verdict. Returning an unconditional True
        # is what let tier0_events_published_total count events that never
        # left the process: a NATS client that had given up reconnecting
        # raised nothing, so "no exception" read as "published".
        sent = self._publish(subject_for(camera_id), json.dumps(payload).encode("utf-8"))
        return sent is not False


# ─────────────────────── gate decisions (PR B) ───────────────────────
# The gate publishes its decisions — escalations AND suppressions — so the
# *audit of non-events* ("didn't run the expensive model because … ") is a
# first-class, governed record, not a silent optimization.

GATE_SCHEMA = "opennvr.tier0.gate.v1"


def gate_subject_for(camera_id: str) -> str:
    return f"opennvr.inference.{ADAPTER}.{camera_id}.gate"


def build_gate_payload(camera_id: str, result, frame) -> dict:
    return {
        "schema": GATE_SCHEMA,
        "adapter": ADAPTER,
        "camera_id": camera_id,
        "seq": getattr(frame, "seq", None),
        # ``ts`` is the frame's time.monotonic() reading — fine for measuring
        # intervals, USELESS as a date: it counts from an arbitrary origin
        # (typically boot), so a consumer storing it as a timestamp would file
        # every event near 1970. ``wall_ts`` is the epoch-seconds stamp
        # consumers need to answer "what happened at 3am"; both ship so
        # nothing that already reads ``ts`` changes meaning.
        "ts": getattr(frame, "ts", None),
        "wall_ts": time.time(),
        # Frame size lets consumers normalize the pixel-space track boxes into
        # the contract's NormalizedBBox (x/y/w/h in 0-1) — see the App SDK's
        # tier0_to_detections bridge.
        "frame": {
            "w": getattr(frame, "width", None),
            "h": getattr(frame, "height", None),
        },
        "shadow": result.shadow,        # True = advisory (measured, not enforced)
        "escalated": sum(1 for d in result.decisions if d.escalate),
        "suppressed": sum(1 for d in result.decisions if not d.escalate),
        "decisions": [
            {"id": d.track_id, "label": d.label, "escalate": d.escalate, "reason": d.reason}
            for d in result.decisions
        ],
    }


class GateEventSink:
    """Publishes gate decisions (incl. suppressions) to
    ``opennvr.inference.tier0.<camera>.gate`` — the audit of non-events."""

    def __init__(self, publish: PublishFn, *, publish_empty: bool = False) -> None:
        self._publish = publish
        self.publish_empty = publish_empty

    def publish(self, camera_id: str, result, frame) -> None:
        if not result.decisions and not self.publish_empty:
            return
        payload = build_gate_payload(camera_id, result, frame)
        self._publish(gate_subject_for(camera_id), json.dumps(payload).encode("utf-8"))
