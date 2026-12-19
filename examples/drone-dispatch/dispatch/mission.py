# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""One dispatch, from a guard's yes to the drone back on the ground.

Pure: telemetry and a clock go in, the commands to send come out, so
every path is tested without a vehicle. The app sends goals and the
autopilot flies: take-off, obstacle handling, its own geofence, battery
and link failsafes, and the landing are the autopilot's.

    idle → arming → climbing → enroute → on_scene → returning → idle
                                  │          │
                                  └─ holding ┘      (a person says hold)

What ends a dispatch early, always toward home:

* **recall** by a person, at any moment;
* the **battery** falling to ``rtl_battery_pct``;
* the time on scene reaching ``on_scene_max_s``;
* the time since take-off reaching ``max_mission_s``, however many points
  it was sent on to;
* a step not happening in its time (cannot arm, does not climb, does
  not reach the point within ``enroute_timeout_s``);
* the position or the battery level no longer arriving, though the
  heartbeat is.

An event a person must hear about (anything that went wrong, a pilot
taking over, a return the autopilot has not taken up after
``RETURN_GRACE_S``) is marked in ``bad``; the app raises those loudly.

**Heights.** A leg is flown at the cruise height, or at the point's own
height when that is higher; the point's height is taken only once the
drone is over it. A drone sent on from a low point climbs where it is
before it leaves.

**A pilot outranks the app.** When the flight mode changes to anything
the app did not ask for (a pilot's switch, a ground station, a
failsafe), the app stops sending and only watches until the vehicle is
disarmed. It never fights for the vehicle. That holds on the way home
too: once the app has asked for the return, any mode that is neither the
one it was steering in nor one of the autopilot's ways home is a pilot's.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .geo import Point, distance_m
from .telemetry import Telemetry

IDLE, ARMING, CLIMBING, ENROUTE, ON_SCENE, HOLDING, RETURNING, PILOT = (
    "idle", "arming", "climbing", "enroute", "on_scene", "holding", "returning", "pilot")
#: Phases in which the app is steering a vehicle that is off the ground.
AIRBORNE = (CLIMBING, ENROUTE, ON_SCENE, HOLDING)
#: The autopilot's own ways home: seeing one means "returning", whoever chose it.
HOMEWARD_MODES = ("RTL", "SMART_RTL", "LAND", "AUTO_RTL")
GUIDED = "GUIDED"
#: After a dispatch is cancelled before take-off, how long a late "armed"
#: is still answered with a disarm: the arm command may already be on its way.
CANCEL_WATCH_S = 10.0
#: A return the autopilot has not taken up after this long is said out loud.
RETURN_GRACE_S = 15.0


def lim_low(limits: Limits) -> float:
    """At or above this the drone counts as at its cruise height."""
    return limits.cruise_alt_m * 0.9


class Refused(ValueError):
    """A dispatch that must not start, with the reason an operator reads."""


# ── What the mission asks the link to send ──────────────────────────


@dataclass(frozen=True)
class SetMode:
    name: str


@dataclass(frozen=True)
class Arm:
    pass


@dataclass(frozen=True)
class Disarm:
    pass


@dataclass(frozen=True)
class Takeoff:
    alt_m: float


@dataclass(frozen=True)
class Goto:
    lat: float
    lon: float
    alt_m: float


Command = SetMode | Arm | Disarm | Takeoff | Goto


@dataclass
class Limits:
    cruise_alt_m: float = 30.0        # height above home on the way, and on scene unless the point has its own
    max_range_m: float = 1000.0       # a target further from home than this is refused
    min_battery_pct: int = 50         # below it no dispatch starts
    rtl_battery_pct: int = 30         # at it the drone is sent home
    arrive_radius_m: float = 5.0      # this close to the point counts as there
    on_scene_max_s: float = 300.0     # then home, unless recalled sooner
    max_mission_s: float = 1200.0     # from take-off; then home, whatever it was sent on to since
    require_fence: bool = True        # no dispatch while the vehicle's own geofence is off
    enroute_timeout_s: float = 300.0  # not at the point after this long on the way: home
    position_timeout_s: float = 10.0  # no position for this long while steering: home
    arm_timeout_s: float = 90.0       # pre-arm checks take a while after power-on
    climb_timeout_s: float = 60.0
    link_timeout_s: float = 5.0       # no message for this long: the link is down
    resend_s: float = 3.0             # a command not yet seen to work is sent again


