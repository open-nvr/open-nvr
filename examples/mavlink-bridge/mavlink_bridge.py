# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later

"""MAVLink bridge: drones and ROVs report where they are.

Most drones and ROVs do not run ROS 2 on board; they speak MAVLink
(PX4 and ArduPilot drones, ArduSub ROVs such as the BlueROV2). This app
listens to each vehicle's MAVLink stream and publishes its position as
``vehicle.pose.v1`` on **its camera's** subject, so where the vehicle
was sits beside what its camera recorded and detected
(docs/EVENT_CONTRACTS.md).

Read-only: the bridge never sends the vehicle a command. All it sends is
a request for telemetry rates (position, GPS, battery), which ArduPilot
needs before it streams them on a link; nothing moves. Dispatching a
vehicle is a later phase, behind the workflow safety rule (RFC #985).

* **In:** one MAVLink connection per vehicle, as pymavlink names it:
  ``udpin:0.0.0.0:14550`` (the vehicle or its ground station sends to
  the box), ``udpout:...``, ``tcp:host:5760`` (a simulator), or a
  serial radio (``/dev/ttyUSB0``, with ``baud``).
* **Out:** ``vehicle.pose.v1`` at ``rate_hz`` (1 a second by default),
  and at once when the vehicle arms, disarms or changes mode.

Run:
    python mavlink_bridge.py --config config.yml
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from opennvr_app_sdk import AppManifest, ContractApp, Param
from opennvr_app_sdk.config import load_yaml

from vehicle_state import VehicleState

os.environ.setdefault("MAVLINK20", "1")    # MAVLink 2 messages and dialect

logger = logging.getLogger("mavlink-bridge")

SCHEMA = "vehicle.pose.v1"
#: What a pose is built from: GLOBAL_POSITION_INT, GPS_RAW_INT, SYS_STATUS.
STREAMED = (33, 24, 1)
STREAM_REQUEST_EVERY_S = 60.0
KINDS = ("air", "ground", "surface", "underwater")

MANIFEST = AppManifest(
    id="mavlink-bridge",
    name="MAVLink Bridge",
    version="0.1.0",
    category="integration",
    summary=(
        "Drones and ROVs (PX4, ArduPilot, ArduSub) report where they are: "
        "position, depth, heading, speed, mode and battery as vehicle.pose.v1, "
        "on the vehicle camera's timeline. Read-only: it never commands a vehicle."
    ),
    requires_tasks=[],
    # What `provides` grants on the apps bus: the event family the
    # capability stands for, here vehicle.pose (PROVIDES_PUBLISHES in
    # core's services/nats_users.py), and no other domain event. Not
    # "vehicles": that is the plate apps' capability, which publishes
    # gate decisions.
    provides=["vehicle_telemetry"],
    params=[
        Param("vehicles", list, default=[],
              description="One per vehicle: {name, connection, camera, system_id?, "
                          "kind?, baud?}. connection as pymavlink names it, e.g. "
                          "udpin:0.0.0.0:14550 or tcp:sim:5760."),
        Param("rate_hz", float, default=1.0,
              description="Poses a second per vehicle (plus one on arm, disarm or a "
                          "mode change)."),
        Param("dry_run", bool, default=False,
              description="Log the poses instead of publishing them."),
    ],
    emits=[],
    camera_picker=False,
)


# ── Config ─────────────────────────────────────────────────────────


@dataclass
class VehicleConfig:
    name: str
    connection: str
    camera: str                 # the vehicle camera's handle: "cam7"
    system_id: int | None = None
    kind: str | None = None
    baud: int = 57600


@dataclass
class AppConfig:
    nats_url: str | None = None
    nats_token: str | None = None
    vehicles: list[VehicleConfig] = field(default_factory=list)
    rate_hz: float = 1.0
    dry_run: bool = False
    contract_port: int | None = None
    opennvr_url: str | None = None


def camera_handle(value: Any) -> str:
    """``7``, ``"7"`` and ``"cam7"`` are all ``"cam7"``."""
    text = str(value).strip()
    if text.isdigit():
        return f"cam{text}"
    if text.startswith("cam") and text[3:].isdigit():
        return text
    raise ValueError(f"config: camera {value!r} is not a camera id such as 7 or cam7")


def load_config(path: str) -> AppConfig:
    """Parse the YAML config; ``ValueError`` on anything malformed."""
    raw = load_yaml(path)
    vehicles = raw.get("vehicles") or []
    if not isinstance(vehicles, list) or not vehicles:
        raise ValueError("config: 'vehicles' must list at least one vehicle")
    out, names = [], set()
    for i, v in enumerate(vehicles):
        if not isinstance(v, dict):
            raise ValueError(f"config: vehicles[{i}] must be a mapping")  # noqa: TRY004 — the runner reports ValueError
        name, conn = str(v.get("name") or "").strip(), str(v.get("connection") or "").strip()
        if not name or not conn or v.get("camera") in (None, ""):
            raise ValueError(f"config: vehicles[{i}] needs name, connection and camera")
        if name in names:
            raise ValueError(f"config: two vehicles are named {name!r}")
        names.add(name)
        kind = v.get("kind")
        if kind is not None and kind not in KINDS:
            raise ValueError(f"config: vehicles[{i}].kind is one of {list(KINDS)}")
        out.append(VehicleConfig(
            name=name, connection=conn, camera=camera_handle(v["camera"]),
            system_id=int(v["system_id"]) if v.get("system_id") is not None else None,
            kind=kind, baud=int(v.get("baud", 57600))))
    rate = float(raw.get("rate_hz", 1.0))
    if not 0 < rate <= 10:
        raise ValueError("config: 'rate_hz' is between 0 and 10")
    dry = bool(raw.get("dry_run", False))
    nats_url = str(raw.get("nats_url") or "").strip() or None
    if not nats_url and not dry:
        raise ValueError("config: 'nats_url' is required (or dry_run: true)")
    return AppConfig(nats_url=nats_url,
                     nats_token=str(raw["nats_token"]) if raw.get("nats_token") else None,
                     vehicles=out, rate_hz=rate, dry_run=dry,
                     contract_port=raw.get("contract_port"),
                     opennvr_url=raw.get("opennvr_url"))


# ── Publishing ─────────────────────────────────────────────────────


class Publisher(Protocol):
    def publish(self, schema: str, *, camera_id: str, payload: dict[str, Any]) -> bool: ...
    def close(self) -> None: ...


class LogPublisher:
    """``dry_run``: the poses go to the log."""

    def publish(self, schema: str, *, camera_id: str, payload: dict[str, Any]) -> bool:
        logger.info("dry run: %s on %s: %s", schema, camera_id, payload)
        return True

    def close(self) -> None:
        pass


# ── The bridge ─────────────────────────────────────────────────────


class MavlinkBridge(ContractApp):
    """One reader thread per vehicle; each message updates that vehicle's
    state, and a due pose is published from the same thread."""

    manifest = MANIFEST

    def __init__(self, config: AppConfig, publisher: Publisher | None = None,
                 now=lambda: datetime.now(UTC)) -> None:
        self._publisher = publisher
        self._now = now
        super().__init__(config)

    def setup(self) -> None:
        self.states = {v.name: VehicleState(v.name, system_id=v.system_id,
                                            kind_override=v.kind, rate_hz=self.cfg.rate_hz)
                       for v in self.cfg.vehicles}
        self.cameras = {v.name: v.camera for v in self.cfg.vehicles}
        self.counts = {name: {"published": 0, "failed": 0} for name in self.states}
        self.connected: dict[str, bool] = dict.fromkeys(self.states, False)
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._halt = threading.Event()      # the reader threads' stop (thread-safe)

    def stop(self) -> None:
        self._halt.set()
        super().stop()

    @property
    def publisher(self) -> Publisher:
        if self._publisher is None:
            if self.cfg.dry_run:
                self._publisher = LogPublisher()
            else:
                from opennvr_app_sdk.domain_events import DomainEventPublisher
                self._publisher = DomainEventPublisher(
                    self.cfg.nats_url, token=self.cfg.nats_token,
                    producer=f"app:{MANIFEST.id}")
        return self._publisher

    def on_message(self, vehicle: str, msg: Any) -> bool:
        """One MAVLink message from ``vehicle``; True when a pose went out."""
        with self._lock:
            state = self.states[vehicle]
            state.update(msg)
            now = self._now()
            if not state.due(now):
                return False
            payload = state.payload(now)
        ok = self.publisher.publish(SCHEMA, camera_id=self.cameras[vehicle], payload=payload)
        self.counts[vehicle]["published" if ok else "failed"] += 1
        return ok

    # ── reading the vehicles ──────────────────────────────────────

    def request_streams(self, link: Any, sysid: int) -> None:
        """Ask the autopilot to send what a pose is built from, at the rate.

        ArduPilot streams position, GPS and battery on a link only once
        something on it asks; a ground station usually has, but a link of
        the bridge's own would stay silent. This asks for telemetry rates
        (``SET_MESSAGE_INTERVAL``, which PX4 and ArduPilot both take, and
        ArduPilot's ``REQUEST_DATA_STREAM``): it moves nothing. Repeated
        every minute, so a vehicle that rebooted is asked again."""
        from pymavlink import mavutil

        mavlink = mavutil.mavlink
        interval_us = int(1_000_000 / self.cfg.rate_hz)
        try:
            for msg_id in STREAMED:
                link.mav.command_long_send(sysid, 1, mavlink.MAV_CMD_SET_MESSAGE_INTERVAL, 0,
                                           msg_id, interval_us, 0, 0, 0, 0, 0)
            link.mav.request_data_stream_send(sysid, 1, mavlink.MAV_DATA_STREAM_ALL,
                                              max(1, round(self.cfg.rate_hz)), 1)
        except Exception as exc:  # noqa: BLE001 — a read-only link (some radios): listen on
            logger.debug("telemetry request on %s failed: %s", sysid, exc)

    def _read(self, v: VehicleConfig) -> None:
        from pymavlink import mavutil

        while not self._halt.is_set():
            try:
                link = mavutil.mavlink_connection(v.connection, baud=v.baud,
                                                  source_system=254, autoreconnect=True)
            except Exception as exc:  # noqa: BLE001 — a vehicle not there yet: try again
                logger.warning("%s: cannot open %s (%s); retrying in 5 s", v.name,
                               v.connection, exc)
                self._halt.wait(5)
                continue
            logger.info("%s: listening on %s for camera %s", v.name, v.connection, v.camera)
            asked = 0.0
            try:
                while not self._halt.is_set():
                    msg = link.recv_match(blocking=True, timeout=1)
                    sysid = self.states[v.name].system_id
                    if sysid is not None and time.monotonic() - asked > STREAM_REQUEST_EVERY_S:
                        self.request_streams(link, sysid)
                        asked = time.monotonic()
                    if msg is None or msg.get_type() == "BAD_DATA":
                        continue
                    self.connected[v.name] = True
                    try:
                        self.on_message(v.name, msg)
                    except Exception:          # one bad message never stops a vehicle
                        logger.exception("%s: message %s failed", v.name, msg.get_type())
            finally:
                link.close()

    async def run(self, *, once: bool = False) -> None:
        for v in self.cfg.vehicles:
            t = threading.Thread(target=self._read, args=(v,), name=f"mavlink-{v.name}",
                                 daemon=True)
            t.start()
            self._threads.append(t)
        try:
            await super().run(once=once)
        finally:
            self._halt.set()
            for t in self._threads:
                t.join(timeout=3)
            if self._publisher is not None:
                self._publisher.close()

    def state_snapshot(self) -> dict[str, Any]:
        """``GET /state``: each vehicle's link, last pose time and counts."""
        with self._lock:
            return {name: {"camera": self.cameras[name], "heard": self.connected[name],
                           "kind": s.kind, "armed": s.armed, "mode": s.mode,
                           "last_pose": s.last_sent.isoformat() if s.last_sent else None,
                           **self.counts[name]}
                    for name, s in self.states.items()}


# ── CLI ────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mavlink-bridge",
                                     description="Drone and ROV positions into OpenNVR.")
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
    app = MavlinkBridge(cfg)

    async def go() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, app.stop)
        await app.run()
    asyncio.run(go())
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
