# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The simulated drone's owner: sets the geofence and the link failsafe, as
in a ground station before the first flight, then waits until the autopilot
says it is ready to arm. Run by demo.py inside the stack.

    owner.py ardupilot|px4
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), "/app"]

import run_demo  # noqa: E402
from pymavlink import mavutil  # noqa: E402

m = mavutil.mavlink


def ready(msg, px4: bool) -> bool | None:
    """Would it arm now? None when this message does not say. PX4 sets the
    pre-arm flag without marking it as present. ArduPilot 4.0, which the
    demo's simulator is, has none: there it is the position estimate having
    settled, the last thing it waits for."""
    if msg is None:
        return None
    if msg.get_type() == "SYS_STATUS":
        flag = m.MAV_SYS_STATUS_PREARM_CHECK
        if not px4 and not msg.onboard_control_sensors_present & flag:
            return None
        return bool(msg.onboard_control_sensors_health & flag)
    return bool(msg.flags & m.EKF_POS_HORIZ_ABS) and not msg.flags & m.EKF_CONST_POS_MODE


def main(autopilot: str) -> int:
    whole, real = m.MAV_PARAM_TYPE_INT32, m.MAV_PARAM_TYPE_REAL32
    if autopilot == "px4":
        run_demo.PX4_OWNER_LINK = run_demo.OWNER_LINK = "udpout:vehicle:14580"
        ways = [{"GF_ACTION": (3.0, whole), "GF_MAX_HOR_DIST": (300.0, real),
                 "GF_MAX_VER_DIST": (100.0, real), "NAV_DLL_ACT": (2.0, whole)}]
    else:
        run_demo.OWNER_LINK = "tcp:vehicle:5762"
        fence = {"FENCE_RADIUS": (300.0, real), "FENCE_ENABLE": (1.0, m.MAV_PARAM_TYPE_INT8),
                 "FS_GCS_ENABLE": (1.0, m.MAV_PARAM_TYPE_INT8)}
        # The autopilot answers to one of the two names, by firmware age.
        ways = [fence | {name: (253.0, m.MAV_PARAM_TYPE_INT16)}
                for name in ("SYSID_MYGCS", "MAV_GCS_SYSID")]
    if not any(run_demo.owner_sets(w, timeout=20) for w in ways):
        print("the simulated drone did not take its settings")
        return 1

    link = run_demo.owner_link()
    run_demo.speak_up(link)
    link.wait_heartbeat(timeout=20)
    link.mav.request_data_stream_send(link.target_system, 1, m.MAV_DATA_STREAM_ALL, 2, 1)
    t0, since = time.monotonic(), None
    while time.monotonic() - t0 < 150:
        msg = link.recv_match(type=["SYS_STATUS", "EKF_STATUS_REPORT"], blocking=True, timeout=2)
        ok = ready(msg, autopilot == "px4")
        if ok is None:
            continue
        since = (since or time.monotonic()) if ok else None
        if since and time.monotonic() - since > 5:
            return 0
    print("the simulated drone was not ready to arm after 150 s")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
