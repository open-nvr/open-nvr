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
from dispatch.telemetry import Telemetry
from tests.conftest import (
    FAR,
    GATE,
    GUIDED,
    HOME,
    LOITER,
    MAST,
    POOL,
    RTL,
    YARD,
    app_arms,
    feed,
    ready,
    report_fence,
)


def fly_to_scene(mission, tel, vehicle, t=0.0):
    """Take a fresh mission to on_scene over the pool; returns the time."""
    mission.dispatch(tel, POOL, "asha", t)
    app_arms(mission, tel, vehicle, t)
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
    app_arms(mission, tel, vehicle, 0.0)
    feed(tel, vehicle, 1.0, armed=True, mode=GUIDED)        # armed, still on the ground
    assert mission.recall("asha", 1.0) is True
    assert mission.step(tel, 1.0) == [Disarm()]
    assert mission.phase == IDLE
    assert mission.step(tel, 2.0) == []                     # asked a moment ago: not yet again
    feed(tel, vehicle, 5.0, armed=False, mode=GUIDED)
    assert mission.step(tel, 5.0) == []
    assert Mission().recall("asha", 0.0) is False           # nothing out: nothing to recall


def test_a_cancel_that_crosses_the_arm_command_still_disarms(vehicle):
    mission, tel = Mission(), ready(vehicle, mode=GUIDED)
    mission.dispatch(tel, POOL, "asha", 0.0)
    assert mission.step(tel, 0.5) == [Arm()]
    assert mission.recall("asha", 0.7) is True               # the autopilot has not said "armed" yet
    assert mission.step(tel, 1.0) == []
    feed(tel, vehicle, 2.0, armed=True, mode=GUIDED)         # and now it has
    assert mission.step(tel, 2.0) == [Disarm()] and mission.phase == IDLE
    feed(tel, vehicle, 30.0, armed=True, mode=GUIDED)        # long after: someone else's arming is theirs
    assert mission.step(tel, 30.0) == []


def test_a_pilot_who_takes_over_on_the_way_home_is_left_alone(vehicle):
    mission, tel = Mission(), ready(vehicle)
    t = fly_to_scene(mission, tel, vehicle)
    mission.recall("asha", t + 1)
    assert mission.step(tel, t + 1) == [SetMode("RTL")]
    assert mission.step(tel, t + 5) == [SetMode("RTL")]      # still as it was: asked again
    feed(tel, vehicle, t + 6, armed=True, mode=RTL, at=POOL.at, rel=30)
    assert mission.step(tel, t + 6) == [] and mission.phase == RETURNING
    feed(tel, vehicle, t + 9, armed=True, mode=LOITER, at=POOL.at, rel=30)
    assert mission.step(tel, t + 9) == [] and mission.phase == PILOT
    assert "on the way home (LOITER)" in mission.reason
    assert mission.step(tel, t + 20) == []                   # nothing more is sent
    feed(tel, vehicle, t + 60, armed=False, mode=LOITER)
    mission.step(tel, t + 60)
    assert mission.phase == IDLE

    mission, tel = Mission(), ready(vehicle)                 # the pilot's switch comes before RTL is taken up
    t = fly_to_scene(mission, tel, vehicle)
    mission.recall("asha", t + 1)
    feed(tel, vehicle, t + 1, armed=True, mode=LOITER, at=POOL.at, rel=30)
    assert mission.step(tel, t + 1) == [] and mission.phase == PILOT

    mission, tel = Mission(), ready(vehicle)                 # back to GUIDED after RTL: also a person's choice
    t = fly_to_scene(mission, tel, vehicle)
    mission.recall("asha", t + 1)
    feed(tel, vehicle, t + 2, armed=True, mode=RTL, at=POOL.at, rel=30)
    mission.step(tel, t + 2)
    feed(tel, vehicle, t + 4, armed=True, mode=GUIDED, at=POOL.at, rel=30)
    assert mission.step(tel, t + 4) == [] and mission.phase == PILOT


