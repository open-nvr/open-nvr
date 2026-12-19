# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The app around the mission: config, actions, and what goes on the wire."""
from __future__ import annotations

import json

import pytest
from pymavlink.dialects.v20 import ardupilotmega as m

from drone_dispatch import MANIFEST, DroneDispatch, parse_config
from tests.conftest import GUIDED, POOL, Link, feed

CONFIG = {
    "vehicle": {"name": "patrol-1", "connection": "tcp:sitl:5762"},
    "points": [{"camera": 3, "name": "Pool", "lat": POOL.lat, "lon": POOL.lon},
               {"camera": "cam4", "name": "Front Gate", "lat": 12.9716, "lon": 77.5960,
                "alt_m": 15}],
}


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Alerts:
    def __init__(self):
        self.fired = []

    def fire(self, alert):
        self.fired.append(alert)

    def close(self):
        pass


@pytest.fixture()
def rig(vehicle, tmp_path):
    clock, link, alerts = Clock(), Link(), Alerts()
    cfg = parse_config({**CONFIG, "log_path": str(tmp_path / "dispatch.jsonl")})
    app = DroneDispatch(cfg, alerts=alerts, link=link, clock=clock)
    feed(app.tel, vehicle, 0.0, armed=False, mode=0)
    app.tel.update(vehicle.param("FENCE_ENABLE", 1), 0.0)
    return app, link, clock, alerts, vehicle, tmp_path


def test_only_dispatch_needs_a_persons_yes_and_nothing_switches_an_output():
    confirm = {a.name: a.confirm for a in MANIFEST.actions}
    # Stopping must never wait for a confirmation. There is no action that lets go of a payload.
    assert confirm == {"dispatch": True, "recall": False, "hold": False}


def test_a_whole_dispatch_on_the_wire(rig):
    app, link, clock, alerts, vehicle, tmp_path = rig
    out = app.on_action("dispatch", {"camera": "3", "_actor": "asha"})
    assert out == {"ok": True, "result": "dispatched", "to": "Pool", "phase": "arming"}

    app.tick(link)
    assert link.commands() == [(m.MAV_CMD_DO_SET_MODE, (1.0, 4.0, 0.0))]       # GUIDED is 4
    clock.t = 4.0
    feed(app.tel, vehicle, 4.0, armed=False, mode=GUIDED)
    app.tick(link)
    assert link.commands()[-1] == (m.MAV_CMD_COMPONENT_ARM_DISARM, (1.0, 0.0, 0.0))
    clock.t = 6.0
    feed(app.tel, vehicle, 6.0, armed=True, mode=GUIDED)
    app.tick(link)
    assert link.commands()[-1] == (m.MAV_CMD_NAV_TAKEOFF, (0.0, 0.0, 30.0))
    clock.t = 16.0
    feed(app.tel, vehicle, 16.0, armed=True, mode=GUIDED, rel=30)
    app.tick(link)
    assert link.gotos() == [pytest.approx((POOL.lat, POOL.lon, 30.0))]
    goto = link.sent[-1]
    assert goto.coordinate_frame == m.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT
    assert goto.type_mask == 0b0000_1111_1111_1000                              # position only

    clock.t = 40.0
    feed(app.tel, vehicle, 40.0, armed=True, mode=GUIDED, at=POOL.at, rel=30)
    app.tick(link)
    assert app.state_snapshot()["dispatch"]["phase"] == "on_scene"
    assert app.state_snapshot()["dispatch"]["distance_m"] == 0.0

    with pytest.raises(KeyError):
        app.on_action("release", {"_actor": "asha"})          # no such action: nothing is let go of
    assert not [c for c, _ in link.commands() if c in (m.MAV_CMD_DO_SET_SERVO, m.MAV_CMD_DO_SET_RELAY)]

    assert app.on_action("recall", {"_actor": "asha"})["result"] == "recalled"
    app.tick(link)
    assert link.commands()[-1] == (m.MAV_CMD_DO_SET_MODE, (1.0, 6.0, 0.0))     # RTL is 6
    clock.t = 90.0
    feed(app.tel, vehicle, 90.0, armed=False, mode=6)
    app.tick(link)

    assert [a.alert_type for a in alerts.fired] == [
        "drone_arming", "drone_climbing", "drone_enroute", "drone_on_scene",
        "drone_returning", "drone_idle"]
    assert {a.camera_id for a in alerts.fired} == {"cam3"}
    (row,) = [json.loads(x) for x in (tmp_path / "dispatch.jsonl").read_text().splitlines()]
    assert row["to"] == "Pool" and row["by"] == "asha" and row["outcome"] == "recalled by asha"
    assert app.state_snapshot()["history"][0]["took_s"] == 90.0
    # Every message went to the vehicle heard on the link, and to no one else.
    assert {x.target_system for x in link.sent} == {1}


