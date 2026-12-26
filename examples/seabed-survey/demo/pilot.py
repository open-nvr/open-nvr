# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The simulated ROV's pilot, for dive.py: a survey flown on the sticks.

    pilot.py ready LINK           wait until the ROV has its position
    pilot.py dive LINK [DEPTH]    dive, survey, come up; the steps are printed

It flies as the pilot of a small ROV does: the autopilot (ArduSub, in
ALT_HOLD) keeps the depth, and the pilot steers by the compass and the
clock, and brakes: how fast it moves a person sees in the picture, this
program asks the simulator. It never looks at the position, which a small
ROV does not have under water. OpenNVR sends the vehicle nothing; this
stands in for a person.
"""
from __future__ import annotations

import math
import signal
import sys
import time

from pymavlink import mavutil

m = mavutil.mavlink
#: The survey: (what, heading, seconds, metres deeper than the first line).
#: Four lines side by side, the last two deeper, then back.
LINES = [("line 1", 90, 24, 0), ("across", 0, 8, 0), ("line 2", 270, 24, 0), ("across", 0, 8, 1.5),
         ("line 3", 90, 24, 3), ("across", 0, 8, 3), ("line 4", 270, 24, 3), ("back", 180, 20, 1.5)]
SPEED, SINK = 0.7, 0.6          # m/s, a slow survey
STILL = 30                      # a stick this near its middle (1500) does nothing
DEPTH_OK, HEADING_OK = 0.4, 6.0


def clamp(v: float, most: float) -> float:
    return max(-most, min(most, v))


def turn(now: float, to: float) -> float:
    """Degrees to turn, the short way, positive to the right."""
    return (to - now + 180) % 360 - 180


def stick(want: float, now: float, gain: float, most: float) -> int:
    """How far to push, for a speed: less as it gets there, against it to brake."""
    push = clamp((want - now) * gain, most)
    return 1500 if abs(push) < 1 else 1500 + round(push + (STILL if push > 0 else -STILL))


def sticks(depth: float, want_depth: float, heading: float, want_heading: float,
           moving: tuple[float, float, float], ahead: float = 0.0) -> tuple[int, int, int, int]:
    """Throttle, yaw, forward and sideways. ``moving`` is how fast it goes
    ahead, to the right and down."""
    dz = want_depth - depth
    sink = 0.0 if abs(dz) < DEPTH_OK / 2 else clamp(dz * 0.5, SINK)
    dh = turn(heading, want_heading)
    # Not ahead until it points there: the lines stay lines.
    ahead = ahead if abs(dh) < 3 * HEADING_OK else 0.0
    return (3000 - stick(sink, moving[2], 300, 200), 1500 + round(clamp(dh * 4, 120)),
            stick(ahead, moving[0], 150, 150), stick(0.0, moving[1], 150, 150))


class Rov:
    def __init__(self, link: str) -> None:
        self.link = mavutil.mavlink_connection(link, source_system=255)
        if self.link.wait_heartbeat(timeout=60) is None:
            raise SystemExit("the simulated ROV does not answer")
        self.link.mav.request_data_stream_send(1, 1, m.MAV_DATA_STREAM_ALL, 5, 1)
        self.depth = self.heading = None
        self.moving = (0.0, 0.0, 0.0)
        self.has_position = False
        self.t0, self.beat = time.monotonic(), 0.0

    def say(self, text: str) -> None:
        depth = "" if self.depth is None else f"{max(0.0, self.depth):4.1f} m"
        print(f"   [{time.monotonic() - self.t0:4.0f} s] {depth:>7}  {text}", flush=True)

    def look(self) -> None:
        """Read what it says for a tenth of a second."""
        end = time.monotonic() + 0.1
        while (left := end - time.monotonic()) > 0:
            msg = self.link.recv_match(type=["GLOBAL_POSITION_INT", "EKF_STATUS_REPORT"],
                                       blocking=True, timeout=left)
            if msg is None:
                break
            if msg.get_type() == "GLOBAL_POSITION_INT":
                self.depth, self.heading = -msg.relative_alt / 1000, msg.hdg / 100
                n, e, h = msg.vx / 100, msg.vy / 100, math.radians(self.heading)
                self.moving = (n * math.cos(h) + e * math.sin(h),
                               e * math.cos(h) - n * math.sin(h), msg.vz / 100)
            else:
                self.has_position = bool(msg.flags & m.EKF_POS_HORIZ_ABS
                                         and not msg.flags & m.EKF_CONST_POS_MODE)
        if time.monotonic() - self.beat > 1:
            self.beat = time.monotonic()
            self.link.mav.heartbeat_send(m.MAV_TYPE_GCS, m.MAV_AUTOPILOT_INVALID, 0, 0, 0)

    def fly(self, depth: float, heading: float, ahead: float = 0.0) -> None:
        self.look()
        z, yaw, x, y = sticks(self.depth, depth, self.heading, heading, self.moving, ahead)
        self.link.mav.rc_channels_override_send(1, 1, 1500, 1500, z, yaw, x, y, 1500, 1500)

    def until(self, what: str, done, timeout: float, act=None) -> None:
        t0 = time.monotonic()
        while not done():
            if time.monotonic() - t0 > timeout:
                raise SystemExit(f"the simulated ROV did not {what} in {timeout:.0f} s")
            (act or self.look)()

    def arm(self, on: bool) -> None:
        """Until it stays so: with nobody at the sticks the autopilot's own
        failsafe is on, and it can disarm once more just after the pilot armed."""
        since = [time.monotonic()]

        def ask() -> None:
            if bool(self.link.motors_armed()) != on:
                since[0] = time.monotonic()
                self.link.mav.command_long_send(1, 1, m.MAV_CMD_COMPONENT_ARM_DISARM, 0,
                                                1 if on else 0, 0, 0, 0, 0, 0, 0)
            self.look()
        self.until("arm" if on else "disarm", lambda: time.monotonic() - since[0] > 2, 30, ask)


def dive(rov: Rov, first: float) -> None:
    rov.until("report its depth", lambda: rov.depth is not None, 20)
    rov.until("take its mode", lambda: rov.link.flightmode == "ALT_HOLD", 20,
              lambda: (rov.link.set_mode("ALT_HOLD"), rov.look()))
    rov.arm(True)
    home = 90
    try:
        rov.say("diving")
        rov.until("reach its depth", lambda: abs(rov.depth - first) < DEPTH_OK, 60,
                  lambda: rov.fly(first, home))
        for what, heading, seconds, deeper in LINES:
            depth = first + deeper
            rov.until("turn", lambda h=heading: abs(turn(rov.heading, h)) < HEADING_OK, 40,
                      lambda d=depth, h=heading: rov.fly(d, h))
            rov.say(what)
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                rov.fly(depth, heading, SPEED)
        rov.say("coming up")
    finally:
        # Whatever stopped it, it comes up.
        rov.until("come up", lambda: rov.depth < 0.6, 90, lambda: rov.fly(0, rov.heading))
        rov.arm(False)
    rov.say("at the surface")


def main() -> int:
    # Stopped from outside (Ctrl+C in dive.py), it still comes up.
    # A second signal does not stop it on the way.
    def stop(*_) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, signal.SIG_IGN)
        sys.exit(1)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    what, link = sys.argv[1:3]
    rov = Rov(link)
    if what == "ready":
        rov.until("find its position", lambda: rov.has_position and rov.depth is not None, 150)
    else:
        dive(rov, float(sys.argv[3]) if len(sys.argv) > 3 else 6.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
