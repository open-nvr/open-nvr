# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mission's commands as MAVLink messages.

Everything this app can make a vehicle do is in this file, and it is
short on purpose: change the flight mode, arm, disarm, take off, fly to
a point, and switch one payload output. There is no velocity, attitude
or motor command: the autopilot flies.
"""
from __future__ import annotations

from typing import Any

from pymavlink.dialects.v20 import ardupilotmega as mav

from .mission import Arm, Command, Disarm, Goto, SetMode, Takeoff
from .telemetry import Telemetry

#: Position only: ignore the velocity, acceleration and yaw fields.
_POSITION_ONLY = 0b0000_1111_1111_1000


def encode(m: Any, cmd: Command, tel: Telemetry) -> list[Any]:
    """``cmd`` as messages for the vehicle ``tel`` describes; ``m`` is the
    link's MAVLink encoder. An unknown flight mode gives nothing to send."""
    sysid, comp = tel.system_id or 1, tel.component_id or 1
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


def payload(m: Any, tel: Telemetry, output: dict[str, Any], release: bool) -> list[Any]:
    """Switch the payload output: a servo (``{type: servo, channel, release_pwm,
    hold_pwm}``) or a relay (``{type: relay, number}``)."""
    sysid, comp = tel.system_id or 1, tel.component_id or 1
    if output.get("type") == "relay":
        return [m.command_long_encode(sysid, comp, mav.MAV_CMD_DO_SET_RELAY, 0,
                                      int(output.get("number", 0)), 1 if release else 0,
                                      0, 0, 0, 0, 0)]
    pwm = output.get("release_pwm", 1900) if release else output.get("hold_pwm", 1100)
    return [m.command_long_encode(sysid, comp, mav.MAV_CMD_DO_SET_SERVO, 0,
                                  int(output.get("channel", 9)), int(pwm), 0, 0, 0, 0, 0)]