def test_a_second_dispatch_announces_only_its_own_events(rig):
    app, link, clock, alerts, vehicle, _ = rig
    app.on_action("dispatch", {"camera": "pool"})
    app.tick(link)
    app.on_action("recall", {})
    app.tick(link)
    first = len(alerts.fired)
    clock.t = 10.0
    feed(app.tel, vehicle, 10.0, armed=False, mode=0)
    app.on_action("dispatch", {"camera": "Front Gate"})
    app.tick(link)
    assert [a.alert_type for a in alerts.fired[first:]] == ["drone_arming"]


def test_what_went_wrong_is_a_loud_alert_and_the_rest_are_quiet(rig):
    app, link, clock, alerts, vehicle, _ = rig
    assert parse_config({**CONFIG, "limits": {"max_range_m": 5000, "enroute_timeout_s": 1000,
                                               "max_mission_s": 1800}}).limits.max_range_m == 5000
    app.on_action("dispatch", {"camera": "3", "_actor": "asha"})
    for now, kw in ((1.0, dict(armed=True, mode=GUIDED, rel=30)), (2.0, dict(armed=True, mode=GUIDED, at=POOL.at, rel=30))):
        clock.t = now
        feed(app.tel, vehicle, now, **kw)
        app.tick(link)
    app.on_action("recall", {"_actor": "asha"})
    for now in (3.0, 10.0, 20.0, 30.0):                      # RTL asked for; the drone stays in GUIDED
        clock.t = now
        feed(app.tel, vehicle, now, armed=True, mode=GUIDED, at=POOL.at, rel=30)
        app.tick(link)
    loud = [a for a in alerts.fired if a.severity == "high"]
    assert [a.alert_type for a in loud] == ["drone_problem"] and "has not taken up the return" in loud[0].title
    assert {a.severity for a in alerts.fired if a is not loud[0]} == {"low"}
    assert app.state_snapshot()["dispatch"]["return_not_taken_up"] is True
    assert link.commands()[-1][0] == m.MAV_CMD_DO_SET_MODE   # and it is still being asked
    clock.t = 40.0
    feed(app.tel, vehicle, 40.0, armed=True, mode=6, at=POOL.at, rel=30)
    app.tick(link)
    assert app.state_snapshot()["dispatch"]["return_not_taken_up"] is False


def test_what_cannot_be_done_says_why(rig):
    app, link, clock, *_ = rig
    out = app.on_action("dispatch", {"camera": "12"})
    assert out["ok"] is False and "Pool (cam3)" in out["error"]
    assert app.on_action("hold", {})["ok"] is False
    assert app.on_action("recall", {})["result"] == "nothing to recall"
    clock.t = 60.0                                           # the drone went quiet
    out = app.on_action("dispatch", {"camera": "3"})
    assert out == {"ok": False, "error": "Not sent: no contact with the drone."}
    assert app.not_ready_reason() == "no contact with patrol-1"
    with pytest.raises(KeyError):
        app.on_action("land_on_roof", {})
    app.tick(link)
    assert link.sent == []


def test_dry_run_decides_everything_and_sends_nothing(vehicle):
    clock, link = Clock(), Link()
    app = DroneDispatch(parse_config({**CONFIG, "dry_run": True}), link=link, clock=clock)
    feed(app.tel, vehicle, 0.0, armed=False, mode=0)
    app.tel.update(vehicle.param("FENCE_ENABLE", 1), 0.0)
    assert app.on_action("dispatch", {"camera": "3"})["ok"] is True
    app.tick(link)
    assert link.sent == [] and app.sent == ["SetMode(name='GUIDED')"]


