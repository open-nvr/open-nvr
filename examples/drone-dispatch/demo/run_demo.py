# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fly one dispatch on the simulator and print what happened.

Plays the two people around the app: the guard who says yes (the
``dispatch`` action a workflow calls after Ask a person) and, later, the
one who releases the payload and brings the drone home. Everything in
between is the app itself, on a real MAVLink link to ArduPilot's
simulator (demo/compose.yml). No OpenNVR stack is needed.

    docker compose -f demo/compose.yml up -d
    uv run python demo/run_demo.py [--camera 3] [--stay 20] [--scenario recall|retarget]
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from drone_dispatch import DroneDispatch, load_config  # noqa: E402

HERE = Path(__file__).resolve().parent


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
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", default=str(HERE / "config.sitl.yml"))
    ap.add_argument("--camera", default="3", help="the camera that 'raised the alert'")
    ap.add_argument("--stay", type=float, default=20.0, help="seconds on scene before the recall")
    ap.add_argument("--scenario", default="recall", choices=["recall", "retarget"])
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(name)s: %(message)s")

    app = DroneDispatch(load_config(args.config))
    app.start_link()
    state = app.state_snapshot
    phase = lambda: state()["dispatch"]["phase"]            # noqa: E731
    try:
        print("1. Waiting for the drone")
        if not wait("in contact", lambda: state()["vehicle"]["contact"], 180):
            return 1
        if not wait("GPS fix", lambda: state()["vehicle"]["gps_fix"], 180):
            return 1
        v = state()["vehicle"]
        print(f"     {v['name']}: mode {v['mode']}, battery {v['battery_pct']} %, "
              f"at {v['lat']:.5f}, {v['lon']:.5f}")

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
            if phase() != "idle":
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

        if args.scenario == "retarget":
            print("3. A second alert: send it on to camera 4")
            print("    ", app.on_action("dispatch", {"camera": "4", "_actor": "guard (demo)"}))
            wait("on its way again", lambda: phase() == "enroute", 30)
            wait("on scene at the second point", lambda: phase() == "on_scene", 180)
        else:
            print("3. On scene: release the payload")
            print("    ", app.on_action("release", {"_actor": "guard (demo)"}))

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
        if phase() != "idle":
            print("Stopping with the drone out: recalling it.")
            app.on_action("recall", {"_actor": "demo shutdown"})
            time.sleep(3)
        app.stop_link()


if __name__ == "__main__":
    raise SystemExit(main())
