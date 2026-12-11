# mavlink-bridge example app

**Drones and ROVs report where they are.** Most drones and ROVs do not
run ROS 2 on board: they speak MAVLink (PX4 and ArduPilot drones,
ArduSub ROVs such as the BlueROV2). This app listens to each vehicle's
MAVLink stream and publishes its position as
[`vehicle.pose.v1`](../../docs/EVENT_CONTRACTS.md) on **its camera's**
subject, so where the vehicle was sits beside what its camera recorded
and detected.

```
drone / ROV ──MAVLink (UDP, TCP, radio)──► mavlink-bridge ──► apps bus
  (its video comes in separately, as an                 opennvr.events.vehicle.pose.v1.cam7
   OpenNVR camera, e.g. over RTSP)
```

**Read-only.** The bridge never commands a vehicle. The one thing it
sends is a request for telemetry rates (position, GPS, battery):
ArduPilot streams those on a link only once something on it asks, so a
link of the bridge's own would otherwise stay silent. Nothing moves.
Dispatching a vehicle is a later phase, behind the workflow safety rule
([RFC #985](https://github.com/open-nvr/open-nvr/discussions/985)).

## What a pose says

```json
{"vehicle": "hull-rov", "kind": "underwater", "frame": "wgs84",
 "observed_at": "2026-12-08T10:00:00+00:00",
 "lat": 51.5007, "lon": -0.1246, "alt_m": -4.2, "rel_alt_m": -4.2, "depth_m": 4.2,
 "heading_deg": 271.5, "ground_speed_mps": 0.4, "fix": "3d",
 "armed": true, "mode": "ALT_HOLD", "battery_pct": 81}
```

- **When:** `rate_hz` a second (1 by default), and at once when the
  vehicle arms, disarms or changes mode.
- **`kind`** comes from the autopilot's vehicle type (`air`, `ground`,
  `surface`, `underwater`), or from `kind` in config.
- **`mode`** is the autopilot's own name for it (ArduPilot's `LOITER`,
  ArduSub's `ALT_HOLD`, PX4's `MISSION`).
- **`depth_m`** is set for underwater vehicles (ArduSub reports depth as
  negative relative altitude).
- **No fix, no position:** `lat`/`lon` are null until the GPS has a fix
  (an ROV under water usually has none: its depth, heading and mode still
  report).
- **`observed_at`** is when the bridge received it: MAVLink carries the
  vehicle's boot time, not a clock.

**Only the autopilot counts.** A ground station, gimbal or companion
computer on the same link sends heartbeats too. The vehicle is the first
autopilot heard, or `system_id` when several vehicles share a link.

## Run

```bash
cd examples/mavlink-bridge && uv sync --extra dev
uv run pytest -q                       # real MAVLink messages, no vehicle needed
cp config.example.yml config.yml       # one entry per vehicle: name, connection, camera
python mavlink_bridge.py --config config.yml
```

Connections are as pymavlink names them: `udpin:0.0.0.0:14550` (the
vehicle or its ground station sends to the box; on ArduPilot, add an
output with MAVProxy or the companion's router), `tcp:host:5760` (a
simulator), `/dev/ttyUSB0` with `baud` (a telemetry radio).

**Try it on a simulator.** ArduPilot's SITL speaks MAVLink on TCP 5760:

```bash
docker run -d --name sitl -p 5760:5760 radarku/ardupilot-sitl
# config.yml: vehicles: [{ name: sitl, connection: "tcp:127.0.0.1:5760", camera: 7 }]
python mavlink_bridge.py --config config.yml      # dry_run: true to see poses in the log
```

## Beyond the bridge

- **A report per mission** is in core: `GET /api/v1/vehicles/{camera}/report`
  is the vehicle's last flight (arm to disarm), with its numbers, a drawing
  of the track with each finding where it was seen, and the findings'
  pictures. `?format=html` is one self-contained page that opens offline
  (no map tiles). The track and findings alone: `.../track`, `.../findings`.
- **Next, dispatch:** an alert on a fixed camera sends the drone, after a guard
  says yes (the workflow safety rule).
- **ROS 2 robots** publish the same `vehicle.pose.v1` from the ROS 2 bridge.

| | |
|---|---|
| Pattern | MAVLink reader → contracted domain event |
| Files | `mavlink_bridge.py` (app, links, publishing), `vehicle_state.py` (messages to a pose; pure) |
| Tests | 23, on real MAVLink messages and a vehicle sending UDP |
