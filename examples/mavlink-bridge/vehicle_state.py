# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later

"""One vehicle's MAVLink stream folded into a ``vehicle.pose.v1`` payload.

MAVLink spreads a vehicle's state over several messages, each at its own
rate: HEARTBEAT (what it is, armed, mode), GLOBAL_POSITION_INT (where,
heading, speed), GPS_RAW_INT (fix), SYS_STATUS (battery). This keeps the
latest of each and says when a pose is due: at the configured rate, and
at once when the vehicle arms, disarms or changes mode, because those are
the moments a site wants on the timeline.

Pure: no sockets, no clock of its own (``now`` is passed in), so the
tests feed it real MAVLink messages built with pymavlink and check the
payload exactly.

Only the autopilot counts. A ground station, a gimbal or a companion
computer sends heartbeats on the same link; the first heartbeat from an
autopilot (``system_id`` if configured) is the vehicle, and messages from
other systems are ignored.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pymavlink import mavutil
from pymavlink.dialects.v20 import common as mav


def _types(*names: str) -> set[int]:
    """MAV_TYPE values by name; names a pymavlink version lacks are skipped
    (the VTOL types were renamed between releases)."""
    return {getattr(mav, f"MAV_TYPE_{n}") for n in names if hasattr(mav, f"MAV_TYPE_{n}")}


_AIR = _types("FIXED_WING", "QUADROTOR", "COAXIAL", "HELICOPTER", "AIRSHIP", "FREE_BALLOON",
              "HEXAROTOR", "OCTOROTOR", "TRICOPTER", "FLAPPING_WING", "KITE", "DODECAROTOR",
              "DECAROTOR", "PARAFOIL", "VTOL_DUOROTOR", "VTOL_QUADROTOR", "VTOL_TILTROTOR",
              "VTOL_RESERVED2", "VTOL_RESERVED3", "VTOL_RESERVED4", "VTOL_RESERVED5",
              "VTOL_TAILSITTER_DUOROTOR", "VTOL_TAILSITTER_QUADROTOR", "VTOL_FIXEDROTOR",
              "VTOL_TAILSITTER", "VTOL_TILTWING")
KINDS = {**dict.fromkeys(_AIR, "air"),
         mav.MAV_TYPE_GROUND_ROVER: "ground",
         mav.MAV_TYPE_SURFACE_BOAT: "surface",
         mav.MAV_TYPE_SUBMARINE: "underwater"}

#: Heartbeats from these are never the vehicle.
NOT_A_VEHICLE = _types("GCS", "ONBOARD_CONTROLLER", "GIMBAL", "ADSB", "CAMERA",
                       "ANTENNA_TRACKER", "CHARGING_STATION", "SERVO", "ODID", "FLARM",
                       "BATTERY", "PARACHUTE", "LOG", "OSD", "IMU", "GPS", "WINCH")

FIXES = {0: "none", 1: "none", 2: "2d", 3: "3d", 4: "dgps", 5: "rtk", 6: "rtk", 7: "3d", 8: "3d"}
_UNKNOWN_HEADING = 65535


@dataclass
class VehicleState:
    name: str
    system_id: int | None = None       # None: the first autopilot heard
    kind_override: str | None = None
    rate_hz: float = 1.0

    heartbeat: Any = None
    position: Any = None
    gps_fix: str = "none"
    battery_pct: int | None = None
    last_sent: datetime | None = None
    _armed_mode: tuple[bool, str | None] | None = field(default=None, repr=False)

    # ── reading ────────────────────────────────────────────────────

    def update(self, msg: Any) -> None:
        """Take one message; anything not from this vehicle is ignored."""
        kind = msg.get_type()
        src = msg.get_srcSystem()
        if kind == "HEARTBEAT":
            if (msg.type in NOT_A_VEHICLE or msg.autopilot == mav.MAV_AUTOPILOT_INVALID
                    or (self.system_id is not None and src != self.system_id)):
                return
            if self.system_id is None:
                self.system_id = src
            self.heartbeat = msg
            return
        if self.system_id is None or src != self.system_id:
            return
        if kind == "GLOBAL_POSITION_INT":
            self.position = msg
        elif kind == "GPS_RAW_INT":
            self.gps_fix = FIXES.get(int(msg.fix_type), "3d")
        elif kind == "SYS_STATUS":
            self.battery_pct = None if msg.battery_remaining < 0 else int(msg.battery_remaining)

    # ── what it says ───────────────────────────────────────────────

    @property
    def kind(self) -> str:
        if self.kind_override:
            return self.kind_override
        return KINDS.get(self.heartbeat.type, "unknown") if self.heartbeat else "unknown"

    @property
    def armed(self) -> bool:
        return bool(self.heartbeat and self.heartbeat.base_mode
                    & mav.MAV_MODE_FLAG_SAFETY_ARMED)

    @property
    def mode(self) -> str | None:
        if self.heartbeat is None:
            return None
        name = mavutil.mode_string_v10(self.heartbeat)
        return None if not name or name.startswith("Mode(") else name

    def due(self, now: datetime) -> bool:
        """A pose is due: none sent yet, the rate's interval has passed, or
        the vehicle armed, disarmed or changed mode. Never before the
        vehicle's first heartbeat (until then nothing says what it is)."""
        if self.heartbeat is None:
            return False
        if (self.armed, self.mode) != self._armed_mode:
            return True
        if self.last_sent is None:
            return True
        # 10% early is on time: the vehicle sends its telemetry in bursts at
        # the same rate, and a burst landing just under the interval would
        # otherwise skip a whole period (ArduPilot SITL at 1 Hz: gaps of 1 s
        # and 2 s alternated without the margin, a steady 1 s with it).
        return (now - self.last_sent).total_seconds() >= 0.9 / max(self.rate_hz, 0.01)

    def payload(self, now: datetime) -> dict[str, Any]:
        """The ``vehicle.pose.v1`` payload, and mark it sent."""
        p = self.position
        has_fix = p is not None and self.gps_fix != "none" and (p.lat or p.lon)
        rel = p.relative_alt / 1000.0 if p is not None else None
        out = {
            "vehicle": self.name, "kind": self.kind, "frame": "wgs84",
            "observed_at": now.isoformat(),
            "lat": p.lat / 1e7 if has_fix else None,
            "lon": p.lon / 1e7 if has_fix else None,
            "alt_m": round(p.alt / 1000.0, 2) if p is not None else None,
            "rel_alt_m": round(rel, 2) if rel is not None else None,
            "depth_m": (round(max(0.0, -rel), 2)
                        if rel is not None and self.kind == "underwater" else None),
            "heading_deg": (round(p.hdg / 100.0, 1)
                            if p is not None and p.hdg != _UNKNOWN_HEADING else None),
            "ground_speed_mps": (round(math.hypot(p.vx, p.vy) / 100.0, 2)
                                 if p is not None else None),
            "fix": self.gps_fix if p is not None else "none",
            "armed": self.armed, "mode": self.mode, "battery_pct": self.battery_pct,
        }
        self.last_sent = now
        self._armed_mode = (self.armed, self.mode)
        return out
