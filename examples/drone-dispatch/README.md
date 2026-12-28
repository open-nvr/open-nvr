# Drone Dispatch

**A guard says yes, and a drone goes to where the alert is.** A fixed
camera raises an alert; a workflow asks a person; on yes this app arms
the drone, takes it to its cruise height, flies it to the point surveyed
for that camera, holds it there, and brings it home.

```
fixed camera ──alert──► workflow: "Send the drone?" ──yes──► dispatch {camera}
                                                                  │
            drone (ArduPilot, PX4)  ◄──── MAVLink goals ──────────┘
                     │
                     └── position ──► MAVLink bridge ──► track, geotagged findings, mission report
```

**Status: simulator demo.** It has flown ArduPilot's and PX4's
simulators only. It has not flown a real drone, and it is not in the catalog.

**ArduPilot and PX4 multicopters.** The app reads which one it is from
the vehicle's own heartbeat; there is nothing to set. Any other autopilot
is refused. What differs on PX4 is [below](#px4).

## What it does, and what it never does

| It does | It never does |
|---|---|
| Change the flight mode, arm, take off, fly to a point, return | Send velocity, attitude or motor commands, or switch any output: the autopilot flies, and nothing is dropped |
| Start a flight after a person's yes (`dispatch` is `confirm=True`), and move it after the person only where `follow` is on | Start a flight on an alert or an AI result alone |
| Come home on a recall, at `rtl_battery_pct`, after `on_scene_max_s`, `max_mission_s` after take-off however many points it was sent on to, when the point is not reached within `enroute_timeout_s`, when a step does not happen in time, or when the position or the battery level stops arriving | Fight a pilot: a mode change it did not ask for makes it stop sending and only watch, on the way home too |
| Refuse a dispatch with no contact, no GPS fix, no recent position, no battery reading or a low one, a point beyond `max_range_m` from home, an autopilot that is neither ArduPilot nor PX4, several vehicles on the link and no `system_id`, or the autopilot's geofence off or not reported | Replace the autopilot's own geofence, battery and link failsafes: set those on the vehicle. It reads them and shows them; it never changes a setting |
| Take the vehicle's state (armed, mode, position, battery) from the autopilot alone | Believe a companion computer, gimbal or ground station on the same link |
| Say "I am here" to the autopilot once a second, as a ground station does, so the autopilot's own link failsafe can tell when the app is gone | Take a drone someone else armed: if the drone is armed before the app's own arm command went out, the app stops and only watches |
| Send the drone home when the app is stopped while it is out, and say so loudly when it finds a drone in the air that it is not steering | Carry a dispatch across a restart: a restarted app does not know the flight. It says so, and `recall` brings the drone home |

## Actions

| Action | Needs a yes | What it does |
|---|---|---|
| `dispatch {camera, track_id?}` | yes | To that camera's point, or to the person where the camera's ground is surveyed. A drone already out is sent on to the new point. `camera` is an id (`3`, `cam3`) or the camera's name. |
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

(PX4's settings are [below](#px4).)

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

## PX4

The mission, its limits and its refusals are the same. What differs:

| | On PX4 |
|---|---|
| The mode it flies in | Hold (`AUTO_LOITER`), where PX4 takes a goal, and PX4's own take-off mode on the way up |
| The geofence | `GF_ACTION` must be 2 or more (hold, return, terminate, land) **and** `GF_MAX_HOR_DIST` or `GF_MAX_VER_DIST` above 0. PX4 ships with an action and both distances at 0, which is no fence: a dispatch is refused until one is set |
| Low battery, lost link, return height | `COM_LOW_BAT_ACT`, `NAV_DLL_ACT` (2 is return), `RTL_RETURN_ALT` |
| Lost link | PX4 listens for **any** ground station, not one id. If another ground station is connected too, PX4 does not notice that this app is gone; `link_loss_watches_this_app` stays empty |

**A pilot takes over by choosing any mode but Hold**, or by moving the
sticks where PX4 is set to give way to them (`COM_RC_OVERRIDE`). The app
then stops and only watches. **Switching to Hold does not stop it:** it
is the mode the drone is already in, so the app cannot tell. To stop the
drone where it is, use the app's `hold`.

A goal the app sends never asks PX4 to change its mode. A goal that is
still on its way when a pilot takes over is ignored, so it cannot take
the drone back. (PX4 logs each such goal as "command 192 unsupported", and
flies to it all the same while it is in Hold.)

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
uv run pytest -q                                   # 135 tests, no simulator needed
docker compose -f demo/compose.yml up -d           # ArduPilot's simulated copter
uv run python demo/run_demo.py                     # one dispatch, start to landed
uv run python demo/run_demo.py --scenario retarget # a second alert while it is out
uv run python demo/run_demo.py --scenario app-lost # the app dies on scene; the autopilot brings it home
docker compose -f demo/compose.yml down

docker compose -f demo/compose.yml --profile px4 up -d px4   # PX4's simulated copter
uv run python demo/run_demo.py --autopilot px4               # the same three scenarios
docker compose -f demo/compose.yml --profile px4 down
```

ArduPilot's simulator refuses to arm for the first minute or so while its
position estimate settles; the demo asks again, and prints the
autopilot's reason each time. The simulator starts with its geofence
off and 150 m wide, and with no link failsafe, so the demo first sets the
vehicle up over a second link, as its owner would in a ground station:
geofence on and 300 m wide, `FS_GCS_ENABLE` 1, and the ground-station id
set to the app's. The app itself never writes a setting.

In the `app-lost` flight the app's link is closed on scene without a
word to the drone. The autopilot turns for home by itself and lands,
because it has stopped hearing the app's heartbeat: ArduPilot's simulator
after 5 seconds, PX4's after 18 (it waits 10 seconds, then holds for 5
before it returns). Start the simulator again before the next flight if
the battery it simulates has run low.

## The whole story, with one command

On a machine with a running OpenNVR (`./start.sh`):

```bash
python3 examples/drone-dispatch/demo/stack/demo.py
```

A person walks past a fixed camera, OpenNVR's detector finds them, the
Intrusion app raises an alert, a workflow asks the guard, and on yes the
drone takes off and flies to that person. **Missions** shows it live, it
comes home, and the mission report is saved as one HTML file. The command
sets everything up, waits for Enter, and asks the guard's question in its
own window; an answer given elsewhere (Telegram, the API) counts too.

| | |
|---|---|
| Real | The detection, the alert, the workflow and its answer, the autopilot's own flight code, the app |
| Not real | The drone is a simulator. Both cameras are clips on a loop, so the drone's picture does not follow its flight, and what its camera finds is placed where the simulated drone was. Where the yard is on the ground is made up |

| Option | |
|---|---|
| `--yes [SECONDS]` | a rehearsal: starts without Enter and says yes by itself |
| `--autopilot px4` | a PX4 drone instead of ArduPilot |
| `--stay 45` | seconds over the person before it comes home; **Recall** on the page is sooner |
| `--follow` | the yes also covers following them |
| `--yard-clip`, `--drone-clip` | your own clips; or put `yard.mp4` and `drone.mp4` in `demo/clips/` |
| `--ground FILE` | surveyed spots for your own yard clip |
| `--build` | build the three apps again after changing their code |
| `--down` | remove what it added; the two cameras and their recordings stay |

- **Do the first run where there is internet**: it builds three images and
  fetches a simulator and, if there is no yard clip, OpenCV's sample of
  people crossing a yard. After that it needs none.
- With no drone clip it shows a stand-in that is not aerial and says so.
  With the Aerial model installed (`docker compose run --rm
  aerial-weights-init`, then `docker compose restart detect-pipeline`) the
  drone's camera uses it.
- It is a Docker project of its own, `drone-demo`. It stops with a message
  if the site already runs its own Intrusion, bridge or dispatch app.
- It acts as the site's first administrator, from inside core's container,
  so whoever can run Docker on the machine can run it. Use a demo machine,
  not a site that guards something.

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

**To the surveyed point**, one per fixed camera, unless that camera's
ground is surveyed too. That is accurate to the size of what the camera
watches. The drone then looks for the person with its own camera. With
the Aerial model on that camera a person seen from above can be
detected; it is not found every time, so the operator watches the feed.

**To the person**, when the point has a `ground`: 4 or more spots known
both in the camera's picture and on the ground. The app then listens to
that camera's live detections on OpenNVR's bus, takes the feet of the
person's box, and works out where on the ground they stand.

- With the alert's `track_id` it goes to that person, where they were
  last seen, up to 2 minutes ago. Without one it goes to the person in
  view, if there is exactly one. It never picks between two people.
- In every other case it goes to the surveyed point, and the answer
  (`aim`) and an alert say why: nobody in view, no detections arriving,
  the person outside the surveyed ground, further than
  `follow_radius_m` from the point, or outside the drone's geofence.
- A height lower than the cruise height is used over the point only. Over
  a person the drone stays at the cruise height.

**After the person**, when the point also has `follow: true` (off by
default). The guard's yes then covers following that one person, and the
drone goes along as they move:

- never further than `follow_radius_m` (100 m) from the camera's point,
  and never out of range or out of the geofence;
- the dispatch keeps its clocks: `on_scene_max_s` and `max_mission_s`
  bring the drone home however much the person moves;
- out of the camera's sight, the drone stays with the place they were
  last seen, and says so. It goes on if the same track comes back. A
  person who gets a new track id is somebody new: that needs a new yes;
- a track that jumps further than anyone can run has passed to somebody
  else: the following ends there. Two people who cross close together can
  still swap ids unnoticed, so the operator watches the feed;
- `hold`, `recall` or a pilot ends it. Only a new dispatch starts it again.

With `follow` off the drone stays with the place the person was at the
yes, and every later move needs another one.

It follows with the **fixed camera**, not with the drone's own, so it
follows only over the ground that was surveyed.

### Surveying a camera's ground

Pick at least 4 spots on the ground that are easy to find in the picture
(corners of a path, a drain cover), spread around the area that matters,
no three on one line. For each, write down its place in a snapshot as
fractions of the width and the height from the top left, and its lat and
lon. Use the same picture the detector sees, not a cropped one. The
drone is never sent to a person outside the shape the spots make, since a
few pixels there can be tens of metres.

A phone's GPS is off by several metres, and the result is no better than
the spots. A fifth and sixth spot let the app check them against each
other: it refuses to start when one is more than 5 m off, and logs the
largest error otherwise. It holds for flat ground, a camera that is not
moved or zoomed, and a lens without strong fisheye; survey again when
the camera moves.

## Not built

- Following with the drone's own camera, beyond the fixed camera's ground.
- Releasing a payload. An earlier draft switched a servo or a relay on
  scene; it was taken out because it had no height rule and never read
  back whether the output moved.
- Carrying a dispatch across an app restart (see above: it says the
  drone is out and offers the return).
- Light and loudspeaker control; more than one drone.
- MAVLink signing: anyone who can reach the vehicle's link can command
  it, with or without this app. Keep the link on a network you trust.
- Any check of local flight rules. Flying beyond line of sight needs
  permission in most places.

| | |
|---|---|
| Files | `drone_dispatch.py` (app, config, actions, link), `dispatch/mission.py` (the decisions; pure), `dispatch/commands.py` (everything it can send), `dispatch/telemetry.py`, `dispatch/geo.py`, `dispatch/ground.py` (picture to ground), `dispatch/sightings.py` (who is where) |
| Tests | 135: every path of a dispatch on real MAVLink messages, what goes on the wire, and the workflow safety rule |
