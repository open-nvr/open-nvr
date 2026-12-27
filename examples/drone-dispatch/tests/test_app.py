# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The app around the mission: config, actions, and what goes on the wire."""
from __future__ import annotations

import json

import pytest
from pymavlink.dialects.v20 import ardupilotmega as m

import drone_dispatch
from drone_dispatch import MANIFEST, DroneDispatch, parse_config
from dispatch.mission import AIRBORNE, PILOT, RETURNING
from tests.conftest import GUIDED, POOL, Link, app_arms, feed, report_fence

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
    report_fence(app.tel, vehicle)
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
    # Where it is going and every surveyed point, for the Missions page's map.
    state = app.state_snapshot()
    assert state["dispatch"]["to_at"] == {"lat": POOL.lat, "lon": POOL.lon}
    assert {"camera": POOL.camera, "name": POOL.name, "lat": POOL.lat, "lon": POOL.lon,
            "ground": False, "follow": False} in state["points"]

    with pytest.raises(KeyError):
        app.on_action("release", {"_actor": "asha"})          # no such action: nothing is let go of
    assert not [c for c, _ in link.commands() if c in (m.MAV_CMD_DO_SET_SERVO, m.MAV_CMD_DO_SET_RELAY)]

    assert app.on_action("recall", {"_actor": "asha"})["result"] == "recalled"
    app.tick(link)
    assert link.commands()[-1] == (m.MAV_CMD_DO_SET_MODE, (1.0, 6.0, 0.0))     # RTL is 6
    clock.t = 90.0
    feed(app.tel, vehicle, 90.0, armed=False, mode=6)
    app.tick(link)

    assert app.drain_alerts()
    assert [a.alert_type for a in alerts.fired] == [
        "drone_arming", "drone_climbing", "drone_enroute", "drone_on_scene",
        "drone_returning", "drone_idle"]
    assert {a.camera_id for a in alerts.fired} == {"cam3"}
    # The apps bus refuses an alert under any name but the app's own.
    assert {a.source.name for a in alerts.fired} == {"drone-dispatch"}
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
    assert app.drain_alerts()
    first = len(alerts.fired)
    clock.t = 10.0
    feed(app.tel, vehicle, 10.0, armed=False, mode=0)
    app.on_action("dispatch", {"camera": "Front Gate"})
    app.tick(link)
    assert app.drain_alerts()
    assert [a.alert_type for a in alerts.fired[first:]] == ["drone_arming"]


def test_what_went_wrong_is_a_loud_alert_and_the_rest_are_quiet(rig):
    app, link, clock, alerts, vehicle, _ = rig
    assert parse_config({**CONFIG, "limits": {"max_range_m": 5000, "enroute_timeout_s": 1000,
                                               "max_mission_s": 1800}}).limits.max_range_m == 5000
    app.on_action("dispatch", {"camera": "3", "_actor": "asha"})
    app_arms(app.mission, app.tel, vehicle, 0.0)
    for now, kw in ((1.0, dict(armed=True, mode=GUIDED, rel=30)), (2.0, dict(armed=True, mode=GUIDED, at=POOL.at, rel=30))):
        clock.t = now
        feed(app.tel, vehicle, now, **kw)
        app.tick(link)
    app.on_action("recall", {"_actor": "asha"})
    for now in (3.0, 10.0, 20.0, 30.0):                      # RTL asked for; the drone stays in GUIDED
        clock.t = now
        feed(app.tel, vehicle, now, armed=True, mode=GUIDED, at=POOL.at, rel=30)
        app.tick(link)
    assert app.drain_alerts()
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
    report_fence(app.tel, vehicle)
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
                     "BATT_FS_LOW_ACT", "FS_GCS_ENABLE", "RTL_ALT", "RTL_ALT_M",
                     "SYSID_MYGCS", "MAV_GCS_SYSID"]
    assert not [x for x in link.sent if x.get_type() == "PARAM_SET"]

    # Not reported yet: said so, and no dispatch.
    assert app.state_snapshot()["vehicle"]["failsafes"] == {
        "geofence_on": None, "geofence_radius_m": None, "geofence_height_m": None,
        "low_battery_action_set": None, "link_loss_action_set": None,
        "link_loss_watches_this_app": None, "return_height_m": None, "geofence_required": True}
    assert "not reported whether its geofence" in app.on_action("dispatch", {"camera": "3"})["error"]

    for name, value in (("FENCE_ENABLE", 0), ("BATT_FS_LOW_ACT", 2), ("FS_GCS_ENABLE", 0),
                        ("RTL_ALT", 1500), ("FENCE_RADIUS", 300), ("FENCE_ALT_MAX", 100)):
        app.tel.update(vehicle.param(name, value), 0.0)
    assert app.state_snapshot()["vehicle"]["failsafes"] == {
        "geofence_on": False, "geofence_radius_m": 300.0, "geofence_height_m": 100.0,
        "low_battery_action_set": True, "link_loss_action_set": False,
        "link_loss_watches_this_app": None, "return_height_m": 15.0, "geofence_required": True}
    out = app.on_action("dispatch", {"camera": "3"})
    assert out["ok"] is False and "geofence is off (FENCE_ENABLE is 0)" in out["error"]

    report_fence(app.tel, vehicle)
    assert app.on_action("dispatch", {"camera": "3"})["ok"] is True

    # A site that flies without a fence says so in its config, on purpose.
    open_site = DroneDispatch(parse_config({**CONFIG, "limits": {"require_fence": False}}),
                              link=Link(), clock=clock)
    feed(open_site.tel, vehicle, 0.0, armed=False, mode=0)
    assert open_site.on_action("dispatch", {"camera": "3"})["ok"] is True