def test_a_drone_that_does_not_reach_its_point_or_loses_its_position_is_sent_home(vehicle):
    mission, tel = Mission(limits=Limits(enroute_timeout_s=60)), ready(vehicle)
    mission.dispatch(tel, POOL, "asha", 0.0)
    app_arms(mission, tel, vehicle, 0.0)
    feed(tel, vehicle, 1.0, armed=True, mode=GUIDED, rel=30)
    mission.step(tel, 1.0)
    assert mission.phase == ENROUTE
    feed(tel, vehicle, 50.0, armed=True, mode=GUIDED, rel=30)
    assert mission.step(tel, 50.0) == [Goto(POOL.lat, POOL.lon, 30.0)]
    feed(tel, vehicle, 62.0, armed=True, mode=GUIDED, rel=30)
    assert mission.step(tel, 62.0) == [SetMode("RTL")]
    assert mission.phase == RETURNING and mission.reason == "did not reach Pool in time"

    mission, tel = Mission(), ready(vehicle)
    mission.dispatch(tel, POOL, "asha", 0.0)
    app_arms(mission, tel, vehicle, 0.0)
    feed(tel, vehicle, 1.0, armed=True, mode=GUIDED, rel=30)
    mission.step(tel, 1.0)
    for now in (5.0, 9.0, 13.0):                             # heartbeats only: the position has stopped
        tel.update(vehicle.heartbeat(armed=True, mode=GUIDED), now)
    assert mission.step(tel, 13.0) == [SetMode("RTL")]
    assert mission.reason == "the drone stopped reporting its position"


def test_a_battery_reading_lost_in_flight_sends_it_home_and_a_late_arm_after_the_timeout_is_disarmed(vehicle):
    mission, tel = Mission(), ready(vehicle)
    t = fly_to_scene(mission, tel, vehicle)
    feed(tel, vehicle, t + 1, armed=True, mode=GUIDED, at=POOL.at, rel=30, pct=-1)
    assert tel.battery_pct is None
    assert mission.step(tel, t + 1) == [SetMode("RTL")]
    assert mission.reason == "the drone stopped reporting its battery" and len(mission.events) - 1 in mission.bad

    mission, tel = Mission(), ready(vehicle, mode=GUIDED)
    mission.dispatch(tel, POOL, "asha", 0.0)
    for now in (1.0, 45.0, 89.0):
        feed(tel, vehicle, now, armed=False, mode=GUIDED)
        mission.step(tel, now)
    feed(tel, vehicle, 91.0, armed=False, mode=GUIDED)
    assert mission.step(tel, 91.0) == [] and mission.phase == IDLE and mission.reason.startswith("could not arm")
    feed(tel, vehicle, 92.0, armed=True, mode=GUIDED)        # the last arm command lands after all
    assert mission.step(tel, 92.0) == [Disarm()]


def test_refused_for_an_unknown_autopilot_no_battery_reading_a_stale_position_or_an_unnamed_vehicle_among_several(vehicle):
    other = Telemetry()
    other.update(vehicle.heartbeat(autopilot=m.MAV_AUTOPILOT_GENERIC, mode=4), 0.0)
    for msg in (vehicle.position(), vehicle.gps(), vehicle.battery()):
        other.update(msg, 0.0)
    assert other.mode == "4"                          # never read through ArduPilot's table
    with pytest.raises(Refused, match="neither ArduPilot nor PX4"):
        Mission().dispatch(other, POOL, "asha", 0.0)

    tel = ready(vehicle)
    tel.battery_pct = None
    with pytest.raises(Refused, match="no battery level"):
        Mission().dispatch(tel, POOL, "asha", 0.0)

    tel = ready(vehicle)
    tel.update(vehicle.heartbeat(), 20.0)                    # heard just now, position 20 s old
    with pytest.raises(Refused, match="stopped reporting its position"):
        Mission().dispatch(tel, POOL, "asha", 20.0)

    tel, other = ready(vehicle), type(vehicle)(sysid=2)
    tel.update(other.heartbeat(), 0.0)
    assert tel.system_id == 1 and tel.others == {2}
    with pytest.raises(Refused, match="set vehicle.system_id"):
        Mission().dispatch(tel, POOL, "asha", 0.0)
    named = Telemetry(system_id=1)                           # the config said which: two on the link is fine
    feed(named, vehicle, 0.0, armed=False, mode=0)
    report_fence(named, vehicle)
    named.update(other.heartbeat(), 0.0)
    assert Mission().dispatch(named, POOL, "asha", 0.0) == "dispatched"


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
    app_arms(mission, tel, vehicle, 0.0)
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
    app_arms(mission, tel, vehicle, 0.0)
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
    app_arms(mission, tel, vehicle, 0.0)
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


