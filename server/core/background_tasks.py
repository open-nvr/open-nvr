# Copyright (c) 2026 OpenNVR
# This file is part of OpenNVR.
#
# OpenNVR is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# OpenNVR is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.

"""Keep background tasks alive — the asyncio.create_task() GC footgun.

``asyncio.create_task()`` returns a Task the event loop holds only
WEAKLY. A task spawned fire-and-forget style — ``asyncio.create_task(
background_x())`` with the return value dropped — can be garbage
collected mid-flight; the collector closes its coroutine, which raises
``GeneratorExit`` at the current await point. This is not theoretical:
in the field the alerts-inbox consumer subscribed to ``opennvr.alerts.>``
and was destroyed ONE SECOND later (``Alerts inbox consumer failed:
coroutine ignored GeneratorExit``), silently unsubscribing the whole
site's alarm chain while every producer kept publishing.

Two rules, one module:

* :func:`spawn_background` — every long-lived fire-and-forget task goes
  through here. It keeps a strong reference in a module-level set until
  the task finishes (the pattern the asyncio docs themselves prescribe).
* :func:`run_consumer_forever` — a supervisor for tasks that must
  OUTLIVE their own bugs. A clean return means "deliberately disabled"
  and stops; an exception is logged and the consumer is restarted after
  a delay; cancellation propagates (shutdown stays prompt).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

#: Restart delay for supervised consumers. Slow on purpose: a consumer
#: that dies instantly on every attempt must not melt the log.
RESTART_DELAY_SECONDS = 60.0

#: Strong references to every in-flight background task. The event loop
#: only holds tasks weakly; this set is what stops the GC from closing a
#: running consumer coroutine out from under the site.
_BACKGROUND_TASKS: set[asyncio.Task] = set()


def spawn_background(
    coro: Coroutine[object, object, object], *, name: str | None = None
) -> asyncio.Task:
    """``asyncio.create_task`` that the garbage collector cannot kill.

    The task is held in :data:`_BACKGROUND_TASKS` until it completes,
    then discarded via done-callback so finished tasks don't accumulate.
    """
    task = asyncio.create_task(coro, name=name)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


async def run_consumer_forever(
    name: str,
    loop_factory: Callable[[], Awaitable[object]],
    *,
    restart_delay: float = RESTART_DELAY_SECONDS,
) -> None:
    """Supervise a consumer loop for the process lifetime.

    * clean return  → the loop chose to stop (no NATS URL, no nats-py);
      respected, no restart.
    * CancelledError → shutdown; re-raised untouched.
    * anything else → logged with traceback, restarted after
      ``restart_delay``. A one-off crash (or a GC kill, should one ever
      slip past the keeper again) costs the site one minute of alarms,
      not the rest of the uptime.
    """
    health = _consumer(name)
    while True:
        health.state = "running"
        try:
            await loop_factory()
            health.state = "disabled"
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            health.state = "crashed"
            health.restarts += 1
            health.restart_times.append(_monotonic())
            logger.error(
                "%s crashed; restarting in %.0fs", name, restart_delay,
                exc_info=True,
            )
            await asyncio.sleep(restart_delay)


# ---------------------------------------------------------------------------
# Task health: did a background loop silently stop?
#
# A supervised consumer that keeps crashing, or a periodic loop (watchdog,
# retention, status reconcile...) that died or wedged, used to leave one log
# line and nothing else. This is the in-memory record a cheap checker reads.
# Every write is one attribute store; nothing here touches the database, the
# event loop's timing, or a camera.
# ---------------------------------------------------------------------------

#: A periodic loop is stale when it has not finished a pass in this many of
#: its own intervals: one late pass is load, three is a dead or wedged loop.
STALE_AFTER_INTERVALS = 3

#: ...and never sooner than this. A 15 s loop held up by a busy minute is
#: not an incident, and an alert that raises and clears on its own is noise.
STALE_FLOOR_SECONDS = 300.0

#: A consumer is unhealthy when it restarted this often within
#: RESTART_WINDOW_SECONDS. One crash is not: the supervisor restarts it a
#: minute later, and an alert that resolves itself is noise.
RESTART_ALARM_COUNT = 3
RESTART_WINDOW_SECONDS = 3600.0


@dataclass
class TaskHealth:
    name: str
    kind: str  # "periodic" | "consumer"
    interval_s: float | None = None
    #: Monotonic time the first pass is due by (periodic), so a loop that
    #: never completes a single pass is caught too.
    first_due_mono: float | None = None
    last_success_mono: float | None = None
    last_success_wall: float | None = None
    #: A longer allowance than three intervals, for a loop whose one pass can
    #: honestly run long (a purge of a full disk). None = the usual rule.
    stale_after_s: float | None = None
    state: str = "running"  # consumer: running | crashed | disabled
    restarts: int = 0
    restart_times: deque = field(default_factory=lambda: deque(maxlen=16))


_HEALTH: dict[str, TaskHealth] = {}


def _monotonic() -> float:
    # One seam for tests: patching it moves this module's clock only, never
    # the process-wide time.monotonic the event loop runs on.
    return time.monotonic()


def _consumer(name: str) -> TaskHealth:
    h = _HEALTH.get(name)
    if h is None or h.kind != "consumer":
        h = _HEALTH[name] = TaskHealth(name=name, kind="consumer")
    return h


def register_periodic(name: str, interval_s: float, *,
                      first_due_s: float = 0.0,
                      stale_after_s: float | None = None) -> None:
    """Declare a loop that should finish a pass every ``interval_s``.

    ``first_due_s`` is its initial delay (many loops wait for startup), so
    staleness counts from when the first pass was due, not from boot.

    ``stale_after_s`` is for a loop whose single pass can honestly take
    longer than three of its intervals: it is stale only after this long.
    A pass in progress has not failed, and an alert for it would be false.
    """
    _HEALTH[name] = TaskHealth(
        name=name, kind="periodic", interval_s=float(interval_s),
        first_due_mono=_monotonic() + float(first_due_s),
        stale_after_s=None if stale_after_s is None else float(stale_after_s),
    )


def mark_success(name: str) -> None:
    """Record a completed pass. Cheap enough to call every pass."""
    h = _HEALTH.get(name)
    if h is None:
        return
    h.last_success_mono = _monotonic()
    h.last_success_wall = time.time()


def task_health(now_mono: float | None = None) -> list[dict]:
    """Every registered task, with ``up`` and, when down, why."""
    now = _monotonic() if now_mono is None else now_mono
    out = []
    for h in sorted(_HEALTH.values(), key=lambda x: x.name):
        up, reason = True, None
        stalled_for = None
        recent = 0
        if h.kind == "periodic":
            since = h.last_success_mono or h.first_due_mono or now
            limit = max(STALE_AFTER_INTERVALS * (h.interval_s or 0),
                        STALE_FLOOR_SECONDS, h.stale_after_s or 0.0)
            if now - since > limit:
                up = False
                stalled_for = now - since
                reason = (
                    f"no completed pass for {int(stalled_for)} s "
                    f"(expected every {int(h.interval_s or 0)} s)"
                )
        else:
            recent = sum(1 for t in h.restart_times
                         if now - t <= RESTART_WINDOW_SECONDS)
            if recent >= RESTART_ALARM_COUNT:
                up = False
                reason = f"restarted {recent} times in the last hour"
        out.append({
            "name": h.name,
            "kind": h.kind,
            "up": up,
            "reason": reason,
            "state": h.state if h.kind == "consumer" else None,
            "restarts": h.restarts,
            "recent_restarts": recent,
            "interval_s": h.interval_s,
            "stalled_for_s": stalled_for,
            "last_success": h.last_success_wall,
        })
    return out


def reset_health_for_tests() -> None:
    _HEALTH.clear()
