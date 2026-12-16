# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A dispatch, step by step, on real MAVLink telemetry and a clock."""
from __future__ import annotations

import pytest
from pymavlink.dialects.v20 import ardupilotmega as m

from dispatch.mission import (
    ARMING,
    CLIMBING,
    ENROUTE,
    HOLDING,
    IDLE,
    ON_SCENE,
    PILOT,
    RETURNING,
    Arm,
    Disarm,
    Goto,
    Limits,
    Mission,
    Refused,
    SetMode,
    Takeoff,
)
from tests.conftest import FAR, GATE, GUIDED, HOME, LOITER, POOL, RTL, feed, ready


def fly_to_scene(mission, tel, vehicle, t=0.0):
    """Take a fresh mission to on_scene over the pool; returns the time."""
    mission.dispatch(tel, POOL, "asha", t)
    feed(tel, vehicle, t + 1, armed=True, mode=GUIDED)
    mission.step(tel, t + 1)
    feed(tel, vehicle, t + 10, armed=True, mode=GUIDED, rel=30)
    mission.step(tel, t + 10)
    feed(tel, vehicle, t + 30, armed=True, mode=GUIDED, at=POOL.at, rel=30)
    mission.step(tel, t + 30)
    assert mission.phase == ON_SCENE
    return t + 30


def test_a_dispatch_from_yes_to_landed(vehicle):
    mission, tel = Mission(), ready(vehicle)
    assert mission.dispatch(tel, POOL, "asha", 0.0) == "dispatched"
    assert mission.phase == ARMING and mission.home == HOME

    # Mode first, and only once it is GUIDED the arm.
    assert mission.step(tel, 0.0) == [SetMode("GUIDED")]
    assert mission.step(tel, 1.0) == []                     # not repeated inside resend_s
    feed(tel, vehicle, 3.5, armed=False, mode=GUIDED)
    assert mission.step(tel, 3.5) == [Arm()]

    feed(tel, vehicle, 5.0, armed=True, mode=GUIDED)
    assert mission.step(tel, 5.0) == [Takeoff(30.0)]
    assert mission.phase == CLIMBING

    feed(tel, vehicle, 9.0, armed=True, mode=GUIDED, rel=12.0)      # climbing: not asked again
    assert mission.step(tel, 9.0) == []
    feed(tel, vehicle, 15.0, armed=True, mode=GUIDED, rel=28.0)     # 90 % of the height counts
    assert mission.step(tel, 15.0) == [Goto(POOL.lat, POOL.lon, 30.0)]
    assert mission.phase == ENROUTE

    feed(tel, vehicle, 40.0, armed=True, mode=GUIDED, at=POOL.at, rel=30.0)
    assert mission.step(tel, 40.0) == []
    assert mission.phase == ON_SCENE

    # Its time on scene is up: home, with no one asking.
    feed(tel, vehicle, 341.0, armed=True, mode=GUIDED, at=POOL.at, rel=30.0)
    assert mission.step(tel, 341.0) == [SetMode("RTL")]
    assert mission.phase == RETURNING and mission.reason == "time on scene is up"

    feed(tel, vehicle, 345.0, armed=True, mode=RTL, at=POOL.at, rel=30.0)
    assert mission.step(tel, 345.0) == []                   # the autopilot is on its way
    feed(tel, vehicle, 400.0, armed=False, mode=RTL)
    assert mission.step(tel, 400.0) == []
    assert mission.phase == IDLE
    assert [p for _, p, _ in mission.events] == [
        ARMING, CLIMBING, ENROUTE, ON_SCENE, RETURNING, IDLE]


@pytest.mark.parametrize(("change", "words"), [
    ({"fix": 2}, "no GPS fix"),
    ({"pct": 40}, "battery at 40 %"),
    ({"armed": True}, "already armed"),
])
def test_a_dispatch_that_must_not_start_is_refused(vehicle, change, words):
    mission = Mission()
    with pytest.raises(Refused, match=words):
        mission.dispatch(ready(vehicle, **change), POOL, "asha", 0.0)
    assert mission.phase == IDLE


def test_refused_without_contact_out_of_range_or_for_another_kind_of_vehicle(vehicle):
    mission, tel = Mission(), ready(vehicle)
    with pytest.raises(Refused, match="no contact"):
        mission.dispatch(tel, POOL, "asha", 60.0)           # last heard a minute ago
    with pytest.raises(Refused, match="the limit is 1000 m"):
        mission.dispatch(tel, FAR, "asha", 0.0)
    rover = ready(type(vehicle)(mav_type=m.MAV_TYPE_GROUND_ROVER))
    with pytest.raises(Refused, match="not a multicopter"):
        mission.dispatch(rover, POOL, "asha", 0.0)


def test_a_ground_station_on_the_link_is_not_the_drone(vehicle):
    tel = ready(vehicle)
    gcs = type(vehicle)(sysid=255)
    tel.update(gcs.heartbeat(armed=True, mode=RTL, mav_type=m.MAV_TYPE_GCS,
                             autopilot=m.MAV_AUTOPILOT_INVALID), 1.0)
    tel.update(gcs.position(at=FAR.at, rel=99), 1.0)
    assert tel.system_id == 1 and not tel.armed and tel.at == pytest.approx(HOME)


