"""Sustained overload: notice it, say so, and on ``auto`` step down.

The worker already warns, per camera and per minute, when a quarter of the
decoded frames were never detected on (service.py). That line is for a log
reader. This module turns the same counts into a verdict about the whole
box, over a longer window, that the settings page can show and ``auto`` can
act on:

* On a fixed profile nothing is changed. The page shows a notice and, when
  a model measured faster is installed, offers the profile that runs it.
* On ``auto`` the service steps down to that faster model: it records the
  step with core, leaves cleanly and is started again on the faster model
  (a model is never swapped under a running detector). The step is shown
  on the page and stays until an administrator takes it back.

A faster model only helps when the detector is where the time goes, so
both the offer and the step need the detector to account for at least half
of the time spent on frames. Otherwise the notice says the time goes
elsewhere (decode, the stages after detection) and nothing is offered.

The verdict is about the fleet, not one camera: one camera that cannot keep
up among many that can is the per-camera warning's business, and no reason
to change the model for all of them.

Pure and clock-injected; ``report`` is called from every worker thread.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

#: Seconds per bucket; the workers report once per this long each.
BUCKET_S = 60.0
#: Buckets judged together, and how many must be over to call it sustained.
WINDOW = 10
NEED = 8
#: At or below this many over, an overload already called is called off.
CLEAR = 2
#: A bucket is over when this share of the frames decoded in it, across all
#: cameras, were short-changed: never detected on, or detected on with a
#: region left out because the region budget was cut for load. The second
#: matters as much as the first: the budget controller cuts regions exactly
#: so that frames stop being dropped, so a box that only counted drops
#: would look fine while every busy frame was half looked at.
#: The per-camera warning's own line.
SHARE = 0.25
#: Fewer frames than this in a bucket say nothing either way.
MIN_FRAMES = 10
#: The detector's share of the time spent on frames above which a faster
#: model is the remedy.
DETECTOR_SHARE = 0.5


class OverloadMonitor:
    def __init__(self, *, bucket_s: float = BUCKET_S, window: int = WINDOW, need: int = NEED,
                 clear: int = CLEAR, share: float = SHARE, min_frames: int = MIN_FRAMES,
                 clock=time.monotonic, wall=None) -> None:
        self.bucket_s, self.window, self.need, self.clear = bucket_s, window, need, clear
        self.share, self.min_frames = share, min_frames
        self._clock = clock
        self._wall = wall or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._first = self._index()
        # bucket index -> [dropped, seen, detect_s, busy_s, shed]
        self._buckets: dict[int, list[float]] = {}
        self._overloaded = False
        self._since: str | None = None

    def _index(self) -> int:
        return int(self._clock() // self.bucket_s)

    def report(self, camera_id: str, dropped: int, seen: int,
               detect_s: float = 0.0, busy_s: float = 0.0, shed: int = 0) -> None:
        """One camera's last reporting window: frames decoded but never
        detected on, frames detected on, of the time spent on those
        (``busy_s``) how much was the detector (``detect_s``), and how many
        of them lost a region to a budget cut for load (``shed``)."""
        i = self._index()
        with self._lock:
            b = self._buckets.setdefault(i, [0.0, 0.0, 0.0, 0.0, 0.0])
            b[0] += max(0, dropped)
            b[1] += max(0, seen)
            b[2] += max(0.0, detect_s)
            b[3] += max(0.0, busy_s)
            b[4] += min(max(0, shed), max(0, seen))
            for old in [k for k in self._buckets if k < i - self.window]:
                del self._buckets[old]

    def state(self) -> dict:
        """The verdict now. ``overloaded`` latches: on at ``need`` of the
        last ``window`` whole buckets over, off at ``clear`` or fewer."""
        cur = self._index()
        with self._lock:
            full = [k for k in range(cur - self.window, cur) if k > self._first]
            rows = [self._buckets.get(k, [0.0, 0.0, 0.0, 0.0, 0.0]) for k in full]
            over = sum(
                1 for d, s, _, _, shed in rows
                if d + s >= self.min_frames and d + shed >= (d + s) * self.share
            )
            if len(full) >= self.window and over >= self.need and not self._overloaded:
                self._overloaded, self._since = True, self._wall().isoformat(timespec="seconds")
            elif self._overloaded and len(full) >= self.window and over <= self.clear:
                self._overloaded, self._since = False, None
            dropped = sum(r[0] for r in rows)
            frames = dropped + sum(r[1] for r in rows)
            detect, busy = sum(r[2] for r in rows), sum(r[3] for r in rows)
            return {
                "overloaded": self._overloaded,
                "since": self._since,
                "missed_pct": round(100.0 * dropped / frames) if frames else 0,
                # Detected on, but with a region left out for load.
                "shed_pct": round(100.0 * sum(r[4] for r in rows) / frames) if frames else 0,
                "minutes_over": over,
                "window_minutes": round(self.window * self.bucket_s / 60.0),
                "detector_share_pct": round(100.0 * detect / busy) if busy > 0 else None,
            }


def advise(state: dict, *, profile: str, running, faster, faster_profile: str | None) -> dict:
    """``state`` plus what follows from it for this detector.

    ``action`` is ``step_down`` (auto, a model measured faster is installed
    and the detector is where the time goes), ``suggest`` (the same on a
    fixed profile: offer ``suggest_profile``, change nothing) or ``none``;
    ``reason`` says why nothing is offered: ``fastest`` (nothing measured
    faster is installed), ``not_detector`` (the time goes elsewhere) or
    ``manual`` (hand settings: no catalogue entry to compare).
    """
    out = dict(state)
    out.update({"action": "none", "reason": None, "suggest_profile": None, "faster": None})
    if not state.get("overloaded"):
        return out
    share = state.get("detector_share_pct")
    if running is None:
        out["reason"] = "manual"
    elif faster is None:
        out["reason"] = "fastest"
    elif share is None or share < 100 * DETECTOR_SHARE:
        out["reason"] = "not_detector"
    elif profile == "auto":
        out.update(action="step_down", faster=faster.id)
    elif faster_profile:
        out.update(action="suggest", faster=faster.id, suggest_profile=faster_profile)
    else:
        out["reason"] = "fastest"
    return out


def sentence(advice: dict, running_summary: str = "", faster_summary: str = "") -> str:
    """The log line for a verdict."""
    base = (
        f"this box is not keeping up: over the last {advice.get('window_minutes', WINDOW)} "
        f"minutes {advice.get('missed_pct', 0)} % of decoded frames were never detected on "
        f"and {advice.get('shed_pct', 0)} % were detected on with regions left out"
    )
    action, reason = advice.get("action"), advice.get("reason")
    if action == "step_down":
        return f"{base}. Profile auto steps down from {running_summary} to {faster_summary}."
    if action == "suggest":
        return (f"{base}. {faster_summary} is installed and measured faster: profile "
                f"{advice.get('suggest_profile')} runs it. Nothing is changed on a fixed profile.")
    if reason == "not_detector":
        return (f"{base}, and the detector is only {advice.get('detector_share_pct')} % of the "
                "time spent on frames: a faster model would not fix it. Fewer cameras, a "
                "lower rate or fewer regions would.")
    if reason == "manual":
        return f"{base}. The detector runs on hand settings, so no other model is offered."
    return (f"{base}. No installed model is measured faster than {running_summary}: fewer "
            "cameras, a lower rate or fewer regions would help.")


class OverloadWatch:
    """The service's tick: say each verdict once; on ``auto``, record the
    step with core and ask the service to leave.

    ``advice`` returns :func:`advise`'s answer, ``summary`` an entry's
    summary by id, ``record`` stores the step with core (True when stored)
    and ``leave`` ends the service so its supervisor starts it on the
    faster model. A step that cannot be recorded is not made, and that is
    said once, not on every tick.
    """

    def __init__(self, advice, summary, record, leave, cameras=lambda: None, log=None) -> None:
        import logging

        self._advice, self._summary, self._record, self._leave = advice, summary, record, leave
        self._cameras = cameras
        self._log = log or logging.getLogger("detect_pipeline.overload")
        self._said: tuple | None = None
        self._refused = False

    def tick(self, running_id: str | None) -> bool:
        """True when the step was recorded and the service was told to leave."""
        advice = self._advice()
        if not advice.get("overloaded"):
            if self._said is not None:
                self._log.info("detection keeps up with this box again")
            self._said, self._refused = None, False
            return False
        faster_id = advice.get("faster")
        said = (advice.get("action"), advice.get("reason"))
        if said != self._said:
            self._said = said
            self._log.warning("%s", sentence(
                advice, self._summary(running_id) if running_id else "",
                self._summary(faster_id) if faster_id else ""))
        if advice.get("action") != "step_down" or not running_id or not faster_id:
            return False
        step = {"from": running_id, "to": faster_id,
                "missed_pct": advice.get("missed_pct", 0),
                "shed_pct": advice.get("shed_pct", 0), "cameras": self._cameras()}
        if self._record(step):
            self._leave()
            return True
        if not self._refused:
            self._refused = True
            self._log.warning(
                "the step down could not be recorded with core (not reachable, or older "
                "than this feature); the detector stays on %s and keeps trying",
                self._summary(running_id))
        return False