def airborne(mission, tel, vehicle, point, t=0.0):
    """Dispatch to ``point`` and climb to the cruise height; returns the time."""
    mission.dispatch(tel, point, "asha", t)
    app_arms(mission, tel, vehicle, t)
    feed(tel, vehicle, t + 1, armed=True, mode=GUIDED)
    mission.step(tel, t + 1)
    feed(tel, vehicle, t + 10, armed=True, mode=GUIDED, rel=30)
    return t + 10


def test_the_leg_is_flown_at_the_cruise_height_and_the_points_height_is_taken_over_the_point(vehicle):
    # A point lower than the cruise height: across at 30 m, down to 15 m only over it.
    mission, tel = Mission(), ready(vehicle)
    t = airborne(mission, tel, vehicle, YARD)
    assert mission.step(tel, t) == [Goto(YARD.lat, YARD.lon, 30.0)]
    halfway = (HOME[0], (HOME[1] + YARD.lon) / 2)
    feed(tel, vehicle, t + 15, armed=True, mode=GUIDED, at=halfway, rel=30)
    assert mission.step(tel, t + 15) == [Goto(YARD.lat, YARD.lon, 30.0)]
    feed(tel, vehicle, t + 30, armed=True, mode=GUIDED, at=YARD.at, rel=30)
    assert mission.step(tel, t + 30) == [Goto(YARD.lat, YARD.lon, 15.0)]
    assert mission.phase == ON_SCENE

    # A point higher than it: the leg is flown at the point's height.
    mission, tel = Mission(), ready(vehicle)
    t = airborne(mission, tel, vehicle, MAST)
    assert mission.step(tel, t) == [Goto(MAST.lat, MAST.lon, 60.0)]
    feed(tel, vehicle, t + 30, armed=True, mode=GUIDED, at=MAST.at, rel=60)
    assert mission.step(tel, t + 30) == [] and mission.phase == ON_SCENE


def test_a_drone_sent_on_from_a_low_point_climbs_where_it_is_before_it_leaves(vehicle):
    mission, tel = Mission(), ready(vehicle)
    t = airborne(mission, tel, vehicle, YARD)
    mission.step(tel, t)
    feed(tel, vehicle, t + 30, armed=True, mode=GUIDED, at=YARD.at, rel=30)
    mission.step(tel, t + 30)
    feed(tel, vehicle, t + 40, armed=True, mode=GUIDED, at=YARD.at, rel=15)     # down over the yard
    assert mission.dispatch(tel, POOL, "ravi", t + 40) == "retargeted"
    assert mission.step(tel, t + 40) == [Goto(YARD.lat, YARD.lon, 30.0)]         # up first, in place
    feed(tel, vehicle, t + 44, armed=True, mode=GUIDED, at=YARD.at, rel=22)
    assert mission.step(tel, t + 44) == [Goto(YARD.lat, YARD.lon, 30.0)]
    feed(tel, vehicle, t + 46, armed=True, mode=GUIDED, at=YARD.at, rel=29)
    assert mission.step(tel, t + 46) == [Goto(POOL.lat, POOL.lon, 30.0)]         # then across, at once


