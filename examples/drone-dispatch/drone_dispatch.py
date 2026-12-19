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

from dispatch import commands  # noqa: E402
from dispatch.geo import Point, camera_handle, find_point  # noqa: E402
from dispatch.mission import (  # noqa: E402
    IDLE,
    Limits,
    Mission,
    Refused,
)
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
                   "BATT_FS_LOW_ACT", "FS_GCS_ENABLE", "RTL_ALT", "RTL_ALT_M")
STEP_EVERY_S = 0.5
#: A slow multicopter cruise. The leg's time limit must cover the range at this speed.
SLOW_CRUISE_MPS = 5.0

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
              description="{name, connection, system_id?, baud?}. An ArduPilot multicopter. "
                          "connection as pymavlink names it, e.g. udpin:0.0.0.0:14551 or "
                          "tcp:sitl:5762. system_id is needed when the link carries "
                          "more than one vehicle."),
        Param("points", list, default=[],
              description="One per fixed camera: {camera, name, lat, lon, alt_m?}: the "
                          "surveyed place the drone is sent when that camera alerts."),
        Param("limits", dict, default={},
              description="cruise_alt_m, max_range_m, min_battery_pct, rtl_battery_pct, "
                          "arrive_radius_m, on_scene_max_s, enroute_timeout_s, max_mission_s, "
                          "require_fence."),
        Param("dry_run", bool, default=False,
              description="Decide and log every command, send none."),
    ],
    actions=[
        Action("dispatch", "Send the drone",
               params=[Param("camera", str, default="",
                             description="The camera that raised the alert: its id, "
                                         "cam3, or its name.")],
               description="Arms, takes off and flies to that camera's surveyed point. "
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


def _number(raw: dict, key: str, low: float, high: float) -> float:
    try:
        value = float(raw[key])
    except (TypeError, ValueError):
        raise ValueError(f"config: {key} must be a number") from None
    if not low <= value <= high:
        raise ValueError(f"config: {key} is between {low:g} and {high:g}")
    return value


def parse_config(raw: dict[str, Any]) -> AppConfig:
    """The config as the app uses it; ``ValueError`` on anything malformed."""
    v = raw.get("vehicle") or {}
    name, conn = str(v.get("name") or "").strip(), str(v.get("connection") or "").strip()
    if not isinstance(v, dict) or not name or not conn:
        raise ValueError("config: 'vehicle' needs name and connection")
    vehicle = VehicleConfig(
        name=name, connection=conn, baud=int(v.get("baud", 57600)),
        system_id=int(v["system_id"]) if v.get("system_id") is not None else None)

    points, seen = [], set()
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
    if not points:
        raise ValueError("config: 'points' must list at least one camera's point")

    lim, given = Limits(), raw.get("limits") or {}
    ranges = {"cruise_alt_m": (2, 120), "max_range_m": (10, 20_000),
              "min_battery_pct": (0, 100), "rtl_battery_pct": (0, 100),
              "arrive_radius_m": (1, 100), "on_scene_max_s": (10, 3600),
              "enroute_timeout_s": (30, 7200), "max_mission_s": (60, 14_400)}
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
        contract_port=raw.get("contract_port"), opennvr_url=raw.get("opennvr_url"))


def load_config(path: str) -> AppConfig:
    return parse_config(load_yaml(path))


# ── The app ────────────────────────────────────────────────────────


class DroneDispatch(ContractApp):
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
        self.sent: list[str] = []       # the last commands, as text, for /state
        self.history: list[dict[str, Any]] = []
        self._told = 0                  # mission events already announced
        self._lock = threading.Lock()
        self._halt = threading.Event()
        self._thread: threading.Thread | None = None

    # ── actions ───────────────────────────────────────────────────

    def on_action(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        by = str(params.get("_actor") or params.get("by") or "operator")
        now = self._clock()
        with self._lock:
            if name == "dispatch":
                point = find_point(self.cfg.points, params.get("camera", ""))
                if point is None:
                    known = ", ".join(f"{p.name} ({p.camera})" for p in self.cfg.points)
                    return {"ok": False, "error": f"no point is set for camera "
                                                  f"{params.get('camera')!r}. Points: {known}"}
                try:
                    what = self.mission.dispatch(self.tel, point, by, now)
                except Refused as exc:
                    logger.warning("dispatch to %s refused: %s", point.name, exc)
                    return {"ok": False, "error": f"Not sent: {exc}."}
                if what == "dispatched":
                    self._told = 0          # a new dispatch: its events start over
                return {"ok": True, "result": what, "to": point.name, "phase": self.mission.phase}
            if name == "recall":
                done = self.mission.recall(by, now)
                return {"ok": True, "result": "recalled" if done else "nothing to recall",
                        "phase": self.mission.phase}
            if name == "hold":
                if not self.mission.hold(self.tel, by, now):
                    return {"ok": False, "error": "The drone is not on its way or on scene."}
                return {"ok": True, "result": "holding", "phase": self.mission.phase}
        raise KeyError(name)

    # ── the link ──────────────────────────────────────────────────

    def tick(self, link: Any) -> None:
        """One step: decide, send, announce. The link thread calls this
        every ``STEP_EVERY_S``; tests call it directly."""
        now = self._clock()
        with self._lock:
            cmds = self.mission.step(self.tel, now)
            messages = [(type(c).__name__, msg) for c in cmds
                        for msg in commands.encode(link.mav, c, self.tel)]
            for c in cmds:
                self.sent = [*self.sent[-19:], f"{c}"]
            news = [(*e, i in self.mission.bad) for i, e in enumerate(self.mission.events)][self._told:]
            self._told = len(self.mission.events)
            finished = bool(news) and self.mission.phase == IDLE
            summary = self._summary() if finished else None
        for label, msg in messages:
            if self.cfg.dry_run:
                logger.info("dry run: would send %s", label)
            else:
                link.mav.send(msg)
        for _, phase, note, bad in news:
            self._announce(phase, note, bad)
        if summary is not None:
            self.history = [*self.history[-19:], summary]
            self._write_log(summary)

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
            for name in FAILSAFE_PARAMS:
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
                                                      source_system=253, autoreconnect=True)
                except Exception as exc:  # noqa: BLE001 — a vehicle not there yet: try again
                    logger.warning("%s: cannot open %s (%s); retrying in 5 s", v.name,
                                   v.connection, exc)
                    self._halt.wait(5)
                    continue
            logger.info("%s: link on %s", v.name, v.connection)
            asked = stepped = 0.0
            try:
                while not self._halt.is_set():
                    msg = link.recv_match(blocking=True, timeout=0.2)
                    now = self._clock()
                    if msg is not None and msg.get_type() != "BAD_DATA":
                        with self._lock:
                            self.tel.update(msg, now)
                    if now - asked > STREAM_REQUEST_EVERY_S and self.tel.system_id is not None:
                        self._request_streams(link)
                        asked = now
                    if now - stepped >= STEP_EVERY_S:
                        stepped = now
                        try:
                            self.tick(link)
                        except Exception:      # one bad step never drops the link
                            logger.exception("%s: step failed", v.name)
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
        from opennvr_app_sdk.alerts import Alert

        target = self.mission.target
        self._alerts.fire(Alert(
            title=f"Drone: {note}", description=f"{self.cfg.vehicle.name}: {note}.",
            camera_id=target.camera if target else "", severity="high" if bad else "low",
            alert_type="drone_problem" if bad else f"drone_{phase}", tags=["drone-dispatch"],
            evidence={"vehicle": self.cfg.vehicle.name, "phase": phase,
                      "point": target.name if target else None}))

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
        try:
            await super().run(once=once)
        finally:
            self.stop_link()
            if self._alerts is not None:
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

        height = p["RTL_ALT_M"] if "RTL_ALT_M" in p else p["RTL_ALT"] / 100.0 if "RTL_ALT" in p else None
        return {"geofence_on": on("FENCE_ENABLE"),
                "geofence_radius_m": p.get("FENCE_RADIUS"),
                "geofence_height_m": p.get("FENCE_ALT_MAX"),
                "low_battery_action_set": on("BATT_FS_LOW_ACT"),
                "link_loss_action_set": on("FS_GCS_ENABLE"),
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
                    "by": m.by if m.phase != IDLE else None,
                    "distance_m": None if far is None else round(far, 1),
                    "reason": m.reason or None,
                    "return_not_taken_up": m.return_stuck,
                    "events": [{"phase": p, "note": n} for _, p, n in m.events[-10:]]},
                "points": [{"camera": p.camera, "name": p.name} for p in self.cfg.points],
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
