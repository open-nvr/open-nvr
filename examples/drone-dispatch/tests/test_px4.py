# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The same mission on PX4: its modes, its heights above sea level, its
geofence, and goals that never take the drone back from a pilot. What PX4
sends and accepts here is what its simulator (v1.x, SIH) did."""
from __future__ import annotations

import math
import struct

import pytest
from pymavlink.dialects.v20 import ardupilotmega as m

from dispatch.commands import encode
from dispatch.mission import (
    CLIMBING,
    ENROUTE,
    HOLDING,
    IDLE,
    ON_SCENE,
    PILOT,
    RETURNING,
    Disarm,
    Goto,
    Mission,
    Refused,
    Takeoff,
)
from dispatch.telemetry import Telemetry
from tests.conftest import HOME, POOL, Link, Vehicle

TAKEOFF, HOLD, RTL, LAND, POSCTL = (4, 2), (4, 3), (4, 5), (4, 6), (3, 0)
HOME_AMSL = 900.0                       # as conftest's Vehicle.position reports it


class PX4(Vehicle):
    def beat(self, mode, armed):
        return self.heartbeat(armed=armed, mode=mode[0] << 16 | mode[1] << 24,
                              autopilot=m.MAV_AUTOPILOT_PX4)

    def whole(self, name, value):
        """A whole number as PX4 sends it: its bits in the float field."""
        packed = struct.unpack("<f", struct.pack("<i", value))[0]
        return self._decode(self.mav.param_value_encode(name.encode(), packed,
                                                        m.MAV_PARAM_TYPE_INT32, 1000, 0))


def feed(tel, v, now, mode=HOLD, armed=False, at=HOME, rel=0.0, pct=90):
    for msg in (v.beat(mode, armed), v.position(at=at, rel=rel), v.gps(), v.battery(pct)):
        tel.update(msg, now)


def fence(tel, v, action=3, far=2000, top=120):
    for msg in (v.whole("GF_ACTION", action), v.param("GF_MAX_HOR_DIST", far),
                v.param("GF_MAX_VER_DIST", top)):
        tel.update(msg, 0.0)


@pytest.fixture()
def px4():
    v, tel = PX4(), Telemetry()
    feed(tel, v, 0.0)
    fence(tel, v)
    return v, tel


def names(commands):
    return [type(c).__name__ for c in commands]


def airborne(v, tel):
    """A mission on its way to the Pool, at 100 s."""
    mission = Mission()
    mission.dispatch(tel, POOL, "asha", 0.0)
    assert names(mission.step(tel, 1.0)) == ["Arm"]         # already in Hold: no mode to ask for
    feed(tel, v, 2.0, HOLD, armed=True)
    assert names(mission.step(tel, 2.0)) == ["Takeoff"]
    feed(tel, v, 6.0, TAKEOFF, armed=True, rel=12)          # PX4 goes to its take-off mode itself
    assert mission.step(tel, 6.0) == [] and mission.phase == CLIMBING
    feed(tel, v, 100.0, HOLD, armed=True, rel=30)
    assert names(mission.step(tel, 100.0)) == ["Goto"] and mission.phase == ENROUTE
    return mission


def test_a_whole_dispatch(px4):
    v, tel = px4
    mission = airborne(v, tel)
    feed(tel, v, 120.0, HOLD, armed=True, at=POOL.at, rel=30)
    mission.step(tel, 120.0)
    assert mission.phase == ON_SCENE
    mission.recall("asha", 121.0)
    assert [c.name for c in mission.step(tel, 121.0)] == ["RTL"]
    feed(tel, v, 122.0, RTL, armed=True, at=POOL.at, rel=30)
    assert mission.step(tel, 122.0) == [] and mission.phase == RETURNING
    feed(tel, v, 150.0, LAND, armed=True, rel=5)
    assert mission.step(tel, 150.0) == [] and mission.phase == RETURNING
    feed(tel, v, 160.0, LAND, armed=False)
    mission.step(tel, 160.0)
    assert mission.phase == IDLE and not mission.bad


def test_a_drone_in_another_mode_is_asked_for_hold(px4):
    v, tel = px4
    feed(tel, v, 0.0, POSCTL)
    mission = Mission()
    mission.dispatch(tel, POOL, "asha", 0.0)
    (msg,) = encode(Link().mav, mission.step(tel, 1.0)[0], tel)
    assert (msg.command, msg.param1, msg.param2, msg.param3) == (m.MAV_CMD_DO_SET_MODE, 1, 4, 3)


def test_a_pilot_outranks_the_app(px4):
    v, tel = px4
    mission = airborne(v, tel)
    feed(tel, v, 104.0, POSCTL, armed=True, rel=30)
    assert mission.step(tel, 104.0) == [] and mission.phase == PILOT
    assert "POSCTL" in mission.reason


def test_the_autopilots_own_return_is_a_return(px4):
    v, tel = px4
    mission = airborne(v, tel)
    feed(tel, v, 104.0, RTL, armed=True, rel=30)
    assert mission.step(tel, 104.0) == [] and mission.phase == RETURNING


def test_heights_go_out_above_sea_level(px4):
    _, tel = px4
    mav = Link().mav
    (up,) = encode(mav, Takeoff(30), tel)
    assert up.command == m.MAV_CMD_NAV_TAKEOFF and up.param7 == pytest.approx(HOME_AMSL + 30)
    (go,) = encode(mav, Goto(*POOL.at, 25), tel)
    assert go.get_type() == "COMMAND_INT" and go.command == m.MAV_CMD_DO_REPOSITION
    assert go.frame == m.MAV_FRAME_GLOBAL and go.z == pytest.approx(HOME_AMSL + 25)
    assert (go.x / 1e7, go.y / 1e7) == pytest.approx(POOL.at)
    assert math.isnan(go.param4)                            # heading as it is


def test_a_goal_never_asks_for_a_mode_change(px4):
    """With the change-mode flag, a goal on its way when a pilot takes over
    would take the drone back."""
    _, tel = px4
    (go,) = encode(Link().mav, Goto(*POOL.at, 25), tel)
    assert go.param2 == 0


def test_no_height_is_sent_before_homes_is_known():
    v, tel = PX4(), Telemetry()
    tel.update(v.beat(HOLD, True), 0.0)
    assert encode(Link().mav, Takeoff(30), tel) == encode(Link().mav, Goto(*POOL.at, 25), tel) == []
    assert len(encode(Link().mav, Disarm(), tel)) == 1


@pytest.mark.parametrize("setting, says", [
    ({"action": 2, "far": 0, "top": 0}, "GF_MAX_HOR_DIST and GF_MAX_VER_DIST are 0"),   # as PX4 ships
    ({"action": 0}, "GF_ACTION is 0"),
    ({"action": 1}, "GF_ACTION is 1"),                      # only a warning
    ({"far": 90}, r"outside the drone's own geofence \(radius 90 m\)"),
    ({"top": 20}, r"above the drone's own geofence \(height 20 m\)"),
])
def test_a_fence_that_would_not_stop_it_or_is_too_small_is_refused(px4, setting, says):
    v, tel = px4
    fence(tel, v, **setting)
    with pytest.raises(Refused, match=says):
        Mission().dispatch(tel, POOL, "asha", 0.0)


@pytest.mark.parametrize("setting", [{"far": 0}, {"top": 0}])
def test_a_distance_of_zero_is_no_limit_in_that_direction(px4, setting):
    v, tel = px4
    fence(tel, v, **setting)
    assert Mission().dispatch(tel, POOL, "asha", 0.0) == "dispatched"


def test_a_fence_not_fully_reported_is_refused():
    v, tel = PX4(), Telemetry()
    feed(tel, v, 0.0)
    tel.update(v.whole("GF_ACTION", 3), 0.0)
    tel.update(v.param("GF_MAX_HOR_DIST", 300), 0.0)
    with pytest.raises(Refused, match="has not reported whether its geofence is on"):
        Mission().dispatch(tel, POOL, "asha", 0.0)


def test_hold_stays_where_it_is(px4):
    v, tel = px4
    mission = airborne(v, tel)
    assert mission.hold(tel, "asha", 101.0)
    (go,) = mission.step(tel, 101.0)
    assert mission.phase == HOLDING and (go.lat, go.lon) == pytest.approx(HOME)
