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

import struct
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

#: PX4 packs a main and a sub mode into custom_mode. Only the ones the app
#: asks for or must recognise are named; any other shows as "main.sub".
PX4_MODES = {(4, 2): "TAKEOFF", (4, 3): "HOLD", (4, 4): "MISSION", (4, 5): "RTL", (4, 6): "LAND",
             (4, 9): "LAND", (1, 0): "MANUAL", (2, 0): "ALTCTL", (3, 0): "POSCTL",
             (6, 0): "OFFBOARD", (7, 0): "STABILIZED", (5, 0): "ACRO"}
_INT_PARAMS = {mav.MAV_PARAM_TYPE_UINT8, mav.MAV_PARAM_TYPE_INT8, mav.MAV_PARAM_TYPE_UINT16,
               mav.MAV_PARAM_TYPE_INT16, mav.MAV_PARAM_TYPE_UINT32, mav.MAV_PARAM_TYPE_INT32}


@dataclass(frozen=True)
class Fence:
    """The autopilot's own geofence, in the same terms for each autopilot."""

    on: bool | None                     # None = not reported yet
    off_because: str = ""               # the setting that says so, for the operator
    radius_m: float | None = None       # None = no circle
    height_m: float | None = None       # None = no ceiling
    margin_m: float = 0.0
    missing: tuple[tuple[str, str], ...] = ()   # (what, setting) that is on but not reported yet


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
    home_amsl_m: float | None = None     # home's height above sea level: PX4 takes its goals in that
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
        other modes, so each has its own table and nothing is guessed."""
        return self.autopilot == mav.MAV_AUTOPILOT_ARDUPILOTMEGA

    @property
    def is_px4(self) -> bool:
        return self.autopilot == mav.MAV_AUTOPILOT_PX4

    @property
    def steering(self) -> bool:
        """In the mode the app flies in: ArduPilot's GUIDED, PX4's Hold (which
        takes goals) and the take-off that leads to it."""
        return self.mode in (("HOLD", "TAKEOFF") if self.is_px4 else ("GUIDED",))

    @property
    def fence(self) -> Fence:
        p = self.params
        if self.is_px4:
            action, far, top = (p.get(n) for n in ("GF_ACTION", "GF_MAX_HOR_DIST", "GF_MAX_VER_DIST"))
            if action is None or far is None or top is None:
                return Fence(on=None)
            if action < 2:                          # 0 nothing, 1 only a warning
                return Fence(on=False, off_because=f"GF_ACTION is {action:.0f}")
            if far <= 0 and top <= 0:               # how PX4 ships: an action, and no distance
                return Fence(on=False, off_because="GF_MAX_HOR_DIST and GF_MAX_VER_DIST are 0")
            return Fence(on=True, radius_m=far if far > 0 else None, height_m=top if top > 0 else None)
        if "FENCE_ENABLE" not in p:
            return Fence(on=None)
        if not p["FENCE_ENABLE"]:
            return Fence(on=False, off_because="FENCE_ENABLE is 0")
        kinds = int(p.get("FENCE_TYPE", 3))         # 1 = height, 2 = circle; unreported: both
        radius, top = p.get("FENCE_RADIUS"), p.get("FENCE_ALT_MAX")
        # Each setting is its own answer from the autopilot, and one can be
        # lost on a radio link. A fence whose size is not known is not a
        # fence a point has been checked against.
        missing = ((("radius", "FENCE_RADIUS"),) if kinds & 2 and radius is None else ()) + (
            (("height", "FENCE_ALT_MAX"),) if kinds & 1 and top is None else ())
        return Fence(on=True, radius_m=radius if kinds & 2 else None,
                     height_m=top if kinds & 1 else None,
                     margin_m=p.get("FENCE_MARGIN", 0.0), missing=missing)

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
            if self.is_px4:
                main, sub = msg.custom_mode >> 16 & 0xFF, msg.custom_mode >> 24 & 0xFF
                self.mode = PX4_MODES.get((main, sub), PX4_MODES.get((main, 0), f"{main}.{sub}"))
            else:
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
            self.home_amsl_m = (msg.alt - msg.relative_alt) / 1000.0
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
            value = float(msg.param_value)
            if self.is_px4 and msg.param_type in _INT_PARAMS:
                # PX4 puts a whole number's bits in the float field as they are.
                value = float(struct.unpack("<i", struct.pack("<f", msg.param_value))[0])
            self.params[name.rstrip("\x00")] = value
        elif kind == "STATUSTEXT":
            self.texts.append(str(msg.text).strip())