# ── What the autopilot's link failsafe needs from the app ────────────


def test_the_app_says_it_is_there_as_a_ground_station_and_shows_whether_the_autopilot_listens(rig):
    app, link, clock, alerts, vehicle, _ = rig
    app._heartbeat(link)
    (beat,) = link.sent
    assert beat.get_type() == "HEARTBEAT" and beat.type == m.MAV_TYPE_GCS
    assert beat.autopilot == m.MAV_AUTOPILOT_INVALID
    assert parse_config(CONFIG).vehicle.app_system_id == 253

    # The link failsafe watches one ground-station id. Another id: losing this app goes unseen.
    app.tel.update(vehicle.param("SYSID_MYGCS", 255), 0.0)
    assert app.state_snapshot()["vehicle"]["failsafes"]["link_loss_watches_this_app"] is False
    app.tel.update(vehicle.param("SYSID_MYGCS", 253), 0.0)
    assert app.state_snapshot()["vehicle"]["failsafes"]["link_loss_watches_this_app"] is True
    app.tel.update(vehicle.param("MAV_GCS_SYSID", 250), 0.0)      # the newer name wins when both answer
    assert app.state_snapshot()["vehicle"]["failsafes"]["link_loss_watches_this_app"] is False


def test_a_dry_run_sends_no_heartbeat(vehicle):
    link = Link()
    app = DroneDispatch(parse_config({**CONFIG, "dry_run": True}), link=link, clock=Clock())
    app._heartbeat(link)
    assert link.sent == []


class Radio:
    """A link the app's own thread reads: nothing ever arrives on it."""

    def __init__(self):
        self.link = Link()
        self.mav = self.link.mav
        self.sent = self.link.sent

    def recv_match(self, blocking=True, timeout=0.2):
        import time
        time.sleep(0.005)


def run_link(app, clock, radio, until, step=0.25, wall_s=5.0):
    """Run the app's link thread while a test moves its clock to ``until``."""
    import time
    app._link = radio
    app.start_link()
    deadline = time.monotonic() + wall_s
    while clock.t < until and time.monotonic() < deadline:
        time.sleep(0.03)
        clock.t += step
    time.sleep(0.05)
    app.stop_link()