def test_a_series_of_retargets_cannot_keep_the_drone_out_past_its_time(vehicle):
    limits = Limits(on_scene_max_s=300, max_mission_s=600)
    mission, tel = Mission(limits=limits), ready(vehicle)
    t = fly_to_scene(mission, tel, vehicle)                  # armed at t = 1
    for i, point in enumerate((GATE, POOL, GATE), start=1):  # each retarget restarts the time on scene
        now = t + 150 * i
        feed(tel, vehicle, now, armed=True, mode=GUIDED, at=mission.target.at, rel=30)
        assert mission.dispatch(tel, point, "ravi", now) == "retargeted"
        feed(tel, vehicle, now + 20, armed=True, mode=GUIDED, at=point.at, rel=30)
        mission.step(tel, now + 20)
        assert mission.phase == ON_SCENE
    feed(tel, vehicle, 600.0, armed=True, mode=GUIDED, at=GATE.at, rel=30)
    assert mission.step(tel, 600.0) == []                    # 599 s after it armed
    feed(tel, vehicle, 601.5, armed=True, mode=GUIDED, at=GATE.at, rel=30)
    assert mission.step(tel, 601.5) == [SetMode("RTL")]
    assert mission.phase == RETURNING and mission.reason == "its time out is up"
    assert not mission.bad                                   # a planned end, like the time on scene


def test_only_the_autopilots_word_is_the_vehicles_state(vehicle):
    mission, tel = Mission(), ready(vehicle)
    t = fly_to_scene(mission, tel, vehicle)
    # A companion computer on the same vehicle: its own heartbeat (never
    # armed, its own "mode") and a status with no battery in it.
    companion = type(vehicle)(component=m.MAV_COMP_ID_ONBOARD_COMPUTER)
    tel.update(companion.heartbeat(armed=False, mode=LOITER), t + 1)
    tel.update(companion.battery(pct=-1), t + 1)
    tel.update(companion.position(at=FAR.at, rel=0), t + 1)
    assert tel.armed and tel.mode == "GUIDED" and tel.battery_pct == 90
    assert tel.at == pytest.approx(POOL.at) and tel.component_id == 1
    feed(tel, vehicle, t + 2, armed=True, mode=GUIDED, at=POOL.at, rel=30)
    assert mission.step(tel, t + 2) == [] and mission.phase == ON_SCENE and not mission.bad

    # Heard before the autopilot, a companion does not keep the vehicle's voice.
    tel = Telemetry()
    tel.update(companion.heartbeat(armed=False, mode=LOITER), 0.0)
    tel.update(vehicle.heartbeat(armed=True, mode=GUIDED), 0.0)
    tel.update(companion.heartbeat(armed=False, mode=LOITER), 0.1)
    assert tel.component_id == 1 and tel.armed and tel.mode == "GUIDED"


def test_no_dispatch_while_the_vehicles_own_geofence_is_off_or_unknown(vehicle):
    with pytest.raises(Refused, match="not reported whether its geofence is on"):
        Mission().dispatch(ready(vehicle, fence=None), POOL, "asha", 0.0)
    with pytest.raises(Refused, match="geofence is off"):
        Mission().dispatch(ready(vehicle, fence=0), POOL, "asha", 0.0)
    no_fence = Mission(limits=Limits(require_fence=False))
    assert no_fence.dispatch(ready(vehicle, fence=0), POOL, "asha", 0.0) == "dispatched"


def test_a_point_outside_the_vehicles_own_geofence_is_refused_with_the_reason(vehicle):
    # ArduPilot ignores a goal outside its fence without a word: the drone
    # would take off and then stay where it is.
    tel = ready(vehicle)
    for name, value in (("FENCE_TYPE", 7), ("FENCE_RADIUS", 150), ("FENCE_ALT_MAX", 50),
                        ("FENCE_MARGIN", 2)):
        tel.update(vehicle.param(name, value), 0.0)
    assert Mission().dispatch(tel, POOL, "asha", 0.0) == "dispatched"            # 100 m out, 30 m up
    with pytest.raises(Refused, match=r"152 m from home, outside the drone's own geofence \(radius 150 m\)"):
        Mission().dispatch(tel, GATE, "asha", 0.0)
    with pytest.raises(Refused, match=r"flown at 60 m, above the drone's own geofence \(height 50 m\)"):
        Mission().dispatch(tel, MAST, "asha", 0.0)
    tel.update(vehicle.param("FENCE_TYPE", 4), 0.0)                              # a polygon only: not judged here
    assert Mission().dispatch(tel, GATE, "asha", 0.0) == "dispatched"
