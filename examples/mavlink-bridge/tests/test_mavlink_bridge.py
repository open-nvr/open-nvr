# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The MAVLink bridge on real MAVLink messages: state, payloads, rate, config,
and a vehicle sending UDP to the bridge."""
from __future__ import annotations

import asyncio
import os
import socket
import textwrap
import threading
import time
from datetime import UTC, datetime, timedelta

os.environ.setdefault("MAVLINK20", "1")

import pytest
from pymavlink.dialects.v20 import ardupilotmega as m

from mavlink_bridge import (
    MANIFEST,
    AppConfig,
    MavlinkBridge,
    VehicleConfig,
    camera_handle,
    load_config,
)
from vehicle_state import VehicleState

T0 = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
ARMED = m.MAV_MODE_FLAG_SAFETY_ARMED | m.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED
DISARMED = m.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED


class Vehicle:
    """Builds real MAVLink 2 messages as a vehicle (or a GCS) would send them."""

    def __init__(self, sysid=1, mav_type=m.MAV_TYPE_QUADROTOR,
                 autopilot=m.MAV_AUTOPILOT_ARDUPILOTMEGA):
        self.mav = m.MAVLink(None, srcSystem=sysid, srcComponent=1)
        self.mav_type, self.autopilot = mav_type, autopilot

    def _decode(self, msg):
        buf = msg.pack(self.mav)
        return m.MAVLink(None).decode(bytearray(buf))

    def heartbeat(self, armed=False, custom_mode=5):
        return self._decode(self.mav.heartbeat_encode(
            self.mav_type, self.autopilot, ARMED if armed else DISARMED, custom_mode, 4))

    def position(self, lat=51.5007, lon=-0.1246, alt=35.0, rel=20.0, hdg=90.0, vx=300, vy=400):
        return self._decode(self.mav.global_position_int_encode(
            1000, int(lat * 1e7), int(lon * 1e7), int(alt * 1000), int(rel * 1000),
            vx, vy, 0, int(hdg * 100)))

    def gps(self, fix=3):
        return self._decode(self.mav.gps_raw_int_encode(1000, fix, 0, 0, 0, 0, 0, 0, 0, 12))

    def battery(self, pct=76):
        return self._decode(self.mav.sys_status_encode(0, 0, 0, 500, 12000, 1500, pct, 0, 0, 0,
                                                       0, 0, 0))


class FakePublisher:
    def __init__(self):
        self.sent = []

    def publish(self, schema, *, camera_id, payload):
        self.sent.append((schema, camera_id, payload))
        return True

    def close(self):
        pass


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


def bridge(*vehicles, rate=1.0):
    cfg = AppConfig(vehicles=list(vehicles) or [VehicleConfig("drone", "udpin:x", "cam7")],
                    rate_hz=rate, dry_run=True)
    pub, clock = FakePublisher(), Clock()
    return MavlinkBridge(cfg, publisher=pub, now=clock), pub, clock


# ── the state ─────────────────────────────────────────────────────────


def test_a_drone_pose_from_its_messages():
    s, v = VehicleState("drone"), Vehicle()
    for msg in (v.heartbeat(armed=True), v.gps(3), v.position(), v.battery(76)):
        s.update(msg)
    assert s.due(T0)
    assert s.payload(T0) == {
        "vehicle": "drone", "kind": "air", "frame": "wgs84", "observed_at": T0.isoformat(),
        "lat": 51.5007, "lon": -0.1246, "alt_m": 35.0, "rel_alt_m": 20.0, "depth_m": None,
        "heading_deg": 90.0, "ground_speed_mps": 5.0, "fix": "3d", "armed": True,
        "mode": "LOITER", "battery_pct": 76}


def test_an_rov_reports_depth_and_its_ardusub_mode():
    s, v = VehicleState("rov"), Vehicle(mav_type=m.MAV_TYPE_SUBMARINE)
    for msg in (v.heartbeat(armed=True, custom_mode=2), v.gps(3),
                v.position(alt=-4.2, rel=-4.2)):
        s.update(msg)
    p = s.payload(T0)
    assert (p["kind"], p["depth_m"], p["rel_alt_m"], p["mode"]) == (
        "underwater", 4.2, -4.2, "ALT_HOLD")


def test_px4_modes_are_named_too():
    s, v = VehicleState("px4"), Vehicle(autopilot=m.MAV_AUTOPILOT_PX4)
    # PX4 packs main mode 4 (AUTO), sub mode 4 (MISSION) into custom_mode.
    s.update(v.heartbeat(custom_mode=(4 << 16) | (4 << 24)))
    assert s.mode == "MISSION"


def test_no_fix_means_no_position_but_the_rest_still_reports():
    s, v = VehicleState("drone"), Vehicle()
    for msg in (v.heartbeat(), v.gps(1), v.position()):
        s.update(msg)
    p = s.payload(T0)
    assert (p["lat"], p["lon"], p["fix"], p["heading_deg"]) == (None, None, "none", 90.0)


def test_only_the_autopilot_counts():
    s = VehicleState("drone")
    gcs = Vehicle(sysid=255, mav_type=m.MAV_TYPE_GCS, autopilot=m.MAV_AUTOPILOT_INVALID)
    other, v = Vehicle(sysid=2), Vehicle(sysid=1)
    s.update(gcs.heartbeat())
    assert s.heartbeat is None and not s.due(T0)       # nothing says what it is yet
    s.update(v.heartbeat())
    s.update(other.heartbeat(armed=True))
    s.update(other.battery(5))
    assert (s.system_id, s.armed, s.battery_pct) == (1, False, None)


def test_a_configured_system_id_picks_the_vehicle_on_a_shared_link():
    s = VehicleState("second", system_id=2)
    s.update(Vehicle(sysid=1).heartbeat(armed=True))
    s.update(Vehicle(sysid=2).heartbeat(armed=False))
    assert (s.system_id, s.armed) == (2, False)


def test_rate_and_the_moments_that_cannot_wait():
    s, v = VehicleState("drone", rate_hz=1.0), Vehicle()
    s.update(v.heartbeat())
    assert s.due(T0)
    s.payload(T0)
    assert not s.due(T0 + timedelta(milliseconds=500))
    assert s.due(T0 + timedelta(milliseconds=950))      # a burst a hair early is on time
    assert s.due(T0 + timedelta(seconds=1))
    s.payload(T0 + timedelta(seconds=1))
    s.update(v.heartbeat(armed=True))                                   # armed: at once
    assert s.due(T0 + timedelta(seconds=1, milliseconds=100))
    s.payload(T0 + timedelta(seconds=1, milliseconds=100))
    s.update(v.heartbeat(armed=True, custom_mode=3))                    # AUTO: at once
    assert s.due(T0 + timedelta(seconds=1, milliseconds=200))


def test_a_kind_set_in_config_wins():
    s = VehicleState("boat", kind_override="surface")
    s.update(Vehicle(mav_type=m.MAV_TYPE_GROUND_ROVER).heartbeat())
    assert s.kind == "surface"


# ── the bridge ────────────────────────────────────────────────────────


def test_poses_go_to_the_vehicle_cameras_subject_at_the_rate():
    b, pub, clock = bridge()
    v = Vehicle()
    assert b.on_message("drone", v.heartbeat()) is True
    assert b.on_message("drone", v.position()) is False                  # within the second
    clock.t += timedelta(seconds=1)
    assert b.on_message("drone", v.position()) is True
    assert [(schema, cam) for schema, cam, _ in pub.sent] == [
        ("vehicle.pose.v1", "cam7"), ("vehicle.pose.v1", "cam7")]
    state = b.state_snapshot()["drone"]
    assert (state["camera"], state["published"], state["kind"]) == ("cam7", 2, "air")


def test_the_payload_is_on_contract():
    from opennvr_app_sdk import VehiclePose, typed_payload
    b, pub, _ = bridge()
    v = Vehicle()
    for msg in (v.gps(), v.position(), v.heartbeat(armed=True)):
        b.on_message("drone", msg)
    typed = typed_payload("vehicle.pose.v1", pub.sent[-1][2])
    assert isinstance(typed, VehiclePose) and typed.extra == {} and typed.armed is True


def test_the_manifest_may_publish_and_never_commands():
    assert MANIFEST.provides == ["vehicle_telemetry"]
    assert not getattr(MANIFEST, "actions", None)


def test_the_bridge_asks_for_telemetry_and_nothing_else():
    """ArduPilot streams position only once asked; the ask is a rate, never a command."""
    sent = []

    class Mav:
        def command_long_send(self, *args):
            sent.append(("command_long", args[2], args[4], args[5]))

        def request_data_stream_send(self, *args):
            sent.append(("request_data_stream", args[2], args[3], args[4]))

    link = type("Link", (), {"mav": Mav()})()
    b, _, _ = bridge(rate=2.0)
    b.request_streams(link, 1)
    assert sent == [("command_long", m.MAV_CMD_SET_MESSAGE_INTERVAL, mid, 500000)
                    for mid in (33, 24, 1)] + [
        ("request_data_stream", m.MAV_DATA_STREAM_ALL, 2, 1)]


# ── over the wire ─────────────────────────────────────────────────────


def free_udp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_a_vehicle_sending_udp_reaches_the_bridge():
    port = free_udp_port()
    cfg = AppConfig(vehicles=[VehicleConfig("rov", f"udpin:127.0.0.1:{port}", "cam8")],
                    rate_hz=5.0, dry_run=True)
    pub = FakePublisher()
    app = MavlinkBridge(cfg, publisher=pub)
    stop = threading.Event()

    def vehicle():
        v = Vehicle(mav_type=m.MAV_TYPE_SUBMARINE)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        while not stop.is_set():
            for msg in (v.heartbeat(armed=True, custom_mode=2), v.gps(),
                        v.position(alt=-3.0, rel=-3.0)):
                sock.sendto(msg.pack(v.mav), ("127.0.0.1", port))
            time.sleep(0.05)
        sock.close()
    sender = threading.Thread(target=vehicle, daemon=True)
    sender.start()
    runner = asyncio.create_task(app.run())
    try:
        for _ in range(100):
            if any(p["depth_m"] == 3.0 for _, _, p in pub.sent):
                break
            await asyncio.sleep(0.05)
    finally:
        app.stop()
        await runner
        stop.set()
    _, camera, payload = next(x for x in pub.sent if x[2]["depth_m"] == 3.0)
    assert (camera, payload["kind"], payload["mode"], payload["armed"]) == (
        "cam8", "underwater", "ALT_HOLD", True)
    assert app.state_snapshot()["rov"]["heard"] is True


# ── config ────────────────────────────────────────────────────────────


def write(tmp_path, text):
    p = tmp_path / "config.yml"
    p.write_text(textwrap.dedent(text))
    return str(p)


def test_config_reads_the_vehicles(tmp_path):
    cfg = load_config(write(tmp_path, """
        nats_url: nats://nats-apps:4222
        rate_hz: 2
        vehicles:
          - { name: d1, connection: "udpin:0.0.0.0:14550", camera: 7 }
          - { name: r1, connection: "tcp:sim:5760", camera: cam8, system_id: 2,
              kind: underwater }
    """))
    assert cfg.rate_hz == 2.0
    assert [(v.name, v.camera, v.system_id, v.kind) for v in cfg.vehicles] == [
        ("d1", "cam7", None, None), ("r1", "cam8", 2, "underwater")]


@pytest.mark.parametrize("text, says", [
    ("nats_url: n", "at least one vehicle"),
    ("nats_url: n\nvehicles: [{ name: a, camera: 7 }]", "needs name, connection and camera"),
    ("nats_url: n\nvehicles: [{ name: a, connection: x, camera: front }]", "not a camera id"),
    ("nats_url: n\nvehicles: [{ name: a, connection: x, camera: 7, kind: space }]", "kind is one"),
    (("nats_url: n\nvehicles: [{ name: a, connection: x, camera: 7 },"
      " { name: a, connection: y, camera: 8 }]"), "two vehicles are named"),
    ("nats_url: n\nrate_hz: 50\nvehicles: [{ name: a, connection: x, camera: 7 }]", "rate_hz"),
    ("vehicles: [{ name: a, connection: x, camera: 7 }]", "nats_url"),
])
def test_config_refuses_what_it_cannot_use(tmp_path, text, says):
    with pytest.raises(ValueError, match=says):
        load_config(write(tmp_path, text))


def test_camera_handles():
    assert camera_handle(7) == camera_handle("7") == camera_handle("cam7") == "cam7"


def test_the_example_config_loads():
    from pathlib import Path
    cfg = load_config(str(Path(__file__).resolve().parents[1] / "config.example.yml"))
    assert [v.name for v in cfg.vehicles] == ["survey-drone", "hull-rov"]
