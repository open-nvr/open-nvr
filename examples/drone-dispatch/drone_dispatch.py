# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drone Dispatch: a guard says yes, and a drone goes to where the alert is.

A fixed camera raises an alert. A workflow asks a person ("Send the drone
to the pool?"), and on yes calls this app's ``dispatch`` action. The app
arms the drone, takes it to the cruise height, flies it to the point
surveyed for that camera, holds it there, and brings it home: on a
recall, on low battery, or when its time on scene or its time out is up.

    alert ──► workflow: ask a person ──yes──► app action  dispatch {camera}
                                                   │
                                  MAVLink goals ◄──┘──► alerts: dispatched, on scene, home

The app sends goals; the autopilot flies. Nothing here starts a flight on
an alert alone: ``dispatch`` is declared ``confirm=True``, so the workflow
safety rule lets it follow only a person's reply or a plain rule
(open-nvr docs/WORKFLOWS.md, section 4). ``recall`` and ``hold`` need no
confirmation: stopping must never wait for one.

Where the drone is, for the timeline and the mission report, comes from
open-nvr's MAVLink bridge on a second link to the same vehicle; this app
reads only what it needs to steer.

Run:
    python drone_dispatch.py --config config.yml
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import queue
import signal
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

os.environ.setdefault("MAVLINK20", "1")    # MAVLink 2 messages and dialect

from opennvr_app_sdk import Action, AppManifest, ContractApp, Param  # noqa: E402
from opennvr_app_sdk.config import load_yaml  # noqa: E402
from opennvr_app_sdk.nats_loop import NatsSubscriberMixin  # noqa: E402
from opennvr_app_sdk.tier0 import TIER0_SUBJECT_PREFIX  # noqa: E402

from dispatch import commands  # noqa: E402
from dispatch.geo import Point, camera_handle, distance_m, find_point  # noqa: E402
from dispatch.ground import Ground, Spot  # noqa: E402
from dispatch.mission import (  # noqa: E402
    ARMING,
    CLIMBING,
    ENROUTE,
    IDLE,
    ON_SCENE,
    Limits,
    Mission,
    Refused,
)
from dispatch.sightings import Seen, Sightings, track_key  # noqa: E402
from dispatch.telemetry import Telemetry  # noqa: E402

logger = logging.getLogger("drone-dispatch")

#: What the mission is built from: HEARTBEAT comes anyway; these are asked for.
STREAMED = (33, 24, 1)                  # GLOBAL_POSITION_INT, GPS_RAW_INT, SYS_STATUS
STREAM_REQUEST_EVERY_S = 30.0
#: The vehicle's own failsafes, read (never written) so that "set those on
#: the vehicle" is checked: the geofence, what a low battery and a lost
#: link do, and the height it comes home at. A name this firmware does not
#: have gets no answer and reads as "not reported".
FAILSAFE_PARAMS = ("FENCE_ENABLE", "FENCE_TYPE", "FENCE_RADIUS", "FENCE_ALT_MAX", "FENCE_MARGIN",
                   "BATT_FS_LOW_ACT", "FS_GCS_ENABLE", "RTL_ALT", "RTL_ALT_M",
                   "SYSID_MYGCS", "MAV_GCS_SYSID")
#: The ones a dispatch is refused without. One lost answer on a radio link
#: must not cost 30 seconds, so these are asked for again sooner.
NEEDED_PARAMS = ("FENCE_ENABLE", "FENCE_TYPE", "FENCE_RADIUS", "FENCE_ALT_MAX")
PX4_FAILSAFE_PARAMS = ("GF_ACTION", "GF_MAX_HOR_DIST", "GF_MAX_VER_DIST", "COM_LOW_BAT_ACT",
                       "NAV_DLL_ACT", "RTL_RETURN_ALT")
PX4_NEEDED_PARAMS = PX4_FAILSAFE_PARAMS[:3]
PARAM_RETRY_EVERY_S = 5.0
STEP_EVERY_S = 0.5
#: The app says "I am here" to the autopilot this often, as a ground station
#: does. The autopilot's link failsafe (FS_GCS_ENABLE) watches for it: when
#: the app or its link dies in flight, the autopilot comes home by itself.
HEARTBEAT_EVERY_S = 1.0
#: The MAVLink system id the app speaks as. The autopilot's failsafe watches
#: one ground-station id only (SYSID_MYGCS, MAV_GCS_SYSID on newer firmware).
DEFAULT_APP_SYSTEM_ID = 253
#: Alerts wait here for the bus; the link thread never waits for it.
ALERT_QUEUE = 200
#: A drone seen armed in the steering mode with no dispatch known, for this
#: long, is said out loud once (the app restarted during a flight).
ORPHAN_AFTER_S = 3.0
#: A slow multicopter cruise. The leg's time limit must cover the range at this speed.
SLOW_CRUISE_MPS = 5.0
#: A followed person who moved less than this is where the drone was sent.
FOLLOW_STEP_M = 3.0
#: Not seen for this long: the person is out of sight.
LOST_AFTER_S = 5.0
#: Nobody runs faster than this. A track that moves further between two looks
#: (beyond what the projection may be off by) has passed to somebody else.
RUN_MPS = 10.0
JUMP_SLACK_M = 8.0
#: A phase in which the drone may keep after the person it was sent to.
FOLLOWS_IN = (ARMING, CLIMBING, ENROUTE, ON_SCENE)
#: A surveyed spot further than this from its camera's point is a typing mistake.
GROUND_MAX_M = 1000.0

MANIFEST = AppManifest(
    id="drone-dispatch",
    name="Drone Dispatch",
    version="0.1.0",
    category="integration",
    summary=(
        "After a guard says yes, sends a drone to the place an alert came from, "
        "holds it there and brings it home. The app sends goals; the autopilot flies."
    ),
    requires_tasks=[],
    params=[
        Param("vehicle", dict, default={},
              description="{name, connection, system_id?, baud?, app_system_id?}. An ArduPilot or PX4 "
                          "multicopter. connection as pymavlink names it, e.g. "
                          "udpin:0.0.0.0:14551 or tcp:sitl:5762. system_id is needed when the "
                          "link carries more than one vehicle. app_system_id (default 253) is "
                          "the id this app speaks as: set the autopilot's SYSID_MYGCS to it so "
                          "its link failsafe watches this app."),
        Param("points", list, default=[],
              description="One per fixed camera: {camera, name, lat, lon, alt_m?, ground?, "
                          "follow?}: the surveyed place the drone is sent when that camera "
                          "alerts. ground is 4 or more {image: [x, y], lat, lon}, spots known "
                          "in the picture (fractions of the frame from the top left) and on "
                          "the ground: with them the drone is sent to the person instead. "
                          "follow: true lets it keep after that person without asking again."),
        Param("limits", dict, default={},
              description="cruise_alt_m, max_range_m, min_battery_pct, rtl_battery_pct, "
                          "arrive_radius_m, on_scene_max_s, enroute_timeout_s, max_mission_s, "
                          "follow_radius_m, require_fence."),
        Param("dry_run", bool, default=False,
              description="Decide and log every command, send none."),
    ],
    actions=[
        Action("dispatch", "Send the drone",
               params=[Param("camera", str, default="",
                             description="The camera that raised the alert: its id, "
                                         "cam3, or its name."),
                       Param("track_id", str, default="",
                             description="The alert's track, on a camera with a surveyed "
                                         "ground: go to that person.")],
               description="Arms, takes off and flies to that camera's surveyed point, or to "
                           "the person where the camera's ground is surveyed. "
                           "A drone already out is sent to the new point.",
               confirm=True),
        Action("recall", "Bring it home",
               description="Home, now. Works at any moment of a dispatch."),
        Action("hold", "Hold here",
               description="Stops where it is and waits, until recalled or its time is up."),
    ],
    emits=[],
    camera_picker=False,
)


# ── Config ─────────────────────────────────────────────────────────


@dataclass
class VehicleConfig:
    name: str
    connection: str
    system_id: int | None = None
    baud: int = 57600
    app_system_id: int = DEFAULT_APP_SYSTEM_ID


@dataclass
class AppConfig:
    vehicle: VehicleConfig
    points: list[Point] = field(default_factory=list)
    limits: Limits = field(default_factory=Limits)
    dry_run: bool = False
    nats_url: str | None = None
    nats_token: str | None = None
    log_path: str | None = None
    contract_port: int | None = None
    opennvr_url: str | None = None
    grounds: dict[str, Ground] = field(default_factory=dict)   # by camera: pixel to ground
    follow: frozenset[str] = frozenset()                       # cameras whose person is followed


def _number(raw: dict, key: str, low: float, high: float) -> float:
    if raw.get(key) is None:
        raise ValueError(f"config: {key} is missing")
    try:
        value = float(raw[key])
    except (TypeError, ValueError):
        raise ValueError(f"config: {key} must be a number") from None
    if not low <= value <= high:
        raise ValueError(f"config: {key} is between {low:g} and {high:g}")
    return value


def _parse_ground(raw: Any, point: Point, where: str) -> Ground:
    if not isinstance(raw, list):
        raise ValueError(f"{where} is a list of {{image: [x, y], lat, lon}}")  # noqa: TRY004
    spots = []
    for i, s in enumerate(raw):
        image = s.get("image") if isinstance(s, dict) else None
        if not isinstance(image, list) or len(image) != 2:
            raise ValueError(f"{where}[{i}] is {{image: [x, y], lat, lon}}")
        u, v = (_number({"image": x}, "image", 0, 1) for x in image)
        spots.append(Spot(u, v, _number(s, "lat", -90, 90), _number(s, "lon", -180, 180)))
        if distance_m((spots[-1].lat, spots[-1].lon), point.at) > GROUND_MAX_M:
            raise ValueError(f"{where}[{i}] is more than {GROUND_MAX_M:.0f} m from {point.name}")
    try:
        return Ground(spots)
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from None


def parse_config(raw: dict[str, Any]) -> AppConfig:
    """The config as the app uses it; ``ValueError`` on anything malformed."""
    v = raw.get("vehicle") or {}
    if not isinstance(v, dict):
        raise ValueError("config: 'vehicle' is a mapping with name and connection")  # noqa: TRY004
    name, conn = str(v.get("name") or "").strip(), str(v.get("connection") or "").strip()
    if not name or not conn:
        raise ValueError("config: 'vehicle' needs name and connection")
    try:
        vehicle = VehicleConfig(
            name=name, connection=conn, baud=int(v.get("baud", 57600)),
            system_id=int(v["system_id"]) if v.get("system_id") is not None else None,
            app_system_id=int(v.get("app_system_id", DEFAULT_APP_SYSTEM_ID)))
    except (TypeError, ValueError):
        raise ValueError("config: vehicle.baud, system_id and app_system_id are whole "
                         "numbers") from None
    if not 1 <= vehicle.app_system_id <= 255:
        raise ValueError("config: vehicle.app_system_id is between 1 and 255")
    if vehicle.app_system_id == vehicle.system_id:
        raise ValueError("config: vehicle.app_system_id must differ from the vehicle's system_id")

    points, seen, grounds, follow = [], set(), {}, set()
    for i, p in enumerate(raw.get("points") or []):
        if not isinstance(p, dict):
            raise ValueError(f"config: points[{i}] must be a mapping")  # noqa: TRY004
        handle = camera_handle(p.get("camera"))
        if handle is None:
            raise ValueError(f"config: points[{i}].camera is a camera id such as 3 or cam3")
        if handle in seen:
            raise ValueError(f"config: two points are for {handle}")
        seen.add(handle)
        lat, lon = _number(p, "lat", -90, 90), _number(p, "lon", -180, 180)
        alt = _number(p, "alt_m", 2, 120) if p.get("alt_m") is not None else None
        points.append(Point(camera=handle, name=str(p.get("name") or handle), lat=lat, lon=lon,
                            alt_m=alt))
        if p.get("ground") is not None:
            grounds[handle] = _parse_ground(p["ground"], points[-1], f"config: points[{i}].ground")
        if not isinstance(p.get("follow", False), bool):
            raise ValueError(f"config: points[{i}].follow is true or false")
        if p.get("follow"):
            if handle not in grounds:
                raise ValueError(f"config: points[{i}].follow needs that point's 'ground'")
            follow.add(handle)
    if grounds and not (raw.get("nats_url") or raw.get("opennvr_url")):
        raise ValueError("config: a point's 'ground' needs nats_url: where people are comes "
                         "from the live detections on OpenNVR's bus")
    if not points:
        raise ValueError("config: 'points' must list at least one camera's point")

    lim, given = Limits(), raw.get("limits") or {}
    ranges = {"cruise_alt_m": (2, 120), "max_range_m": (10, 20_000),
              "min_battery_pct": (0, 100), "rtl_battery_pct": (0, 100),
              "arrive_radius_m": (1, 100), "on_scene_max_s": (10, 3600),
              "enroute_timeout_s": (30, 7200), "max_mission_s": (60, 14_400),
              "follow_radius_m": (5, 500)}
    for key in given:
        if key == "require_fence":
            if not isinstance(given[key], bool):
                raise ValueError("config: limits.require_fence is true or false")
            lim.require_fence = given[key]
            continue
        if key not in ranges:
            raise ValueError(f"config: limits.{key} is not a limit "
                             f"({', '.join(ranges)}, require_fence)")
        value = _number(given, key, *ranges[key])
        setattr(lim, key, int(value) if key.endswith("_pct") else value)
    if lim.rtl_battery_pct >= lim.min_battery_pct:
        raise ValueError("config: limits.rtl_battery_pct must be below min_battery_pct")
    needed = lim.max_range_m / SLOW_CRUISE_MPS
    if lim.enroute_timeout_s < needed:
        raise ValueError(f"config: limits.max_range_m of {lim.max_range_m:g} m needs "
                         f"enroute_timeout_s of at least {needed:.0f} (the leg out at "
                         f"{SLOW_CRUISE_MPS:g} m/s); every dispatch that far would turn back")

    shortest = needed + lim.on_scene_max_s
    if lim.max_mission_s < shortest:
        raise ValueError(f"config: limits.max_mission_s must be at least {shortest:.0f} (the leg "
                         f"out to max_range_m plus on_scene_max_s); a dispatch that far would "
                         f"be called home before its time on scene is up")

    if raw.get("payload"):
        raise ValueError("config: 'payload' is not supported: this app switches no output")
    return AppConfig(
        vehicle=vehicle, points=points, limits=lim,
        dry_run=bool(raw.get("dry_run", False)),
        nats_url=str(raw.get("nats_url") or "").strip() or None,
        nats_token=str(raw["nats_token"]) if raw.get("nats_token") else None,
        log_path=str(raw["log_path"]) if raw.get("log_path") else None,
        contract_port=raw.get("contract_port"), opennvr_url=raw.get("opennvr_url"),
        grounds=grounds, follow=frozenset(follow))


def load_config(path: str) -> AppConfig:
    return parse_config(load_yaml(path))


# ── The app ────────────────────────────────────────────────────────


@dataclass
class Following:
    """The person the drone was sent to, while it keeps after them."""

    point: Point                    # the surveyed point of the camera that sees them
    last: Seen                      # where they were at the last look
    in_sight: bool = True
    told: set[str] = field(default_factory=set)     # what has been said once already


class DroneDispatch(NatsSubscriberMixin, ContractApp):
    """One link thread reads the vehicle, steps the mission and sends what
    it asks for. Actions arrive on the contract server's thread and only
    change the mission; the link thread does the sending."""

    manifest = MANIFEST

    def __init__(self, config: AppConfig, alerts: Any = None, link: Any = None,
                 clock=time.monotonic) -> None:
        self._alerts = alerts
        self._link = link               # a test's or the demo's own link
        self._clock = clock
        super().__init__(config)

    def setup(self) -> None:
        self.tel = Telemetry(system_id=self.cfg.vehicle.system_id)
        self.mission = Mission(limits=self.cfg.limits)
        self.sightings = Sightings(self.cfg.grounds)
        for camera, ground in self.cfg.grounds.items():
            logger.info("%s: ground surveyed, largest error between the spots %.1f m "
                        "(always 0 with 4 spots)", camera, ground.error_m)
        self._following: Following | None = None
        self.sent: list[str] = []       # the last commands, as text, for /state
        self.history: list[dict[str, Any]] = []
        self._told = 0                  # mission events already announced
        self._lock = threading.Lock()
        self._halt = threading.Event()
        self._thread: threading.Thread | None = None
        self._orphan_since: float | None = None     # armed in GUIDED with no dispatch known
        self._orphan_told = False
        self._outbox: queue.Queue = queue.Queue(maxsize=ALERT_QUEUE)
        self._alert_thread: threading.Thread | None = None
        if self._alerts is not None:
            self._alert_thread = threading.Thread(target=self._send_alerts, name="drone-alerts",
                                                  daemon=True)
            self._alert_thread.start()

    # ── actions ───────────────────────────────────────────────────

    def on_action(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        # Who asked: the signed-in person core forwarded with the call; a
        # workflow or a script names itself in the params; else "operator".
        user = self.current_user
        by = str((user.username if user is not None else "")
                 or params.get("_actor") or params.get("by") or "operator")
        now = self._clock()
        with self._lock:
            if name == "dispatch":
                point = find_point(self.cfg.points, params.get("camera", ""))
                if point is None:
                    known = ", ".join(f"{p.name} ({p.camera})" for p in self.cfg.points)
                    return {"ok": False, "error": f"no point is set for camera "
                                                  f"{params.get('camera')!r}. Points: {known}"}
                place, seen, why = self._aim(point, params.get("track_id"), now)
                try:
                    what = self.mission.dispatch(self.tel, place, by, now)
                except Refused as exc:
                    logger.warning("dispatch to %s refused: %s", point.name, exc)
                    return {"ok": False, "error": f"Not sent: {exc}."}
                if what == "dispatched":
                    self._told = 0          # a new dispatch: its events start over
                self._following = (Following(point, seen)
                                   if seen and point.camera in self.cfg.follow else None)
                out = {"ok": True, "result": what, "to": place.name, "phase": self.mission.phase}
                if why:
                    # Which of the two it was, and why: never left to be guessed.
                    self.mission.note(now, why)
                    out["aim"] = why
                return out
            if name == "recall":
                contact = self.tel.fresh(now, self.cfg.limits.link_timeout_s)
                done = self.mission.recall(by, now, self.tel)
                if done and self.mission.phase != IDLE:
                    self._told = min(self._told, len(self.mission.events) - 1)
                out = {"ok": True, "result": "recalled" if done else "nothing to recall",
                       "phase": self.mission.phase, "contact": contact}
                if not contact:
                    # Said, never hidden: a "recalled" the drone has not heard is not a recall.
                    out["warning"] = ("There is no contact with the drone. The return is sent "
                                      "again every few seconds until it answers."
                                      if done and self.mission.phase != IDLE else
                                      "There is no contact with the drone, so the app cannot "
                                      "tell whether it is in the air.")
                    if done and self.mission.phase != IDLE:
                        out["result"] = "recall not delivered yet"
                return out
            if name == "hold":
                if not self.mission.hold(self.tel, by, now):
                    return {"ok": False, "error": "The drone is not on its way or on scene."}
                return {"ok": True, "result": "holding", "phase": self.mission.phase}
        raise KeyError(name)

    # ── the person, not the point ─────────────────────────────────

    def _aim(self, point: Point, wanted: Any, now: float) -> tuple[Point, Seen | None, str]:
        """Where a dispatch to ``point`` goes: to the person the camera saw,
        when it is known who and where, and to the surveyed point otherwise.
        With the sighting, and the reason in words (empty for a camera
        whose ground is not surveyed). Never a guess between two people."""
        if point.camera not in self.cfg.grounds:
            return point, None, ""
        track = track_key(wanted)
        seen, why = None, ""
        if track is not None:
            seen = self.sightings.last(point.camera, track, now)
            why = "the alert's person was not seen on the surveyed ground"
        else:
            people = self.sightings.in_view(point.camera, now)
            seen = people[0] if len(people) == 1 else None
            why = (f"{len(people)} people are in view and the alert does not say which"
                   if people else "nobody is in view on the surveyed ground")
        if seen is None:
            if not self.bus_status()["connected"]:
                why = "the live detections are not arriving"
            return point, None, f"going to the surveyed point: {why}"
        place, off = self._person_at(point, seen.at), distance_m(seen.at, point.at)
        if off > self.cfg.limits.follow_radius_m:
            return point, None, (f"going to the surveyed point: the person is {off:.0f} m from it, "
                                 f"the limit is {self.cfg.limits.follow_radius_m:.0f} m")
        try:
            self.mission.reachable(self.tel, place)
        except Refused as exc:
            return point, None, f"going to the surveyed point: {exc}"
        return place, seen, (f"going to the person, seen {now - seen.t:.0f} s ago "
                             f"{off:.0f} m from the surveyed point")

    def _person_at(self, point: Point, at: tuple[float, float]) -> Point:
        # A height below the cruise height was surveyed for the point alone,
        # not for wherever the person is.
        high = point.alt_m if point.alt_m and point.alt_m > self.cfg.limits.cruise_alt_m else None
        return Point(camera=point.camera, name=f"the person at {point.name}", lat=at[0], lon=at[1],
                     alt_m=high)

    def _follow_person(self, now: float) -> None:
        """Move the target after the person the drone was sent to. A hold, a
        recall, a pilot, the end of the dispatch or a track that passed to
        somebody else ends it, and only a new yes starts it again."""
        f = self._following
        if f is None:
            return
        if self.mission.phase not in FOLLOWS_IN:
            self._following = None
            return

        def say(what: str, text: str) -> None:
            if what not in f.told:
                f.told.add(what)
                self.mission.note(now, text)

        seen = self.sightings.last(f.point.camera, f.last.track, now)
        f.in_sight = seen is not None and now - seen.t <= LOST_AFTER_S
        if not f.in_sight:
            say("lost", "the camera lost sight of the person; staying with where they were last seen")
            return
        if distance_m(seen.at, f.last.at) > JUMP_SLACK_M + RUN_MPS * (seen.t - f.last.t):
            self.mission.note(now, "the camera's track passed to somebody else; staying with where "
                                   "the person was last seen")
            self._following = None
            return
        f.last = seen
        if distance_m(seen.at, self.mission.target.at) < FOLLOW_STEP_M:
            return
        if distance_m(seen.at, f.point.at) > self.cfg.limits.follow_radius_m:
            say("far", f"the person went further than {self.cfg.limits.follow_radius_m:.0f} m from "
                       f"{f.point.name}; not following beyond that")
            return
        try:
            self.mission.move_target(self.tel, self._person_at(f.point, seen.at))
        except Refused as exc:
            say("refused", f"not following further: {exc}")
        else:
            say("moving", "the person is moving; following")

    def _nats_subjects(self) -> list[str]:
        return [f"{TIER0_SUBJECT_PREFIX}{camera}.completed" for camera in sorted(self.cfg.grounds)]

    def _handle_raw(self, data: bytes, *, subject: str = "") -> None:
        try:
            payload = json.loads(data)
        except ValueError:
            return
        if isinstance(payload, dict):
            self.sightings.update(payload, self._clock())

    async def _watch_people(self) -> None:
        """Read the live detections for as long as the app runs. The bus
        being away never touches the drone: dispatches go to the point."""
        while not self._stop_event.is_set():
            try:
                await self._run_nats_loop(once=False)
            except Exception as exc:  # noqa: BLE001
                logger.warning("live detections: %s; trying again in 5 s", exc)
            await asyncio.sleep(5)

    # ── the link ──────────────────────────────────────────────────

    def tick(self, link: Any) -> None:
        """One step: decide, send, announce. The link thread calls this
        every ``STEP_EVERY_S``; tests call it directly."""
        now = self._clock()
        with self._lock:
            self._follow_person(now)
            cmds = self.mission.step(self.tel, now)
            messages = [(type(c).__name__, msg) for c in cmds
                        for msg in commands.encode(link.mav, c, self.tel)]
            for c in cmds:
                self.sent = [*self.sent[-19:], f"{c}"]
            news = [(*e, i in self.mission.bad) for i, e in enumerate(self.mission.events)][self._told:]
            self._told = len(self.mission.events)
            finished = bool(news) and self.mission.phase == IDLE
            summary = self._summary() if finished else None
            orphan = self._orphan(now)
        for label, msg in messages:
            if self.cfg.dry_run:
                logger.info("dry run: would send %s", label)
            else:
                link.mav.send(msg)
        for _, phase, note, bad in news:
            self._announce(phase, note, bad)
        if orphan:
            self._announce(IDLE, "the drone is in the air and this app is not steering it "
                                 "(the app may have restarted during a flight); 'Bring it home' "
                                 "sends it home", True)
        if summary is not None:
            self.history = [*self.history[-19:], summary]
            self._write_log(summary)

    def _orphan(self, now: float) -> bool:
        """True once per flight: the drone is armed in the steering mode and
        no dispatch is known. Called under the lock."""
        t, m = self.tel, self.mission
        flying = (m.phase == IDLE and m._cancel_until is None and t.armed and t.steering
                  and t.fresh(now, self.cfg.limits.link_timeout_s))
        if not flying:
            self._orphan_since, self._orphan_told = None, False
            return False
        if self._orphan_since is None:
            self._orphan_since = now
        if self._orphan_told or now - self._orphan_since < ORPHAN_AFTER_S:
            return False
        self._orphan_told = True
        return True

    def _heartbeat(self, link: Any) -> None:
        """Say "I am here" as a ground station does. Not a command: it moves
        nothing. It is what the autopilot's link failsafe listens for."""
        from pymavlink import mavutil

        if self.cfg.dry_run:
            return
        try:
            link.mav.heartbeat_send(mavutil.mavlink.MAV_TYPE_GCS,
                                    mavutil.mavlink.MAV_AUTOPILOT_INVALID, 0, 0, 0)
        except Exception as exc:  # noqa: BLE001 — a link that cannot send: the mission will say so
            logger.debug("heartbeat not sent: %s", exc)

    def _request_params(self, link: Any, names: tuple[str, ...]) -> None:
        sysid = self.tel.system_id
        if sysid is None:
            return
        try:
            for name in names:
                link.mav.param_request_read_send(sysid, self.tel.component_id, name.encode(), -1)
        except Exception as exc:  # noqa: BLE001 — a link that cannot send: the mission will say so
            logger.debug("settings request failed: %s", exc)

    def _leave(self, link: Any) -> None:
        """The app is stopping. A drone it is steering is sent home first:
        nobody will be watching the limits after this."""
        from dispatch.mission import AIRBORNE, SetMode

        with self._lock:
            steering = self.mission.phase in AIRBORNE
            messages = commands.encode(link.mav, SetMode("RTL"), self.tel) if steering else []
        if not steering or self.cfg.dry_run:
            return
        logger.warning("%s: the app is stopping with the drone out; sending it home",
                       self.cfg.vehicle.name)
        for _ in range(3):                  # said three times: nothing here waits for an answer
            for msg in messages:
                try:
                    link.mav.send(msg)
                except Exception:  # noqa: BLE001
                    logger.exception("could not send the return")
            time.sleep(0.2)

    def _request_streams(self, link: Any) -> None:
        """Ask for position, GPS and battery at 2 Hz, and read the vehicle's
        failsafe settings (telemetry and reads; moves and changes nothing)."""
        from pymavlink import mavutil

        sysid = self.tel.system_id
        if sysid is None:
            return
        try:
            for msg_id in STREAMED:
                link.mav.command_long_send(sysid, 1, mavutil.mavlink.MAV_CMD_SET_MESSAGE_INTERVAL,
                                           0, msg_id, 500_000, 0, 0, 0, 0, 0)
            link.mav.request_data_stream_send(sysid, 1, mavutil.mavlink.MAV_DATA_STREAM_ALL, 2, 1)
            for name in PX4_FAILSAFE_PARAMS if self.tel.is_px4 else FAILSAFE_PARAMS:
                link.mav.param_request_read_send(sysid, self.tel.component_id, name.encode(), -1)
        except Exception as exc:  # noqa: BLE001 — a link that cannot send: the mission will say so
            logger.debug("telemetry request failed: %s", exc)

    def _fly(self) -> None:
        from pymavlink import mavutil

        v = self.cfg.vehicle
        while not self._halt.is_set():
            link = self._link
            if link is None:
                try:
                    link = mavutil.mavlink_connection(v.connection, baud=v.baud,
                                                      source_system=v.app_system_id,
                                                      autoreconnect=True)
                except Exception as exc:  # noqa: BLE001 — a vehicle not there yet: try again
                    logger.warning("%s: cannot open %s (%s); retrying in 5 s", v.name,
                                   v.connection, exc)
                    self._halt.wait(5)
                    continue
            logger.info("%s: link on %s", v.name, v.connection)
            asked = stepped = beat = asked_needed = 0.0
            try:
                while not self._halt.is_set():
                    msg = link.recv_match(blocking=True, timeout=0.2)
                    now = self._clock()
                    if msg is not None and msg.get_type() != "BAD_DATA":
                        with self._lock:
                            self.tel.update(msg, now)
                    if now - beat >= HEARTBEAT_EVERY_S:
                        self._heartbeat(link)
                        beat = now
                    if now - asked > STREAM_REQUEST_EVERY_S and self.tel.system_id is not None:
                        self._request_streams(link)
                        asked = asked_needed = now
                    elif now - asked_needed > PARAM_RETRY_EVERY_S:
                        needed = PX4_NEEDED_PARAMS if self.tel.is_px4 else NEEDED_PARAMS
                        missing = tuple(n for n in needed if n not in self.tel.params)
                        if missing:
                            self._request_params(link, missing)
                        asked_needed = now
                    if now - stepped >= STEP_EVERY_S:
                        stepped = now
                        try:
                            self.tick(link)
                        except Exception:      # one bad step never drops the link
                            logger.exception("%s: step failed", v.name)
                self._leave(link)
            except Exception:
                logger.exception("%s: link failed; reopening", v.name)
                self._halt.wait(2)
            finally:
                if self._link is None:
                    link.close()

    # ── telling people ────────────────────────────────────────────

    def _summary(self) -> dict[str, Any]:
        m = self.mission
        t0 = m.started_at or 0.0
        return {"to": m.target.name if m.target else None,
                "camera": m.target.camera if m.target else None,
                "by": m.by, "ended": datetime.now(UTC).isoformat(timespec="seconds"),
                "outcome": m.reason or "completed",
                "took_s": round((m.events[-1][0] if m.events else t0) - t0, 1),
                "events": [{"t_s": round(t - t0, 1), "phase": p, "note": n}
                           for t, p, n in m.events]}

    def _announce(self, phase: str, note: str, bad: bool = False) -> None:
        """Every step of a dispatch is an alert; one that went wrong is a loud one."""
        logger.log(logging.WARNING if bad else logging.INFO, "%s: %s", phase, note)
        if self._alerts is None:
            return
        from opennvr_app_sdk.alerts import Alert, AlertSource

        target = self.mission.target
        alert = Alert(
            title=f"Drone: {note}", description=f"{self.cfg.vehicle.name}: {note}.",
            camera_id=target.camera if target else "", severity="high" if bad else "low",
            alert_type="drone_problem" if bad else f"drone_{phase}", tags=["drone-dispatch"],
            evidence={"vehicle": self.cfg.vehicle.name, "phase": phase,
                      "point": target.name if target else None},
            # Said here, not left to set_default_source: that holds for the
            # thread that called it, and this runs on the link's. The bus
            # refuses an alert that does not carry this app's name.
            source=AlertSource(kind="app", name=MANIFEST.id, version=MANIFEST.version))
        # Handed over, never waited for: a bus that is slow or down must not
        # hold up the thread that reads the drone and steps the mission.
        try:
            self._outbox.put_nowait(alert)
        except queue.Full:
            logger.warning("alert not sent, %d are already waiting for the bus: %s",
                           ALERT_QUEUE, note)

    def _send_alerts(self) -> None:
        while True:
            alert = self._outbox.get()
            try:
                if alert is None:
                    return
                self._alerts.fire(alert)
            except Exception:  # noqa: BLE001 — the bus failing never ends the sender
                logger.exception("alert not sent")
            finally:
                self._outbox.task_done()

    def drain_alerts(self, timeout_s: float = 5.0) -> bool:
        """Wait until every alert handed over so far has been sent. True
        when it has. For shutdown and for tests."""
        deadline = time.monotonic() + timeout_s
        while self._outbox.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.01)
        return not self._outbox.unfinished_tasks

    def _write_log(self, summary: dict[str, Any]) -> None:
        if not self.cfg.log_path:
            return
        try:
            path = Path(self.cfg.log_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(summary) + "\n")
        except OSError as exc:
            logger.warning("could not write the dispatch log: %s", exc)

    # ── lifecycle and state ───────────────────────────────────────

    def stop(self) -> None:
        self._halt.set()
        super().stop()

    def start_link(self) -> None:
        self._thread = threading.Thread(target=self._fly, name="drone-link", daemon=True)
        self._thread.start()

    def stop_link(self) -> None:
        self._halt.set()
        if self._thread is not None:
            self._thread.join(timeout=3)

    async def run(self, *, once: bool = False) -> None:
        self.start_link()
        watcher = (asyncio.create_task(self._watch_people())
                   if self.cfg.grounds and not once else None)
        try:
            await super().run(once=once)
        finally:
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            self.stop_link()
            if self._alerts is not None:
                self.drain_alerts(3.0)
                self._outbox.put(None)
                self._alerts.close()

    def not_ready_reason(self) -> str | None:
        if not self.tel.fresh(self._clock(), self.cfg.limits.link_timeout_s):
            return f"no contact with {self.cfg.vehicle.name}"
        return None

    def _failsafes(self) -> dict[str, Any]:
        """The vehicle's own failsafes as it reports them; None = not reported."""
        p = self.tel.params

        def on(name: str) -> bool | None:
            return None if name not in p else bool(p[name])

        out = {"geofence_on": self.tel.fence.on}
        if self.tel.is_px4:
            # PX4's link failsafe listens for any ground station, so whether
            # it would notice this app going cannot be read from a setting.
            return out | {"geofence_radius_m": p.get("GF_MAX_HOR_DIST"),
                          "geofence_height_m": p.get("GF_MAX_VER_DIST"),
                          "low_battery_action_set": on("COM_LOW_BAT_ACT"),
                          "link_loss_action_set": on("NAV_DLL_ACT"),
                          "link_loss_watches_this_app": None,
                          "return_height_m": p.get("RTL_RETURN_ALT"),
                          "geofence_required": self.cfg.limits.require_fence}
        height = p["RTL_ALT_M"] if "RTL_ALT_M" in p else p["RTL_ALT"] / 100.0 if "RTL_ALT" in p else None
        watched = p.get("MAV_GCS_SYSID", p.get("SYSID_MYGCS"))
        return out | {
                "geofence_radius_m": p.get("FENCE_RADIUS"),
                "geofence_height_m": p.get("FENCE_ALT_MAX"),
                "low_battery_action_set": on("BATT_FS_LOW_ACT"),
                "link_loss_action_set": on("FS_GCS_ENABLE"),
                # The autopilot's link failsafe watches one ground-station id.
                # Unless that is this app's id, losing the app is not noticed.
                "link_loss_watches_this_app": (None if watched is None else
                                               int(watched) == self.cfg.vehicle.app_system_id),
                "return_height_m": height,
                "geofence_required": self.cfg.limits.require_fence}

    def state_snapshot(self) -> dict[str, Any]:
        """``GET /state``: the drone, the dispatch in progress, the last ones."""
        now = self._clock()
        with self._lock:
            t, m = self.tel, self.mission
            far = m.distance_to_target_m(t)
            return {
                "vehicle": {
                    "name": self.cfg.vehicle.name,
                    "contact": t.fresh(now, self.cfg.limits.link_timeout_s),
                    "armed": t.armed, "mode": t.mode, "lat": t.lat, "lon": t.lon,
                    "height_m": t.rel_alt_m, "battery_pct": t.battery_pct,
                    "gps_fix": t.fix >= 3, "says": list(t.texts)[-3:],
                    "failsafes": self._failsafes()},
                "dispatch": {
                    "phase": m.phase,
                    "to": m.target.name if m.target and m.phase != IDLE else None,
                    # Where it is going, for a map (the Missions page draws it).
                    "to_at": ({"lat": m.target.lat, "lon": m.target.lon}
                              if m.target and m.phase != IDLE else None),
                    "following": ({"track": self._following.last.track,
                                   "in_sight": self._following.in_sight}
                                  if self._following and m.phase in FOLLOWS_IN else None),
                    "by": m.by if m.phase != IDLE else None,
                    "distance_m": None if far is None else round(far, 1),
                    "reason": m.reason or None,
                    "return_not_taken_up": m.return_stuck,
                    "contact_lost": m.link_lost,
                    "events": [{"phase": p, "note": n} for _, p, n in m.events[-10:]]},
                "points": [{"camera": p.camera, "name": p.name, "lat": p.lat, "lon": p.lon,
                            "ground": p.camera in self.cfg.grounds,
                            "follow": p.camera in self.cfg.follow}
                           for p in self.cfg.points],
                "dry_run": self.cfg.dry_run,
                "history": self.history[-5:],
            }


# ── CLI ────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="drone-dispatch",
                                     description="Send a drone to where an alert is.")
    parser.add_argument("--config", required=True, help="Path to config.yml")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = parser.parse_args(argv)
    logging.basicConfig(level=args.log_level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = load_config(args.config)
    except ValueError as exc:
        logger.error("%s", exc)
        return 2

    alerts = None
    if cfg.nats_url and not cfg.dry_run:
        from opennvr_app_sdk.alerts import build_dispatcher, set_default_source

        set_default_source(kind="app", name=MANIFEST.id, version=MANIFEST.version)
        alerts = build_dispatcher(webhook_url=None, nats_alerts_url=cfg.nats_url,
                                  nats_alerts_token=cfg.nats_token)
    app = DroneDispatch(cfg, alerts=alerts)

    async def _run() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, app.stop)
        await app.run()

    asyncio.run(_run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
