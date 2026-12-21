# Drone Dispatch

**A guard says yes, and a drone goes to where the alert is.** A fixed
camera raises an alert; a workflow asks a person; on yes this app arms
the drone, takes it to its cruise height, flies it to the point surveyed
for that camera, holds it there, and brings it home.

```
fixed camera ──alert──► workflow: "Send the drone?" ──yes──► dispatch {camera}
                                                                  │
            drone (ArduPilot)       ◄──── MAVLink goals ──────────┘
                     │
                     └── position ──► MAVLink bridge ──► track, geotagged findings, mission report
```

**Status: simulator demo.** It has flown ArduPilot's simulator only. It
has not flown a real drone, and it is not in the catalog.

**ArduPilot multicopters only.** The flight modes it asks for are
ArduPilot's. A PX4 vehicle is refused: PX4 reads the same mode numbers
as different modes.

## What it does, and what it never does

| It does | It never does |
|---|---|
| Change the flight mode, arm, take off, fly to a point, return | Send velocity, attitude or motor commands, or switch any output: the autopilot flies, and nothing is dropped |
| Start a flight after a person's yes (`dispatch` is `confirm=True`) | Start a flight on an alert or an AI result alone |
| Come home on a recall, at `rtl_battery_pct`, after `on_scene_max_s`, `max_mission_s` after take-off however many points it was sent on to, when the point is not reached within `enroute_timeout_s`, when a step does not happen in time, or when the position or the battery level stops arriving | Fight a pilot: a mode change it did not ask for makes it stop sending and only watch, on the way home too |
| Refuse a dispatch with no contact, no GPS fix, no recent position, no battery reading or a low one, a point beyond `max_range_m` from home, an autopilot that is not ArduPilot, several vehicles on the link and no `system_id`, or the autopilot's geofence off or not reported | Replace the autopilot's own geofence, battery and link failsafes: set those on the vehicle. It reads them and shows them; it never changes a setting |
| Take the vehicle's state (armed, mode, position, battery) from the autopilot alone | Believe a companion computer, gimbal or ground station on the same link |
| Say "I am here" to the autopilot once a second, as a ground station does, so the autopilot's own link failsafe can tell when the app is gone | Take a drone someone else armed: if the drone is armed before the app's own arm command went out, the app stops and only watches |
| Send the drone home when the app is stopped while it is out, and say so loudly when it finds a drone in the air that it is not steering | Carry a dispatch across a restart: a restarted app does not know the flight. It says so, and `recall` brings the drone home |

## Actions

| Action | Needs a yes | What it does |
|---|---|---|
| `dispatch {camera}` | yes | To that camera's point. A drone already out is sent on to the new point. `camera` is an id (`3`, `cam3`) or the camera's name. |
| `recall` | no | Home, now. Before take-off it disarms instead, and keeps asking for 10 seconds in case the arm command was already on its way. With no contact the answer is `recall not delivered yet` with a warning, never `recalled`; the return is sent again every few seconds until the drone answers. After an app restart it also sends home a drone that is armed in the app's steering mode (GUIDED); a drone in any other mode is a pilot's and is left alone. |
| `hold` | no | Stops where it is and waits, until recalled or its time is up. |

Stopping never waits for a confirmation.

## Heights

The way to a point is flown at `cruise_alt_m`, which should clear
everything on the site. A point may have its own `alt_m`:

- lower than the cruise height: the drone flies across at the cruise
  height and comes down only once it is over the point;
- higher: the whole leg is flown at the point's height.

A drone sent on from a low point climbs where it is before it leaves.

## The vehicle's own failsafes

The app reads these settings from the autopilot when it connects and
every 30 seconds after, and shows them in `/state` under
`vehicle.failsafes`. The fence settings a dispatch cannot start without
are asked for again every 5 seconds until they arrive:

| In `/state` | ArduPilot setting | What the app does with it |
|---|---|---|
| `geofence_on` | `FENCE_ENABLE` | Off or not reported: every dispatch is refused, and the refusal says why. A site that flies without a fence on purpose sets `limits.require_fence: false` |
| `geofence_radius_m`, `geofence_height_m` | `FENCE_RADIUS`, `FENCE_ALT_MAX` (with `FENCE_TYPE`, `FENCE_MARGIN`) | Not reported yet while the fence is on: the dispatch is refused and says which one is missing. A point outside the circle, or a leg above the height, is refused. ArduPilot ignores such a goal without a word, so the drone would take off and then stay where it is; this was seen on the simulator |
| `low_battery_action_set` | `BATT_FS_LOW_ACT` | Shown only |
| `link_loss_action_set` | `FS_GCS_ENABLE` | Shown only |
| `link_loss_watches_this_app` | `MAV_GCS_SYSID` (`SYSID_MYGCS` on older firmware) | Shown only. True when it equals `vehicle.app_system_id` (253 unless you change it) |
| `return_height_m` | `RTL_ALT` (or `RTL_ALT_M`) | Shown only |

The app checks that the fence is on and that the point is inside its
circle and under its height. It does not read a polygon fence, and what a
breach does is still yours to set.

**When the app or its link is lost, only the autopilot can bring the
drone home.** For that, three things must be true on the vehicle, and
the app sets none of them:

1. `FS_GCS_ENABLE` is set to an action (1 is return to launch).
2. `MAV_GCS_SYSID` (`SYSID_MYGCS` on older firmware) is the app's
   `app_system_id`. The autopilot listens for the heartbeat of that one
   ground station and no other. If it names your ground station instead,
   the autopilot notices when the ground station goes, and not when this
   app goes.
3. `BATT_FS_LOW_ACT` is set, for the same reason.

The app sends its heartbeat once a second whenever it has a link (not in
a dry run). While the app has no contact it sends nothing but the return
it was already asked for, shows `contact_lost` in `/state`, and raises a
high alert when contact goes and when it comes back.

## What it tells people

Every step of a dispatch is an alert on the camera the dispatch was for:
armed, on its way, on scene, returning, landed. Those are low severity.
Anything that went wrong is a **high** alert of type `drone_problem`:
it could not arm, someone else armed it first, it disarmed, a pilot took
over, contact was lost, the app found the drone in the air without
steering it (after a restart), the autopilot turned
for home by itself, the battery fell or stopped reporting, the position
stopped arriving, the point was not reached in time, or the drone has
not taken up a return 15 seconds after it was asked for. In that last
case the app keeps asking and `/state` shows `return_not_taken_up`; the
drone is still where it was and needs a pilot.

Alerts are handed to a sender of their own. A message bus that is slow
or down delays the alerts; it never delays what is sent to the drone.
The name on a dispatch is the signed-in person OpenNVR forwarded with
the call; a workflow or a script is named by its `_actor` parameter.

## Try it on the simulator

Needs Docker and `uv`. No OpenNVR stack.

```bash
cd examples/drone-dispatch && uv sync --extra dev
uv run pytest -q                                   # 67 tests, no simulator needed
docker compose -f demo/compose.yml up -d           # ArduPilot's simulated copter
uv run python demo/run_demo.py                     # one dispatch, start to landed
uv run python demo/run_demo.py --scenario retarget # a second alert while it is out
uv run python demo/run_demo.py --scenario app-lost # the app dies on scene; the autopilot brings it home
docker compose -f demo/compose.yml down
```

The simulator refuses to arm for the first minute or so while its
position estimate settles; the demo asks again, and prints the
autopilot's reason each time. The simulator starts with its geofence
off and 150 m wide, and with no link failsafe, so the demo first sets the
vehicle up over a second link, as its owner would in a ground station:
geofence on and 300 m wide, `FS_GCS_ENABLE` 1, and the ground-station id
set to the app's. The app itself never writes a setting.

In the `app-lost` flight the app's link is closed on scene without a
word to the drone. On the simulator the autopilot turned for home 5
seconds later and landed, because it had stopped hearing the app's
heartbeat. Start the simulator again before the next flight if the
battery it simulates has run low.

## On a stack

1. Give the drone's MAVLink stream to the box (see `config.example.yml`),
   one link for this app and one for the
   [MAVLink bridge](https://github.com/open-nvr/open-nvr/tree/main/examples/mavlink-bridge),
   which records where the drone was.
2. Add the drone's video as a camera (RTSP or WHIP), and name that camera
   in the bridge's config.
   Set that camera's Detection model to **Aerial** (Settings, Detection):
   the stock models learned from photos taken at eye level and find
   little or nothing from above. The model file has to be installed
   first; the steps and what the model was measured to find are in
   [detect-pipeline/README.md](https://github.com/open-nvr/open-nvr/blob/main/detect-pipeline/README.md).
3. Survey one point per fixed camera into `points`.
4. Save `demo/workflow.example.yml` as a workflow. It starts in Test,
   where it asks nobody and sends nothing; an admin turns it On.

## Where the drone is sent

Version one flies to **one surveyed point per fixed camera**: accurate
to the size of what that camera watches. The drone then looks for the person
with its own camera. With the Aerial model on that camera a person seen
from above can be detected; it is not found every time, so the operator
watches the feed. Placing the incident exactly needs a calibration
from a camera's pixels to the ground, which OpenNVR does not have yet;
when it does, `dispatch` already takes a new point for a drone that is
out (the retarget path), so the app follows a subject who moves.

## Not built

- A screen of its own (map, live drone view, buttons): the actions are in
  the catalog and in workflows only.
- Pixel-to-ground location and following a moving subject.
- Releasing a payload. An earlier draft switched a servo or a relay on
  scene; it was taken out because it had no height rule and never read
  back whether the output moved.
- Carrying a dispatch across an app restart (see above: it says the
  drone is out and offers the return).
- Light and loudspeaker control; more than one drone; PX4.
- MAVLink signing: anyone who can reach the vehicle's link can command
  it, with or without this app. Keep the link on a network you trust.
- Any check of local flight rules. Flying beyond line of sight needs
  permission in most places.

| | |
|---|---|
| Files | `drone_dispatch.py` (app, config, actions, link), `dispatch/mission.py` (the decisions; pure), `dispatch/commands.py` (everything it can send), `dispatch/telemetry.py`, `dispatch/geo.py` |
| Tests | 67: every path of a dispatch on real MAVLink messages, what goes on the wire, and the workflow safety rule |
