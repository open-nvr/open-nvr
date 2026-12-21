# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the autopilot last said, folded out of its MAVLink stream.

The mission (mission.py) decides from this and nothing else, so it is
plain data: the reader thread calls :meth:`Telemetry.update` with each
message and the time it arrived. Only the autopilot counts: a ground
station or a gimbal on the same link is ignored, as in the MAVLink
bridge, and so is any other component of the vehicle itself (a companion
computer that sends its own heartbeat or status must not be read as the
vehicle disarming or losing its battery).
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

from pymavlink import mavutil
from pymavlink.dialects.v20 import ardupilotmega as mav

_AIR_TYPES = {getattr(mav, f"MAV_TYPE_{n}") for n in (
    "QUADROTOR", "COAXIAL", "HELICOPTER", "HEXAROTOR", "OCTOROTOR", "TRICOPTER",
    "DODECAROTOR", "DECAROTOR") if hasattr(mav, f"MAV_TYPE_{n}")}
_NOT_A_VEHICLE = {getattr(mav, f"MAV_TYPE_{n}") for n in (
    "GCS", "ONBOARD_CONTROLLER", "GIMBAL", "ADSB", "CAMERA", "ANTENNA_TRACKER")
    if hasattr(mav, f"MAV_TYPE_{n}")}


@dataclass
class Telemetry:
    system_id: int | None = None        # fixed by config, or the first autopilot heard
    adopted: bool = False               # True when it was the first heard, not the config's
    others: set = field(default_factory=set)    # other vehicles heard on the same link
    component_id: int = 1               # the component whose word is the vehicle's: the autopilot
    component_seen: bool = False        # False until a heartbeat fixed it
    mav_type: int | None = None
    autopilot: int | None = None        # MAV_AUTOPILOT of the vehicle
    armed: bool = False
    mode: str = ""
    lat: float | None = None
    lon: float | None = None
    rel_alt_m: float | None = None
    heading_deg: float | None = None
    ground_speed_mps: float | None = None
    battery_pct: int | None = None
    fix: int = 0                         # GPS_FIX_TYPE; 3 and above is a 3D fix
    heard_at: float | None = None        # monotonic seconds of the last message
    position_at: float | None = None
    texts: deque = field(default_factory=lambda: deque(maxlen=20))   # the autopilot's own words
    acks: dict[int, int] = field(default_factory=dict)               # command → last MAV_RESULT
    params: dict[str, float] = field(default_factory=dict)           # the autopilot's settings asked for

    @property
    def is_multicopter(self) -> bool:
        return self.mav_type in _AIR_TYPES

    @property
    def at(self) -> tuple[float, float] | None:
        return None if self.lat is None or self.lon is None else (self.lat, self.lon)

    @property
    def is_ardupilot(self) -> bool:
        """The flight mode names and numbers this app uses are ArduPilot's.
        PX4 packs its modes differently and reads the same numbers as
        other modes, so it is refused, never guessed at."""
        return self.autopilot == mav.MAV_AUTOPILOT_ARDUPILOTMEGA

    def fresh(self, now: float, within_s: float) -> bool:
        return self.heard_at is not None and now - self.heard_at <= within_s

    def position_fresh(self, now: float, within_s: float) -> bool:
        """A heartbeat can keep coming after the position has stopped."""
        return self.at is not None and self.position_at is not None and now - self.position_at <= within_s

    def mode_number(self, name: str) -> int | None:
        """The autopilot's number for a flight mode name, for this vehicle type."""
        table = mavutil.mode_mapping_byname(self.mav_type) if self.mav_type is not None else None
        return (table or {}).get(name)

    def update(self, msg: Any, now: float) -> None:
        kind = msg.get_type()
        src, comp = msg.get_srcSystem(), msg.get_srcComponent() or 1
        if kind == "HEARTBEAT":
            if msg.type in _NOT_A_VEHICLE or msg.autopilot == mav.MAV_AUTOPILOT_INVALID:
                return
            if self.system_id is None:
                self.system_id, self.adopted = src, True
            if src != self.system_id:
                self.others.add(src)
                return
            if (self.component_seen and comp != self.component_id
                    and comp != mav.MAV_COMP_ID_AUTOPILOT1):
                return                  # another component of the same vehicle
            # (The autopilot itself outranks a component heard before it.)
            self.component_id, self.component_seen = comp, True
            self.mav_type, self.autopilot = msg.type, msg.autopilot
            self.armed = bool(msg.base_mode & mav.MAV_MODE_FLAG_SAFETY_ARMED)
            names = (mavutil.mode_mapping_bynumber(msg.type) or {}) if self.is_ardupilot else {}
            self.mode = names.get(msg.custom_mode, str(msg.custom_mode))
            self.heard_at = now
            return
        if self.system_id is None or src != self.system_id or comp != self.component_id:
            return
        self.heard_at = now
        if kind == "GLOBAL_POSITION_INT":
            self.lat, self.lon = msg.lat / 1e7, msg.lon / 1e7
            self.rel_alt_m = msg.relative_alt / 1000.0
            self.heading_deg = None if msg.hdg == 65535 else msg.hdg / 100.0
            self.ground_speed_mps = ((msg.vx ** 2 + msg.vy ** 2) ** 0.5) / 100.0
            self.position_at = now
        elif kind == "GPS_RAW_INT":
            self.fix = int(msg.fix_type)
        elif kind == "SYS_STATUS":
            self.battery_pct = None if msg.battery_remaining < 0 else int(msg.battery_remaining)
        elif kind == "COMMAND_ACK":
            self.acks[int(msg.command)] = int(msg.result)
        elif kind == "PARAM_VALUE":
            name = msg.param_id if isinstance(msg.param_id, str) else bytes(msg.param_id).decode("ascii", "ignore")
            self.params[name.rstrip("\x00")] = float(msg.param_value)
        elif kind == "STATUSTEXT":
            self.texts.append(str(msg.text).strip())