def test_the_link_thread_beats_once_a_second_and_asks_again_for_what_a_dispatch_needs(vehicle):
    clock, radio = Clock(), Radio()
    app = DroneDispatch(parse_config(CONFIG), link=radio, clock=clock)
    clock.t = 100.0
    feed(app.tel, vehicle, 100.0, armed=False, mode=0)
    app.tel.update(vehicle.param("FENCE_ENABLE", 1), 100.0)       # the radius and height got lost
    run_link(app, clock, radio, until=112.0)

    beats = [x for x in radio.sent if x.get_type() == "HEARTBEAT"]
    assert 10 <= len(beats) <= 14                                  # 12 s: one a second
    asked = [x.param_id.rstrip("\x00") for x in radio.sent if x.get_type() == "PARAM_REQUEST_READ"]
    # Everything once at the start; then only what is missing, every 5 s rather than every 30.
    assert asked.count("RTL_ALT") == 1 and asked.count("FENCE_ENABLE") == 1
    assert asked.count("FENCE_RADIUS") >= 2 and asked.count("FENCE_ALT_MAX") >= 2


# ── A restart, a shutdown, a lost link ───────────────────────────────


def test_after_a_restart_the_drone_in_the_air_is_said_and_bring_it_home_works(rig):
    app, link, clock, alerts, vehicle, _ = rig
    # A new app process: no dispatch known, and the drone is flying in the steering mode.
    for now in (0.0, 2.0, 4.0, 6.0):
        clock.t = now
        feed(app.tel, vehicle, now, armed=True, mode=GUIDED, at=POOL.at, rel=30)
        app.tick(link)
    assert link.sent == []                                         # nothing is done unasked
    assert app.drain_alerts()
    (said,) = alerts.fired                                         # said once, loudly
    assert said.severity == "high" and "this app is not steering it" in said.title

    out = app.on_action("recall", {"_actor": "asha"})
    assert out["result"] == "recalled" and out["phase"] == RETURNING and out["contact"] is True
    app.tick(link)
    assert link.commands()[-1] == (m.MAV_CMD_DO_SET_MODE, (1.0, 6.0, 0.0))     # RTL


def test_a_drone_a_pilot_is_flying_is_not_recalled_by_an_app_that_never_sent_it(rig):
    app, link, clock, alerts, vehicle, _ = rig
    feed(app.tel, vehicle, 0.0, armed=True, mode=5, rel=20)                   # LOITER: a pilot's mode
    assert app.on_action("recall", {})["result"] == "nothing to recall"
    app.tick(link)
    assert link.sent == []


def test_stopping_the_app_with_the_drone_out_sends_it_home(rig, monkeypatch):
    app, link, clock, alerts, vehicle, _ = rig
    monkeypatch.setattr(drone_dispatch.time, "sleep", lambda _s: None)
    app._leave(link)
    assert link.sent == []                                         # nothing out: nothing sent

    app.on_action("dispatch", {"camera": "3"})
    app_arms(app.mission, app.tel, vehicle, 0.0)
    clock.t = 1.0
    feed(app.tel, vehicle, 1.0, armed=True, mode=GUIDED, rel=30)
    app.tick(link)
    assert app.mission.phase in AIRBORNE
    before = len(link.commands())
    app._leave(link)
    assert link.commands()[before:] == [(m.MAV_CMD_DO_SET_MODE, (1.0, 6.0, 0.0))] * 3


def test_someone_else_arming_while_the_app_waits_takes_the_drone_from_the_app(rig):
    app, link, clock, alerts, vehicle, _ = rig
    app.on_action("dispatch", {"camera": "3"})
    app.tick(link)                                                 # the app asked for its mode
    clock.t = 1.0
    feed(app.tel, vehicle, 1.0, armed=True, mode=0)                # a pilot armed it in STABILIZE
    app.tick(link)
    assert app.mission.phase == PILOT
    sent = len(link.sent)
    clock.t = 2.0
    feed(app.tel, vehicle, 2.0, armed=True, mode=GUIDED)           # even in GUIDED: the app never armed
    app.tick(link)
    assert len(link.sent) == sent                                  # no take-off, no mode change
    assert "someone else armed the drone" in app.state_snapshot()["dispatch"]["reason"]