def test_recall_in_flight_goes_home_and_before_takeoff_disarms(vehicle):
    mission, tel = Mission(), ready(vehicle)
    t = fly_to_scene(mission, tel, vehicle)
    assert mission.recall("asha", t + 1) is True
    assert mission.step(tel, t + 1) == [SetMode("RTL")]
    assert mission.phase == RETURNING and mission.reason == "recalled by asha"

    mission, tel = Mission(), ready(vehicle)
    mission.dispatch(tel, POOL, "asha", 0.0)
    feed(tel, vehicle, 1.0, armed=True, mode=GUIDED)        # armed, still on the ground
    assert mission.recall("asha", 1.0) is True
    assert mission.step(tel, 1.0) == [Disarm()]
    assert mission.phase == IDLE
    assert mission.step(tel, 2.0) == []
    assert Mission().recall("asha", 0.0) is False           # nothing out: nothing to recall


def test_low_battery_sends_it_home(vehicle):
    mission, tel = Mission(), ready(vehicle)
    t = fly_to_scene(mission, tel, vehicle)
    feed(tel, vehicle, t + 5, armed=True, mode=GUIDED, at=POOL.at, rel=30, pct=30)
    assert mission.step(tel, t + 5) == [SetMode("RTL")]
    assert mission.reason == "battery at 30 %"


def test_a_pilot_who_takes_over_is_left_alone(vehicle):
    mission, tel = Mission(), ready(vehicle)
    t = fly_to_scene(mission, tel, vehicle)
    feed(tel, vehicle, t + 2, armed=True, mode=LOITER, at=POOL.at, rel=30)
    assert mission.step(tel, t + 2) == []
    assert mission.phase == PILOT and "LOITER" in mission.reason
    for dt in (10, 400, 900):                               # never again, whatever the clock says
        feed(tel, vehicle, t + dt, armed=True, mode=LOITER, at=POOL.at, rel=30, pct=10)
        assert mission.step(tel, t + dt) == []
    with pytest.raises(Refused, match="busy"):
        mission.dispatch(tel, GATE, "asha", t + 900)
    feed(tel, vehicle, t + 950, armed=False, mode=LOITER)
    mission.step(tel, t + 950)
    assert mission.phase == IDLE


def test_the_autopilots_own_return_is_followed_not_fought(vehicle):
    mission, tel = Mission(), ready(vehicle)
    mission.dispatch(tel, POOL, "asha", 0.0)
    feed(tel, vehicle, 1.0, armed=True, mode=GUIDED)
    mission.step(tel, 1.0)
    feed(tel, vehicle, 8.0, armed=True, mode=RTL, rel=12)   # a failsafe on the vehicle
    assert mission.step(tel, 8.0) == []
    assert mission.phase == RETURNING and "RTL" in mission.reason


def test_a_drone_that_will_not_arm_gives_the_autopilots_reason(vehicle):
    mission, tel = Mission(), ready(vehicle)
    mission.dispatch(tel, POOL, "asha", 0.0)
    feed(tel, vehicle, 50.0, armed=False, mode=GUIDED)
    tel.update(vehicle.text("PreArm: Compass not calibrated"), 50.0)
    assert mission.step(tel, 50.0) == [Arm()]
    feed(tel, vehicle, 91.0, armed=False, mode=GUIDED)
    assert mission.step(tel, 91.0) == []
    assert mission.phase == IDLE
    assert mission.reason == "could not arm: PreArm: Compass not calibrated"


def test_a_drone_that_does_not_climb_is_sent_home(vehicle):
    mission, tel = Mission(), ready(vehicle)
    mission.dispatch(tel, POOL, "asha", 0.0)
    feed(tel, vehicle, 1.0, armed=True, mode=GUIDED)
    mission.step(tel, 1.0)
    feed(tel, vehicle, 62.0, armed=True, mode=GUIDED, rel=3)
    assert mission.step(tel, 62.0) == [SetMode("RTL")]
    assert mission.reason == "did not reach its height"


def test_nothing_is_sent_while_the_link_is_down(vehicle):
    mission, tel = Mission(), ready(vehicle)
    t = fly_to_scene(mission, tel, vehicle)
    assert mission.step(tel, t + 30) == []                  # 30 s of silence
    assert mission.phase == ON_SCENE


def test_a_drone_already_out_is_sent_to_a_new_point(vehicle):
    mission, tel = Mission(), ready(vehicle)
    t = fly_to_scene(mission, tel, vehicle)
    assert mission.dispatch(tel, GATE, "ravi", t + 5) == "retargeted"
    assert mission.step(tel, t + 5) == [Goto(GATE.lat, GATE.lon, 30.0)]
    assert mission.phase == ENROUTE and mission.home == HOME
    feed(tel, vehicle, t + 6, armed=True, mode=GUIDED, at=POOL.at, rel=30)
    with pytest.raises(Refused, match="from home"):         # range is from home, not from here
        mission.dispatch(tel, FAR, "ravi", t + 6)


def test_hold_stops_it_where_it_is_until_its_time_is_up(vehicle):
    mission, tel = Mission(limits=Limits(on_scene_max_s=60)), ready(vehicle)
    mission.dispatch(tel, POOL, "asha", 0.0)
    feed(tel, vehicle, 1.0, armed=True, mode=GUIDED)
    mission.step(tel, 1.0)
    feed(tel, vehicle, 10.0, armed=True, mode=GUIDED, rel=30)
    mission.step(tel, 10.0)
    halfway = ((HOME[0] + POOL.lat) / 2, HOME[1])
    feed(tel, vehicle, 20.0, armed=True, mode=GUIDED, at=halfway, rel=30)
    assert mission.hold(tel, "asha", 20.0) is True
    (goto,) = mission.step(tel, 20.0)
    assert (goto.lat, goto.lon, goto.alt_m) == pytest.approx((*halfway, 30.0))
    assert mission.phase == HOLDING
    feed(tel, vehicle, 81.0, armed=True, mode=GUIDED, at=halfway, rel=30)
    assert mission.step(tel, 81.0) == [SetMode("RTL")]
    assert Mission().hold(tel, "asha", 0.0) is False
