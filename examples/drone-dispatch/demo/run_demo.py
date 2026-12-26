# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fly one dispatch on the simulator and print what happened.

Plays the two people around the app: the guard who says yes (the
``dispatch`` action a workflow calls after Ask a person) and, later, the
one who brings the drone home. Everything in
between is the app itself, on a real MAVLink link to ArduPilot's or
PX4's simulator (demo/compose.yml). No OpenNVR stack is needed.

    docker compose -f demo/compose.yml up -d
    uv run python demo/run_demo.py [--camera 3] [--stay 20] [--scenario recall|retarget|app-lost]

    docker compose -f demo/compose.yml --profile px4 up -d px4
    uv run python demo/run_demo.py --autopilot px4
"""
from __future__ import annotations

import argparse
import logging
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from drone_dispatch import DroneDispatch, load_config  # noqa: E402

HERE = Path(__file__).resolve().parent
#: The simulator's second serial port: the "ground station" link on which
#: the demo sets the vehicle up. The app's own link never writes a setting.
OWNER_LINK = "tcp:127.0.0.1:5762"
#: The same on PX4: its link for a companion computer.
PX4_OWNER_LINK = "udpout:127.0.0.1:14580"


def owner_sets(wanted: dict[str, tuple[float, int]], timeout: float = 60.0) -> bool:
    """Write settings to the simulated vehicle over the owner's link, as its
    owner would in a ground station before the first flight. ``wanted`` is
    name -> (value, MAVLink type). True once the autopilot confirms all."""
    from pymavlink import mavutil

    wanted = dict(wanted)
    link = owner_link()
    px4 = OWNER_LINK == PX4_OWNER_LINK
    try:
        speak_up(link)
        if link.wait_heartbeat(timeout=timeout) is None:
            return False
        t0 = time.monotonic()
        while wanted and time.monotonic() - t0 < timeout:
            for name, (value, kind) in wanted.items():
                if px4 and kind != mavutil.mavlink.MAV_PARAM_TYPE_REAL32:
                    # PX4 takes a whole number's bits in the float field.
                    value = struct.unpack("<f", struct.pack("<i", int(value)))[0]
                link.mav.param_set_send(link.target_system, link.target_component, name.encode(),
                                        value, kind)
            t1 = time.monotonic()
            while wanted and time.monotonic() - t1 < 3:
                msg = link.recv_match(type="PARAM_VALUE", blocking=True, timeout=1)
                name = msg.param_id.rstrip("\x00") if msg is not None else ""
                if name not in wanted:
                    continue
                value, kind = wanted[name]
                got = msg.param_value
                if px4 and kind != mavutil.mavlink.MAV_PARAM_TYPE_REAL32:
                    got = struct.unpack("<i", struct.pack("<f", got))[0]
                if got == value:
                    del wanted[name]
        return not wanted
    finally:
        link.close()


_px4_owner = None


def owner_link():
    """The owner's link to the vehicle. PX4 answers the first one it hears
    from and no later one, so there it is opened once and kept."""
    global _px4_owner
    from pymavlink import mavutil

    if OWNER_LINK != PX4_OWNER_LINK:
        return mavutil.mavlink_connection(OWNER_LINK, source_system=254)
    if _px4_owner is None:
        _px4_owner = mavutil.mavlink_connection(OWNER_LINK, source_system=254)
        _px4_owner.close = lambda: None
    return _px4_owner


def speak_up(link) -> None:
    """PX4 answers a link only once it has heard from it. Not as a ground
    station: that would keep its link failsafe from noticing the app is gone."""
    from pymavlink import mavutil

    if OWNER_LINK == PX4_OWNER_LINK:
        link.mav.heartbeat_send(mavutil.mavlink.MAV_TYPE_ONBOARD_CONTROLLER,
                                mavutil.mavlink.MAV_AUTOPILOT_INVALID, 0, 0, 0)


def watch_it_come_home(timeout: float = 300.0) -> bool:
    """With the app gone, watch the drone on the owner's link (listening
    only: this link commands nothing). True when the autopilot turned for
    home by itself and landed."""
    from pymavlink import mavutil

    link = owner_link()
    # RTL, LAND, SMART_RTL; on PX4 its return and land, packed as main and sub mode.
    homeward = ((4 << 16 | 5 << 24, 4 << 16 | 6 << 24) if OWNER_LINK == PX4_OWNER_LINK
                else (6, 9, 21))
    t0, turned = time.monotonic(), False
    try:
        speak_up(link)
        while time.monotonic() - t0 < timeout:
            msg = link.recv_match(type="HEARTBEAT", blocking=True, timeout=2)
            if msg is None or msg.get_srcComponent() != 1:
                continue
            armed = bool(msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
            if not turned and msg.custom_mode in homeward:
                turned = True
                print(f"  [{time.monotonic() - t0:5.1f} s] the autopilot turned for home by itself "
                      f"(mode {msg.custom_mode})")
            if turned and not armed:
                print(f"  [{time.monotonic() - t0:5.1f} s] landed and disarmed")
                return True
        print(f"  TIMED OUT after {timeout:.0f} s: turned for home = {turned}")
        return False
    finally:
        link.close()


def wait(what: str, ok, timeout: float, every: float = 1.0) -> bool:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if ok():
            print(f"  [{time.monotonic() - t0:5.1f} s] {what}")
            return True
        time.sleep(every)
    print(f"  TIMED OUT after {timeout:.0f} s waiting for: {what}")
    return False


def main() -> int:
    global OWNER_LINK
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--autopilot", default="ardupilot", choices=["ardupilot", "px4"])
    ap.add_argument("--config", help="default: the one for the simulator of --autopilot")
    ap.add_argument("--camera", default="3", help="the camera that 'raised the alert'")
    ap.add_argument("--stay", type=float, default=20.0, help="seconds on scene before the recall")
    ap.add_argument("--scenario", default="recall", choices=["recall", "retarget", "app-lost"])
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(name)s: %(message)s")

    px4 = args.autopilot == "px4"
    if px4:
        OWNER_LINK = PX4_OWNER_LINK
    app = DroneDispatch(load_config(
        args.config or str(HERE / ("config.px4.yml" if px4 else "config.sitl.yml"))))
    app.start_link()
    state = app.state_snapshot
    app_gone = False
    phase = lambda: state()["dispatch"]["phase"]            # noqa: E731
    try:
        print("1. Waiting for the drone")
        if not wait("in contact", lambda: state()["vehicle"]["contact"], 180):
            return 1
        if not wait("GPS fix and position", lambda: state()["vehicle"]["gps_fix"]
                    and state()["vehicle"]["lat"] is not None, 180):
            return 1
        v = state()["vehicle"]
        print(f"     {v['name']}: mode {v['mode']}, battery {v['battery_pct']} %, "
              f"at {v['lat']:.5f}, {v['lon']:.5f}")
        if not wait("failsafe settings read", lambda: state()["vehicle"]["failsafes"]["geofence_on"]
                    is not None, 60):
            return 1
        fs = state()["vehicle"]["failsafes"]
        if not fs["geofence_on"]:
            out = app.on_action("dispatch", {"camera": args.camera, "_actor": "guard (demo)"})
            print(f"     with the geofence off: {out['error']}")

        def set_up() -> bool:
            f = state()["vehicle"]["failsafes"]
            return bool(f["geofence_on"] and f["geofence_radius_m"] == 300
                        and f["link_loss_action_set"] and (px4 or f["link_loss_watches_this_app"]))

        if not set_up():
            from pymavlink import mavutil

            kinds = mavutil.mavlink
            # The autopilot answers to one of the two names, by firmware age.
            gcs_id = "MAV_GCS_SYSID" if "MAV_GCS_SYSID" in app.tel.params else "SYSID_MYGCS"
            wanted = {"GF_ACTION": (3.0, kinds.MAV_PARAM_TYPE_INT32),           # return
                      "GF_MAX_HOR_DIST": (300.0, kinds.MAV_PARAM_TYPE_REAL32),
                      "GF_MAX_VER_DIST": (100.0, kinds.MAV_PARAM_TYPE_REAL32),
                      "NAV_DLL_ACT": (2.0, kinds.MAV_PARAM_TYPE_INT32)          # return
                      } if px4 else {
                "FENCE_RADIUS": (300.0, kinds.MAV_PARAM_TYPE_REAL32),
                "FENCE_ENABLE": (1.0, kinds.MAV_PARAM_TYPE_INT8),
                "FS_GCS_ENABLE": (1.0, kinds.MAV_PARAM_TYPE_INT8),
                gcs_id: (float(app.cfg.vehicle.app_system_id), kinds.MAV_PARAM_TYPE_INT16)}
            print("     The owner sets the vehicle up (a ground station's job, not the app's): "
                  "geofence on and 300 m wide, link failsafe on: "
                  + ", ".join(f"{k} = {v:.0f}" for k, (v, _) in wanted.items()))
            if not owner_sets(wanted):
                print("     could not set the vehicle up")
                return 1
            if not wait("the app sees the geofence and the link failsafe set", set_up, 60):
                return 1
        print(f"     failsafes: {state()['vehicle']['failsafes']}")

        print(f"2. The guard says yes: dispatch to camera {args.camera}")
        # A simulator just started refuses to arm until its position
        # estimate settles; ask again, as a guard would.
        t0 = time.monotonic()
        while True:
            out = app.on_action("dispatch", {"camera": args.camera, "_actor": "guard (demo)"})
            if not out["ok"]:
                print(f"     refused: {out['error']}")
                return 1
            print(f"     {out['result']} to {out['to']}")
            wait("armed and climbing", lambda: phase() in ("climbing", "enroute", "idle"), 120)
            if not app_gone and phase() != "idle":
                break
            print(f"     did not start: {state()['dispatch']['reason']}")
            if time.monotonic() - t0 > 300:
                return 1
            time.sleep(10)

        if not wait("at its height, flying to the point", lambda: phase() == "enroute", 90):
            return 1
        if not wait("on scene", lambda: phase() == "on_scene", 180):
            return 1
        d = state()
        print(f"     {d['dispatch']['distance_m']} m from the point, "
              f"{d['vehicle']['height_m']:.1f} m up")

        if args.scenario == "app-lost":
            print("3. The app is lost: its process dies and nothing more is said to the drone")
            app._leave = lambda link: None       # a crash sends no goodbye
            app.stop_link()
            app_gone = True
            return 0 if watch_it_come_home() else 1

        if args.scenario == "retarget":
            print("3. A second alert: send it on to camera 4")
            print("    ", app.on_action("dispatch", {"camera": "4", "_actor": "guard (demo)"}))
            wait("on its way again", lambda: phase() == "enroute", 30)
            wait("on scene at the second point", lambda: phase() == "on_scene", 180)
        else:
            print("3. On scene")

        print(f"4. Staying {args.stay:.0f} s, then home")
        time.sleep(args.stay)
        print("    ", app.on_action("recall", {"_actor": "guard (demo)"}))
        wait("returning", lambda: phase() == "returning", 30)
        if not wait("landed and disarmed", lambda: phase() == "idle", 300, every=2):
            return 1

        last = state()["history"][-1]
        print(f"\nDispatch to {last['to']} by {last['by']}: {last['outcome']}, "
              f"{last['took_s']:.0f} s")
        for e in last["events"]:
            print(f"  {e['t_s']:7.1f} s  {e['phase']:<10} {e['note']}")
        print("\nCommands sent:", ", ".join(app.sent))
        return 0
    finally:
        if not app_gone and phase() != "idle":
            print("Stopping with the drone out: recalling it.")
            app.on_action("recall", {"_actor": "demo shutdown"})
            time.sleep(3)
        app.stop_link()


if __name__ == "__main__":
    raise SystemExit(main())