def test_lost_contact_is_said_and_a_recall_that_was_not_heard_is_not_called_a_recall(rig):
    app, link, clock, alerts, vehicle, _ = rig
    app.on_action("dispatch", {"camera": "3"})
    app_arms(app.mission, app.tel, vehicle, 0.0)
    clock.t = 1.0
    feed(app.tel, vehicle, 1.0, armed=True, mode=GUIDED, rel=30)
    app.tick(link)
    clock.t = 30.0                                                 # nothing heard for 29 s
    app.tick(link)
    assert app.state_snapshot()["dispatch"]["contact_lost"] is True
    assert app.drain_alerts()
    assert [a.title for a in alerts.fired if a.severity == "high"][-1].startswith(
        "Drone: contact with the drone is lost")

    out = app.on_action("recall", {"_actor": "asha"})
    assert out["result"] == "recall not delivered yet" and out["contact"] is False
    assert "no contact with the drone" in out["warning"]
    before = len(link.commands())
    app.tick(link)                                                 # sent anyway: it may still be heard
    assert link.commands()[before:] == [(m.MAV_CMD_DO_SET_MODE, (1.0, 6.0, 0.0))]

    clock.t = 40.0
    feed(app.tel, vehicle, 40.0, armed=True, mode=6, rel=30)       # heard again, on its way home
    app.tick(link)
    assert app.state_snapshot()["dispatch"]["contact_lost"] is False


def test_a_fence_that_is_on_but_has_not_said_how_big_it_is_stops_a_dispatch(vehicle):
    app = DroneDispatch(parse_config(CONFIG), link=Link(), clock=Clock())
    feed(app.tel, vehicle, 0.0, armed=False, mode=0)
    app.tel.update(vehicle.param("FENCE_ENABLE", 1), 0.0)
    assert "has not reported its radius (FENCE_RADIUS)" in app.on_action("dispatch", {"camera": "3"})["error"]
    app.tel.update(vehicle.param("FENCE_RADIUS", 300), 0.0)
    assert "FENCE_ALT_MAX" in app.on_action("dispatch", {"camera": "3"})["error"]
    app.tel.update(vehicle.param("FENCE_ALT_MAX", 100), 0.0)
    assert app.on_action("dispatch", {"camera": "3"})["ok"] is True


# ── Alerts, who asked, and a config that is wrong ────────────────────


def test_a_bus_that_hangs_never_holds_up_the_drone(vehicle):
    import threading
    import time

    gate = threading.Event()

    class Stuck:
        def fire(self, alert):
            gate.wait(10)

        def close(self):
            pass

    clock, link = Clock(), Link()
    app = DroneDispatch(parse_config(CONFIG), alerts=Stuck(), link=link, clock=clock)
    feed(app.tel, vehicle, 0.0, armed=False, mode=0)
    report_fence(app.tel, vehicle)
    app.on_action("dispatch", {"camera": "3"})
    started = time.monotonic()
    app.tick(link)                                                 # announces "arming" into a dead bus
    app.on_action("recall", {})
    app.tick(link)
    assert time.monotonic() - started < 1.0
    assert link.commands()[0][0] == m.MAV_CMD_DO_SET_MODE          # and the drone was still spoken to
    gate.set()
    assert app.drain_alerts()


def test_who_asked_is_the_signed_in_person_and_not_what_the_call_claims(rig, monkeypatch):
    from opennvr_app_sdk import UserContext

    app, link, clock, alerts, vehicle, _ = rig
    monkeypatch.setattr(DroneDispatch, "current_user",
                        property(lambda self: UserContext(user_id=7, username="meera")))
    app.on_action("dispatch", {"camera": "3", "_actor": "someone-else"})
    assert app.mission.by == "meera"
    assert "approved by meera" in app.state_snapshot()["dispatch"]["events"][0]["note"]


@pytest.mark.parametrize(("change", "words"), [
    ({"vehicle": "tcp:sitl:5762"}, "'vehicle' is a mapping"),
    ({"points": [{"camera": 3, "name": "Pool"}]}, "lat is missing"),
    ({"points": [{"camera": 3, "lat": 1}]}, "lon is missing"),
    ({"vehicle": {**CONFIG["vehicle"], "app_system_id": 0}}, "app_system_id is between 1 and 255"),
    ({"vehicle": {**CONFIG["vehicle"], "app_system_id": "gcs"}}, "whole numbers"),
    ({"vehicle": {**CONFIG["vehicle"], "system_id": 9, "app_system_id": 9}}, "must differ"),
])
def test_a_config_with_a_part_missing_says_which(change, words):
    with pytest.raises(ValueError, match=words):
        parse_config({**CONFIG, **change})
