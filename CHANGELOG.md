# Changelog

All notable changes to OpenNVR are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **An alert when a background task stops.** If one of core's background
  jobs (recording watchdog, retention, camera status, disk check and
  others) stops running or keeps crashing, a critical system alert says
  which one and since when: a toast, a row on Alerts → System and a
  "Background tasks: N stopped" chip on the dashboard, shown only while
  something is stopped. With *Send alerts to enabled integrations* on
  (Configuration → System Health) it also goes to email, webhook, Slack
  and Teams. It clears on its own when the job runs again. See
  `docs/OBSERVABILITY.md`.
- **Search and filters on Alerts → System.** Search, status, severity,
  type and camera on one line; the table is more compact and scrolls on
  its own, with the header kept in view.
- **Less CPU spent on monitoring.** Core no longer writes two log lines
  for every recording segment MediaMTX reports (failed calls are still
  logged), and the footage figures on the metrics endpoint are summed at
  most every 5 minutes instead of on every read.
- **The web app in German.** Pick DE in the language switcher, or let a
  German browser choose it. Dates and numbers follow `de-DE`. German is
  maintained by the community: a string that has no German yet shows in
  English, and a PR does not have to add German.
- **Storewise in the App Catalog.** A paid app for shops and showrooms:
  people in and out at the entrance, visits and stay per zone, and sales
  conversion, hour by hour, on its own page (port 9340). A 14-day trial
  for up to 4 cameras is built in. See `docs/apps/storewise.md`.
- **Missions: answer "Send the drone?" on the page.** When a workflow
  asks a person before it sends the drone, the question shows on top of
  Missions with a picture from the camera, its replies as buttons and the
  time left. Until now it could only be answered through Telegram or the
  API. It needs *Answer workflow approvals*, and only questions that would
  send the drone show there.

### Security

- **The alarm relay URL is held to the webhook target guard.** The alarm
  action webhook skipped the check the integration webhooks use, so a user
  holding `alerts.manage` could point it at a cloud metadata address or at
  a host outside `webhook_allowed_hosts`, and read the HTTP status back
  through the action test. Saving such a URL now answers 422, and a URL
  stored earlier is refused when the action fires. Reported by Ugur Celik
  (ucsurf), coordinated disclosure.
  **On upgrade:** if `webhook_allowed_hosts` is set, it now covers the
  alarm relay too. A hooter or siren relay whose host is not in the list
  stops firing until you add it; the Alarms page shows "This relay will
  not fire" with the reason under the relay URL.
- **The webhook target guard knows the metadata address in its other
  spellings.** `http://2852039166/`, `http://[::ffff:169.254.169.254]/`
  and a hostname that resolves to a metadata address passed the check,
  which compared plain IP addresses only. All three are refused now, for
  the alarm relay and for webhook, Slack, Teams and Home Assistant
  integrations.

### Fixed

- **Cloud pushes end with the server.** A camera pushed to an RTMP, RTMPS
  or SRT server (Cloud → Streaming) runs as an FFmpeg process beside the
  server, and nothing stopped it when the server process stopped. After a
  restart of the server alone, or a crash, the old push carried on where
  the page could not stop it, and the server started a second one for the
  same target. The server now stops its pushes when it shuts down, and a
  push also ends if the server process is killed (#1468).
- **Cloud pushes start again after a restart.** A camera being pushed
  to an RTMP, RTMPS or SRT server (Cloud → Streaming) stopped when the
  server restarted, after an update or a power cut, and stayed stopped
  until someone pressed Start. Targets that were on now start again by
  themselves. Nothing starts in offline mode.
- **A stream left running by a failed camera delete stops at the next core
  restart.** The sweep for camera paths that no camera owns ran only when
  the media server started, by which point it had already forgotten them.
  Core now runs it at its own start too, so a restart or an update stops
  the leftover stream and its recording, and frees a USB webcam for the
  camera that replaces it (#926).
- **Orphaned camera paths are swept on MediaMTX startup and failed camera
  delete teardowns warn the user.** Deleting a camera still tombstones it if
  MediaMTX cannot remove the path, but the response and Cameras UI now warn
  that the stream may still be running until the next MediaMTX restart, and
  startup provisioning removes configured camera-prefixed paths that no
  active, undeleted camera owns (leaving manual non-prefixed paths alone)
  (#926).
- **The ROS 2 bridge publishes detections.** Its detections topic stayed
  silent: it listened for `detection.observed.v1`, which nothing
  publishes. It now reads the detector's own messages and sends the same
  shape on the same topic, and `stamp` is when the frame was decoded, not
  when the result was published. The event contracts say the event is not
  published yet.

- **The updater reads a comment after a pin in `.env` as a comment.** A
  line such as `CORE_TAG=0.1.14   # ours` was read with the comment as part
  of the tag, so the updater took the pin for one set by hand, left it out
  of the update, and the site got the new release's other images with the
  old core. It now ends an unquoted value at the comment, as Compose and
  `start.sh` do; a quoted value keeps what is inside its quotes.
- **Uninstall removes the updater's cosign image.** The updater pulls it by
  digest, so Docker keeps no tag for it and the uninstaller did not
  recognise it: 169 MB stayed on the disk. It is now matched by the exact
  digest OpenNVR pins, in `uninstall.sh` and `uninstall.ps1`; another
  version of cosign on the machine is left alone.
- **A workflow says when an app refused.** An app that answered "I will
  not" (Drone Dispatch: no contact, low battery, no geofence) was recorded
  as done. The step is now recorded as failed with the app's reason, and
  Missions shows it to whoever said yes.
### Fixed

- **Missions beside an ROV.** The Drone Dispatch card, with its Hold and
  Recall buttons, showed under every vehicle, as if they moved the one on
  the page. It now shows with the app's own drone, and on every page while
  that drone is out, so Recall stays within reach. Each finding under
  water says how deep it was seen.
- **With the motion gate off, the detector looks at the whole picture.**
  It looked at the largest square in the middle, so 44% of a 16:9 picture
  was never searched. And on a machine that keeps up with one region a
  frame, that one look went to a small crop around an object already
  found, so a moving camera (a drone, an ROV) saw nothing new until that
  track had expired. The picture is now covered in full and first, by
  squares side by side when the budget has room for them and otherwise in
  one padded look; close looks at the tracks get the rest.
- **Drone Dispatch's alerts reach the inbox.** Every step of a flight,
  and every problem (a pilot took over, contact lost, low battery), was
  sent under the wrong app name and refused by the apps bus, with only a
  line in the app's own log. Flights were not affected.
### Added

- **Drone Dispatch flies PX4 drones too.** The app reads from the
  vehicle whether it runs ArduPilot or PX4 and speaks its language: PX4's
  modes, heights above sea level and geofence settings. The mission and
  its limits are the same. PX4 ships with a geofence action but no
  distance, which is no fence, so a dispatch is refused until one is set.
  A goal never asks PX4 to change its mode, so it cannot take the drone
  back from a pilot. `demo/run_demo.py --autopilot px4` flies it on PX4's
  simulator; not flown on a real drone.
- **The drone story with one command.**
  `python3 examples/drone-dispatch/demo/stack/demo.py`, beside a running
  OpenNVR: a person in a camera clip is detected, the guard is asked, and
  on yes a simulated drone (ArduPilot or PX4) flies to them, live on the
  Missions page, comes home and leaves its mission report. `--down`
  removes it.
- **An ROV's dive with one command.**
  `python3 examples/seabed-survey/demo/dive.py`, beside a running OpenNVR:
  a simulated ROV (ArduSub) dives and surveys the bottom while the seabed
  model looks at a real ROV's footage; the finds show live on Missions with
  their depth, and the mission report and the litter list are saved.

## [0.1.14] — 2026-12-25

An Apache-2.0 default detector, new detection models, drones and underwater vehicles, simpler roles, and seven security fixes. The CPU detector is now YOLOX-tiny (Apache-2.0) by default; a camera can run its own detection model, and the AI page shows which detector runs and steps down when the machine does not keep up. New detection models trained by the OpenNVR team: `aerial-yolox`, `seabed`, `pool`, `pool-underwater` and `pool-distress`, licensed AGPL-3.0-or-later with a commercial licence available; `aerial-yolox` and `seabed` use an 8-bit build on the Qualcomm NPU where one is installed. Missions shows a drone's flight live, and Drone Dispatch and Seabed Survey are new example apps. A role is Administrator or Custom, the built-in roles are fixed, and a site has one superuser. Seven security advisories are fixed (**on upgrade: the site key is refused through the web port, and changing your own password or e-mail through the API needs the current password; see Security below**). `./start.sh --main` and `--ref` install a chosen commit, and `start.sh` refuses a root shell in a normal user's checkout. Adapter pins at `0.1.14` (adds the `movenet` body-point adapter, which may be used commercially). App SDK 0.18.0 (`sdk-v0.18.0`, published earlier and unchanged).

### Added

- **Missions: a drone's flight, live.** A new page under Applications,
  shown once an app reports a vehicle's position (the MAVLink bridge).
  It puts the drone's camera beside a drawing of the flight so far: the
  track, where the drone is and which way it points, where it was sent,
  the surveyed points, and each finding where it was seen. Height or
  depth, speed, battery, mode and how old the last position is sit
  above, and a position more than 5 seconds old is marked as old. With
  Drone Dispatch it shows the phase, the distance to go and the last
  steps, banners for dry run, lost contact and a return that was not
  taken up, and Hold and Recall buttons (Recall needs no
  confirmation). The drawing uses the mission report's rules and
  colours and needs no map tiles, so it works offline. Drone Dispatch's
  `/state` now gives the target's and the surveyed points' positions.

- **Drone Dispatch: to the person, not only to the point.** Give a fixed
  camera 4 or more spots known both in its picture and on the ground
  (`ground`), and a dispatch goes to where the alert's person stands,
  worked out from the live detections. It never picks between two people:
  when it is not clear who or where, the drone goes to the surveyed point
  as before and says why. With `follow: true` on that camera (off by
  default) the guard's yes also covers following that one person, within
  `follow_radius_m`, the range and the drone's geofence; Hold, Recall, a
  pilot and the time limits end it. Flown on ArduPilot's simulator only,
  with made-up detections.

- **MoveNet in the adapter catalogue: body points on a model a paid app
  may use.** The `movenet-pose-estimation` adapter (Google's MoveNet,
  Apache-2.0; ai-adapter) is listed on the AI models page and has a
  compose service. It answers the same task as YOLO Pose
  (`pose_estimation`) with the same result shape, but finds nobody by
  itself: the caller sends the person boxes the detector already made.
  It is not part of the `apps` profile, which already starts YOLO Pose
  for that task. Add `movenet` to `OPENNVR_EXAMPLE_PROFILE`; it registers
  with KAI-C as `movenet`, and an app calls it by that name. Its image
  tag is `MOVENET_ADAPTER_TAG` (`main` until the next adapter release).

- **App SDK 0.18.0: lost tracks, id jumps and the photo of the moment.**
  Three faults found while testing a people-watching app on recorded
  clips, fixed once for every app. Each is opt-in; an app that changes
  nothing behaves as before.
  - `lost_after_misses` (config, and `tier0_to_detections(...,
    lost_after_misses=)`, `seen_now(detections)`): the pipeline keeps a
    track it can no longer find for about ten looks at its last place, so
    a person who has left was still counted for about 5 s. With the
    setting at 2 a `Detector` never delivers such a track. Bridged
    detections now carry the track's `misses`, `matched` and
    `since_match_s`. The scaffold's `config.example.yml` sets 2.
  - `Tripwire(max_step=)`: a move longer than this between two looks is
    an id that passed from one person to another and is not a crossing.
    On one clip 7 of 12 crossings were such jumps.
  - `MomentFrames`: asks for the recording's frame of a past moment when
    it can be read (30, 60 and 120 s after it by default) and gives up
    after the last try. A live snapshot taken when a rule fires is late,
    and a person walking through a door is often out of it.
  - Rule 11 in `docs/BUILDING_EFFICIENT_APPS.md` and the generated
    `AGENTS.md` and skill.
  Measured on one Mac with recorded clips and CPU detection at 1.4 to
  1.9 frames a second; the defaults come from that one run. No example
  app is changed.

- **Drone Dispatch example** (`examples/drone-dispatch/`). After a person
  says yes in a workflow, the app sends an ArduPilot multicopter to the
  point surveyed for the camera an alert came from, holds it there and
  brings it home; `recall` and `hold` need no yes. It sends the autopilot
  goals only, switches no output, and stops sending when a pilot changes
  the mode, on the way home too. It refuses a dispatch with no contact, no
  GPS fix, no battery reading or a low one, a point out of range, an
  autopilot that is not ArduPilot, or the autopilot's own geofence off or
  too small for the point, and comes home when the point is not reached in
  time or `max_mission_s` after take-off. The way to a point is flown at
  the cruise height; a lower point's height is taken only over the point.
  It sends a ground-station heartbeat so the autopilot's link failsafe can
  act when the app is lost (set `MAV_GCS_SYSID` to the app's id on the
  vehicle), sends the drone home when the app is stopped while it is out,
  and after a restart says the drone is in the air and lets `recall`
  bring it home. Lost contact is a loud alert, and a recall the drone has
  not heard is reported as not delivered.
  Flown on ArduPilot's simulator only (two scripted flights, start
  to landed); it has not flown a real drone and is not in the App Catalog.

- **Seabed Survey, an example app for underwater vehicles.** Select an
  ROV's camera for it and it lists, for each dive, every litter find with
  its class, material, picture, time, depth and position, counts the finds
  per class, and exports the dive as CSV. It runs no model and keeps no
  store. It needs a detector on the camera that knows seabed litter (the
  grouping is written for the SeaClear label set) and the MAVLink bridge
  for depth and position. `docker compose --profile seabed-survey up -d
  seabed-survey`; see `examples/seabed-survey`.

- **Apps can read a vehicle camera's path and what it saw where.**
  `nvr.vehicles.track(camera)` and `nvr.vehicles.findings(camera)` in the
  app SDK (sync and async), served by `GET
  /internal/app/vehicles/{id}/track` and `/findings`. They give the same
  answers as the operator's vehicle routes, for the cameras selected for
  the app only. An answer says `truncated` when the window held more than
  it returns (the operator's findings route says it too), and
  `newest=True` asks for the newest part first.
- **A detection model that names a person at a pool swimming or in
  distress: `pool-distress`.** A camera's Detection model field now also
  offers Pool, swimming or distress (first model): a YOLOX-s
  fine-tuned on the underwater pool set and on pictures from many other
  videos, for a pool camera over or under the water. It is not a drowning
  detector: on videos it had not seen it names 59 of 167 people in
  trouble `distress` through the pipeline's detector (AP50 0.47), and on
  the underwater pool it is no better than `pool-underwater`. `auto`
  never chooses it. The weights file is not a public download: it comes
  with the Splashwise app.
- **A detection model for a camera under the water of a pool:
  `pool-underwater`.** A camera's Detection model field now also offers
  Pool, underwater camera: a YOLOX-s fine-tuned on one pool
  filmed from under the water, which names the person it finds
  `swimming`, `struggling` or `drowning`. It is a first model from one
  pool and one session, scored only on later frames of that recording
  (AP50 0.77; `drowning` 0.55), and it is not a drowning detector: an app
  should hold its names over time before saying anything. `auto` never
  chooses it. Through the pipeline's detector on the test part it names
  `drowning` right on 78 of 266 frames and calls the rest `swimming`. The
  weights file is not a public download: it comes with the Splashwise app.
- **A detection model for a camera over a swimming pool: `pool`.** A
  camera's Detection model field now also offers Pool: a YOLOX-s
  fine-tuned on pools filmed from above, which names a body at
  the surface (`swimmer`), a body under it (`swimmer_under`) and heads. On
  videos kept out of training it finds 82 to 87 % of the people in the
  water where the stock model finds 1 to 13 %. It is a first model, from
  946 images of underwater hockey and lane racing, not tried on a leisure
  pool or an ordinary CCTV camera. `auto` never chooses it
  (`DETECT_PROFILE=pool` runs it for the whole box). The weights file is
  not a public download: it comes with the Splashwise app.

- **A detection model for underwater vehicles: `seabed`.** A camera's
  Detection model field now also offers Seabed: a YOLOX-s
  fine-tuned on ROV footage from the SeaClear data set, which names litter
  by item and material, animals, plants and the vehicle's own parts (40
  classes). It is a first model: mAP50 0.41 on water it has not seen, and
  it does not find plastic bags or fish. `auto` never chooses it
  (`DETECT_PROFILE=seabed` runs it for the whole box). The weights file is
  not in a weights image yet: copy it into the weights volume.

- **The aerial model built on YOLOX.** A camera's Detection model
  field now also offers Aerial (YOLOX-s): a YOLOX-s fine-tuned on the
  same drone footage, split and classes as the YOLO26n aerial model, with
  no part from Ultralytics (`DETECT_PROFILE=aerial-yolox`).
  Scored next to it by one script on the same images it finds as much or
  more: validation mAP50 0.836 against 0.816, life-saving gear 0.57
  against 0.47. The YOLOX detector now takes a model's own class names
  (it read every model's classes as COCO's) and says once in the log when
  the model's class count and the names disagree. The weights file ships
  in the aerial weights image from `v1.1.0`:
  `docker compose run --rm aerial-weights-init` now copies both aerial
  models.

- **`seabed` runs an 8-bit build on the Qualcomm NPU where one is
  installed.** The catalogue has a new entry, the seabed YOLOX-s quantised
  to 8 bits and compiled for the QCS8275, and the `seabed` profile on the
  Qualcomm image now names both builds, as `aerial-yolox` does: the 8-bit
  build when its files are installed, pass their checksums and the chip
  matches, the float model otherwise. Measured on a Ventuno Q with the
  scoring script: validation mAP50 0.476 against 0.490 for the float model
  and mAP50-95 0.302 against 0.328; the model call takes 11.9 ms. In the
  running detector a call on a whole 1080p frame takes 30.5 ms against
  61 ms for the float model, and 57 ms against about 140 ms once objects
  are tracked; the floor stays at 0.4. The compiled files are not
  published yet, so every box keeps the float model until they are
  installed; `detect-pipeline/models/README.md` has the recipe.

- **`aerial-yolox` runs an 8-bit build on the Qualcomm NPU where one is
  installed.** The catalogue has a new entry, the same YOLOX-s quantised to
  8 bits and compiled for the QCS8275. Measured on a Ventuno Q through the
  detector, one whole 1080p frame at 1280: 18.5 ms against 45.8 ms for the
  float model, loading in 0.3 s against 5.9 s; validation mAP50 0.825
  against 0.836 and mAP50-95 0.537 against 0.568; on 60 frames it found
  99.3 % of what the float model found. A named profile can now list more
  than one build of one model: it runs the first the box can run (files
  present, checksums right, the chip it was compiled for) and the last
  otherwise, and the log names the build passed over and why. The compiled
  files are not published yet, so every box keeps the float model until
  they are installed; `detect-pipeline/models/README.md` has the recipe.
  `scripts/yolox_aihub_qcs8275.py` gained `--images` (whole frames as
  calibration) and `--range-scheme` (the aerial model needs `min_max`: with
  AI Hub's default it never scored above about 0.5), and
  `scripts/yolox_split_head.py` now drops the layers the new head no longer
  needs, which the compiler refused in an export that was not simplified.

  **Check this if you set `DETECT_DETECTOR=yolox` by hand:**
  `DETECT_ONNX_LABELS` now applies to YOLOX too. Before, YOLOX ignored it
  and always used COCO's names; now a names line left in `.env` from
  another model is put on a stock COCO YOLOX model's boxes. Clear it for a
  stock model. The log warns when an 80-class model is given 80 names that
  are not COCO's.

- **The aerial model installs with one command.** It now ships in its own
  weights image, `ghcr.io/open-nvr/aerial-detection-weights`, pinned to the
  release asset and to the checksum the detector checks.
  `docker compose run --rm aerial-weights-init` copies it into the weights
  volume. It is not pulled by `up`, because most sites have no camera that
  looks down.

- **Install main's newest commit: `./start.sh --main`** (`.\start.ps1
  --main` on Windows). A fresh clone of main installed the last release's images, because `.env.example` pins
  `CORE_TAG` to it, so main's compose files and scripts ran with images
  older than themselves. `./start.sh --main`, on a folder not yet set up,
  checks it out at origin/main, makes sure CI has published that commit's
  core and detect-pipeline images (`sha-<7>`), and runs the installer with
  `CORE_TAG` set to them; the adapters stay on the release. Nothing changes
  until the images are found. It is for test sites: no release key signs
  it, so the updater treats the site as off-release (`./start.sh update
  --adopt` takes it to the next release). A folder already set up moves
  with `./start.sh update --ref main --unsigned`, which backs up first.

- **Install any branch, tag or commit: `./start.sh --ref <name>`**
  (`.\start.ps1 --ref <name>` on Windows). The same as `--main` for a PR
  branch, a tag or a commit id: a branch is checked out tracking origin's,
  a tag or commit detached, and its `sha-<7>` images must be on GHCR before
  anything moves (CI publishes them for every push to open-nvr/open-nvr; a
  fork's branch has none). A commit older than `--main` is refused, because
  its installer would install the release; install the release or main and
  move with `./start.sh update --ref <name> --unsigned` instead.

- **Release notices and the team, from inside the app.** The only ask for
  release notices was one line at the end of the installer's output. An
  administrator now sees a one-line offer above the dashboard once a camera
  is added (until they sign up or say no), and the Support page and
  Configuration → OpenNVR Updates have a button for it. The Support page
  also gains Talk to the team and Ask for a free pilot, which open the
  contact form on opennvr.org; a box adds the version and camera count to
  the message, unticked by default. All of them are links opened in the
  browser: the deployment sends nothing, and the email address rides in the
  URL fragment, which no server sees (docs/WHAT_OPENNVR_SENDS.md).

- **Aerial detection model for cameras that look down.** A camera's
  Detection model field now offers Aerial: a YOLO26n fine-tuned on drone
  footage (SeaDronesSee, CC0, and UAV-OBB, CC BY 4.0), for a drone's video
  feed or a mast over a car park or harbour, where the stock models find
  little or nothing. It runs at 1280 px with a floor of 0.35 and reports its
  own ten classes (person, car, truck, bus, motorcycle, vehicle, boat,
  jetski, life_saving, buoy); validation mAP50 0.846. `auto` never chooses
  it; `DETECT_PROFILE=aerial` runs it for a whole box. A profile now carries
  its model's class names (`DETECT_ONNX_LABELS`), and the detector says once
  when a model's class count does not match the names it was given, instead
  of putting COCO's names on another model's boxes. The file is a pinned
  release asset checked against its SHA-256; detect-pipeline/README.md has
  the model card, the dataset credits and how to install it.

- **Detection model on the AI page.** A new panel shows which detector the
  pipeline runs and offers the measured profiles as cards: Auto, Accurate,
  Fast and Classic, each with the model it would run on this box, the
  people and vehicles it found on our labelled footage, its false alarms,
  its licence and the number of busy cameras it was measured to hold.
  Choosing one needs `ai.manage` and is confirmed first: the detector
  restarts itself to load the model, so detection pauses on every camera
  for up to a minute. A choice made here is kept by core and wins over
  `DETECT_PROFILE` in `.env`; "Use the install setting" clears it. The
  detect-pipeline serves the catalogue at `/detector` on its metrics port,
  core serves it at `GET /api/v1/ai-models/detector` and takes the choice at
  `PUT /api/v1/ai-models/detector`.

- **YOLOX-tiny has measured numbers and a checksum in the detector
  catalogue.** Scored on the labelled test set through the service's own
  detector path on CPU, at a floor of 0.5: 65 % of people and 59 % of
  vehicles found, 7 false alarms, against 64 % / 58 % / 7 for YOLO26n in
  the same setup, at the same or a little higher cost per crop. A profile
  that runs it refuses a `yolox_tiny.onnx` that is not the Megvii release
  file. Table in `detect-pipeline/README.md`.

- **A camera can run its own detection model.** A camera's detection
  settings gain a Detection model field (Accurate, Fast, Classic, or the
  same as the system). The detector loads the extra model the first time a
  camera asks for it and shares it between the cameras that chose it; a
  model is never loaded twice, and a choice the box cannot run leaves the
  camera on the system model with the reason shown. The Detection model
  panel on the AI page lists the cameras with their own model. Each extra
  model takes memory and shares the box's compute. Field: `profile` in
  `PUT /api/v1/cameras/{id}/detection-settings`; `camera_models` in the
  pipeline's `/detector` document.

- **The detector says when the box does not keep up, and Auto steps down.**
  When a quarter of the decoded frames, across all cameras, were never
  detected on in 8 of the last 10 minutes, the Detection model panel shows
  a notice. On a fixed profile nothing is changed: the notice names the
  profile that runs a model measured faster, if one is installed, with a
  button to choose it. On Auto the detector switches to that faster model
  by restarting, records the switch in the audit log
  (`tier0.detector_step_down`) and shows it on the panel with its date and
  reason; "Go back to the more accurate model" (`ai.manage`) takes it back,
  and choosing any profile clears it. A faster model is only offered or
  switched to when the detector is at least half of the time spent on
  frames. New: `DELETE /api/v1/ai-models/detector/step-down`, an `overload`
  and a `stepped_down` section in the `/detector` document.

- **Detector profiles check a compiled model's files before using it.** The
  catalogue now lists the SHA-256 of each file of the YOLOX builds for the
  QCS8275. `auto` passes over a model whose files are missing, changed or
  from another release, and logs the reason; a profile named outright logs
  an error and still lets the detector try. The catalogue also carries each
  model's measured numbers, and `profiles.describe()` returns the whole
  picture for one box as plain data, for a settings page to come.

- **Signed webhooks.** A webhook integration with a signing secret
  (Settings > Integrations; *Generate* makes one) signs every delivery:
  `X-OpenNVR-Signature: v1=<HMAC-SHA256 of "<timestamp>.<body>">` with
  `X-OpenNVR-Timestamp`, so a receiver can check it came from this OpenNVR,
  unchanged and recent. Every delivery also carries `X-OpenNVR-Delivery`,
  an id to de-duplicate on. The body is serialised once and those exact
  bytes sent. The secret is sealed and masked like the others; the
  existing `X-Auth-Token` is unchanged. `docs/WEBHOOKS.md` has receiver
  examples in Python and Node, both tested against real deliveries.

- **`DETECT_PROFILE`: choose the detector with one setting.** `auto`,
  `accurate`, `fast` or `classic` picks a measured model for the hardware
  (on the Qualcomm NPU image: YOLOX-m, YOLOX-s or YOLO26n) and sets its
  file, input size, confidence floor, backend and provider together. Empty,
  the default, leaves the `DETECT_*` settings exactly as they are. The table
  is in `detect-pipeline/README.md`. The Qualcomm overlay mounts the YOLOX
  builds from the checkout into the detector container, so on a Ventuno Q
  the profile is the only setting needed.

- **The dashboard shows what the machine has.** The Vitals tiles now give
  the CPU cores, the free and total memory and the total recordings disk
  beside each figure, and a GPU or NPU has its own tile, marked idle when
  object detection does not run on it. Before, a laptop-sized screen showed
  percentages only, and a GPU or NPU nobody used did not appear at all. A
  **Details** button on Host resources lists the same hardware there.
  `GET /system/resources` carries it as `hardware`.
- **The SFace adapter is in the adapter catalogue** (`sface-recognition`),
  beside InsightFace.
- **YOLOX as a selectable Tier-0 detector (`DETECT_DETECTOR=yolox`), off by
  default.** YOLOX is Apache-2.0 for code and COCO weights. The detector
  reads the official ONNX exports, runs on cv2.dnn and on ONNX Runtime
  (OpenVINO, QNN), and takes its own confidence floor of 0.6 when
  `DETECT_CONF` is empty, because it scores differently from the default
  detector. Weights are not shipped; `detect-pipeline/README.md` has the
  download line, the settings and the measurements. `bench` takes
  `--detector yolox`, and `evalcmp` takes the `yolox` family and a per-model
  confidence floor.
- **YOLOX for the Qualcomm NPU.** The `yolox` detector reads a two-output
  head (boxes and scores apart), which is what lets an 8-bit model keep its
  accuracy, and the `ort` backend loads a model precompiled for one chip as
  it is, without compiling on first start. Such a model that cannot run on
  its accelerator now fails with a message saying so; it does not fall back
  to the CPU. `detect-pipeline/models` holds YOLOX-m and YOLOX-s builds for
  the QCS8275 (Arduino Ventuno Q), not included in the image, with two
  scripts that reproduce them. Measured there against the default detector
  at the same number of false alarms: YOLOX-m finds 72 % of labelled people
  against 64 % and as many vehicles, in the same NPU time (6.5–7.0 ms per
  crop against 7.5 ms); YOLOX-s takes 4.1–4.7 ms. An unknown
  `DETECT_DETECTOR` value now logs an error; it used to run the stub
  detector without a word.

### Changed

- **The aerial YOLOX-s, the seabed and the three pool models are
  AGPL-3.0-or-later.** The weights OpenNVR trained from Megvii's YOLOX-s
  (`aerial-yolox`, `seabed`, `pool`, `pool-underwater`, `pool-distress`,
  float and compiled)
  were described as
  Apache-2.0. They are now licensed
  like the rest of OpenNVR, AGPL-3.0-or-later, with a commercial licence
  available from contact@opennvr.org for a product that cannot ship AGPL.
  The stock YOLOX models stay Apache-2.0, and Megvii's notice still travels
  with ours. The camera's Detection model field calls the first one
  "Aerial (YOLOX-s)". The files and their checksums are unchanged.

- **A role is Administrator or Custom.** Everything (`full_access`) is no
  longer a checkbox among the permissions: the Permissions page asks first
  what kind of role it is. Administrator gives everything, including
  permissions added by later updates, and makes the role's people
  administrators; the list below is then shown all allowed and read-only,
  without the Show filter or Select all, which meant nothing for such a
  role. Custom gives only what is ticked. Saving a role newly made
  Administrator asks first and says how many people it applies to. The
  Roles list reads "Administrator (everything)" for such roles. What the
  server stores is unchanged.

- **Choosing permissions is quicker and reads the same everywhere.** On
  Access Control → Permissions each group heading has a box that ticks or
  clears the whole group, and **Select all** / **Clear all** ticks every
  permission shown, except Everything (full_access), which stays its own
  choice. "Held only" is replaced by **Show: All · Allowed · Not
  allowed**. A person's permissions dialog now lists permissions under
  the same group headings, with their readable names, the same search box
  and the same Show filter (plus "Set for this person").

- **Built-in roles can no longer be changed.** admin, operator and viewer
  are the same on every site: renaming one, changing its description or
  its permissions is refused (the API answers 403), as deleting one already
  was. The Roles page shows their permissions read-only, and every role
  has a new **Duplicate** button that makes a role of your own starting
  from the same permissions (`POST /roles/` with `copy_from`). Giving a
  built-in role cameras still works. Undoing an upgrade's change to a
  built-in role is no longer offered. **On upgrade**, once: a built-in
  role whose permissions this site had changed is copied, as "viewer
  (custom)" or under the name the site had given it, everyone holding it
  is moved to the copy, and single sign-on maps, its default role and the
  single-session policy point at the copy; then the built-in role gets its
  default permissions back. Nobody gains or loses access, and a system
  event names each copy. A built-in role that was only renamed gets its
  own name back.

- **A user's roles are one set (#1334).** The Roles field no longer marks
  a "main" role or asks which role comes first: the user holds every role
  together, as before, and the stored main role stays put while it is
  still chosen. Roles single sign-on gave are marked **SSO**. The users
  list marks **Administrator** anyone given full access by a role other
  than the built-in admin one, whose name already says so. Any role can now
  have an end date, the main one included: when it ends, another of the
  user's roles takes its place, and a user left with no role is
  deactivated. Changing which role is main never drops an end date. The
  sign-in log names every role the user holds.

- **The CPU detector is now YOLOX-tiny (Apache-2.0) by default.** A CPU
  install with `DETECT_PROFILE` empty and the stock detector settings runs
  the `auto` profile, which on a CPU is YOLOX-tiny at a confidence floor of
  0.5 in place of YOLO26n (AGPL-3.0 weights). On our labelled footage it
  found as much (65 % of people and 59 % of vehicles against 64 % and
  58 %) with as many false alarms, for about the same time per crop. The
  CPU and Intel images now carry the model file, checked against its
  checksum at build, so nothing is downloaded on the box. **An existing
  CPU install changes detector when it updates**, and the log says so; a
  `DETECT_CONF` in `.env` is not used while a profile runs. To keep
  YOLO26n set `DETECT_PROFILE=classic`; `DETECT_PROFILE=manual` keeps the
  `DETECT_*` values as written. Installs that chose a detector by hand, the
  Intel image (YOLOX-tiny is not measured through OpenVINO yet) and the
  Qualcomm image are unchanged. Where the model file is missing the
  detector keeps YOLO26n. On a CPU the Accurate and Fast profiles now run
  the same model.

- **Guard Scan Compliance in the App Catalog is now the licensed app.** It
  has a 14-day trial built in (up to 4 cameras), then needs a licence per
  server. The open-source example, OpenNVR's own Entry Screening page and
  the `/api/v1/guardscan` API are gone: the app has its own Entry Screening
  page on port 9310 (*Open app* on its card) and keeps the screenings
  itself ([docs/apps/guard-scan-compliance.md](docs/apps/guard-scan-compliance.md)).
  **Before upgrading a server that uses Entry Screening,** copy its
  screenings into the app while OpenNVR still serves them (the doc has the
  steps). OpenNVR's `guard_screenings` table is left in place.

- **A Qualcomm install now runs the `auto` detector profile, and `auto`
  goes by the number of cameras.** With `DETECT_PROFILE` empty, the Qualcomm
  image selects the licence-free YOLOX builds that come with the checkout
  in place of YOLO26n: YOLOX-m 8-bit up to 12 analysed cameras and YOLOX-s
  8-bit beyond, the lines measured on a Ventuno Q with every camera busy at
  once. The detector asks core for the camera count when it starts, chooses
  once, and never swaps the model while running; when the count later
  crosses a line the log names the model `auto` would run and a restart of
  the detector applies it. **On upgrade** a Qualcomm QCS8275 install that
  never chose a detector moves from YOLO26n at a floor of 0.4 to YOLOX-m at
  0.6, and a `DETECT_CONF` in `.env` is then ignored with a warning. Nothing
  changes where a detector was chosen by hand (`DETECT_DETECTOR` or the
  model file set), on another Qualcomm chip, or without the
  `detect-pipeline/models` folder. `DETECT_PROFILE=manual` keeps the
  hand-set `DETECT_*` values; `DETECT_PROFILE=classic` keeps YOLO26n.

- **A superuser's account is nobody else's to see or change, and is locked
  to itself.** A superuser is the site's system administrator. Anyone else
  who asks about or acts on that account (edit, deactivate, delete,
  permissions, roles, access expiry, camera access, camera groups,
  two-factor factors, API tokens) now gets 404 "User not found", the
  answer an unknown id gets, other superusers included. The account itself
  reads its own records but changes only its password and two-factor
  sign-in: its e-mail address (the recovery address), names, role,
  permissions and active state are locked, in the API and on My account.
  It must always have two-factor sign-in, even when the MFA policy is
  `optional`. The Users page offers no actions on a superuser's row. This is
  the first step towards one hidden superuser per site.
- **Nobody else sees the system administrator.** A superuser is left out of
  the user list and its count, the user pickers, camera grants, camera
  groups and the access report's people. The report's camera view keeps
  the row, unnamed, so it still shows who can see a camera. The audit log,
  the compliance access log, footage requests, update requests, app
  installs, timeline and workflow runs name it "System administrator", with
  no id, username or e-mail. Asking the audit log for its id finds nothing.
  Apps are told the same name, and its id as 0. Cameras it added show 0
  as who added them. Its roles hold nobody back: a role it holds counts as
  unassigned, so an administrator may change or delete it. A username or
  e-mail already in use is refused with the same "can't be used" answer as
  a reserved name such as `admin` or `root`. The account itself still sees
  its own row in the user list and its own audit entries as they were
  written.
- **Full access makes an administrator.** Anyone whose role gives full
  access may now use every page that was superuser-only: Sign-in &
  security, media server, recording pause, camera groups, system shutdown
  and the rest. They also administer users, roles and permissions whether
  delegated administration is on or not. Administrators manage each other,
  never themselves and never the system administrator. Mail settings stay
  the system administrator's, because its password reset link travels
  through them.
  Cameras still follow grants: full access does not add cameras, and an
  administrator groups, gives, records or purges only cameras it manages. The
  "admins" two-step policy now covers these administrators. On upgrade,
  a notice names every account that holds full access, and the
  permission-changes page lists each custom role that holds it, with undo.
- **A site has one superuser.** The account made at first-time setup is
  the only superuser, and the database refuses a second. The users page no
  longer offers a Superuser box, and single sign-on no longer makes
  superusers. On upgrade, a site with several keeps the first active one;
  the others move to the admin role and stay administrators, but now see
  only the cameras they are granted. Single sign-on values that made
  superusers now give the admin role. A notice lists who moved, without
  naming the account that stayed.

- **The YOLOX detector decodes a two-output head directly.** It used to
  rebuild one large array from the two outputs and scan all of it; it now
  reads the scores as the model lays them out and decodes boxes only for
  the cells above the confidence floor. The detections are the same.
  Measured on a Ventuno Q: 0.3 ms a crop against 2.6 ms, and with simulated
  busy cameras at 4 fps the board held full rate with 16 cameras on YOLOX-m
  and 20 on YOLOX-s, where both had started dropping frames between 12 and
  16.

- **Live View plays the substream in small tiles (#1297).** With more than
  9 cameras on screen, tiles up to 640 pixels wide play the camera's
  low-resolution substream, as camera tours already did. Before, a 4x4 or
  8x8 wall decoded every camera's main stream. A tile changes to the main
  stream while it is fullscreen, zoomed in or unmuted, and its picture stays
  up during the change. Layouts of up to 9 cameras are unchanged. The new
  **HD** button plays the main stream in every tile. With 16 cameras (720p
  main, 360p sub) the browser received 6 Mbit/s where it had received 36,
  and used about a third less CPU.

- **Tours no longer give up on a substream that is only slow to start.** A
  tile of a large page could be put on the main stream for ten minutes
  because it was still waiting for its turn to connect.

- **Attendly recognises faces with SFace, not InsightFace.** The
  `attendly` profile now starts `sface-attendly-adapter` (KAI-C name
  `sface_attendly`): YuNet and SFace from the OpenCV Zoo, which may be
  used commercially without a licence fee. The InsightFace `buffalo_l`
  models are for non-commercial research only, and Attendly is a paid
  app. **On upgrade** the new adapter starts with an empty face database
  on a new volume. The Attendly release after 1.5.0 enrols everyone again
  from the photos it kept; on 1.5.0, people have to be enrolled again by
  hand. Core moves the face-route claims of gates and departments to the
  new adapter name when it starts. The overlay raises
  `ATTENDLY_REPEAT_THRESHOLD` to 0.45 for SFace's score scale. The old
  volume `opennvr_insightface_attendly_faces` is left on disk. See
  `docs/apps/attendly.md`, "Moving from InsightFace". The Smart Doorbell
  still uses the InsightFace adapter.

### Fixed

- **Camera export lists site cameras; the import template no longer
  imports its examples.** An export skipped every camera that comes from
  the Sites app, so a system with only site cameras exported an empty
  file. Site cameras are now exported with two new columns, `source` and
  `site`, and with no address or credentials. Webcams are still left out.
  On import, a site-camera row matches the existing camera and is never
  created. The Excel template is a styled sheet with dropdowns that
  starts with one yellow example row, skipped on import, so leaving it in
  never adds a camera; more examples are on a separate sheet. The CSV
  template is the header and that example row. Files without the new
  columns import as before.

- **`start.sh` refuses a root shell in a normal user's checkout.** The
  `sudo` check looked at `SUDO_USER`, which a shell opened with `sudo su`,
  `su` or `su -` does not have, so an install from one left `.env` owned by
  root and the next `./start.sh` as the normal user failed with `.env:
  Permission denied`. The script now looks at who owns the checkout too,
  and says to leave the root shell and run as that user. A checkout owned
  by root still runs, and `OPENNVR_ALLOW_SUDO=1` still skips the check.

- **The detector did not start.** A merge left the detector's
  catalogue of models (`profiles.py`) with a syntax error, so the detect
  pipeline could not be imported. The catalogue is whole again, the
  Qualcomm `seabed` row is no longer written twice, and the doubled rows
  in the pipeline README are gone.

- **A whole frame is padded to the model's square, not stretched.** The
  YOLO and YOLOX detectors now letterbox an image that is not square, the
  way both were trained (Ultralytics pads both sides, YOLOX the bottom and
  right), and map the boxes back. Stretching squashed every object along
  the long side. The live pipeline is unchanged: its regions are square.
  It matters for tools that run whole frames (`evalcmp`, `bench`) and any
  future caller: on 12 frames of the survey-drone clip the aerial YOLOX-s
  found 87 objects instead of 80, and aerial-26n 85 instead of 83.

- **An adapter registration that could not be saved now says so (#941).**
  KAI-C keeps runtime registrations in a receipt file so they survive a
  restart. When that write failed, the only sign was a line in KAI-C's own
  log, and the adapter worked until the next restart forgot it. Each failed
  change is now an `adapter.receipt_unsaved` event in the audit log, once,
  and `GET /api/v1/adapters` shows `receipt: "unsaved"` for the adapter until
  a later write succeeds. A removal that could not be saved, which a restart
  would bring back, is in the new `receipts_unsaved` list of the same reply.
  The AI Adapters page marks such an adapter "not saved" and says what to
  check.
- **A detector model no camera uses any more is now shown.** A model a
  camera chose stays loaded until the detector restarts, by design. Nothing
  said so: on a Ventuno Q three such models kept 270 MiB of NPU memory and
  0.8 GB of the detector's own after every camera had gone back to the
  system's model. The log now says it when the last camera leaves a model,
  `/detector` lists them under `idle_models`, and the AI page shows which
  models a restart of the detector would free.
- **One-click install after an update done by hand.** The installer's
  image holds its own copy of the app list and was built once, so after a
  `git pull` and `./start.sh` the App Catalog offered a new app and the
  installer refused it as "not in the installer's curated index".
  `start.sh` now rebuilds an installer that is older than the folder it
  runs from (the image is labelled with a hash of what it was built from),
  and the refusal says what to do. The in-app updater already rebuilt it.
  On Windows run `.\start.ps1 build` after such an update.
- **Camera discovery after an update done by hand (Linux).** The LAN
  prober is the host agent's program copied out of the core image, built
  once and then kept. After a `git pull` and `./start.sh` a new core ran
  beside the prober of an old one; on a Ventuno Q a prober built three
  weeks earlier still had the lock-file fault fixed in 0.1.13 and
  restarted for ever. `start.sh` now rebuilds a prober that was built from
  a different core image than the one it starts (the image is labelled
  with that core image's id, and is now named `opennvr/lan-probe:local`).
  The in-app updater already rebuilt it. The image under the old name
  (`<folder>-lan-probe`) is no longer used and can be removed.
- **Every `./start.sh` restarted core, the detector and MediaMTX on some
  Linux machines.** Docker's builder adds a provenance record with the
  build time to every image. Where Docker keeps images in containerd (new
  installs of Docker 29) that made an unchanged build a new image, and
  Compose 2.24 then replaced the container and everything that depends on
  it: on a Ventuno Q each start replaced nine containers, with recording
  and detection stopped meanwhile. `start.sh` and the app installer now
  build without that record (`BUILDX_NO_DEFAULT_ATTESTATIONS=1`; a value
  you set yourself is kept), so an unchanged build stays the same image.
  The first start after this change still replaces those containers once.
- **A start could fail three times and leave OpenNVR half up (Docker
  Compose 2.24).** That Compose sometimes leaves a new container off one
  of its networks. `start.sh` repaired this, but only after a start that
  succeeded. When the container was core, core could not reach the
  database, the start failed with "container opennvr_core is unhealthy",
  and every further attempt failed the same way: the detector, nginx and
  the apps stayed down until the network was attached by hand (Ventuno Q,
  2026-12-21). `start.sh` now repairs the networks after each failed
  attempt and waits up to two minutes (`OPENNVR_REPAIR_WAIT`) for what it
  re-attached to be healthy before it tries again.
- **Apps built from the folder were restarted by every `./start.sh` on
  Docker Compose v5.** Each such app and its configuration step both
  built the same image tag. Compose v5 labels a built image with the
  service that built it, so the two builds gave two different images and
  the tag went to whichever finished last: the app's container was
  replaced on each start with nothing changed (Footage Search and
  Occupancy Counting on a Ventuno Q, Compose 5.8.1). The configuration
  step of each of the 17 apps now builds its own tag
  (`opennvr/<app>-config-init:local-build`). An app installed from a
  published image is unchanged: both still use that one image.
- **Removing an app with one click left a stopped container behind**
  (`opennvr_<app>_config_init`). The installer now removes it with the app.

- **A camera set to the Aerial model now runs it.** The camera's Detection
  model field offered Aerial and core stored it, but the detect pipeline
  only accepted Accurate, Fast and Classic per camera and dropped any other
  name without a word, so the camera stayed on the system's model. A test
  now ties the per-camera list to the pipeline's profiles.

- **Detection resumes after the host sleeps.** Core reused the detect
  pipeline's MediaMTX read token for 30 minutes, timed on the monotonic
  clock alone. On a host that sleeps (Docker Desktop on a laptop) that
  clock stands still while the wall clock steps forward on wake, so the
  pipeline was handed an expired token and every camera read got 401 from
  MediaMTX for up to half an hour. The token is now re-minted as soon as
  either clock leaves its window, as core's other MediaMTX tokens already
  were (#1023).

- **The owner's own row in the Users list explains itself.** It showed
  the role "admin" (not clickable), alarm sound "Yes" (no switch) and no
  actions, with nothing saying why. It now reads "Owner — full access"
  and "Always on", each with a lock and a tooltip, and its actions are a
  link to My account, where the owner changes its password and two-factor
  sign-in.
- **Search boxes are on the left on every list screen.** Users, Roles,
  Camera groups and Configuration → Streaming & Recording had theirs on
  the right, beside the add button, unlike Cameras, Search, the App
  Catalog and the other Access Control tabs. The last one also gets the
  same search box as the rest.

- **Access Control page layout.** Sign-in & security no longer gives the
  window a second scrollbar under the panel's own: two hidden headings
  for screen readers were placed against the page instead of the panel
  and stretched it. The tab contents now line up with the page title and
  the tab bar, and the line before the delete buttons in the Users list
  is left out on rows with no delete button (your own row).

- **Single sign-on works on a site reached on another port (#1339).** On
  a site published on a port other than 443 (`NGINX_HOST_HTTPS_PORT`, or a
  router forwarding 8443), signing in with the identity provider sent the
  browser back to port 443 and never finished. nginx now passes core the
  port the browser used, and core also honours `X-Forwarded-Port` from
  another reverse proxy. Nothing changes for a site on 443; one registered
  at the identity provider with a port in its redirect URI now matches.
- **Deleting a user permanently works again (#1338).** It was refused for
  anyone who had ever signed in, held a camera grant or a second role
  ("required records still reference them: user_sessions"), with no way to
  clear those from the dashboard. The account's own rows now go with it:
  sign-ins, password history, extra roles, per-user permissions, camera
  grants and camera-group access. Cameras it owns, its API tokens and its
  cloud credentials still block the delete, so nobody loses them unseen.

- **Single sign-on takes back the roles it gave (#1334).** Removing someone
  from a group at the identity provider now removes the role that group
  gave them here, at their next sign-in. Before, sign-in only ever set the
  main role: a role it gave stayed when the person's groups no longer
  mapped to any role, or after an administrator made another role the
  main one. Someone left in no mapped group gets the default role. Roles
  an administrator added by hand stay, and a provider that sends no role
  claim at all changes nothing. Each removal is in the audit log as
  `user.roles.sso_removed`. Nobody loses a role at the upgrade: an
  account's first sign-in afterwards records what the provider gives.

- **A disk full of other data is now explained, once, where an operator
  looks.** When deleting every recording would not make room (the disk is
  taken by other software's data or by event photos), core keeps only the
  last minutes of footage per camera. The dashboard's storage tile now says
  so ("only about the last 30 min of recordings are kept. Free space on the
  disk."), and its tooltip lists what takes the space: other data, event
  photos, quarantined clips, recordings. The sizes are measured by the
  purge, at most once an hour. The same state used to log three warnings
  and publish a critical `disk_pressure_purge` alert every five minutes
  while nothing could be deleted; it is now said when it begins and again
  only when a pass deletes something, with one `disk_purge_exhausted`
  event for the whole time (#1280).
- **The dashboard never showed that recordings were rotating.**
  `/system/resources` read the rotation event's stored data as a dict when
  it is JSON text, failed, and returned no rotation at all, so the storage
  tile never said "rotating" or how many hours of footage were kept. It
  now does, and reads the state as it is now, not as it was when rotation
  began.
- **Disk-pressure purge no longer deletes the segment being recorded or
  wipes the archive when it cannot make room, and no longer raises false
  "recording stalled" alarms** (#1280, #1311): files MediaMTX may still be
  writing are skipped; when the purge's target cannot be reached the last
  `min_retained_minutes` (30) per camera are kept; the watchdog holds its
  verdict only when the purge removed footage newer than its threshold.

- **Detection notices a camera whose resolution was changed while it
  runs.** The detect pipeline read a stream's size once, when the camera's
  worker started. A camera set to another resolution dropped its stream
  and came back, and the reader kept decoding to the old size until the
  service was restarted. On a Qualcomm board that also kept the old choice
  between the video hardware and software: a 1114x720 stream the hardware
  refuses stayed on software after it became 1280x720 (Ventuno Q,
  2026-12-14). After a stream drop the reader now asks for the size again,
  and a changed size ends it, so the worker is rebuilt for the new size on
  the next reconcile tick. A camera whose size comes from the camera
  listing is not asked. The question waits 3 seconds at most, so a camera
  that is switched off is retried about as often as before.

- **A camera that stays connected but stops sending video is reconnected
  (#1279).** After packet loss a camera can keep its connection open and send
  only audio. The media server never timed it out, so the camera read Online
  while nothing was recorded until someone switched it off and on. When the
  recording watchdog finds such a camera, core now reconnects it, about four
  to six minutes after its last recording with one-minute segments, then
  waits 5, 10 and 30 minutes between further attempts. Cameras that still
  close segments, are offline, are paused or are webcams are left alone. Each
  attempt is stored as a `recording_reconnect` camera event and listed with
  the system alerts.
- **A trial that still runs can be resumed after a reinstall.** Removing
  an app or plugin forgets its licence key, and the page then hid the trial
  button because the trial had been used, so it asked for a licence with
  days of the trial left. It now offers **Resume trial** with the days left
  and keeps the original end date, or says when the trial ended.
  Uninstalling a licensed app warns that its key has to be entered again.

- **Scanning for cameras follows `onvif.discover`.** The Add Camera
  dialog's Discover tab (the subnet sweep, its scan range and the host
  agent's multicast probe) answered only superusers, so an Operator, who
  holds `onvif.discover` and `cameras.manage`, saw "Not enough permissions"
  as soon as the dialog opened. `GET /api/v1/discover`, `/discover/plan` and
  `/discover/agent` now require `onvif.discover`. A user who can add
  cameras without it gets the dialog on Manual, with no Discover tab.
  Saving a new scan range to the Camera LAN still needs `network.manage`.
  The upgrade takes nothing away: its notice names every role and user
  that now reaches the scan through `onvif.discover`, each one-click
  undoable under Access Control.

- **The API reference says which routes an API token can call (#1293).**
  A token reaches only a fixed list of routes, but `/docs` named only the
  permission a person needs, so a token with every scope got 403 "This
  endpoint is not available to API tokens" on `POST /cameras/` with
  nothing to explain it. Each signed-in operation now ends with whether a
  token may call it and with which permission (`x-api-token` in
  `/openapi.json`). `docs/PLATFORM_API.md` explains token limits and how to
  script with a user sign-in instead, and the token scope `cameras.manage`
  now reads "Turn detection on or off", which is all it allows.
- **The alarm policy follows `alerts.manage`.** Ring modes, call/SMS/webhook
  alarm actions and test alarms were superuser-only, so `alerts.manage`
  ("Alarm actions and alarm settings") gave a person nothing on the Alarms
  page. These now need `alerts.manage` (superusers pass), and the Alarms
  page shows its policy controls to whoever holds it. The upgrade takes
  nothing away: its notice names every role and user that now reaches the
  alarm policy, each one-click undoable under Access Control.

- **Installing Docker no longer looks frozen on a slow connection.** The
  installer ran `apt-get update` silently, so a slow mirror left an
  unmoving screen for minutes. Every apt step now shows apt's own
  progress, says it can take a few minutes, and moves on from a server
  that does not answer within 20 seconds.
- **Customer Keys (BYOK) follows `byok.manage`.** The page showed for
  `byok.manage`, but the server never checked it: reading took
  `settings.view`, saving `settings.manage`, and the private key and the
  PEM upload a superuser. A `byok.manage` holder saw the page and could not
  use it. `byok.manage` now reads the TLS fields (the private key masked),
  sets the certificate, private key and CA bundle, and uploads PEM files.
  `settings.manage` keeps the certificate and CA bundle it could already
  set; the media server's tokens stay a superuser's. The upload's answer
  now masks the private key too. `byok.manage` gated nothing until now, so
  the upgrade takes it from every role but admin, with a one-click restore
  under Access Control.

- **A removed app or plugin no longer comes back as installed.** Removing
  one deletes its registration at once, but its container runs for a few
  more seconds, and an app that registered again in that gap stayed listed
  with nothing running. Core now refuses a new registration until the
  removal is done. A plugin whose container is not running now says so, on
  its page and in Settings → Plugins, and offers to install it again;
  before, its page asked for a licence and answered a key with `[Errno -3]
  Temporary failure in name resolution`.
- **Setting a camera's clock by address follows `camera_device.write`.**
  `POST /api/v1/camera/{ip}/time/sync` was superuser-only, while its
  twin `POST /api/v1/cameras/{id}/time/sync-manual` already took
  `camera_device.write` and the manage right on the camera. The address
  route now takes the same two. A superuser can still set the clock of a
  device that isn't registered; nobody else can.

- **Snapshots after a long gap are live, not minutes old (#796).** A camera
  polled only every few minutes queues every frame that arrived while nobody
  read it. The drain to the live edge is capped at 151 grabs per call, so a
  150 s gap on a 25 fps camera could still return a frame about 144 s old. A
  drain that spends its whole budget without reaching the live edge now
  reopens the capture, which starts live, instead of returning the frame it
  stopped on. The decision comes from what the drain saw, not from an assumed
  frame rate: a camera whose backlog the drain clears is never reconnected,
  whatever its frame rate, and one whose backlog it cannot clear no longer
  falls further behind on every poll. A capture left unread for more than
  30 s is reopened without draining first, and a session the server ended
  during the gap is reopened rather than answered from its last buffered
  frame.
- **An update now loads the release's nginx configuration.** nginx copies
  its site config in when its container starts, and an update's
  `compose up` leaves a running nginx alone, so changes to
  `nginx/opennvr.conf` took effect only after the nginx container was next
  restarted. `start.sh up` / `start.ps1 up` (which the updater runs) and
  `build` now render the config again in the running nginx and reload it.
  A config that fails `nginx -t` is not loaded: nginx keeps serving the one
  it had, and the start says so.

### Security

- **The camera listing's playback token carries playback only
  (GHSA-6jc9-622w-7g47).** The fix for GHSA-mj57-gphx-hr4j in 0.1.13 was
  incomplete: a caller holding the site key, which every app could
  present, still received the media server's admin token in the camera
  listing. The listing now mints a token with the `playback` action only,
  for every caller, and no route hands out the admin token.
- **An app's settings no longer show its secrets to other users and apps
  (GHSA-9q8r-7hv9-73x9).** `GET /api/v1/apps` and
  `GET /api/v1/apps/{id}/config` returned every app's whole configuration
  to any signed-in user and to any app key. A user who is not a superuser
  now gets the cameras they may see, with secrets masked; an app key gets
  its own configuration only. Only a superuser reads a stored secret: a
  user with `apps.manage` may set a new one but never reads it back, and
  a masked value sent back unchanged does not overwrite the stored one.
- **The live stream token no longer plays recordings
  (GHSA-8627-hp39-xgqh).** The token from `/api/v1/streams/{id}/info`
  allowed playback as well as live view, whatever the user's permissions.
  It now carries playback only for a user with `recordings.view`. The
  same routes also skipped the camera check for a camera in the bin; they
  now check it.
- **Recordings and app registry routes check the session like every other
  route (GHSA-w4fx-qf45-ppc8).** Fourteen recordings routes and the app
  registry's read routes accepted a session that the rest of the API
  refuses: that of a user who must still enrol an authenticator on a
  site that requires one. Such an account could play back and export the
  footage it was granted without enrolling. They now use the same check.
  (0.1.13 already made these routes refuse a session from before a
  password reset.)
  - An inactive account gets `400 Inactive user` on these routes, as
    everywhere else. It used to get 401.
- **The site key and the ONVIF tools stay inside the stack
  (GHSA-q3fg-r8c2-95qp).** The site key was accepted on requests that
  came in through the web port, and the ONVIF tools could be pointed at
  core's own services.
  - **On upgrade:** nginx answers 404 on `/api/v1/internal/`, and core
    treats the site key on a request that came through nginx as no key.
    Apps and platform components reach core at `http://opennvr-core:8000`
    and are not affected; a script of your own that sends the site key to
    the public address stops working. Core logs each refusal.
  - The ONVIF tools refuse loopback, unspecified and cloud-metadata
    addresses, and core's own container networks.
- **Changing your own password or e-mail needs the current password
  (GHSA-3qjp-4xjr-9fm3).** `PUT /api/v1/users/me` changed either with a
  session alone, so a stolen session could take the account over.
  - **On upgrade:** the route needs `current_password` and, for an account
    with an authenticator, `X-MFA-Code`. Single sign-on accounts cannot
    set either there, and the username can no longer be changed there (an
    administrator renames accounts). The dashboard's My account page
    already sends both, so it works unchanged.
- **New accounts start on the viewer role (GHSA-h8w5-g6vx-fhrv).** A new
  single sign-on user whom no role mapping matched got the first role in
  the table, which is admin on a stock install, and the Create user form
  started on the same role. Both now start on `viewer`; with no viewer
  role, the sign-in is refused.
  - Once, on the first start after the upgrade, a system event lists the
    active accounts that hold a full-access role and marks the ones made
    by single sign-on. Nothing is changed automatically: review that
    list.

## [0.1.13] — 2026-12-11

Access control, security fixes, and apps that pay their way. Every page and route now follows a permission: live view, playback, clip download, alarms, search, settings, apps and the rest each have their own, a user can hold several roles and per-user exceptions, and camera access can be given by a non-superuser, grouped, time-limited, or made to need a second person's approval for footage; an access report shows who can see what. Nine security advisories are fixed, among them the password-reset link, which is now built only on `PUBLIC_HOSTNAME` or the saved Site address (**on upgrade, a site with mail configured and no `PUBLIC_HOSTNAME` sends no reset mail until an administrator saves the Site address**). Workflows start on more than app alerts, can be tried on recent events, and gain Telegram, Home Assistant and the remaining actions. Paid apps have licences and 14-day trials and update without an OpenNVR release. Drones and ROVs report position over MAVLink, with tracks, geotagged detections and mission reports; a ROS 2 bridge joins them. The detector passes each frame on at once, Qualcomm boards can decode video in hardware (opt-in), playback shows detection boxes, and the NVR has its own Prometheus metrics. Adapter pins at `0.1.13` (adds the `sface` face adapter, which may be used commercially). App SDK 0.17.0 (`sdk-v0.17.0`).

### Added

- **App SDK 0.17.0: an app's own key reaches further, and the user context carries permissions.**
  - `client.track_frame(camera, track)` (sync and async) returns the
    detector's picture of one tracked object as JPEG, or the camera's
    newest decoded frame when no track is named.
  - The clients take the app's own key for KAI-C inference when the
    site's KAI-C accepts it (`credentials.kaic_key`), so an app no longer
    needs the shared internal key to run a model.
  - A catalog app registers with its own bootstrap token
    (`credentials.bootstrap_token`).
  - The user context an app receives is versioned and carries the
    signed-in user's permissions: `UserContext.has_permission(name)`.
  - `VehiclePose` is the typed payload of `vehicle.pose.v1`.
  - `opennvr-app validate` checks edge apps.
- **Watching recordings no longer means downloading them.** Downloading a
  clip now needs its own permission, **Download recording clips**
  (`recordings.export`), as well as playback (`recordings.view`). A role
  can let people review footage without taking copies away; the Export and
  Download buttons are hidden from them. On upgrade every role that plays
  back recordings, and every user allowed playback by an override, gets it,
  so nobody loses downloads until an administrator takes it off a role. On a
  fresh install the viewer role only watches. API tokens keep the
  `recordings.view` scope for exports; the token's owner must hold
  `recordings.export`.
- **Tours without camera rights.** Creating and editing Live View tours
  now has its own permission, **Create and edit Live View tours**
  (`tours.manage`), instead of needing `cameras.manage`. A view-only role
  given it can build display-wall tours without being able to change
  cameras. A tour may now hold any camera its editor can see (it used to
  need cameras they could manage); everyone running it still sees only
  their own cameras. On upgrade every role with `cameras.manage` gets
  `tours.manage`, so whoever edited tours keeps doing so.

- **Camera groups are just sets of cameras.** A built-in **All cameras**
  group holds every camera, including ones added later, and cannot be
  changed or deleted; it replaces the role "Every camera" ticks (the
  upgrade gives each role the same levels on All cameras, so nobody gains
  or loses a camera). The Camera groups page only makes and edits groups,
  picking cameras from their stills with a search. On the Cameras page,
  filter by group, or select cameras and add them to a group (or make a
  new one). On the Roles page a role is given any number of groups and
  single cameras (new: a role can hold one camera); on the Users page a
  person is given groups beside their own camera grants, and sees what
  their roles give them.

- **One sign-in per person, if you want it.** Off by default. A
  superuser can turn it on under Settings → Authentication → One sign-in
  per person, for everyone or only for chosen roles. Two modes:
  *newest sign-in wins* (signing in ends the person's other sessions;
  the old screen returns to the login page with a note saying why), or
  *ask first* (the second sign-in stops and shows the other session:
  device, IP address, when it started and was last active, with a
  "Sign out the other session and continue" button). A session idle for
  more than 10 minutes, or signed out, does not count. API tokens are
  not sessions and are not affected.

- **Two-person approval for footage (RBAC P6-5).** Off by default. A
  superuser can make exporting a clip, deleting recordings, or both, need
  a second person (Governance → Footage approvals). The export or delete
  is then sent for approval instead of happening. Someone else holding
  the new `recordings.approve` permission, who can see that camera,
  approves it, and the person who asked does it once within 30 minutes.
  Unanswered requests expire after 24 hours; every step is audited. The
  new permission goes to nobody but administrators on upgrade.
- **Time-limited access (RBAC P6-4).** Users → End dates: give a
  person's permission overrides, extra roles, camera grants and camera
  groups an end date (a contractor for one week). The server removes each
  item within half a minute of its date and records it in the audit log.
  Ending access sooner needs only the right to change it; keeping it
  longer needs the right to give it (a deny override that ends gives the
  permission back, so it counts as giving). Nothing has an end date after
  upgrade.
- **Camera groups (RBAC P6-1).** Access Control → Camera groups: named
  sets of cameras ("Floor 2", "Entrances"). Give a group to a role or to a
  person with See, Manage and Hear, and they reach every camera in it,
  including cameras added to the group later; what they may do there still
  comes from their permissions. Superusers change groups, and every change
  is audited. The access report names the group behind each right. A new
  feature: nothing changes on upgrade.
- **Access report (RBAC P6-2).** Access Control → Access report answers
  the two questions an auditor asks: who can see, watch live, play back,
  hear or manage a camera, and what a person can do. Each right names what
  gave it: superuser, a role (by name), *Everything*, a per-person override,
  ownership or a camera grant, read from the same rules the server
  enforces. It needs `audit.view`, is linked from the audit log, exports CSV
  (each export is audited) and prints to PDF.
- **Signing out ends the session on the server (RBAC P5).** Signing out
  used to only forget the tokens in the browser; a copied refresh token
  kept working for 30 days. Each sign-in is now a session that its tokens
  and refreshes share, and signing out ends it on the server: its access
  and refresh tokens are refused and its live event connections close.
  Settings → My account has *Sign out everywhere*, which ends every session
  of the account (API tokens keep working). A signed-in person's event
  connection is also re-checked every 30 seconds, as an API token's is: a
  password or two-factor reset, a deactivation, or a change to the cameras
  or alarms they may see closes it, and the dashboard reconnects with what
  the account may see now. Routes that read the sign-in token themselves
  (apps, recordings) now apply the same checks as every other route.
- **My account page, grouped permissions and single sign-on markers (RBAC
  P4b).** Settings → My account lets anyone change their own name, e-mail
  address and password; a new e-mail address or password is confirmed with
  the current password and, once the account has an authenticator, a code.
  Single sign-on accounts change those at their identity provider, and
  usernames stay an administrator's change. Settings → Permissions now lists
  permissions by area with plain names, marks *Everything* and the
  permissions that change things, and shows that the admin role always keeps
  *Everything*. The users list marks a role that single sign-on can replace
  at each sign-in; `GET /users` answers carry `sso_linked` per user and
  `sso_role_map` for the site.
- **Put a test site on any branch or commit.** `./start.sh update --ref
  <branch|commit> --unsigned` (`.\start.ps1` on Windows) switches a site
  to a build that has no signed release manifest, with the updater's
  backup and automatic go-back. It pulls CI's `sha-<7>` images for that
  commit and refuses unless each one's revision label is that commit. It
  then checks that core reports the commit and that the database is at
  that build's migration head. It runs only with `--unsigned`, only by
  hand (never from the app or the update runner), and takes no release
  options. `--dry-run` stops after the images are checked. `update
  --restore <backup>` now also moves the folder back for a backup that
  `--ref` took. Release updates refuse such a site until it is restored.

- **Mission reports for drones and ROVs.** `GET /api/v1/vehicles/{camera_id}/report`
  is the vehicle's last flight (or dive), found from arm to disarm within
  the last 24 hours, or any window given: its numbers (time, distance,
  highest, deepest), its track, and what its camera found where.
  `?format=html` is one self-contained page: the track drawn as inline SVG
  with each finding numbered where it was seen (depth over time for an ROV
  with no position fix), and the findings' pictures embedded for users who
  may see recordings. No map tiles and no scripts, so it opens offline and
  can be saved or mailed.

- **Vehicle tracks and geotagged detections.** Core consumes
  `vehicle.pose.v1` into a vehicle camera's track (`vehicle_poses`,
  30-day retention). `GET /api/v1/vehicles` lists the vehicle cameras with
  their last pose; `/vehicles/{camera_id}/track` returns the poses over a
  window and what they add up to (distance, time, highest, deepest);
  `/vehicles/{camera_id}/findings` returns that camera's detections, each
  placed by the nearest pose within 3 s (`where: null` when none is that
  close). Tested end to end on ArduPilot SITL: a flight of about 100 m at
  20 m read back as 101.5 m, highest 20 m.

- **Drone and ROV positions over MAVLink** (`examples/mavlink-bridge/`)
  and the **`vehicle.pose.v1`** contract. The bridge listens to PX4,
  ArduPilot and ArduSub vehicles (UDP, TCP or a telemetry radio) and
  publishes each one's position, depth, heading, speed, fix, mode, armed
  state and battery on its camera's subject, at a set rate and at once on
  arm, disarm or a mode change. Read-only: it asks for telemetry rates
  and never commands a vehicle. `VehiclePose` in the SDK. Tested on real
  MAVLink messages and end to end on ArduPilot SITL.

- **Several roles per user (#1154).** A user keeps their role and can
  also hold extra roles, and they get every permission of all their roles
  added together. Set them under Settings → Users → *Edit* → **Extra
  roles**; the users list marks such users with "+N role(s)". Permissions
  set for one user alone still win over every role. A role that anyone
  holds, as their main or extra role, cannot be deleted. Single sign-on
  role mapping still sets only the main role. Migration `e2a4c6b8d0f1`
  adds the table `user_extra_roles`; nothing changes until an
  administrator adds a role.
- **Giving camera access without being a superuser (#1154).** A new
  permission, *Assign camera access to users* (`cameras.assign`), lets its
  holders give and change access on the cameras they manage. Before, only a
  camera's owner or a superuser could. No one gets it on upgrade except
  roles with full access. Nobody can give more than they have on a camera
  (no hearing on a camera they cannot hear), and only a superuser can change
  their own access. Settings → Users → **Cameras…** on a user lists their
  access to each camera, with ticks for view, manage and hear, and shows
  what they can actually do once their role is counted. The Cameras page's
  *Assign permissions* now finds users for camera owners too.
- **Per-user permissions over the role (#1154).** An administrator can
  allow or deny any single permission for one user, without making a new
  role for them: Settings → Users → **Permissions…** on a user. Each
  permission shows whether the user has it and why (their role, allowed or
  denied for them, or superuser). Each one can follow the role, be allowed
  or be denied. A deny wins even over a role with full access, and reaches
  the user's API tokens at once. Full access itself is only given through a
  role. Superusers hold everything and take no per-user settings. Every
  change is audited (`user.permission_override.set` / `.clear`, with before
  and after). Users with settings of their own carry a badge in the users
  list. API: `GET /api/v1/users/{id}/permissions` and
  `PUT /api/v1/users/{id}/permission-overrides` (superuser only). Existing
  sites change nothing until an administrator sets one.

- **Camera audio control.** An administrator can mute a camera's audio in
  OpenNVR's players, and choose per camera which users may hear it.
  - Cameras → Actions: *Mute audio in OpenNVR* / *Unmute audio in OpenNVR*
    for the selected cameras. Shown to administrators only; the API refuses
    anyone else (403). A muted camera shows an *Audio muted* badge in the
    camera list. Recordings and exports keep the sound: to stop recording
    it, turn the microphone off on the camera.
  - Who may hear works in two layers, like managing a camera: the new
    permission *Hear camera audio* (`live.audio`) says whether a user may
    hear camera audio at all, and *Can hear audio* on a camera grant says on
    which cameras (Cameras → Actions → Assign permissions; `can_hear` on
    `POST /api/v1/cameras/{id}/permissions`; on for a new grant when left out,
    unchanged on an existing one). A user hears a
    camera only when both allow it. A camera's owner and administrators pass
    the per-camera check on every camera they can see.
  - Players (live view, dashboard wall, tour, playback, sync playback, alert
    and screening clips) stay muted, with no sound controls, for a camera whose
    audio is off or that the user may not hear. Only the sound changes:
    video, recording, playback, export and detection work as before.
  - New endpoint `GET /api/v1/streams/audio-access` lists the cameras the
    signed-in user may hear.
  - Nobody loses audio on upgrade: every role that can watch live
    (`live.view`) is given `live.audio`, and every camera and existing grant
    keeps its sound.
  - **Known limitation:** the restriction is applied in the dashboard players.
    The stream, recording and export URLs still carry the audio track, so a
    user who opens a stream URL in another player can still hear it.
    Removing audio on the server is a possible follow-up.
  - Migration `c4e6a8b0d2f5` adds the nullable columns `cameras.audio_enabled`
    and `camera_permissions.can_hear` (NULL means on / yes).

- **Alarm sound per user, as a permission (#1148, #1154).** Whether an
  account hears alarm sounds is now the permission *Hear alarm sounds*
  (`alerts.sound`). On upgrade every role that can see alarms
  (`alerts.view`) gets it, so nobody loses the sound.
  - To silence one person, turn *Alarm sound* off for them under
    Access Control → Users, or deny the permission under **Permissions…**:
    both write the same per-user deny. To silence a whole role, take the
    permission off the role.
  - A silenced account hears no alarm sound on any page, in any browser: no
    ping, beep or siren wail, and no Alarms page test sound. The bell,
    badges, alert list and popups still show, and the speaker button beside
    the bell says the sound is off for the account.
  - `alarm_sound_enabled` on `GET /auth/me`, `GET /users/me` and
    `GET /users/` reports whether the account holds the permission, and
    setting it with `PUT /users/{id}` (superusers only) writes or clears the
    per-user override. `PUT /users/me` still answers 403 to anyone else who
    sends it.
  - A superuser holds every permission and cannot be silenced (400); each
    browser can still be muted from the alert bell.
  - Sites that ran the per-user column from #1148 (migration
    `b7d1f3a5c9e2`, `users.alarm_sound_enabled`) keep every silenced
    account silent: the upgrade turns each into a deny on `alerts.sound`.
    Silenced superusers hear alarms again, and the upgrade logs how many.
    The column is no longer read and goes in a later release.
  - Apps receive it as `alarm_sound` in the `X-OpenNVR-User` context, so an
    app with its own alarm UI can stay silent for that user too.
  - The per-browser *sound off* button beside the bell is unchanged: it still
    mutes one browser for a while, for anyone.

- **Hardware video decoding on Qualcomm boards (opt-in).** On an Arduino
  Ventuno Q, `DETECT_HWACCEL=qualcomm` decodes video on the board's own
  decoder. One camera's detect feed from an H.265 1080p stream costs 8 % of
  a core where software costs 68 %; H.264 1080p costs 12 % against 82 %.
  - The decoder cannot be driven by ffmpeg or by stock GStreamer, so the
    `-qualcomm` detector image now carries the needed part of Qualcomm's
    GStreamer build (18 MB) and uses it for these streams only.
  - It is limited on purpose. At most eight streams use the hardware at
    once (`DETECT_HWACCEL_MAX_SESSIONS`), and only streams of 1280x720 or
    more (`DETECT_HWACCEL_MIN_PIXELS`). Every other stream decodes in
    software as before. In a test, 4, 8 and 12 hardware decodes at once ran
    cleanly and the board reset itself as 16 started; the cause is not
    known yet.
  - A stream the hardware cannot decode moves to software by itself.
  - Cameras keep detecting on their sub stream. The hardware takes the main
    streams that are left: a camera with no sub stream, and evidence.
  - `./start.sh` adds the new `docker-compose.accel-qualcomm-decode.yml`
    when `.env` says `DETECT_HWACCEL=qualcomm` and the board has
    `/dev/video32` and `/dev/video33`.
  - Other boards are unaffected: Intel, NVIDIA, Jetson, Rockchip and
    Raspberry Pi keep their existing settings.

- **Prometheus metrics for the NVR itself.** `GET /api/v1/system/metrics`,
  with the site key like search's metrics, reports what the dashboard, the
  camera list and the bell show, for Prometheus to keep and alert on (#669):
  - host CPU and memory, and the size, use and free space of the volume
    recordings are written to;
  - core's version and uptime, and whether core can read MediaMTX's path list;
  - cameras registered, and per camera: online, the recording state the
    camera list shows, when the newest segment started, and the footage of
    the last 24 hours in bytes and seconds;
  - unacknowledged alerts by severity.
  - Per-camera series carry `camera="cam<id>"`, like the Tier-0 pipeline's.
    A camera whose state is unknown (switched off, or core just restarted)
    has no online sample rather than a 0.
  - The scrape job and example alerts are in `docs/OBSERVABILITY.md`.

- **Detection boxes in playback.** Recordings now play back with the boxes the
  live view drew: the detector's objects and the boxes of apps allowed to draw,
  over the frame they were detected on, as you play, pause or seek.
  - Switch them on or off with the boxes button on the Playback toolbar (on by default).
  - Layers switched off on Live View stay off in playback.
  - Boxes are kept from this release on, so older footage has none.
  - They are stored next to the recordings (`.tracks/`, gzip). A camera with
    people in view around the clock uses about 15 MB a day; quiet hours cost
    nothing. They are deleted with the footage they belong to.
  - Whether they are kept is a switch under Settings → Recording, *Keep Detection
    Boxes for Playback* (on by default). A camera can opt out in its detection
    settings (*Detection boxes in playback → Never keep for this camera*), for
    privacy or to save disk. Both apply within seconds, without restarting
    detection. Boxes already kept stay until their footage is deleted.
  - `DETECTION_TRACKS_HISTORY_ENABLED=false` in `.env` turns it off for the
    whole server, whatever those settings say.
  - Tier-0 frames now also carry `capture_wall_ts`, when the frame was
    decoded. Boxes are placed by that time, not by when the detector
    finished.

- **App SDK 0.16.0: an app receives only its selected cameras' detections.**
  A `Detector` was sent every camera's Tier-0 frames and dropped the ones
  not selected for it after decoding them. It now subscribes one selected
  camera at a time, and follows a change of selection within about a
  second, without a restart.
  - With one camera selected on a 16-camera site, an app receives 75
    messages in 15 s where it received 1,200. It handles the same frames
    as before, each once.
  - One camera's frames arrive in order. Between two cameras the order
    is the arrival order while the app keeps up; when frames are
    waiting, one camera's can come ahead of another's earlier ones. An
    app that compares frames across cameras should order by `wall_ts`.
  - `--once` on an app connected to core ends on the first frame of a
    selected camera, not on any camera's.
  - With nothing selected, or the app switched off, it subscribes to no
    detections at all.
  - `/health`'s `events_seen` and `last_event_age_s` now count the
    selected cameras' frames, not every camera's.
  - Unchanged, on every camera as before: a standalone run, an app with
    no camera selection, an app that replaces `camera_picked` or reads
    events itself, any `subject_pattern` other than
    `opennvr.inference.tier0.>`, and domain events.
  - `per_camera_subscriptions: false` in an app's config turns it off.
  - This reduces traffic. It is not access control: the apps bus still
    allows an app to subscribe to any camera.

- **App SDK 0.15.0: detections and domain events in one app.** An
  application with two inputs (tracks, and another app's results such as a
  plate read) had to open its own bus connection for the second one, and
  then missed fixes made in the SDK's loop. Now:
  - A `Detector` names the events it also consumes
    (`event_subscriptions = ["plate.recognized.v1"]`) and gets them in
    `on_domain_event(event)`, on the same connection and in arrival order
    with its detections. On the facade: `@app.on_domain_event(...)`, which
    also adds the event's scope to the manifest.
  - `handlers_in_thread: true` in an app's config runs its handlers in one
    worker thread of its own, in order, so one that blocks does not stall the bus.
  - `start_in_thread()` / `stop_in_thread()` run the bus side beside a web
    server that owns the main thread.
  - `bus_status()` says whether the app is on the bus, what it subscribed
    to, how many messages and the last error. `GET /health` carries it as
    `bus`.
  - `stop()` now ends the loop on a quiet bus. It used to be noticed only
    when the next message arrived.

- **App SDK 0.15.0: `is_tier0_frame` and `is_tier0_event`.** One test for
  "is this Tier-0 record a detection frame", used by `Detector`, the cookbook
  and the camera agent. See *Fixed* below for what it corrects.
  - A stock `Detector` that subscribes to all of Tier-0
    (`opennvr.inference.tier0.>`) is no longer sent the gate records on it.
    They were decoded and dropped: about half of each app's Tier-0 messages.
    It subscribes to `opennvr.inference.tier0.*.completed` and
    `opennvr.inference.tier0.*.*.>` instead, so camera ids with a dot in
    them keep working. No config or manifest changes.
    - Only that exact subject is narrowed; any other is left as configured.
    - An app that replaces `handle_event`, `_handle_raw` or
      `_note_skipped_tier0` keeps the wide subject, gate records included.
    - A record kind a later pipeline adds on `<camera>.<kind>` will need
      the SDK's subjects updated.

- **Trials for licensed apps.** A licensed app's card under Applications now offers the same trial controls as the Sites page:
  - *Start a N-day trial*, with the app's own terms;
  - the days left while a trial runs;
  - *Request an extended trial*, linking to the page named in the app's catalog entry (`trial_request_url`), with this server's ID.

  An app that is running when an upgrade makes it licensed starts its trial by itself (once, audited `app.license.trial_auto`), instead of stopping on the upgrade. Attendly's catalog entry is marked paid, with a built-in trial.
- **App SDK 0.14.0: licences and trials for paid apps.** The new
  `[licensing]` extra (`opennvr_app_sdk.licensing`) is a ready-made licence
  check any publisher can use with its own keys:
  - Ed25519-signed licences, checked offline, made out to one server or to any;
  - a built-in trial from the manifest's new `trial` field, which a
    reinstall, a clock set back or an edited record can't stretch;
  - optional trial-only keys bounded by caps;
  - a `Gate` that stops an app's work at its licence's end time;
  - the `opennvr-licence` tool (`keygen`, `sign`, `show`) to make keys and sign licences.

  `verify_license` can now take `previous` and `server_id` as keyword
  arguments; overrides written before keep working. The selling guide and
  `cookbook/10_selling_an_app.py` show the whole flow.
- **App category `fashion`.** `opennvr-app validate` knows `fashion` as a
  catalog category (virtual trial rooms, styling and similar apparel
  apps), so a manifest that uses it no longer gets the "not one the
  catalog groups by" warning.
- **Answer Ask a person from Telegram.** A Telegram integration with
  *Ask a person here* on gets each live question with a button per reply.
  A tap counts only from that chat and from an account linked to an
  OpenNVR user who may answer (active, `workflows.approve`, can see the
  camera); the run carries on as that person, audited `via: telegram`,
  and the message says who answered. The bot polls Telegram for taps, so
  the box needs no open port.

- **Release notices and an install count, both asked for.** The installer
  offers one short mail per release (type an address, or `no`; Enter
  subscribes nobody) and asks, with no default, whether the installation
  may be counted. A counted installation sends a random ID, the version
  and the platform once a day with the update check
  (`server/updater/ping.py`); `INSTALL_COUNT=off` in `.env` stops it and
  deletes the ID. A scripted or offline install is asked nothing and sends
  nothing. `docs/WHAT_OPENNVR_SENDS.md` lists exactly what leaves the
  machine.
- **The admin's email address as the login.** On a fresh install the
  installer asks for an email address and makes it the first admin's login
  name (type `admin` for the plain login). It stays on the machine.
  Existing installations and scripted installs keep the two questions, and
  the admin, they had.

- **Telegram integration.** A Telegram type in Settings > Integrations
  (a bot token, sealed like the other secrets, and a chat id): alerts go
  to the chat, and a workflow's `webhook: { to: ... }` can send to it as
  text. Test checks the bot can post to the chat (`getMe`, `getChat`)
  without sending anything. The alert-notifier app's Telegram channel
  (pictures, severity routing) is unchanged; use one or the other for
  alerts, or a chat gets them twice.

- Live View now switches to an enabled layout when its saved default is
  disabled, and the settings page updates the default when disabling it.

- **ROS 2 bridge, phase 1** (`examples/ros2-bridge/`, discussion #985).
  Publishes the contracted events (detections, plates, visits, occupancy)
  and the alerts on ROS 2 topics, `/opennvr/<site>/<camera>/<schema>` and
  `/opennvr/<site>/alerts`, as JSON on `std_msgs/String`, with QoS per
  topic (detections best effort, the rest reliable) and a `stamp` that
  says which time it is. Read-only: nothing comes back from ROS 2. The
  image is built on `ros:jazzy-ros-base`; the tests need no ROS.
- **The `home_assistant` workflow action.** A workflow can call a Home
  Assistant service (`service: lock.unlock`, `data: { entity_id: ... }`)
  through a new **Home Assistant** integration type in Settings >
  Integrations: its URL and a long-lived token, sealed like the other
  secrets, with a Test that checks both. Like `site_mode`, it moves
  things, so it may only follow a person's reply or a plain rule.

- **Ways to reach other OpenNVR users.** `start.sh` / `start.ps1 up` and
  `build` end with the Discord, Discussions and bug-report links; the
  Support page has a Community & help card; the dashboard shows a one-line
  community strip until it is dismissed (per browser). All plain links:
  nothing is fetched and no deployment contacts the internet on its own.
  The repository gains a code of conduct, bug and feature issue forms, a
  Discord link in the issue chooser, and a pull-request template.
- **Workflows guide.** `docs/WORKFLOWS.md`: setting up the model, the
  workflow file (triggers, conditions, steps, actions, limits), the safety
  rule, Test and On, Ask a person, trying on recent events, reading a run,
  what is not there yet, and the API, with a curl walk-through.

- **The last workflow actions.** `save_clip` protects a camera's
  recordings around the moment the run began from retention (`before` /
  `after`, 30 s each by default; again once the rest is recorded),
  `ptz_preset` points a camera at a preset by name, and `webhook` posts to
  an enabled webhook, Slack or Teams integration by name, the
  admin-approved destinations, checked when the workflow is saved. A
  camera can be written `{camera}`, the one that triggered the run.
- **Workflows start on more than app alerts.** `when: event` (a
  contracted event such as `plate.recognized.v1`, by its schema and
  cameras; its payload's values fill placeholders like `{plate_text}`),
  `when: camera_offline` (a camera down for `for`, once per outage),
  `when: schedule` (`at` local time, optional `days`, once per slot even
  across a restart) and `when: button` (`POST
  /api/v1/workflows/{id}/run`, `workflows.manage`). Each passes the same
  `if:` guards and limits as an alert. Events no workflow listens for are
  dropped before the database.

- **Try a workflow on recent events.** `POST /api/v1/workflows/{id}/try`
  replays up to 20 of the last days' inbox alerts the workflow's trigger
  matches (or an unsaved draft's) through its steps as a Test run would go:
  AI steps for real, actions "would have", Ask a person its default. It
  returns at once; `GET /api/v1/workflows/tries/{try_id}` gives progress
  and each event's steps with the AI trace. A trial is not a run: it never
  shows among the workflow's runs or counts against its limits (RFC #620,
  "try on recent events"; #773).
- **An app can read the frame a plate was read from.** A visit's evidence
  photo is the best view of the track. When two vehicles follow each other
  closely the tracker can carry one track across both, and that photo is
  then a different car from the one whose plate is on the row. An app that
  shows a picture beside a plate had nothing else to show: a gate desk put
  plate K884RS beside a car plainly marked N-894-JV. Core has stored the
  right picture since the Vehicles page needed it, and served it to
  signed-in users only. Two reads now exist for an app, scoped to the
  cameras selected for it like its other photos:
  `GET /internal/camera-agent/events/{id}/plate-frame` (the frame the plate
  was read from) and `.../plate-evidence` (the plate cut out of it). The
  events listing carries `has_plate_frame` and `has_plate_evidence`. In the
  App SDK: `nvr.timeline.plate_frame(event_id)` and `plate_crop(event_id)`,
  sync and async, `None` when the visit has none. The SDK version is not
  bumped here; apps get the calls with its next release.

- **Attendly updates itself, without an OpenNVR release.** An app whose
  catalog entry says `updates: registry` is released by its own
  repository: each `X.Y.Z` tag that repository's release workflow signs
  reaches every site through the update runner, with no change here.
  Every few hours a site looks for newer releases it can run, checks
  each one's signature with cosign against the one workflow its entry
  names (a build of the app's main branch never matches), and, when the
  update policy allows, installs one app at a time: the new image pulled
  while the old one still runs, the app stopped and its data backed up,
  the release pinned by digest in `.env`, and everything put back if it
  does not come up healthy. Apps follow the site's update mode (their own
  with `APPS_MODE` / `APP_<ID>_MODE`) and spread over 12 hours instead of
  72. `./start.sh update --apps --app <id>` installs one now. Attendly is
  the first app released this way; release manifests no longer pin it.

### Changed

- **Settings follow permissions (RBAC P3, settings area).** WebRTC, media
  source and uplink settings were for superusers only. Roles with *See
  settings* (`settings.view`, which Operator has) now read them, and roles
  with *Change settings* (`settings.manage`) change them. The media
  server's credentials and the TLS private key stay superuser-only: masked
  for everyone else, refused if changed, and the certificate upload stays
  superuser-only. The Live View window layout, one for the whole site, now
  needs `settings.manage` to change; any signed-in user could change it
  before. On upgrade nothing is granted or taken: an Incidents notice names
  the roles and users this reaches, and each can be undone under Settings →
  Permissions.
- **Network pages follow permissions (RBAC P3, network area).** The camera
  LAN, firewall rules and the device firewall were for superusers only, and
  any signed-in user could read the intrusion-detection logs. Roles with
  *See network* (`network.view`) now see all four, and roles with *Manage
  network* (`network.manage`) change the camera LAN, isolate cameras, edit
  firewall rules and approve or block devices. The Alerts page shows its
  intrusion-detection tab only to `network.view`. On upgrade
  `network.view` stays where it was, and an Incidents notice names who
  holds it; `network.manage`, which gated nothing before, is taken from
  every role but the administrator's. Each change can be undone under
  Settings → Permissions.
- **Audit log and compliance reports follow permissions (RBAC P3, audit
  area).** The audit log and the camera access log on Compliance &
  Reports were for superusers only; the other compliance reports were open
  to any signed-in user through the API. Roles with *See the audit log*
  (`audit.view`) now read the audit log and the access log, and roles with
  *See compliance reports* (`compliance.view`) read the reports and export
  the CSV, which now covers only the cameras they can see. Compliance &
  Reports shows the access log only to `audit.view`. On upgrade nothing is
  granted or taken: an Incidents notice names who holds each, and each can
  be undone under Settings → Permissions.
- **Recording settings follow permissions (RBAC P3, recordings area).** The
  recording schedule, storage and retention, and orphaned footage, were for
  superusers only. Roles with *Recording schedule, storage and retention*
  (`recordings.manage`) now read and change them, and list, rescan and
  attach orphaned footage. Deleting orphaned footage and the switch that
  allows pausing recording stay superuser-only. On upgrade
  `recordings.manage`, which gated nothing before, is taken from every role
  but the administrator's; each can be restored under Settings →
  Permissions.
- **AI pages follow permissions (RBAC P3, AI area).** AI engine and model
  lists, health, metrics, tasks and inference were open to any signed-in
  user through the API; they now need *See AI engines and models*
  (`ai.view`), which the AI pages already needed in the dashboard. The AI
  capabilities the App Catalog shows need `ai.view` or `apps.view`.
  Turning the tier-0 detection gate on or off was for superusers only and
  now needs *Configure AI engines and models* (`ai.manage`). On upgrade
  nothing is granted or taken: an Incidents notice names who holds
  `ai.manage`, and each can be undone under Settings → Permissions.
- **Apps follow permissions (RBAC P3, apps area).** App pages, the App
  Catalog index, the camera picker and the apps bus were open to any
  signed-in user through the API; they now need *Browse the App Catalog*
  (`apps.view`), which the dashboard already needed. App actions now need
  *Trigger app actions* (`apps.actions`); an action aimed at a camera still
  needs the right to manage that camera. Enabling and disabling an app,
  its licence, network access, overlay and site-wide settings were for
  superusers only and now need the new *Enable, disable and configure
  apps* (`apps.manage`); app keys stay superuser-only. On upgrade every
  role that manages cameras (Operator by default) gets `apps.actions`, so
  people who could act on their cameras' apps still can; others lose app
  actions with no camera, which were open to everyone. Only administrators
  get `apps.manage`. Each grant can be undone under Settings → Permissions.
- **Cloud settings follow permissions (RBAC P3, cloud area).** Cloud
  streaming and recording settings, stream targets and cloud uploads were
  for superusers only. Roles with *See cloud settings* (`cloud.view`) now
  read them, and roles with *Configure cloud settings* (`cloud.manage`)
  change them. Cloud AI providers and cloud inference, open to any
  signed-in user through the API, now need `cloud.manage`; owners can
  still delete their own provider credentials and models. Cloud
  credentials (storage keys, the streaming token) are shown only to
  superusers, and the audit log no longer records them. On upgrade an
  Incidents notice names who holds `cloud.view`, and `cloud.manage`, which
  gated nothing before, is taken from every role but the administrator's.
  Each change can be undone under Settings → Permissions.
- **Integrations follow permissions (RBAC P3, integrations area).**
  Integrations (MQTT, webhooks and the rest) were for superusers only.
  Roles with *See integrations* (`integrations.view`) now list them, with
  secrets masked as before, and roles with *Configure integrations*
  (`integrations.manage`) add, change, test and remove them. An MQTT
  integration runs commands with the rights of the API token it names, so
  anyone but a superuser may name only their own token, and may not change
  an integration that acts as another user's. On upgrade an Incidents
  notice names who holds `integrations.view`, and `integrations.manage`,
  which gated nothing before, is taken from every role but the
  administrator's. Each change can be undone under Settings → Permissions.
- **Firmware follows permissions (RBAC P3, firmware area).** The host
  system's details, pending OS updates and the auto-update policy were for
  superusers only. Roles with *See firmware and update status*
  (`firmware.view`) now see them and can check for updates, which changes
  nothing; roles with *Apply firmware updates* (`firmware.manage`) apply
  OS updates and set the auto-update policy. On upgrade an Incidents notice
  names who holds `firmware.view`, and `firmware.manage`, which gated
  nothing before, is taken from every role but the administrator's. Each
  change can be undone under Settings → Permissions.
- **Search has its own permission (RBAC P3, search area).** Search, people
  and journeys were open to any signed-in user (within the cameras they
  can see). They now need the new *Search visits, people and journeys*
  (`search.view`), which the upgrade gives to every role that can see
  cameras, so nobody loses search; a role without it no longer searches
  through the API. Home Assistant tokens keep the scopes they have. The
  Search page also needs `search.view`.
- **Seeing cameras needs *See cameras* (RBAC P3).** Listing cameras and
  reading their details, configuration, zones, masks, detection settings
  and device settings took no permission (each person still saw only the
  cameras granted to them); they now need `cameras.view`. On upgrade every
  role that can watch live, play back recordings, see alarms or manage
  cameras gets
  `cameras.view`, so nobody who uses cameras loses them; each grant can be
  undone under Settings → Permissions. API tokens keep the scopes they
  have.
- **The detector passes each frame on at once, and repeats none (#1168).**
  The stage that thins a camera to `DETECT_FPS` was ffmpeg's `fps` filter,
  which holds every frame until the next one arrives. Frames are stamped
  on arrival and apps read the recording at that stamp, so each looked-up
  picture came from after the moment detected: 0.12 s at 2 fps on a 15 fps
  camera, and a whole GOP for the keyframe that wakes an idle camera.
  - A frame is now due every `1/fps` of stream time and the first one at
    or just before each due time passes immediately. The rate is the same.
  - A camera slower than `DETECT_FPS` is no longer padded with copies.
    "Keeping up" on AI Adapters and in the acceptance suite is therefore
    taken against the frames the camera delivered (new
    `tier0_arrival_fps{camera}`) when that is fewer than the target, so a
    slow camera, or one idling on keyframes, does not read as overloaded.
  - `tier0_frames_idle_duplicates_total` stays at zero.
- **Loitering page, redesigned.**
  - The headline tiles carry a second line (how many are over the threshold, the average stay, the alert policy, the longest stay as a multiple of the threshold).
  - *Dwelling now* bars run to twice the threshold with a marker at it, so a stay well past the line no longer looks the same as one that only just crossed it. The longest stay is listed first.
  - The hourly chart fills its card instead of shrinking to a strip, and stay lengths are shown as bars, with those at or over the threshold marked.
  - The camera card and *Recent stays* share a row. The alarm list below takes the full width and is the Alerts & Incidents table, with its filters, paging and row selection: 25 alarms a page in a box five rows tall that scrolls, the pager beside the week's summary.
  - Tighter spacing throughout, so the page needs about a quarter less scrolling.
- **App pages share one header.** Loitering, Perimeter, Occupancy, Vehicles and the other app pages in the sidebar now open with the same header as an app's catalog page (Footage Search, Attendly): the app icon, name, category, version, whether it's running and for how long, the On/Off switch, and the page's own buttons. The description is shown in full instead of being cut off at the card's edge. The On/Off switch is shown to administrators only, here and on the catalog page: the server already refused everyone else, after the confirmation.

### Fixed

- **Mission report drawing.** The start and end markers are drawn over the
  findings (they were hidden when findings clustered at home), the start
  is a ring so it shows when a vehicle lands where it took off, and the
  scale bar is a round 1, 2 or 5 × 10ⁿ metres about a quarter of the
  drawing (it was 10 m on a 130 m flight).

- **Deleting a camera checks that its stream really stopped (part of #926).**
  A delete could leave the camera's MediaMTX path running and recording,
  with nothing recorded about why.
  - After the delete, core asks MediaMTX whether the path is still there.
    If it is, or the delete got no answer (a timeout while MediaMTX
    reloads), core waits half a second and tries once more.
  - A path that is still there after both tries is reported as a failed
    teardown, whatever MediaMTX answered to the delete itself.
  - A path that was already gone is a successful teardown. It was
    reported as failed: MediaMTX 1.15 answers that delete with "path not
    found", and core looked for other words.
  - The `camera.delete` audit entry keeps the HTTP status of the main and
    sub-stream deletes and MediaMTX's own message.
  - Not in this change: removing leftover paths when MediaMTX starts, and
    telling the operator in the UI.

- **Hardware decode on older Intel iGPUs (Haswell and earlier) in `detect-pipeline`.**
  Added Debian's `i965-va-driver` alongside `intel-media-va-driver` for `amd64`
  images in `detect-pipeline/Dockerfile`, so `DETECT_HWACCEL=vaapi` works on
  pre-Broadwell Intel GPUs as well as newer ones. (#1130)

- **Apps counting from Tier-0 no longer drop to zero between frames.** The
  detector publishes a gate decision record next to each detection frame, on
  the same subjects. Apps read it as a frame with nothing in it:
  - an SDK `Detector` with `consume_tier0` passed it to `on_detections` as an
    empty frame, so an occupancy count flickered to zero;
  - the camera agent answered "nothing detected right now" when the gate
    record was the newest one.

  Both now skip gate records, and a skipped record no longer keeps an app's
  `/health` looking fresh. The agent's *detection events* self-check reports
  degraded when detection frames have stopped but gate records still arrive.

- **The App Catalog fits its cards, and a phone.** On a licensed app's card
  the licence key box kept its full width, so "Save & verify" and
  "Re-check" stacked word by word and "Forget" was pushed out of the card;
  the box now shrinks and the buttons wrap under it (the same for the
  allow-host box). Each card's header is two lines, the name with its state
  (enabled, health) on the right and then category, version and price, so
  the state no longer drops onto a line of its own. The Network and Overlay
  explanations, the same paragraph on every card, are folded behind "What
  this means". On a card a working licence folds its server ID and key box
  under "Manage licence" (open when the licence needs something; the app's
  own page shows it all), and the allow-host box sits behind "Allow a
  host", so a licensed app's card is no longer three times the height of
  its row. Install and the card actions line up at the foot of the
  cards, Uninstall at the end. On a phone the categories are one row to
  swipe, and the top bar no longer makes every page scroll sideways.

- **Live view falls back to HLS when the browser can't play the camera's
  codec over WebRTC** (#1084). MediaMTX refuses such a viewer with
  "codecs not supported by client" (Firefox without its OpenH264 plugin, as
  at an air-gapped site; an H.265 camera in most browsers). The player read
  that as an expired token and showed "Reconnecting…" for ever. It now
  switches the tile to HLS and remembers it, like a network where WebRTC
  can't connect, and looks again at the usual 15-minute interval.

- **A paid app's licence and trial are on its own page too.** Applications →
  Attendly (or any licensed app) now shows the same licence panel as its App
  Catalog card: the trial's days left, Start a trial, the extended-trial link,
  the server ID and the key box. It was only on the App Catalog card, while
  the app's own "Licence needed" notice sends people to its page.
- **The startup substream search no longer loses its database connection**
  (#1081). It held a transaction open while it probed the cameras, and core
  ends a transaction left idle for 60 s, so a slow sweep (cameras that don't
  answer) failed and a substream found late was never stored. The cameras
  are now read first, nothing is held during the probes, and each find is
  stored on its own.

- The Media Server snapshot's Refresh button now reloads only that snapshot;
  it no longer reruns and clears the separate quick diagnostics.

- **The yard Look step ignores a guard only on a sign it can see.** It
  now reports `guard_sign` beside `who`, and a guard with no sign alerts
  like a stranger. On the public night-yard cases, strangers let through
  fell from 25 to 8 of 54 and the pass rate rose from 77% to 87%, the
  first run that meets the step's bar
  (`examples/camera-agent/MODELS_AND_LATENCY.md`). No public set has a
  real guard: check on the site's recording before relying on it.

- **Manual camera setup validates the name and IP before enabling Add Camera** (#118). Invalid values now show a field-level message and cannot be submitted.

- **Browser webcam that can't reach the server now says why, on the right side** (#1025).
  The publish page used to blame the viewer's network for a missing port 8189.
  It now names the router or firewall in front of the server, and explains why
  it can work from home broadband but not from mobile data. The hint also
  appears when a session that was live loses its path (laptop moved to a
  hotspot). The Cameras list shows *Not publishing* or *Can't reach server*
  for a browser webcam instead of a bare *Disconnected*. New
  `docs/REMOTE_ACCESS.md` covers the 443 + 8189 forwards, two servers behind
  one public IP, and how to check from the MediaMTX log.

- **A step of the system clock no longer takes the media server "down" or
  leaves recordings on the old time** (#1023). On a board with no
  battery-backed clock, NTP can step the time long after the stack started
  (seen: +50 min); an admin can also set it by hand. Core's cached MediaMTX
  tokens are now re-minted as soon as the wall clock moves, instead of being
  rejected as expired for up to four minutes. Core also watches for steps of
  more than 10 s: it reconnects every recording camera stream (a 1-3 s gap),
  because a stream connected before the step kept dating its segments by
  the old clock, so footage landed at the wrong time and the camera read
  "Recording stalled" while it recorded. Each step is written to the audit
  log (`system.clock_jump`) with its size; footage recorded between the step
  and the reconnect keeps its wrong time. The dashboard's health bar gains a
  **Clock** chip: "Not synced" (a warning) while the kernel says no time
  server disciplines the clock, the same flag `timedatectl` shows, and
  "Changed +10 min" for an hour after a step. Hidden on Docker Desktop and
  WSL2, whose host sets the clock without NTP. And on a Linux host with no
  working hardware clock (none, or one reading before 2020), `up` offers once
  to make Docker start after NTP has set the clock: a drop-in orders
  `docker.service` after `time-sync.target` and enables the time service's
  own wait (`systemd-time-wait-sync` or `chrony-wait`), capped at 120 s so an
  offline site still starts. `./start.sh time-sync-wait status|enable|disable`;
  `TIME_SYNC_WAIT=off` in `.env` opts out; `uninstall` removes it.
- **A first `./start.sh` on a fresh Linux host no longer stops twice
  after installing Docker** (#1002). A checkout that belongs to root (cloned with
  `sudo git clone`) is now named before Docker is offered, not after it is
  installed. When the user is in the docker group but the shell isn't yet
  (the shell that ran the install, or one opened before a `usermod`), the
  installer carries on as the group instead of asking for `usermod` again;
  `start.sh` and `uninstall.sh` say `newgrp docker` for that case.
  The Docker download now shows apt's progress instead of a silent screen
  for several minutes.
- **A Look step's answer always closes.** Its reason had no bound, so a
  small model could keep explaining until the token budget cut its JSON
  off: 23 of 174 answers on the public night-yard cases came back
  `invalid_output`. The answer's schema now caps the reason at 200
  characters and the prompt asks for one short sentence: 0 cut off, and
  the pass rate rose from 69% to 82%
  (`examples/camera-agent/MODELS_AND_LATENCY.md`).

- **A single sign-on administrator can reset 2FA, passwords and users
  again** (#998). Those actions asked for the administrator's own MFA
  code, which a single sign-on account never has and may not add, so every
  one of them failed with "Set up MFA before performing this action". The
  dialogs now offer **Confirm with single sign-on**: a pop-up signs in at
  the identity provider again (`prompt=login`) and confirms changes for
  five minutes. New `scripts/reset_password.py` sets a password from the
  host, next to `disable_mfa.py`.
- **A camera URL pasted with a leading or trailing space now works.** The
  RTSP and substream URLs were saved with the space, MediaMTX refused the
  source, and live view said "path 'cam-N' is not configured". Adding,
  editing and importing a camera now strip whitespace from both URLs (#989).

- **The §889 security check no longer reports a camera as ZTE because its
  name or maker contains the letters "zte".** The covered-vendor match was a
  plain substring, so a camera named "Aztec Gate" or made by Aztech came up
  as NDAA §889 covered equipment. A brand of four letters or fewer now has to
  stand on its own ("ZTE F660", "zte-cam-2"); the longer names match as
  before. The vendor list moved from an undated dict to
  `server/config/covered_vendors.json`, which gives each vendor's §889 and
  FCC Covered List listing date and source, and the check's result names the
  list release it used (`covered_list`). `server/scripts/refresh_covered_vendors.py`
  regenerates the file from a hash-checked daily release of the public lists
  and stops if §889 ever names a vendor the check has no brand string for.
  The check still reads only local files.

- **An app upgrade that asks for a new event scope is no longer refused on
  the apps bus.** What an app may publish and subscribe to on the apps bus
  is written from its manifest, but only when core issued the app its key
  (and when core started). An app that registered again with the key it
  already held and a manifest that had gained a scope was granted the
  scope and audited, and the bus still refused the subscription until core
  was restarted. Registration now rewrites the bus permissions whenever
  they differ from the ones the previous manifest gave. A registration
  that changes nothing writes nothing.

- **Editing a webcam camera on a Linux server offered the host agent, and
  switching its source did nothing until core restarted.** The camera edit
  dialog listed server webcams through the host agent on every OS, so on
  Linux it asked for `sudo apt install ffmpeg` (MediaMTX brings its own) or
  for an agent that is not needed there. It now decides as Add Camera does:
  the webcams MediaMTX serves on Linux, the "webcams are off" notice when
  they are, the host agent only on Docker Desktop. Saving a webcam camera
  on another source (a browser tab, a server webcam, one the agent
  streams) now re-points its MediaMTX path at once: the capture starts or
  stops, its `-sub` path and the detection sub follow, and a server webcam
  is checked as on create (enabled, plugged in). The camera list names a
  Linux server webcam itself instead of asking the agent about it.

- **A server's first USB webcam needed a restart, and a fresh VM was told
  to turn on webcams that were already on.** On a Linux host whose kernel
  had no video4linux yet (no webcam ever plugged in, every VM),
  `./start.sh` left the webcam overlay out, so Add Camera → Server webcam
  said "set `WEBCAMS=on`" to an install that already had it, and a webcam
  plugged in later stayed invisible until the next `up`. The overlay no
  longer mounts a path that exists only once a webcam is present: core
  reads `/sys` through its own (the host kernel's) and the device names
  through the host's `/dev`, read-only. So it always goes in, and the
  first webcam shows up within seconds. This also fixes a server that
  had a webcam at start: unplugging the last webcam made udev remove
  `/dev/v4l`, core's mount of it went stale, and no webcam was listed
  again until restart.

- **The Windows updater read the wrong compose project when the folder
  name was not the project's.** It asked Docker through a template whose
  quotes Windows PowerShell 5.1 does not pass on, so it always fell back
  to the folder name, and the backup then missed the volumes of a stack
  started under another name. A standard install (folder `open-nvr`) was
  not affected.
- **A face adapter that could never load still looked healthy.** The
  InsightFace adapters' healthcheck only asked for HTTP 200, and their
  /health answers 200 in every state, so Docker called an adapter whose
  model had failed to load "healthy" and its registrar registered it.
  On a client site the model download was reset at boot and face checks
  failed for three hours behind a green container. The healthcheck now
  also reads the status: "loading" (including a download being retried)
  stays healthy, "error" is unhealthy. The registrars, Attendly and the
  smart doorbell now treat the adapter as an optional dependency, so an
  adapter in "error" cannot fail `start.sh up` or an update and its
  rollback: Compose warns and starts them anyway, and face checks answer
  with the adapter's own reason. Adapter images before ai-adapter#95
  never report "error", so this changes nothing for them.

- **Search read "chair" as "hair".** The typo reader corrects a word the
  box does not know to the closest word it does, and the captions' own
  words are part of what it knows. On a box whose captions say "hair"
  and never "chair", a search for a chair listed thirty-six heads. A
  correction now keeps the first letter ("persn", "trcuk" and "pikup"
  still work; "chair" is not "hair", "rain" is not "train"), and an
  everyday object word is never treated as a typo.

- **Core refused the LAN prober's sync.** With the lock fixed the prober
  started, and every sync came back 422: it reports the role
  `lan-probe`, and core's schema allowed only `user` and `system`. So
  multicast discovery on Linux has never reached core. The role is
  accepted now (checked on a Ventuno Q: the prober connects and syncs
  every five seconds with no restart).

- **Uninstall killed the containers, and on a Qualcomm board that costs
  memory until the next reboot.** `docker rm -f` on a running container
  is a SIGKILL. Measured on a Ventuno Q (2026-11-16): an NPU adapter that
  is killed leaves its model buffers in the kernel, 0.37 GB for Whisper,
  0.54 GB for SigLIP and 0.78 GB for the Gemma captioner each time, and
  one that is stopped leaves nothing. A board that was uninstalled and
  reinstalled showed 95 % memory and "Degraded". The uninstall now stops
  every container (20 s) before removing it.
- **`./start.sh uninstall` was refused while the update runner was only
  checking.** The runner's once-a-minute tick holds the update lock, for
  a minute or two after a version change, and the uninstall stopped with
  "An update is running" and no way forward (a Ventuno Q, 2026-11-16).
  It now waits for the holder, up to three minutes, and goes on; if an
  update really is still running it changes nothing and names
  `./start.sh auto-update disable`. A tick that starts while the
  questions are being answered is waited for after the runner is
  removed. `--dry-run` does not wait. (Linux and macOS; `uninstall.ps1`
  is unchanged.)
- **The installer said "litertlm on the GPU".** The Gemma captioner runs
  on the Qualcomm NPU; the line now says so.

- **A one-click app install restarted the application.** Installing ANPR
  from the catalog on a Ventuno Q recreated core, MediaMTX, the yolov8
  adapter and the egress proxy, and the web page answered 502 for about
  a minute (0.1.12, 2026-11-16). The installer runs Compose inside its
  own container, where the app's dependencies look changed: the
  addresses `start.sh` detects and only exports (`OPENNVR_HOST_IP`,
  `OPENNVR_LAN_IPS`) are empty there, and a Compose newer than the
  host's writes `devices:` in another form, so every accelerator service
  hashes differently. The install is now two steps: `up -d
  --no-recreate` creates what is missing and never recreates a running
  container, then `up -d --no-deps <id>` applies the app's own
  configuration to the app alone. Each restart of an NPU adapter also
  cost memory on that board, where the vendor driver keeps a stopped
  process's NPU buffers.

- **Add Camera's network discovery on Linux never started.** The LAN
  prober container asked for the host agent's lock file next to its key,
  on a filesystem and a key mount that are both read-only, failed with
  "cannot take the agent lock: read-only file system" and restarted for
  ever (seen on a fresh 0.1.12 install on a Ventuno Q, 2026-11-16; adding
  a camera by address was not affected). The prober takes no lock: its
  container name already keeps it to one. The host agent on Docker
  Desktop keeps its lock.

### Security

- **Live view needs the *live.view* permission, not only a camera grant
  (part of #1155).** A signed-in user whose role lacks `live.view` could
  still watch any camera they were granted: the live routes checked the
  grant alone. They now check both, as API tokens already did:
  `GET /api/v1/streams/token/{id}`, `/streams/webrtc/{id}`,
  `/streams/hls/{id}`, `/streams/{id}/info`, `/cameras/{id}/stream/urls`,
  `/cameras/{id}/snapshot` and `/cameras/{id}/snapshot-still` answer 403
  without it, and the events socket stops sending such a user the live
  detection feeds (`tracks`, `inference_result`, `inference_error`).
  Administrators and the built-in Admin, Operator and Viewer roles are
  unaffected. On the first start after upgrading, if a custom role loses
  live view this way, a warning in Alerts → Incidents names each such role
  and how many of its users are affected; give the role *live.view* under
  Access Control to restore it. The dashboard live wall, app live panels
  and the Cameras page's live preview say why instead of loading forever.

- **Playing back recordings needs the *recordings.view* permission, not
  only a camera grant (part of #1155).** The same gap for recorded footage:
  `GET /api/v1/recordings/playback/url`, `/recordings/playback/hls`,
  `/recordings/frame`, `POST /recordings/export/ticket` and
  `GET /streams/playback-token/{id}` now answer 403 to a signed-in user
  whose role lacks `recordings.view`. A playback session can only be opened
  with it, so the session's media routes follow. The events socket is
  unchanged: recording-health alerts and motion events keep reaching such a
  user. The built-in roles are unaffected; a custom role that loses
  playback this way gets the same one-time warning in Alerts → Incidents.
  The alarm and screening clips and the Sync Playback page say why instead
  of showing the refusal.

- **The rest of the recording routes check permissions too (part of
  #1155).** The recording listings and detection tracks
  (`/recordings/list`, `/segments/{id}`, `/footage/{id}`, `/tracks/{id}`,
  `/stats`, `/playback/list`, `/playback/cameras`, `/sessions-for-ai`) and
  flagging footage against retention (`PUT /recordings/flag`) now need
  `recordings.view`, as protecting an event's footage already did.
  `POST /cameras/{id}/describe`, which sends a live frame to a caption
  model, needs `live.view`, as it already did for API tokens.
  `GET /recordings/status/{id}` checked no camera at all, so any signed-in
  user could ask whether any camera was recording; it now needs
  `cameras.view` and access to that camera. A test now calls every live and
  recording route as a user with a camera grant and no permission, so a new
  route that checks only the grant fails the build.

- **Alarms need *alerts.view*, recorded visits need *recordings.view* (part
  of #1155).** The alarm inbox (`GET /api/v1/alerts-inbox`, its photos,
  `POST /alerts-inbox/ack`) answered any signed-in user on the camera grant
  alone; it now needs `alerts.view`, as it did for API tokens, and the
  events socket stops sending alarms (`app_alert`) to users without it. The
  built-in **Viewer** role, which saw alarms on the dashboard and the bell
  without holding `alerts.view`, is given it once on upgrade (and on fresh
  installs); remove it under Access Control if Viewers should not see
  alarms. Custom roles that lose alarms are named in the one-time warning.
  Visits and plate reads (`GET /api/v1/events`, the evidence, plate and
  scene photos, plate statistics, sessions, gate occupancy, vehicle counts
  and the monthly report) now need `recordings.view`, as `GET /events` did
  for API tokens; the Vehicles page moves to the same permission. Without
  `alerts.view` the dashboard alarms card says why and the bell shows only
  system health.

- **Camera discovery follows a camera's HTTPS redirect only to that
  camera (#302).** For cameras that answer ONVIF on HTTP with a redirect
  to HTTPS, the scan followed the redirect to whatever host the device
  named, without the Camera LAN and internal-range checks the scanned
  address had passed, and returned that host's URL as the camera's ONVIF
  service. A device on the camera network could make the server send a
  request to any host. The redirect is now followed only to the scanned
  address, on the port it names; force-HTTPS cameras are found as before.
- **A password-reset link is built on the site's own address, not on the
  request's (GHSA-25qp-c4w8-h2fr).** The link in a reset mail started with
  the `Host` or `X-Forwarded-Host` of the request that asked for it, and
  that request needs no sign-in. Anyone who knew a user's e-mail address
  could have OpenNVR mail that user a working reset link pointing at a
  server of their choice; one click handed over the account. The link now
  starts with `PUBLIC_HOSTNAME` when it is set, else with the new **Site
  address** under Access Control → Authentication → Mail server, and with
  nothing else: a private address in the request is not trusted either,
  because someone on the same network can name a machine of theirs.
  - **On upgrade:** a site with mail configured and no `PUBLIC_HOSTNAME`
    sends no reset mail until an administrator opens Mail server and
    saves the Site address (it is filled in with the address they are
    using, and the form says the address is not saved yet). The log says
    so each time a reset is asked for.
- **An app is no longer handed the admin media token
  (GHSA-mj57-gphx-hr4j).** For a camera with a sub stream, the camera
  listing an app reads carried a `playback_url` with a MediaMTX token that
  named no camera: it could read, publish and play back every camera and
  call MediaMTX's control API, whatever cameras the app was given. An app
  now gets no `playback_url`; the platform's own detection pipeline, the
  only reader of that field, still does.
- **An app publishes only the events its capability stands for
  (GHSA-c729-r46c-7h6c).** Any app whose manifest had a `provides` entry
  could publish every domain event, including `access.decided`, which the
  gate controller acts on by opening the barrier. Publishing is now held
  per capability: `vehicles`, `attendance` and `society` publish
  `access.decided`; `occupancy`, `loitering` and `crossings` publish their
  occupancy events; `guard_scan` publishes `screening.completed`; an app
  that declares `overlay` publishes `overlay.boxes`. Every app shipped
  with OpenNVR publishes what it did before.
  - **For app authors:** an app that publishes a contracted domain event
    under a `provides` value not in that list is refused on the bus after
    this upgrade. The list is `PROVIDES_PUBLISHES` in
    `server/services/nats_users.py`.
- **Editing a camera checks its new address as creating one does
  (GHSA-3hf9-842c-xgrm).** `PUT /api/v1/cameras/{id}` accepted any host in
  `rtsp_url`, `substream_url` or `ip_address`, so a user who may manage a
  camera could point MediaMTX and the server's own probes at a host outside
  the camera network. An edit that changes one of these to such a host is
  refused (403), as on create; CSV import goes through the same check.
  Creating a camera now checks `substream_url` too. A camera already on
  such an address keeps working and can still be renamed or paused.
- **An app writes search text only on its own cameras
  (GHSA-c8mq-vg7c-mfqf).** `POST /internal/camera-agent/events/text` took
  an app's key and never looked at the app's cameras, so any installed app
  could write, replace or delete the caption shown in search for a visit
  on any camera. A visit on a camera the app does not hold now answers 404,
  and an app's write or delete is in the audit log (`event_text.write`,
  `event_text.delete`).
- **Recording status and recording alerts follow camera access
  (GHSA-q3h3-8pfr-c2wp, GHSA-q98c-8pm8-679v).**
  `GET /api/v1/recordings/status/{camera_id}` answered for any camera id,
  and `GET /api/v1/system/events` listed stalled-recording and
  degraded-recording events, with camera names, for every camera. Both now
  cover only cameras the signed-in user may view; the status route refuses
  any other camera (403) and no longer repeats an internal error message.
- **A stream token lives at most an hour (GHSA-pc8v-pr28-9x6x).**
  `GET /api/v1/streams/token/{id}` and `/streams/playback-token/{id}` took
  `expiry_minutes` from the caller with no upper limit, and the media
  server honours a token until it expires, even after the user's access is
  removed or the account is disabled. Live tokens are now held to 60
  minutes and playback tokens to 30; a larger value is cut to that. The
  dashboard already used these lifetimes.
  - A token issued before the upgrade keeps its old lifetime. To end every
    outstanding stream token at once, delete `keys/mediamtx_private.pem`
    and `keys/mediamtx_public.pem` and restart the whole stack.
- **Registering an app as a signed-in user needs `apps.install`
  (GHSA-jw33-mhrx-x4r7).** Any signed-in user could re-register an
  installed app: replace its address and manifest, and be issued its key.

Reported by [@bnahmedsoumaya00](https://github.com/bnahmedsoumaya00) (GHSA-25qp, GHSA-c8mq, GHSA-jw33), [@orshih6](https://github.com/orshih6) (GHSA-25qp, GHSA-mj57, GHSA-3hf9), [@Jayavijayan-Technieum](https://github.com/Jayavijayan-Technieum) (GHSA-q3h3) and [@baby407](https://github.com/baby407) (GHSA-q98c); they are credited in [SECURITY.md](SECURITY.md#reporters).

## [0.1.12] — 2026-11-16

Setup, updates and apps without hand edits. `./start.sh uninstall` gives a clean slate; a new site installs releases by itself; first-time setup confirms the authenticator before it finishes; the installers offer one-click app install, search by meaning and voice search, none of which needs the Camera Agent any more. A recorder's channels are added in one go from discovery. A search result opens paused. The storage floor is 5 % of the disk (5 to 20 GB) and a full disk that rotates is not Degraded. WebRTC addresses are applied at core startup. Apps subscribe to the always-on detector by default, and the rules for building an efficient app are one guide, read by people, coding assistants and `opennvr-app validate --strict`. Adapter pins at `0.1.12`: the same adapters as `0.1.11`, renumbered so both repositories match. App SDK 0.13.0 (`sdk-v0.13.0`).

### Added

- **The Linux installer installs Docker.** `./start.sh` on a host without
  Docker used to stop at "Docker is not installed". It now offers to
  install it with Docker's own steps, each printed and run through sudo:
  Docker's apt repository on Debian, Ubuntu and their derivatives (never
  the snap or the distribution's `docker-compose-v2`), Docker's
  convenience script elsewhere. It then enables the service, adds the
  user to the docker group and carries on under that group, so the first
  run goes from a bare machine to a running OpenNVR without logging out.
  `--install-docker` or `OPENNVR_INSTALL_DOCKER=1` answers yes for
  unattended provisioning; `OPENNVR_INSTALL_DOCKER=0` never offers. macOS
  gets the Docker Desktop link. A step that fails names itself, the usual
  causes, Docker's install page for that distribution, the by-hand route
  and what it left on the host; `OPENNVR_DOCKER_INSTALL=script` forces the
  convenience script for a release the repository does not carry yet.
- **An app can ask what is on a camera now without calling a model.**
  `OpenNVR.description(camera, max_age_s=30, prefer_store=False)` (and
  its async twin) reads core's one shared live description
  (`GET /internal/app/cameras/{id}/description`, RFC-0004 step 3): the
  description core already has when it is fresh enough, else one look
  shared by every asker that arrives while it runs. The answer says
  where it came from, how old it is and whether this call cost an
  inference. The route is scoped to the cameras selected for the app, so
  an app can neither read nor make the model run on a camera nobody
  pointed it at. Until now only the camera agent could reach it.

- **The rules for building an app, in one place, for people and for
  coding assistants.** What makes an app cheap on an OpenNVR box
  (detections from the bus, a costly model only when something happened
  and on the best frame, every model call through KAI-C, reuse of what
  the platform already computed) was spread over ten documents and the
  history of the apps that were corrected. `docs/BUILDING_EFFICIENT_APPS.md`
  now states ten rules, each with its reason, the measurement behind it
  and the example app that does it correctly, and lists which examples
  still do part of their work the old way. Three things follow from that
  one page. An app scaffolded with `opennvr-app new` carries the rules as
  `AGENTS.md` and as a Claude Code skill
  (`.claude/skills/opennvr-app/SKILL.md`); both are generated from the
  guide by `scripts/gen_app_agent_guide.py` and a test fails when they
  drift. `opennvr-app validate` reads an app's source, without running
  it, for the patterns a program can see (a camera stream opened by the
  app, a model runtime imported, an adapter's `/infer` called around
  KAI-C, a model call on every polled frame, the wide inference subject
  with Tier-0 consumed) and names the file, the line and the rule;
  `--strict` fails on them, and a real exception is waived in the code
  with `# opennvr: allow[<check>] <reason>`, which the report lists. And
  the scaffold's own example config now subscribes to
  `opennvr.inference.tier0.>`, the subject the guide asks for.

- **A recorder's channels, added in one go.** Discovering an NVR or DVR
  over ONVIF found it, but Connect then Add made one camera from its
  first stream, and every further channel meant a new discovery and an
  "already added" warning. The connect step now lists the recorder's
  channels (size, whether it has a sub stream, and which are already
  cameras here) with a name prefix, and adds the ticked ones as
  "<prefix> Ch <n>" in one go, with progress and a result per channel.
  Each camera gets its own channel's main and sub stream. A single
  camera connects and adds exactly as before.
- **`./start.sh uninstall` (`.\start.ps1 uninstall`): a clean slate.** It
  removes this install from the machine, every installed app and its
  data included: the containers, the volumes (database, keys, app
  settings and data), the networks, the generated files (`.env`,
  certificates, update state, the host agent's binary and key), the
  footage, the update backups, and the update runner, host agent and
  camera-VLAN firewall table when they belong to this folder. It shows
  the plan first and goes ahead only when the operator types
  `uninstall and remove all data and recordings`, which is drawn on
  the screen in block letters rather than printed, so it cannot be
  copied from there (`--yes` for scripts, `--dry-run` to look).
  `--keep-recordings` and
  `--keep-backups` leave those for the next install. It asks whether
  OpenNVR's images go too, with their total size; the default is yes,
  and `--keep-images` / `--delete-images` decide it for scripts. Those
  are its own images, the ones compose built for it, and the base
  images its compose files and Dockerfiles pin (postgres, nginx, nats,
  alpine, ...) when no other container on the machine runs them.
  Nothing of any other stack on the machine is
  touched: every item is matched to this install's compose project and
  names, shared base images stay, and there is no prune and no forced
  removal anywhere. After it, `./start.sh` is a fresh install.
- **Voice search without the Camera Agent.** The speech-to-text adapter
  lived in the agent's compose file under its voice profile, so speaking
  a search into the search page needed the agent installed in voice
  mode, and the page showed a microphone that answered "no speech to
  text" only after you had spoken. The adapter and its registration job
  now live in the apps overlay under a `voice` profile; the installers
  ask "Voice search?" (`VOICE_SEARCH=on`, default on where the adapter
  has the Qualcomm NPU, off on the CPU, on without asking when the voice
  agent is picked) and `start.sh` starts it from the answer. The page
  asks the box first (`GET /search/transcribe/status`) and shows the
  microphone only when an adapter can hear. The qualcomm flavour's
  `-agent` fragment is gone: the agent's file defines no model service
  of its own any more.

- **One-click app install and removal, offered by the installer.** The
  installer asks "Install and remove apps with one click?" (default yes)
  and writes `APP_INSTALLER=on` and `APPS_INSTALL_ENABLED=true`; the
  launchers then start the app-installer, the one container that holds
  the Docker socket, with the rest of the stack. Before, the feature was
  documented but needed two hand steps, and the `APPS_INSTALL_ENABLED`
  line never reached the core container at all. The Camera Agent, which
  ships its own overlay and so is not in the curated index, can now be
  removed with one click like the catalog apps.

- Live view from anywhere (#925): a tile tries real-time video (WebRTC) and
  falls back to low-latency HLS by itself when no media path answers, within
  about eight seconds and with the spinner up, never an error. The browser
  remembers the fallback for the session so later tiles start on HLS at once,
  probes WebRTC again every fifteen minutes and when the network comes back,
  and shows a small "HLS" badge saying why. The player also adds the address
  it opened the page on as a candidate, so a LAN viewer works whatever address
  the launcher recorded at install, including `localhost` (sent as 127.0.0.1,
  the one candidate a local browser has once MediaMTX stops advertising its
  own interfaces).
- A live tile survives the network changing under it. A VPN coming or going,
  a Wi-Fi switch or a laptop lid leaves a WebRTC session that nothing can
  renegotiate, so the tile rebuilds it: a frame watchdog counts decoded frames
  every 3 s and rebuilds after 8 s without one (ICE can say "connected" long
  after a route change), the bounded fast retries are followed by a slow
  retry every 30 s for as long as the tile is on screen instead of a Retry
  button, a tile that is not playing starts over at once when the browser
  comes back online or the tab is shown again, and a tile on HLS by fallback
  probes WebRTC again every fifteen minutes, soon after the network changed,
  and at once when another tile's probe got through, then switches back.
- Settings → WebRTC: a public address (IP or DNS name) and a public media
  port, and the list of addresses the media server advertises with where each
  came from. Core finds the public IP with the configured STUN server itself
  and refreshes it every ten minutes, keeping the last answer through a round
  that gets none; `GET /api/v1/webrtc/advertised` (admin) and the extra fields
  on `GET /api/v1/webrtc/rtc-config`. Emptying either field clears it, a bad
  address is refused with the reason (422), and the save answers at once with
  the STUN round running behind it.

- **App SDK 0.13.0.** Publishes what `main` carried since 0.12.0:
  `nvr.description()` (the shared live description of a camera, sync
  and async), `opennvr-app validate --strict` with the platform-rule
  checks, the `AGENTS.md` and assistant skill in the scaffold, and a
  default subject that follows `consume_tier0`.

### Changed

- **Apps subscribe to the always-on detector by default.** Six example
  apps (abandoned-object, intrusion-detection, loitering-detection,
  line-crossing, occupancy-counting, package-delivery), `ppe-check` and
  the SDK's `App` facade defaulted to the wide subject
  `opennvr.inference.>`, and four of them to Tier-0 switched off, so a
  config that left those two lines out saw nothing on a stock install,
  or saw every object twice once a heavy detector ran on the camera.
  The defaults are now `opennvr.inference.tier0.>` with Tier-0 consumed,
  in the code and in each `config.example.yml`. The shipped
  `config.docker.yml` files already said so, so an installed app behaves
  as before. A config that names its own subject, or sets
  `consume_tier0: false`, is honoured; a facade app with Tier-0 off
  keeps the wide subject.
- **First-time setup confirms the authenticator before it finishes.** The
  setup page showed the QR code and sent the operator to sign in, counting
  the authenticator as enrolled the moment the code was displayed. Closing
  the tab before scanning, or a scan that did not take, locked the operator
  out of the account they had just created. Setup now has a third step: a
  code from the app confirms the authenticator, the recovery codes are
  shown once and must be acknowledged as saved, and "Continue" lands in
  OpenNVR signed in. Until the code is seen the account signs in with its
  password and finishes on the usual enrolment screen. Scripted installs
  call `POST /auth/first-time-setup/verify` with the `setup_session` that
  step 1 now returns.
- **Updates install by themselves by default.** A new site's update
  policy was *off*, so it never learned that a release existed. The
  default is now *automatic*: the host runner checks every few hours
  and installs a signed stable release by itself, fixes and new
  features alike (never a new major version), any night between 02:00
  and 04:00 site time, after the site's own delay of up to three days
  that security fixes skip. Each install is backed up first and rolled
  back if the new version is not healthy; a release that needs steps on
  the host, or that cannot be rolled back, waits for a person. Settings
  → OpenNVR Updates turns this down to notify-only or off. A site that
  saved a policy keeps it; the host treats a missing policy file as the
  default.
- **A search result opens paused.** Clicking a result (or any link to an
  instant) opened the recording and played at once, so the moment was
  gone before the operator found the subject. It now opens paused on the
  instant; play starts when the operator presses it. Picking a day on the
  playback page plays as before.
- **The storage floor and the "Degraded" it caused.** The automatic
  rotation floor is now 5 % of the recordings disk, at least 5 GB and at
  most 20 GB (it was 2 GB or 2 %). On the boards we ship the recordings
  share the disk with the OS, Docker and the database, and 2 GB left no
  room to pull a core update. At the same time the health bar said
  "Degraded · Storage" on every healthy box, because the monitor's
  default "90 % used" alarm fired on a disk that rotation keeps full by
  design. That alarm is off by default now. Unset, the monitor watches
  the rotation floor itself: the `disk_low` alert fires when free space
  falls a margin under the floor (rotation not keeping up, or the disk
  full of other data) and clears above it. The dashboard shows a
  rotating disk as "rotating", not as a warning, and treats the floor
  the same way the server does. Operators who saved a disk threshold
  keep it.

- Live HLS is served as low-latency HLS (`hlsVariant: lowLatency`, 200 ms
  parts, nginx no longer buffers `/hls/`), which brings a fallen-back tile
  from several seconds behind to one or two.
- The browser sends its own ICE candidates with the WHEP offer (it used to
  post the offer before gathering any), and no STUN server is built into the
  web app: ICE servers come from Settings alone. STUN is sent to MediaMTX as
  client-only, since its single-port listener cannot use a STUN-discovered
  candidate; TURN stays shared.
- MediaMTX no longer advertises its own container addresses
  (`webrtcIPsFromInterfaces: no`); the reachable ones come from core.
- The "learned hosts" mechanism (`X-Server-Addr`) is gone: on the compose
  bridge it never learned anything. An existing `webrtc_ice_hosts` row is
  moved into the public address setting once.
- Publishing a browser webcam from a network where the media port is blocked
  now says so (naming the port) after two failed connections, slows its
  retries to the longest backoff and keeps trying, so a MediaMTX restart or a
  network still coming up heals by itself; the same address-bar candidates
  are added to its answer.
- **The detector's frame rate and crop budget follow the flavour.**
  `DETECT_FPS` and `DETECT_MAX_REGIONS` ship empty in `.env.example`; the
  compose file sets 2 fps and 4 crops, the qualcomm overlay 4 fps and 3
  crops; a number in `.env` outranks both, so an existing install keeps
  what it set. Both pairs are measured. CPU
  (`bench/cpu-detector-defaults-2026-11-13.md`, an 8-core host with four
  busy cameras): one yolo26n crop costs ~0.5 core-second whichever
  backend, the host sustains ~2 frames/s per camera whatever is asked,
  and the 5 fps 0.1.11 shipped dropped thousands of frames and two thirds
  of the visits (7–15 a minute against 23–28 at 2 fps); the crop cap
  barely matters under load. Hexagon (Ventuno Q): two busy cameras at
  5 fps with 8 crops asked for ~80 inferences a second (~15 ms each) and
  pinned the device at 100 % with the plate reader and the captioner
  queued behind it; 3 crops at 4 fps took ~40 % at ~50 ms per frame per
  camera, plates and captions flowing. The frame-counted dials lengthen
  in seconds at 2 fps as they did before 0.1.11 (calibration deadline
  150 frames ≈ 75 s, stationary re-check 50 frames ≈ 25 s). (PR #392.)

### Fixed

- **"Docker is not running" when it was.** On a Linux host whose user is
  not in the docker group, `docker info` fails with "permission denied",
  and the installer, `./start.sh validate`, the updater and the uninstaller
  all read that as a daemon that is down. They now say Docker is running
  but this user may not use it, and print the `usermod -aG docker` fix
  (not sudo, which `start.sh` refuses). The installer also checks that the
  checkout is writable before it starts, so a folder cloned with sudo is
  named with its `chown` fix instead of dying on
  `cp: cannot create regular file '.env': Permission denied`.
- **Live video from outside after a cold start.** MediaMTX's start-up
  hook pushed the WebRTC address list before core existed, failed on the
  name lookup and never retried, so a fresh install or a full restart
  advertised only the LAN address and every remote viewer fell back to
  HLS until an admin re-saved the WebRTC page. Core now applies the list
  at its own start-up and retries until MediaMTX takes it, the hook
  retries, and the player always gets the server's resolved addresses,
  which a page opened on a domain name needs (#957).

- **A recorder added by address took another channel's sub stream.**
  Adding an NVR with its IP and credentials picked the smallest stream
  across every channel as the camera's sub stream, so detection could
  watch channel 9 while channel 1 was recorded. The sub stream now comes
  from the same channel as the main stream. A sub stream URL given on
  create (an import's recorder rows included) also gets the camera's
  login embedded, as the main URL always did; without it the sub path
  failed to authenticate while the main stream played.
- **The one-click app installer runs, and runs on Windows.** Its image
  asked Debian for a package that only Docker's own repository has, its
  entrypoint looked for `main.py` in the mounted checkout, and SQLAlchemy
  2.1 answered its plain `postgresql://` URL with a driver the image does
  not ship, so the container had never started anywhere. On Windows the
  overlay's `${PWD}:${PWD}` mount broke on the drive letter's colon and
  the daemon could not have mounted that path anyway: the checkout is now
  mounted where the Docker Desktop VM sees it, and `start.ps1` persists
  `COMPOSE_FILE` / `COMPOSE_PROFILES` to `.env` as `start.sh` does, so the
  installer's own `docker compose` sees the app services.

- **MediaMTX starts without a WebRTC host list.** Since it stopped
  advertising its own interfaces, an empty `MEDIAMTX_WEBRTC_HOSTS` made it
  refuse to start, which `start.ps1` (unlike `start.sh`) never set. Compose
  falls back to loopback, `start.ps1` sets the detected LAN IPs, and core
  pushes the real list at runtime as before.

- **Search by meaning can be switched on without editing .env, and the
  flag now starts the embedders.** `EVENTS_EMBED_ENRICHMENT=true` alone
  started nothing: only the qualcomm flavour added the `embeddings`
  profile itself, and the installer never asked, so on a CPU install
  semantic search was two hand edits away and search matched labels and
  plates only. `start.sh` and `start.ps1` now enable the `embeddings`
  profile wherever the flag is true, and both installers ask "Search by
  meaning?" on every install (default on where the embedder has the
  Qualcomm NPU, off on the CPU). The visit-description question moved
  out of the Camera Agent's block for the same reason: with the captioner
  in the apps overlay, a plain install that never answered it would have
  kept the example file's "true" and run the CPU captioner on every
  visit. Both questions are now asked on every install.

- **Enter at the network menu now means Simple, as the menu says.**
  On a box with several routable interfaces (WiFi beside a cable, a VPN
  such as Tailscale) `./start.sh up` asks how the network is set up. An
  empty answer was a hidden "skip for now": nginx bound to every
  interface, but no stream address or WebRTC hosts were written, so the
  stack came up with live view pointing at localhost and the menu asked
  again at every start — and an operator who pressed Enter expecting
  the default got a half-configured install with no error (the Ventuno Q
  handover install). Enter now takes Simple, the prompt shows `[1]`, and
  the three reads in that menu survive an end of input instead of
  killing the launcher under `set -e`. Typing `l` still means "later".

- **Visit descriptions no longer need the Camera Agent.** The captioner
  was defined in the agent's compose file, so an install without the
  agent had no captioner: the description flags described nothing, and
  Footage Search offered caption search it could not do (the Ventuno Q
  handover install, 2026-11-13; the only way out was installing the agent
  for its file). The captioner and its registration job now live in the
  apps overlay, which every stock install carries, and `start.sh` enables
  its `descriptions` profile on every `up` where either description flag
  is true. The agent still depends on it, so its file always brings the
  apps file. On the qualcomm flavour the captioner's NPU override moved
  with it, and the "nothing in this install runs it" warning now fires
  only when `OPENNVR_DEFAULT_APPS=off` keeps the apps file out.

- **Uninstall on a catalog card with one-click off showed a note and no
  command.** Disable then Uninstall ended at "One-click uninstall is
  disabled by your operator" with nothing to run — the install dialog
  had always shown its command, the installed card never had one. The
  card and the app's page now show the removal command with a Copy
  button, and say what a restart brings back (an app picked at install
  time, or one of the two default apps, comes back at the next
  `./start.sh up` until .env says otherwise). The reconciler says the
  same in its status message after a teardown.

- **The catalog's install commands recreated core and MediaMTX.** Every
  command named the two plain compose files with `-f`, which replaced
  the compose set `start.sh` persists in .env: Compose then saw core and
  MediaMTX with a different configuration and recreated them from the
  plain files, dropping the webcam and accelerator overlays (a Ventuno Q
  lost its USB webcam this way). The commands are now
  `docker compose up -d <id>` and `docker compose rm -s -f <id>`, run in
  the checkout, and the reconciler names no files either; the index
  validator enforces the new shape.

- **An edge update can pass its own check, and a rollback no longer ends as
  "failed".** The updater compared core's version string with the manifest's
  label, which an edge build (an untagged main commit) never matches, so every
  edge update rolled back; the commit decides now. A site taken over with
  `--adopt` was then verified against a manifest it never matched and
  reported as failed although it was up; that check is skipped for it. The
  check itself runs inside the running core container instead of a one-off
  `compose run` one, which Compose 2.24 can leave off the internal network.
  Sites on a hardware flavour (`-qualcomm`, `-intel`) are planned, fetched and
  proved on that flavour's image, not the plain one they do not run. What the
  check said is kept in `data/updates/verify-candidate.log` and shown on the
  Updates page under a failed or rolled-back run.
- **A camera behind a relay gets its substream.** Add Camera had no
  substream field (only the Edit form did), and discovery knew two routes:
  the device's ONVIF profiles and the Hikvision/Dahua URL conventions. A
  camera reached through a MediaMTX relay (the office camera on the
  Ventuno Q, `poe-cam1` with `poe-cam1-sub` served beside it) has no ONVIF
  and matches no convention, so core stored nothing and the detector
  decoded the 1080p main stream. Discovery now tries the MediaMTX-style
  `<path>-sub` sibling last, probed and stored only when it answers, and
  the Add Camera dialog carries the substream field with the reason a
  substream matters: detection runs on it instead of the full picture,
  around 5x less CPU per camera, while recording, live view and evidence
  keep the main stream.

- **A fresh install on a Qualcomm board with the NPU captioner pulls the
  right image.** Choosing `litertlm` in the installer left
  `CAPTION_ADAPTER_TAG` empty; the installer then pulled
  `litertlm-adapter:0.1.11`, a tag that does not exist (the NPU-only
  adapters are published only as `-qualcomm`), and the whole pull
  aborted. `start.sh` did not recover it either: its fill ran only when it
  was the one switching the captioner, and an adapter already set to
  `litertlm` was left with the empty tag. The installer now pins the
  `-qualcomm` tag where the choice is made, and the start script fills it
  whoever chose litertlm (an operator's own tag is never touched). Found
  on the first real fresh install of 0.1.11, Ventuno Q, 2026-11-13.
- **Live video over a second interface.** In the network question's
  Simple mode, MediaMTX advertised only the address shown in the UI URL
  as its WebRTC candidate, so a browser reaching the box over a VPN or a
  second NIC got a session and no picture ("deadline exceeded while
  waiting connection"). Simple mode now advertises every routable
  address; the browser keeps the one that answers.
- **The fake-camera guide no longer knocks the webcam overlay out.** Its
  hand-typed `docker compose … up -d fakecams` re-created MediaMTX from
  the plain image on an installed box, and the USB webcam died with
  "ffmpeg: executable file not found". The guide now adds the rig through
  `.env` and `./start.sh`, and says why.
- **A lockfile that pins the app SDK must match its version.** A test
  fails the PR; the agent's image build on `main` failed after the 0.12.0
  bump for exactly that.

## [0.1.11] — 2026-11-14

The Qualcomm NPU release. On the qualcomm flavour the detector, the captions (Gemma), the camera agent's LLM, the search embeddings (SigLIP 2 and a sentence model), speech to text (Whisper) and the plate reader all run on the Hexagon HTP, and a fresh install on a Dragonwing board starts with one setting: the flavour overlays are split per compose file so Compose 2.24 accepts a plain install, the tag the embedder fill finds is the tag asked for, and the discovery prober's Dockerfile reaches Docker intact. Detection boxes are on by default on every live picture. Search gained weighted fusion, synonyms and typo reading, a caption arm with its own model, voice search and a bounded re-rank, off by default. The workflow engine runs workflows and has an API. ANPR on a Qualcomm box: plate candidates at full resolution, consensus across looks, per-camera scan policy. USB webcams are cameras, served by MediaMTX on Linux; Add Camera finds ONVIF cameras by multicast. The camera agent serves OpenNVR Mirror. The dashboard shows the NPU and GPU beside CPU, memory and disk, and says when requests are queued. Adapter pins at `0.1.11` (`text_embed` on its own tag). App SDK 0.12.0 (`sdk-v0.12.0`).

Between the release candidate and the tag, the enrichment tier was
measured on the Ventuno Q and changed by the measurements: the governor
yields to the detector on a shared accelerator and counts only the work
it can defer; three or more descriptor questions go as one call; the
same frame is never described twice and a camera whose picture has
stopped changing is said so; visits and their enrichment are published
on the bus; the agent's live look and the Mirror's subtitle come from one
shared whole-frame description instead of their own model calls. One
idea — the caption and the attributes in one call — was built, measured
to cost caption words, and removed: no optimisation may lower the
quality of an answer. The update runner is installed with OpenNVR, and a
USB webcam on Windows goes live.

### Added

- **App SDK 0.12.0.** Publishes what `main` carried since 0.11.0: the
  typed `visit.enriched.v1` payload (`VisitEnriched`) and `face.recognized.v1`
  (`FaceRecognized`), `BestFrameClient.fetch_latest` for the pipeline's
  newest decoded frame, the workflow file validator
  (`opennvr_app_sdk.workflows.validate`) and the scaffold's use of it.
  Additive; nothing in 0.11.0 changes.

- **Add Camera → Discover finds ONVIF cameras by multicast.** Core runs on
  a Docker bridge, where WS-Discovery never reaches the LAN, so Discover
  could only sweep subnets address by address. The probe now runs where
  multicast works: on Linux a small `lan-probe` container on the host's
  network (`LAN_DISCOVERY=on`, the installer's default), with nothing to
  install; on Docker Desktop the host agent. One probe, every camera on the
  segment answers within seconds, with its name and model, and no subnet
  has to be configured; the sweep still covers routed subnets and the two
  merge by address. Replies are unauthenticated UDP and are treated so:
  bounded, cleaned, and never able to list a camera under another host.
  The request/answer handshake is a sequence number, not a comparison of
  two machines' clocks; the probe sets its multicast egress per interface
  and probes every up interface, letting the Camera LAN check decide.

- **USB webcams as cameras.** Add Camera → Manual → Webcam, two sources:
  this browser (WHIP, while the tab is open) and the OpenNVR server. On
  Linux the server path needs no install: `WEBCAMS=on` adds
  `docker-compose.webcams.yml`, MediaMTX gets the host's video devices and
  an ffmpeg, and a webcam camera's path runs its own capture (`runOnInit`,
  restarted on unplug/replug), with a `-sub` stream for detection like an
  IP camera. On macOS and Windows, where Docker Desktop cannot see USB, a
  small host agent (`./start.sh host-agent install`) streams the webcam and
  reports the machine's own CPU, memory, disk and temperatures. A webcam is
  `source_type = publisher`: recording, live view, playback, snapshots and
  detection read its path as for any camera. See docs/WEBCAM.md.

- **OpenNVR Mirror: the booth page.** The camera agent serves `/mirror`,
  a kiosk page for a show floor: live video full screen, Tier-0 boxes with
  label and confidence, one sentence about the scene every few seconds
  from the vision model, spoken through Piper, and a card per person
  (clothing, what they carry, an apparent age range) that follows their
  box. All on the box; nothing stored. The loop behind it (`mirror.py`)
  makes one model call at a time — a person nobody has described yet
  before a scene refresh, a scene refresh before re-describing someone —
  speaks only what is new, greets a newcomer, and stops itself when no
  page has been heard from for 45 s. Reuses the agent's WebRTC stream,
  `/updates` socket, vision path and voice, behind the same login.

- **A bounded LLM re-rank of the first page, off by default.** The
  captioner's model (Gemma on the Hexagon, through the litertlm adapter's
  OpenAI-shaped chat) reads the first N captions in one call and says
  which show what was asked; those move to the front in their fused
  order, nothing is dropped. One call, a few tokens, a hard timeout, one
  in flight at a time. Measured on the labelled eval (Ventuno Q,
  2026-11-11, N=10): the first prompt made it worse (MRR 0.762 → 0.731,
  the model said yes to nearly everything); the strict prompt shipped
  here gains a little (0.762 → 0.775, P@5 0.450 → 0.457) for a median
  234 ms a search — so `SEARCH_RERANK_TOP` defaults to 0 and a caller
  can ask per request with `?rerank=N`. `semantic.rerank` reports what
  was asked, kept and how long it took. (`server/services/search_rerank.py`,
  `server/routers/search.py`)

- **Voice search.** A microphone button in the search box: click, speak,
  click again, and the clip is transcribed on the box by the same
  speech-to-text adapter the camera agent uses (whisper on the Hexagon,
  Parakeet on the CPU), reached through KAI-C — nothing leaves the box,
  and the browser's own cloud speech recognition is not used. The
  transcript is read back as a typed query — number words to digits
  ("cam twenty three" → cam 23), spelled-out plates to one token
  ("k a zero one a b one two three four" → KA01AB1234), the "show me" of
  a spoken request dropped — and the box says what it changed under the
  field before searching exactly as if typed. `POST /api/v1/search/transcribe`
  (`audio_b64`, a short 16 kHz WAV the browser packs itself; 503
  `no-stt` with no adapter). The microphone needs a secure context
  (localhost or the HTTPS front); on plain http the button says so.
  (`server/services/search_voice.py`, `server/routers/search.py`,
  `app/src/lib/voiceCapture.ts`, `app/src/views/Search.tsx`)

- **Search's caption arm has its own model.** The caption arm compares a
  query with each visit's caption, text against text, and it was using
  the frame embedder's text tower for both — an image-text model that is
  a poor judge of that pair: on the Ventuno Q SigLIP2's text-to-text
  cosines for relevant and irrelevant caption/query pairs overlap
  (0.76–0.87 against 0.59–0.75, 2026-11-10), so no floor could separate a
  hit from noise. Core now looks for an adapter advertising `text_embed`
  (ai-adapter's new `text-embed` container: `BAAI/bge-small-en-v1.5`,
  384-d, MIT, CPU, a few milliseconds a caption — same compose profiles
  as the embedder) and sends caption vectors and the caption arm's query
  through it; the frame arm keeps the embed adapter. Without one, the
  embed adapter's text tower carries on as before. The store judges each
  kind against its own producer and size (a 384-d caption space beside a
  768-d frame space is the intended arrangement, not a "mixed store"),
  the re-embed walk counts stale rows per kind, the search routes pass a
  caption query vector of its own (`caption_query_vector` in
  `search_page`), and `SEARCH_CAPTION_MIN_SIMILARITY` now reaches the
  core container — at a default of 0.75, measured on the Ventuno Q's 805
  captions through the new adapter (a matching caption 0.75–0.83, the
  best unrelated one 0.57–0.74; `bench/ventuno-q-text-embed-2026-11-10.md`;
  37.6 ms a caption batched, 10 ms a query, on two ARM cores). A box
  with the old 0.22 written in `.env` must change it. (`server/services/embed_enrichment.py`,
  `embedding_store.py`, `search_service.py`, `routers/search.py`,
  `routers/app_platform.py`, `enrichment_backfill.py`,
  `docker-compose.apps.yml`, `config/tasks.yml`, `config/adapters_index.yml`)

- **Sweeping older visits is a switch in the Footage Search app, off by
  default.** Enrichment describes and embeds *new* visits as they happen;
  the backfill — the sweep of everything recorded before — used to be
  `EVENTS_ENRICHMENT_BACKFILL=true` in `.env`, and `./start.sh` turned it
  on by itself on the qualcomm flavour, so the Ventuno Q spent its first
  morning with embeddings on chewing through months of history nobody had
  asked for. Now the choice is **Apps → Footage Search → Configure →
  Backfill history**: on and saved, core sweeps older visits newest-first
  in the gaps when the box is idle (the same governor as before, #583);
  off, only new visits are described, and turning it off stops the sweep
  at the next pass with its place kept. The save applies at once (the
  config PUT drops the 30 s cache). The env flag remains as a force-on
  for headless installs; `./start.sh` no longer writes it. Operator
  messages that said "set EVENTS_ENRICHMENT_BACKFILL=true" now point at
  the switch. (`examples/footage-search`, `server/services/
  enrichment_backfill.py`, `server/routers/apps.py`, `start.sh`,
  `docs/ENRICHMENT.md`)

- **Search's embedding lane on the Qualcomm NPU.** On the qualcomm
  flavour the `embeddings` profile now runs SigLIP2 (`google/siglip2-
  base-patch16-224`, Apache-2.0, Qualcomm AI Hub's w8a16 export) on the
  Hexagon through ai-adapter's new `siglip_qnn` image in place of the CPU
  clip adapter — the same 768-dimensional image + text space, the same
  `embed` request and answer, the same port, so nothing else changes.
  `./start.sh` turns `EVENTS_EMBED_ENRICHMENT` on and adds the profile
  when the image exists (and puts both back on leaving the flavour); the
  compiled HTP graphs live in a volume so a recreate does not compile
  again; `SIGLIP_QNN_TEXT_PROVIDERS=CPUExecutionProvider` keeps the text
  tower on the CPU where its HTP build is too slow. The per-camera `embed`
  skill remains the operator's gate. This is what makes the frame arm
  and the caption-embedding arm of search (both already built) actually
  run on a Qualcomm box, where no embedder existed before.

- **Search reads a typo as the word it is one letter from, and says so.**
  "persn at the dok" used to fall through to the caption text and match
  nothing, silently. A word that is none of the box's own vocabulary — the
  class synonyms, the camera names, the people it knows, the colours and
  kinds its description skills write — and one letter off one of them is
  now read as that word (`difflib` over a few hundred words, no model, no
  database extension): `interpretation.corrections` carries
  `{"persn": "person"}`, the page shows "Read persn as person" with a
  *Search as typed* button, and `correct=false` searches the letters.
  Short words need a near-identical match and two equally close words are
  never guessed between. **Number plates match by OCR-equivalence class**:
  a plate typed from memory with an 8 for a B, an O for a 0, an I for a 1
  still finds the read, and a read that confused one of them is still
  found (O/Q/D→0, I/L→1, Z→2, S→5, G→6, B→8, on both sides). Still a
  substring match, so "1234" finds KA01AB1234.

- **Camera agent: `GET /turn-stats`, and footage review that captions only
  what changed.** `/turn-stats` reports what the last thousand turns cost
  in this process — p50/p95 wall time, LLM time and tool time by router
  tier, calls, failures and latency by tool, where answers came from, and
  the last few turns — from the traces the agent already keeps, so
  latency is readable without pulling an eval log off the box.
  `describe_window` fetches its five sample frames together and captions
  a frame only when the scene changed since the last captioned one (a
  32×18 grey-thumbnail difference): a one-hour window of an empty office
  cost five captions and 12 s on the Ventuno Q; it now costs one. The
  eval harness takes `--refresh-token` and exchanges it on a 401 so a run
  longer than the 30-minute access token finishes, and
  `tools/box_eval.sh` runs the live eval on the box as deployed, with
  `--cpu` to run it against the CPU brain and put the NPU settings back.

- **The camera agent knows about itself and the system: `list_standing`,
  `system_status`, `show_camera`.** "What alarms do I have?" used to be
  answered by arming another one (the words matched a standing request);
  `list_standing` reads back the armed alarms, the standing watches and the
  scheduled reports with their numbers, cameras and windows. "Is everything
  okay?", "is the gate recording?", "how much disk is left?" used to get a
  description of the live frame; `system_status` reads core's new
  `GET /api/v1/internal/camera-agent/status` — each camera's connectivity
  and observed recording state (the same derivation as the camera list's
  badge) and the recording disk against its purge floor — and names the
  offline or stalled cameras by their roles (Ventuno Q, 2026-11-09: camera
  23's recordings froze for hours while the agent could only describe the
  picture). "Show me the gate" switches the page's live view instead of
  captioning it. All three are read-only, viewer-safe, routed without the
  model (Tier 0), and in the stock Docker configs. The router also gained a
  golden set (`tests/test_router_golden.py`, 60 phrasings with the decision
  each must get) that found and fixed three misses: a roster question
  ("how many cameras do you have") was hinted to the people counter, "what
  happened in the last ten minutes" needed the number as a digit, and
  "any visitors last night" was not a camera question.

- **Attendly: classroom attendance as an OpenNVR application.** The
  attendance app that ran on AWS Rekognition and DynamoDB now runs beside
  OpenNVR the way the Camera Agent does — its own container
  (a signed image, `ghcr.io/open-nvr/attendly`; a first-party app whose
  source is not published — docs in `docs/apps/attendly.md`; a service in
  `docker-compose.apps.yml` and an App Catalog entry, profile `attendly`,
  port 9300), its own web UI, OpenNVR login, and a card in the
  App Catalog whose "Open app" opens that UI in a new tab. Rooms are OpenNVR
  cameras; frames come from core's snapshot path; detection and recognition
  go through KAI-C to the InsightFace adapter, which the profile starts.
  Enrol students by photo or webcam, plan rooms, courses and a weekly
  timetable; each class takes recognition snapshots that finalise into a
  PRESENT/ABSENT roster. The installer lists it next to the Camera Agent.
  It also runs the campus's flap barriers and staff attendance: students
  enrol as day scholars or hostlers of a block, and a *hostel* gate admits
  only that block's hostlers; a *mess* gate admits a student once per meal
  against the day's meal bookings (booked on the page, by CSV, or by the
  existing booking system through `POST /meals/bookings`); departments are
  a camera plus a working window whose first and last sightings of each
  staff member are the day's check-in and check-out. Gate decisions are
  published as `access.decided.v1`, so the gate-controller app drives the
  barriers exactly as it does for the licence-plate app. A gate with no
  barrier runs in monitor mode: each student seen is logged as in or out,
  a who-is-in list is kept per block, and an OpenNVR alert names them
  (`hostel_in`, `hostel_out`, `gate_denied`, `mess_served`).
  Review fixes (#798): the last slot of every class is counted
  (finalisation waits a grace period and reruns when the worker exits);
  a slot the camera could not be watched in counts against nobody and a
  class with none finalises as "Not watched" instead of all-absent;
  attendance rows are looked up by class and student rather than a
  31-bit hash that let two classes overwrite each other; a student may
  be enrolled in several course/section pairs; the 100-student limit is
  off unless configured; the overlay defaults to Asia/Kolkata as the
  README says; and slash-less `POST`/`PUT` calls from the UI (creating a
  course) are redirected instead of answered 405. Attendly is a regular
  catalog app: a service in `docker-compose.apps.yml` with an
  `apps_index.yml` entry, so the installer's app menu and the App
  Catalog's Install button both offer it; its contract surface rides the
  SDK's `ContractApp`; and a browser refresh on a UI page whose path
  shares an API prefix (`/attendance`, `/gates`…) serves the page.
  From PR #791 and ai-adapter#81: Attendly runs its own InsightFace
  instance (`insightface_attendly`, own face database and queue, detector
  at 1280), uses `face_identify` when the adapter answers it (one call
  per frame, a margin against the runner-up) with detect-then-crop as
  the fallback, and gives the adapter codes only, never names. Marks:
  LATE after a grace, a person's corrections (with EXCUSED and a note)
  that survive a recompute, a coverage floor, a frozen roster, call-off
  and restore, one-off classes, an evidence frame per slot, and a class
  review on the Attendance page. Enrolment: consent first, the webcam
  that takes the photos itself with on-screen and spoken guidance and a
  duplicate told at the first photo, a picture per student, consent
  withdrawal that deletes the faces, and erasure. A Report page:
  student × class with totals and a rate, Excel and CSV.

- **`STT_ADAPTER=whisper_qnn`: the camera agent's speech to text on the
  Hexagon NPU (opt-in).** On a Qualcomm board the qualcomm flavour turns
  that one word into the image, module, tag and provider the
  `whisper-adapter` service needs for ai-adapter's new `whisper_qnn`
  (Whisper-Small w8a16 as Qualcomm's QNN context binaries for the
  QCS8275), lends it the DSP, groups and fastrpc libraries the detector
  gets, and puts parakeet back when the flavour is left or the image is
  not available. Parakeet stays the default: the NPU adapter is built
  and unit-tested but not yet measured against it on the Ventuno Q, and
  nothing here changes a box that did not ask.

- **Search compares the question with what each caption means, not only
  with its words.** "Man in a blue kurta" found nothing when the captioner
  had written "person wearing a light blue tunic": the word arm needs the
  exact term and the frame arm sees pixels, not phrasing. With
  `EVENTS_EMBED_ENRICHMENT` on, each caption (plus its projected attribute
  words) is now put through the embedding model's text tower the moment it
  lands — and from the backfill for captions written earlier — and stored
  as the visit's `caption` vector beside its `image` vector
  (`event_embeddings.kind`, migration `b3c9e5f7a1d2`; existing rows are
  `image`). Search ranks the query vector against those caption vectors as
  a third arm, floored by `SEARCH_CAPTION_MIN_SIMILARITY` (0.22, same
  scale as the image floor), and fuses it with the word and frame arms by
  the same RRF. The response's `semantic` block lists every arm that ran
  with its count, `added_by_caption` says how many results only this arm
  found, and `semantic.caption` carries the arm's own scan and floor
  numbers. A visit with no caption vector is skipped by this arm, not
  scored as zero; an empty caption is never embedded; a failed embedding
  never costs the caption; a model change re-embeds caption vectors with
  the frame vectors. The text tower is SigLIP's, trained to align with
  images rather than with other sentences, so this is the cheap option
  (no second model) and not a sentence encoder.

- **The detect-pipeline says where a dropped frame's time went.** The
  capacity warning ("N of M decoded frames were never detected on") now
  ends with the window's per-frame split: waited for the next frame, in
  the detection stages, after them (publish, gate, evidence, stores). The
  last two are exported as `tier0_stage_latency_seconds{stage="wait"|"post"}`
  beside the existing stages. On the Ventuno Q (2026-11-09) camera 23
  dropped a quarter of its frames in some minutes while its detector took
  40 ms and the stage timers summed to 4 ms; nothing said where the other
  200 ms per frame was.

- **Core alarms when a camera records segments that hold no video.** On the
  Ventuno Q (2026-11-09) a camera's RTP clock wrapped and the relay in front
  of it clamped every timestamp, so MediaMTX closed a 50 MB segment every
  seven minutes with 0.07 s of playable video in it — segments kept arriving,
  the recording watchdog stayed quiet, and hours of footage were garbage. The
  segment-complete hook now judges each closed segment by bytes against
  duration (`services/segment_health.py`: an implied bitrate no camera can
  produce, or a segment far shorter than configured yet heavy for its length)
  and raises a `recording_degraded` camera event, cleared by the first healthy
  segment; it is stored, published and shown exactly like `recording_stalled`
  (Alerts view, toast, not an alarm on tour). Tails written at stop or
  reconnect are too small to be judged and never alarm.

- **The camera agent's demo talks over the streaming pipeline.** Talk
  mode now streams the microphone to `/ws` (16 kHz PCM from an
  AudioWorklet) and plays each sentence as it is synthesised, so the first
  words come back while the rest of the answer is still being made and
  you can talk over it; the pipeline's Silero VAD plus Smart Turn v3
  decide when you have finished (silence fallback 1.0 s, was 2.0) instead
  of the page's 0.9 s volume timer. The pipeline sends the transcript,
  each spoken sentence, the turn state and interruptions as JSON beside
  the audio (`StreamEvents`, `RawPcmSerializer`), and the streaming LLM
  service answers with the agent's own turn — router, forced grounding,
  window fit, backup model, reply guards — instead of a separate loop.
  "Turn by turn" (record, then answer) stays as a setting and is the
  fallback where AudioWorklet is missing.

- **The camera agent keeps answering when its NPU brain is away.** With
  `llm_provider: openai` and a `llm_fallback_url` (an Ollama), a connection
  refused, a timeout or a 5xx from the endpoint (the adapter restarting, its
  model reloading) sends the same request to the fallback model, slower,
  with one spoken notice per episode ("I'm on my slower backup model for
  now"); the primary is tried again every minute and taken back when it
  answers; `/health` reports the episode (`llm_degraded`, and the LLM
  check says which model is answering). A bad request is not an outage and
  fails as before; with no fallback configured nothing changes. The
  qualcomm fill points the fallback at the host Ollama when `.env` names
  one (`LLM_FALLBACK_URL` from `OLLAMA_EXTERNAL_URL`, `LLM_FALLBACK_MODEL`).

- **People descriptions come on with the NPU captioner.** On the qualcomm
  flavour `start.sh` now also fills `EVENTS_DESCRIPTOR_PEOPLE=true` when
  it puts the captioner on the Hexagon, the same way as captions and
  vehicle descriptors: filled at the switch, an operator's own value never
  touched, reset to false on leaving the flavour. A person visit then costs
  two extra questions to the captioner (top clothing, carrying), a second
  or two of NPU on an image it already holds, and "person in a blue kurta"
  becomes an exact claim instead of only a caption word. On the CPU the
  same questions are tens of seconds each, so the default there stays
  false. `.env.example` says what it records and where.

- **The camera agent's live look is a memory read, not an RTSP session.**
  detect-pipeline keeps the newest frame each camera's worker decoded and
  serves it at `/latest_frame?camera=&max_age=` (JPEG, `X-Frame-Age-Seconds`;
  404 when nothing is fresher than `max_age`, default 3 s). The SDK gains
  `make_latest_frame_fetch`, and the agent's frame cache asks it before the
  camera's own frame source, falling back to that source when the pipeline
  has nothing fresh. Measured on a Ventuno Q (the 32-case eval, 2026-11-08):
  a live look cost 5.6–6.2 s, of which the RTSP grab was all but the
  detector's 0.1 s and the answer's 0.5 s.

- **The camera agent's LLM runs on the NPU on the qualcomm flavour.** The
  litertlm caption adapter answers `/v1/chat/completions` on the same
  Gemma engine (ai-adapter #83), and `start.sh` points the agent at it:
  `LLM_PROVIDER=openai`, `LLM_BASE_URL=http://caption-adapter:9006`,
  `LLM_MODEL`, `LLM_WINDOW_TOKENS=4096`, the pre-warm back on (seconds on
  the NPU), the bundled Ollama skipped; leaving the flavour resets them,
  an operator's own provider is kept. Measured on a Ventuno Q with the
  agent's real prompt: 10 of 10 right tool choices on its evaluation
  questions at 0.8–2.0 s a turn, against 20–25 s for granite4:micro on
  the CPU (`bench/ventuno-q-npu-agent-llm-2026-11-07.md`). The same
  `.env` keys put the agent on any OpenAI-compatible endpoint. New
  `llm_window_tokens` (agent config): a window the runtime cannot grow
  — the bundle's 4,096 tokens hold the system prompt and thirteen of the
  fourteen schemas, or seven and eight turns of history — so each turn
  sends only the tool schemas the question is likely to need (the
  router's hint first, then what the words point at, then a fixed
  priority) and the newest history, whole pairs, two turns at least; a
  prompt the runtime still refuses mid-turn is retried without history,
  then with three tools. `/health` probes an OpenAI-compatible endpoint's
  `/v1/models` instead of reporting it unprobed.

- **The dashboard shows the NPU and the GPU beside CPU, memory and disk.**
  The host monitor's sample carries `accelerators`: the device the
  detector runs on (from its own backend gauge: Hexagon, Intel NPU or
  GPU, CUDA) and how busy it is, as the share of the sample window its
  users spent computing, from the inference time the detector and KAI-C
  already report, per user (detector, captioner, the ONNX adapters on the
  qualcomm flavour). Most boards expose no utilisation counter a
  container can read, so the number is labelled as an inference-time
  share; where Intel's NPU driver exports its busy counter that is used
  and labelled sysfs. The trend chart gains NPU and GPU lines when the
  box has one in use, the vitals card a tile with the users, and the
  history keeps `npu_percent` and `gpu_percent`.

- **Ask a person, and the gate opens on a person's word.** A workflow's
  Ask a person step creates an approval (`workflow_approvals`) and the run
  waits; `GET /api/v1/approvals` and `POST /api/v1/approvals/{id}` (#773,
  `workflows.approve` and the run's camera) answer it, and the run carries
  on down that reply's path, after a restart too. A timeout takes the
  `no_answer` path, never a reply's; Test asks nobody and takes the
  default. The `app` action calls an installed app's action as the person
  who answered, audited as the workflow's (the Gate concierge's
  `open_now`), and `notify` puts a message in the inbox for `who`.

- **The workflow engine runs workflows.** An app's alert starts every
  On or Test workflow it triggers (`when: alert`), after the file's `if:`
  guards and its limits (cooldown, one at a time, per hour, AI per hour);
  the run walks its steps and records each one: If, For each, the AI step
  (Look sees the alert's picture, shrunk with ffmpeg; the model is
  `WORKFLOWS_LLM_URL` / `WORKFLOWS_LLM_MODEL`, loaded at start so the first
  alert does not run out of time), and the actions `log`, `alert` (into the
  inbox as the workflow, AI-decided `high` capped at `medium`), `site_mode`
  and `wait`. Test records every action as "would have". A workflow never
  triggers on a workflow's alert; a run a restart interrupted is marked
  failed, not redone. Ask a person, app actions and `notify` are recorded
  as "not available yet" until approvals land.

- **Captions on the Qualcomm NPU.** The qualcomm flavour now runs the
  captioner on the Hexagon too: `start.sh` fills `CAPTION_ADAPTER=litertlm`
  (ai-adapter's new LiteRT-LM adapter: Gemma 4 E2B compiled for the
  QCS8275) and the `-qualcomm` image tag when `.env` still named a CPU
  captioner with no tag of its own, the overlay lends the service the DSP
  and two volumes (the 2.7 GB model, downloaded once from Hugging Face;
  Qualcomm's runtime libraries, fetched once), and the installer suggests
  it and defaults visit descriptions on there. Measured on a Ventuno Q
  (2026-11-05): 2.5 s a photo warm, 4.3 s cold, the detector sharing the
  NPU 38 → 44 ms an inference. Why: a Search "describe" on the field box
  went to qwen3-vl 2B through Ollama on the ARM cores — 60–90 s a photo
  against a 30 s deadline, so every caption was computed, discarded and
  requested again, and the box sat at 100 % CPU. Moving the flavour back
  to cpu resets the pick to moondream.

- **The workflows API (#773).** `workflows` and `workflow_versions`
  tables, the permissions `workflows.view`, `.manage` and `.approve`
  (granted on upgrade to the roles RFC #620 names, through `cameras.view`
  and `cameras.manage`), and `/api/v1/workflows`: list, save a file (checked
  by the SDK's validator against this site; `422` with each error at its
  key), every save a new version, Off / Test / On, three templates (Gate
  concierge, Safety gear check, Night intrusion triage), and a workflow's
  runs, step by step with an AI step's calls. New workflows start in Test;
  only an admin turns On one that moves things, and a new version whose AI
  steps changed goes back to Test.

- **The escalation proposal: weak evidence on the sub stream → detect on
  the main stream, by consent.** Every posted visit now says where its crop
  came from (sub-sized fallback, keyframe path, or the recording) and how
  big the subject was on the detect frame. Core reads a day of those per
  camera: when fewer than half the visits got a full-resolution crop, or
  more than half had a subject under 48 px, over at least 20 visits, the
  camera gets a proposal — a badge on the Cameras page and a card in
  Settings → Detection with the numbers and the cost. Accept switches that
  camera's detection to the main stream (the other overrides untouched, the
  previous choice remembered); Not now puts it away for 7 days and it is
  looked at again after; Reset puts the previous setting back. A week after
  accepting, the badge asks for a review. `GET/POST
  /api/v1/cameras/{id}/escalation[/accept|/dismiss|/reset]`, audited;
  thresholds via `OPENNVR_ESCALATION_*`. The adapters page's evidence badge
  now counts recording crops as full-resolution.

- **Best frame: a blur veto.** A candidate much blurrier than the current
  best (sharpness under `DETECT_BEST_FRAME_BLUR_VETO` = 0.5 of it, measured
  at one scale so a subject walking closer is not mistaken for a softer one)
  no longer wins on score or area alone. The recording is asked for the best
  frame's moment, so the pick decides how sharp the evidence is.
  `tier0_best_frame_blur_vetoes_total` counts refusals.

- **Plate candidates at full resolution.** A plate candidate cut at the
  moment the recording was asked for takes that result's full-resolution
  pixels (same frame, same score, same order), so the OCR looks come from
  the main stream. `tier0_plate_candidates_upgraded_total` counts them.

- **Evidence of the moment, fetched from the recording.** The nearest
  decoded keyframe was a GOP older than its stamp (ffmpeg holds one frame
  in its output path; with keyframes only, the next keyframe releases it),
  so main-stream crops of a moving subject were of where it *was* and the
  guard refused most of them. The pipeline now asks MediaMTX's playback
  server for the main-stream frames around the detect frame's time once a
  track's best crop improves, decodes that one clip, keeps the frame that
  matches the detect crop, and gives it to the live track or to the visit
  held for it (`DETECT_EVIDENCE_PLAYBACK`, `DETECT_EVIDENCE_HOLD_S`,
  `DETECT_EVIDENCE_FETCH_MIN_INTERVAL_S`, `DETECT_EVIDENCE_FETCH_PARALLEL`;
  core adds `playback_url` to the camera listing). Costs are metered per
  camera (`tier0_evidence_fetch_total{outcome}`, fetch and decode seconds,
  visits held). Keyframe evidence remains the synchronous fallback.

- **The evidence crop-match guard, measured and tightened.** Refusals are
  split by reason (`tier0_evidence_refused_total{reason}`: `low_corr`, the
  main crop does not look like the detect crop; `flat_main`, the sub saw a
  textured subject where the main shows a blank — which the old rule
  accepted as undecidable), every attempt's score and main-to-detect time
  gap go to histograms (`tier0_evidence_match_score`,
  `tier0_evidence_skew_seconds`), and a reference similarity against the
  scene a few seconds earlier is recorded for the rule to come.
  `DETECT_EVIDENCE_DEBUG_DIR` writes each attempt's crops and numbers;
  `tools/evidence_guard_report.py` reads a dump back: outcome split, score
  and gap distributions, what each floor would refuse, a contact sheet.

- **Per-camera detect stream, with a floor on the sub stream.** Detection
  settings gain *Detect on*: `auto` (default), `sub` or `main`. `main`
  detects on the full-resolution stream, with full-resolution evidence
  from the same frame, at full decode cost — the per-camera switch that
  lets the two approaches be compared on one scene and the instant
  fallback when sub-stream detection is not enough. On `auto` a sub stream
  shorter than `DETECT_SUB_MIN_HEIGHT` (480 px; a 352x288 "D1" sub shows a
  person at 10 m as ~15 px, below what the detector resolves) makes the
  camera detect on its main stream instead; `sub` pins the sub regardless.
  The pipeline reports which stream it detects on and why
  (`tier0_detect_on_main{camera}`), the AI Adapters page shows it, and the
  camera acceptance suite applies the same floor.

- **`opennvr_app_sdk.workflows.validate`: the whole workflow file,
  `workflow: v1`.** The check the engine, the builder and outside tools
  share (RFC #620): the trigger, the guards, every step and path, with
  each problem at its key (`then[0].ai.rules`). It enforces the safety
  rule (an action that moves things only after a person's reply or a plain
  rule, never straight under an AI outcome or a timeout), refuses
  AI-decided critical alerts, catches YAML's unquoted `Yes`, requires
  cameras by role, and resolves skills, apps, webhooks and lists against
  the site when given. `Report.needs` lists what a file uses.

- **Acceptance suites** (`tools/acceptance.py`, docs/ACCEPTANCE.md): scored,
  on-demand, customer-runnable checks for a new box (`hardware`: detector
  backend really accelerated, detector latency as cameras-at-DETECT_FPS,
  software decode cost per stream, CPU/thermal/memory/fps over a live
  window) and for a new camera model (`camera`: streams and sub-stream
  fit, keyframe interval against the keyframe-evidence limit, main/sub
  field-of-view agreement, the motion gate replayed on a still scene with
  a burned-in-clock finder that prints the mask polygon, and the
  pipeline's own counters for that camera: feed restarts, gate share,
  evidence crops refused). Each check is pass/warn/fail with the number
  beside it, unknown never passes, grade A–F; reports land in
  `acceptance-reports/` without credentials. Not CI: the measurements need
  the real hardware or camera.

- **Per-camera detection settings and object filters** (Settings →
  Camera-Config → Detection). The detect-pipeline's `DETECT_*` knobs were
  one value for every camera; a camera can now override the analysis fps,
  the motion gate (on/off, threshold, smallest motion area), the score a
  track needs to start and the stationary re-check interval, and carry
  per-label **object filters** — a detection is dropped when its box is
  too small or too large for that camera (fractions of the frame, so the
  same numbers hold on the substream and the main stream), the wrong
  width/height ratio, or below a score. Empty = inherit the system value,
  so nothing changes for cameras with no overrides. Stored on the camera
  (`/cameras/{id}/detection-settings`, audited), delivered to the pipeline
  as `detection` in the sources listing, picked up on the next reconcile
  tick; `tier0_object_filtered_total{camera}` counts what the filters
  dropped.

- **Keyframe-only main-stream evidence** (`DETECT_EVIDENCE_DECODE=nokey`).
  With detection on the substream, the main decode while something is in
  front of the camera was the remaining cost on a CPU-only box. The new
  mode decodes only the main stream's keyframes (the `-skip_frame nokey`
  adaptive idle already uses, measured at roughly a tenth of a full
  decode) at the price of a crop up to half a GOP from the detect frame;
  the skew window is widened to at least 2 s so lookups still hit, and the
  `fps` filter is left out so a keyframe is never duplicated and stamped
  as fresh. Default stays `full`.

- **Keyframe evidence guarded against the wrong moment and the wrong
  place.** A crop cut from a main-stream keyframe can be up to a GOP old,
  and on a long-GOP camera a walking person has left the box by then —
  the Frigate objection to mixing two streams. The pipeline now measures
  each camera's keyframe interval and switches that camera to full decode
  by itself above `DETECT_EVIDENCE_NOKEY_MAX_GOP_S` (2 s; "smart codec"
  cameras run to tens of seconds), and compares every main crop with the
  detect crop of the same box before using it (`DETECT_EVIDENCE_MATCH_MIN`,
  Pearson 0.5 — the same place on the two streams measured 0.83–1.00, a
  shifted one under 0.5), keeping the detect crop otherwise. Refusals are
  `tier0_evidence_mismatch_total`; the measured GOP and decode mode are
  `tier0_evidence_gop_seconds` / `tier0_evidence_keyframes_only`; core's
  tier0 metrics carry a per-camera `evidence` block and the AI Adapters
  page flags a camera whose evidence is going low-res.

- **Motion masks and object masks per camera** (Settings → Camera-Config →
  Masks). A motion mask is a polygon under which nothing counts as motion
  — a clock burned into the picture, a tree in the wind, a road at the
  edge of the frame — so it never wakes the object detector and a camera
  with a ticking OSD clock can finally idle between visitors (the docs used
  to say "disable the overlay in the camera"). An object mask drops a
  detection standing inside it (the bottom-centre of its box) before it can
  start a track — the TV screen, the poster, the cars parked across the
  street — optionally for some labels only. Both are drawn on a live
  snapshot like zones, stored in `camera_masks`
  (`/cameras/{id}/masks`), delivered to the detect-pipeline in the
  camera-agent sources listing as `motion_masks` / `object_masks`, and
  picked up on the next reconcile tick. `tier0_object_masked_total{camera}`
  counts what the object masks dropped. Recording is never affected.

- **`./start.sh prune`** removes image tags from earlier releases (every tag
  of the release in `.env` is kept, in every flavour, plus the weights images
  and anything a container still references) and dangling layers. An upgrade
  pulled the new tags next to the old and nothing removed the old; a 55 GB
  eMMC held 23 GB of images, nine of them unreachable.

- **Disk-space preflight in `start.sh`.** Below 8 GB free where the images
  land is a warning, below 2 GB an error, both naming `prune`. A full disk
  was the failure that left half a stack behind: a model pull died with "no
  space left on device", four containers stayed in Created, and every health
  check read green around the hole.

- **A Detection chip on the dashboard's health bar.** The detect-pipeline
  sat in Created for an hour on a test box while every chip read green,
  and later ran on CPU after being rebuilt without its NPU while the bar
  said the same. The bar now asks core's Tier-0 scrape: unreachable is an
  outage (alarms, apps and search ride on it), no frames is a warning,
  and an accelerator requested but not in use shows **CPU fallback**; a
  healthy pipeline reads `16/16 · NPU`. The scrape (`/ai-models/tier0-metrics`)
  gains a `backend` block with the request, the effective providers and
  `fallback`.

- **Detect on the substream, keep the evidence from the main stream.**
  Tier-0 already detects on a camera's low-res substream when one is
  stored (the ~5-10x decode saving), at the price of every crop, scene,
  plate candidate and Tier-1 escalation being cut from the same 640x360
  frame. The detect-pipeline now runs a second ffmpeg on the camera's MAIN
  stream only while something is in front of the camera and cuts its
  evidence from the main frame captured at the same moment as the detect
  frame (`evidence.py`; a main frame further than
  `DETECT_EVIDENCE_MAX_SKEW_S` away is refused and the detect crop kept).
  Core offers the main tap as `evidence_url` beside a sub `frame_url`;
  `DETECT_EVIDENCE_STREAM=detect` restores the old behaviour.
  `tier0_evidence_crops_total{source}` and `tier0_evidence_active` show
  what each camera's evidence came from. A camera moving between the main
  and sub taps (an operator storing a substream URL) now restarts its
  worker on the next reconcile tick instead of on its next ffmpeg respawn.
  The fake-camera rig can publish a `<name>-sub` substream per clip
  (`FAKECAM_SUBSTREAM=360`), which `register_fake_cameras.py` stores as the
  camera's `substream_url`, so the whole path is testable without a camera.

- **A camera's substream is found and verified when the camera is added.**
  Tier-0 only detects on a STORED substream, and a camera added with its
  main URL had none unless somebody typed it. On creation core now tries
  the device's own ONVIF sub profile, then the vendor-convention URL
  (Hikvision/Uniview `/102`, Dahua/CP Plus `subtype=1`), probes each with
  ffprobe and stores the first that answers (`services/substream_discovery.py`).
  A guess the camera refuses is never stored; a device-reported sub that
  could not be checked is, because the pipeline falls back to the main
  stream if it turns out dead. The same runs when a camera's main URL or
  credentials are edited and no substream is stored, and once per startup
  for every active camera still without one (`services/substream_sweep.py`,
  background, three at a time, trust-zone hosts only), with the `-sub`
  path provisioned on each hit — so an existing install converges on
  substream detection without anyone revisiting its cameras. Same on every
  hardware flavour: a CPU, Qualcomm or Pi box detects on the cheap stream
  from the first minute; an Intel or NVIDIA box with hardware decode keeps
  the main stream by the existing `auto` tap policy.

- **`opennvr-app ai try`: a workflow's Look step on your own pictures.**
  Write the step as it goes in a workflow file, point it at snapshots and
  a local model, and see each decision, the facts, the rule that fired,
  the reason and the seconds, before any engine or workflow UI exists.
  Checked and run by the same code the engine uses; pictures shrunk to
  768 px first when Pillow is installed. For the next SDK release.

### Changed

- **Detection boxes are on by default on every live picture.** The Live
  view, the dashboard's live wall, the camera peek, the tour, the guard-scan
  panel, the camera agent's camera screen and the Mirror all draw boxes
  unless the viewer turns them off; the Live view's toggle governs the web
  app's pages, the agent page keeps its own switch. A page without a live
  player (the ANPR register shows the read's photo) is unchanged.

- **Camera agent: the chat is the conversation; events stay in Activity.**
  A watch hit or an app alert (a plate read, an occupancy change) used to be
  posted into the transcript as an agent message as well as listed in the
  Activity feed. It now chimes, is spoken under the site's policy, and
  appears once, in Activity, with its camera and time.

- **Detections are drawn on every live picture, under one switch.** The
  dashboard's live wall, the camera peek and the tour now carry the same
  box overlay as the Live view, following the Live view's per-browser
  preference (on unless turned off there).

- **Voice search looks and behaves like voice search.** The first cut was
  a small pulsing icon, which read as nothing happening. Now, while
  listening, the whole field glows in the accent colour, live level bars
  driven by the microphone replace the search icon, the placeholder
  says "Listening…", the words appear in the field as they are heard
  (an interim transcription of the clip so far every two seconds, grey
  until final) and the one button on the right becomes a large accent
  **Search**. Listening ends on that click, on Escape (cancel), or by
  itself after 1.8 s of quiet once something was said (the end-pointing
  phones use), with a 20 s cap; then the read-back query runs and the
  button returns to the microphone. (`app/src/views/Search.tsx`,
  `app/src/lib/voiceCapture.ts`)

- **Search's fusion is weighted, and the frame floor is 0.12.** The
  labelled eval's sweep over the Ventuno Q's visits (bench/ventuno-q-
  text-embed-2026-11-10.md) found the frame arm at its 0.08 floor was
  the arm costing precision, and that two vector arms with a full vote
  each could agree on a near-miss and outvote the words that named the
  thing. Reciprocal-rank fusion now takes a vote per arm
  (`SEARCH_TEXT_ARM_WEIGHT` 1, `SEARCH_VECTOR_ARM_WEIGHT` 1,
  `SEARCH_CAPTION_ARM_WEIGHT` 0.5) and `SEARCH_VECTOR_MIN_SIMILARITY`
  defaults to 0.12 (the bottom of the measured match band): MRR 0.755 →
  0.815, hit@5 0.857 → 0.893, P@5 0.486 → 0.536 offline. The app
  platform's search now applies the same floors and votes as the
  operator route. A box with 0.08 written in `.env` should change it.
  (`server/services/search_service.py`, `server/routers/search.py`,
  `server/routers/app_platform.py`, `server/core/config.py`)

- **The enrichment backfill is opportunistic, not a batch job.** The
  morning embeddings came on the Ventuno Q it swept history at full tilt
  — captions, descriptions and vectors for 14,000 old visits — and held
  the NPU at 100 % while the operator was talking to the camera agent and
  searching. Two things changed. After each visit the backfill now rests
  for as long as that visit cost in the adapters (times
  `(1-share)/share`; `EVENTS_ENRICHMENT_BACKFILL_SHARE`, default 0.5, so
  history takes at most half the clock), and it stands aside for people:
  a search, or a camera-agent turn (the agent now tells core, one beacon
  per turn, through a new internal route), holds it for
  `EVENTS_ENRICHMENT_BACKFILL_INTERACTIVE_HOLD_S` (default 90 s) after the
  last one. The CPU, slow-call, breaker and clock-window rules are
  unchanged; "holding — someone is using the box" is the new log line.

- **`STT_ADAPTER=auto` is the default, and on a Qualcomm board it is the
  NPU.** Measured on a Ventuno Q (`bench/ventuno-q-stt-2026-11-09.md`):
  the `whisper_qnn` adapter answers in 361 ms an utterance against
  parakeet's 774 ms on the same box's ARM cores, with the same accuracy on
  clean speech and a no-speech probability that drops silence and noise
  clips parakeet transcribes as words. `auto` resolves on every start —
  whisper_qnn where the board is Qualcomm and the NPU image is available,
  parakeet everywhere else — and start.sh now writes the derived image and
  module for every flavour, so the word itself never reaches compose. An
  explicit `STT_ADAPTER=parakeet` in an existing `.env` is kept as typed.

- **The camera agent no longer says "Let me check the office camera"
  before answering.** Thinking aloud (`thinking_aloud`, fillers.py) is off
  by default. It was built for the CPU-only box, where a tool turn took
  5–10 s and the silence needed filling; on the NPU the answer lands in a
  second or two and the line arrived as an unexpected extra reply right
  before the real one (morning test, 2026-11-09). The feature stays for
  slow boxes: `thinking_aloud: true` in the agent config brings it back.

- **Disk rotation instead of a purge that empties the box.** The free-space
  floor now defaults to 2 GB, or 2 % of the recordings volume if that is
  more (it used to be off, and installs that had set 10 GB on a small disk
  could never reach it: core deleted every recording and every event photo,
  forever). Below the floor core rotates: the oldest recordings go, oldest
  first, in steps of a quarter of the floor rather than a flat 5 GB, and
  recording never stops. Event photos are never deleted for space. While
  rotation is on the dashboard says so, with the effective retention in
  hours; when the floor cannot be reached even with no recordings left, it
  says the disk is full of other data and by how much. The setting now
  shows what "automatic" means on this disk; 0 turns rotation off.

- **Smart Doorbell: `min_face_px` defaults to 100 (was 40), and a name is
  a vote.** The frames are the camera's main stream, so 100 px is a face
  within a few metres of the door; below it a miss says distance, not
  stranger (a match is never gated by size). Each matching frame now adds
  its similarity, weighted by face size, to that person's tally; the new
  `min_match_reads` (default 1, so the first match still decides at once)
  is how many matching frames a name needs. With 2, a lone match is
  recorded as unclear, leaning to that name, and the next match upgrades it.

- **`DETECT_EVIDENCE_HOLD_S` defaults to 6 s** (was 3). A result from the
  recording takes the freshness wait, its turn behind the fetch interval
  and the decode, about 4 s at worst; with a 3 s hold four crops in one
  walk-through arrived after their visit had gone. Holds that run out are
  now counted (`tier0_evidence_visits_hold_expired_total`).

- **Evidence from the recording asks for the right moment.** A detect
  frame's stamp is later than the recorder's clock for the same picture by
  the sub stream's own path (measured: median 0.56 s on a CP Plus through
  the Qualcomm box), so the fetched clip was centred half a second late
  and a walking subject's best candidate sat at the edge of the window.
  The request now subtracts `DETECT_EVIDENCE_STAMP_LEAD_S` (0.5 s), each
  camera calibrates its own lead from the frames it accepts
  (`tier0_evidence_stamp_lead_seconds`), and the candidate window is
  ±0.5 s.

- **Evidence from the recording, measured and trimmed.** Two more counters
  say whether the visit hold is long enough (`tier0_evidence_visits_patched_total`,
  `tier0_evidence_results_late_total`); the guard histograms and the debug
  dump carry a `source` label so the keyframe and recording paths can be
  compared on one walk-through; the fetched clip is short (the recorder
  serves from the keyframe before it anyway) and decoded with four threads
  and the fast flags — about 0.65 s instead of 1.1 s per request on the
  Qualcomm box.

- **`DETECT_FPS` defaults to 5** (was 2), Frigate's default and what the
  tracker, the motion gate and the plate reader were tuned against: a
  person is seen sooner, a fast subject keeps its track, plates get more
  reads. The per-camera *Frames analysed per second* override is
  unchanged, so a quiet indoor camera can still run at 2, and a CPU-only
  box short of headroom can set `DETECT_FPS=2` system-wide as before. The
  frame-counted dials keep their values and get shorter in seconds: the
  motion calibration deadline (150 frames) is now ~30 s, the stationary
  re-check (50 frames) ~10 s. The detector-latency check in the hardware
  acceptance suite converts to cameras at the new rate.

- **Keyframe-only main-stream evidence is now the default**
  (`DETECT_EVIDENCE_DECODE=nokey`; set `full` for the previous behaviour).
  Measured on the Ventuno Q with a CP Plus H.265 960x1080 main stream
  (1 s GOP): the evidence decode while something is in front of the
  camera fell from ~27 % of a core to ~5 %, and the camera as a whole
  (sub-stream detection plus evidence) from about half a core to about a
  fifth. The crop can be up to half a GOP (0.5–1 s on most cameras) from
  the detect frame; the skew window widens to at least 2 s to match.
  `full` remains for long-GOP cameras or where decode is free and exact
  timing matters.
- **One call for the caption and the attributes was built, measured and
  removed.** It halved the model's time per visit and, measured on the
  labelled search set, lost the specific words search depends on:
  "camouflage" became "beige patterned", glasses and gestures went
  missing, recall@10 fell by a third. An optimisation that lowers the
  quality of answers is the wrong path whatever it saves, so it is gone
  rather than off. The measurements are in
  `bench/rfc-0004-infer-once-log.md`.
- **Three or more descriptor questions go to the model as one call.** With
  the extended person questions on, a person visit cost the captioner one
  call a kind — five calls, 3.7 s on a Ventuno Q. From
  `EVENTS_DESCRIPTOR_BATCH_MIN_KINDS` kinds (3) the questions go as one
  call with a JSON answer, 2.2 s for the same five, with the same answers
  where the crop allows one (paired runs 5 and 5b in
  `bench/rfc-0004-infer-once-log.md`); two kinds cost the same either way
  and stay single. A reply that is not JSON falls back to the single
  questions. The caption call is untouched. The headwear question no
  longer leads with "such as helmet, cap, …", which put a cap on bare
  heads and on crops too small to tell; it now offers "nothing" and
  "unknown" plainly.

- **The camera agent's live look and the Mirror's scene line ask core,
  not the caption model (RFC-0004, step 4).** "What do you see on the
  gate" and the Mirror's running subtitle now come from core's one shared
  description: the visit the enrichment tier just described, or one gated
  look shared with every other asker, or the last thing known stamped
  with its age. Neither calls the captioner for the scene any more; the
  Mirror still makes its own confirmation look when a new person appears,
  and a question about a frame still goes to the VQA model. When core
  does not answer, the agent takes its own look and says so in its path.

- **One shared "what is on this camera now".** Core answers
  `GET /internal/camera-agent/cameras/{id}/description?max_age_s=N` from
  one path (RFC-0004, step 3): one caption of the pipeline's current full
  frame through the enrichment gate at the requested priority, shared by
  every asker that arrives while it runs and kept for N seconds; with
  `prefer_store=true` the newest described visit answers first when it is
  younger than N and nothing newer has started (for an app that wants
  "what was just seen" — a visit's caption is one object's crop, not the
  frame, so a live question never gets it unasked); when no fresh look
  can be made, the newest thing known, stamped with its age and the
  reason. The camera agent's live look and the Mirror's scene line move
  onto it next: the same whole-frame answer as before, once per interval
  instead of once per asker.

- **Visits and their enrichment are on the bus.** `visit.recorded.v1` has
  been in the contracts and the SDK since RFC-0002 with core as its
  producer, and nothing published it; it goes out now the moment a visit
  row is committed. `visit.enriched.v1` (RFC-0004, step 2) goes out each
  time a visit's caption or claims land — fresh or copied from an earlier
  visit of the same frame — carrying the whole current state (caption,
  every claim as `kind: value`, producer, `enriched_by`, `reused_from`),
  so the agent, the Mirror and apps can subscribe to what the store knows
  instead of asking the caption model for it. The SDK types it
  (`VisitEnriched`). Without `NATS_URL` nothing changes.

- **A camera whose picture has stopped changing is said so.** The
  enrichment tier knows per visit whether the evidence frame is one it has
  seen before (the store is content-addressed); a live camera never
  repeats a frame, a frozen stream, a stuck relay or a looping file does
  nothing else. After `EVENTS_FROZEN_PICTURE_REPEATS` (5) such visits in a
  row the camera gets a `picture_frozen` alarm like the recording
  watchdog's, cleared by the first new frame; the agent's status read
  carries `picture: frozen` and says "the picture has not changed on the
  gate camera". Camera 23 fed the same frame for hours on 2026-11-09 and
  nothing said so.

- **The same frame is not described twice.** The evidence store is
  content-addressed, so two visits with the same evidence path are the
  same pixels; the later one now takes the earlier one's caption and
  descriptor claims instead of calling the model, and says so on the
  visit (`reused_from`). Measured on a Ventuno Q: 9,921 of a day's 10,892
  captioner calls went to a frame already captioned (a looping test clip
  re-detecting the same frames), none on the real office camera — so it
  costs a real camera nothing and removes nine calls in ten on a loop, a
  static scene re-detected or a replayed recording, with no quality
  question. Near-repeats (the same person in the same chair, a different
  JPEG) are deliberately not reused: at a similarity safe enough to trust
  a real camera offers 3 % of its visits. `EVENTS_ENRICHMENT_REUSE_SAME_FRAME`
  turns it off; `events.evidence_path` gains an index for the lookup.

- **The governor's device-busy trigger counts only the work it can defer.**
  It read the accelerator's total share, and on a box with a plate reader
  the total is mostly the detector and the plate reader: measured on a
  Ventuno Q (window C in `bench/rfc-0004-infer-once-log.md`), 77–139 %
  busy with the captioner at 24 %, so captions were paced to one per 6 s,
  a quarter of the visits in a burst got no caption inside the window, and
  the detector gained nothing, because neither the detector nor the plate
  reader is something the governor can pace. The trigger now compares
  `EVENTS_ENRICHMENT_DEVICE_BUSY_PERCENT` with the share held by the
  enrichment adapters it admits calls to (the monitor's per-user shares
  filtered by the gates that exist). The reason line and the snapshot
  say both figures: "enrichment holds 24% of Qualcomm Hexagon NPU
  (device 112% busy)". The latency trigger is unchanged and still
  covers the queue a share cannot see.

- **Enrichment yields to the detector on a shared accelerator.** On the
  Ventuno Q the per-visit description questions (one for a vehicle, up to
  five for a person, about 2 s each on Gemma) held the Hexagon 70 % of the
  time during a busy hour, and the always-on detector, which needs 9 ms of
  the device per frame, waited behind them: 67–119 ms a frame against a
  25 ms floor, with the host CPU looking fine, so the CPU-shaped governor
  never moved. The monitor's accelerator sample now carries the detector's
  per-window mean latency and its floor (the lowest window seen, drifting
  slowly so a lasting change re-baselines), and the governor reads the
  ratio: at `EVENTS_ENRICHMENT_DETECTOR_SLOW_FACTOR` (2×) the live path
  goes LIVE-ONLY in its accelerator form — embeddings as before, captions
  at most one per `EVENTS_ENRICHMENT_PRESSURE_GAP_S` (6 s), descriptor
  questions dropped — and at `EVENTS_ENRICHMENT_DETECTOR_PAUSE_FACTOR`
  (4×) nothing is sent; it steps back after the usual calm period. The
  device's own busy share is the second trigger: at
  `EVENTS_ENRICHMENT_DEVICE_BUSY_PERCENT` (60, where the detector alone
  measured 10–37 % and the questions pushed the sum to 85–100 %) no new
  background call starts, since a running inference cannot be pre-empted
  on an NPU and the only lever is not to start the next one. A dropped
  visit keeps no caption row, which is what the backfill looks for.
  The governor's snapshot and each `enrichment_throttled` event say the
  detector's latency, its floor and the ratio, so the operator reads
  "detector 67 ms a frame, 2.7× its 25 ms floor" rather than a tile at 100 %.

- **The update runner is installed with OpenNVR.** Configuration → OpenNVR
  Updates did nothing until someone ran `auto-update enable` on the host,
  which few did. Now `up` installs the runner unless `UPDATE_RUNNER=off` in
  `.env`, on a fresh install and on an existing site alike: on Linux it asks
  for sudo once at a terminal, on macOS it needs nothing, on Windows it
  needs an administrator PowerShell (a non-admin task would flash a console
  every minute). The update policy still starts off: until it is changed in
  the app the runner only checks in and fetches nothing.
  `auto-update disable` turns it off and keeps it off.


- **USB webcams are on by default on Linux (#904).** `.env.example` ships
  `WEBCAMS=on` and the installer's question defaults to yes; an `.env` that
  says `off` keeps it. MediaMTX then runs the `-ffmpeg` image with the
  host's video devices (only video4linux, major 81) and the `video` group.
  `start.sh` leaves the overlay out on a kernel with no video4linux yet,
  where Docker could not mount `/sys/class/video4linux` and core would not
  start, and says so.
- **Add Camera → Manual is one row of tabs: IP camera, Browser webcam,
  Server webcam.** It was a Webcam tab with a second row of sub-tabs
  inside it. Each webcam tab says in one line what that kind is; the steps
  are numbered (pick the webcam, name it, picture and sound); webcam names
  drop the USB ids; the preview says it is not recording yet and what Add
  will do. The three webcam lists (this browser, the server's Linux
  webcams, the host agent's) share one row design.


### Fixed

- **A fresh Linux install could not start: the discovery prober's build
  failed.** `docker-compose.lan-discovery.yml` builds the multicast prober
  from an inline Dockerfile that named `${CORE_IMAGE}` and `${TARGETARCH}`
  for Docker to expand; Compose interpolated them first, to blanks, and the
  build died at `FROM  AS core` ("FROM requires either one or three
  arguments"). The installer never builds that service (it pulls the base
  set), so the failure arrived at `./start.sh up` and took every service
  with it; LAN_DISCOVERY is on by default on Linux since 0.1.11's main. The
  two are now `$${...}`, which Compose passes through. And since the prober
  copies the host-agent binary out of the core image, which only 0.1.11
  and newer carry, `start.sh` leaves the overlay out with a notice when
  CORE_TAG pins an older release instead of failing the whole start.
  Found by a fresh install on a Ventuno Q (2026-11-12).

- **A plain Qualcomm install said captions were on when nothing captioned.**
  The qualcomm flavour switched EVENTS_CAPTION_ENRICHMENT and the descriptor
  flags on whenever the NPU captioner image existed, but the captioner
  service is defined by `docker-compose.camera-agent.yml`; an install
  without the Camera Agent had the flags on and no captioner, so search by
  caption silently had nothing to search. The flags now turn on only when
  that file is in the install; otherwise `start.sh` says the captioner is
  available and how to get it. The adapter pick and tag are still filled.

- **A fresh install on a Qualcomm board could not start.** The qualcomm
  overlay overrode the captioner and the speech adapter, which only
  `docker-compose.camera-agent.yml` defines, so a plain install (no camera
  agent) handed Compose two services with no image and Compose 2.24, the
  package on the board's Ubuntu, rejected the whole project; newer Compose
  skips a service whose profile is off, which is how it passed every test.
  Each flavour overlay now overrides only services of `docker-compose.yml`,
  and its overrides of other files' services are fragments beside it
  (`-apps.yml`, `-agent.yml`) that `start.sh` appends only when that file is
  in the set. The intel overlay is split the same way for the same rule
  (its adapters live in `docker-compose.apps.yml`; they carried an image,
  so it did not fail, but it defined services no file in the set had). The
  merged configuration is byte-for-byte what the single overlays produced
  (Compose 2.22, every profile on), and a test holds every overlay to the
  rule.

- **The NPU embedder asked for an image that did not exist.** `start.sh`
  found `siglip-qnn-adapter:latest-qualcomm` when the pinned release had no
  such image, but never wrote the tag it found; the overlay then requested
  `<ADAPTER_TAG>-qualcomm`, which was not on the registry, and Compose
  cancelled every other pull of the project. The fill now writes
  `EMBED_ADAPTER_TAG` and the overlay uses it; leaving the flavour clears it.

- **A plate read in fast mode no longer arrives without its photo.** In
  fast scan mode the bus consumer does not defer to the sweep, so the
  echo of the sweep's own read could land on a visit after the sweep had
  folded it as a duplicate sighting and thrown its crop away: a number
  with "no read frame" in the register (every such row on the test box
  was one of these). The fold now leaves the row its crop and frame,
  paths only; the number that may follow has its proof. Accurate mode
  is unchanged.

- **Camera agent: the app-alert subscriber no longer trips over itself on
  a clean stop.** Its stop path unsubscribed a plate subscription that
  only the inference subscriber holds; the `NameError` was logged as an
  error and the subscriber reconnected for nothing.

- **The live detection overlay moves with the object, and is on by
  default.** Tier-0 publishes about five frames a second; the boxes used
  to jump between them. Each track's box now glides toward its latest
  position on the display's frame clock (90 ms time constant), a new
  track fades in, a lost one fades out instead of vanishing, and a moving
  track draws its last 1.5 s of path. The box is corner brackets with a
  faint outline and tint rather than a solid rectangle, so the subject
  stays visible; the label pill carries the class, the track id and the
  score as a number and a bar. A small badge in the corner counts the
  objects and the detector's publishing rate. Detections are on by
  default in the Live view; the toggle still turns them off per browser.

- **The server can start on a read-only source tree.** The logs
  directory is resolved from the source-tree location and created at
  import time, so an install that cannot create a `logs/` directory
  next to its sources (e.g. a NixOS package) died on `mkdir` before the
  app could start. Setting `OPENNVR_LOGS_DIR` to a writable
  directory moves the log file there; the default stays
  `<repo>/logs/`, so Docker and bare-metal dev installs are
  unchanged.

- **Search says when a class was never detected and the page is
  lookalikes.** Since #873 a parsed class word no longer walls off the
  vector arms, so "a dog" on a site with no dog detections returns the
  visits whose frames or captions look most like one — the honest best
  answer, but a page of cars under "a dog" with no word reads as a wrong
  one. The response now carries `lookalike` (`classes`, `what`) when the
  class had zero detections in the window and the vectors answered
  anyway, and the Search page shows it as a warning with "Only detected
  <class>" one click away (a `label=` chip, which is a wall). Not raised
  when the class was detected, when the chip was explicit, or past the
  first page. (`server/routers/search.py`, `app/src/views/Search.tsx`)

- **A typed synonym filters by the value the store holds, and the
  vocabularies know the words operators here use.** "gray car" promoted
  to a `colour:gray` claim, and the store says `grey` — the writer
  canonicalises a VLM's "gray" to "grey", the filter did not — so a
  typed synonym matched nothing, silently; the promoted claim now carries
  the canonical value. The colour maps gain the shades people type (navy,
  crimson, tan, khaki, cream, charcoal, golden, violet, olive…), the
  vehicle kinds gain `rickshaw` with auto / tuk-tuk / scooty / jeep /
  tempo as synonyms, the garments that make a colour clothing gain
  kurta, saree, salwar, kameez, sherwani, dhoti, hooded, sweatshirt, tee,
  and the class words gain cop, police, guard, watchman, courier,
  worker, toddler, elderly (people), scooty and moped (motorcycle), an
  auto or rickshaw (a car or a motorcycle to the detector), jeep / suv /
  sedan / taxi (car), pickup (truck or car) — and "bike" now means a
  bicycle or a motorcycle, which on most roads here it does. Words of
  three or four letters that the typo corrector would read real words
  into (baby for bay, cab for cam) were deliberately left out.
  (`server/services/search_intent.py`, `server/services/search_query.py`,
  `server/services/descriptor_enrichment.py`)

- **ANPR on a Qualcomm box: the plate reader's compiled graphs survive a
  recreate, and two scan-mode knobs reach core.** On the Ventuno Q the
  plate reader's HTP graph for the baked `indian-plates-v1` model was
  written inside the image's own path and compiled again on every
  recreate (the detector's landed on the cache volume by luck of its
  download path); the qualcomm overlay now points `ADAPTER_ACCEL_CACHE_DIR`
  at the cache volume. `OPENNVR_PLATE_FAST_DEDUP_WINDOW_S` and
  `OPENNVR_PLATE_AUTO_BACKLOG`, documented since 0.1.6, never reached
  the core container; they do now. The dispatch route no longer offers
  bicycles to the plate reader. And the catalogue and docs stop
  describing a "YOLOv8 → crop → fast-plate-ocr chain" that does not
  exist: the reader localises the plate in the vehicle crop itself; the
  app entry says version 2.5.0 and lists all five alert types, the
  adapter entry says 1.1.0 and where it runs, the app's README counts
  its 77 tests and describes the fuzzy matching it has.
  (`docker-compose.accel-qualcomm.yml`, `docker-compose.yml`,
  `server/config/apps_index.yml`, `server/config/adapters_index.yml`,
  `detect-pipeline/detect_pipeline/dispatch.py`, docs)

- **Search finds what the detector misnamed, and "two men" no longer
  means "counted as two".** Two walls the labelled eval exposed. A class
  word the parser produced ("pickup truck" → `truck`) restricted every
  arm, so a pickup the detector had called a `car` was unreachable even
  though its caption says pickup and its frame looks like one; parsed
  class words are now a hint for the word arm and no wall for the vector
  arms (`labels_soft`; an explicit `label=` chip stays a wall, and the
  `semantic` block says when the softening applied). And "two men",
  "three people together" became a people-count filter that excluded
  every visit with no count — all of them, before the pipeline counted —
  so "two men looking at a laptop" found nothing; an unknown count now
  passes and the captions and vectors decide. Offline over the labelled
  pool: MRR 0.786 → 0.911, hit@5 0.857 → 1.0, P@5 0.493 → 0.586.
  (`server/services/search_service.py`, `server/services/timeline_service.py`,
  `server/routers/search.py`)

- **Camera agent: "remove that alarm" stops the watch that is standing.**
  People call a watch an alarm and an alarm a reminder; "I remove that
  alarm" for a watch on a person at camera 24 left the watch running and
  the operator removing it by hand (Ventuno Q, 2026-11-10). When the kind
  a stop request names has nothing standing and exactly one thing of any
  kind does, the agent stops that and says so ("There's no alarm set up —
  the one thing standing is watch #1 … Stopped and removed watch #1");
  with several standing it lists them by kind and number and asks;
  "silence" still means a ringing alarm and never touches a watch.
  (`examples/camera-agent/camera_agent.py`)

- **The embedders are not skipped while KAI-C has yet to probe them.**
  KAI-C reports an adapter's health as "unknown" from registration until
  its next poll, and after a core restart every adapter re-registers at
  once; the embed producer resolution skipped any adapter not reported
  "ok", so for those minutes search ran words-only and said so only in
  its `semantic` block (a whole eval run on the Ventuno Q, 2026-11-10).
  Only a REPORTED failure skips an adapter now; one nobody has asked yet
  is tried. (`server/services/embed_enrichment.py`)

- **Search's caption floor, measured against the labelled eval: 0.65.**
  The 0.75 set earlier today came from queries phrased the way the
  captioner writes; the relevance eval's operator phrasing scores lower
  ("hooded sweatshirt" 0.63, "light blue kurta" 0.67), and at 0.75 the
  caption arm sat out of a quarter of the cases. A sweep of the arm
  alone over the labelled pool gives hit@5 0.82 at 0.65 against 0.64 at
  0.75, and 0.65 still cuts what nobody saw. `SEARCH_CAPTION_MIN_SIMILARITY`
  default 0.65; a box on the fallback text tower should set 0.75.
  (`bench/ventuno-q-text-embed-2026-11-10.md`)

- **Search's vector arms hear the whole question, and typos are read
  against the captions' own words.** The relevance eval on the Ventuno Q
  (`tools/search_eval.py`, baseline 2026-11-10) showed two gaps. A query
  whose every word the parser turns into a filter — "pink car", "a bus",
  "three people together" — left nothing for the word arm, and the
  embedders were handed that same nothing, so no semantic arm ran at all.
  The parser now also keeps `question`: the corrected sentence with the
  time phrase and camera names removed and everything else kept, and the
  route embeds that (explicit `text=` is embedded as given). And a typo
  of a word that is neither a filter nor a skill's vocabulary — "camoflage",
  "pikup" on a site whose captions say camouflage and pickup all day —
  was never corrected; the correction vocabulary now includes the words
  the box's newest four thousand captions use at least twice, read at
  most every ten minutes. (`server/services/search_query.py`,
  `server/routers/search.py`)

- **detect-pipeline memory grew with every evidence fetch.** The main
  `opennvr-tier0` process went from 256 MiB to 932 MiB over a morning of
  ~200 evidence fetches on the Ventuno Q with every buffer bounded and no
  track live: each fetch decodes a 1080p main-stream clip in a worker
  thread, and glibc's per-thread malloc arenas keep what they grew to.
  The image now sets `MALLOC_ARENA_MAX=2`, the standard cap for threaded
  numpy work; the growth becomes a plateau.

- **Search's frame arm rejected every match.** `SEARCH_VECTOR_MIN_SIMILARITY`
  defaulted to 0.22, a floor never measured against real vectors. With
  SigLIP2 on the Ventuno Q a query that describes a visit scores
  0.11–0.14 against its frame and one that describes nothing on the site
  tops out at 0.056 (`bench/ventuno-q-npu-embedder-2026-11-10.md`): the
  SigLIP family's sigmoid training makes 0.13 a confident match. The
  default is 0.08; a box with the old value written in `.env` must change
  it. The caption arm's floor is left alone: text-to-text cosines from an
  image-text model's text tower overlap for relevant and irrelevant
  queries, so no floor separates them, and a text-embedding model is the
  next step for that arm.

- **Camera agent voice: a sentence paused mid-way is answered once, whole.**
  Smart Turn cuts an utterance at a pause of `turn_stop_secs`; a speaker
  who pauses to think ("I remove that alarm." … "for cam 24 person.",
  Ventuno Q 2026-11-10) got two turns, the first answered before the second
  arrived. A transcript that reads as half a sentence — it ends on a word
  that needs the next one, or is a lone word that is not an answer — is now
  held up to 2.5 s for its continuation, which joins it; a complete sentence
  is answered at once. First-person stop requests ("I remove that alarm",
  "I want to remove this", "let me cancel it") are routed straight to the
  stop tool like the imperative ones.

- **The accelerator overlay lost every override of an app-file service.**
  `start.sh` appended `docker-compose.accel-*.yml` before
  `docker-compose.apps.yml`, and Compose lets the last definition of a
  service win, so on a Qualcomm box the NPU images the overlay names for
  the embedder, insightface, the plate reader and package detection were
  replaced by their CPU images (Ventuno Q, 2026-11-10: `clip-adapter:main`
  came up where `siglip-qnn-adapter` was asked for). The overlay is now
  the last file in the set; the detector, captioner and speech adapters
  it overrides from the base and example files were never affected.

- **Camera agent: the two misses of the CPU-brain eval on the Ventuno Q
  (granite4:micro, 50 of 52, `bench/ventuno-q-eval-cpu-vs-npu-2026-11-10.md`).**
  A routed stop or view switch now speaks the tool's own sentence with no
  compose call: granite restated "Stopped and removed watch 'cars'" as
  "I'm watching for cars" (19 s to say the opposite). A report request
  that names an interval ("every hour") keeps that interval even when the
  model put a clock time in `at` (granite wrote 03:00), and a query the
  model copied from the schema's example is replaced by the question.

- **Every recording segment was indexed with no size and no codec.** The
  segment-complete hook stat'ed MTX_SEGMENT_PATH as MediaMTX spells it
  (relative to its own working directory, `./app/recordings/…`), resolved
  from core's `/app` — a path that does not exist — so `file_size` and
  `codec` landed NULL on every row (9,400 of 9,400 on the Ventuno Q,
  2026-11-09) and the reconciler back-filled them fifteen minutes later,
  too late for the segment-health check, which judges a segment by its
  size at the moment it closes. The hook now opens the path the way the
  record-start hook already did. **The recording badge shows "Degraded".**
  When that check has an active `recording_degraded` alarm — segments keep
  landing but hold no playable video — the camera list, the dashboard
  widgets, the live wall and the agent's `system_status` now say
  *Degraded* instead of *Recording*; the badge refreshes live off the
  event the UI already listens for.

- **Camera agent: the two misses of eval run 5 on the Ventuno Q (151 of
  156, 2026-11-09).** A report whose schedule the model left blank ("every
  hour tell me what you see" came back with the word `every_minutes` in
  `at` and no minutes, 3 of 3) now takes its schedule from the question's
  own words — every N minutes/hours, hourly, every morning/evening at X,
  daily at X — the way an alarm takes its window. A long stop request
  ("okay then remove it, I don't need any notification when a car
  arrives") is judged by its first clause, so it runs the stop tool
  directly instead of waiting on the hinted model (skipped 2 of 3).

- **Camera agent: the three misses of the 52-case live eval on the Ventuno
  Q (149 of 156 turns, 2026-11-09).** A bare stop request ("stop watching
  for that", "cancel alarm 2", "remove it", "silence the alarm") is now
  routed straight to its stop tool, the number said as the id and
  silence/mute as the alarm's action — the stop tools already pick the item
  themselves, and the hinted model still skipped the call 1 time in 3;
  "stop talking" and "stop the recording" are left alone. "What happened
  between 2pm and 3pm" with nothing named goes to `describe_window` for that
  window (the hinted model called `recent_events` with a `start_time` it did
  not take, 3 of 3; `recent_events` now also accepts one as "since then").
  `system_status` says a disk warning first, since the compose model kept
  the opening and dropped the tail: "everything is fine" with the disk
  0.7 GB from the purge floor.

- **The camera agent can actually schedule the reports its greeting
  offers.** `create_report` / `stop_report` were missing from the Docker
  config's `enabled_tools`, so "every ten minutes give me a report" could
  only become a people-count watch (Ventuno Q, 2026-11-09). Also, a
  goodbye anywhere in a pure small-talk utterance ("Bye. Thank you.") now
  ends the session; before, only a goodbye at the end did.

- **The detect-pipeline no longer reports a quiet camera as over
  capacity.** With adaptive decode idling on keyframes only, the `fps`
  filter fills the rate with copies of each keyframe, and they arrive in a
  burst when the next keyframe does; the worker takes the newest and the
  copies are skipped. Those skips were counted as dropped frames and
  raised "detection exceeds this box's capacity" — 28 % of frames in idle
  minutes on the Ventuno Q (2026-11-09) — while the new per-frame split
  showed 280 ms waiting for the next frame and 5 ms detecting. They are
  now `tier0_frames_idle_duplicates_total{camera}`, apart from drops, and
  never the warning.

- **The camera agent stops describing the room when nobody asked.** From
  the Ventuno Q session of 2026-11-09: a greeting, a weather question and
  "remove the alarms" all came back as "I see a wooden desk and two black
  office chairs". The anti-fabrication guard forced a look whenever the
  model's reply mentioned a camera; now a standing request (alarm, watch,
  report, "remove it") is never forced, and a reply to a non-camera
  question is forced only when it claims a sighting. Spoken check-ins and
  fillers ("how are you doing?", "do you hear me?", "um okay") are small
  talk, so none of them reaches the describe tool; a turn that ends in a
  goodbye ("yeah, I'm good. okay. thank you. bye") is a closing; taking a
  standing thing down ("remove it for person, I don't need any
  notification") is a standing request, not a detection. The identity
  line no longer tells the model to open every answer with "I see…".

- **"Remove it" works without an alarm number.** `stop_alarm`,
  `stop_monitor` and `stop_report` no longer require an id: without one
  they take the thing set up most recently, the only one there is, or all
  of them when the question says so, and otherwise answer with a numbered
  list to choose from. The router's stop hint picks the tool for the kind
  set up last. The session had armed an alarm and then answered "can you
  remove it?" with "I need an alarm number to stop it" three times.

- **Talk mode shows what you said and keeps answers apart.** The page
  never received the transcript over the stream (the user aggregator
  consumes it upstream), so no user bubble appeared and every answer was
  appended to the first one. The streaming service now sends the
  transcript before the answer and a `turn_end` after it, and a streamed
  turn publishes its frames and cameras the way a text turn returns them,
  so the evidence image is back beside the answer.

- **Hourly "what you see" reports look at the cameras.** A scheduled
  report whose query asks to see or describe the cameras and names no
  object runs as a scene round (describe each camera, then the hour's
  visits) instead of the history tools' default people count.

- **The Hardware panel no longer names moondream and advises a GPU for
  visual questions on a box where Gemma answers them on the Hexagon.**
  The caption and visual-question rows of an NPU captioner are marked
  accelerated with the configured adapter named, whether or not the
  detector's own gauge could be read.

- **Core stops minting a stream token on every roster request.** The
  detect-pipeline and the camera agent each re-read the camera roster every
  30 s, and every call signed a fresh wildcard MediaMTX token and logged it
  — 240 identical tokens and log lines an hour on the Ventuno Q
  (2026-11-09). Platform callers now share one token reused for half its
  60-minute life; apps keep their per-camera tokens. The storage service's
  "Using default recording path" line, written by the 15 s system monitor
  on every tick, is now logged once per path.

- **CI signs images without depending on anonymous GitHub release
  downloads.** On 2026-11-09 GitHub's anonymous release downloads returned
  504 for hours and every image job that signs (detect-pipeline, core, the
  agents, the apps) failed in `sigstore/cosign-installer`, which fetches
  cosign from `github.com/…/releases/download`. A composite action
  (`.github/actions/install-cosign`) now downloads the pinned release
  through the GitHub API with the job's own token (three tries, the
  anonymous URL as a last resort), verifies the pinned sha256, and installs
  it; the four signing workflows use it.

- **A detect-pipeline reader whose ffmpeg is alive but decodes nothing now
  restarts itself.** The office camera on the Ventuno Q (2026-11-09) had
  its RTP clock wrap after 13 h 15 min; the relay in front of it clamped
  every timestamp to "previous + 1 tick", MediaMTX could no longer close a
  60 s segment (50 MB files with a 0.07 s duration) and the pipeline's
  substream reader — fed 15 packets a second that never advanced in time —
  sat in a blocking read for hours while `/health` reported the camera
  stale. The frame source now ends a session that has produced no frame
  for 60 s (`stall_seconds`, `DEFAULT_STALL_SECONDS`) with a warning
  naming the likely causes, and respawns it under the existing restart and
  give-up rules, so the worker is resurrected with a fresh tap URL instead
  of waiting for ffmpeg to die.

- **Camera agent: a goodbye ends talk mode, Stop really stops, and the
  Hardware panel tells the truth.** From the morning test of 2026-11-09:
  "thank you, end the conversation" reached the model, which called
  `stop_alarm` and said "I have stopped any currently ringing alarms.
  Goodbye." — goodbyes ("bye", "end the conversation", "see you", "good
  night", …) are now closings: a fixed goodbye, no tool, and the voice and
  text endpoints say `end`, so the page leaves talk mode once the reply has
  played (the streaming path sends `session_end`). Stop pressed while the
  page was still recording left "Thinking…" on screen next to a Talk
  button, because the recorder's last utterance was still answered after
  the session ended; it is dropped now. The Hardware panel read "Running on
  CPU only — a CUDA GPU would speed up…" on a box whose detector, captioner
  and language model all run on the Hexagon: it now asks the detector which
  accelerator it runs on (its own backend gauge), marks the detection,
  caption and language-model rows as accelerated with no GPU advice, and
  names the model's endpoint instead of "ollama".

- **The camera agent no longer agrees with the user against its own
  detector, invents actions, or answers garbled speech.** From the office
  voice session of 2026-11-08: told "there are three chairs" it called the
  detector, was told one, and said "I see three chairs" — a count the model
  states against the detector's is now the detector's count, hedged ("I can
  make out a chair; the detector can miss things that are partly hidden");
  a reply that claims to have set, stopped or armed something when no tool
  ran is replaced by a plain line; "there should be more than that", "are
  you sure", "look again" repeat the last look and answer from it with no
  model; "I don't want to talk more" and its kin get a goodbye with no
  model; and a transcript the speech model hallucinated in another language,
  or with no English word in it, is dropped as noise instead of triggering a
  look at the camera.

- **The camera agent no longer answers for the first camera when none
  was named.** With several cameras and no camera named or selected, a
  detection, count or history question now goes to every camera (and
  the answer says which camera each finding is on); a description goes
  to every camera up to four and, above that, the agent asks which one,
  by location, with no model or tool run. The forced grounding picks
  "all" the same way. Prompt fixes from the review: Qwen's `/no_think`
  switch is sent to Qwen only (granite and Gemma read it as text);
  relative times are counted from the clock in the user turn, never
  from memory; the operator block and the spoken rules no longer repeat
  each other (first person, 1-2 sentences, never invent — each once);
  "home security camera system" is "camera system"; and the voice-mode
  "say what you are about to check" sentence no longer contradicts the
  no-filler rule.

- **The camera agent's live look now really reads the pipeline's frame.**
  The agent resolved a camera to its bare server id ("23") for Tier-0's
  endpoints and event ring, while the pipeline knows it as `cam23`, so
  every `/best_frame` and `/latest_frame` fetch was a 404 and every live
  look a 6 s RTSP grab (the second NPU eval, 2026-11-08: still 5.8 s a
  look after #822). A separate pipeline-id resolver (`cam<server id>`)
  now serves the two fetches and the Tier-0 lookups; the platform's own
  endpoints keep the server id. Also `recent_events` takes `all` for every
  camera like the other tools (Gemma chose it three times of three and
  was refused), and the `before` argument's description says plainly that
  "before 6am" is `before='06:00'`.

- **The camera agent no longer arms an alarm when asked for a notification,
  nor at hours nobody named.** From the first 32-case eval of the agent on
  the Ventuno Q's NPU (Gemma 4 E2B, 85 of 96 turns right): "let me know
  when a car arrives" and "notify me when a person shows up" became alarms
  with an invented "after midnight" window, and "before 6am" arrived as an
  `after` time. Now a standing request is hinted by its words (alarm words
  → `create_alarm`, notify/watch words → `create_monitor`, a stop word →
  the matching stop tool, report words → `create_report`); the alarm
  handler takes the window from the question's own clock words and drops a
  window the question never named (a turn's question only: the UI's and
  the API's arguments stay as given); and a full timestamp is read as its
  time of day. "wake me if…" is a standing request, not a live look.

- **Search no longer says a colour "can't be searched yet" when the
  scene description already holds it.** With a captioner on the box the
  notice is an info line that leads with the match ("blue" is matched
  from scene descriptions) and then names what would make it exact. A
  clothing colour on a box that describes vehicles only is its own state,
  `people-off`, naming the setting (`EVENTS_DESCRIPTOR_PEOPLE`) instead of
  sending the operator to turn on the Agent app's scene description that
  was already on (Ventuno Q, 2026-11-07: "light blue kurta" in the
  caption, found, and the notice saying blue could not be searched).

- **The Vitals card with an NPU tile no longer puts one tile alone on a
  second row.** Seven tiles fill one row when the card is wide, and 4+3
  when it is narrow with the last tile spanning the gap, so no empty cell
  shows the border colour (#813 added the tile, the grid still counted six).

- **Search reads months, years and dates, and says when it searched all
  time.** "in January", "January or February", "last month", "this year",
  "two months ago", "last 6 months", "5th November 2025", "nov 5" all
  become windows now (a month alone is the most recent one that has
  started; a "last year" in the sentence sets the year of the month it
  qualifies). A question with no time still searches everything, because
  a plate or a name is usually wanted wherever it is and the index makes
  that cheap; the page now says how many days and visits that covered and
  offers last 24 hours, 7 days and 30 days in one click. Nothing is
  withheld and nobody is asked to retype.

- **The tracker predicts motion and assigns globally, in two stages.**
  Each track now carries a constant-velocity Kalman filter over its box
  centre; detections are assigned to tracks by overlap with the predicted
  box (or the last box, for someone who stops short), solved globally
  (Hungarian) rather than nearest-first, in ByteTrack's two stages:
  confident boxes against every track, then the detector's unsure boxes
  (below 0.5) against the tracks seen last frame, so a person half hidden
  behind a colleague keeps their track. The width-growth gate measures
  against the track's widest box of the last second, not the narrow box
  of a moment behind someone, and a box under half the predicted height
  (a torso) never matches. The size-aware distance remains the coasting
  fallback; `motion=False` on the TrackConfig restores the old matcher.
  Why: with nearest-first on the distance, three people crossing swapped
  identities (one track jumped 140 px to another person) and every swap
  left a fresh track to confirm beside the live ones. Replayed on the
  Ventuno Q from a three-person, seven-pass walk (2026-11-05): 27 visits
  → 24, five of seven passes posting exactly three; replay wall time
  unchanged (no scipy, a few lines of numpy).

- **Search understands counts and groups, and says loudly when it fell
  back.** "Did you see the 3 persons together" used to parse to the words
  "persons together", match no caption, and quietly show every visit.
  Now: every visit carries the most people the detector had in frame with
  it at once (detect-pipeline counts confirmed tracks per frame; core
  keeps it as ``payload["people"]``), the parser reads "3 persons",
  "two men", "a group", "together" as *at least N people in frame*
  (``min_people``, also a query parameter), the search filters on it and
  shows a "3+ people together" chip, and the parser knows "persons",
  "men", "women", "guys", "kids", "visitors" and the rest of the words
  people type. When words still match nothing and search shows the rest,
  the notice is a warning that starts "These are not what you searched
  for" and gives the count. Visits recorded before this release carry no
  count and never match a group query.

- **The camera agent's start-up LLM pre-warm is a setting, off on CPU
  boxes.** At start the agent sent its system prompt and tool schemas
  through the LLM once so the first question skips the cold prefill. On a
  GPU that is seconds; on an 8-core ARM box it was one chat call of 3 min
  50 s at every restart, six cores busy for nothing a person asked for
  (Ventuno Q, 2026-11-06). `LLM_PREWARM` in .env (`llm_prewarm` in the
  agent config) turns it off; the installer writes false wherever the LLM
  runs on the CPU and true on a CUDA box. Off, the first question pays the
  prefill instead, and the log says so.

- **Search uses the claims other apps wrote, and finds app alerts.** A
  typed "red van" or "person in a blue shirt" now filters on the colour,
  vehicle-type, clothing, carrying or headwear claim where this box holds
  claims of that kind (the description questions, the plate and face
  apps write them), which is exact, and stays a caption word where it
  does not. The chip is the same one the picker makes and drops the same
  way. And a question that names an alert's subject (loitering,
  occupancy, a package, an intruder, "any alerts") brings the matching
  app alerts in the same window and cameras beside the visits, newest
  first, with severity, camera and source, for callers with
  `alerts.view`; the page shows them above the results and says when
  none fired. Search still starts no model: it reads what the running
  apps already stored.

- **A slow captioner no longer computes captions nobody saves.** One
  Search "describe" on the field box sent the visit's photo to qwen3-vl
  2B through Ollama on the ARM cores: 60–90 s a caption against KAI-C's
  fixed 30 s proxy timeout, so every call was cut off, core read the
  502 as a plain failure (not a timeout, so the breaker never tripped),
  the visit stayed "missing a caption", and the next question asked for
  it again — the box sat at 100 % CPU for an hour with zero captions
  written. Three fixes: KAI-C's proxy wait is `KAI_C_INFER_TIMEOUT_S`
  (default 90 s, the same as core's enrichment timeout) and a timeout is
  a 504 of its own; core counts that 504 as a timeout, so repeated ones
  trip the adapter's breaker; and a visit whose caption call failed is
  stamped and left alone by the on-demand lane for
  `EVENTS_CAPTION_RETRY_COOLDOWN_S` (default 10 min) — not recorded as
  "looked and found nothing", so later passes still get to it.

- **Groups of people no longer post two or three visits per person.** Five
  changes to the tracker and the visit lifecycle, measured by replaying
  the recordings of three walk-throughs with three people through the
  pipeline's own gate, detector and tracker on the Ventuno Q: 194 visits
  over 22 passes became 101. A part box (torso, upper or lower body) 70 %
  inside the whole is dropped whatever its width; a detection much wider
  (over 1.6×) or narrower (under 0.4×) than a track's box never matches
  it, so a person's track does not take the box drawn around a group and a
  group track does not steal a member; a track that missed the last frames
  is matched with a gate that grows a quarter per miss, so someone who
  steps behind a colleague rejoins their track; a visit ends when the
  object was last seen, not when its track expired, so a fragment seen for
  a second is too short to count; and a track needs three hits at 5 fps
  to confirm (`min_initialized`), a visit 1.5 s. A track whose box holds
  two or more others is a group box and its visit is dropped
  (`visits_dropped{reason="group"}`).

- **A box around a group of people is the duplicate, not the people.**
  When the detector draws one box around people crossing together beside
  the box per person, that group box now goes and the people stay (a box
  with two or more same-label boxes inside it is a group; one that holds
  exactly one, about as wide, is a whole with its part).

- **A person inside a group box is not a part of it.** With three people
  crossing together the detector also drew one wide box around the group,
  and the part rule dropped the person in the middle as a part of it. A
  part is as wide as its whole; a box narrower than 60 % of the one around
  it is a separate object and is kept, both in overlap suppression and in
  the tracker's spawn guard.

- **The part-box rule now holds when the part scores higher than the
  whole, and on frames where only the part was detected.** Overlap
  suppression applies the containment rule by size, largest first, so an
  upper-body box with a better score than the full body no longer survives;
  and the tracker absorbs an unmatched detection that lies mostly inside a
  live track of the same label instead of starting a second track from it
  (`tier0_track_spawns_absorbed_total`). One walk past the camera is one
  visit.

- **The pipeline's CPU gauge no longer spikes when two scrapers coincide.**
  `tier0_process_cpu_percent` is CPU time over the window since the previous
  scrape; a window of a few hundred milliseconds that caught one keyframe
  cycle read 60 to 140 % against a real load of 9 %. A window shorter than
  2 s now keeps the previous reading and keeps accumulating.

- **One person no longer becomes two or three visits per pass.** The
  detector sometimes boxes a person's upper body beside the full body; the
  part's overlap ratio with the whole is low, so overlap suppression kept
  both, and since the recording-request change each confirmed its own
  track and posted its own visit, photo and fetch. A same-label box that
  lies 85 % or more inside a larger box (`DETECT_NMS_CONTAINMENT`, 0 or 1
  turns it off) is now dropped as a part of that object.

- **A search result's "play the recording" lands where the subject is.**
  The playhead now opens 3 s before the event's instant, inside the same
  segment, so the entry is on screen (an event starts when the detector
  first saw the object, which is after it entered the frame). When the
  camera has no footage at that instant, the player used to jump silently
  to the next recording of the day and play it as if it were the moment
  asked for; it now says so in the playback header, with the time it is
  playing from instead.

- **Core no longer hangs at boot on "Fixing ownership of non-opennvr files
  in recordings tree...".** Core's entrypoint chowned the recordings
  archive in the foreground, before anything else started. On a mount where
  ownership does not stick (NFS with root_squash, SMB/CIFS, some NTFS and
  exFAT disks), every file was re-chowned on every start, so core sat there
  until its healthcheck marked it unhealthy. The entrypoint now checks once
  whether chown works on the mount, skips the step if it does not, and
  otherwise runs it in the background. An operator who mounted their own
  entrypoint to get around this can go back to the stock one.

- **A tentative track no longer asks the recording for its crop.** It
  dies on a single miss, and a duplicate box on one person spawns such a
  track every few frames; each result came back for a visit that never
  existed (counted late) and cost a fetch and a decode. The request waits
  until the track is confirmed and is then filed for its best moment so far.

- **A recording crop that landed between two frames no longer misses its
  visit.** The playback thread could serve a result just before the track
  ended; the visit saw nothing pending, was posted as it was, and the crop
  was counted late. A served, uncollected result now keeps the track
  pending, so the visit is held and patched on the next drain.

- **"Sign in with <provider>" no longer lands on a 404.** The app's
  service worker answered every page visit with the app itself, so
  `/api/v1/auth/oidc/start` (and the provider's return to `/callback`) never
  reached the server, and single sign-on could not work in a browser that
  had loaded the app before. Server paths (`/api/`, `/webrtc/`, `/hls/`,
  `/playback/get|list`, `/healthz`) are now left to the network. A browser
  picks this up after one reload following the upgrade.

- **Saving the single sign-on settings no longer shows "Something went
  wrong".** The save worked, but its answer lacked the role list the page
  redraws from; it now returns the same settings and roles as loading them.

- **Single sign-on roles from Zitadel and Keycloak are applied.** A role
  claim was read only as a flat list or a single value, so Zitadel's
  (`urn:zitadel:iam:org:project:roles`, a map keyed by role) and Keycloak's
  nested `realm_access.roles` matched nothing and every user got the default
  role. A map's keys are now the roles, and the claim may be a dotted path
  into nested claims. Zitadel needs "Assert Roles on Authentication" on the
  project.

- **A nominal 2 s GOP no longer trips the keyframe-evidence guard.** The
  guard compared the measured keyframe interval against
  `DETECT_EVIDENCE_NOKEY_MAX_GOP_S` (2 s) with no slack, and cameras set
  their GOP in frames while running a little under nominal fps: a CP Plus
  at "2 s" measured 2.03 s and was switched to full decode nine seconds
  after start, the most common default pushed onto the expensive path by
  timestamp jitter. The limit now carries a 15 % allowance (2.3 s switches,
  2.1 s does not) and the warning prints the measured interval to two
  decimals.

- **Adaptive-decode flips no longer count as feed restarts.** The frame
  source cleared the "this stop was deliberate" flag when the flipped
  ffmpeg session ended, one step before the respawn read it, so the
  respawn's first frame reached the worker unmarked and every
  idle↔active flip was booked in `tier0_worker_restarts_total` (17 on a
  healthy camera in one morning) while
  `tier0_decode_mode_changes_total` never moved. The respawn now carries
  the flag itself; a session that ends on its own still counts as a
  restart.

- **Keyframe-only evidence decode (`DETECT_EVIDENCE_DECODE=nokey`) no
  longer floods the worker with duplicate frames.** Dropping the `fps`
  filter was only half the fix: ffmpeg's rawvideo output has no
  timestamps, so its default constant-rate sync padded the keyframes
  back to the stream's nominal rate with copies. On a CP Plus H.265 main
  stream (1 keyframe/s, nominal 100 fps) the evidence ffmpeg sat at ~45 %
  of a core and the worker at ~43 % reading ~100 duplicate 960x1080
  frames a second — more than the full decode the mode exists to
  replace. The decode command now pins `-fps_mode passthrough` whenever
  the rate filter is out, so exactly one frame per keyframe crosses the
  pipe; a real-ffmpeg test counts them.

- **`start.sh` refuses to run under `sudo`.** A `sudo ./start.sh` left
  `.env` (0600, root) and parts of the checkout owned by root, and every
  later `./start.sh` as the normal user failed with `.env: Permission
  denied` until someone with sudo chowned the files (seen on a test box).
  The script now stops before doing anything, names the user that invoked
  it, and prints the two repair commands (join the docker group, chown the
  checkout back). A plain root login is unaffected; `OPENNVR_ALLOW_SUDO=1`
  skips the check.

- **`start.sh`'s network re-attach now carries the service's DNS names.**
  On Docker Compose 2.24 (Ubuntu 24.04) a recreate can drop a container's
  secondary network; `start.sh` re-attaches it, but a bare `docker network
  connect` registers no alias, so the re-attached core answered on
  `opennvr_internal` by IP only and nothing on that network could resolve
  `opennvr-core`: the detect-pipeline lost camera discovery and MediaMTX
  the recording path for ten minutes on a test box. The re-attach now
  passes `--alias` for the service name, the container name and any
  aliases declared in the compose file.

- **MediaMTX no longer restarts its RTSP listener on every camera change.**
  The shipped MediaMTX templates set the deprecated `rtspUDPReadBufferSize: 0`.
  In MediaMTX 1.15 that key is a pointer field; the config clone MediaMTX
  makes on every API change gives it a new address and the reload logic
  compares it by identity, so every camera add, edit or delete restarted
  the RTSP, RTSPS and API listeners — every detect-pipeline and recorder
  reader was dropped (`closed: terminated`) and, when the new listener
  bound before the old one was released, MediaMTX died with
  `listen tcp :8554: bind: address already in use` (two crashes in an hour
  of camera edits on the Ventuno Q loaner). The key is removed from
  `mediamtx.docker.yml`, `mediamtx.yml` and `mediamtx.local.yml`; a test
  keeps it out. Existing installs pick the fix up with `git pull` and a
  MediaMTX restart (`./start.sh up` or `docker compose restart mediamtx`).

- **A deleted camera no longer counts as a down detection worker.** The
  detect-pipeline dropped a removed camera's metric series and *then*
  stopped its worker, whose teardown wrote `tier0_worker_up=0` back, so the
  camera stayed in `/metrics` as a dead worker until the pipeline restarted
  (the dashboard showed "Detection 1/2 — Degraded" on a box with one
  camera). Removed workers are now marked superseded before they are
  stopped and their series are dropped after the stop.

- **Storing a substream URL on an existing camera now creates its `-sub`
  MediaMTX path at once.** The update took the "main path unchanged" branch
  of the provisioner, which skipped the substream entirely, while the
  Tier-0 tap listing already handed `cam-N-sub` to the detect-pipeline:
  that camera's detection died with "path not configured" every tick
  until the next core restart. The unchanged branch now refreshes the sub
  path like the replace branch does.

- **A detect-pipeline worker whose substream tap cannot be opened detects
  on the main stream instead of going dark.** With the main URL in hand
  (core's `evidence_url`) it probes that, warns that it is decoding full
  resolution, and runs no evidence source; without one it fails as before.

- **The detect-pipeline refuses QNN on the HTP, out loud, when the DSP node
  is not in its container.** ORT's QNN plugin lists an HTP device on any
  Qualcomm host and compiles the graph without opening it, so a pipeline
  recreated without the Qualcomm overlay built a session that named QNN and
  ran every node on CPU: 18 cameras "over capacity" with nothing saying why
  (Ventuno Q, 2026-11-01). The node is checked before the plugin is
  attached; without it the detector runs on the classic CPU list,
  `tier0_detector_backend` shows `requested != effective`, and the log names
  the missing file and the overlay. The startup line now carries
  `flavour=` and `providers=`, and the capacity warning says what the
  detector runs on.

- **A plain `docker compose up -d <service>` no longer drops the hardware
  flavour.** `start.sh` resolved `OPENNVR_ACCEL=auto` into overlays and
  `DETECT_*` values that lived only in its own environment, so any compose
  command run by hand in the checkout — adding the fake-camera rig,
  restarting one app — rebuilt every service whose config differed as the
  plain cpu image with no NPU device. `start.sh` now writes `COMPOSE_FILE`,
  `COMPOSE_PROFILES`, the values the flavour filled and the device group ids
  into `.env`, which Compose reads on every invocation; a value a previous
  flavour filled is reset when the flavour changes, and an operator's own
  value is never overwritten. Passing `-f` by hand still replaces the set
  (README and `docs/HARDWARE.md` say so).

- **Camera agent: a selected camera no longer breaks the LLM's cached
  prompt prefix.** The UI's selected camera went in as a second system
  message; Ollama collates system messages ahead of the tool schemas, so
  every turn with a camera selected re-prefilled ~4k tokens (measured:
  1,267 of 4,958 reused, 288 s of eight ARM cores). The hint now rides in
  the user turn with the clock and the router's hint. The pre-warm records
  a fingerprint of what it cached; a turn whose prefix differs logs which
  part (system prompt or tool schemas) and marks the trace; a tool rebuild
  that changes the prefix re-warms it; the voice pipeline keeps the clock
  out of the system prompt too. A caller whose camera scope differs from
  the full roster still misses, and the warning now says so.

- **Smart Doorbell no longer announces a known person as a stranger first.**
  Every polled frame used to be judged alone, so the side-on, blurred first
  frame of an approach fired `unknown_visitor` and the clean frame a second
  later fired the name. The doorbell now decides per visit (`visits.py`): a
  face opens a visit, a match ends it at once, and only a visit that runs
  `decision_hold_seconds` (4 s) without a match is called a stranger, from
  its largest face. A miss whose nearest enrolled face came within
  `unknown_score` (0.35) of the threshold is recorded as "unclear" on the
  wall and not alerted; faces narrower than `min_face_px` or below
  `min_face_confidence` are not decided from. A stranger that matches later
  is upgraded in place: the `known_visitor` alert carries
  `evidence.supersedes` and a `supersedes:<id>` tag, the tile leaves the
  wall, the feed line is corrected, and the bell does not ring twice. All
  five knobs are catalog params and apply live. Needs ai-adapter 0.1.11 for
  the band and the gate (the InsightFace miss reply now carries
  `similarity` and `confidence`); the hold works with any adapter.
- **`auto-update enable` works on Linux.** The command the app and the
  script showed was `sudo ./start.sh auto-update enable`, which start.sh
  refuses (it never runs under sudo), and without sudo the script refused
  too. It now runs as the normal user and writes only the systemd unit
  through sudo, like the host agent.


- **Add Camera no longer prints a SOAP fault, and a camera whose clock is
  off can still be added.** When a camera refused the ONVIF login the
  dialog showed the raw `<s:Envelope … ter:NotAuthorized …>` text. A camera
  answers the same fault to a correct password when its clock is more than
  a few minutes from ours (WS-Security checks the `Created` timestamp), so
  core now reads the camera's clock with the unauthenticated
  GetSystemDateAndTime after both schemes refuse, retries once with the
  timestamp in the camera's time when the clock is off, remembers the
  offset for that camera, and otherwise answers a 401 that says what to
  check: the ONVIF account (often separate from the web login, or ONVIF
  turned off) and, when measured, the clock skew in minutes. The dialog
  shows that sentence; any other camera error is reduced to its fault code.

- **A USB webcam on a Docker Desktop machine goes live (#900).** The host
  agent's ffmpeg publishes the camera's path and its `-sub` from one
  capture, but core only created the sub path for a webcam MediaMTX serves
  itself on Linux. MediaMTX refused the sub, ffmpeg exited a second after
  starting, and the camera stayed "Disconnected", retrying every minute.
  Every provisioner now asks `local_webcams.provisioning_for` what a webcam
  needs and creates the sub through the one place that makes sub paths:
  camera create and edit, `POST /cameras/{id}/provision-mediamtx`, the
  startup reconcile, and core's boot loop. The last two also stop a core
  restart from replacing a Linux USB webcam's path without its capture
  command.
- **One webcam feeds one camera.** A server webcam already feeding a camera
  is refused with a 409 on create and on edit, whatever `force` says (a
  second capture of the device fails "device busy" for ever); the Linux
  webcam list now says which camera a webcam feeds, as the host agent's
  did, and needs `cameras.manage`. In the browser, a camera this tab
  already publishes is shown "in use" and cannot be added or started for
  a second camera.
- **Deleting a browser webcam lets the webcam go.** Its publishing session
  kept retrying against the deleted camera, holding the webcam open with
  its light on, until the tab closed. Deleting stops it, and a session
  whose camera is gone (deleted in another tab or on another device) ends
  instead of retrying.
- **Turning USB webcams on on Linux actually gives MediaMTX ffmpeg (#904).**
  The webcam overlay's MediaMTX built under the same image name as the
  default one, so `WEBCAMS=on` reused the image already on disk and every
  webcam path failed with `exec: "ffmpeg": executable file not found`. It
  is now its own image, `opennvr/mediamtx-webcams:local-build`.
- **Add Camera → Webcam → OpenNVR server says what to do on that server
  (#904).** A Linux server with webcams off was told to install the host
  agent with `.\start.ps1`, guessed from the browser's OS. It now says to set
  `WEBCAMS=on`; on Docker Desktop the agent's install command is the
  server's own (`OPENNVR_HOST_OS`, written by the launchers), or both when
  unknown. With the overlay in place and no webcam plugged in, the dialog
  says "plug one in" instead of offering the agent.
- **`VIDEO_GID` reaches Compose.** `start.sh` exported it from inside
  `$(compose_args)`, a subshell, so it never left; it is now written to
  `.env` with the other host values. Hosts whose `video` group is not 44
  could not open the webcam.


## [0.1.10] — 2026-10-31

### Added

- **Per-device detector benchmark.** `python -m detect_pipeline.bench
  --latency N` times the Tier-0 detector on whole frames and reports
  ms/frame (median, p90, min) after untimed warm-up runs. `--providers`
  takes the `DETECT_ONNX_PROVIDERS` syntax (`OpenVINOExecutionProvider:NPU`,
  `:GPU`, `:CPU`), so one model on one clip gives a row per device. Each row
  names the provider ONNX Runtime really ran on, and a run whose accelerator
  fell back to CPU prints a warning and exits 2. Also `--backend`,
  `--input`, `--threads` (ORT CPU pool for a baseline) and `--max-frames`
  (bounds a live RTSP source). The gated run now builds the detector
  outside its timer, so an NPU's graph compile no longer counts against
  its fps. `docs/HARDWARE.md` has the command for an NPU host.

### Fixed

- **`tier0_detector_backend` now shows an accelerator fallback.** `requested`
  was taken after ONNX Runtime had dropped a provider the wheel lacks, or
  after a session that failed to build had been rebuilt on CPU, so in exactly
  the two cases the metric exists for it read `requested=CPU, effective=CPU`
  and the documented `requested != effective` check never fired. The original
  request is kept; the startup log warns once in both cases.

## [0.1.9] — 2026-10-31

### Added

- **Public night-yard Look cases.** 58 `yard_threat` cases from openly
  licensed datasets (ENA24 animals, MEVA CCTV people and empty scenes),
  listed in `examples/camera-agent/tools/look_cases_public.csv` and
  fetched by `tools/fetch_look_public.py`; no picture is in the repo.
  `look_eval.py --max-side` shrinks pictures before the model sees them.
  First run, `qwen3-vl:2b-instruct` on CPU: 26/58 at full size (18 steps
  out of time), 35/58 at 768 px with p95 52 s; strangers taken for guards
  is the failure to fix (MODELS_AND_LATENCY.md).

- **Tour editor redesign.** The tour's name, on/off and summary sit on one
  row, and its settings open in a dialog. Each page shows how many of its tiles
  have cameras, the top bar counts how many of your cameras are on the tour, and
  **Save tour** warns when some are left out. The camera list says where each
  camera is used, marks those **Not on tour**, and highlights the camera on a
  clicked tile. **Add remaining** replaces **Add all**, so adding never repeats
  a camera. A full page offers to put the camera on a new page, removing a page
  with cameras asks first, and the preview is drawn as the screen it stands for.
  From 1280 px wide the editor fits the window and its lists scroll inside
  themselves. A running wall has one **Edit this page** button in place of
  **Arrange** and **Edit this tour**: it opens that page in the same editor,
  with **Edit whole tour** for the rest, and comes back to the wall on that page.

- **Accelerate: safe defaults and no crash on a missing accelerator.** On the
  `intel` flavour each adapter follows its own `<NAME>_ONNX_PROVIDERS`, then
  `ADAPTER_ONNX_PROVIDERS`, then a default that is an accelerator only where
  the model is proven: yolov8 on the iGPU, the pose adapter on the NPU,
  InsightFace / plate OCR / package detection on CPU. The Tier-0 detector
  falls back to CPU, with an error and `requested != effective` in
  `tier0_detector_backend`, when ONNX Runtime cannot start on the requested
  device instead of leaving detect-pipeline in a restart loop
  (the adapters do the same, ai-adapter #74). `docs/HARDWARE.md` gains a
  "What runs where" table.

- **OpenNVR Accelerate: Qualcomm Hexagon NPU (`-qualcomm` flavour).** A
  third hardware flavour of the detect-pipeline image: `ACCEL=qualcomm`
  adds `onnxruntime-qnn`, the Qualcomm AI Runtime *plugin* execution
  provider, next to plain ONNX Runtime. `start.sh` picks it on `auto` when
  an arm64 host has the Hexagon compute DSP (`/dev/fastrpc-cdsp`) —
  Dragonwing IQ8 / QCS8275 and Snapdragon boards on Qualcomm's Ubuntu —
  via `docker-compose.accel-qualcomm.yml`, which lends the container the
  DSP node and the host's two fastrpc libraries. The Tier-0 detector then
  runs on the HTP (`DETECT_ONNX_PROVIDERS=QNNExecutionProvider:htp`); the
  service registers the plugin library itself (`onnx_detector
  .register_plugin_providers`), so a plugin provider is no longer dropped by
  the "requested ∩ available" filter, attaches it by device, and caches
  its compiled graph next to the model (`<model>.QNNExecutionProvider
  .ctx.onnx`) so the detector pool's sessions after the first skip the
  ~6 s compile; that cache is also how `tier0_detector_backend{effective}`
  tells an NPU that took the graph from one whose device failed (the
  session keeps listing the provider either way). New
  `DETECT_ONNX_PROVIDER_OPTIONS=key=value,…` passes any provider option
  through. Decode stays in
  software; adapters stay on their cpu images. Measured on an Arduino
  Ventuno Q (QCS8275): see `docs/HARDWARE.md`.

- **Cameras page: bulk actions, grid view, pause recording.** Tick
  cameras (or "Select all", then "Select all N cameras" across every page
  matching the filters) and use **Actions** to set or clear location, turn
  detection on/off, activate/deactivate, pause or resume recording, assign
  permissions or delete. An **All / Active / Inactive** switch with counts
  replaces "Active only" (`GET /cameras/` takes `status=` and returns
  `counts`; `active_only` still works), and the table has a Status column.
  A **Grid** view shows each camera's still with its stream and recording
  state, in S/M/L tiles; clicking a card selects it, and **Live** opens the
  camera in a dialog over the page. Recording can now be paused from the
  page (per camera or in bulk, for 15 min to 24 h or until resumed) where
  Settings → Recording allows pausing; the list shows who paused it and
  until when (`recording_pause` on each camera). Live View's Tours menu
  gains **New tour**.

- **OpenNVR Accelerate: hardware flavours.** The detect-pipeline image now
  builds in flavours from one Dockerfile (`ACCEL=cpu|intel`); the `-intel`
  tags carry `onnxruntime-openvino` plus Intel's VA-API, OpenCL and NPU
  user-space, so an Intel iGPU decodes the cameras and the Tier-0 detector
  runs on the NPU or iGPU through OpenVINO. One setting selects it:
  `OPENNVR_ACCEL=auto|cpu|intel` in `.env` (auto finds an Intel render
  node), which makes `start.sh` add `docker-compose.accel-intel.yml` (and
  the NPU device overlay when `/dev/accel/accel0` exists) and fill the
  decode/detector defaults (the NPU when the host has one, else the iGPU —
  pinned, not AUTO, which warms up on CPU). `DETECT_ONNX_PROVIDERS` takes a `:device` per
  provider (`OpenVINOExecutionProvider:AUTO:NPU,GPU,CPU`, `:NPU`, `:GPU`,
  `CUDAExecutionProvider:1`). ORT's silent fallback to CPU is now logged
  and exported as `tier0_detector_backend{backend,requested,effective}`.
  Support matrix and benchmark protocol: `docs/HARDWARE.md`.

- **OpenNVR updates itself, if you let it.** Each release now ships a
  signed manifest (`release-manifest.json`, Ed25519, keys in
  `server/updater/keys.json`) naming its commit, image digests, pins and
  database revisions. `./start.sh update` (`.\start.ps1 update`) checks
  it, downloads everything first, backs up the database, keys and `.env`
  under `backups/`, switches, checks the new version is healthy and rolls
  back (database included) if not; `update --restore <backup>` is the
  escape hatch. Settings → OpenNVR Updates shows what was found, the
  release notes, history and progress, has **Update now**
  (`system.update`, admins only, new) and the policy: off (default),
  notify, manual, or automatic in a maintenance window, patch releases
  only unless widened, after a per-site delay that urgent releases skip.
  `start.sh auto-update enable` installs the host runner (systemd,
  launchd or a Scheduled Task) that does the work; the app only leaves it
  a request in `data/update-requests/`. Air-gapped sites: offline
  bundles (`scripts/make-offline-bundle.py`, also as deltas against a
  base version) applied with `update --bundle`, or one internal mirror
  for many NVRs via `UPDATE_SOURCE_URL`. A withdrawn release is never
  offered (signed `release/revocations.json`). Results and new versions
  arrive as alerts. An `edge` channel follows `main` for test sites.
  Home Assistant's update entity can install, with a token that has the
  new `system.update` scope (contract 1.2.0, feature `update_install`).

- **Camera tours are pages.** A tour is now a list of pages, each one
  screenful: a layout, the camera on each tile, and how long it shows.
  What the editor shows as a page is exactly what the wall shows, and the
  wall reads "Page 2/5". Steps that paged through more cameras than their
  layout held are gone: adding more cameras than fit (e.g. **Add all 20
  from North** on a 9-tile page) fills the page and puts the rest on new
  pages right after it, and choosing a smaller layout moves the cameras
  that no longer fit the same way; the editor says how many went where.
  The API takes and returns `pages` (`steps` is still accepted, and still
  returned alongside for one release, for walls running the older app); a
  page with more cameras than its layout has tiles, including every tour
  saved as steps, is split into consecutive pages with the same label,
  layout and time on save and on read, exactly as the wall showed it. No
  schema change: the `camera_tours.steps` column now holds pages.

- **Camera tours: empty tiles, placing on a tile, a tours table.** Taking a
  camera out of a tour page (in the editor, in Arrange, or by binning it)
  now leaves its tile empty instead of moving every later camera up, so a
  wall keeps its arrangement; **Close gaps** packs the cameras again. A
  page's `camera_ids` may hold `null` for an empty tile (trailing ones are
  trimmed; a duplicate's second tile is left empty). The editor's preview
  places cameras like Arrange: click a tile then a camera, or drag a camera
  onto a tile; both say when the camera was already on the page and moved.
  The tours settings page has a cards/table switch and a search, with only
  the list scrolling, and Live View's Tours menu scrolls and searches.

- **Camera tours for display boards.** A tour cycles a screen through
  sets of cameras: 20 North cameras for a minute, then 20 South, and
  round again. Build them under Settings → More Settings → Camera Tours
  (`cameras.manage`); run one from Live View's **Tours** button or open
  its display link (`/display/tour/<id>`, the wall with no app shell) on
  the board. A page can use any Live View layout or a plain grid up to
  8×8, and a whole camera Location can be added at once. An alert on a tour camera can take over
  the wall for a set time and then hand back to the tour (per tour: which
  alerts, which cameras, how long, a cool-down); a chip always shows what
  comes next and when. The editor is a page of its own with camera
  pictures, drag-to-reorder and a page preview, and opens from a running
  wall; **Arrange** on a running wall (in the app) removes, swaps and
  replaces cameras on the page on screen. The next page starts early,
  hidden, so it is playing when it shows, with a crossfade or a cut (per
  tour), and a tile waiting for its video shows the camera's last frame.
  Every viewer sees only their own cameras. Tiles play the
  substream and fall back to the main stream per camera. New table
  `camera_tours` and its `settings` column (two additive Alembic
  revisions); `GET /tours/thumbnails/{id}` serves small cached stills for
  the editor without holding a stream open; `GET /streams/{id}/info`
  takes an opt-in `include_sub=true` and is unchanged without it. Live
  View's own grid and the dashboard wall are untouched.

- **Camera import and export.** Cameras → Import takes a CSV or Excel
  file: one row per camera, or one row per NVR/DVR with `channels` and a
  `vendor` (Hikvision, Uniview, Dahua, CP Plus, or an RTSP URL with `{ch}`)
  that becomes a camera per channel. A preview shows what every row would
  do (new, update, unchanged, duplicate, error and why) before anything is
  saved; the import then runs in the background through the same create
  and update code as the Cameras page, a few cameras at a time, and is
  audited. Re-importing a file changes nothing and nothing is ever deleted.
  Cameras → Export writes the cameras the operator manages, filtered as
  the list is, in the same columns; passwords and RTSP logins only with
  the operator's MFA code. Template in both formats. New endpoints under
  `/cameras/export` and `/cameras/import`; `openpyxl` added to the server.

- **The Look eval.** `examples/camera-agent/tools/look_eval.py` runs a
  site's labelled pictures through the workflow's Look step (the SDK's
  `run_ai_step`, two templates in `tools/look_templates.yml`: who is at
  the gate, and what is in the yard at night) and gates each template on
  the Wilson lower bound of its pass rate and its p95 seconds. The labels
  are a CSV kept in a spreadsheet, checked before any model runs. No
  accuracy until the site pictures arrive; a 4-frame plumbing check on
  CPU put a vision Look step at 13-53 s (MODELS_AND_LATENCY.md).

- **Workflow runs are recorded.** Three tables, one Alembic revision:
  `workflow_runs`, `workflow_run_steps` and `workflow_tool_calls` (RFC
  #620, §8). `server/workflows/ai_steps.py` runs an AI step inside a run:
  the step's row and inputs are written before the model is called, then
  its outcome, the rule that decided and every model and tool call. A step
  waiting on an `ask` tool keeps its state on the row and resumes from it
  after a restart. Steps that set no limits get the box's hardware class
  (GPU when `DETECT_HWACCEL` is an accelerator, else CPU).

- **The workflow file's `ai:` step, checked and run.**
  `opennvr_app_sdk.workflows`: `check_ai_step()` lists everything wrong
  with a step (an actuator or unknown skill as a tool, a rule naming an
  unknown field or outcome, an outcome with no path, a placeholder in the
  instructions, YAML's unquoted yes/no), and `run_ai_step()` runs a Look or
  Investigate step to its outcome, its path, the `workflow_run_steps` row
  and the trace rows; an `ask` tool suspends into the row and
  `resume_ai_step()` carries on. Defaults for #620's open questions: rules
  required in Investigate, optional in Look; the hardware class comes from
  the engine (CPU when unset); the severity cap is the `alert` action's.
  `Decision.rule` now says which rule fired.

- **Rule tables in AI steps.** `DecisionSpec(rules=...)`: the model reports
  typed facts, a reason and a confidence, and the first matching `Rule`
  decides; no match is `unsure` (`no_rule`). The Investigate eval gains
  `--rules`, a rule table frozen before 20 new held-out cases were written,
  and the raw runs. On the held-out cases the rules did not raise the pass
  rate (granite4:micro 29 → 30/60), and the original cases overstate the
  models (45/60 there); see MODELS_AND_LATENCY.md.

- **App SDK 0.9.0.** Publishes the Look step of an AI workflow —
  `opennvr_app_sdk.agent.run_look()` with `DecisionSpec`, `Decision`,
  `Limits` and the trace rows (#651) — and the registry's
  `open_vocab_detection` task in the validator's known set, both of which
  0.1.8 shipped on `main` without a PyPI release. Additive; nothing in
  0.8.0 changes.

- **App SDK 0.10.0.** Publishes the Investigate step:
  `opennvr_app_sdk.agent.run_investigate()`, `resume()`, `Suspended` and
  `Tool` (#670, #674), which `main` carried since 0.9.0
  without a PyPI release. Additive; nothing in 0.9.0 changes.

- **App SDK 0.11.0.** Publishes what `main` carried since 0.10.0 without a
  PyPI release: rule tables (`DecisionSpec(rules=...)`, `Decision.rule`
  says which rule decided), the workflow file's `ai:` step checked and run,
  and a failing first NATS connect logged as one warning instead of a
  traceback per attempt. Additive; nothing in 0.10.0 changes.

- **The SDK runs an Investigate step.** `run_investigate()` calls the
  step's tools, then decides in a separate call (RFC #620). Every call goes
  through one gate: tools off the step's list or `unavailable` are refused,
  bad arguments go back to the model, and a tool that moves things cannot be
  built at all. A tool in `ask` mode suspends the step with its state as
  plain JSON; `resume()` carries on, after a restart if need be, and the
  time spent waiting for a person is not counted.

### Changed

- **`:latest` is the last release.** The core, detect-pipeline and
  camera-agent images now move `:latest` only on a `v*` release tag; it
  used to follow every merge to `main` as well, so an install with no
  `CORE_TAG` pin could pick up untested builds on its next pull. Use
  `:main` for the bleeding edge. Catalog app images keep their old policy,
  because the app catalog advertises `:latest`.

- **The Investigate cases answer like the real tools.** A failure analysis
  of granite4:micro's failing runs found fixtures that answered made-up event
  ids and a search default that hid visits; both now behave as the tools do,
  with a test. granite4:micro stays at 45/60; qwen3:1.7b goes from 21 to 16,
  having been rewarded for inventing ids. The remaining failures are the
  model deciding against its own evidence (MODELS_AND_LATENCY.md).

- **The Investigate eval runs the SDK's `run_investigate()`.** The harness
  kept its own copy of the step loop, and the two drifted: a rewording in
  the library cost granite4:micro 7 runs in 60 before the copy could show
  it (#674). Now the gate measures the code that ships; the harness keeps
  only the fixture tools and the scoring. `--combined` is gone (its finding,
  that the decision needs its own call, is in MODELS_AND_LATENCY.md).

### Fixed

- **Dropdown arrows sat flush against the right edge** on every page. One
  global rule now draws them, in place of the per-page workarounds.

- **`start.sh` checks the Compose version and puts every container back on
  every network it declares.** Compose 2.24.x — what Ubuntu 24.04's
  `docker-compose-v2` package ships — attaches a container's networks one at
  a time after creating it and randomly drops one (docker/compose#11533,
  fixed in 2.26.1). On the Ventuno Q benchmark board `opennvr-core` came up
  on `opennvr_apps` only: 1,900 "could not translate host name db" errors in
  45 minutes while its health check stayed green, and `nats` lost
  `opennvr_apps` the same way. Pre-flight now warns below 2.26.1 with the
  upgrade path, and after every `up` the resolved config is compared with
  what Docker actually attached; a missing secondary network is reconnected
  and said out loud. Services with a single network, in a profile or overlay
  this run was not told about, or in `network_mode`, are left alone.
  `tests/host-hardening/test_compose_networks.sh` (12 checks, fake `docker`
  on PATH).

- **The MediaMTX signing key pair no longer tears itself on first start.**
  On a fresh install MediaMTX fetched the JWKS while the first stream token
  was minted; both threads saw no key files, both generated a pair, and the
  two unlocked writes interleaved — the public key on disk belonged to a
  private key that no longer existed, so every live view was rejected until
  someone rewrote the file by hand (hit on the Ventuno Q benchmark board).
  Key creation now runs under a thread lock plus a file lock on the keys
  volume, each file is written to a temp name and renamed into place, and a
  pair that is already torn (or a public file that is missing or corrupt) is
  repaired from the private key on load instead of minting tokens MediaMTX
  rejects. `server/services/mediamtx_jwt_service.py`, nine tests in
  `server/tests/test_mediamtx_jwt_keys.py`.

- **`start.sh` read `.env` values with their inline comments.** `get_env_var`
  returned `auto   # auto (cvdnn …)` for the `DETECT_ONNX_BACKEND=auto` line
  `.env.example` ships, so the accelerator flavours' `""|auto)` match never
  fired and the Tier-0 detector stayed on the OpenCV path with the NPU
  passed through and idle. The reader now strips unquoted inline comments
  and surrounding whitespace, as compose does. Belt and braces: with
  `DETECT_ONNX_BACKEND=auto`, requesting execution providers now resolves to
  the `ort` backend by itself — an accelerator is only reachable through it.

- **VAAPI decode on Intel iGPUs actually works.** The detect-pipeline image
  carried only Mesa's AMD VA-API driver, so `DETECT_HWACCEL=vaapi` on any
  Intel box (N100, Core Ultra, …) failed libva init and silently fell back
  to software decode — while core promoted those cameras to the main
  stream. The image now ships Debian's `intel-media-va-driver` (iHD);
  verified H264/HEVC hardware decode on Arrow Lake.

- **The "today" search tests no longer fail just after midnight.** The API
  parsed "today" against the wall clock while the rows were stamped a few
  minutes earlier, so a run near local midnight put them on yesterday
  (`[] == [1]` in CI). The tests now pin the search parser's clock to the
  rows' and keep that clock clear of midnight; checked with the local time
  set to 23:59:50, 00:00:30, 00:01:30, 00:04 and 00:39.

## [0.1.8] — 2026-10-17

Better defaults, each one measured. The agent's model, its speech to
text, the always-on detector, the vision model on a GPU and the
embedding model all change, and
every change is a number in `examples/camera-agent/MODELS_AND_LATENCY.md`
with the harness that produced it beside it. The catalog says what
hardware an app or an adapter needs and whether this box has it.
Adapter release 0.1.8 ships alongside with the same version number.

Upgrading: set `CORE_TAG=0.1.8`, `ADAPTER_TAG=0.1.8`,
`YOLO_POSE_ADAPTER_TAG=0.1.8`, `OPEN_VOCAB_ADAPTER_TAG=0.1.8` and
`STT_ADAPTER_TAG=0.1.8` in `.env`; `docker compose pull && ./start.sh
up`. The detector's weights-init copies `yolo26n.onnx` beside your
volume's `yolov8n.onnx`; the embedding store re-embeds history by
itself; `OLLAMA_MODEL` and `STT_ADAPTER` only change for installs that
take the new `.env.example` defaults.

### Added

- **Hardware requirements on the catalog, derived from the tasks.** Every
  task in `tasks.yml` now carries its bar as numbers (`hardware.cores`,
  `ram_gb`, `gpu`) beside the prose; an app's bar is derived from its
  `requires_tasks` and an adapter's from its `tasks_advertised`
  (`services/hardware_profile.py`), and the box's own cores (after the
  cgroup quota), RAM and accelerator decide a verdict: fits, fits
  tightly, or short, with reasons. Shown as a badge on the App Catalog
  cards and detail pages and on the AI Adapters page; served on
  `GET /api/v1/apps/index`, `/api/v1/apps`, `/api/v1/adapters/index`,
  `/api/v1/ai-models/capabilities` and the new
  `GET /api/v1/system/hardware`. Advisory, never a gate.

- **Three more measurement harnesses** beside the camera agent, with
  their October 2026 results in `MODELS_AND_LATENCY.md`:
  `tools/stt_eval.py` (+ `stt_synthesise.sh`) for speech to text on the
  agent's own phrasings, `tools/tts_eval.py` for the voice (real-time
  factor and intelligibility), `tools/retrieval_eval.py` for an OpenCLIP
  embedding checkpoint on coco128. They are what chose Parakeet, kept
  Piper, and chose SigLIP 2.

- **The SDK runs a Look step.** `opennvr_app_sdk.agent.run_look()` asks a
  model once, with the output constrained to the step's options, and returns
  a typed `Decision` (RFC #620). It never raises: a model that is down, a
  step out of time or an answer the step does not allow decide "unsure"
  with the reason. With `DecisionSpec`, hardware `Limits`, and `TraceRow`
  for the workflow trace. Images work over Ollama and OpenAI-compatible
  servers.

- **Investigate eval cases.** `examples/camera-agent/tools/investigate_eval.py`
  runs 20 Agentic Workflows AI steps (RFC #620) with recorded tool results,
  scores decisions against the Wilson-bound gate, and measures confidence
  signals. First result, in MODELS_AND_LATENCY.md: no CPU model qualifies
  for Investigate, and the decision needs its own call.

- **App SDK 0.8.0.** Publishes `opennvr_app_sdk.agent`, which 0.1.7
  added on `main` (the model clients with schema-constrained output and
  the read tools' shared definitions, #636 and #637), so an app can
  `pip install opennvr-app-sdk` and get it. Additive; nothing in 0.7.0
  changes.

- **Open-vocabulary detection in the catalog.** A new task,
  `open_vocab_detection`: a box and a score for any phrase the caller
  writes — "red truck", "forklift", "person wearing a hard hat" — where
  the always-on detector knows only its eighty classes. The adapter
  (OWL-ViT v2, `ghcr.io/open-nvr/open-vocab-adapter`, ai-adapter #60)
  is listed in `adapters_index.yml` and composed under the `open-vocab`
  profile in `docker-compose.apps.yml`; weights baked into the image,
  no network egress, boots on a sealed box. On demand, not per frame: seconds a
  frame on CPU. An app declares `requires_tasks: [open_vocab_detection]`
  and asks it a phrase; the App SDK's validator knows the task.

### Changed

- **`qwen3-vl:2b-instruct` is the vision model on an accelerator**, in
  place of `gemma3:4b`. Measured on coco128 through the adapter's own
  call path: no false yes in 126 absent-object questions, the best
  people counter (within one 50/61), nothing unanswered, 3 s a frame on
  a GPU with every further question on that frame free; a gigabyte
  smaller than gemma. Moondream keeps CPU: Qwen takes ~18 s to encode a
  frame on four cores. The plain `qwen3-vl:2b` tag is the thinking
  build and the reason the first run looked worse.

- **A model change behind the embedding adapter re-embeds the store.**
  `event_embeddings.model` now records the producer as
  `<adapter>:<model version>`; a vector from another producer is
  replaced by the enricher, and the backfill walks history again when
  any such vector exists, at its own pace. Written for the move from
  CLIP ViT-B/32 (512-d) to SigLIP 2 B/16 (768-d) in the `clip` adapter
  (ai-adapter, measured mAP 0.672 vs 0.571 on coco128 retrieval), which
  search would otherwise have skipped row by row.

- **Parakeet is the agent's speech-to-text.** `STT_ADAPTER` picks the
  image in the whisper slot (`parakeet`, the default, or `whisper`); the
  service name, port and result shape are unchanged, so the agent's
  `whisper_url` is untouched. Measured on the agent's own phrasings:
  Parakeet TDT 0.6B v3 (onnx-asr, int8) WER 1.4 % at 0.31 s an utterance
  on four cores, faster-whisper base.en 3.3 % at 1.42 s. Parakeet does
  not translate and has no Hindi; `STT_ADAPTER=whisper` keeps those.
  Catalog entry `parakeet-asr`.

- **`granite4:micro` is the agent's default model.** Measured on both
  harnesses against the catalog's candidates: 44/60 on the Investigate
  step where `qwen3:1.7b` scores 21/60, because it calls the tools it is
  given before deciding; 45/45 on the chat cases with the router. About
  twice the seconds a turn on CPU. The installer suggests it on any box
  with 4+ cores or a GPU; `qwen2.5:0.5b` stays the floor and `qwen3:1.7b`
  the fast pick. The model catalog is the measured top five
  (`qwen2.5:0.5b`, `granite4:micro`, `qwen3:1.7b`, `granite4:micro-h`,
  `granite4:tiny-h`); `qwen2.5:1.5b`, `qwen2.5:3b`, `qwen2.5:7b` and
  `llama3.2:3b` are dropped. Numbers in
  `examples/camera-agent/MODELS_AND_LATENCY.md`, "Measured again".

- **The always-on detector is YOLO26n.** The weights image bakes
  `yolo26n.onnx` (ultralytics 8.4.177, assets v8.4.0) exported with the
  same flags as before, so it emits the same `(1, 84, 8400)` tensor and
  the decode in the detect pipeline and the yolov8 adapter is untouched;
  verified on real frames. Measured on a 4-thread CPU: 62 ms a frame
  against yolov8n's 75, official COCO mAP 40.9 against 37.3, 9 MB. The
  weights-init copies the new file beside an older volume's
  `yolov8n.onnx`; the adapter is told the name through
  `YOLOV8_WEIGHTS_FILE` (adapter release 0.1.7). Same AGPL-3.0 licence.

- **The embedding model is SigLIP 2.** Adapter release 0.1.8 moves the
  `clip` adapter from CLIP ViT-B/32 (512-d) to SigLIP 2 B/16 (768-d,
  Apache-2.0): coco128 text-to-image retrieval mAP 0.672 against 0.571.
  The store re-embeds itself on upgrade (above), at the backfill's own
  pace; search's `semantic.note` says "Mixed producers" while it does.

## [0.1.7] — 2026-10-13

A security release: **upgrade every install that has more than one
user.** Five surfaces checked that the caller was signed in but not which
cameras they may see. A site with a single administrator
was not exposed, since that account can already see every camera.

Upgrading: `.env.example` pins `CORE_TAG=0.1.7`; copy it into your `.env`,
then `docker compose pull && ./start.sh up`. The adapter images are
unchanged at 0.1.6 (`ADAPTER_TAG`, `YOLO_POSE_ADAPTER_TAG`). No migration.
The core image now carries the App SDK (see Added); nothing to configure.

### Security

- **AI detection results are scoped to the caller's cameras
  (GHSA-fpp6-xfgg-f4h3).** `/api/v1/ai-detection-results` let any
  signed-in user list every camera's detections and captions, read or
  delete any result by id, write results onto any camera, and delete the
  whole history with `DELETE /bulk/older-than/0`. Reading now needs view
  on the result's camera and writing or deleting needs manage; a result
  with no camera is visible to superusers only; an id the caller cannot
  see answers 404. The bulk delete covers only the cameras the caller
  manages and takes at least one day. Reported by Artur Chlebicki
  ([@Artur12555](https://github.com/Artur12555)).
- **A camera's configuration needs view on that camera.**
  `GET /api/v1/camera-config/{camera_id}` skipped the check the rest of
  that router applies, and the configuration holds the camera's source
  URL, credentials included, so any signed-in user could read any
  camera's username and password. Should the route ever be opened to API
  tokens, they receive the URL with its credentials redacted, the rule
  `rtsp_url` already follows. Found by the OpenNVR team while triaging the
  report above.
- **The AI recording listings are scoped to the caller's cameras.**
  `/api/v1/ai-models/recording-sessions` and `/api/v1/ai-models/recordings`
  listed every camera's recordings (times and file paths; playback itself
  was already scoped). A camera the caller cannot see answers 404. Found
  by the OpenNVR team while triaging.
- **Running inference needs view on the camera.** `POST
  /api/v1/ai-models/inference` captured a live frame from any camera and
  returned what the model saw, and `/inference/recording` analysed any
  camera's footage and filed the results under a camera of the caller's
  choosing. Both answer 404 for a camera the caller cannot see, and every
  recording segment must lie in a visible camera's folder. Found in
  review.
- **The compliance pages are scoped.** The security check and summary
  listed every camera's address, vendor and credential weakness to any
  signed-in user, and recording coverage every camera's recording counts;
  they now cover the caller's cameras. The access audit, which lists every
  user's actions and addresses, is a superuser's, as the audit log's own
  route already was. Found in review.

### Added

- **The read tools' definitions are shared between the camera agent and
  core.** The names, descriptions and argument schemas of the ten read
  tools (describe, snapshot, detect, faces, footage and history search,
  events, plates) now live in `opennvr_app_sdk.agent.tool_definitions`,
  moved verbatim from the camera agent. The agent and core's workflow
  engine each implement the tools, but advertise the same text, and a
  parity test fails if the agent's ever differs.

- **The SDK has model clients for AI steps, and core depends on the SDK.**
  `opennvr_app_sdk.agent` gives one `chat()` over Ollama and any
  OpenAI-compatible endpoint, with schema-constrained output (`format`) so
  an AI step's decision can only be one of the author's options, tool calls
  with parsed arguments, token counts, and errors that name the URL and the
  runtime's own diagnosis. It is the base of the Agentic Workflows AI step
  (RFC #620), shared by Phase 1's Look and Phase 2's Investigate. Core now
  takes the SDK from the repository (`server/pyproject.toml`, installed into
  the image by the Dockerfile).

### Fixed

- **Camera agent: `camera_ids` sent as text now works.** llama3.2:1b sends
  `"['front_door']"`, the tool description's own example copied as a
  string, and the whole string was looked up as one camera name, so every
  such call failed (43 times in the October benchmark). A JSON or Python
  list literal, or a comma list, is now read as the cameras it names. Only
  literals are read; nothing is evaluated.
- **The App SDK's source files all say Apache-2.0.** Nine files carried
  an AGPL header copied from core by mistake; the package was always
  Apache-2.0, as LICENSING.md says. A test now checks every file. The
  app template still writes the licence a developer picks.
- **User management names the field that failed validation**
  ("Username: String should have at least 3 characters"), and the form
  enforces the three-character minimum before submitting (#634, by
  [@KeuqS](https://github.com/KeuqS)).
- **Guard Scan Compliance installs from the App Catalog.** Its image was
  missing from the publish workflow, so the catalog's pull failed; a test
  now fails when a catalog app has no publish entry (#629).

## [0.1.6] — 2026-10-11

Search your footage in a sentence, and apps that became products. The
event store every visit lands in can now be searched in plain words, by a
person's name, by colour and vehicle type, and across cameras ("where did
it go?"), with semantic ranking once a CLIP adapter is installed. Nine
catalog apps gained their own pages (Tripwires, Loitering, Perimeter,
Left Items, Deliveries, Gates, Notifications, People, Entry Screening),
Guard Scan Compliance is new, and a camera's AI skills now follow the apps
selected for it.

Each component keeps its own version line: the platform and the adapter
images at 0.1.6, `opennvr-app-sdk` at **0.7.0** (its first publish since
0.5.0) and `opennvr-adapter-sdk` at **1.3.0** (its first publish since
1.2.0, with the `opennvr-adapter` CLI).

Upgrading: `.env.example` pins `CORE_TAG=0.1.6`, `ADAPTER_TAG=0.1.6` and
`YOLO_POSE_ADAPTER_TAG=0.1.6`; copy those three lines into your `.env`,
then `docker compose pull && ./start.sh up`. Footage Search 2.0 no longer
keeps its own index: reclaim the old volume with `docker volume rm
opennvr_footage_search_data`. PTZ now needs `ptz.control`, granted on
upgrade to every role that can view live.

The headline work, at a glance — every entry is below:

- **Search your footage in a sentence.** A Search page over the event
  store, people by name, routes across cameras, and semantic ranking.
- **Visits are described.** Captions, colours, vehicle types and plates
  become searchable; enrichment backs off when the box is busy, and search
  says "not yet" instead of "no".
- **Apps became products,** each with its own page, configured there
  rather than in the catalog, running only on the cameras picked for it.
- **Home Assistant:** built-in MQTT discovery now; a native integration
  built and tested, installable once `pyopennvr` is on PyPI.
- **Detections on the live view,** one box per object.
- **A faster, measured camera agent:** simple questions routed before the
  model, quicker CPU turns, Pipecat 1.12, `qwen3:1.7b` on 4-core CPUs.
- **A redesigned dashboard and interface, in English or French.**
- **Security:** MediaMTX's control plane authenticated, forged
  `X-Forwarded-For` ignored, integration secrets encrypted at rest.

### Security

- **MediaMTX's Control API and playback require a token.** They were
  exempt from JWT auth "behind localhost" while listening on all
  interfaces. Once MediaMTX joined the apps network, any app container
  could read hook secrets, add paths with `runOnInit` commands, or
  fetch any camera's footage. Core now sends a short-lived admin JWT,
  and playback URLs carry `?jwt=`. (#471)

- **A forged `X-Forwarded-For` no longer chooses the client IP.** The
  left-most hop, which the client writes, was trusted. That bypassed
  the device firewall, defeated the WebSocket ticket's IP binding and
  set the IP in audit rows. The header is now read from the right,
  past trusted proxies. The device firewall now also covers the events
  WebSocket handshake. (#491)

- **Integration secrets are encrypted at rest and masked.** MQTT, SMTP
  and webhook secrets in `integrations.config` were stored as plain
  JSON and returned verbatim by `GET /api/v1/integrations`. They are now
  encrypted with `CREDENTIAL_ENCRYPTION_KEY` and shown as `••••••••`.
  An edit that echoes the mask keeps the stored value, and existing
  rows are sealed at start-up. (#578)

- **An app could attach a claim to any visit.** `POST
  /internal/camera-agent/events/descriptors` accepted app keys without
  checking the app's cameras, and a claim can be a person's name. An
  app is now limited to its own cameras. (#542)

### Added

- **A live-eval harness for the camera agent.** `tools/eval_harness.py`
  runs a case file (`tools/eval_cases.yml`: the five cases in
  `AGENT_DESIGN.md` plus multi-turn and past-tense ones) against a running
  agent and scores, without an LLM judge, whether the right tool ran with
  the right arguments, who chose it, what it created and where the reply
  came from. Each case reports a pass rate and a model-only rate with a
  95% interval over `--repeat` runs, grouped by router tier, and `--out`
  writes the raw turns plus the model and router settings as JSON, so
  runs are only compared when configured alike. `/health` now reports
  `llm_temperature`, `llm_max_tokens` and the router settings for this.
  Needs a real model, so it is not run in CI; it refuses to start without
  `--throwaway`, since cases arm real alarms and clear the chat history.
  It only ever deletes what a case created: a collection it cannot read
  ends the case rather than reading as empty, a turn whose `/ask` failed
  is still diffed and cleaned up, and what is left is confirmed by
  reading back, not by the DELETE's status. Nothing from one case runs
  into the next: a background task is waited for after the turn that
  queued it (and what it creates is cleaned up), and a request that times
  out, drops mid-response, or a task
  that does not finish stops the run. A case whose expected item already
  exists is not run, since the agent would reuse it. A tool call that
  never ran, raised, answered "ERROR: …", or was a create that answered
  with a question does not count as the right tool; each trace step now
  says so in an `ok` field. Unquoted times in a YAML case file stay times
  (YAML 1.1 would read `18:00` as 1080). Clock times match
  by the agent's own parsing rules ("6pm" = "18:00", but "after 6pm" as
  an `after` value does not, since the agent rejects it), and a window's
  direction must agree ("before 18:00" is not "after 18:00").

- **The camera agent's turn trace says who chose each tool.** Every tool
  step in the trace `/ask` returns now carries `args` (as asked, before
  the handler normalises them) and `by`: `model`, `router` or `forced`
  (the anti-fabrication grounding, also marked in `detail`); a model
  call to the tool a tier-1 router hint named is also marked `hinted`,
  so an eval does not credit the model with a choice it was nudged to.
  Traced arguments are bounded: strings at 500 characters, lists and
  objects at 50 entries. A final `reply` step names where the answer
  came from (`llm`, `tool_fallback`, `roster` or `none`). A malformed or
  unregistered tool call — including arguments that arrive as a
  non-empty list or a number — is now traced instead of vanishing; an
  empty map sent as `[]` or `null` still runs. A `describe_camera` step
  names how it was answered (`vlm`, `detector-fallback` or `no-frame`)
  from that call alone, every path for a multi-camera call
  (`detector-fallback+vlm`), and none for a call that raised, never ran
  or named an unknown camera.
  Each turn now owns its trace: a background task or scheduled report
  running alongside a person's turn used to share one trace slot, so
  tool steps — and the vision label — could land in the wrong turn.
  `/ask` and `/converse` now return, and feed the latency medians from,
  their own turn's trace, and a bare wake word no longer re-records the
  previous turn's stages. Groundwork for the live-eval harness
  (Discussion #607).

- **ANPR scan mode: accurate, fast or auto, per camera.** The plate
  sweep OCRs up to four looks per visit and writes only when two agree
  — right for a gate, a minutes-long backlog on a road camera or a weak
  CPU, where the ANPR app had already alarmed on the first read while
  the Plates Read table stayed empty or late. The app's config form now
  carries `scan_mode` (`accurate` | `fast` | `auto`) and per-camera
  `scan_mode_overrides`; core's sweep reads them from the registry
  (`services/plate_policy.py`). `fast` = first accepted read wins, two
  looks at most, an 8 s re-sighting window, and the bus consumer writes
  the read at once instead of deferring to the sweep. `auto` is
  accurate while the sweep keeps up and fast while more visits are
  waiting for OCR than the box can run at once
  (`OPENNVR_PLATE_AUTO_BACKLOG`, default 3). Nothing changes for an
  install that does not touch the form.

- **Home Assistant.** OpenNVR now works with Home Assistant in two ways
  ([docs/HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md)):
  - a **native integration** plus its `pyopennvr` client library, under
    `integrations/home-assistant/` and not yet on HACS or PyPI. It offers
    cameras with WebRTC live view, controls, health sensors, alerts, the
    media browser, actions, notifications (media relayed through Home
    Assistant) and a dashboard card session;
  - **built-in MQTT discovery**: the MQTT integration type now works. With
    discovery on, it publishes the same devices and entities to Home
    Assistant's MQTT integration and runs commands as the API token it is
    bound to.

  The core changes behind them:
  - **API tokens** (`onvr_…`), limited by scopes, cameras and source
    addresses. A token never passes as a superuser;
  - correlation ids on requests and audit rows;
  - `/system/info` and a versioned contract (`server/contract/`);
  - camera stats, zones, live state, events WebSocket v2 with resume;
  - signed media links, and entity descriptors with typed commands;
  - site mode, search, PTZ presets and manual events;
  - recording pause, behind a site flag that is off by default.
  Design: `docs/design/home-assistant-integration.md`.

- **Bounding boxes on the live view.** Tracked objects are outlined over
  the video with their label, confidence and track id, one colour per
  class, drawn client-side on a canvas over the player — the stream is
  untouched and the recording stays clean. Toggled with a **Detections**
  button in the Live View toolbar (off by default; remembered per
  browser). Live only. Behind it, Tier-0's per-frame tracks now reach
  the browser at all: a new `tier0_track_consumer` bridges the NATS
  `opennvr.inference.tier0.<cam>.completed` subject onto the in-process
  bus as a `tracks` WebSocket event with boxes normalized to 0..1, and
  those events are subject to the same per-camera entitlement as the
  video. One shared socket serves every tile on the page.

  Three controls, at three grains. **Viewer:** the Boxes button, per
  browser. **Site:** `DETECTION_OVERLAY_ENABLED` (default on) gates the
  bridge for every consumer at once and is logged with the boot posture.
  **Per app:** apps can publish `overlay.boxes.v1` (SDK
  `publish_overlay`) — plate outlines, zones — and the catalog shows an
  Overlay switch for apps that declare it, off by default; the bridge
  forwards an app's boxes only when that switch is on. The camera-agent
  demo draws the same boxes over its own player (Boxes button on the
  camera screen): the agent consumes core's `/events/ws` as a platform
  service — so the site switch, each app's permission and the box maths
  are decided in exactly one place — and re-scopes every frame to the
  viewer's own cameras before it reaches the page. `POST
  /events/ws-ticket` now mints an unscoped *service* ticket for the
  `INTERNAL_API_KEY`; user tickets are unchanged and an app key is
  refused.

- **App SDK: the `App` facade — apps in one function.** Writing a first
  app required knowing about NATS subjects, inference envelopes,
  normalized bboxes, alert dispatchers and keyed TTL state before
  writing a line of the rule. `App` collapses that into a declaration
  and a decorated function:

  ```python
  app = App("driveway-watch", name="Driveway Watch", category="perimeter")

  @app.on_detection("person", zone="driveway", dwell=30)
  def loitering(event):
      event.alert(f"Person loitering on {event.camera}", severity="high")
  ```

  The facade owns the manifest (a `zone=` anywhere adds the per-camera
  zone editor on the app's page), the config dataclass (from
  `app.param(...)`, so `config.yml` and `event.config` cannot drift),
  per-detection fan-out, `dwell=`/`cooldown=` keyed per
  camera/label/track, and an `event.alert()` that fills in camera,
  correlation id, label, confidence, track, zone and dwell.
  `@app.on_event()` is the whole-frame escape hatch; `@app.on_setup()`
  runs once with the parsed config.

  It is additive: `App.detector_class()` compiles to an ordinary
  `Detector`, so the process, the manifest, the alerts and the contract
  surface are unchanged, and `Detector`, `FrameApp`, `AlertSubscriber`
  and `DomainEventSubscriber` remain the documented path for rules that
  outgrow the decorators. Every app already in the catalog keeps working
  without a change.

- **`opennvr-app dev` — run an app against a simulated camera.** Between
  `opennvr-app new` and a working stack there used to be Docker, a NATS
  broker, a KAI-C adapter and a real camera, which is a long way to go
  to find out whether a rule fires. `opennvr-app dev` walks a simulated
  object across the frame in-process and prints the alerts as they fire,
  annotating zone entry and exit, with `--label`, `--camera`, `--rate`,
  `--count`, `--still` and `--fast`. It drives the same `handle_event`
  path a real subscription uses, so what fires there fires in
  production. Works for facade apps and for plain `Detector` apps alike.

- **Every app now self-describes in OpenAPI 3.1 and AsyncAPI 3.0.** Core,
  KAI-C and the AI adapters are FastAPI and have always published
  OpenAPI at `/openapi.json`; the two surfaces that had no machine-
  readable spec were the app contract server (a stdlib HTTP server) and
  the event bus (not HTTP at all). Both are now generated from the app's
  own `AppManifest`, so they cannot drift from the app: a declared
  `Action` is a `POST /actions/{name}` path with a typed request body, a
  declared `Param` is a JSON Schema (with `x-opennvr-ui` for the
  catalog's geometry types), `has_ui` adds `GET /ui`, and
  `entitlement: license_key` adds `POST /entitlement/verify`. The
  contract server serves them at `/openapi.json` and `/asyncapi.json`,
  and `opennvr-app spec [--format asyncapi] [--yaml] [-o FILE]` prints
  them without running the app. Every example app in this repository
  generates a document that passes `openapi-spec-validator`.

- **A published API reference — [opennvr.org/sdk](https://opennvr.org/sdk).**
  mkdocs-material + mkdocstrings, so the site *is* the docstrings: there
  is no second copy of the API to keep current. `make sdk-site` builds
  it, `make sdk-site-serve` serves it with live reload. Alongside the
  generated reference it carries a quickstart, a concepts page (the four
  archetypes and how to pick one), six guides (rules, platform,
  surfaces, events, testing, selling), the cookbook index, the specs
  page and the licensing statement.

- **The SDK's 98 exports now have a documented front door.**
  `opennvr_app_sdk.API_TIERS` orders the public surface into seven tiers
  — front door (six names, the whole of a first app), archetypes, rules,
  platform, surfaces, events, config — and `__all__` is *assembled from
  it*, so the tiers cannot fall out of step with the exports. The site's
  navigation and its reference pages are generated from the same tuples
  by `scripts/gen_reference.py`. `tests/test_public_api.py` fails on a
  name in two tiers, in none, reachable but untiered, or exported
  without a docstring; `tests/test_docs_site.py` fails on a stale
  generated page, a dead nav link, an orphaned page or a broken code
  snippet.

- **A runnable example per SDK class** —
  [`sdk/opennvr-app-sdk/cookbook/`](sdk/opennvr-app-sdk/cookbook/), 19
  files covering `App`, `Detector`, `FrameApp`, `AlertSubscriber`,
  `DomainEventSubscriber`, `OpenNVR`, `AsyncOpenNVR`, `EventsClient`,
  `InferStream`, `ContractServer`, `DomainEventPublisher`, Tier-0,
  `keyed_state` / `Zone` / `Tripwire`, alerts and channels, the
  manifest's full vocabulary, selling an app, credentials and the
  roster, egress, and the testing helpers. Each says in its docstring
  what it demonstrates, and every one is imported and exercised by
  `tests/test_cookbook.py` — an example that references a name the SDK
  no longer exports fails in CI rather than misleading a reader.

- `AlertDispatcher.channels` — a read-only view of the delivery chain,
  for tests and for a "where do my alerts go?" state view.

- **[API_STANDARDS.md](docs/API_STANDARDS.md)** — the map of every API
  surface and the open specification that describes it, including what
  is deliberately *not* adopted and why.

- **Licensing is now legible from inside the SDK package.**
  `sdk/opennvr-app-sdk/LICENSING.md` and a `NOTICE` state the app
  boundary — an app talks to the AGPL core over NATS and HTTP and never
  links it, so a closed app carries no AGPL obligation — and both are
  installed with the wheel rather than living only on GitHub.

- **Footage search over the event store, with a Search page.** A
  sentence ("red truck at the dock yesterday") becomes editable chips —
  classes, window, cameras, plate — and is answered from the visit rows
  Tier-0 already writes, scoped to the operator's cameras
  (`GET /api/v1/search`; `parse=false` for chip-driven callers). Results
  are evidence thumbnails that open Recordings at that instant
  (`?camera=&at=`), every skill claim is a one-click filter, and an
  answer block counts the cameras, claims and plates on the page.
  (#490, #500, #525, #544)

- **An empty search says why.** It names the chip that emptied it
  ("Without the words (chartreuse): 126 results"). Leftover question
  words that would empty the page ("did you see", "number") are set
  aside and reported, with one click back to the strict search. The
  empty state names the descriptions this box can actually produce.
  (#500, #550, #556, #560)

- **Search finds a person by name.** Names are kept out of the search
  words on purpose, so typing one used to match nothing. `GET
  /search/people` lists the names visits in scope were attributed to,
  and the Search page offers them as a picker, one person at a time. The
  parser also turns a known name, or a plate question ("what is the
  plate of the white car"), into the right filter. Words that need a
  skill this box lacks are listed under the chips. (#559, #560, #572)

- **Semantic search, once an embedding adapter is installed.** Word
  matches and image–text similarity over a new `event_embeddings` table
  are ranked together with Reciprocal Rank Fusion. Nothing changes
  without an adapter that advertises `embed`; the CLIP adapter is now in
  the adapter catalog. `EVENTS_EMBED_ENRICHMENT` (default off) embeds
  visits, the backfill covers history too, and
  `SEARCH_VECTOR_MIN_SIMILARITY` (0.22) stops unrelated near-misses
  being returned. (#544, #546, #566, #572)

- **"Where did it go?" on every search result.** A side panel follows a
  visit across cameras (`GET /search/journey`). Each hop shows its
  score, its method (exact identity, inferred or time only) and every
  reason for and against it. The camera graph behind it is relearnt
  nightly from plate and face claims, with no inference
  (`JOURNEY_TRANSITION_LEARNING`, default on). Routes nothing supports
  any more are dropped. (#490, #512, #513)

- **Visits are described, and the descriptions are searchable.** Core
  captions each visit's best frame and asks a VQA skill for `colour` and
  `vehicle_type` on vehicles (`EVENTS_CAPTION_ENRICHMENT`,
  `EVENTS_DESCRIPTOR_ENRICHMENT`). With `EVENTS_DESCRIPTOR_PEOPLE`
  (default off) it also asks people's top colour and what they carry.
  Answers are reduced to a fixed vocabulary and become search words.
  Every plate read becomes a claim with its measured confidence.
  `EVENTS_ENRICHMENT_BACKFILL` (default off) works through history,
  newest first. (#503, #506, #508, #509, #510, #511, #570)

- **Compose profiles start the enrichment adapters.** `enrichment`
  starts the captioner and the CLIP embedder, `descriptions` the
  captioner alone (it also answers `visual_qa`), and `embeddings` CLIP
  alone. Each profile registers its adapters with KAI-C, and no profile
  starts two adapters for one task; `CAPTION_ADAPTER` picks the
  captioner. Most catalogued adapters previously had no compose service
  at all. `docs/ENRICHMENT.md` is the operator recipe. (#562, #564, #565)

- **An adapter catalog.** `server/config/adapters_index.yml` lists the
  first-party adapters with their tasks, hardware, egress and
  scheduling. `GET /api/v1/adapters/index` serves it, with `?task=`
  matched by canonical name or alias. `tasks.yml` gains the aliases that
  make the Whisper and Moondream adapters routable. (#463)

- **Smart Doorbell: a People page, durable visits and a real chime.**
  The People page enrols faces from an upload, a door snapshot or this
  browser's camera (four poses), several photos per person. It holds
  categories (family to watchlist), notes, `valid_until`, and a
  strangers wall to enrol from, even after a restart. Visits are kept
  (`history_days`, `history_max`), and each name is written to the
  visit as a `face_id` claim. A chime decision rides each alert, by
  category with `quiet_hours` and `rechime_seconds`.
  `unknown_severity` / `known_severity` set how loud a face is.
  (#475, #476, #478, #502, #514, #515, #518, #542, #554)

- **Line Crossing 1.1 and a Tripwires page.** The app now runs on
  Tier-0, so it fires on a stock install; before, it waited for a
  ByteTrack adapter that nothing started. It counts in, out and net per
  camera and direction, publishes `occupancy.footfall.v1`, and gains
  `alert_mode`, `active_hours`, `alert_cooldown` and size filters. The
  Tripwires page shows today by hour or seven days, the alarms and a
  CSV export. (#477)

- **Loitering Detection 1.1 and a Loitering page.** Dwell is measured
  per tracked object off Tier-0, so two people taking turns at a door
  are no longer one stay. Alerts are staged: a first one at
  `threshold_seconds`, an escalation after `escalate_after_seconds`, an
  after-hours threshold, a `gathering` alert at `group_size`, and a
  Dismiss action. The page shows who is dwelling now, per-camera
  statistics and seven days of history. (#486)

- **Intrusion Detection 1.1: an arming panel and a Perimeter page.**
  The app runs on Tier-0 instead of its own poll, so nothing crossing
  between polls is missed. Each camera holds a state — disarmed, arming,
  armed, breach, alarm or bypassed — with exit and entry delays and
  schedule, always or manual arming. Operators arm, disarm, bypass and
  acknowledge from the page, and overrides expire on their own. An
  alarm raised during a status poll or an operator action is delivered,
  not dropped. (#488, #516)

- **Abandoned Object 1.1: owner attribution and a Left Items page.**
  Each item is followed through moving, with owner, unattended,
  abandoned, escalated and reclaimed, and the alert says who left it and
  when they walked off. A spot can be marked as a fixture (a bin, a
  planter) so it stops alerting there. Distances are fractions of the
  frame width. The page is a triage queue: acknowledge, resolve or
  fixture each row. (#489)

- **Package Delivery 1.1, a Deliveries page and a parcel detector.**
  Tier-0 decides who came and when, and a KAI-C skill counts parcels on
  demand. The new events are `package_delivered`, `package_picked_up`,
  `package_taken` and `package_reminder`. The package-detection adapter
  (`package_detection` task) runs on the `package-delivery` profile with
  a weights volume (`PACKAGE_DETECTION_MODEL_URL`). With it, counts grade
  "good" rather than a VQA model's "fair". (#492, #496, #501)

- **Gate Controller 1.1: five transports, gate state and a Gates
  page.** Dry contact (GPIO), HTTP with vendor profiles (Shelly,
  Tasmota, ESPHome, ControlByWeb), Modbus TCP, ONVIF Profile C and MQTT.
  The gate's position is read back where the wiring reports one. Holds
  are refused on momentary-only wiring and always capped. Optional
  guards: a confidence floor and a repeat-plate rate limit. The 1.0
  config still loads, and `HARDWARE.md` carries per-vendor terminal
  tables. (#498)

- **Alert Notifier 2.0: ten channels, ordered routing, burst
  grouping.** 1.0 subscribed to a subject nothing publishes and never
  delivered an alert; 2.0 listens on `opennvr.alerts.>`. Channels:
  ntfy, Telegram, Pushover, Discord, Slack, Teams (Workflows webhook),
  Gotify, Matrix, SMTP and webhooks. Rules are a first-match list with
  backtest counts, alongside grouping, inhibition and quiet hours that
  hold and summarise. A Notifications page shows channel health and why
  an alert was held. 1.0 config still loads. (#499, #542, #568)

- **Guard Scan Compliance, an Entry Screening page and a pose
  adapter.** The new app (0.1.0) checks that a guard actually wanded
  each person, from pose keypoints, and raises `scanner_flag`,
  `improper_scan` and `no_scan`. The Entry Screening page lists
  screenings with clips, a report, a print sheet and CSV export. A
  `yolo-pose` adapter (`pose_estimation` task) and its weights image
  join the compose files. (#471, #485)

- **Alerts carry evidence photos.** An app can store a JPEG
  (`POST /internal/app/evidence`, SDK `save_evidence`) and cite it on an
  alert with `images` and an `alert_type`. The Alarms table shows a
  thumbnail and an evidence viewer. The inbox filters by `alert_type`,
  camera, time and text, and arriving alerts are pushed on the event
  bus. (#471)

- **The web app in French.** English and French catalogues cover the
  main views, shared components, alerts, RBAC and configuration screens,
  with a language switcher. Dates, times and numbers follow the chosen
  language, not the browser; two Recordings views had `en-US`
  hard-coded. A server test fails on a `t()` key missing from either
  language or a dropped `{{placeholder}}`. (#474, #522, #526, #527,
  #528, #581)

- **The installer offers the App Catalog.** The app step of `install.sh`
  and `install.ps1` lists every catalog app with a compose service, plus
  the Camera Agent, and several can be picked at once
  (`OPENNVR_EXAMPLE` and friends take comma-separated lists). Each app
  service also carries its own id as a compose profile, for example
  `--profile license-plate-recognition`. (#475)

- **Fake cameras for development and demos.** `docker-compose.fakecams.yml`
  (profile `fakecams`) loops the MP4s in `data/fake-cameras/` as RTSP
  cameras, one per subfolder, and can register them with core. Folders
  of mismatched clips, and clips with B-frames, are rendered once, so
  they play over WebRTC instead of being transcoded live.
  `docs/FAKE_CAMERAS.md` lists the `FAKECAM_*` settings. (#472, #479,
  #585)

- **Apps can search the event store, read back photos and attach
  claims to visits.** New app routes are scoped to the app's cameras
  and wrapped in both SDK clients: `timeline.find` (search),
  `plates_inside` (who is inside, with entry times), `read_evidence`, and
  RFC-0003's `visit_at` / `add_claims`. Those last two bind a frame to a
  visit and record how (`direct`, `window` or `nearest`); an ambiguous
  bind attaches nothing. `site_mode()`, `attrs` on search, and
  `AppManifest.tier0_labels` (widen Tier-0's classes) are new as well.
  (#492, #517, #534, #537, #542, #544, #552)

- **The camera agent can ask for a blue car, or for a person by
  name.** `search_history` takes `attr` — a bare value such as `blue`,
  or `face_id:<name>` — and "did you see a blue car" questions now carry
  the colour. A bare attribute word also matches captions. An empty
  answer says whether nothing matched or nothing was ever described,
  and a car on camera now is no longer offered as an answer about a red
  one. (#552, #553, #561, #577)

### Changed

- **A 4-core CPU box now defaults to `qwen3:1.7b`.** The installer gave
  4–7 core CPU-only machines `qwen2.5:1.5b` and kept `qwen3:1.7b` for 8+
  cores. Measured on 4 vCPU (`MODELS_AND_LATENCY.md`, "Measured"),
  `qwen3:1.7b` armed 10/10 alarms at ~9 s a turn where `qwen2.5:1.5b` armed
  none at ~6 s, so every CPU box with 4+ cores and the RAM for it now gets
  `qwen3:1.7b` (`install.sh` and `install.ps1`). A box whose model budget is
  under 3 GB still falls back to `qwen2.5:1.5b`.

- **Camera-agent model advice is measured, not remembered.** Ten small
  LLMs (qwen2.5 0.5–3b, qwen3 0.6–4b, llama3.2 1–3b, granite3.3:2b,
  phi4-mini) ran the live-eval harness on a 4-vCPU CPU-only VM, router on
  and off; `MODELS_AND_LATENCY.md` carries the table and
  `examples/camera-agent/benchmarks/` the numbers. The catalog notes follow
  them: `qwen2.5:1.5b` loses "reliable tool routing" (it chose the right tool
  itself 8/45 and never armed an alarm), `llama3.2:3b` becomes tested (30/45,
  the best at choosing tools itself — the pick for an accelerator), and
  `qwen3:4b` is recorded as unusable as Ollama ships it (it reasons in its
  answer with thinking off). The installer's 4-core default follows the measurement (see the entry
  above); the other tiers are unchanged.

- **Enrichment never slows the box (#583).** A CPU captioner taking
  seconds per image was outrun by one busy camera; core timed out at
  15 s, released its slot and kept feeding the model, and the box lost
  ~2 cores for zero captions saved. Now: honest logs (a timeout says
  "still answering", not "failed"); a per-adapter gate sized by the
  registry's `max_inflight` with a short wait line, a **drop** past it
  (`EVENTS_ENRICHMENT_QUEUE_DEPTH`, `_TIMEOUT_S`, `_BREAKER_TIMEOUTS`) and
  a breaker that pauses a stalled adapter; a **governor** that reads CPU
  and adapter latency and steps NORMAL → LIVE-ONLY → PAUSED
  (`EVENTS_ENRICHMENT_GOVERNOR_CPU_PERCENT`, `_SLOW_CALL_S`,
  `_BACKFILL_IDLE_S`, `_BACKFILL_WINDOW`), each change an
  `enrichment_throttled` system event; the backfill runs only when idle
  and, once history is done, catches up on what the gate dropped. Without
  a CUDA GPU the installer now defaults both description flags **off**
  and asks; on CPU and Apple Silicon it suggests `CAPTION_ADAPTER=moondream`
  (native 0.5B), never `ollamavlm`. `docs/ENRICHMENT.md` covers it.
- **Search says "not yet", not "no".** A question that needs a caption or
  a claim the matching visits lack answers from what exists and queues
  the rest for description now (`EVENTS_ENRICHMENT_REQUEST_CAP`, 50 per
  question) — even with the description flags off, since the operator
  asked. `GET /api/v1/search` gains `describe` and a `pending` block; the
  Search page shows it with *Check again*; the agent says it in words;
  the App SDK returns it on the rows (`SearchResult.pending`). A caption
  the model answered with nothing is marked so nobody re-asks forever; a
  failed call is not.
- **The camera-agent's voice turn on CPU: four rules** (a 71 s field
  trace). The prompt's static prefix is byte-identical across turns —
  the clock rides in the user turn, since Ollama hoists every system
  message ahead of the tool schemas and re-prefilled ~3.5k tokens a
  minute; Whisper decodes greedy (`beam_size` 1); the Piper voice is a
  medium tier (`PIPER_VOICE`, `en_US-lessac-medium`, sent per request;
  `PIPER_THREADS`, `WHISPER_CPU_THREADS` reach the adapters); each
  photo is fetched once and face matching runs only when the question
  asks who.
- **The camera-agent routes simple questions before the model sees
  them** (`router.py`; `router_tier0`, `router_hints`). Every slot
  resolves — camera, tool, object, window; one question; no side effect;
  not about who — and the tool runs at once with the model asked only to
  say the answer (~200-token prompt, no tools); a near-miss gets a
  one-line hint in the user turn; everything else is the loop as before.
  The trace starts with `route: tierN`.
- **The camera-agent moved to Pipecat 1.12** (from 1.8.1, pinned in
  `pyproject.toml`, `uv.lock` and the Dockerfile alike — a test fails
  when they disagree). What it brings: Whisper transcription runs off
  the pipeline's path (audio and turn-taking keep flowing during a
  two-second CPU transcription), each utterance is padded with
  `stt_trailing_silence_secs` (0.5 s) so the last word is not clipped,
  the TTS sentence splitter needs no NLTK data (the image downloads
  nothing at build or run time), and the websocket transport fixes of
  1.10/1.11 (speech dropped on a TTS pause over 200 ms; frames treated
  as unsent on empty serializer output). The image now installs exactly
  what `uv.lock` says, hashes verified — the hand-kept list had shipped
  numpy 2 / opencv 5 against a lock that said 1.26 / 4.11.
- **Disabling an app in the catalog now stops it.** `enabled` gated one
  route (invoking an app's actions) and nothing the app itself could
  feel: a disabled app kept its cameras, kept pulling their streams and
  kept driving its adapters, so the only real off switch was
  `docker stop`. A disabled app now has no camera roster — it reads no
  frames, gets no stream grants and uses no compute — and the flag rides
  its live config poll, so an SDK app stops within ~10s and says why on
  `/health` instead of going quiet. Because of that enforcement, an app
  is switched ON when it first registers (its container was deployed:
  that is the intent) rather than being born off; a licensed app still
  has to clear its entitlement, the operator's Disable survives every
  later registration, and a migration switches on the apps that
  registered under the old meaning so an upgrade does not stop them.

- **App SDK 0.7.0, its first publish since 0.5.0.** 0.6.0 was cut on
  `main` but never published, so both versions' additions reach PyPI
  together. Not a patch. From 0.6.0: `rtsp.py` is a new module,
  `PLATFORM` gained five names, and `OpenNVR` gained `save_evidence` /
  `stream` / `stream_grant` (with async twins). `Alert` gained
  `alert_type` and `images`, `Param` gained `label` / `group` /
  `advanced` / `choices`, and `ContractMixin` gained
  `not_ready_reason`. 0.7.0 adds `Entity` and `AppManifest.entities`
  for Home Assistant. The same release also brings the per-app camera
  roster (`roster()`, `on_cameras_update()`, `camera_picked()`,
  `AppManifest.camera_picker`), `site_mode()`,
  `AppManifest.tier0_labels`, `enrich_tasks` and `all_cameras`, and the
  timeline calls `find`, `plates_inside`, `visit_at`, `add_claims` and
  `read_evidence`. Search gains `attrs`, `SearchResult` gains
  `pending`, and `ContractApp` is new. The App facade, `opennvr-app
  dev` and the specs are listed separately. Two wheels claiming one
  version with different public surfaces leave an app that calls
  `nvr.stream()` with an AttributeError and no way to say what it
  needed. `scaffold.sdk_requirement()` pins the floor from this
  string, and `installed_apps.sdk_version` records it per app.

- **`build_frame_source("rtsp://…")` now returns a source instead of
  raising.** Behavioural change on a public function: an app that caught
  `FrameSourceError` to fall back to a snapshot URL now silently takes
  the RTSP path, which needs **ffmpeg on PATH in its image**. Older app
  images have no reason to have it.

- **The facade now covers a whole app, not just its rule.** Every
  surface that used to be a base-class method override — and so could be
  *declared* through the facade but never *implemented* — has a
  decorator that registers the manifest entry and the implementation
  together: `@app.state` with `app.metric` / `gauge` / `table` / `log` /
  `gallery` (all fourteen example apps declare a dashboard),
  `@app.action`, `@app.ui`, `@app.on_license` (so a facade app can be a
  paid app at all — `validate` errors on a licence gate with no
  verifier), `@app.on_config`, `@app.on_setup`, `@app.on_shutdown`.
  `app.store` is a plain dict merged into `GET /state`, so a counter and
  one `app.metric(...)` are a complete dashboard.
- **A rule can reach the platform and the bus.** `event.nvr` /
  `app.nvr` is the `OpenNVR` client, built once from the app's own
  config and credential and closed at shutdown; `event.snapshot()` is
  this event's camera; `event.publish(schema, payload)` emits a
  contracted domain event with the envelope, producer and correlation id
  filled in, and `app.publishes(...)` puts it in the app's AsyncAPI
  document.
- **Rule filters can read operator config.** A decorator argument is
  fixed at import, which made the config form useless for the one number
  an app is about. `dwell="$dwell_s"` (or `setting("dwell_s")`) resolves
  from the declared param at start-up.
- **The hidden 0.35 confidence floor is gone.** A rule that declares no
  `min_confidence` now sees every detection, so the only threshold in an
  app is the one it wrote down.
- **`config.yml` no longer has to restate what the deployment knows.**
  `BaseAppConfig` reads `NATS_URL`, `OPENNVR_URL` and
  `OPENNVR_INTERNAL_API_KEY` — which the app installer already exports
  into every app container — so `nats_url` is optional and a config file
  reduces to the app's own params. An explicit value in the file always
  wins; an empty one is still an error.
- **A scaffolded app sees events on a stock install.** Tier-0 is the
  only detection stream on the bus out of the box, so an app that
  ignored it registered, showed a green dot and fired nothing, forever.
  `consume_tier0` is a real `BaseAppConfig` field now (setting it in
  `config.yml` used to do nothing) and the facade turns it on by
  default; `App(consume_tier0=False)` opts out.
- **`opennvr-app dev` draws a stand-in polygon** for a zone the app
  declares but nobody has configured, so the `zone=` example every
  quickstart leads with is reproducible from `opennvr-app new`
  (`--no-zones` to skip). A zone with no polygon in a real deployment
  now logs one actionable warning per rule per camera instead of going
  silent.
- The scaffold template, its README and its smoke tests lead with the
  facade, and `opennvr-app validate` discovers a facade app (its
  manifest, compiled class and generated config class) alongside the
  existing archetypes.

- **An app runs only on the cameras selected in its own settings.**
  Each app's form gains a Cameras section with a thumbnail picker.
  Several apps can share a camera, and an app with none selected does
  not run. The camera form refuses an assignment that names an
  installed app (422). `GET /apps/{app_id}/cameras` and
  `GET /cameras/{camera_id}/used-by` say who uses what. Zones,
  tripwires and ROIs are drawn per camera from the camera card's Set up
  dialog. (#482, #485)

- **A camera's AI skills are the ones its apps bring.** Selecting
  cameras for an enabled app adds the tasks its manifest declares
  (`requires_tasks`, and the new soft `enrich_tasks`). Disabling or
  unselecting removes them unless another app still brings them, and an
  `all_cameras` app (the agent) covers every camera. The camera page's
  Skills editor and `GET /cameras/assignable-skills` are removed; old
  rows are retired at start-up. Captions, VQA, faces and plates now
  switch on from the apps that need them. (#573)

- **An app is configured on its own page, not in the catalog.** Every
  app page has Configure at top right, a cameras card listing its
  cameras and the skills it brings, and one "No camera selected" notice.
  The catalog installs, enables and removes; its card's Configure
  becomes Open & configure. (#555, #574)

- **Footage Search 2.0 and the camera agent search the event store.**
  The app's private SQLite index is deleted (`db_path`,
  `retention_days` and the other index keys are gone; `opennvr_url` is
  required). The agent's `search_footage` asks core and, when core is
  unreachable, says it cannot tell rather than answer from a frozen
  copy. `footage_index_path` is ignored with a warning. Reclaim the old
  volume with `docker volume rm opennvr_footage_search_data`. (#504,
  #524, #533, #534, #535, #536)

- **Visit rows and the alert inbox now age out.** Visits, with their
  text, embeddings and claims, follow the recordings window
  (`EVENTS_RETENTION_DAYS` overrides it). The inbox keeps
  `ALERTS_INBOX_RETENTION_DAYS` (90) under a row cap. Before, evidence
  files were deleted but the rows that pointed at them stayed for ever.
  Plate reads keep their `correlation_id`, which joins them to KAI-C's
  audit log. (#571)

- **The dashboard fits one screen and can be rearranged.** A pinned
  health bar covers core, the media server, the AI engine, live events,
  recording and storage. Below it is a widget grid: vitals, a live
  camera wall (1/4/6/9 tiles, tour, spotlight, substream), open alarms,
  camera status, host trend, footage per day and network IDS.
  Customise mode drags, resizes, adds and removes widgets, and the
  layout is saved per user in the browser. (#582)

- **The interface was reworked across the app.** About 780 hard-coded
  colours became theme tokens, so every screen works in the light
  theme, and browser dialogs became themed modals. Seven irreversible
  actions now ask first, and the sidebar is a drawer below 1024 px.
  Sign-in, the top bar, the app headers, Search, Live View, Synced
  Playback and Cameras share one panel style. The Live View overlay
  button is now "Detections". (#580, #588, #604)

- **PTZ needs the `ptz.control` permission.** Anyone who could watch a
  camera could steer it; PTZ is now checked against `ptz.control`.
  Upgrading grants it to every role that holds `live.view`, so no one
  loses access. (#491)

- **Home Assistant: alerts share the bridge's MQTT connection.** Alerts
  to an MQTT integration used to open one broker connection per alert;
  they now go through the discovery bridge's connection.
  `/system/info` reports `relay_installed`, and the native integration
  raises a repair ("alerts may appear twice") while
  `home-assistant-relay` is enabled. (#578)

- **ANPR's Gate Settings is a tab.** The camera roles were the last
  section of a collapsed card below the register. They are now a tab
  beside Plate reads and Vehicle register, opened by the "no camera is
  reading plates" banner and the toolbar button. (#551)

- **The Motion-gate tile says why it reads 0%.** A camera whose scene
  never calibrates leaves the motion gate latched open. The tile now
  reads "gate latched open on cam1 — no static background" instead of
  an unexplained 0%. (#569)

### Deprecated

- **`examples/home-assistant-relay`.** It turns alerts into binary sensors
  and nothing more. Both Home Assistant paths below cover it and much more.
  It keeps working, and now logs a deprecation warning at start.

### Removed

- **The AI Engine page, ONVIF Tools page and Logs & Forensics menu
  entry.** AI Engine was a browser-only mock-up; `/ai-engine` now
  redirects to `/ai-adapters`. ONVIF Tools' server endpoints are
  unchanged. Live View's Image Search opens Search. (#555, #588, #604)

### Fixed

- **"Tell me when more than 3 people gather" works.** The camera agent's
  `create_monitor` tool had no way to say "more than 3": the occupancy rule
  behind `kind='count'` always had edge-triggered over/under thresholds,
  but the tool never exposed them, so the request could not be expressed and
  small models put the camera in `target` instead (5/50 runs passed across
  ten models). The tool now takes `max_count` / `min_count`, says `target` is
  an object label and never a camera, and gives this request as its
  example; a `notify` call that carries a threshold becomes a count watch.
  Thresholds are kept on the watch, so they show in `/monitors`, survive a
  restart and count in duplicate detection.

- **"Thanks" no longer makes the camera agent look at a camera.** When the
  model answered without calling a tool, the anti-fabrication guard forced a
  look if the model's reply mentioned the camera or the scene — so small
  models answering "thanks, that's all" or "hi, what can you do?" with "I can
  watch the cameras for you…" got a forced look, and a goodbye came back as
  "I can't see anything right now". After pure small talk the reply now has
  to claim a sighting ("I see the front door…", "there's a person…") to
  trigger the look; a question about the scene, or a reply to anything else
  that mentions it (the STT-garbled "what's on hammer 2" case), still does.

- **The installer's vision-model menu no longer opens blank.** On a
  machine where vision through Ollama is not suggested (no CUDA GPU, or
  no RAM left beside the LLM), choosing `ollamavlm` anyway showed
  `Vision model (Ollama) []:` and Enter wrote an empty
  `OLLAMA_VLM_MODEL` into `.env`. Both installers now preselect the
  largest tested vision model the leftover budget holds, else the
  low-RAM `moondream`, and a catalog menu with no matching suggestion
  defaults to its first row. The menu's own wording also said
  `qwen3:1.7b` was "the default where RAM allows" while the sizing rule
  gives a GPU (CUDA or Apple Silicon) `qwen2.5:3b`; the catalog and the
  models table now say which hardware each default is for.
- **The camera agent reads its files correctly on Windows.** The agent
  read its config and its task registry in the system code page, so on
  Windows any non-ASCII character in a prompt or a camera role was
  silently mis-decoded; both are now read as UTF-8. A `file://` frame
  URL with a drive letter (`file:///C:/frame.jpg`, `file://C:\frame.jpg`)
  resolved to an empty path and was refused; it now opens the file. The
  agent's test suite passes on Windows (12 tests failed and 4 files would
  not load).
- **One object, one box on the live overlay.** Tier-0's non-maximum
  suppression ran per label, so a vehicle the detector read as both
  "car" and "truck" drew two near-identical boxes — and, because the
  tracker matches per label too, spawned two tracks for it. Boxes of
  different labels that nearly coincide (IoU > 0.85) now collapse to the
  stronger one; partial overlaps (a person in front of a car) still keep
  both. The tracker matches car/truck/bus detections to one track and
  lets the label follow the majority vote, so a vehicle the model reads
  both ways no longer alternates between two starving tracks.
  `DETECT_NMS_CROSS_LABEL_IOU` (default 0.85; 0 or 1 = off) tunes or
  disables the rule — off for per-label model benchmarking, whose recall
  numbers would otherwise measure this policy too. The camera-agent's
  own de-duplication (its `detect_objects` counts) applies the same
  rule, and now reads boxes as the contract's top-left `{x, y, w, h}`
  rather than centre-form, so its overlap test matches what it counts.
- **Tier-0 no longer stalls the decoder when detection falls behind
  (#507).** The worker read ffmpeg's stdout in the same loop that ran
  detection, so detector latency was backpressure on the decoder: with a
  64 KiB pipe (~2% of one 1080p frame) a camera over its frame budget
  blocked ffmpeg almost at once, MediaMTX dropped the reader, and the
  session died — logged as a flaky camera (`Failed reading RTSP data:
  End of file`) when the cause was us, while the region budget shed
  accuracy in exactly the busy scenes that blew the budget. The decoder
  is now drained on its own thread into a single-slot handoff; the
  detect loop takes the newest frame and what it did not get to is
  dropped and counted — `tier0_frames_dropped_total{camera}`, exact from
  the seq gaps — with a once-a-minute WARNING naming the camera when
  drops are a quarter or more of what it decoded. Frames are dropped;
  sessions are not. Restart accounting is unchanged (seq 0 is never
  overwritten). Known trade: the tracker's coast TTL is wall time, but
  its other lifecycle knobs (confirm, disappear, stationary) are frame
  counts sized from the configured fps, so a camera dropping most of its
  frames tracks proportionally slower — where before it tracked nothing,
  its session being dead. Deriving those from the observed rate is a
  follow-up; the AI page shows the dropped count per camera.
- **A test-harness race, not a product bug, went red on `main`.** The
  shared server test fixture handed every thread one SQLite connection
  (`StaticPool`); a `session.close()` from the MQTT bridge's thread could
  roll back a test's not-yet-committed delete. The fixture is a file
  with per-thread connections now, like production.
- **A slow core signed the camera agent's operators out mid-session**
  (#540). The agent validates every request by asking core `GET
  /api/v1/auth/me`, and a timeout on that call was swallowed into the
  same answer core gives for a rejected token — then cached as a verdict
  for a full minute, so one five-second hiccup 401'd every gated
  endpoint behind it. The page tried its one silent refresh, the refresh
  proxy answered `502` for the same reason, and the login card came up
  while the operator's token was still perfectly good. "Could not ask"
  is now distinct from "was refused": the gate answers `503` with
  `Retry-After` (a WebSocket closes 1013), a token core validated
  recently rides out a blip, a transport failure is never cached as a
  verdict, and the page shows a reconnecting pill instead of logging
  anyone out. A token core actually rejected is still rejected — an
  outage never upgrades it.

- **A disabled app kept its camera picks switched on, so plate OCR went
  on burning compute after ANPR was disabled** (#539). Disable flipped
  `installed_apps.enabled` and nothing else: the app's picks stayed in
  the assignment table and stayed in the `cameras.assignments`
  projection, and everything that reads that projection kept working. A
  disabled ANPR app still bought an inference on every vehicle, both in
  Tier-1 dispatch and in core's visit enrichment — invisibly, since the
  app itself had gone quiet. A disabled app is no longer a consumer: its
  claims drop out of each camera's union, and enable/disable re-project
  the cameras it picked. The picks themselves are untouched, so enabling
  restores the operator's selection exactly, and a migration heals the
  installs that disabled an app before this release.

- **An app that built its platform client before registering ran on
  every camera.** An app holds more than one credential — the contract's
  and one per client it builds — and only the contract's was handed the
  key core issues at registration; the others resolved the key file once,
  at construction, so a client built in an app's `__init__` presented the
  deployment's site key for the life of the process. To core a site-key
  caller is a platform component, so the app was handed the whole fleet
  and could mint a stream grant for any camera: with nothing selected and
  the app disabled, guard-scan was still decoding two streams and running
  pose on every frame. The app key is now resolved per call (and shared
  in-process when it cannot be persisted), so construction order no
  longer decides whether an app is scoped to its cameras.

- **Tapo ONVIF authentication fallback.** Cameras such as the TP-Link Tapo
  C520WS that return an ONVIF `NotAuthorized` SOAP fault instead of an HTTP
  Digest challenge are retried once with WS-Security UsernameToken
  PasswordDigest. HTTP Digest remains the primary authentication method, and
  unrelated HTTP and SOAP failures are returned without a retry.
  Follow-up: a host that accepted the WS-Security retry is remembered for
  the rest of the process, so later calls to it — PTZ moves above all —
  are one request instead of a rejected Digest round trip plus a retry
  (and a remembered host that later rejects WS-Security is retried with
  Digest and forgotten). The auth-fault check now reads the SOAP body
  alone, so firmware that returns faults with HTTP 200 is retried too, and
  the WS-Security fault codes (`FailedAuthentication`,
  `InvalidSecurityToken`) count alongside `NotAuthorized`. When both
  schemes refuse the credentials the log now points at the camera clock,
  which WS-Security also rejects when it drifts.

- **Live overlay: phantoms gone, real objects steady.** Two field
  reports, one root cause. Tier-0's tracker keeps an unmatched track
  alive at its last box for up to `DETECT_TRACK_TTL` (five minutes) so a
  visit survives a skipped frame; the overlay drew every one of them, so
  a moving scene piled up ghosts on the sky while the car in shot went
  unboxed. The first fix drew only tracks matched *this frame* — and that
  made real objects blink or vanish, because Tier-0 re-verifies tracks on
  a per-frame region budget: measured on a busy scene at `DETECT_FPS=2`,
  a present car was re-matched every 1.2 s typically and up to 5.9 s. Each
  published track now carries `matched`, `misses` and `since_match_s`;
  the overlay hides a track the detector looked for and missed, and
  otherwise draws it while its last match is within
  `DETECTION_OVERLAY_DRAW_WINDOW_S` (default 8 s, above the measured
  tail). A phantom is never re-found, ages past the window, and drops
  out. Coasting itself is unchanged for visits, occupancy and plates.
  Additive on the bus; an older producer keeps drawing matched tracks.
  Tier-0 also now re-verifies the tracks that have waited *longest*
  first: the old frame-index round-robin aliased as the candidate count
  changed frame to frame, and under a shed budget present objects went
  6–11 s between re-checks. Oldest-first bounds the wait at roughly
  tracks ÷ reserve frames for every track.

- **A `zone=` rule could never fire once an operator drew the zone.** The
  facade invented a config shape (`zones: {driveway: [...]}`) that core's
  config validator rejects and the app page's zone editor cannot
  produce. The platform's shape for a per-camera `geometry.polygon` param
  is `{camera_id: [[x, y], …]}` — one polygon per param — so each
  `zone="driveway"` now declares **its own param named `driveway`**,
  which also tells the operator which zones an app expects and where
  each one goes. Previously every camera also inherited every other
  camera's polygon.
- **`dwell` counted time on camera, not time in the zone.** The presence
  clock started before the rule's filters ran, so
  `zone="driveway", dwell=30` meant "thirty seconds on camera, then one
  frame in the driveway". Presence now accrues per rule, and only while
  that rule's zone, camera, label and confidence filters all hold.
- **A presence episode never ended**, so the second person of the day
  never alerted and `dwell_s` was measured from the first person's
  arrival. A gap longer than `forget=` (default `max(30s, dwell)`) now
  ends the episode and re-arms the once-per-episode latch, while the
  cooldown's memory survives a brief occlusion.
- **Two handlers sharing a `__name__`** — two lambdas, or two functions
  a factory built — shared one dwell latch and one cooldown, so the
  second was suppressed forever, and their alert types collapsed into
  one. Rule identity is positional now.
- **`return event.alert(...)` dispatched the alert twice**, which the
  method's own docstring invited.
- **One event with a missing `completed_at` wiped every other camera's
  presence state**: the wall-clock fallback fed the garbage collector.
  Event time is now per camera and non-decreasing, so cameras with a few
  seconds of skew no longer read as out-of-order either.
- **A capitalised or lambda handler produced an alert-type name that
  `opennvr-app validate` rejects**; names are slugified.
- **A rule that raised never marked its cooldown**, so it re-raised on
  every event.
- **Redrawn zones needed a restart** — the zone cache was never
  invalidated on a live config update.
- **`opennvr-app dev` crashed on an app whose manifest is only a class
  attribute**, a shape `validate` has always accepted. The two commands
  no longer disagree about the same app, and an archetype `dev` cannot
  simulate now says so instead of leaking a `TypeError`.
- Nested mutable param defaults were shallow-copied and therefore shared
  between config instances.
- `App("Gate Watch")` was accepted and only failed later at `validate`;
  the id is checked at the source, with the message the scaffold uses.
- Passing a manifest field the decorators derive (`params`, `actions`,
  `entitlement`, …) to `App(...)` silently lost it; it is now refused
  with a pointer to the decorator that owns it.

- **Core starts when an optional variable is empty (#547).** Compose
  passes an unset `${VAR:-}` as an empty string. Pydantic refused that
  for a bool, so core died at import and never became healthy. An empty
  value now falls back to the setting's default, and a required secret
  left empty still gets its own message. `.env.example` documents all
  six enrichment flags. (#548)

- **A process that dies at start-up says so in `docker logs`.** The core
  container now copies each supervised program's stderr (backend and
  KAI-C) to its own output, tagged. Before, the cause sat in a log file
  inside the container. (#549)

- **Images install what the lock file says.** The core and KAI-C builds
  never copied `uv.lock`, and `|| uv sync` quietly resolved the newest
  of everything. SQLAlchemy 2.1 then switched `postgresql://` to psycopg
  3, which is not installed, and core crash-looped. The lock is now
  copied and enforced, and `postgresql://` is pinned to
  `postgresql+psycopg2://`. (#555, #557)

- **KAI-C reports every registered adapter.** `/capabilities` and
  `/adapters/health` read a static one-entry table, so core saw one
  adapter however many were registered, and caption and descriptor
  enrichment never ran. Both now read the live registry and return
  error rows for unreachable adapters. They also stop making one
  blocking request per adapter. (#563)

- **Silent failures in KAI-C and enrichment are now reported.** KAI-C's
  audit log was dropped on a stock image (`/var/log/opennvr` was not
  writable); the entrypoint now creates it, and a failed write is
  reported once at ERROR. A deferred adapter registration that keeps
  failing logs a WARNING. Enrichment warns, naming the camera, when it
  skips a visit because no app brings the skill. (#565, #567)

- **A site key that starts with a digit no longer stops the bus.**
  nats-server read `$INTERNAL_API_KEY` as a number and refused to
  start, so core never came up. Compose now passes the key quoted, and
  no rotation is needed. (#575)

- **Installing an app no longer prints "pull access denied".** Services
  built from the checkout carry `pull_policy:
  ${APPS_PULL_POLICY:-build}`. Digest-pinned installs set `missing`
  and still pull. (#576)

- **Live view closes its WebRTC sessions.** Teardown requests went to
  core and got 405 instead of going through the `/webrtc` proxy, so
  MediaMTX kept each session until ICE timed out. (#487)

- **Recordings with G.711 audio play, in Firefox too, and across
  files.** H.264 with audio other than AAC or Opus is now remuxed
  video-only, as H.265 already was. The remux declares its real frame
  size, which Firefox needs, and playback no longer loops at the end of
  the first file. Docs now say to set `MEDIAMTX_WEBRTC_HOSTS` without
  `start.sh`. The unused Transcoding settings are disabled. (#600, #605)

- **ANPR overstay alerts survive a restart.** The app kept who was
  inside in memory, so a vehicle that entered before a redeploy could
  never overstay. It now asks core, which returns entry times, and
  records what it has already announced, so a restart neither loses
  nor repeats an alert. (#537)

- **A still from a recording no longer fails with 502.**
  `/recordings/frame` and the camera agent's copy call ffmpeg, which
  the core image never installed. It is now installed. (#491)

- **Network settings show what was saved.** The LAN and Uplink forms
  opened blank, so saving wrote blanks. The Cameras search box now
  filters (`GET /cameras/?q=`). `GET /ai-model-management/inference/running`
  and `GET /ai-models/adapters-metrics` no longer answer 500. (#588)

- **`apps.view` can be granted from the API token form.** The server
  enforced the scope on app entities, but the form had no checkbox for
  it. (#523)

## [0.1.5] — 2026-09-10

The largest release since 0.1.0, and the one where the app platform grew
up: apps stop sharing the deployment's site key, the App Catalog becomes
a product surface rather than a list, and the camera-agent moves to
Pipecat 1.8 with a real end-of-turn model.

Each component keeps its own version line, because each is versioned by
what consumes it: the platform and the adapter images at 0.1.5,
`opennvr-app-sdk` at **0.5.0** (its first publish since 0.4.0 — see
below), `opennvr-adapter-sdk` unchanged at 1.2.0, and the app contract's
own `api_version`.

Upgrading: `.env.example` now pins `CORE_TAG=0.1.5` and
`ADAPTER_TAG=0.1.5`. There is no migration beyond the usual `docker
compose pull && docker compose up -d`; the apps-bus and per-app
credential work below converges on its own at start-up.

The headline work in this release, at a glance — every entry is below:

- **Apps stopped sharing the site key.** Each installed app now holds its
  own credential, joins its own NATS server with permissions derived
  from its manifest, and reaches the network only through an enforced
  egress proxy. Catalog images are signed and verified at install.
- **The App Catalog became a product surface** — search, category
  filters, its own `apps.view` permission, detail pages for apps you
  have not installed, screenshots and editorial rank.
- **The camera-agent moved to Pipecat 1.8 with Smart Turn v3** —
  semantic end-of-turn instead of a silence timer, turn-taking sized to
  the hardware it runs on, interruptions that ignore a cough or a remark
  to someone else, and it says what it is checking while it checks.
- **A security sweep** closed cross-camera event disclosure, a blind
  SSRF on camera create, cloud-metadata access, an anonymous MediaMTX
  health route and unrestricted integration webhooks.


### Security

Five findings from a coordinated disclosure by Kamal Sentassi (S9S
Security Research), each verified against the code before fixing.
Reporters are credited in [SECURITY.md](SECURITY.md#reporters).

- **Cross-camera event disclosure over the live-event WebSocket.**
  `/events/ws` authenticated the connection but not the subscription:
  `camera_id` came off the query string unchecked, and omitting it made
  the bus match every event — so any active account could stream every
  camera's detections, alarms and system alerts. Entitlement is now
  resolved with `visible_camera_ids()` and enforced per event inside the
  bus, where a client-supplied filter cannot widen it.

- **Camera-create probed arbitrary hosts (blind SSRF).** `POST /cameras`
  dialled the caller's address with none of the `_host_is_internal`
  guarding the ONVIF router has always had. Every host the handler
  reaches is now checked before any branch runs — `ip_address` for
  `resolve_source`, `fetch_identity` and `sync_camera_time`, and the host
  inside `rtsp_url`, which `TransportProbeService` connects to even when
  no credentials are supplied. *Adding a camera by a public IP or DDNS
  hostname now returns 403.*

- **Cloud metadata counted as "internal".** `_ip_is_internal` admitted
  169.254.0.0/16 via `is_link_local`, so 169.254.169.254 was reachable
  on SSRF-gated paths. The metadata addresses are denied before the
  allow rules; ordinary link-local stays internal.

- **MediaMTX health answered anonymously**, publishing the internal
  admin API URL and raw exception text. It now needs a signed-in user;
  the address and error detail are superuser-only.

- **Integration webhooks had no target restriction.** Cloud metadata is
  refused outright and a new, empty-by-default `webhook_allowed_hosts`
  allowlist is available; delivery errors no longer distinguish refused
  from timed-out, which made a webhook test an internal port scanner.

### Changed

- **BREAKING — a camera is now used by the apps it is assigned to, and
  no others.** Assignment used to be advisory: "nothing assigned" meant
  "no restriction declared", so an app nobody had pointed at a camera
  watched the entire fleet, and plate OCR ran on every vehicle on every
  camera whether or not that camera was for LPR — `wants_plate` took no
  camera argument, so it could not consult an assignment even in
  principle. The least-configured install was the most expensive one.

  Closed by default now. A camera with no assignments is *eligible*
  everywhere — it appears in every app's picker — and *adopted* nowhere,
  so no app inference runs on it and it costs nothing. Streaming,
  recording and the always-on Tier-0 detection behind the timeline are
  unchanged on every camera, assigned or not; history and recordings
  already captured stay exactly where they are.

  **After upgrading, assign your cameras.** Apps that were watching the
  whole fleet by default now watch nothing until an operator points them
  somewhere, and plate reads stop on unassigned cameras. The Vehicles
  page says so in place of an empty table, and giving a camera a gate
  role there assigns it to LPR as part of the same action. See
  [CAMERA_ASSIGNMENTS.md](docs/CAMERA_ASSIGNMENTS.md).

  For app authors: `filter_cameras_for_skill()` now returns `[]`, not
  `None`, when no camera carries the skill — an empty roster means watch
  nothing. `cameras_for_skill()` still returns `None`, but only when
  core could not be *asked*: unknown, so keep the roster you had rather
  than acting on a network blip in either direction.

- **Changing a camera's skill assignment now needs permission to
  configure that camera.** `PUT`/`DELETE /api/v1/skills/{skill}/cameras/
  {camera_id}` accepted any active user's JWT while the camera editor
  they duplicate went through camera-update checks. Since assignment is
  what turns an app's inference on or off, a viewer could start or stop
  compute on any camera in the site. `GET .../cameras` is scoped to the
  caller's visible cameras for the same reason.

- **camera-agent: installed apps no longer speak unless asked.**
  `announce_app_alerts` defaulted to `important`, which speaks
  high/critical — and app alerts are mostly exactly that, so ANPR read
  out every plate and occupancy called every count, over the top of the
  conversation. It defaults to `none` now, and speech is set per app
  from the Skills panel: a per-app decision beats the site policy in
  both directions, so the doorbell can speak while ANPR stays quiet.
  Persisted, so a silenced app stays silent across a restart.

- **camera-agent: the Skills panel is one tappable list.** Every skill
  the agent could carry is shown — on ones green at the top, the rest
  grey below — and a tap moves a skill between them. Previously only
  enabled skills were listed and the rest hid behind a "browse to add"
  panel, so "what else can this do?" was invisible. Search filters the
  whole list; `+` now means "get more from the App Catalog". The confirm
  before turning off a core skill and the greyed-skill on-ramp (name the
  adapter, deep-link AI Adapters or the catalog) are unchanged; a skill
  whose backend is missing stays untappable rather than failing silently.

### Fixed

- **A plate read showed two different times (#451).** The Vehicles page
  dated a read by `events.started_at` — the *visit's* start — while the
  Alarms inbox dated the same read by the app's `fired_at`, stamped when
  the LPR app finished deciding. The gap was the rest of the track plus
  OCR, the agreement vote, the bus hop and dispatch: seconds, growing
  with backlog, so the two pages disagreed by more the busier a gate got.
  Neither value scrubbed to the frame the plate is legible in, and on a
  merged track `started_at` is the moment a *different* car arrived.

  A plate read is now dated once, by the capture time of the look the
  read won on, carried end to end: Tier-0 converts the candidate's
  monotonic frame stamp to wall clock (`detect_pipeline/captime.py`) and
  ships it with the crop; core stores it as `events.observed_at` and
  passes it to KAI-C, which echoes it into `plate.recognized.v1` as the
  additive `observed_at`; the LPR app forwards it in its alert evidence
  and core's inbox keeps it as `app_alerts.observed_at`. Both pages, the
  CSV export and the app-facing events query now read it, falling back
  to the old fields only for rows that predate it.

  `fired_at` is kept and still orders the alarm inbox — sorting by
  observed time would stop the inbox being append-only, letting a slow
  read insert its alarm above ones already on the guard's screen. Where
  the two differ by a second or more, the lag is shown in the row's
  tooltip rather than hidden. No backfill: a swept frame's capture time
  is not recoverable, and inventing one would put a processing time in
  the column that exists to not be one.

- **camera-agent: ⚙ on an app skill muted the app instead of opening the
  App Catalog.** The ⚙ link and the ✕ button both carried `sk-x`, and ⚙
  was rendered first, so `querySelector(".sk-x")` bound the "mute"
  handler to the link — ⚙ removed the skill and ✕ did nothing.

### Added

- **App Catalog: sorting.** Recommended (editorial shelf, then rank, then
  name), Name A-Z, and Most popular — the last offered only when a listing
  actually carries an editorial rank, since with none set it collapses to
  alphabetical and a control that silently does nothing is worse than one
  that is absent. Unranked apps sort last rather than lowest: an app
  nobody ranked is an unknown, not the least popular.

- **App Catalog: a detail page for apps you have NOT installed.**
  `/app-catalog/<id>` used to dead-end with "App <id> is not installed",
  which is backwards — the moment you most want to read about an app is
  before installing it. Listings now open a full page: screenshots,
  what it needs (checked against THIS deployment's adapters), what it
  publishes, the hosts it declares, provenance and licensing, with
  Install on it.

- **App listings can carry screenshots and an editorial rank.**
  `screenshots` are local files under `app/public/app-screenshots/<id>/`
  — remote URLs are refused because they leak viewer IPs and break
  air-gapped installs. `popularity` is a maintainer's 0-100 judgement,
  explicitly not an install count: nothing phones home, so there is no
  telemetry to count with and no number is invented. Both are validated
  in CI, screenshots down to the file existing on disk.

### Changed

- **The App Catalog has its own `apps.view` permission** instead of
  riding `ai.view`. Installing still requires `apps.install`. The boot
  that creates the permission grants it to every role already holding
  `ai.view`, so nobody loses a surface they could use yesterday — and it
  runs only on that boot, so a deliberate revoke stays revoked.

### Added

- **App Catalog: search and category filter.** One box filters installed
  and available apps together (name, id, summary, category, author; all
  terms must match, so a second word narrows), with category chips built
  from whatever the index and the registry actually carry. The Featured
  shelf hides while filtering rather than showing the same cards twice.

### Fixed

- **App Catalog: Refresh left half the page stale.** It refetched the two
  app lists but not KAI-C capabilities, Tier-0 or the skills registry —
  the very things behind "requires X — nothing provides it" and the
  per-app skill line. Registering the missing adapter and pressing
  Refresh left the warning sitting there until a full page reload.

- **App Catalog: a failed index looked like an empty one.** When
  `/apps/index` errored, both Featured and "Available to install"
  vanished with no message, so an index that was down was
  indistinguishable from having nothing left to install. It now says so,
  with a retry.

- **App Catalog: the page called itself "App Store"** while the sidebar
  said "App Catalog". Both now say App Catalog.

- **App Catalog: available-app cards clipped their header badges.** The
  same non-wrapping header fixed on installed cards, missed on the
  listing cards, where name + category + version + pricing + licence +
  "third-party" is six items in a narrow column.

### Fixed

- **App Catalog is its own item in the sidebar.** It sat under "AI &
  Detections", which miscategorised it — plenty of apps are not AI (the
  notifier, the barrier, the agent) — and buried the place apps come
  from inside a collapsed section. It now renders as a flat link
  directly below Applications, or immediately under Cameras when no app
  vertical is enabled, so it is one click precisely when nothing is
  installed yet. Nav groups gained a `flat` mode for a destination that
  is one page rather than a section; sticky header offsets count headers
  instead of groups so a flat entry leaves no gap in the stack.

- **The app card's "Network" panel never said what it was.** It showed a
  bare list of hostnames and an input, with the guarantee behind it —
  apps run on an isolated network and reach the outside only through
  OpenNVR's egress proxy, which refuses and reports anything not
  declared or allowed — left entirely implicit. The panel now explains
  that in two lines, and the pre-install provenance line says "no
  outside connections" with a tooltip covering the same ground instead
  of the jargon "no network egress" / "outside the stack".

- **The plate app and the page it lights up had unrelated names.** The App
  Catalog said "License Plate Recognition" and the sidebar said
  "Vehicles", with nothing to connect them. Both now carry ANPR — the
  name most of the world uses (UK, EU, India, AU; the US says LPR/ALPR) —
  as "ANPR — License Plate Recognition" in the catalog and the app's own
  dashboard, and "Vehicles (ANPR)" in the nav and page header. "Vehicles"
  stays the head noun because the page is wider than the OCR: plate reads,
  the vehicle register, monitoring and alarms. The app id, the
  `license_plate_recognition` AI task and its skill label are unchanged —
  those are keys and the technical capability, not product names.

- **A running app was reported "skill: degraded — app unreachable at last
  contact".** `installed_apps.status` and `last_seen` were only ever
  written by boot registration and the on-demand "Check" probe, and
  nothing re-runs that probe — so one failure (an app still starting, a
  blip) pinned the skill badge to degraded for as long as the app ran,
  and an app nobody probed decayed to "no recent contact" after ten
  minutes. Meanwhile the SDK polls `GET /apps/{id}/config` every ~10s from
  inside the running app and core discarded that. That poll is now a
  heartbeat (throttled to one write per 30s, and only for the app's own
  key — the site's internal key is held by companion services too), and
  the skill view trusts contact newer than 60s over an older failed
  probe. A genuinely dead app still degrades: the live window is far
  tighter than the ten-minute staleness cutoff.

- **App Catalog: "Check" could never report a healthy app.** The chip read
  `health.status`, but the SDK's `health_snapshot()` speaks `ready` (spec
  §03) and never sets a `status` string — so every SDK-built app came back
  "unknown", and "unreachable" only ever appeared because core writes that
  string itself on a failed probe. The one app that looked healthy was the
  hand-written camera-agent, which happens to emit `status`. `GET
  /apps/{id}/status` now publishes the verdict it was already computing
  (`ok`, or `degraded` when reachable but not ready), leaving an app's own
  `status` untouched when it sets one; the chip falls back to `ready` for
  older cores. A non-object `/health` body no longer 500s the probe, and
  the button reads "Check health" with a tooltip saying what it does and
  why it is on demand.

- **A freshly installed app needed a manual Refresh to appear under
  Installed.** The poll that watches the reconciler and invalidates
  `['apps']` lived inside the install dialog, so dismissing the dialog —
  the natural thing to do while the reconciler works — killed the only
  thing that would have refreshed the groups. Accepted intents are now
  tracked by the page and keep polling after the dialog closes. The
  invalidation also moved out of `refetchInterval` (an observer computing
  its next delay, with no promise about terminal states) into an effect
  keyed on the status transition.

- **Enabling an app did not say where it had gone.** It redirected to the
  app's own page, which answered "what does it do" but not "where do I
  find this again". Enable now leaves you on the catalog and states the
  surface: an external app shows the URL it runs at, as a link; an app
  providing a vertical says it is listed under Applications and links to
  the page; anything else points at its own dashboard. The nav and the
  catalog read one shared `APP_VERTICALS` table, so the promise and the
  menu entry cannot disagree.

- **App Catalog cards: clipped status pill, and results that were not
  the catalog's to show.** The action row was a non-wrapping flex with
  the enabled/disabled badge pinned to it by `ml-auto`, so a card
  carrying several manifest actions pushed the badge past the card edge
  and collided it with Uninstall. Status is state, not an action: it now
  sits beside the health chip in the (wrapping) header, and the button
  row wraps. The card also no longer renders `LiveStateViews` — an app's
  output belongs to the app, and `/app-catalog/<id>` already renders the
  same `state_schema` as a polling dashboard, with first-class verticals
  on top of that. Because the card shared the `['app-status', id]` query
  key with those pages, visiting Vehicles or Occupancy filled the cache
  and the catalog sprouted plate tables nobody asked for.

- **Alarms stayed silent while the tab was in the background.** A
  high or critical alarm rings `continuous` by default, but the bell's
  inbox poll used React Query's `refetchInterval` without
  `refetchIntervalInBackground`, and the library gates interval
  refetches on `focusManager.isFocused()` — i.e.
  `document.visibilityState !== 'hidden'`. Switch to another tab and
  the poll stopped dead: the bell never learned an alarm had arrived,
  so nothing sounded until the operator came back and looked, which
  is the one moment an alarm is not needed. The poll now runs in the
  background, so a plate that trips an alarm sounds it while OpenNVR
  sits behind another tab.

- **Occupancy: the Configure button did nothing.** Moving the
  action from a link to the catalog into an in-place modal wired up
  the state and the import but never rendered `AppConfigModal`, so
  the click flipped a flag nothing read and the bundler tree-shook
  the unused import away. The modal is rendered now, and closing it
  invalidates `apps` and `app-status` so a new zone, entry line or
  watch label shows on the board without a reload. Same fix revives
  "Add car / truck to watch labels" in the vehicle-skill hint,
  which was dead for the same reason.

- **AI Adapters metrics: an idle adapter looked broken.** The panel
  printed "60 samples" next to all-dash percentiles — the samples were
  the once-a-minute `/metrics` scrapes, not inferences, and the dashes
  meant the adapter had served nothing in the window. KAI-C's rollup
  now reports `requests` (the +Inf bucket delta over the window), the
  header reads "60 scrapes · 0 requests", and the latency card says
  "No inference requests in this window — nothing to measure yet"
  instead of dashes.

### Added

- **camera-agent: thinks aloud before a slow tool.** When a voice
  question needs a slow tool the agent says what it is about to do —
  "Let me check the gate camera for vehicles between 2 and 3", "Let me
  check the plate reads for 6 6 H H 0 7 in the last hour" — built from
  the tool call's own arguments (no LLM), Piper-synthesised in parallel
  with the tool and cached by text, pushed over the page's `/updates`
  socket the moment the tool is known; the answer cuts it if it lands
  first. At most once per turn, never for instant lookups, and only when
  the expected wait (the agent's own recent stage timings) is at least
  `filler_min_ms`. Typed questions get the line as a status only.
  `thinking_aloud`, `filler_min_ms`, `filler_source: template | model`
  (the model writes the line in the same first pass, template as
  fallback); `GET /thinking-aloud` shows the decisions. `/updates` now
  wakes immediately for pushed lines instead of only on its 2 s tick.

### Changed

- **camera-agent: greets when the page opens, with the time of day.**
  The introduction used to wait for Talk; now it plays as soon as the
  page has loaded (after auth resolves) — text at once and, because
  browsers refuse audio before a gesture, the spoken greeting is held
  and played on the first tap, click, or Talk when autoplay is blocked.
  It opens "Good morning / afternoon / evening" from the operator's own
  clock (`GET /intro?hour=`), falling back to the site's; 22:00–05:00
  says "Hello".

- **camera-agent demo: the ⛓ pipeline line under each reply now shows
  what every stage cost** — `stt 0.4s → llm 1.2s → search_history (cam1)
  35ms → llm 0.9s → tts 0.3s · 2.9s`, slowest stage emphasised, total at
  the end — from the timings the server already records (the trace's
  per-step `ms`, `/converse`'s `timings_ms`, `/ask`'s `latency_ms`);
  nothing new is measured.

### Added

- **camera-agent: interruptions like a person's on the streaming
  pipeline.** New `turns.py` start strategy for the 1.8 user aggregator:
  while the agent speaks, a phrase interrupts it only if it is real
  speech (a Silero VAD pair) of at least `interrupt_min_ms`, holds at
  least `interrupt_min_words` words once backchannels ("yeah", "okay",
  "mm-hm") are stripped, and reads as addressed to the agent (its name,
  a question, a request or correction, the site's own vocabulary —
  camera names, gate, plate) rather than a remark to someone else;
  anything else is dropped and the agent keeps talking. While the agent
  is silent the first sound of speech opens the turn as before, so
  Smart Turn end-of-turn is untouched. `interruptions: gated` (default)
  | `eager` | `off`; every decision with its reason at
  `GET /interruptions`. Proven through the real pipeline: "yeah okay"
  over the speaking agent → no interruption, no LLM turn; "no wait,
  show the gate camera" → InterruptionFrame and the turn.

### Fixed

- **camera-agent demo: a couple of words from anyone cut the agent off.**
  The page's barge-in stopped playback after ~70 ms of mic above the
  gate — a cough or an aside to someone in the room. Now *firm* by
  default: ~550 ms of sustained speech well above the noise floor,
  short dips tolerated; *eager* (the old rule) and *off* selectable
  under the header, persisted per browser. MODELS_AND_LATENCY.md now
  says plainly which voice path uses what: the demo page's Talk mode is
  the browser's energy detector + `/converse`; Silero + Smart Turn v3
  (and model-backed interruptions) live on the `/ws` streaming pipeline,
  which the demo page does not use yet.

### Added

- **camera-agent: mute an installed app in the agent.** ✕ on an app
  entry in the skills rail now mutes it *in the agent only* — its
  alerts are not relayed or spoken, it is not listed by `list_apps`,
  and `app_status` / `recent_app_alerts` say so — while the app keeps
  running for the rest of OpenNVR. Add it back from **+** any time;
  persisted like every other toggle, cleared by Restore defaults. ⚙
  still opens the app in the App Catalog for the real enable/disable/
  uninstall. (`disabled_skills` accepts `app:<id>`.)

### Fixed

- **camera-agent: removing an installed app's skill said "skill can't
  be enabled yet".** Installed catalog apps appear in the skills rail
  read-only — they are enabled/disabled in the App Catalog — but the
  rail offered ✕ and the server answered with the enable-time message.
  The rail now shows ⚙ linking to the app's catalog page, and
  `POST /skills/app:<id>/disable` answers 409 naming the app and where
  it is managed (`manage_url` on the skill entry).
- **camera-agent: every relayed app alert was read aloud.** New
  `announce_app_alerts` policy — `important` (default: high/critical
  only), `all`, `none` — settable in the UI (Automations → ⚙, persisted)
  or config; every alert still lands in the feed with a chime, the
  voice UI speaks only those the server marks `announce`. Relayed text
  no longer repeats the title when the summary already starts with it.

- **OpenNVR Agent showed "unreachable" in the App Catalog while it
  worked.** It registered its contract URL as
  `https://<container id>:9100` — under compose the container's
  hostname is its bare id, which other containers cannot resolve — and
  core's probe could not verify its self-signed certificate either. New
  `agent_contract_url` (compose config: `https://camera-agent:9100`),
  `hostname: camera-agent` on the service, and core now trusts app
  certificates mounted read-only under `/etc/opennvr/app-certs/`
  (`services/app_tls.py`; the overlay mounts `agent-certs/camera-agent`
  there; hostname must still match the SAN — verified end to end
  against a real TLS server in tests). `agent_public_url` is no longer
  used as the contract URL — it is for the browser only. The agent's
  manifest now declares its external web UI (`ui_mode: external`,
  `ui_url: https://{host}:9100/demo`), so the catalog card and app page
  show **Open app**; the chat variant gets `DNS:camera-agent-chat` in
  new certificates. GUIDE.md explains the two URLs.

- **Apps bus refused every app: core could never write the users
  file.** The `opennvr_nats_auth` volume is created root-owned by
  `nats-apps` when it seeds `users.conf`, and core runs as `opennvr`
  (uid 1000) — so its atomic tempfile-and-rename in that directory
  failed on every start and every key issue, the bus only ever knew
  the `_no_apps_yet` seed user, and logged `authentication error -
  User "license-plate-recognition"` (and the same for every other app)
  once the server was actually up. Core's `docker-entrypoint.sh` now
  takes ownership of `/var/lib/opennvr/nats` like the other shared
  volumes, `apps-entrypoint.sh` hands the directory and the seed to
  uid 1000 from its side (so start order never matters), and a failed
  write is an ERROR naming the cause instead of a warning. Also: the
  rendered `apps.conf` no longer repeats the key inside a comment.

- **Apps bus never started: `nats-apps` restart-looped on its `include`
  path, and every app failed to resolve it.** nats-server joins *every*
  `include` onto the config file's own directory — an absolute path
  included — so `include "/var/lib/opennvr/nats/users.conf"` from
  `/etc/nats/apps.conf` opened `/etc/nats/var/lib/…/users.conf`, the
  server exited on parse, and `restart: unless-stopped` looped it
  forever. A container that never comes up has no DNS entry, which is
  the `socket.gaierror: Temporary failure in name resolution` for
  `nats-apps` every SDK app logged while reconnecting without end, and
  why no alert has reached the inbox since the apps bus landed. The
  entrypoint now renders the config *next to* the users file
  (`/var/lib/opennvr/nats/apps.conf`, mode 600) and the template
  includes a bare `users.conf`; a test pins the include relative.
  Verified against nats-server 2.10 in the container's exact layout
  from an empty volume: server up, leaf link up, users-file reload, an
  LPR alert crossing to the platform bus. The core watchdog now treats
  `nats-apps` not answering its monitoring endpoint for two minutes as
  the same outage as a dead leaf link (log error + high inbox alert
  "Apps bus is down"), instead of a debug line.

- **Apps bus: the leaf link to the platform bus never authenticated —
  app alerts stopped.** `nats/apps.conf` put `$INTERNAL_API_KEY` inside
  the leaf remote URL; nats-server expands `$VAR` only as a whole
  value, never inside a URL, so `nats-apps` presented the literal
  string as its password and the platform server refused it forever.
  Both servers were healthy and every app logged "connected", but
  nothing crossed: no app alert reached the inbox, no detection reached
  an app (reproduced against nats-server 2.10 — an LPR alert published
  on the apps bus never arrived on the platform bus; with the fix it
  does). `apps-entrypoint.sh` now renders the key (percent-encoded, so
  a base64 key with `/`, `+`, `=` works) into the config before start
  and refuses to start with the placeholder in place. And the failure
  is loud from now on: core polls `nats-apps`' `/leafz` and, after two
  minutes without a leaf connection, logs an error, raises a high
  inbox alert (hourly while it lasts) and reports it at
  `GET /api/v1/apps/bus`; `NATS_APPS_MONITOR_URL` overrides the
  derived monitoring URL. docs/APP_CREDENTIALS.md → "When alerts stop".

### Changed

- **camera-agent on Pipecat 1.8 with Smart Turn v3.** The agent moves
  from the 0.0.5x API it was born on to `pipecat-ai 1.8.1`: the
  universal `LLMContext` + `LLMContextAggregatorPair`, services under
  `pipecat.services.*_service`, the `pipecat.transports.websocket.fastapi`
  transport, `WorkerRunner`. Turn-taking is now the aggregator's user-turn
  strategies — Silero VAD opens a turn, **Smart Turn v3** (Pipecat's
  semantic end-of-turn model, bundled in the wheel, CPU via onnxruntime)
  closes it — so a pause mid-sentence no longer ends the question the
  way the 0.7 s silence timer did, and the STT-side force-stop timers
  that compensated for it are gone. New `vad_*` / `turn_*` config knobs;
  interruptions stay off for the demo client. The image bundles NLTK's
  `punkt_tab` so a sovereign site never downloads at first reply.
  `RawPcmSerializer` follows the 1.x `FrameSerializer` (BaseObject,
  `setup(FrameProcessorSetup)`, no `type`).
- **camera-agent turn-taking sized to the hardware.** Smart Turn v3's
  cost was measured on a CPU-only 4-core box (one ~60–90 ms verdict per
  pause, Silero ≈0.7 % of a core) and the agent now fits itself to what
  it runs on: numpy's BLAS/OpenMP pools are capped to one thread before
  the model loads (uncapped, the 8 s log-mel fanned out across every core
  and was *slower*, 90–130 ms), onnxruntime's thread count follows the
  cores the process may actually use (scheduler affinity and cgroup CPU
  quotas, not `os.cpu_count()`), and a single-core box gets a plain
  silence timer instead of the model. New `turn_detector` (auto | smart
  | timer), `turn_cpu_threads` and `turn_timer_secs` knobs;
  `turn_max_secs` defaults to the model's 8 s window. The resolved
  profile is logged at startup and returned by `GET /hardware` under
  `turn`. MODELS_AND_LATENCY.md gains "Turn detection on CPU".

### Added

- **OpenNVR Models — design.** `docs/design/models-service.md`: site-
  tuned detection models delivered as Ed25519-signed, licensed weight
  bundles to the adapters a site already runs, under a flat per-site
  subscription; the "OpenNVR Models" catalog app (open source,
  `entitlement: license_key`, one declared egress host) as the licence
  holder, dataset exporter and installer; the bundle format; the
  adapter path (shipped in the ai-adapter repository — `licensed_model`,
  pure-Python Ed25519, `ModelInfo.license`, yolov8 as the reference);
  the service's routes; keys and rotation; offline behaviour and
  grace; what it is not. `AI_ADAPTER_CONTRACT.md` documents the
  additive `model.license` field.

- **Enterprise: the offer, the appliance, the evidence pack.**
  `docs/ENTERPRISE.md` states what an enterprise engagement includes
  (reference-appliance deployment, the evidence pack reviewed against
  the customer's framework, §889 via Scout, support with response
  times, custom AI) and what it never includes. `docs/REFERENCE_APPLIANCE.md`
  is the known-good site: three sizes with hardware, the storage
  arithmetic, the three network segments and exposed ports, host
  hardening, and the checklist the evidence pack scores.
  `scripts/evidence_pack.py` generates that pack from a running
  deployment, read-only: posture, the camera security check, recording
  coverage against retention, adapters with fingerprints and declared
  egress, installed apps with signer and egress, firewall rules,
  retention, the audit log for the period — plus `EVIDENCE.md`
  (PASS / ATTENTION / UNKNOWN per check, framework → files) and a
  `manifest.json` of SHA-256 hashes. Stream URLs and secrets are
  redacted; missing routes are recorded, never fatal.

- **SDK toward 1.0.**
  `opennvr_app_sdk.testing` — `RecorderChannel`, `app_config`,
  `detection` / `inference_event` / `tier0_event` / `domain_event`
  builders, `feed(app, *events)` through the real decode → rule →
  dispatch path, `FakeCore` (a loopback core: cameras, snapshots,
  state, alerts, register), and a pytest plugin with the same as
  fixtures; the scaffold's smoke test now uses them. The v1 domain
  events as typed classes (`PlateRecognized`, `AccessDecided`,
  `OccupancyChanged`, `OccupancyHeatmap`, `OccupancyFootfall`,
  `VisitRecorded`, `DetectionObserved`): `DomainEvent.typed()` parses
  with required fields enforced and additive fields kept,
  `DomainEventPublisher.publish_typed()` writes. `opennvr-app validate
  [path]` checks the manifest, `config.example.yml` through the app's
  own `AppConfig`, `apps-index-entry.yml` against the manifest and the
  catalog policy, and the repository shape. `AsyncOpenNVR().ai.stream()`
  (`AsyncInferStream`) closes the last sync/async gap; the parity test
  now has no exceptions. Found by `validate`: occupancy-counting's
  `config.example.yml` did not load (no `opennvr_url`) — fixed.

- **Build from source for every app repository.** A reusable workflow,
  `.github/workflows/build-catalog-app.yml` (`workflow_call`): an
  `open-nvr/app-*` repository calls it with its `app_id`, and it checks
  that repository out at the pushed ref, builds the Dockerfile for
  amd64 + arm64, pushes `ghcr.io/open-nvr/<id>`, signs the digest
  (Sigstore keyless — the certificate names this workflow, so the
  installer's existing identity check covers third-party apps) and
  prints the `image_digest:` line in the job summary. It refuses any
  caller outside the org. `opennvr-app new <id> --repo` scaffolds the
  repository files — `ci.yml`, a four-line `publish.yml` that calls the
  workflow, `apps-index-entry.yml` (the listing, reviewed with the
  code), `.gitignore`/`.dockerignore` — and pins the published SDK.
  `scripts/pin_apps_index.py` / `make pin-apps-index` is the release
  step that writes every catalog entry's current digest into the index
  (from GHCR, cosign-verified, textually so comments survive; `--check`
  reports drift). `CONTRIBUTING_APPS.md` §2 now describes this path
  instead of author-pushed images.

- **Signed catalog images, verified at install.**
  `publish-app-images.yml` now signs every image it pushes with
  Sigstore keyless signing (cosign + the workflow's GitHub OIDC
  identity — no key to keep), and the one-click installer runs
  `cosign verify` on every pinned image before `docker compose up`:
  a `ghcr.io/open-nvr` image must have been signed by a workflow in an
  `open-nvr` repository on `main` or a `v*` tag; any other image must
  name its signer in the index entry (`signing: {identity, issuer}`,
  validated) or is refused as *no known signer*. A failed signature is
  a failed intent with the reason in the catalog; compose never runs.
  `INSTALLER_SIGNATURES=off` for air-gapped deployments (logged loudly).
  The installer image ships cosign; the catalog card shows **signed**
  and the index API carries `signed_by`. Also: alert-notifier and
  gate-controller were listed with `ghcr.io/open-nvr` images that no
  workflow published — both are now in the publish and smoke matrices.
  `docs/APPS_INSTALL.md` → Image signing.

- **Enforced app egress.** Apps now run on `opennvr_apps`, an internal
  compose network with no route to the LAN or the internet, and leave
  it only through the new `egress-proxy` service (`scripts/egress-proxy`,
  standard library), which every app container receives as
  `HTTP_PROXY` / `HTTPS_PROXY`. Per connection the proxy asks core
  (`POST /apps/egress/check`) whether the calling app — identified by
  the address its contract URL resolves to, never by a secret it
  carries — may open the host; core answers from the listing's declared
  `network_egress` plus an operator allow list per install
  (`installed_apps.egress_allow`, `GET`/`PUT /apps/{id}/egress`,
  superuser, audit-logged). A refusal is logged, counted on the app,
  and raised once per app and destination per hour as an inbox alert
  naming the host; the catalog card's new **Network** line shows
  declared, allowed and refused hosts with an **Allow** button. Core,
  `nats` and `nats-apps` join the apps network; the one-click installer
  ups the proxy with every app; `ollama` joins it for footage-search.
  Plain-TCP clients tunnel through the proxy with the SDK's new
  `opennvr_app_sdk.egress` (`connect_via_proxy`, `proxy_address`) — the
  Home Assistant relay does so for MQTT (paho + PySocks).
  `APPS_EGRESS_ENFORCED=false` / `APPS_EGRESS_PROXY_URL=` switch it off
  (stack down first). `api_version` 1.4 (additive: `egress` on the app
  record). `docs/APP_NETWORK.md` is the whole story.

- **Catalog policy: open source under the org, built from source,
  author on the card.** Installable apps must be open source (AGPL-3.0
  or Apache-2.0, author's copyright) in a repository under the `open-nvr`
  organisation, name their author and a contact, and declare
  `network_egress` (every host they talk to, or `[]`); the validator
  enforces all four and the shipped index carries them. Closed software
  lists as `kind: external` ("not reviewed by OpenNVR", never
  installed). Paid stays possible in one shape — open code gating a
  licensed model or service — and OpenNVR takes no fee. The catalog card
  shows a provenance line (open source · built from source, contact,
  "no network egress" / "connects to: …"); `verified` now means
  *maintainer-verified* (the maintainers run it in production).
  `docs/DEVELOPER_PROGRAM.md` rewritten around the deal;
  `docs/APP_LISTING_TERMS.md` (what you keep, what you promise, removal,
  liability, trademarks) is new; `CONTRIBUTING_APPS.md` carries the
  policy, the review SLA (five working days) and the abandonment rule.

- **List params offer one-click values.** SDK `Param(suggestions=[…])`
  rides the manifest; the catalog's chip editor shows them under the
  input, and for any `*_labels` param puts the labels Tier-0 has
  actually detected on this site first (from its metrics), then the
  manifest's suggestions, then the stock COCO vocabulary
  (`opennvr_app_sdk.DETECTION_LABELS`). Occupancy Counting and the app
  template declare suggestions; the field also explains what a label
  is.
- **Occupancy page, reworked around how occupancy products are read.**
  One time window (Last hour / Today / 7 days) drives the tiles, the
  flow chart, the zone cards and the heatmap's default, instead of a
  fixed 24 h here and a per-dialog range there. The headline is
  capacity: people now with an over / near / within-limit badge, the
  peak seen in a zone over the window, zones over limit, zones watched
  — and every empty tile says why ("app unreachable", "no limit set",
  "assign the occupancy skill"). Zone cards show which way an entry
  line counts (entries A→B / B→A; the app now reports
  `entry_direction`). A setup hint appears when cameras carry a vehicle
  skill but Occupancy watches only `person`, with a one-click path to
  the config form; non-superusers see a "showing the cameras you have
  access to" note.

- **App Catalog: licence hint, verified badge, Featured row.** A
  listing with `entitlement: license_key` now says so *before* install
  ("licence key required" badge + one line on what happens next), so
  the 402 on enable is never a surprise. Two reviewer-set index flags,
  `verified` (identity confirmed, image reproducible from source —
  must name an `author`) and `featured` (a row at the top of the
  catalog), with validator rules and the review policy in
  CONTRIBUTING_APPS.md. `GET /apps/index` returns both.
- **Less boilerplate for every app.** The three
  on-ramp gaps the outside-the-repo walk left open, closed:
  `BaseAppConfig` + `load_app_config(path, cls)` replace the config
  block every app re-typed (the template's went from ~70 lines to 12);
  `DomainEventSubscriber` gets `self.dispatcher` / `self.fire(alert)`
  with the app's identity, like `Detector`; and the generator ships in
  the wheel as `opennvr-app new <id>` — no checkout needed, PyPI-pinned
  by default, template moved to `opennvr_app_sdk/templates/app`
  (`scripts/create_opennvr_app.py` is now a wrapper that keeps in-tree
  examples on the editable SDK). Additive; server `api_version` stays
  1.2.
- **The out-of-tree developer path works end to end.** A paid,
  `license_key` app was built in its own repository on nothing but the
  PyPI wheel (`docs/EXTERNAL_APP_WALKTHROUGH.md`); the platform surface
  held, the on-ramp did not: `scripts/create_opennvr_app.py` now takes
  `--sdk auto|path|pypi` and, for a `--dest` outside this repository,
  pins `opennvr-app-sdk>=<version>,<1.0` with a Dockerfile that builds
  without a checkout (before, it wrote an editable path into a tree the
  developer does not have). Server tests no longer assume every index
  entry is installable, so the first real `kind: external` listing will
  not break CI. Remaining findings are listed in the walkthrough.
- **The App SDK is released to PyPI.** `pip install opennvr-app-sdk`
  is now the on-ramp: `.github/workflows/publish-sdk.yml` tests the
  package on 3.11–3.13, builds and `twine check`s the sdist + wheel,
  installs the wheel in a clean venv, and on a `sdk-v<version>` tag
  publishes through PyPI trusted publishing (the tag must match
  `_version.py` and `pyproject.toml`). The package gains a README (the
  PyPI page), its own Apache-2.0 `LICENSE` file, classifiers and project
  URLs. `ci.yml` now runs the SDK's own suite, which it never did.
- **SDK 0.4.0: an async platform client.** `opennvr_app_sdk.aio.AsyncOpenNVR`
  is `OpenNVR` `await`-ed — same methods, arguments, return types and
  degrade/raise rules — for apps that serve a `/ui`, run on
  FastAPI/Starlette, or drive an agent loop that must never block. It
  shares the route paths, KAI-C request builder and response parsers
  with the sync client and a parity test pins the two surfaces
  together; `http_client=` shares an existing `httpx.AsyncClient`.
  `ai.stream()` has no async form yet. The OpenNVR Agent's KAI-C
  capabilities probe now rides it. See `docs/APP_PLATFORM.md`.

### Security

- **Apps join the event bus as themselves.** A second NATS server,
  `nats-apps`, runs as a leaf of the platform bus; every SDK app joins
  it as user = app id, password = its own key, with publish/subscribe
  permissions derived from its manifest (`server/services/nats_users.py`:
  inference broadcasts and the alert stream for all; a domain-event
  family only via `requires_scopes`; publishing limited to the app's own
  alert subjects, plus domain events for apps that `provides` a skill).
  Core renders the users file (bcrypt of each key) on boot and on every
  key issue / rotate / revoke; `nats-apps` reloads it; revoking a key
  disconnects the app. Core advertises the bus in the register response
  (`registry.bus`), the SDK (0.6) remembers it next to the key and uses
  it for the subscribe loop, alert fan-out and domain-event publishing.
  Apps on older SDKs, or with no bus advertised, keep the configured
  `nats_url` + token. New compose service `nats-apps`, volume
  `opennvr_nats_auth`, `NATS_APPS_URL` / `NATS_USERS_CONF` on core;
  the platform `nats` now runs from `nats/nats.conf` (same token auth,
  plus the leaf port). `requires_scopes` is now enforced.

- **The site key no longer reaches apps.** Core used to forward
  `INTERNAL_API_KEY` on every action invocation and licence check
  because the SDK's write surfaces were gated on it — so every app held
  the site-wide credential. Core now sends `X-OpenNVR-Call`, a
  60-second HS256 token signed with the app's own secret (the sha256 of
  its key, as for `X-OpenNVR-User`), bound to the app id and a purpose;
  SDK 0.6 verifies it (`verify_call_token`) before `on_action` /
  `verify_license` and refuses a token for another app, another purpose
  or an old window. Apps registered with SDK < 0.6 (`installed_apps.
  sdk_version`, new column) still receive the site key until they
  upgrade; an SDK 0.6 app on an older core accepts the legacy gate with
  one warning. `api_version` 1.3 (additive). Removal of the legacy
  forward is scheduled for 2.0.

- **Every app gets its own credential.** SDK apps used to boot with the
  deployment's `INTERNAL_API_KEY` and could read every camera and every
  other app's config and live state. `POST /apps/register` now mints an
  app-scoped key (`oak_<app-id>_…`), returned once and persisted by the
  SDK (`OPENNVR_APP_KEY_FILE` / `OPENNVR_APP_KEY`); with it an app reads
  only its own config/status and only the cameras the operator assigned
  to it (its manifest `provides` in `Camera.assignments`; every camera
  when none is assigned). The pipeline's write routes refuse app keys.
  Superusers rotate (`POST /apps/{id}/key/rotate`) or revoke
  (`DELETE /apps/{id}/key`) without touching the site key. The register
  exchange also carries `sdk_version` and returns
  `registry.{server_version, api_version, min_sdk_version}`; the SDK
  warns when it is older than the server supports. See
  `docs/APP_CREDENTIALS.md`. SDK: `discover_cameras`, `cameras_for_skill`,
  `AppCredentials` are now top-level exports.
- **Writes that any signed-in user could make now require the seeded
  permission.** Creating/editing/deleting AI models and starting or
  stopping their inference (`/ai-model-management`) need `byom.manage`;
  granting, revoking or approving an adapter's permission keys
  (`/ai-models/adapters/{name}/permissions/*`) need `ai.manage`; editing
  or deleting a camera needs `cameras.manage` on top of ownership. The
  admin role holds all of these (`scripts/init_db.py`); superusers
  implicitly.
- **Self-service ways into the camera scope closed.** With per-camera
  RBAC as the boundary, two routes let a user widen it themselves:
  `POST /cameras/` made any active user the OWNER of the camera it
  added (and an owner sees that camera everywhere), and
  `POST /auth/register` minted a viewer account for anyone who could
  reach the box. Adding a camera now requires the seeded
  `cameras.manage` permission (operator/admin roles hold it, viewers do
  not; superusers implicitly), and self-registration is off unless
  `PUBLIC_REGISTRATION_ENABLED=true` (`/auth/check-setup` reports
  `registration_open`). New `GET /cameras/{id}/permissions` lists a
  camera's grants (owner first) so assignments can be audited, not only
  written.
- **Missing authorization on the IP-keyed ONVIF routes** (CWE-862 /
  CWE-639). `/connect` and every `/camera/{ip}/...` route (profiles,
  stream URI, PTZ move/stop/presets, clock) checked only that the IP lay
  inside the camera LAN, so any authenticated user could PTZ, read the
  stream URI of, or relay credentials at any camera on the LAN — the
  sibling `/cameras/{id}/ptz/...` routes required ownership. They now
  require ownership, a camera permission grant (`can_view` for reads,
  `can_manage` for PTZ/presets) or superuser on a registered camera;
  onboarding an unregistered device (Add Camera wizard) still works, but
  PTZ against an unregistered IP is refused. Reported by Furkan Arslan.
- **Per-camera RBAC now covers every surface, not just the camera list.**
  Camera assignments (ownership + `CameraPermission` grants) scoped the
  camera routes, streams and recordings, but the newer read surfaces
  either copied the owner-only rule (timeline, plates, occupancy history
  — a user *granted* a camera saw its stream but none of its history) or
  scoped nothing (the alerts inbox rang every alarm on the site for every
  user; app `/status` state and per-camera config were fleet-wide). One
  `services/camera_scope` rule (owned + `can_view` to see, owned +
  `can_manage` to control, superuser everything, owner-less cameras
  superuser-only) now applies to: timeline/plate/vehicle-report queries
  and evidence photos; occupancy history/heatmap/footfall/report; the
  alerts inbox (list, unacked count, ack — camera-less alerts reach
  everyone; ring policy, alarm actions and test alarms are superuser
  only); app `/status` state and per-camera config entries (a
  non-superuser may edit only the per-camera geometry of cameras they
  manage, site-wide app settings and enable/disable are superuser only;
  camera-targeted actions need `can_manage`); and the camera-agent
  example in `auth_mode: opennvr` (roster, frames, rings, prompt roster,
  tool camera resolver, alarms/monitors/events feed follow the caller's
  server-side assignment). The UI hides the site-wide controls from
  non-superusers; enforcement is server-side.

### Changed

- **The example apps ride the SDK's KAI-C clients.** intrusion-detection
  (HTTP and the §6 WebSocket session), package-delivery and
  smart-doorbell each carried a hand-written KAI-C client "to preserve a
  historical wire body"; they are now thin spellings over
  `opennvr_app_sdk.KaiCClient` / `InferStream` and send the contract-v1
  body (`task`, and `camera_id` where the frame belongs to a camera —
  `KaiCClient.infer` now takes `camera_id` optionally, as KAI-C does).
  The camera-agent loads its OpenNVR roster through the SDK's
  `discover_cameras`. `websockets` is no longer an app-level dependency.

### Added

- **The developer program is written down.** `docs/DEVELOPER_PROGRAM.md`
  is the deal for third-party developers — no fee, your licence, the
  platform surface in one table, and a **compatibility promise** for the
  app-registry contract (versioned `api_version`, `min_sdk_version` moves
  only for misbehaviour, additive event schemas, deprecations announced a
  minor release ahead) now pinned by `server/tests/test_registry_contract.py`.
  New references: `docs/SDK_REFERENCE.md` (every public
  `opennvr_app_sdk` name, by task) and `docs/PLATFORM_API.md` (the
  operator API: users incl. superusers + MFA, roles and the permission
  catalogue, cameras, assignments, per-camera access, apps and licences).
  `make sdk-docs` renders the SDK docstrings with pdoc.
  `FIRST_DETECTOR.md` and `CONTRIBUTING_APPS.md` cover the app key, the
  `OpenNVR()` client, and paid / external listings.
- **Apps can be sold.** The manifest and the App Store index carry
  `pricing` (free | paid | subscription | contact), `price_note` and
  `entitlement` (none | license_key); the catalog shows the badge on
  cards and listings. A licensed app cannot be enabled until an
  administrator enters a key (`PUT /apps/{id}/license`, encrypted at
  rest, never returned) **and the app itself accepts it** — core calls
  the app's `POST /entitlement/verify` (SDK: override
  `ContractMixin.verify_license` → `Entitlement`) and records the
  verdict (status, plan, expiry, message, limits), re-delivered on the
  app's config poll as `self.entitlement`. Re-check and forget routes;
  402 on enable with the reason. Index entries may also be
  `kind: external` — a third-party listing that links out
  (`external_url`) with "Learn more" instead of Install; the validator
  understands both kinds. `docs/APP_SURFACES.md` §5b.
- **One platform client for apps.** `opennvr_app_sdk.OpenNVR` wraps
  everything an app reads from core and KAI-C — the camera roster,
  current snapshots, recordings (list / playback URL / frame at an
  instant), the events store and evidence photos, plate statistics,
  the app's own inbox rows, and inference (HTTP `infer` and a
  persistent WebSocket `stream`, contract §6) — plus durable per-app
  key/value **state** in core (`app_state` table; 200-char keys,
  256 KB values, 2000 keys per app) so apps stop inventing SQLite.
  Server: new `/api/v1/internal/app/*` router (snapshot, recordings,
  plates, alerts, state), app-key scoped like the rest of the internal
  door. `DomainEventSubscriber` / `domain_event_app` consume contracted
  domain events (`plate.recognized.v1`, …) with the same isolation as
  `AlertSubscriber`; the shared NATS loop subscribes to several
  subjects. `websockets` becomes an SDK dependency. `docs/APP_PLATFORM.md`.
- **Apps know who is asking.** Core now attaches `X-OpenNVR-User` — a
  60-second JWT naming the operator (id, username, superuser flag, the
  camera ids they may view and manage), signed with the SHA-256 of the
  app's own key — to every proxied `GET /apps/{id}/ui` and
  `POST /apps/{id}/actions/{name}`. The SDK verifies it (stdlib only)
  and exposes `current_user()` / `self.current_user` inside `ui_html()`
  and `on_action()`, with `can_see()` / `can_manage()` / `visible()`
  helpers, so an app renders per user and refuses actions on cameras
  the caller may not control without a login of its own. Absent or
  invalid → `None`, never partial trust. `docs/APP_SURFACES.md` §5.
- **Superusers can be created and managed through the API.**
  `POST /users` and `PUT /users/{id}` accept `is_superuser`; creating,
  promoting or demoting a superuser requires the caller's TOTP code in
  `X-MFA-Code` (like delete). You cannot demote yourself, and the last
  active superuser cannot be demoted, deactivated or deleted. Until now
  the first-time-setup admin was the only superuser a deployment could
  have without a database edit. The Users page gains the checkbox.

- **Occupancy heatmap.** The occupancy app bins where watched entities
  stand (foot point of every detection) into a per-camera grid and ships
  sparse deltas as `occupancy.heatmap.v1`; core sums them per camera-hour
  and the Occupancy page paints the last hour / today / 7 days over a
  still of the camera. Zero extra inference — it rides the boxes the app
  already receives. `heatmap_enabled` / `heatmap_publish_seconds` in the
  app's config.
- **Footfall and dwell.** Draw an entry line on a camera (catalog →
  Configure) and the app counts entries and exits through it per tracked
  visitor; every tracked stay inside the zone is timed. Shipped as
  `occupancy.footfall.v1`, kept per camera-hour, and shown on the
  Occupancy page as 24 h tiles (entered / exited / average / longest
  stay), an hourly flow chart, and per-zone in/out, average stay and
  "inside now". `max_dwell_seconds` raises a medium alert when one visitor
  stays too long.
- **Occupancy report.** A printable period report (7 / 14 / 30 days) from
  the Occupancy page: peak occupancy and when, average occupancy, busiest
  hour, limit exceedances, footfall by day and per camera, average and
  longest stay — bucketed in the browser's local time. Print → PDF, like
  the vehicle movement report.

### Fixed

- **Every app said "requires object_detection — not installed".** The
  catalog, the app page and the AI Adapters page read each adapter's
  tasks from `adapters[name].tasks_advertised`, but KAI-C nests the
  contract under `adapters[name].capabilities` (which the server's
  skills registry already read correctly) — so no task was ever found.
  One shared reader (`app/src/lib/kaic.ts`) now handles the real shape,
  and the platform's Tier-0 detect-pipeline counts as providing
  `object_detection` when it is running (it is what Detector apps
  consume; no adapter needed). The badge says "provided by Tier-0" /
  "available" / "nothing provides it" accordingly.
- **Occupancy heatmap rendered as speckle, not heat.** Every grid cell
  with a single stray detection was painted as a visible square (an
  alpha floor of 18% plus square-root scaling), and the only smoothing
  was a bilinear upscale, so a day of foot points over a road scene
  looked like blue confetti. The canvas now blurs the 48×27 grid
  (separable 5-tap Gaussian) into a density field before colouring,
  scales against the blurred peak, and ramps alpha from zero — isolated
  hits fade into the still, dwell areas reinforce.
- **Occupancy entry lines could not be saved.** The catalog editor
  writes a tripwire as `{a, b, count_direction}`, but config validation
  demanded a list for every `geometry.*` type, so every entry line ever
  drawn was refused with "must be of type geometry.tripwire". Geometry
  params are now validated for their real shape (polygon = list of
  `[x, y]` points, any count; tripwire = `{a, b, count_direction}` or
  null). The occupancy app also ignored the direction picked in the
  editor (hard-coded `both`) and did not apply a direction-only change;
  both fixed.
- **Occupancy → Configure opens in place.** The page opened the app's
  detail view in the catalog; it now opens the same config form as a
  modal over the live page and refreshes the board on close, so an
  operator draws a zone and watches the counts move.
- **Frontend typecheck in CI.** `vite build` strips types without
  checking them, so `DeviceFirewall` shipped a `variant="secondary"`
  that no `Button` variant accepts (now `outline`). `npm run
  typecheck` (`tsc --noEmit`) runs before the build in `ci.yml`.

- **Test suites no longer leak swapped `core.*` modules into each
  other.** `server/tests/conftest.py` snapshots the `core` namespace of
  `sys.modules` per test module and restores it, so a suite that purges
  `core.config` to re-validate `Settings` (`test_m1b`, `test_m1c`) no
  longer leaves later modules monkeypatching a stale `settings` object
  — the pass-alone / fail-in-suite 401s.
- **App-images CI retries the Buildx setup once.** Docker Hub 502s while
  pulling `moby/buildkit` failed PR runs unrelated to the change; there
  is no non-Hub mirror to pin, so the setup step is `continue-on-error`
  with a single retry.
- **camera-agent `/health` no longer lists camera handles.** The open
  health probe now reports `camera_count`; the roster stays behind the
  authenticated `/cameras` route and the contract `/state` door the App
  Catalog scopes per viewer.

- `PUT /users/me` was unreachable for non-superusers (declared after
  `PUT /users/{user_id}`, which captured it and demanded superuser), and
  its "strip admin-only fields" logic wrote NULL into `is_active` /
  `role_id` instead of dropping them — `{"is_active": false}` locked the
  caller out of their own account.

- **The occupancy app now applies its configuration.** It never overrode
  the SDK's live-config hook, so thresholds saved on the Occupancy page
  ("applied live"), watch labels, and every zone drawn in the catalog were
  ignored until a restart — and drawn zones were never read even then.
  All of them apply live now; erasing a drawn zone returns the camera to
  the whole frame. The page also shows why a board is empty (which labels
  are watched; whether core can reach the app) instead of a blank grid.
- **Occupancy alert storm.** A zone hovering at its limit flipped
  over/normal on almost every frame, and with the return-to-normal silent
  each upward flip fired a fresh HIGH alert — one every second or two. The
  app now holds a per-zone `alert_cooldown_seconds` (default 120) between
  repeats of the same over/under alert, and the shipped config debounces
  a new band over 3 frames instead of 1. The live level on the page still
  tracks every flip.
- **Plate reads are written by agreement, not by whoever read first.**
  The early track-confirm read (taken when the car is smallest) used to be
  final, and on blurry footage it put a hallucination into the register at
  "conf=1.00" — per-character probabilities saturate on motion blur, so
  the confidence floor filtered nothing. Core now OCRs every look at the
  car (the early read plus the candidate crops) and writes a plate only
  when `OPENNVR_PLATE_MIN_AGREEING_READS` (default 2) looks agree within
  one character; a consensus outranks any single read, an earlier
  consensus is never overwritten, and a visit that only ever had one look
  still writes it, marked "single-frame read" in the Vehicles dialog.
- **Every plate keeps the frame it was read from.** KAI-C republishes each
  accepted read core's own sweep makes as `plate.recognized.v1`, and the
  bus consumer — which holds no image bytes — won the write race, leaving
  rows with a number but no plate crop and no read frame ("no full frame
  stored for this read"). The consumer now defers to a sweep that owns the
  row, and a sweep that finds the same plate already written attaches the
  crop and frame instead of dropping them.
- **No more photos of the wrong car.** A plated row without its read
  frame no longer shows the visit's vehicle-best frame as if it were the
  read — on a merged track that frame is the NEXT car. The row thumbnail
  is a neutral tile and the dialog says the read frame was not stored,
  offering the vehicle photo only on request and labelled.
- **Junk reads never reach the bus.** Clipped fragments (`K884` of
  `K884RS`), weak localisations (a badge), and reads where the localiser
  found no plate at all were published and then filtered by one consumer
  while the LPR app alerted "Unknown vehicle K884" on them. KAI-C now
  applies those gates before publishing, and core rejects
  not-localised reads (`OPENNVR_PLATE_REQUIRE_LOCALISATION`).
- **Fuzzy duplicate-sighting dedup.** Plates within
  `OPENNVR_PLATE_DEDUP_DISTANCE` (default 1) of a plate seen inside the
  window on the same camera are the same car read slightly differently,
  not a new vehicle.

### Changed

- The fast-plate-ocr adapter overlay now takes `OPENNVR_LPR_MODEL`
  (default `cct-s-v2-global-model`), `OPENNVR_LPR_MIN_PLATE_PX`
  (default 80 — a narrower plate is a guess, not a read) and
  `OPENNVR_LPR_MIN_CONFIDENCE` from `.env`.

## [0.1.4] — 2026-08-26

The Tier-0 detect pipeline gets a CPU budget it actually respects, the
camera agent becomes a usable front end rather than a demo surface, and the
installer stops producing installs that look finished but cannot answer a
question. 99 merges since 0.1.3.

### Added

- **Per-camera Tier 0.** Capability assignments are stored per camera
  (schema + endpoint), the Assignments editor suggests and annotates them,
  and unassigned cameras can be skipped outright. Per-camera detail and the
  events flow are visible on the AI page.
- **Decode dials that cut CPU without costing detections.**
  `DETECT_DECODE_SKIP=nonref` drops non-reference frames inside the decoder
  rather than after it (default on, provably lossless), decoder threads are
  capped, loop-filter skip is opt-in, and adaptive decode
  (`DETECT_DECODE_IDLE=nokey`, default on) decodes keyframes only while a
  scene is quiet and goes full-rate on activity. Decode is the dominant
  cost in the pipeline, so this is where the savings are.
- **The decode config a camera is actually running is exported as a
  metric,** so the dials can be verified from Prometheus instead of
  inferred from env files. Joins to the other per-camera series on
  `camera`.
- **RF-DETR detector head plus an eval harness,** so swapping detectors is
  a measured change rather than a hopeful one. `onnxruntime` now ships in
  the service image and the loaded detector names itself loudly at boot.
- **Camera agent, substantially rebuilt.** A History card with the photos
  the NVR kept, ask-me chips and a header health dot; Activity plus one
  Automations card covering alarms, watches, background tasks and reports;
  a docked chat bar with dictation by default and one compact Talk button;
  a phone tab bar so the page is one section at a time instead of one long
  scroll; 1 fps live stills on the camera screen; per-turn pipeline traces;
  timestamps on every message; and absolute clock windows
  ("from 2pm to 3pm") reaching `search_history`.
- **End-to-end system self-check** with honest degradation — every
  capability path exercised and reported, rather than a green light that
  means "the process started".
- **Live camera connectivity on the camera list response,** and the camera
  list refreshes when the socket reports a change.
- **Model identity and domain metrics flow through the rollup to the AI
  Adapters page,** with sparklines for output trends.
- **ONVIF substreams by default** — a camera's own low-res stream is stored
  and used, which is what makes the Tier-0 tap cheap.

### Changed

- **Defaults now match what was actually tested:** `CAPTION_ADAPTER=ollamavlm`
  with `DETECT_FPS=2` out of the box, and the installer promotes the
  field-tested `qwen3:1.7b` + `gemma3:4b` pairing sized to the detected
  hardware. `occupancy-counting` and `footage-search` are on by default.
- **The live AI-models polling loop is retired** in favour of the
  event-driven path.
- **Image pins move to `0.1.4`** for both `CORE_TAG` and `ADAPTER_TAG`.
  `CAPTION_ADAPTER_TAG` is now blank: adapter releases from 0.1.4 publish
  the `ollamavlm` image, so every adapter rides one pin again.

### Fixed

- **CRITICAL — detection was dead by default.** `nonref` emitted a token
  ffmpeg rejects, so the decoder failed on startup for anyone on the
  default config.
- **`DETECT_HWACCEL` never reached the workers,** so hardware decode was
  configured and not used.
- **Visits were posted with `int('cam1')`** instead of core's numeric
  camera id, losing history for every camera whose id was not a bare
  number.
- **Tier-0 gate records masked the detections behind them,** so alarms
  could not see people the pipeline had already found.
- Pipeline robustness under load: NATS retries no longer give up, visit
  persistence stops losing history, Tier-1 dispatch is fair, ORT threads
  are capped, heavy motion no longer starves track re-verification,
  recovery is desynchronised so a fleet stops retrying in lockstep, the
  best-frame store has a per-camera quota, the frame-age map is guarded
  against concurrent workers, expiring stream tokens self-heal without
  leaking, and worker shutdown is parallel and interruptible.
- **A powered-off camera no longer leaks secrets or looks like a crash,**
  and a fixed-shape model no longer takes its camera down.
- **Evidence crops carry context** rather than the bare box.
- **Alarms:** they point at the sighting, tick in the site's timezone and
  speak am/pm, refuse to arm on a target that cannot fire, dedup and delete
  idempotently, and history admits a visit that is still being written.
- **Camera agent:** the roster follows OpenNVR instead of freezing at page
  load, cameras deleted in OpenNVR are forgotten and tool enums re-baked,
  the camera strip stops serialising cameras, a dropped WebRTC stream stops
  claiming to be live while a transient ICE blip no longer demotes it,
  frame URLs refresh on reconcile so previews survive JWT expiry, voice
  turns are cancellable with honest TTS failure, and the phone layout stops
  pushing Talk/Reset off-canvas.
- **Installer:** a bare `ollama` binary is no longer accepted as a working
  runtime, the bundled ollama pull is skipped when an external LLM is set,
  the VLM is pre-pulled at `up` so a picked `gemma3`/`qwen2.5vl` does not
  arrive broken, `system_check.py` ships in the image, and models are sized
  to the machine.
- **Cameras:** editing one re-points its MediaMTX path, the recording badge
  reconciles with the stream beside it, the streaming port shown is the one
  actually in use, discovered cameras with no password can be connected,
  and "Recording" is no longer claimed beside a disconnected stream.
- **Sovereignty:** host-local egress is respected, and the WebRTC ICE port
  is configurable.

## [0.1.3] — 2026-08-18

### Added

- **Canonical event & evidence store.** Tier-0 finished visits are now
  persisted server-side with their best-frame evidence photos — events
  survive restarts and become queryable memory instead of ephemeral
  stream chatter. Events history is owner-scoped like every other
  camera route.
- **The agent remembers — and can look back at footage.** The
  camera-agent gains `search_history` over the events store (and
  distinguishes "nothing came" from "I couldn't check"), plus
  past-footage tools: `describe_event` describes a past event from its
  kept photo, `describe_window` narrates a past time window straight
  from the recordings, and `describe_camera` takes a fresh live look
  for static scenes. Backed by a new `GET /recordings/frame` endpoint
  that returns one JPEG at a past instant.
- **License-plate enrichment.** Vehicle visits get a registration
  number via LPR, with an OCR burst guard and an attributed audit
  trail.
- **System resource monitoring + alerts.** Host CPU, RAM, and disk are
  monitored with alerting — a disk filling up is no longer silent
  (#244).
- **Camera delete vs deactivate.** Deleting a camera is now a separate
  action from deactivating it, with a recycle bin, hard delete, and a
  duplicate-camera alert (#243).
- **Recording identity + recovery.** Recordings are stamped with
  on-disk camera identity; after a DB wipe, unowned footage is
  quarantined instead of silently re-mapped to the wrong cameras, and
  a recovery UI walks through re-attaching it (#239).
- **Timezone at install.** The installer offers timezone selection,
  defaulting to the host's local zone (#232).
- Tier-0 recall/memory benchmark harness — measures whether tier-0 +
  event memory earn their keep.
- Docs: RFC-0001 architecture; a one-picture pipeline mental model
  (perception → policy → live vs memory).
- CI: release-pin verification — every `ghcr.io/open-nvr` image pinned
  by `.env.example`/compose must exist on GHCR before a PR merges or a
  release tag lands, making issue #212's broken-install class
  unmergeable.
- **ARM64 (Apple Silicon / Raspberry Pi 5) install support.**
  `ghcr.io/open-nvr/core`, `detect-pipeline`, `camera-agent`, and
  `camera-agent-lite` now publish `linux/amd64` + `linux/arm64` manifest
  lists, and the default adapter pin moves to `ADAPTER_TAG=0.1.3` — the
  first [ai-adapter](https://github.com/open-nvr/ai-adapter) release with
  ARM64 images. Previously a fresh install on an M-series Mac died in
  `docker compose pull` with a bare
  ``no matching manifest for linux/arm64/v8``.
  `llamacpp-adapter`/`smolvlm-adapter` (camera-agent-lite) remain
  amd64-only pending upstream ggml-org/llama.cpp#19177.
- **Installer architecture preflight.** `install.sh`/`install.ps1` now
  check every pinned image's manifest list against the host architecture
  before pulling, and name the unsupported images instead of surfacing
  the daemon's error. `OPENNVR_ALLOW_EMULATION=1` opts into running the
  amd64 images under emulation (exports
  ``DOCKER_DEFAULT_PLATFORM=linux/amd64`` for the whole stack).

### Fixed

- **Recording & playback overhaul.** The stall watchdog confirms a
  stall against the filesystem before alarming; HLS sessions use the
  stored codec column and probe only as fallback; the reconciler's
  periodic pass scans only the window's date dirs; clip export probes
  upstream status before committing a response; a timeline drag held
  at the visible window edge auto-pans instead of dead-stopping
  (#233); the dashboard shows real footage metrics with a per-camera
  breakdown instead of counting camera-days (#234).
- **Streaming auth survives recreating core.** The MediaMTX JWT
  signing keypair is persisted in a named volume, so recreating the
  core container no longer breaks all streaming auth (#228).
- Live tile no longer permanently sticks after a stream hiccup once
  the 60-minute token expires — the token refreshes on auth-rejected
  WHEP/HLS requests (#241) — and recovers after a MediaMTX restart
  instead of staying on "Camera offline" (#231).
- Camera discovery: the dialog shows the scan range and allows a
  one-off override or persisting a new Camera LAN (#236); subnet scan
  bursts no longer wedge Docker NAT, so rescans find cameras again
  (#235); ONVIF discovery scans the host LAN instead of the Docker
  bridge (#257).
- A camera no longer loses its MediaMTX path permanently when
  duplicate provisioning races a config reload — delete + re-add is
  atomic now, and unchanged config replacement is a no-op (#218).
- nginx re-resolves upstream DNS at runtime, so recreated containers
  don't 502 behind a cached IP.
- Browser-facing stream URLs follow the current origin instead of
  being pinned to one LAN IP, and the start scripts use route-aware
  LAN IP detection — no more broken playback from a second NIC or a
  VPN tunnel address.
- Installer: the camera-agent selection no longer exits silently at
  the mode prompt.
- camera-agent-lite grounding: the small model no longer invents past
  events it never saw.
- MediaMTX runs as uid 1000 so the backend can actually delete
  recordings (#243).

## [0.1.2] — 2026-08-12

### Added

- **Tier-0 detection pipeline.** A new `detect-pipeline` service that runs
  an always-on, CPU-cheap analysis loop per camera — hardware-accelerated
  ffmpeg decode, improved motion detection, a lean size-aware object
  tracker, and attribute-aware best-frame selection — and gates the
  expensive AI model so it only runs when something worth analyzing
  happens. Ships as a compose service **on by default in shadow mode**
  (observe and collect evidence, enforce nothing) from
  `ghcr.io/open-nvr/detect-pipeline`, pinned via `CORE_TAG`. Highlights:
  - Pluggable detector backends: ONNX YOLOv8 via OpenCV `cv2.dnn` by
    default, ONNX Runtime optional (`DETECT_ONNX_BACKEND`). OpenCV 5
    supported.
  - The gate publishes Tier-0 events to NATS (token-authenticated) and
    discovers cameras via the existing internal endpoint — no server
    changes needed.
  - **Tier-1 dispatch**: gate escalations run the gated model through
    KAI-C with declarative, model-agnostic routing (flag-gated off by
    default). Gate mode is a managed setting — the pipeline obeys the UI,
    live.
  - **Guided promotion card** in the UI: go from shadow-mode evidence to
    enforcement in one click, with a best-frame VLM check on by default.
  - Metrics end to end: compute-gated (Tier-0) metrics in the AI Adapters
    view, model-attributable detector metrics for model-vs-model
    benchmarking, per-stage latency, operator keeping-up health, process
    CPU/RAM, and a benchmark harness. Demo polling replaced with a
    `/updates` WebSocket push.
  - Adapter SDK: opt-in `consume_tier0` helpers bridge Tier-0 into any
    DetectorApp.
  - CI builds and publishes the image and runs the pipeline's 100+ test
    suite on every push.
- **Synchronized multi-camera playback.** New Sync Playback screen plays
  several cameras side by side on one shared timeline, with a recording
  calendar for picking the day and per-tile playback controls.
- **MFA enrollment wall.** Users without enrolled MFA can log in with
  their password and are then walked through TOTP enrollment before
  reaching the app — no more locked-out accounts, no unenrolled ones
  either.

### Changed

- Sidebar revamped: compact layout, icon-only collapse toggle, larger
  collapsible group headers, pinned NVR items, themed thin scrollbar.
- Live view, top bar, and the recording/playback screen polished.
- RBAC user/role dialogs restyled to match the Add Camera dialog, and
  RBAC screens now show readable validation messages instead of crashing
  on 422 responses.

### Fixed

- Opening the camera menu no longer distorts the page layout, and
  dropdown menus close when clicking outside them.
- Tier-0 operational hardening: workers can no longer become silent
  zombies, the NATS publisher authenticates against the token-auth
  broker, the pipeline no longer starves the lite agent's CPU-bound
  models, and the gate heartbeat anchors to the first frame instead of
  firing immediately.

### Security

- Deleting, deactivating, or reactivating a user requires the admin's
  MFA code via an in-app confirm dialog — and the check is enforced
  server-side, so a direct API call can't bypass it. Self-deletion and
  self-deactivation are blocked outright.

## [0.1.1] — 2026-07-31

### Added

- **Multi-vendor camera configuration console.** View and change camera
  settings straight from the OpenNVR UI instead of each camera's own web
  page. Vendor drivers (ONVIF, Hikvision, Dahua, CP Plus) are picked
  automatically by probing the camera; the native CGI driver covers 24
  image settings plus smart features, events, and services. Device
  settings live in their own section (out of the camera tab) with a
  camera picker, capability tabs, and an IP allowlist. A "Camera web
  page" link opens the camera's own UI for anything a driver doesn't
  cover yet.
- **Universal camera discovery.** Discovery now finds cameras however
  they're configured: probes the common ONVIF ports (8000 / 8080 / 8088 /
  2020 / 8899) instead of just 80, works over both http and https
  (including cameras that force HTTPS), TCP-prechecks the subnet so a
  busy /24 scan doesn't miss slow cameras, auto-resolves and remembers
  each camera's control port, and extracts deep ONVIF capabilities (OSD,
  motion, smart features, events, users, storage, reboot) for any brand.
  New native driver for Xiongmai-based cameras — the board inside many
  budget and OEM brands.
- **H.265 (HEVC) recordings play in the browser.** Recordings from H.265
  cameras are remuxed on the fly to a browser-playable MP4 — pure
  Python, no ffmpeg. Seeking uses HTTP Range reads inside the already-
  loaded file, so scrubbing doesn't re-download anything, and the whole
  file's timeline is seekable. The remux is cache-free with growth caps
  so it can't fill the disk. A file that is still being recorded now
  plays up to its last minute instead of being unavailable until the
  camera finishes writing it.
- **Device firewall with trust-on-first-use.** A browser or device must
  be approved once before it can use the app. Identity is a hashed,
  server-issued token (sent as a request header), so two devices behind
  the same NAT router don't inherit each other's approval and approvals
  survive logout.
- **camera-agent-lite example.** The camera-agent voice + chat demo
  rebuilt on fully local llama.cpp / whisper.cpp / Piper / SmolVLM
  adapters — no Ollama and no `.env` editing; adapter config derives
  from `INTERNAL_API_KEY`; demo on port 9101. The compose overlay is
  pull-only from GHCR, with image versions pinned via `ADAPTER_TAG` and
  `CORE_TAG` in `.env`.
- **Agent demos reachable from the LAN, behind login.** Both camera-agent
  demos are now published on the LAN over HTTPS with self-signed agent
  certificates, gated by the OpenNVR login and the device firewall. The
  start banner prints the agent demo URLs whenever an agent profile is
  active.
- **Small-LLM hardening for the camera agent.** Camera names are resolved
  even when speech-to-text mangles them, the agent no longer emits
  tool-speak or "please wait" dead-ends, and conversations keep a
  rolling chat history. The demo mic works over plain HTTP first.

### Changed

- Settings are reorganized into **Camera** and **NVR** scopes; the dead
  "General" section is gone. WebRTC settings (STUN / TURN / transport
  policy) are now actually wired through to MediaMTX.
- Device-setting writes are RBAC-gated — viewers can look, only
  operators/admins can change.
- Clicking a recording that is still being written routes to Live View
  instead of a player that could never reach the end.
- CI publishes `camera-agent` and `camera-agent-lite` images to GHCR.

### Fixed

- **Image upgrades no longer strand the database.** On boot the server
  backfills newly added columns and stamps the Alembic migration head,
  so a container upgraded from an older image migrates itself — no
  manual `alembic upgrade` needed. The Alembic script path is pinned
  absolute so this works from inside the container.
- HEVC playback no longer flickers or loops at the end of a recording.
- The login overlay could get stuck on screen after signing in
  (a CSS `display:flex` rule beat the `[hidden]` attribute).
- The device firewall no longer locks out every browser — the device
  token is sent as a header rather than a cookie.
- The device-settings camera picker read the camera list from the wrong
  response field and showed nothing.
- Removed an orphaned settings model that broke pytest test collection.

### Security

- Proxy-header trust (`X-Forwarded-For` / internal CIDRs) is narrowed to
  the pinned Docker subnet, so a spoofed header from the LAN can't
  impersonate an internal service.
- Agent demo pages require an OpenNVR login and an approved device —
  they are never exposed unauthenticated.

### Documentation

- README: animated hero demo of the camera agent answering questions
  about real CCTV footage with live detections; opening section
  rewritten so searches for ONVIF / RTSP / self-hosted NVR / object
  detection actually find the project.

## [0.1.0] — 2026-07-14

First public release. The architecture has been redesigned around three
principles: secure by default, sovereign by design, and pluggable by contract.

### Added

#### Architecture

- **Pluggable AI adapter ecosystem.** Any model behind a REST or WebSocket
  endpoint becomes a first-class capability via the AI Adapter Contract v1.
  Seven reference adapters ship at v0.1: YOLOv8 object detection (ONNX,
  WebSocket streaming), InsightFace face detection + recognition with REST
  face-DB enrollment, Whisper ASR via faster-whisper, Piper TTS with inline
  audio response, fast-plate-ocr license-plate recognition, BLIP scene
  captioning, and ByteTrack multi-object tracking (the first post-processor
  adapter — composes with any detection-shaped upstream by chaining through
  KAI-C). Plus the Ollama integration with OpenAI-style tool calling. Wire
  spec lives in [`docs/AI_ADAPTER_CONTRACT.md`](docs/AI_ADAPTER_CONTRACT.md);
  authoring guide and template scaffold in the sister
  [`ai-adapter`](https://github.com/open-nvr/ai-adapter) repo.
- **`opennvr-adapter-sdk`.** Apache-2.0 SDK that adapter authors install to
  write a new detector in ~30 lines of code. Lives in the
  `open-nvr/ai-adapter` repository; PyPI publish wires off the first
  `sdk-v*` tag — until then, install from source.
- **NATS event bus.** Inference results and alerts publish to
  `opennvr.inference.*` and `opennvr.alerts.*` subjects. Build downstream
  applications with the copy-as-template subscriber pattern.
- **KAI-C middleware.** Sits between the OpenNVR server and adapter containers,
  enforcing sovereignty, recording the audit chain, and proxying HTTP and
  WebSocket inference calls.
- **End-to-end correlation ID.** Every inference carries an
  `X-Correlation-Id` joined from alert → middleware → adapter line, so an
  operator investigating "why did this alert fire at 22:14?" never has to
  guess.
- **Model fingerprint drift detection.** sha256 of every loaded model is polled
  every 60 seconds. Drift surfaces as an `adapter.fingerprint_mismatch` audit
  event — never silence.
- **Append-only audit log.** Adapter registration, refusal, drift, inference,
  and sovereignty violations are all recorded with reason codes that grep
  cleanly.

#### Examples

- `intrusion-detection` — detect people in restricted zones during restricted
  hours, with HTTP and WebSocket transports.
- `loitering-detection` — NATS subscriber with a dwell-time state machine.
- `inference-listener` — minimal NATS subscriber template for community
  contributors.
- `alerts-subscriber` — fan-out alerts to webhooks, logs, or your own tooling.
- `license-plate-recognition` — drives YOLOv8 + the fast-plate-ocr adapter
  via KAI-C in a two-stage chain, with allowlist / denylist watchlist
  routing and Pillow-based plate cropping.
- `smart-doorbell` — drives the InsightFace adapter via KAI-C, classifies
  visitors into family / known / unknown with severity routing, and embeds
  a base64 JPEG snapshot of unknown faces directly in the alert envelope
  so downstream relays (a ~15-line Telegram / ntfy / Discord bridge — see
  `alerts-subscriber/` for the template) can post the photo with the
  notification. Pure-REST enrollment flow — `python smart_doorbell.py
  enroll --image alice.jpg ...` works from any machine that can reach the
  adapter, no shared volume, no desktop GUI.
- `package-delivery` — drives YOLOv8 against a porch ROI, threads detections
  with a per-camera IoU tracker, and runs a state machine that distinguishes
  arrival, optional linger, and disappearance. The disappearance event
  routes "owner pickup" vs "porch pirate" by whether a person was sighted
  in the ROI during a configurable lookback window — info vs high severity.
  The whole point is the state machine: copy this folder and replace the
  predicate to ship "car arrived and stayed", "dog left the yard", "shed
  door open longer than X" without rewriting the alert plumbing.
- `home-assistant-relay` — a NATS subscriber that bridges
  `opennvr.alerts.>` into Home Assistant entities via MQTT discovery
  (recommended — HA auto-creates the entities on the first fire with
  the right device_class, friendly name, and device card) or HA's
  REST `/api/states` endpoint. Built-in mapping rules cover every
  shipped OpenNVR producer-side example (smart-doorbell,
  package-delivery, intrusion-detection, loitering-detection,
  license-plate-recognition); operators override per source and per
  camera via the `mappings:` config block. Binary sensors hold ON
  for a configurable window then auto-flip OFF so HA automations
  read the alert as an event, not a sticky alarm. Closes the loop:
  OpenNVR fires alerts → HA dashboards and automations consume them
  with zero extra wiring beyond the standard HA UI.
- `camera-agent` — a voice agent that grounds its answers in live
  OpenNVR camera feeds via tool calling. Pipecat pipeline with Silero
  VAD on a WebSocket transport; custom Pipecat services wrap the
  Whisper / Ollama / Piper adapters for the streaming voice path, and
  four registered tools (BLIP scene caption + YOLOv8 detection +
  InsightFace recognition + NATS event history) hit KAI-C for the
  auditable inference. All CPU-runnable; default model `llama3.2:3b`
  is roughly 3 GB RAM and 5-15 tok/s on a modern CPU. The first
  OpenNVR example where cameras have agency, not just data — operators
  ask "what's on the front porch?", the agent runs the right tool
  against the right camera and answers in voice. Ships in v0.1 with
  the three v0.1 integration gaps closed: the BLIP SDK adapter is
  now live alongside InsightFace + YOLOv8; the Piper SDK adapter
  supports inline ``audio_b64`` responses so the camera-agent's
  Pipecat TTS service gets audio bytes back over plain HTTP; and a
  camera-agent-local raw-PCM WebSocket serializer lets the
  self-contained ``/demo`` page work with vanilla JS + AudioContext
  without bundling Pipecat's JS client. 52 unit tests cover the
  config loader, frame cache, event ring, tool dispatch, and the
  raw-PCM serializer.

Each example ships with a `config.example.yml`, a `README.md`, and a focused
test suite designed to be read in five minutes.

#### Performance

- **Inference fast-path: KAI-C taps MediaMTX's loopback RTSP instead of
  double-pulling the camera.** The inference frame-capture loop now reads
  from `rtsp://mediamtx:8554/cam-N` (plaintext, internal-only) instead of
  opening a second concurrent RTSP session directly to each camera.
  Eliminates the double-pull most consumer cameras can't tolerate and
  removes the per-frame TLS overhead the previous path would have paid on
  a same-kernel hop. Pi-class hardware sees roughly 15–35% headroom back
  in the steady-state inference budget. JWT auth still applies — KAI-C
  mints a wildcard-read token through `MediaMtxJwtService` and appends it
  to the URL as `?jwt=<token>`. Operators in distributed deployments can
  flip back to the per-camera RTSP pull via
  `INFERENCE_USE_MEDIAMTX_TAP=false` plus `rtspEncryption: "strict"`
  in `mediamtx.docker.yml`. Trust-boundary rationale documented in
  [`docs/SECURITY_ARCHITECTURE.md`](docs/SECURITY_ARCHITECTURE.md)
  §"RTSP encryption posture".

#### Installation

- **Tier 0 install path** (`docker-compose.tier0.yml`). Pulls pre-built
  container images from `ghcr.io/open-nvr/*` — no source build, no
  toolchain, no manual model downloads. NVR core + YOLOv8 detection in
  ~5 minutes wall-clock on a typical home broadband link. Camera-agent
  voice overlay is one additional compose flag (`-f
  docker-compose.camera-agent.yml --profile camera-agent`). YOLOv8
  weights auto-fetched from Hugging Face on first boot.
- **Pre-built container images** on GHCR: `ghcr.io/open-nvr/core` plus
  the seven per-adapter images (yolov8 / piper / whisper /
  fast-plate-ocr / insightface / blip / bytetrack). Published by the
  `publish-images.yml` workflow on every release tag.
- **Interactive installer.** `./start.sh` (Linux / macOS) and `.\start.ps1`
  (Windows) still work as the source-build path — useful when running an
  unreleased commit or modifying the core itself.
- **`make secrets` / `make secrets-env` / `make check-secrets`** for
  bare-metal developer workflows.
- **Reusable React frontend** with a first-time-setup flow that gates admin
  activation on a one-time token.

#### Documentation

- [`docs/AI_ADAPTER_CONTRACT.md`](docs/AI_ADAPTER_CONTRACT.md) — wire spec for
  adapter authors.
- [`docs/SECURITY_ARCHITECTURE.md`](docs/SECURITY_ARCHITECTURE.md) — threat
  model, control mapping, and the academic paper that informs the architecture
  ([Zenodo DOI 10.5281/zenodo.22804254](https://doi.org/10.5281/zenodo.22804254)).
- [`docs/COMPLIANCE.md`](docs/COMPLIANCE.md) — paper §3 → §4 → code mapping
  plus framework alignment table (CISA Secure-by-Design, NIST CSF 2.0,
  NIST AI RMF, ISO/IEC 27001, ETSI EN 303 645, GDPR, India's DPDP Act).
  Procurement-grade evidence trail.
- [`docs/GOVERNMENT_DEPLOYMENT.md`](docs/GOVERNMENT_DEPLOYMENT.md) — printable
  procurement one-pager. FCC Covered List substitution argument plus the
  "operational sovereignty — your AI, your tactics, your hardware" framing
  for defence / critical-infrastructure / regulated deployments.
- [`docs/USE_CASES.md`](docs/USE_CASES.md) — per-industry fit guide for
  12 segments (critical infra, defence, government, healthcare, education,
  industrial, logistics, retail LP, cannabis compliance, construction,
  aviation / maritime / ports, smart city) with honest scope caveats.
- [`docs/COMPARISONS.md`](docs/COMPARISONS.md) — honest head-to-head with
  Frigate, ZoneMinder, Shinobi, Viseron, and Verkada. Acknowledges what
  each does well before stating where OpenNVR fits differently.
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — what's shipped, v0.2 plans
  (YOLOv11, CLIP semantic search, pose, audio events, AD/SAML SSO,
  multi-host, TelemetrySource), v0.3+ direction (go2rtc evaluation,
  federated AI, hardware trust anchors).
- [`docs/SUPPORT.md`](docs/SUPPORT.md) — community support channels and
  commercial-support tiers (deployment, custom adapters, compliance
  evidence packs, SLA, sponsored development) via
  [contact@opennvr.org](mailto:contact@opennvr.org).
- [`docs/LOCAL_SETUP.md`](docs/LOCAL_SETUP.md) — bare-metal developer setup.
- [`docs/DOCKER_SETUP.md`](docs/DOCKER_SETUP.md) — Docker-only path.
- Per-example `README.md` files documenting each reference application.

### Security

OpenNVR was rebuilt to close every systemic IP-camera weakness documented in
recent academic work on networked surveillance. The defaults are deliberately
strict; every relaxation is an explicit operator decision recorded in the
audit log.

- **No shipped default password.** The admin account activates via a one-time
  setup token printed to stdout on first boot. The token is consumed on first
  successful use; a fresh one is minted on every restart that finds a pending
  user.
- **Strong-secret validators.** The server refuses to boot if `SECRET_KEY`,
  `MEDIAMTX_SECRET`, `INTERNAL_API_KEY`, or `CREDENTIAL_ENCRYPTION_KEY` is
  shorter than 32 characters or matches a placeholder pattern.
- **Camera credentials encrypted at rest** under a Fernet key the validator
  refuses to accept if it's a placeholder.
- **Offline mode by default.** Cloud-touching routes (cloud recording, cloud
  AI inference, federated streams) return 403 unless `DEPLOYMENT_MODE` is
  explicitly set to `hybrid` or `cloud`. The deviation is audit-logged at
  boot and surfaced at `/api/v1/system/posture`.
- **AI sovereignty enforcement.** KAI-C refuses to register adapters that
  declare `network_egress` permissions under the default
  `AI_SOVEREIGNTY=local_only` policy.
- **MediaMTX bound to loopback by default.** Cloud-style `0.0.0.0` binds are
  rejected by the boot validator.
- **Path-traversal hardening** on recording storage. `..` and absolute paths
  are refused server-side; symlinks resolve within the configured root.
- **RTSPS, HLS-TLS, and WebRTC-TLS on by default.** MediaMTX refuses to start
  without `server.crt` / `server.key`; the bundled `mediamtx-certs-init`
  service generates a 10-year self-signed pair on first boot if none exists.
  Plaintext outputs require `MEDIAMTX_ALLOW_PLAINTEXT_OUTPUTS=true`, which is
  recorded in the boot audit log.
- **Per-camera transport-security policy.** Each camera carries a
  `transport_security` field — `rtsps_required` / `rtsps_preferred` /
  `plaintext_allowed`. RTSPS reachability is probed on add; operators can
  override per-camera. Stream provisioning refuses plaintext for
  `rtsps_required` cameras across every code path that touches stream config.
- **Account lockout** after repeated failed logins, with a clear feedback
  message and a 180-second cool-down.

### Fixed

- **TLS certs are now auto-configured for the operator's actual
  LAN IP (ISSUE-6 v9).** Previously, `nginx-certs-init` and
  `mediamtx-certs-init` baked the SAN list with only loopback
  addresses unless the operator manually set `OPENNVR_HOST_IP` in
  `.env`. Result: a phone visiting `https://192.168.1.100/` got
  TWO browser warnings — self-signed CA AND CN/IP mismatch — and
  WebRTC ICE could fail because the host advertised had no
  matching cert. Now `start.sh`'s `configure_nginx_bind_host`
  exports `OPENNVR_HOST_IP` automatically based on the same
  detection used for `NGINX_BIND_HOST` (uplink IP in dual-NIC,
  detected LAN IP in single-LAN) — but never overrides an
  operator-set value, so explicit `.env` choices still win. Both
  cert-init containers consume the env var via compose
  interpolation and add it to their SAN lists. mediamtx-certs-init
  also gained OPENNVR_HOST_IP support for parity (direct RTSPS via
  VLC/ffmpeg at `rtsps://<host-ip>:8322` now sees a matching
  cert). On first boot the cert SAN includes the LAN IP
  automatically; the browser warning shrinks to just the
  self-signed-CA one-click bypass.
  
  Also added a new `./start.sh refresh-certs` subcommand for the
  "my LAN IP changed" case (DHCP renewal, moved the box, switched
  networks): stops nginx + mediamtx, deletes `./nginx-certs/` and
  `./mediamtx-certs/`, re-runs `configure_nginx_bind_host` to
  re-detect the current IP, brings the stack back up so the init
  containers regenerate certs with the new SAN. Confirmation
  prompt on TTY; non-interactive (CI / scripted) skips the
  prompt. 11 new tests under
  `tests/host-hardening/test_cert_san.sh` cover every contract —
  both init scripts read OPENNVR_HOST_IP, both add it to the SAN
  at runtime (verified by stubbing openssl and inspecting the
  args), start.sh exports OPENNVR_HOST_IP in every NIC path with
  the operator-value-wins guard, and the refresh-certs subcommand
  is wired into the usage help.

- **Live streams and recording playback now work from any LAN
  device, end-to-end through nginx (ISSUE-6 v8).** The UI loaded
  fine on LAN after v0.1.0's nginx work, but the `<video>` element
  would refuse to play because the token endpoint emitted
  `http://127.0.0.1:8889/...` for WebRTC and `http://127.0.0.1:8888/...`
  for HLS — both unreachable from a phone or laptop, and blocked
  by browser mixed-content policy anyway (HTTPS UI → HTTP fetch).
  Six coordinated changes:
  
  (1) `nginx/opennvr.conf` adds three new proxy locations — `/webrtc/`
  → mediamtx:8889 for WHEP signalling, `/hls/` → mediamtx:8888 for
  live HLS, `/playback/` → mediamtx:9996 for recording playback.
  Each carries `X-Forwarded-Proto https` so MediaMTX knows the
  original request was TLS.
  
  (2) `docker-compose.tier0.yml` changes the three
  `MEDIAMTX_EXTERNAL_*` env vars on opennvr-core to
  `${MEDIAMTX_PUBLIC_URL:-https://localhost}/webrtc`,
  `/hls`, and `/playback` respectively. The token endpoint
  (`/api/v1/streams/{id}/info`) now emits same-origin HTTPS URLs
  the browser can actually fetch.
  
  (3) `start.sh` exports `MEDIAMTX_PUBLIC_URL` and
  `MEDIAMTX_WEBRTC_HOSTS` based on the operator's declared NIC
  topology — uplink IP for dual-NIC, detected LAN IP for
  single-LAN. These propagate to opennvr-core and mediamtx via
  compose interpolation.
  
  (4) `docker-compose.tier0.yml` publishes mediamtx's WebRTC ICE
  port `8189` (UDP and TCP) on `${NGINX_BIND_HOST:-0.0.0.0}`, so
  the DTLS-SRTP media path is reachable on the same NIC the UI is
  bound to. Dual-NIC operators still get camera-LAN isolation:
  the camera VLAN cannot reach the WebRTC media port either.
  
  (5) MediaMTX's `webrtcAdditionalHosts` is wired via the
  `MTX_WEBRTCADDITIONALHOSTS` env var so the SDP answer advertises
  the right ICE candidate for LAN browsers to discover the UDP
  media path.
  
  (6) **Real bug fix:** `server/routers/recordings.py:get_playback_url`
  was returning `settings.mediamtx_playback_url` (the Docker-bridge
  internal URL `http://mediamtx:9996/...`) directly to the
  browser, which broke recording playback on LAN clients exactly
  the same way the live-stream URLs were broken. Now uses the
  same `mediamtx_external_playback_url → mediamtx_playback_url →
  hardcoded default` fallback chain that `streams.py` uses.
  
  Security model unchanged: the nginx → mediamtx hop is over the
  Docker bridge (V-015 trust zone, RFC1918), same profile as
  nginx → opennvr-core. WebRTC media is DTLS-SRTP-encrypted
  end-to-end and only usable with a JWT-authenticated SDP session.
  The 8189 UDP/TCP port published on the LAN-facing NIC is the
  smallest exposure increment — anyone who could already POST
  through nginx's WHEP signalling can already reach this port; no
  new attack surface in dual-NIC mode either, because the publish
  is on `NGINX_BIND_HOST` (uplink only). 13 new tests under
  `tests/host-hardening/test_media_proxy.sh` cover every contract
  (proxy locations exist, point at the right backend ports, carry
  TLS forwarded-proto, env vars wire correctly through to compose,
  UDP/TCP both published, recordings.py uses external chain, no
  regression on opennvr-core's loopback-only binding).

- **Setup token banner now actually reaches docker logs
  (ISSUE-29 — operator-discovered root cause).** After all the
  previous ISSUE-5 / 26 / 27 work, an operator on a fresh deploy
  still saw `start.sh` print "First-time setup is already complete"
  with no token in the terminal. The diagnosis was theirs:
  supervisord redirects the backend's stdout to a log FILE
  (`/app/logs/opennvr-backend.log`, configured via
  `[program:opennvr-backend] stdout_logfile=` in supervisord.conf).
  When `maybe_arm()` calls `print(banner)`, the banner goes into
  that file — it never reaches container PID 1's stdout, which is
  what `docker compose logs opennvr-core` reads. start.sh's grep
  finds nothing and reports the misleading "already complete"
  message even when the token was minted correctly.
  
  Every prior fix in this thread was correct but addressed
  different links in the chain (ISSUE-5 widened the wait window;
  ISSUE-26 removed the shipped default password; ISSUE-27 added
  a runtime reject list). The actual delivery layer was the
  silent breakage.
  
  Fix in `docker-entrypoint.sh`: spawn a background `tail -F` on
  the backend log file at container start. The tail pipes through
  `grep --line-buffered -A 6 "first-time setup token"` and writes
  the matched 7-line block to the container's stdout. The `-A 6`
  range matches `start.sh`'s `grep -A 6 ... | tail -7` contract
  exactly, so what shows up in docker logs is precisely the block
  start.sh expects to read and forward to the operator's terminal.
  The forwarder runs as a backgrounded subshell so supervisord
  startup isn't blocked, and is best-effort — if it crashes, the
  container still works; the operator just falls back to retrieving
  the banner manually from the log file.
  
  Two regression tests added in
  `tests/host-hardening/test_setup_token_banner.sh`:
  
  * Test 9: `docker-entrypoint.sh` must include the
    `tail -F ... | grep -A 6 "first-time setup token"` forwarder
    pattern, running as a backgrounded subshell.
  * Test 10: the entrypoint's `grep -A` range must equal
    `start.sh`'s `grep -A` range. If one side ever changes
    without the other, the test fails so the next reviewer sees
    the drift before it ships.
  
  Net: 123 host-hardening tests across 12 suites, all green.
  Setup token banner now flows reliably from `maybe_arm()` →
  backend log file → `tail -F` forwarder → container stdout →
  `docker compose logs` → start.sh's grep → operator's terminal.
  Every link in the chain is now covered by a structural
  regression test.

- **V-022 sovereignty validator accepts Docker bridge URLs
  (ISSUE-28).** Operator on a tier0 deploy hit:
  
  ```
  RuntimeError: V-022: AI_SOVEREIGNTY=local_only requires every
  adapter URL to be loopback. The following adapters violate
  that policy:
    - default='http://yolov8-adapter:9002' (host=yolov8-adapter)
  ```
  
  kai-c refused to start. Root cause: the validator was written
  in the host-networking era when all adapter URLs were
  `127.0.0.1:<port>`. Tier 0 ships with bridge networking + Docker
  service-DNS URLs (`http://yolov8-adapter:9002`), and the
  loopback-only check rejected them. But Docker bridge networks
  are confined to a single physical host — packets between
  containers stay inside the kernel networking stack and never
  reach the NIC. Bridge URLs are **equally "on this machine"**
  for sovereignty purposes; the validator was just narrowed too
  aggressively.
  
  Fix in `kai-c/main.py`:
  
  * `_host_is_loopback` → renamed to `_host_is_on_this_machine`
    with the old name preserved as a back-compat alias.
  * The check now accepts: loopback IPs + hostnames AND any
    address that resolves into `OPENNVR_DOCKER_SUBNET` (default
    `172.28.0.0/16`, operator-overridable). Continues to reject:
    non-bridge RFC1918 (peer hosts on the LAN), public IPs,
    `0.0.0.0` wildcard.
  * Error message updated to name the bridge subnet explicitly
    so operators who DO hit a legitimate violation (e.g. an
    `ADAPTER_URL` pointing at a peer VM) know what URLs are
    accepted.
  
  Acceptance matrix:
  
  | URL | Old | New | Why |
  |---|---|---|---|
  | `http://localhost:9100` | ✓ | ✓ | loopback |
  | `http://127.0.0.1:9100` | ✓ | ✓ | loopback IPv4 |
  | `http://[::1]:9100` | ✓ | ✓ | loopback IPv6 |
  | `http://yolov8-adapter:9002` | ✗ | ✓ | Docker bridge (NEW — tier0) |
  | `http://172.28.0.7:9002` | ✗ | ✓ | direct bridge IP (NEW) |
  | `http://192.168.1.50:9100` | ✗ | ✗ | peer host on LAN |
  | `http://api.openai.com` | ✗ | ✗ | public |
  
  New regression test
  `tests/host-hardening/test_v022_sovereignty_docker_bridge.sh`
  (4 tests) locks the new contract — the renamed function
  exists, its logic handles the 7-case acceptance matrix above,
  the error message references the bridge subnet, and tier0.yml
  ships an `ADAPTER_URL` value that passes the validator.
  
  V-022's stronger claim is unchanged: AI inference still must
  not leave this physical box. The fix just acknowledges that
  Docker bridge networking is "this box."

- **`init_db.py` refuses known-bad DEFAULT_ADMIN_PASSWORD at
  runtime (ISSUE-27 — defense in depth for ISSUE-26).** The
  ISSUE-26 fix blanked `.env.example`'s hardcoded password line,
  but operators with existing `.env` files (created before the
  fix, copied from a tutorial, or from an AI-generated template)
  still arrive at boot with `DEFAULT_ADMIN_PASSWORD=SecurePass123!`.
  init_db.py would honor it as a "provisioned bootstrap" — same
  V-001 violation, just at a different layer.
  
  Defense-in-depth: init_db.py now has a `KNOWN_BAD_PASSWORDS`
  reject list. If `settings.default_admin_password` matches one
  of these (case-insensitive), init_db.py:
  
  1. Prints a loud framed warning to stderr explaining the
     refusal and pointing the operator at the fix (blank the
     value in `.env`).
  2. Sets `initial_password = ""` and falls through to the
     existing setup-token flow.
  3. The admin is seeded with `password_set=False` and the
     setup-token banner prints normally.
  
  The reject list ships with the historical .env.example default
  plus the common weak-password checklist (admin, password,
  changeme, letmein, opennvr, default, 12345, 123456, qwerty).
  Extending the list is a one-line edit.
  
  Test 4 in
  `tests/host-hardening/test_env_example_no_default_creds.sh`
  AST-parses init_db.py, locates the `KNOWN_BAD_PASSWORDS`
  frozenset, and asserts it contains at minimum `securepass123!`,
  `admin`, `password`, `changeme`. So a future PR can't
  accidentally remove these entries without the test failing.
  
  Operator recovery on existing deploys (independent of the
  source fix):
  
  ```bash
  # Blank the value in YOUR .env, not just the template
  sed -i 's/^DEFAULT_ADMIN_PASSWORD=.*/DEFAULT_ADMIN_PASSWORD=/' .env
  
  # Wipe the DB volume (admin row currently has password_set=True)
  ./start.sh down
  docker volume rm $(docker volume ls -q | grep opennvr_db_data)
  
  # Restart — token banner will print
  ./start.sh up
  ```
  
  After this commit lands, even operators who don't blank their
  `.env` will get the warning + setup-token flow at next boot.

- **`.env.example` no longer ships a hardcoded admin password
  (ISSUE-26 — V-001 violation).** The `.env.example` template
  shipped with `DEFAULT_ADMIN_PASSWORD=SecurePass123!` as a literal
  value. Every operator who ran `cp .env.example .env` (or whose
  install wizard inherited template defaults) silently ended up
  with that exact known credential as their admin password.
  `init_db.py`'s "provisioned bootstrap" code path then seeded the
  admin user with `password_set=True` and that password, bypassing
  the one-time setup-token flow entirely.
  
  Concrete impact path:
  
  1. Operator does `cp .env.example .env` (or the install wizard
     does it equivalent under the hood).
  2. `.env` now contains `DEFAULT_ADMIN_PASSWORD=SecurePass123!`.
  3. opennvr-core boots, `init_db.py` reads
     `settings.default_admin_password`, sees it's truthy, seeds
     `admin` with `password_set=True` and that exact password.
  4. `maybe_arm()` correctly skips minting a token (admin is
     already activated).
  5. `start.sh up`'s banner-grep finds no token in the logs and
     prints *"First-time setup is already complete"* — the
     operator has no idea what credential they got.
  6. The operator hits the UI and either gets the setup screen
     (cached frontend from before init_db ran) or the login
     screen, and is stuck because they were never told the
     password is the literal `.env.example` default.
  
  This is the V-001 / ETSI EN 303 645 "unique credential" anti-
  pattern OpenNVR's threat model positions itself against.
  Shipping it in the source template is the worst possible form
  of it.
  
  Fix:
  
  * `.env.example` now ships `DEFAULT_ADMIN_PASSWORD=` (empty).
    The accompanying comment explains the two paths clearly:
    *empty → secure-by-default setup-token flow* (the recommended
    path); *set to a value → provisioned bootstrap from a secrets
    manager* (the unattended-deploy path).
  * New regression test
    `tests/host-hardening/test_env_example_no_default_creds.sh`
    (3 tests) locks the class of bug:
    
    1. `.env.example`'s `DEFAULT_ADMIN_PASSWORD` line must be
       blank — anything after the `=` triggers a failure.
    2. No `docker-compose*.yml` may pin
       `DEFAULT_ADMIN_PASSWORD` to a literal value (catches the
       bug re-introduced at the compose layer).
    3. `scripts/install.sh` may not write a literal
       `DEFAULT_ADMIN_PASSWORD` value into the `.env` it
       generates (catches the bug re-introduced at the
       installer layer).
  
  Operators on existing deploys: if you find yourself stuck on
  the setup screen with `password_set=True` for admin in your DB,
  your password is whatever `.env`'s `DEFAULT_ADMIN_PASSWORD`
  was set to during install — most likely `SecurePass123!` from
  the old template. Log in with that, then immediately change
  it in the UI (Settings → Account → Change Password).
  
  Net: 116 host-hardening tests across 12 suites, all green
  (after `git add` of the two new test files).

- **kai-c no longer crashes on import (ISSUE-24).** Operator
  reported the kai-c middleware crash-looping inside the
  opennvr-core container with:
  
  ```
  File "/app/kai-c/kai_c/registry.py", line 46, in <module>
      import httpx
  ModuleNotFoundError: No module named 'httpx'
  ```
  
  Root cause: `kai-c/pyproject.toml` declared httpx in
  `[dependency-groups].dev` with a stale comment claiming
  *"Runtime KAI-C uses `requests` (sync) + `websockets` (async) —
  no httpx in the live path"*. That comment was aspirational,
  not accurate. Production code in `kai_c/registry.py` imports
  httpx at module top-level (line 46) AND constructs
  `httpx.AsyncClient(trust_env=False)` at runtime (line 198)
  for adapter capabilities probing + health checks (lines 143,
  150). The Dockerfile correctly runs `uv sync --no-dev` which
  skipped the misplaced dep, leading to the production crash.
  
  Fix:
  
  * Move `httpx>=0.27,<1.0` from `[dependency-groups].dev` to
    `[project].dependencies` in `kai-c/pyproject.toml`. Replace
    the misleading comment with a correct one tied to ISSUE-24.
  * New regression test
    `tests/host-hardening/test_kai_c_runtime_deps.sh` that walks
    every `.py` file under `kai-c/kai_c/` (production code, not
    tests), parses the AST, and asserts every top-level `import X`
    and `from X import Y` has a corresponding entry in
    `[project].dependencies`. Stdlib modules and known
    bundled-via transitive deps (e.g. starlette via fastapi) are
    whitelisted. The line-scanner parser handles the edge case
    where a comment inside the dependencies list contains a
    literal `]` character (e.g. our own `[dependency-groups]`
    reference) — a naive non-greedy regex would stop there and
    silently drop later entries.
  * Plus a positive contract test that pins httpx specifically
    so a future "remove the httpx import line" PR can't satisfy
    test 1 vacuously while leaving the runtime paths broken.
  
  Operator recovery (immediate, while waiting for the GHA
  rebuild of `:latest`):
  
  ```bash
  # Install httpx into the running opennvr-core's kai-c venv
  docker compose exec opennvr-core /app/kai-c-venv/bin/pip install httpx
  docker compose restart opennvr-core
  ```
  
  After this commit lands + the GHA publish-images workflow
  rebuilds `ghcr.io/open-nvr/core:latest`, `docker compose pull
  opennvr-core` picks up the proper fix.
  
  Total: 113 host-hardening tests across 11 suites, all green.

- **nginx no longer crash-loops on "host not found in upstream
  mediamtx" (ISSUE-21).** Operator switching from
  `docker-compose.linux.yml` (host mode) to
  `docker-compose.tier0.yml` (bridge mode) reported nginx
  endlessly restarting with:
  
  ```
  [emerg] host not found in upstream "mediamtx" in
  /etc/nginx/conf.d/default.conf:89
  ```
  
  Root cause: nginx's `opennvr.conf` uses
  `proxy_pass https://mediamtx:8889/` (and `:8888`, `:9996`) —
  literal hostnames that nginx resolves at CONFIG LOAD time, not
  at request time. The tier0 compose listed nginx's
  `depends_on:` as `nginx-certs-init` + `opennvr-core` but not
  mediamtx itself. opennvr-core's healthcheck happens to wait
  on mediamtx (via its own `depends_on`), so on a clean boot
  the chain wins the race by accident. On recovery boots —
  post-compose-file switch with stale Docker networks confusing
  bridge DNS — nginx loses the race and every restart attempt
  hits the same config-parse error.
  
  Fix: add `mediamtx: service_healthy` to nginx's `depends_on`
  in `docker-compose.tier0.yml`. New regression test #18 in
  `tests/host-hardening/test_media_proxy.sh` parses the compose
  and asserts the dependency + condition shape, so a future
  refactor can't accidentally remove it.
  
  Operator recovery (one-time, for boxes already wedged in the
  crash-loop state):
  
  ```bash
  ./start.sh down
  docker compose -f docker-compose.tier0.yml down --remove-orphans
  docker network prune -f
  docker container prune -f
  ./start.sh up
  ```
  
  Plus the new `depends_on` makes future starts deterministic so
  the recovery dance won't be needed again.

- **CI pytest test_m1b_mediamtx_hardening.py fixed for the
  ISSUE-17 include shim (ISSUE-20).** The pytest
  `test_compose_has_mediamtx_certs_init_service` walked
  `docker-compose.yml` directly and asserted
  `mediamtx-certs-init` was in the `services:` block. After
  ISSUE-17 made `docker-compose.yml` a thin `include:` shim
  pointing at `docker-compose.tier0.yml`, the pytest saw an
  empty services dict and CI failed:
  
  ```
  AssertionError: docker-compose.yml is missing the
  mediamtx-certs-init service
  assert 'mediamtx-certs-init' in {}
  ```
  
  Same class of bug as the shell tests fixed in ISSUE-17 — a
  pytest that hard-referenced the canonical filename without
  following the include indirection. Fix is symmetric:
  
  * `test_compose_has_mediamtx_certs_init_service` now walks
    `docker-compose.tier0.yml` (the implementation file where
    the services actually live). Test intent is preserved —
    the canonical compose lifecycle must include cert-init
    before mediamtx — it just follows the post-ISSUE-17 file
    layout.
  * **New pytest** `test_canonical_docker_compose_yml_is_include_shim`
    locks the include shape: `docker-compose.yml` must contain
    an `include` directive that references
    `docker-compose.tier0.yml` AND must NOT have its own
    `services:` block. A stray services block would shadow
    the include and silently give bare-invocation operators a
    different stack from the `-f tier0.yml` operators.
  
  This mirrors the contract test in
  `tests/host-hardening/test_build_resilience.sh` so both the
  pytest layer and the shell-test layer enforce the same
  property structurally.

- **Host-hardening tests run on macOS (ISSUE-19).** First Mac
  contributor ran the test suite, hit two compatibility bugs the
  Linux-only CI never caught:
  
  * **`test_media_proxy.sh` used `declare -A`** for an associative
    array — bash 4+ syntax that macOS's bundled `/bin/bash` 3.2
    doesn't understand. Apple stopped updating bash after the
    GPLv3 switch in 2007, so every Mac without Homebrew bash
    failed with `webrtc: unbound variable`. Rewritten as a
    `port_for()` case statement that's bash 3.2 compatible.
  
  * **Five tests crashed with `ModuleNotFoundError: yaml`** when
    PyYAML wasn't installed on the system python3 — Apple's
    bundled Python doesn't ship it, and most Mac contributors
    don't think to install it because nothing tells them.
  
  Fix: new shared library `tests/host-hardening/_lib.sh` with
  two helpers, sourced by every test that needs them:
  
  * `require_python_yaml` — bails early with the exact install
    command (covers `pip3`, Homebrew Python, system Python,
    Debian/Ubuntu `apt`). Operators see a clear actionable
    message instead of an opaque Python traceback.
  * `require_bash_4` — same shape, for tests that genuinely
    need bash 4+ features. Currently unused — every test should
    be 3.2 compatible — but available if a future test has no
    way around it.
  
  Wired into all five yaml-using tests:
  test_build_resilience.sh, test_cert_san.sh,
  test_compose_file_selection.sh, test_docker_subnets.sh,
  test_media_proxy.sh. The other four suites need neither
  helper. Net: 110 tests across 10 suites, all green on Linux
  and macOS (with PyYAML installed).
  
  Also extended `test_script_permissions.sh`'s expected-suites
  list to include the new `_lib.sh` shared helper plus the
  three new test files this session added — so the ISSUE-9
  tracking-regression check catches any of them being
  un-staged before commit.

- **README quickstart tightened for first-time developers
  (ISSUE-18).** The previous quickstart had a dense 4-bullet
  paragraph explaining what `./start.sh up` does, the
  "Skip the wizard" section still referenced the obsolete
  `docker compose -f docker-compose.tier0.yml up -d` pattern,
  and the camera-agent section had verbose dual-`-f` commands
  that were hard to scan. The new structure (still ~one screen
  of content):
  
  * Three commands, headline-form.
  * **"What you'll see when it boots"** code block — visual
    mock-up of the printed NIC topology, URL, and token banner
    so operators know what to expect before they run it.
  * **Three numbered next steps** — open URL, accept cert, paste
    token. One line each.
  * **Common follow-ups table** — lost token, IP changed, stop,
    logs, status, upgrade. Six rows, one command per row.
  * **Advanced setup** subsection — bare `docker compose up -d`
    now mentioned (ISSUE-17 made it work) with the trade-offs
    listed.
  * **Talk to your cameras** rewritten with a "what you can ask"
    table showing the four reference questions and which adapter
    each one calls — concrete + scannable. Commands shortened to
    use `docker-compose.yml` instead of `docker-compose.tier0.yml`
    now that the include shim makes them equivalent.
  
  No content removed from the project positioning sections ("Why
  this exists", "What makes it different") — those carry the
  project's voice and aren't part of the friction the user was
  flagging.

- **`docker-compose.yml` is now the canonical entry point —
  bare `docker compose up -d` works (ISSUE-17).** Five compose
  files is confusing for new developers and for operators who
  expect the standard Docker convention (`docker compose up -d`
  in the repo root just works). Cleanup pass:
  
  * **`docker-compose.yml` is now a thin `include:` shim**
    pointing at `docker-compose.tier0.yml`. Operators get the
    canonical hardened stack with bare `docker compose up -d` —
    no `-f` flag needed. Editing tier0.yml automatically updates
    both forms, so there is no copy of service definitions to
    fall out of sync. Requires Docker Compose v2.20+ (Aug 2023+).
  * **`docker-compose.tier0.yml` remains as the implementation
    file** — all reviews and PR diffs land here where reviewers
    expect them. Existing scripts with
    `docker compose -f docker-compose.tier0.yml up -d` keep
    working unchanged because the file is still present.
  * **`docker-compose.linux.yml` got a prominent deprecation
    banner** at the top explaining its limited scope (host
    networking for ONVIF multicast camera discovery only — strict
    subset of tier0 otherwise) and the opt-in path
    (`OPENNVR_COMPOSE_FILE=docker-compose.linux.yml ./start.sh up`).
    Slated for removal in v0.2 once a host-mode profile/overlay
    lands on tier0.
  * **`docker-compose.tier0.offline.yml` is being prepared for
    removal** — was a no-op stub since ISSUE-7 v3. The land
    sequence below includes `git rm` for it.
  
  The old `docker-compose.yml` had a different network
  architecture (`sentinel_internal` + `public_uplink` networks
  with separate `OPENNVR_PUBLIC_SUBNET` override) that predated
  the tier0 simplification to a single `opennvr_internal`
  network. After consolidation, operators running bare
  `docker compose up -d` get the same architecture as tier0 —
  no surprise drift.
  
  Test surface adjusted to match:
  
  * `test_build_resilience.sh` has a new contract test
    (now 25 tests total) that asserts `docker-compose.yml` is
    a thin include shim with no `services:` block — a stray
    services block would shadow the include and create silent
    drift from tier0.yml.
  * `test_docker_subnets.sh` was rewritten (8 → 6 tests) to
    reflect the single-network architecture: the old
    `sentinel_internal`/`public_uplink` two-network tests are
    gone because that architecture is gone.
  * The compose-file scan lists in `test_build_resilience.sh`
    no longer include `docker-compose.yml` (since it's an
    include shim — same content gets tested via tier0.yml).
  
  Net: 110 tests across 10 suites, all green.

- **Compose file reference added to `docs/DOCKER_SETUP.md`
  (ISSUE-16).** The repo ships five compose files with subtly
  different purposes (`tier0.yml`, `linux.yml`, `docker-compose.yml`,
  `camera-agent.yml`, `tier0.offline.yml`) and there was no
  central reference explaining which to use when. Operators
  who looked for guidance found `DOCKER_SETUP.md`'s "Network
  Strategy" section telling them to manually edit
  `docker-compose.yml` to toggle bridge/host mode — advice that
  predates the `tier0.yml` + `./start.sh` productized path by
  several iterations.
  
  Added an authoritative "Compose file reference" section at
  the top of `DOCKER_SETUP.md` covering: file-by-file purpose
  table, persona-to-file mapping, full service-comparison matrix
  (the one that surfaced the "linux.yml is a strict subset"
  finding during the ISSUE-12/13 review), historical context
  on why there are five files, the planned post-v0.1 consolidation
  path, and how to override the auto-pick via
  `OPENNVR_COMPOSE_FILE`. README's quickstart now cross-links
  to it.
  
  The older "Network Strategy" section below is now visibly
  stale; flagging in the cross-link but leaving the prose
  in place until a fuller DOCKER_SETUP.md refresh in v0.1.1.

- **`./start.sh up` on Linux now picks `docker-compose.tier0.yml`
  by default (ISSUE-12 + ISSUE-13).** The historical default
  was `docker-compose.linux.yml`, a strict functional subset of
  tier0.yml: no `nginx` / `nginx-certs-init` (so no TLS edge),
  no `yolov8-weights-init` / `yolov8-adapter` (so no detection
  out of the box), no `nats` (so the audit/events bus was
  silent). Surface of broken promises:
  
  * **start.sh's `print_access_urls` always printed
    `Web UI: https://<lan-ip>/`** — but linux.yml had no listener
    on :443. Operators following the printed URL hit "connection
    refused". This was the user-visible bug that surfaced the
    issue.
  * **The README quickstart promised "YOLOv8 detection running
    on your camera feed"** — linux.yml shipped detection only
    behind the opt-in `--profile ai`, which the README never
    mentions.
  * **Downstream services subscribing to `opennvr.inference.*`
    / `opennvr.alerts.*` NATS subjects** got nothing because the
    nats broker wasn't present.
  
  Root cause: linux.yml predates the v0.1 hardening + Tier 0
  productization work. It was originally a "host networking
  variant for ONVIF multicast camera discovery", but tier0.yml
  has since become the canonical full-featured path. Defaulting
  to linux.yml meant operators on Linux silently got a degraded
  experience versus the documented one.
  
  Fix in `start.sh`:
  
  ```bash
  case "$OS" in
    Linux*)
  -    COMPOSE_FILE="docker-compose.linux.yml"
  -    OS_LABEL="Linux (host network mode)"
  +    COMPOSE_FILE="docker-compose.tier0.yml"
  +    OS_LABEL="Linux (Tier 0 — bridge networking + TLS edge)"
  ```
  
  Plus a new `OPENNVR_COMPOSE_FILE` env-var override so operators
  who specifically need host networking (single-LAN topology with
  ONVIF multicast discovery — niche) can opt back into linux.yml
  with `OPENNVR_COMPOSE_FILE=docker-compose.linux.yml ./start.sh up`.
  
  Trade-off: tier0.yml uses bridge networking (Docker subnet
  pinned to 172.28.0.0/16 — ISSUE-6 v7). ONVIF WS-Discovery
  (multicast 239.255.255.250:3702) doesn't cross Docker bridges
  without extra config — operators relying on multicast must
  add cameras by IP manually or use the OPENNVR_COMPOSE_FILE
  escape hatch. In a dual-NIC camera-LAN topology (the
  recommended hardened layout per `docs/SECURITY_ARCHITECTURE.md`),
  multicast discovery isn't the path anyway — the camera-LAN NIC
  is firewalled off from the operator UI by intent.
  
  New regression test
  `tests/host-hardening/test_compose_file_selection.sh` (6
  tests) locks the new default and catches the class of bug
  where start.sh's printed scheme drifts from what the
  selected compose actually serves:
  
  (1) start.sh's Linux case-arm points at tier0.yml;
  (2) the `OPENNVR_COMPOSE_FILE` override hook exists;
  (3) the default Linux compose ships nginx + nginx-certs-init;
  (4) it ships yolov8-weights-init + yolov8-adapter and they
      aren't profile-gated (operators don't discover --profile
      flags from the quickstart);
  (5) it ships nats;
  (6) start.sh's `https://` URL matches a real :443 listener
      in the compose — drift one and the test fails.

- **`./start.sh up` on Linux no longer hits `deb.debian.org`
  during `opennvr-core` build (ISSUE-11).** When start.sh
  detects a Linux host it picks `docker-compose.linux.yml`
  (host networking — needed for ONVIF camera discovery via
  multicast). That file declared `opennvr-core` with a `build:`
  block but no `image:` directive, forcing Compose to build
  the root `Dockerfile` locally. That Dockerfile does
  `RUN apt-get install` at both the python-builder stage
  (build-essential, libpq-dev, libgl1, libglib2.0-0) and the
  runtime stage (supervisor, gosu, libpq5, libgl1, libglib2.0-0,
  libgomp1, libsm6, libxext6, libxrender1) — same
  `deb.debian.org` block several operator ISPs filter. Reported
  from IN on first `./start.sh up` after the ISSUE-10 doc fix
  pointed operators at start.sh as the canonical entry.
  
  This was the same bug class as ISSUE-7, but at a layer the
  ISSUE-7 v6 regression test couldn't see: the test walked
  `dockerfile_inline:` blocks in compose files, not external
  Dockerfiles referenced via `build: dockerfile: <path>`. The
  root `Dockerfile` and `kai-c/Dockerfile` and every
  `examples/*/Dockerfile` were entirely unaudited.
  
  Fix in both `docker-compose.linux.yml` and `docker-compose.yml`
  uses the same pull-or-build pattern as `tier0.yml`'s
  opennvr-core and ISSUE-7 v3's yolov8-weights-init:
  
  ```yaml
  opennvr-core:
    image: ghcr.io/open-nvr/core:${CORE_TAG:-latest}
    pull_policy: missing
    build:
      context: .
      dockerfile: Dockerfile
  ```
  
  Compose tries to pull `ghcr.io/open-nvr/core:latest` first
  (published by `.github/workflows/publish-images.yml`). If the
  pull succeeds the local Dockerfile build is skipped entirely
  and no apt-get runs. If the pull fails (fresh repo before
  first publish, registry blocked) Compose falls back to
  building locally so unfiltered-network operators still get a
  working build. `CORE_TAG` defaults to `latest` and is
  operator-overridable to pin a specific release.
  
  Regression test surface in `test_build_resilience.sh` grew
  from 22 to 24 tests. Two new ones:
  
  (1) Walks every external Dockerfile (not just inline) and
      asserts that any service whose Dockerfile does `RUN
      apt-get install` / `RUN apk add` / `RUN pip install` ALSO
      declares `image:` + `pull_policy: missing` so operators
      on filtered networks have a fallback. Profile-gated
      services (`profiles: [ai]`, `profiles: [camera-agent]`)
      are exempted because they're explicitly opt-in — the
      operator who runs `--profile ai` accepts the build-side
      burden. Tracked as follow-ups for when those images get
      published.
  
  (2) Positive contract on opennvr-core specifically: every
      compose where opennvr-core has a `build:` block must
      also have `image:` set to `ghcr.io/open-nvr/core:*` AND
      `pull_policy: missing`. Locks the fix shape so a future
      "let's just build locally" refactor regresses immediately.
  
  Known follow-ups: ai-adapter and camera-agent services still
  require local build because their pre-built images aren't
  published yet. Both are profile-gated so they don't block the
  default Tier 0 install path, but `--profile ai` and
  `--profile camera-agent` operators on filtered networks will
  still hit the same trap. Tracked as ISSUE-11 follow-ups.

- **README quickstart now uses `./start.sh up` as the canonical
  entry point (ISSUE-10).** The previous quickstart instructed
  operators to run `cp .env.example .env`, then
  `./scripts/generate-secrets.sh --write`, then
  `docker compose -f docker-compose.tier0.yml up -d` — and then
  said "`./start.sh up` prints the URLs you should visit."
  
  That sequence is doubly broken. (1) It does manually what
  `./start.sh up`'s interactive installer (`scripts/install.sh`)
  does automatically — but worse, because the installer also
  prompts for deploy mode, recordings path, admin user, and
  validates the resulting config. (2) After running compose
  directly, the operator never sees the first-time setup token
  banner (no health-wait, no log grep), the LAN access URL
  (start.sh has the NIC IP, compose doesn't), or the security
  posture banner (the every-boot flag-if-degraded check). The
  fresh-deploy operator either grep'd the logs by hand for the
  token (if they read past the "start.sh prints URLs" line) or
  hit the UI on localhost only and missed the LAN-reachability
  story entirely.
  
  Quickstart is now three lines:
  
  ```
  git clone https://github.com/open-nvr/open-nvr.git
  cd open-nvr
  ./start.sh up
  ```
  
  First run launches the interactive installer, second run
  starts containers + prints LAN URL + token + posture. The old
  manual flow is preserved under a new "Skip the wizard" section
  for power users (CI, configuration management, pinning specific
  secret values) — but it still ends in `./start.sh up`, never
  bare compose. The README now explicitly warns against using
  bare compose at the end of the manual flow, with the grep
  fallback documented for operators who absolutely need it.
  
  The camera-agent section ("Talk to your cameras") legitimately
  uses bare compose because start.sh doesn't support the
  camera-agent profile yet — that's an unaddressed gap, not a
  doc bug. Tracked separately.

- **Setup-token banner pipeline locked with a regression harness
  (ISSUE-5 follow-up).** The ISSUE-5 fix made `start.sh` wait for
  opennvr-core's Docker healthcheck before grepping the token
  banner out of container logs. The pipeline has four silent-
  failure traps — each one would leave a fresh-deploy operator
  staring at a misleading "first-time setup is already complete"
  message without any obvious code break:
  
  * the literal string `"first-time setup token"` must match
    between `server/main.py` (banner emitter) and `start.sh`
    (banner grep);
  * the banner must be exactly 7 lines (match + `-A 6`) so
    `tail -7` keeps a clean unit;
  * `tail -7` must be present to handle crash-loops — each
    restart of opennvr-core mints a fresh banner with a new
    in-memory token, and only the LAST one is live;
  * the health-wait loop must be present (not just a wall-clock
    timeout) so slow boots like the Pi 5 first-export pass.
  
  The new harness `tests/host-hardening/test_setup_token_banner.sh`
  exercises the actual grep pipeline against synthetic log
  inputs and AST-walks `first_time_setup_service.py` for the
  idempotency guard. 8 tests:
  
  (1) single-banner happy path extracts the token cleanly,
  (2) crash-loop with three banners returns only the latest token,
  (3) absent-banner returns exactly empty (signals "already activated"),
  (4) banner is exactly 7 lines after the pipeline,
  (5) main.py contains the literal `"first-time setup token"`,
  (6) start.sh polls `.State.Health.Status` and breaks on `healthy`,
  (7) `OPENNVR_SETUP_TOKEN_MAX_WAIT_S` override hook exists (so a
       future docker-in-docker integration test can short-circuit
       the 20-min production timeout),
  (8) `maybe_arm()` has the `if _state is not None: return None`
       idempotency guard (AST match — survives cosmetic reformatting
       but catches deletion).
  
  Tests run by feeding the exact same `grep -A 6 "first-time setup
  token" | tail -7` pipeline that start.sh runs, so any drift in
  either side fails the contract. No docker needed — pure synthetic
  inputs, runs in milliseconds, CI-friendly.

- **AST contract test for the URL fallback chain caught three
  more recordings.py bugs (ISSUE-4 v2).** While writing the
  follow-up AST regression test for ISSUE-6 v8's `get_playback_url`
  fix, the test found three more functions in
  `server/routers/recordings.py` returning the Docker-bridge
  internal MediaMTX URL (`http://mediamtx:9996`) to the browser
  instead of the external fallback chain:
  
  * **`get_playback_config`** (line 886) returned
    `"playback_url": settings.mediamtx_playback_url` — the
    frontend uses this as the base for constructing playback
    URLs. LAN browsers would get an unreachable
    `http://mediamtx:9996/...`.
  
  * **`get_today_segments`** (lines 959, 984) built per-segment
    `playback_url` strings and a `playback_base_url` field, both
    using the internal URL. The DVR-style timeline scrubber in
    live view almost certainly hit this — segment thumbnails
    would point at the unreachable URL.
  
  * **`list_recordings`** (line 563) returned the same
    `playback_base_url` field with the internal URL.
  
  * **`_group_segments_by_date`** (line 1065) built per-day
    aggregate `playback_url` strings using the internal URL —
    surfaced through any endpoint that calls this helper.
  
  All four shapes are the same bug as the `get_playback_url`
  ISSUE-6 v8 fix; they just survived because no one had thought
  to write a regression test that catches the bug class
  structurally. Each is fixed by extracting the same
  `external or internal or hardcoded-default` chain that
  `get_playback_url` already uses, then using that for any
  field returned to the browser. The five legitimate server-side
  uses (LIST calls to mediamtx's admin API over the Docker
  bridge, plus the health probe and the config-guard check) are
  marked with a per-line `# url-internal-ok: <rationale>` pragma
  so the test exempts them while keeping the intent reviewable
  in the diff.
  
  The new contract test lives at
  `tests/host-hardening/test_url_fallback_chain.sh` and runs three
  checks: (1) every `settings.mediamtx_<x>_url` reference in
  streams.py/recordings.py either appears in a `BoolOp(or)`
  fallback chain with its external counterpart or carries the
  pragma; (2) every `# url-internal-ok` pragma carries a
  colon-separated rationale (a bare pragma fails — keeps the
  next reviewer from approving an "ok-because-I-said-so"
  exemption); (3) every fallback chain includes a hardcoded
  http(s)/rtsp(s) default so the service can't 500 during
  startup if both settings are None. Walks both
  `server/routers/streams.py` (which was already correct — used
  as the positive reference shape) and
  `server/routers/recordings.py` (which had the four bugs).
  Implementation uses Python's `ast` module with parent tracking
  so it can identify "this Attribute reference is or isn't inside
  a fallback chain" precisely.
  
  Total host-hardening suite now: 96 tests across 8 suites, all
  green.

- **Host-hardening test suites are now actually in git
  (ISSUE-9).** Discovered while preparing the ISSUE-7 v6 commit:
  `.gitignore` line 34 was an un-anchored `host-hardening/` —
  intended to exclude the operator-local nft snapshot directory
  at repo root, but the un-anchored pattern matches any directory
  named `host-hardening` at any depth, including
  `./tests/host-hardening/`. Consequence: every test file under
  `tests/host-hardening/test_*.sh` (built up across ISSUE-6 → ISSUE-8
  to ~95 tests across 7 suites) was excluded from commits. The
  "X tests green" claims in those CHANGELOG entries pointed at
  files that lived only in local working trees — they never
  reviewed, never ran in CI, and a new contributor cloning the
  repo would not get them.
  
  How it slipped through `test_script_permissions.sh` (which was
  supposed to be the regression net for this class of bug): tests
  2 and 3 took globbed file lists as input
  (`git ls-files --stage 'tests/host-hardening/*.sh'`). When the
  glob matched zero tracked files (because they were all
  gitignored), the awk filter that catches mode mismatches produced
  empty output — and an empty output passed the "no violations"
  check vacuously. The test couldn't detect its own absence.
  
  Fix:
  
  (1) **`.gitignore` line 34 changed from `host-hardening/` to
      `/host-hardening/`** — leading-slash anchors the pattern to
      the repo root, so it matches only the operator-artifact dir
      `./host-hardening/` (created by
      `scripts/apply-camera-vlan-hardening.sh`), not `./tests/`'s
      subdirectory.
  
  (2) **New test 3 in `test_script_permissions.sh`** explicitly
      enumerates the seven host-hardening test suite files and
      asserts each one is (a) on disk, (b) not gitignored, (c)
      tracked in `git ls-files`. The enumeration is explicit (not
      globbed), so an empty list now fails loudly rather than
      passing vacuously. The error message tells the next operator
      exactly which file is missing and what command will fix it.
  
  (3) **`git add tests/host-hardening/`** is required as part of
      this commit to actually land the suites in source control
      for the first time. After that the regression test prevents
      this exact class of bug from recurring.
  
  Test count after the fix: `test_script_permissions.sh` grew from
  3 to 4 tests (the new tracking check). Net host-hardening suite
  total: ~95 tests across 7 suites, all green, all in git.

- **Cert-init + config-init containers no longer depend on
  `dl-cdn.alpinelinux.org` at runtime (ISSUE-7 v6).** Closes the
  "Known follow-up" called out under ISSUE-7 below. Operators on
  the same filtered networks (IN reports, same class as CN/IR)
  who got past the build step still hit:
  
      Container opennvr_nginx_certs_init  Error
      WARNING: fetching https://dl-cdn.alpinelinux.org/.../main: Permission denied
      ERROR: unable to select packages:
        openssl (no such package):
          required by: world[openssl]
  
  Root cause was the same as ISSUE-7's build-time bug, just at a
  different lifecycle stage: `mediamtx-certs-init` and
  `nginx-certs-init` ran `apk add --no-cache openssl` in their
  `command:` block at container *start*, and that apk fetch
  reaches the Alpine package mirror. `camera-agent-config-init`
  had the same shape (`apk add --no-cache gettext` for `envsubst`).
  Three containers, one failure mode, three deploys broken on
  filtered networks.
  
  Fix is to never run `apk add` in a `command:` block either —
  pre-bake the tool at the registry layer instead, the same
  principle that ISSUE-7 applied to image build:
  
  * Cert-init: base swapped from `alpine:3.20` to
    `alpine/openssl:3.3.2` (a 4–6 MB Alpine image that ships the
    `openssl` CLI). Pulled from Docker Hub at the same registry
    operators already reach for `alpine:*`. Multi-arch
    (amd64/arm64/armv7), tag-pinned, last published 2025-02-08.
    Image's default `ENTRYPOINT ["openssl"]` is cleared with
    `entrypoint: []` so our existing `command: [sh, -c, ...]`
    runs as the container's argv. Applied to all three cert-init
    occurrences (`docker-compose.tier0.yml`, `docker-compose.linux.yml`,
    `docker-compose.yml`) — they converge on the identical shape.
  
  * Config-init: kept `alpine:3.20` base (`envsubst` is the only
    thing it needed) and replaced `envsubst`-from-gettext with
    a busybox-`sed` substitution that does the same job. Sed is
    in busybox by default, so no `apk add` is needed. The
    substitution preserves envsubst's "only the listed variables"
    semantics — other `$` sigils in YAML multi-line blocks (e.g.
    `system_prompt`) are left untouched. Values are escape-shielded
    against sed's replacement-string specials (`\`, `&`, `/`) so
    secrets containing those characters round-trip cleanly;
    verified end-to-end with `INTERNAL_API_KEY` set to a value
    containing all three.
  
  Regression test surface in `tests/host-hardening/test_build_resilience.sh`
  grew from 17 to 22 tests. The new ones lock the class of bug
  structurally: (1) no `apk add` / `apt-get install` / `pip install`
  on any non-comment line of any `command:` block in any compose
  file; (2) every `mediamtx-certs-init` uses `alpine/openssl:*`;
  (3) `nginx-certs-init` uses `alpine/openssl:*`; (4) all cert-init
  services declare `entrypoint: []` (without it, our command would
  be passed as args to `openssl` and the container would silently
  do nothing); (5) `camera-agent-config-init` uses sed not envsubst.
  All 92 host-hardening tests green across the 7 suites.
  
  Net: the documented single command
  `docker compose -f docker-compose.tier0.yml up -d` now works
  end-to-end on ISP-filtered networks. There is no remaining
  external-package-repo dependency anywhere in the Tier 0
  lifecycle: not at image pull, not at image build, not at
  container start.

- **Single-command Tier 0 deploy works for every network
  (ISSUE-7 v3).** Folded the ISSUE-7 v2 offline overlay into the
  default `docker-compose.tier0.yml` so the documented command
  
      docker compose -f docker-compose.tier0.yml up -d
  
  works on every operator's network — ISP-filtered or not — with
  no extra `-f` flag. Pattern: `yolov8-weights-init` now declares
  both `image: ${YOLOV8_WEIGHTS_IMAGE:-ghcr.io/open-nvr/yolov8-weights:v8.3.0}`
  AND `build:` pointing at `./examples/yolov8-weights/`. Compose
  tries to pull the image first; if it can't (registry blocked,
  fresh repo before first release, no internet at all for the
  registry), it falls back to building locally — first build ~10
  min (dominated by `ultralytics/ultralytics:8.3.40` base pull,
  ~3 GB), subsequent runs use the cached image. The container's
  `command:` is now a single `cp /yolov8n.onnx /weights/`; the
  old apt-get + pip install + ultralytics export path is gone
  entirely. The weights image's own Dockerfile dropped its
  `apt-get install curl` step too — replaced with Python
  `urllib.request.urlretrieve` (urllib is stdlib in the
  ultralytics base, no install needed). `docker-compose.tier0.offline.yml`
  is kept as a no-op stub so operators who pasted the old
  dual-flag command don't break, with a header pointing at
  `git rm` for cleanup. 2 new tests in
  `tests/host-hardening/test_build_resilience.sh` lock the
  contract: tier0's yolov8-weights-init has both `image:` and
  `build:` with a `cp` command (no apt/pip/yolo), and the
  Dockerfile doesn't `RUN apt-get install curl`. Total
  build-resilience tests: 10/10 green.

- **Tier 0 offline overlay for ISP-filtered networks
  (ISSUE-7 v2).** The yolov8-weights-init container at *runtime*
  does `apt-get install curl` (deb.debian.org), `pip install
  ultralytics` (pypi.org), and downloads `yolov8n.pt` from
  github.com — three external dependencies that any of which can
  be filtered by an operator's ISP/firewall. Reported from IN
  networks; same pattern hits CN/IR. Fix: ship a
  `docker-compose.tier0.offline.yml` overlay that redefines
  `yolov8-weights-init` to pull `ghcr.io/open-nvr/yolov8-weights:v8.3.0`
  (a ~20 MB alpine-based image with `yolov8n.onnx` pre-baked) and
  `cp` it into the weights volume. Zero apt, zero pip, zero
  external network beyond Docker registries. Operators add one
  `-f` flag:
  
      docker compose -f docker-compose.tier0.yml \
                     -f docker-compose.tier0.offline.yml \
                     up -d
  
  The image is built and published by
  `.github/workflows/build-yolov8-weights.yml` on every release
  tag — multi-arch (amd64+arm64), uses GHA cache so subsequent
  builds are ~30 sec. Operators on networks where ghcr.io itself
  is blocked can build the image locally with
  `examples/yolov8-weights/Dockerfile` (multi-stage: builds via
  `ultralytics/ultralytics:8.3.40`, ships only the .onnx in the
  final stage) and either `docker save | scp | docker load` it
  or push to a private registry, then point the
  `YOLOV8_WEIGHTS_IMAGE` env var at it. Custom fine-tuned models
  can be baked in by overriding the `YOLOV8_PT_URL` build arg.
  Adapter conformance posture unchanged — the ONNX produced is
  byte-identical to what the default first-boot export path
  produces, since both pin the same Ultralytics tag and export
  flags (opset=12, imgsz=640, simplify=False). 4 new tests in
  `tests/host-hardening/test_build_resilience.sh` lock the
  contract: the offline overlay has no apt/pip, its
  yolov8-weights-init is a simple image+cp (not apt+pip+yolo
  export), the image reference is `YOLOV8_WEIGHTS_IMAGE`-
  overridable, and the weights-image Dockerfile's final stage is
  `COPY`-only. Documented end-to-end in
  `examples/yolov8-weights/README.md`.

- **Tier 0 build no longer depends on external package
  repositories (ISSUE-7).** Operators behind ISP / corporate
  firewalls that filter `dl-cdn.alpinelinux.org` (reported from
  IN, also seen on IR/CN networks) previously had
  `docker compose -f docker-compose.tier0.yml up -d` fail at the
  mediamtx image build step:
  `apk add --no-cache curl` → `WARNING: fetching ... Permission denied`.
  Mirror-swapping (Aliyun, Tsinghua, Yandex, etc.) helped some
  operators but not all — depending on which hostnames the
  filter targets. The robust fix is to **never `apk add` during
  build**: the mediamtx Dockerfile_inline now pulls a static
  curl binary out of the official `curlimages/curl:8.10.1` image
  on Docker Hub via multi-stage `COPY`, instead of calling apk.
  Same registry as `alpine:3.20` and `bluenviron/mediamtx`, so
  if the operator can pull *any* image they can build mediamtx.
  Applied to `docker-compose.tier0.yml`,
  `docker-compose.linux.yml`, and `docker-compose.yml` — all
  three converge on the same pattern. New regression test
  `tests/host-hardening/test_build_resilience.sh` walks every
  compose file and fails CI if any `dockerfile_inline:` block
  contains `RUN apk add`, `RUN apt-get install`, or
  `RUN pip install`, plus asserts every `FROM` references either
  Docker Hub or `ghcr.io/open-nvr/*` — preventing future drift on
  the "no external repo at build time" principle.
  
  **Follow-up resolved in ISSUE-7 v6 above:** `mediamtx-certs-init`,
  `nginx-certs-init`, and `camera-agent-config-init` all called
  package-manager installs at *runtime* (inside container
  `command:` blocks, not at build time) which hit the same
  `dl-cdn.alpinelinux.org` filter at first start. v6 swaps cert-init
  to `alpine/openssl:3.3.2` (openssl pre-baked) and replaces
  envsubst with busybox sed in the config-init container.

- **Docker bridge subnets are now pinned for a deterministic trust
  zone (ISSUE-6 v7).** `docker-compose.tier0.yml`'s
  `opennvr_internal` bridge and `docker-compose.yml`'s
  `sentinel_internal` + `public_uplink` bridges previously relied
  on Docker's automatic subnet assignment (typically `172.18.0.0/16`
  or `172.19.0.0/16`, picked at runtime). Now explicitly declared
  via ipam config: `sentinel_internal` / `opennvr_internal` →
  `172.28.0.0/16`, `public_uplink` → `172.29.0.0/16`. Both are
  well inside V-015's trust zone (RFC1918 `172.16/12`) and sit
  outside the address ranges consumer routers commonly use
  (`192.168.0.0/16`, `10.0.0.0/8`), removing a class of "Docker
  picked a subnet that collides with my home LAN" deployment
  headaches. Operators with an existing LAN on `172.28/16` can
  override via the `OPENNVR_DOCKER_SUBNET` /
  `OPENNVR_PUBLIC_SUBNET` env vars (documented in `.env.example`).
  No behaviour change for V-015 — the validator already accepted
  the entire `172.16/12` range. Covered by 8 new tests in
  `tests/host-hardening/test_docker_subnets.sh` that verify the
  pin, RFC1918 membership, env-var override interpolation, and
  non-overlap with each other and with consumer LAN defaults.

- **Network setup walkthrough rewritten in plain English with a
  "not sure — pick the safe default" option (ISSUE-6 v6).** The
  NIC-topology menu is now compact (~10 lines instead of 20+) and
  speaks to non-technical operators: option `1) Simple` for "one
  network for cameras, phone, and computer" (most home/small-
  office setups), option `2) Advanced` for "cameras on a separate
  network" (needs two cables or a managed switch), and option
  `3) Not sure` which silently picks Simple. The numeric choices
  are aliases for the previous `s/d/l` letters, both still work.
  The single-LAN security warning got reframed from a scary
  "trust-mode breach scenario" into an informational `ℹ Simple
  network setup` block whose top-line advice — "change every
  camera's default password before you connect it. That's how
  most home cameras get hacked." — is the single most actionable
  mitigation a non-tech user can do, beating "set up dual-NIC"
  on impact-per-effort. Banner header softened from "Security
  posture — limitations to be aware of" to "Heads up". Dual-NIC
  and legacy-flag warnings remain technical for the advanced
  audience that hits them. **Security model unchanged** — the
  detection logic, the bind decisions, the hardening offer, and
  the test contracts (30 tests, all green) are identical; only
  the operator-facing wording changed.

- **Boot-time security-posture banner flags degraded
  configurations on every run (ISSUE-6 v5).** `./start.sh
  up/build` now prints a one-time, structured security banner
  after the access URLs whenever the deployment is in a state
  that an operator should know about. Currently detects: (a)
  single-LAN trust mode — cameras and operators share one
  network, compromised camera can reach the UI; (b) dual-NIC
  declared but the kernel-level forward-drop hardening hasn't
  been applied — nginx is bound correctly but a compromised
  camera could still potentially pivot through the host; (c)
  legacy `ALLOW_REMOTE_MEDIAMTX` env var still present in
  `.env` or shell — silently ignored by V-015 but the operator
  may still think they have an escape hatch. Each warning
  includes a one-line "Mitigation:" pointing at the exact
  command or doc that fixes it. Silent when the posture is
  clean — no noise on fully-hardened deployments. Hardening
  state is detected via the `./host-hardening/snapshot-active`
  symlink that the apply/revert scripts maintain. Covered by
  8 unit tests in `tests/host-hardening/test_security_posture.sh`.

- **Multi-NIC topology now gets an interactive walkthrough and
  optional paper-compliant host hardening (ISSUE-6 v3).** When
  `./start.sh up` runs on a multi-NIC host with no topology
  declared AND has a TTY, the operator gets a menu: single-LAN
  (writes `NGINX_BIND_HOST=0.0.0.0` to `.env`), dual-NIC
  (prompts for which NIC is camera-LAN and which is uplink, writes
  both `CAMERA_NETWORK_INTERFACE` and `MGMT_NETWORK_INTERFACE` to
  `.env`), or "later" (skips, asks again next boot). Same-NIC-for-
  both-sides is rejected without persisting anything. Selecting
  dual-NIC additionally offers `./scripts/apply-camera-vlan-
  hardening.sh` — a one-shot script that adds an `inet opennvr-vlan`
  nftables table with forward-chain drop rules between the two
  declared NICs, so a compromised camera cannot pivot through the
  OpenNVR host to reach LAN devices on the uplink side (and vice
  versa). The hardening script is the *only* part of the install
  path that requests sudo, surfaces every nftables command before
  running, snapshots existing state to
  `./host-hardening/snapshot-<timestamp>/`, and is reversible via
  `./scripts/revert-camera-vlan-hardening.sh` which removes only
  the dedicated table (existing firewall rules from UFW, firewalld,
  fail2ban, or bare iptables stay untouched). Non-interactive runs
  (CI, scripted) keep the previous `0.0.0.0`+warning fallback. The
  hardening intentionally does NOT modify routing, DNS, or
  input/output filtering — those are tracked separately under
  V-010/V-016/V-017 and need their own operator-consent workflow.

- **NIC topology is now auto-detected and nginx binds to the
  management NIC in dual-homed deployments (ISSUE-6 v2).**
  `start.sh` enumerates the host's routable IPv4 interfaces before
  `docker compose up -d` and configures `NGINX_BIND_HOST` based on
  what it finds. Single-NIC hosts get `0.0.0.0` (the only NIC there
  is). Dual-NIC hosts with `CAMERA_NETWORK_INTERFACE` +
  `MGMT_NETWORK_INTERFACE` declared in `.env` get nginx bound to the
  management NIC's IPv4 only — a compromised camera on the camera
  VLAN physically cannot probe the management UI. Multi-NIC hosts
  without declared topology fall back to `0.0.0.0` but print a loud
  warning so the operator knows they're not getting paper-compliant
  isolation. VLAN-tagged sub-interfaces (`eth0.10`, `eth0.20`) are
  treated identically to physical NICs by the detection logic, so
  single-physical-NIC deployments with a managed VLAN-aware switch
  get the same isolation as true dual-NIC. `start.sh` refuses to
  boot if a declared `MGMT_NETWORK_INTERFACE` has no IPv4 address
  (typo guard).

- **OpenNVR UI is now reachable from the LAN over HTTPS (ISSUE-6).**
  Previously opennvr-core's host port was bound to `127.0.0.1:8000`,
  so the UI was reachable from the host machine but refused
  connections from any phone, tablet, or laptop on the same LAN. The
  binding was a deliberate Secure-by-Default choice (cleartext JWT
  must never traverse the LAN), but it left operators with no
  built-in way to actually *use* the product from the device they
  carry. The Tier 0 docker-compose now ships an nginx TLS reverse
  proxy that terminates a self-signed cert on `0.0.0.0:443` (and
  redirects `0.0.0.0:80`) and proxies to opennvr-core over the
  Docker internal bridge. The bridge hop is already inside V-015's
  trust zone (RFC1918), so the security model is preserved — JWT now
  travels over TLS on the LAN segment, and never crosses an
  untrusted boundary in cleartext. Cert SAN list covers
  `localhost`, `opennvr`, `opennvr.local`, `127.0.0.1`, `::1` by
  default; set `OPENNVR_HOST_IP=192.168.x.y` in `.env` to add your
  server's LAN IP and silence the CN/IP-mismatch warning (browsers
  still warn once about the self-signed CA — one-click "Accept the
  risk and continue"). `NGINX_BIND_HOST` lets operators restrict
  the public edge to a specific NIC. opennvr-core's host port
  remains pinned to `127.0.0.1:8000` for host-side debugging.
  start.sh now surfaces the LAN URL after boot, with auto-detection
  of the server's first non-loopback IPv4. **Known follow-up
  (task #11):** live-view (HLS/WebRTC) is currently not proxied
  through nginx, so browsers viewing from LAN will refuse the
  mixed-content stream URLs. That's tracked separately because it
  requires a coordinated change to `MEDIAMTX_EXTERNAL_*` defaults.

- **First-time setup token now surfaces reliably on slow first boot
  (ISSUE-5).** Previously the `start.sh` / `start.ps1` helper polled
  `docker compose logs opennvr-core` for the setup-token banner for
  30 seconds after `compose up -d` returned. With the ISSUE-3 fix in
  place, `yolov8-weights-init` now exports the ONNX model before
  opennvr-core starts (≈3 min on x86, ≈10–15 min on a Pi 5), so the
  30-second window almost always missed the banner on slow hardware
  and printed a misleading "either the admin is already activated or
  the server is still starting" fallback. The helper now waits for
  opennvr-core's Docker healthcheck to pass first — with periodic
  progress messages so the operator isn't staring at a silent
  terminal — then extracts the banner from the logs. The fallback
  message is now disambiguated: once the container is healthy and
  there's no banner, that unambiguously means the admin is already
  activated, and the message points the operator at the login URL.
  Timeout extended to 20 minutes (overridable via
  `OPENNVR_SETUP_TOKEN_MAX_WAIT_S` for testing). All three branches
  smoke-tested against a stubbed `docker`.

### Changed

- **V-015 MediaMTX bind enforcement is now trust-zone-aware (ISSUE-4).** The
  previous loopback-only check refused to boot in Tier 0 docker-compose
  because `MEDIAMTX_BASE_URL=http://mediamtx:8889` resolves to the Docker
  bridge's RFC1918 address. The validator now accepts every address that
  is unreachable from the public internet — loopback (127/8, ::1), RFC1918
  (10/8, 172.16/12, 192.168/16, covering Docker bridges and camera LANs),
  IPv6 ULA (fc00::/7), and IPv4/IPv6 link-local — and refuses public IPs,
  public FQDNs, scheme-less URLs, and the `0.0.0.0` wildcard bind. The
  two-NIC framing in `docs/SECURITY_ARCHITECTURE.md` §2.2 makes the scope
  explicit: V-015 polices the *ingress* MediaMTX URLs (camera LAN side,
  plaintext RTSP/HTTP); the *egress* side (browser-facing HLS/WebRTC over
  the uplink NIC, behind a TLS reverse proxy) uses `MEDIAMTX_EXTERNAL_*`,
  which is deliberately scoped out of this validator. **Breaking change
  for any operator who set `ALLOW_REMOTE_MEDIAMTX=true`:** the flag has
  been removed. The previous escape hatch silently let unencrypted
  MediaMTX traffic cross the trust boundary, which voids the paper's
  Secure-by-Design guarantee. Operators with a real cross-trust-boundary
  requirement must terminate TLS in a reverse proxy and configure
  `MEDIAMTX_EXTERNAL_*` for the public URLs instead. Stale
  `ALLOW_REMOTE_MEDIAMTX` entries in operator `.env` files are now
  silently ignored (Pydantic `extra="ignore"`).
- Migrated FastAPI lifecycle from the deprecated `@app.on_event("startup")` /
  `("shutdown")` decorators to the lifespan async context manager pattern.
  Same behaviour; no more deprecation warnings in test runs.
- **Tier 0 YOLOv8 weights provisioning** now derives the ONNX from the
  upstream `.pt` checkpoint at first boot rather than fetching a pre-built
  ONNX. Ultralytics retired both prior URLs (HuggingFace gated behind an
  allowlist; the `v8.3.0` release `yolov8n.onnx` asset returned 404), so the
  `yolov8-weights-init` container now downloads `yolov8n.pt` from
  `github.com/ultralytics/assets/releases/download/v8.3.0/yolov8n.pt`,
  pip-installs `ultralytics==8.3.40`, and exports to ONNX with
  `opset=12 imgsz=640 simplify=False` (the adapter-conformance-tested
  shape). First-boot wall time adds ~3 min on x86 and ~10–15 min on a
  Raspberry Pi 5; cached on the `opennvr_yolov8_weights` volume so
  subsequent boots are instant. Operators with a fine-tuned model or a
  private mirror can set `YOLOV8_WEIGHTS_URL` in `.env` to skip the export
  entirely and curl their own pre-built ONNX. A v0.1.1 follow-up will
  publish `ghcr.io/open-nvr/yolov8-weights` so the default case becomes
  instant too.

### License

OpenNVR is licensed under [GNU Affero General Public License v3.0](LICENSE).
The AGPL is intentional: it ensures the sovereignty story stays intact — any
service built on OpenNVR, even one offered over a network, must share its
modifications openly. Commercial licensing is available — see the contact
address in the README.

---

[Unreleased]: https://github.com/open-nvr/open-nvr/compare/v0.1.14...HEAD
[0.1.14]: https://github.com/open-nvr/open-nvr/compare/v0.1.13...v0.1.14
[0.1.13]: https://github.com/open-nvr/open-nvr/compare/v0.1.12...v0.1.13
[0.1.12]: https://github.com/open-nvr/open-nvr/compare/v0.1.11...v0.1.12
[0.1.11]: https://github.com/open-nvr/open-nvr/compare/v0.1.10...v0.1.11
[0.1.10]: https://github.com/open-nvr/open-nvr/compare/v0.1.9...v0.1.10
[0.1.9]: https://github.com/open-nvr/open-nvr/compare/v0.1.8...v0.1.9
[0.1.4]: https://github.com/open-nvr/open-nvr/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/open-nvr/open-nvr/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/open-nvr/open-nvr/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/open-nvr/open-nvr/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/open-nvr/open-nvr/releases/tag/v0.1.0