@dataclass
class Mission:
    limits: Limits = field(default_factory=Limits)
    phase: str = IDLE
    target: Point | None = None
    home: tuple[float, float] | None = None
    by: str = ""
    reason: str = ""                  # why it is going home, or why it stopped
    started_at: float | None = None
    phase_at: float = 0.0
    events: list[tuple[float, str, str]] = field(default_factory=list)   # (t, phase, note)
    bad: set[int] = field(default_factory=set)       # which events (by index) a person must hear about
    return_stuck: bool = False                       # asked to come home and has not taken it up
    _sent_at: float = -1e9
    _cancel_until: float | None = None                 # a dispatch cancelled before take-off: disarm until then
    _homeward_seen: bool = False                       # the autopilot has taken up the return
    _hold_at: tuple[float, float, float] | None = None  # lat, lon, height of a hold
    _airborne_at: float | None = None                  # when it armed: max_mission_s counts from here
    _climb_from: tuple[float, float] | None = None     # sent on from below the cruise height: climb here first

    # ── what a person asks for ────────────────────────────────────

    def check(self, tel: Telemetry, point: Point, now: float) -> None:
        """Raise :class:`Refused` unless a dispatch to ``point`` may start now."""
        lim = self.limits
        if self.phase in (ARMING, CLIMBING, RETURNING, PILOT):
            raise Refused(f"the drone is busy ({self.phase})")
        if not tel.fresh(now, lim.link_timeout_s):
            raise Refused("no contact with the drone")
        if not tel.is_ardupilot:
            raise Refused("the vehicle on this link does not run ArduPilot, the only autopilot "
                          "this app can command")
        if not tel.is_multicopter:
            raise Refused("the vehicle on this link is not a multicopter")
        if tel.adopted and tel.others:
            raise Refused("several vehicles are on this link; set vehicle.system_id to say "
                          "which one this app commands")
        if tel.fix < 3 or tel.at is None:
            raise Refused("the drone has no GPS fix")
        if not tel.position_fresh(now, lim.position_timeout_s):
            raise Refused("the drone has stopped reporting its position")
        if tel.battery_pct is None:
            raise Refused("the drone reports no battery level, so it could not be called "
                          "home on a low one")
        if tel.battery_pct < lim.min_battery_pct:
            raise Refused(f"battery at {tel.battery_pct} %, {lim.min_battery_pct} % needed")
        if lim.require_fence:
            fence = tel.params.get("FENCE_ENABLE")
            if fence is None:
                raise Refused("the drone has not reported whether its geofence is on")
            if not fence:
                raise Refused("the drone's own geofence is off (FENCE_ENABLE is 0); turn it on "
                              "in the autopilot")
        home = self.home if self.phase != IDLE and self.home else tel.at
        far = distance_m(home, point.at)
        if far > lim.max_range_m:
            raise Refused(f"{point.name} is {far:.0f} m from home; the limit is "
                          f"{lim.max_range_m:.0f} m")
        p = tel.params
        if p.get("FENCE_ENABLE"):
            # The autopilot ignores a goal outside its fence without a word
            # (seen on the simulator: the drone just stays where it is), so
            # such a point is refused here, with the reason.
            kinds = int(p.get("FENCE_TYPE", 3))        # 1 = height, 2 = circle; unreported: both
            margin = p.get("FENCE_MARGIN", 0.0)
            radius, top = p.get("FENCE_RADIUS"), p.get("FENCE_ALT_MAX")
            if kinds & 2 and radius is not None and far > radius - margin:
                raise Refused(f"{point.name} is {far:.0f} m from home, outside the drone's own "
                              f"geofence (radius {radius:.0f} m)")
            height = max(lim.cruise_alt_m, point.alt_m or lim.cruise_alt_m)
            if kinds & 1 and top is not None and height > top - margin:
                raise Refused(f"the way to {point.name} is flown at {height:.0f} m, above the "
                              f"drone's own geofence (height {top:.0f} m)")
        if self.phase == IDLE and tel.armed:
            raise Refused("the drone is already armed by someone else")

    def dispatch(self, tel: Telemetry, point: Point, by: str, now: float) -> str:
        """Start a dispatch, or send a drone that is already out to a new
        point. Returns "dispatched" or "retargeted"."""
        self.check(tel, point, now)
        if self.phase in (ENROUTE, ON_SCENE, HOLDING):
            self.target, self.by = point, by
            low = (tel.rel_alt_m or 0.0) < lim_low(self.limits)
            self._climb_from = tel.at if low else None
            self._enter(ENROUTE, now, f"retargeted to {point.name} by {by}")
            return "retargeted"
        self.target, self.by, self.reason = point, by, ""
        self._cancel_until = self._airborne_at = self._climb_from = None
        self.home, self.started_at, self.events, self.bad = tel.at, now, [], set()
        self._enter(ARMING, now, f"dispatch to {point.name} approved by {by}")
        return "dispatched"

    def recall(self, by: str, now: float) -> bool:
        """Home, now. True when there was something to recall."""
        if self.phase == ARMING:
            self.reason = f"cancelled by {by}"
            self._enter(IDLE, now, self.reason)
            self._cancel_until = now + CANCEL_WATCH_S
            return True
        if self.phase in AIRBORNE:
            self._head_home(now, f"recalled by {by}")   # the next step sends it
            return True
        return False

    def hold(self, tel: Telemetry, by: str, now: float) -> bool:
        """Stop where it is and wait. True when it was on its way or on scene."""
        if self.phase not in (ENROUTE, ON_SCENE) or tel.at is None:
            return False
        self._hold_at = (*tel.at, tel.rel_alt_m or self.limits.cruise_alt_m)
        self._enter(HOLDING, now, f"held by {by}")
        return True

    # ── what the clock and the telemetry decide ───────────────────

    def step(self, tel: Telemetry, now: float) -> list[Command]:
        """The commands to send now. Called a few times a second."""
        lim = self.limits
        if self.phase == IDLE:
            if self._cancel_until is None:
                return []
            if now > self._cancel_until:
                self._cancel_until = None
                return []
            # The arm command may have been on its way when the person cancelled.
            return self._resend(now, [Disarm()]) if tel.armed else []

        if self.phase == PILOT:
            if not tel.armed:
                self._enter(IDLE, now, "landed under the pilot")
            return []
        if self.phase == RETURNING:
            if not tel.armed:
                self._enter(IDLE, now, "landed")
                return []
            if tel.mode in HOMEWARD_MODES:
                self._homeward_seen, self.return_stuck = True, False
                return []
            if tel.mode == GUIDED and not self._homeward_seen:
                if not self.return_stuck and now - self.phase_at > RETURN_GRACE_S:
                    # Still asked for, every few seconds; but a person must know it is not coming.
                    self.return_stuck = True
                    self._note(now, "the drone has not taken up the return and is still "
                                    "where it was; a pilot is needed", bad=True)
                return self._resend(now, [SetMode("RTL")])     # not taken up yet: asked again
            # Neither the mode it was steering in nor a way home: a person chose it.
            self.reason, self.return_stuck = f"a pilot took over on the way home ({tel.mode})", False
            self._enter(PILOT, now, self.reason, bad=True)
            return []

        if not tel.fresh(now, lim.link_timeout_s):
            return []                       # nothing can be sent; the autopilot's failsafe acts

        if self.phase == ARMING:
            if now - self.phase_at > lim.arm_timeout_s:
                why = tel.texts[-1] if tel.texts else "no reason given"
                self.reason = f"could not arm: {why}"
                self._enter(IDLE, now, self.reason, bad=True)
                self._cancel_until = now + CANCEL_WATCH_S       # the last arm command may still land
                return [Disarm()] if tel.armed else []
            if tel.mode != GUIDED:
                return self._resend(now, [SetMode(GUIDED)])
            if not tel.armed:
                return self._resend(now, [Arm()])
            self._airborne_at = now
            self._enter(CLIMBING, now, "armed")

        # From here the vehicle is armed and the app is steering it.
        if not tel.armed:
            self.reason = "disarmed"
            self._enter(IDLE, now, "the drone disarmed", bad=True)
            return []
        if tel.mode in HOMEWARD_MODES:
            self.reason = self.reason or f"the autopilot went to {tel.mode}"
            self._homeward_seen = True
            self._enter(RETURNING, now, self.reason, bad=True)
            return []
        if tel.mode != GUIDED:
            self.reason = f"a pilot took over ({tel.mode})"
            self._enter(PILOT, now, self.reason, bad=True)
            return []
        if tel.battery_pct is None:
            return self._go_home(now, "the drone stopped reporting its battery")
        if tel.battery_pct <= lim.rtl_battery_pct:
            return self._go_home(now, f"battery at {tel.battery_pct} %")
        if not tel.position_fresh(now, lim.position_timeout_s):
            return self._go_home(now, "the drone stopped reporting its position")
        if self._airborne_at is not None and now - self._airborne_at >= lim.max_mission_s:
            return self._go_home(now, "its time out is up", bad=False)

        # The point's own height is for over the point. The leg is never
        # flown below the cruise height: what is between here and there
        # was not surveyed.
        scene_alt = (self.target.alt_m if self.target and self.target.alt_m else lim.cruise_alt_m)
        leg_alt = max(lim.cruise_alt_m, scene_alt)
        if self.phase == CLIMBING:
            if (tel.rel_alt_m or 0.0) >= lim_low(lim):
                self._enter(ENROUTE, now, f"at {tel.rel_alt_m:.0f} m, flying to {self.target.name}")
            elif now - self.phase_at > lim.climb_timeout_s:
                return self._go_home(now, "did not reach its height")
            elif (tel.rel_alt_m or 0.0) < 1.0:
                # Asked again only while it is still on the ground: a
                # take-off under way is not interrupted.
                return self._resend(now, [Takeoff(lim.cruise_alt_m)])
        if self.phase == ENROUTE:
            if tel.at is not None and distance_m(tel.at, self.target.at) <= lim.arrive_radius_m:
                self._enter(ON_SCENE, now, f"over {self.target.name}")
            elif now - self.phase_at > lim.enroute_timeout_s:
                return self._go_home(now, f"did not reach {self.target.name} in time")
            elif self._climb_from is not None and (tel.rel_alt_m or 0.0) < lim_low(lim):
                # Sent on from a low point: up first, where it is, then across.
                return self._resend(now, [Goto(*self._climb_from, leg_alt)])
            else:
                if self._climb_from is not None:
                    self._climb_from, self._sent_at = None, -1e9     # at its height: leave now
                return self._resend(now, [Goto(self.target.lat, self.target.lon, leg_alt)])
        if self.phase in (ON_SCENE, HOLDING):
            if now - self.phase_at >= lim.on_scene_max_s:
                return self._go_home(now, "time on scene is up", bad=False)
            if self.phase == HOLDING:
                return self._resend(now, [Goto(*self._hold_at)])
            if scene_alt != leg_alt:
                # Over the point: now down to the height surveyed for it.
                return self._resend(now, [Goto(self.target.lat, self.target.lon, scene_alt)])
        return []

    # ── reading it ────────────────────────────────────────────────

    def distance_to_target_m(self, tel: Telemetry) -> float | None:
        if self.target is None or tel.at is None or self.phase == IDLE:
            return None
        return distance_m(tel.at, self.target.at)

    # ── inside ────────────────────────────────────────────────────

    def _note(self, now: float, note: str, *, bad: bool = False) -> None:
        if bad:
            self.bad.add(len(self.events))
        self.events.append((now, self.phase, note))

    def _enter(self, phase: str, now: float, note: str, *, bad: bool = False) -> None:
        self.phase, self.phase_at, self._sent_at = phase, now, -1e9
        if phase != RETURNING:
            self.return_stuck = False
        self._note(now, note, bad=bad)

    def _head_home(self, now: float, why: str, *, bad: bool = False) -> None:
        self.reason, self._homeward_seen, self.return_stuck = why, False, False
        self._enter(RETURNING, now, why, bad=bad)

    def _go_home(self, now: float, why: str, *, bad: bool = True) -> list[Command]:
        """Home, for a reason the app found. Anything but the planned end of
        the time on scene is something a person must hear about."""
        self._head_home(now, why, bad=bad)
        return self._resend(now, [SetMode("RTL")])

    def _resend(self, now: float, commands: list[Command]) -> list[Command]:
        if now - self._sent_at < self.limits.resend_s:
            return []
        self._sent_at = now
        return commands
