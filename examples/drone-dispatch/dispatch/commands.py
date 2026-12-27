# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mission's commands as MAVLink messages.

Everything this app can make a vehicle do is in this file, and it is
short on purpose: change the flight mode, arm, disarm, take off and fly
to a point. There is no velocity, attitude or motor command, and nothing
that switches an output: the autopilot flies, and the drone carries
nothing this app can let go of.
"""
from __future__ import annotations

import math
from typing import Any

from pymavlink.dialects.v20 import ardupilotmega as mav

from .mission import GUIDED, Arm, Command, Disarm, Goto, SetMode, Takeoff
from .telemetry import Telemetry

#: Position only: ignore the velocity, acceleration and yaw fields.
_POSITION_ONLY = 0b0000_1111_1111_1000
#: PX4's (main, sub) numbers of the modes the mission asks for. It flies to
#: goals in Hold.
_PX4_MODES = {GUIDED: (4, 3), "RTL": (4, 5)}
_NAN = math.nan                         # "as it is", in a PX4 command


def encode(m: Any, cmd: Command, tel: Telemetry) -> list[Any]:
    """``cmd`` as messages for the vehicle ``tel`` describes; ``m`` is the
    link's MAVLink encoder. An unknown flight mode gives nothing to send."""
    sysid, comp = tel.system_id or 1, tel.component_id or 1
    if tel.is_px4 and not isinstance(cmd, Arm | Disarm):
        return _encode_px4(m, cmd, tel, sysid, comp)
    if isinstance(cmd, SetMode):
        number = tel.mode_number(cmd.name)
        if number is None:
            return []
        return [m.command_long_encode(sysid, comp, mav.MAV_CMD_DO_SET_MODE, 0,
                                      mav.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, number,
                                      0, 0, 0, 0, 0)]
    if isinstance(cmd, Arm | Disarm):
        return [m.command_long_encode(sysid, comp, mav.MAV_CMD_COMPONENT_ARM_DISARM, 0,
                                      1 if isinstance(cmd, Arm) else 0, 0, 0, 0, 0, 0, 0)]
    if isinstance(cmd, Takeoff):
        return [m.command_long_encode(sysid, comp, mav.MAV_CMD_NAV_TAKEOFF, 0,
                                      0, 0, 0, 0, 0, 0, cmd.alt_m)]
    if isinstance(cmd, Goto):
        return [m.set_position_target_global_int_encode(
            0, sysid, comp, mav.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT, _POSITION_ONLY,
            int(round(cmd.lat * 1e7)), int(round(cmd.lon * 1e7)), cmd.alt_m,
            0, 0, 0, 0, 0, 0, 0, 0)]
    return []


def _encode_px4(m: Any, cmd: Command, tel: Telemetry, sysid: int, comp: int) -> list[Any]:
    """The same commands for PX4. Its heights are above sea level, so nothing
    that has one is sent before home's height is known."""
    if isinstance(cmd, SetMode):
        numbers = _PX4_MODES.get(cmd.name)
        if numbers is None:
            return []
        return [m.command_long_encode(sysid, comp, mav.MAV_CMD_DO_SET_MODE, 0,
                                      mav.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, *numbers,
                                      0, 0, 0, 0)]
    if tel.home_amsl_m is None:
        return []
    if isinstance(cmd, Takeoff):
        return [m.command_long_encode(sysid, comp, mav.MAV_CMD_NAV_TAKEOFF, 0, _NAN, 0, 0, _NAN,
                                      _NAN, _NAN, tel.home_amsl_m + cmd.alt_m)]
    if isinstance(cmd, Goto):
        # Without MAV_DO_REPOSITION_FLAGS_CHANGE_MODE: in Hold PX4 goes there
        # (and acknowledges it as "unsupported"); in a mode a pilot chose it
        # ignores the goal. With the flag, a goal already on its way would
        # take the drone back from the pilot.
        return [m.command_int_encode(sysid, comp, mav.MAV_FRAME_GLOBAL, mav.MAV_CMD_DO_REPOSITION,
                                     0, 0, -1, 0, 0, _NAN, int(round(cmd.lat * 1e7)),
                                     int(round(cmd.lon * 1e7)), tel.home_amsl_m + cmd.alt_m)]
    return []