@pytest.mark.parametrize(("change", "words"), [
    ({"vehicle": {"name": "x"}}, "needs name and connection"),
    ({"points": []}, "at least one"),
    ({"points": [{"camera": "pool", "lat": 1, "lon": 1}]}, "camera id"),
    ({"points": [{"camera": 3, "lat": 91, "lon": 1}]}, "lat is between"),
    ({"points": [{"camera": 3, "lat": 1, "lon": 1}, {"camera": "cam3", "lat": 2, "lon": 2}]},
     "two points"),
    ({"limits": {"cruise_alt_m": 500}}, "cruise_alt_m is between"),
    ({"limits": {"speed": 9}}, "not a limit"),
    ({"limits": {"min_battery_pct": 30, "rtl_battery_pct": 40}}, "must be below"),
    ({"payload": {"type": "servo", "channel": 9}}, "switches no output"),
    ({"limits": {"enroute_timeout_s": 5}}, "enroute_timeout_s is between"),
    ({"limits": {"max_range_m": 5000}}, "needs enroute_timeout_s of at least 1000"),
    ({"limits": {"max_mission_s": 400}}, "max_mission_s must be at least 500"),
    ({"limits": {"require_fence": "no"}}, "require_fence is true or false"),
])
def test_a_config_that_cannot_fly_is_refused(change, words):
    with pytest.raises(ValueError, match=words):
        parse_config({**CONFIG, **change})


def test_limits_and_point_heights_are_read():
    cfg = parse_config({**CONFIG, "limits": {"cruise_alt_m": 20, "rtl_battery_pct": 25}})
    assert cfg.limits.cruise_alt_m == 20.0 and cfg.limits.rtl_battery_pct == 25
    assert [(p.camera, p.alt_m) for p in cfg.points] == [("cam3", None), ("cam4", 15.0)]
    assert cfg.limits.max_mission_s == 1200.0 and cfg.limits.require_fence is True
    cfg = parse_config({**CONFIG, "limits": {"max_mission_s": 900, "require_fence": False}})
    assert cfg.limits.max_mission_s == 900.0 and cfg.limits.require_fence is False


def test_the_vehicles_own_failsafes_are_read_shown_and_the_fence_is_required(vehicle):
    clock, link = Clock(), Link()
    app = DroneDispatch(parse_config(CONFIG), link=link, clock=clock)
    feed(app.tel, vehicle, 0.0, armed=False, mode=0)

    # Asked for by name, as reads: nothing on the vehicle is changed.
    app._request_streams(link)
    asked = [x.param_id.rstrip("\x00") for x in link.sent if x.get_type() == "PARAM_REQUEST_READ"]
    assert asked == ["FENCE_ENABLE", "FENCE_TYPE", "FENCE_RADIUS", "FENCE_ALT_MAX", "FENCE_MARGIN",
                     "BATT_FS_LOW_ACT", "FS_GCS_ENABLE", "RTL_ALT", "RTL_ALT_M"]
    assert not [x for x in link.sent if x.get_type() == "PARAM_SET"]

    # Not reported yet: said so, and no dispatch.
    assert app.state_snapshot()["vehicle"]["failsafes"] == {
        "geofence_on": None, "geofence_radius_m": None, "geofence_height_m": None,
        "low_battery_action_set": None, "link_loss_action_set": None,
        "return_height_m": None, "geofence_required": True}
    assert "not reported whether its geofence" in app.on_action("dispatch", {"camera": "3"})["error"]

    for name, value in (("FENCE_ENABLE", 0), ("BATT_FS_LOW_ACT", 2), ("FS_GCS_ENABLE", 0),
                        ("RTL_ALT", 1500), ("FENCE_RADIUS", 300), ("FENCE_ALT_MAX", 100)):
        app.tel.update(vehicle.param(name, value), 0.0)
    assert app.state_snapshot()["vehicle"]["failsafes"] == {
        "geofence_on": False, "geofence_radius_m": 300.0, "geofence_height_m": 100.0,
        "low_battery_action_set": True, "link_loss_action_set": False,
        "return_height_m": 15.0, "geofence_required": True}
    out = app.on_action("dispatch", {"camera": "3"})
    assert out["ok"] is False and "geofence is off (FENCE_ENABLE is 0)" in out["error"]

    app.tel.update(vehicle.param("FENCE_ENABLE", 1), 0.0)
    assert app.on_action("dispatch", {"camera": "3"})["ok"] is True

    # A site that flies without a fence says so in its config, on purpose.
    open_site = DroneDispatch(parse_config({**CONFIG, "limits": {"require_fence": False}}),
                              link=Link(), clock=clock)
    feed(open_site.tel, vehicle, 0.0, armed=False, mode=0)
    assert open_site.on_action("dispatch", {"camera": "3"})["ok"] is True
