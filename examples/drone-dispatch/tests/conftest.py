# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A vehicle that builds real MAVLink 2 messages, and a link that keeps
what the app sends."""
from __future__ import annotations

import os

os.environ.setdefault("MAVLINK20", "1")

import pytest
from pymavlink.dialects.v20 import ardupilotmega as m

from dispatch.geo import Point
from dispatch.telemetry import Telemetry

HOME = (12.9716, 77.5946)
POOL = Point(camera="cam3", name="Pool", lat=12.9725, lon=77.5946)        # ~100 m north
GATE = Point(camera="cam4", name="Front Gate", lat=12.9716, lon=77.5960)  # ~150 m east
FAR = Point(camera="cam9", name="Far Field", lat=13.0716, lon=77.5946)    # ~11 km
YARD = Point(camera="cam5", name="Yard", lat=12.9716, lon=77.5960, alt_m=15)   # lower than the cruise height
MAST = Point(camera="cam6", name="Mast", lat=12.9725, lon=77.5946, alt_m=60)   # higher than it

GUIDED, RTL, LOITER, STABILIZE = 4, 6, 5, 0      # ArduCopter mode numbers


class Vehicle:
    def __init__(self, sysid=1, mav_type=m.MAV_TYPE_QUADROTOR, component=1):
        self.mav = m.MAVLink(None, srcSystem=sysid, srcComponent=component)
        self.mav_type = mav_type

    def _decode(self, msg):
        return m.MAVLink(None).decode(bytearray(msg.pack(self.mav)))

    def heartbeat(self, armed=False, mode=STABILIZE, mav_type=None, autopilot=None):
        base = m.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED | (m.MAV_MODE_FLAG_SAFETY_ARMED if armed else 0)
        return self._decode(self.mav.heartbeat_encode(
            self.mav_type if mav_type is None else mav_type,
            m.MAV_AUTOPILOT_ARDUPILOTMEGA if autopilot is None else autopilot, base, mode, 4))

    def position(self, at=HOME, rel=0.0, hdg=90.0):
        return self._decode(self.mav.global_position_int_encode(
            1000, int(at[0] * 1e7), int(at[1] * 1e7), int((900 + rel) * 1000), int(rel * 1000),
            0, 0, 0, int(hdg * 100)))

    def gps(self, fix=3):
        return self._decode(self.mav.gps_raw_int_encode(1000, fix, 0, 0, 0, 0, 0, 0, 0, 12))

    def battery(self, pct=90):
        return self._decode(self.mav.sys_status_encode(0, 0, 0, 500, 12000, 1500, pct, 0, 0, 0,
                                                       0, 0, 0))

    def param(self, name, value):
        return self._decode(self.mav.param_value_encode(name.encode(), float(value),
                                                        m.MAV_PARAM_TYPE_REAL32, 1000, 0))

    def text(self, words):
        return self._decode(self.mav.statustext_encode(m.MAV_SEVERITY_WARNING, words.encode()))


class Link:
    """What pymavlink's connection gives the app: an encoder whose sends are kept."""

    def __init__(self):
        self.sent = []
        self.mav = m.MAVLink(None, srcSystem=253, srcComponent=1)
        self.mav.send = lambda msg, **_: self.sent.append(msg)

    def commands(self):
        """(command id, params) of every COMMAND_LONG sent."""
        return [(x.command, (x.param1, x.param2, x.param7)) for x in self.sent
                if x.get_type() == "COMMAND_LONG"]

    def gotos(self):
        return [(x.lat_int / 1e7, x.lon_int / 1e7, x.alt) for x in self.sent
                if x.get_type() == "SET_POSITION_TARGET_GLOBAL_INT"]


@pytest.fixture()
def vehicle():
    return Vehicle()


def ready(vehicle, now=0.0, *, armed=False, mode=STABILIZE, at=HOME, rel=0.0, pct=90, fix=3,
          fence=1):
    """Telemetry of a drone that has reported everything, as of ``now``.
    ``fence`` is its FENCE_ENABLE; None = it never answered."""
    tel = Telemetry()
    feed(tel, vehicle, now, armed=armed, mode=mode, at=at, rel=rel, pct=pct, fix=fix)
    if fence is not None:
        report_fence(tel, vehicle, now, enable=fence)
    return tel


def report_fence(tel, vehicle, now=0.0, *, enable=1, radius=2000, top=120):
    """The autopilot's answers about its geofence. A fence that is on is
    judged only once its radius and height are known too."""
    tel.update(vehicle.param("FENCE_ENABLE", enable), now)
    if enable:
        tel.update(vehicle.param("FENCE_RADIUS", radius), now)
        tel.update(vehicle.param("FENCE_ALT_MAX", top), now)


def feed(tel, vehicle, now, *, armed, mode, at=HOME, rel=0.0, pct=90, fix=3):
    for msg in (vehicle.heartbeat(armed=armed, mode=mode), vehicle.position(at=at, rel=rel),
                vehicle.gps(fix), vehicle.battery(pct)):
        tel.update(msg, now)


def app_arms(mission, tel, vehicle, now):
    """The drone takes the steering mode and the mission sends its arm
    command: an "armed" seen after this is the mission's own doing."""
    feed(tel, vehicle, now, armed=False, mode=GUIDED)
    sent = mission.step(tel, now)
    assert [type(c).__name__ for c in sent] == ["Arm"], sent
