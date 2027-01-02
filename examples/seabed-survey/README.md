# Seabed Survey

A litter survey from an underwater vehicle's camera. For each dive the
app lists every litter find with its class, material, picture, time,
depth and position, counts the finds per class, and exports the dive as
CSV.

It is the smallest shape of an app on a vehicle camera: no model of its
own, no store, no stream. OpenNVR already records what the camera's
detector saw and where the vehicle was. The app reads both when asked
and puts them together.

## What you see

The app's page in the catalog shows:

- a table of the dives in the look-back window, newest first, with
  duration, deepest point, and litter, animals and plants found;
- for the latest dive: litter per class and material, the newest 50
  finds with time, depth and position, and the pictures;
- **Dive report**: every find on one dive as a table;
- **Export dive as CSV**: the same finds as CSV text.

From a shell:

```bash
python seabed_survey.py --config config.yml report                 # the latest dive
python seabed_survey.py --config config.yml report --format csv > dive.csv
python seabed_survey.py --config config.yml report --dive cam7-20261220T100100 --include all
```

The command exits with 3 when OpenNVR does not answer, so a script can
tell "nothing found" from "could not look".

A camera with more telemetry than one read takes (about 44 hours at one
pose a second) keeps its newest dives; the oldest part of the look-back
is left out and the status line says so.

## What it needs

1. **The vehicle's camera in OpenNVR**, with a detector that knows
   seabed litter. The label grouping is written for the SeaClear label
   set (40 classes: 27 kinds of litter named `item_material`, six
   animals, plants, and the vehicle's own parts). Labels from another
   model are still listed, as litter of unknown material.
2. **The [MAVLink bridge](../mavlink-bridge)**, pointed at the vehicle
   (ArduSub, for example) and at the same camera. It gives each find
   its depth and heading, and its position when the vehicle has one.
   Most small ROVs have no position under water: the finds then carry
   depth and time only.
3. **The camera selected for this app** (App Catalog → Seabed Survey →
   Configure → Cameras). Selecting it also tells the detector to track
   the seabed classes on that camera; by default it tracks only people,
   vehicles and pets, and would record none of the litter it detects.

Without the bridge the app still lists the finds, grouped into runs
close together in time, and says the camera sent no telemetry.

## How a dive is decided

The vehicle is on a dive while it is deeper than `min_depth_m` (0.3 m).
A vehicle that reports no depth is on a dive while it is armed. Coming
up for less than `dive_gap_s` (300 s) does not end the dive, and a run
shorter than 30 s is not a dive. Finds seen while the vehicle was not
diving (on deck, at the quay) are left out and counted in the status
line.

## What a count means

One find is one object the detector tracked through the picture. The
same object seen on two passes is two finds. The app does not measure
size or weight, and it does not steer the vehicle. Finds the detector
scored below `min_score` (0.5) are left out and counted in the status
line.

The vehicle's own parts (`rov_cable` and the other `rov_` labels) are
never counted as litter. `branch_wood` is listed with plants.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `lookback_hours` | 24 | How far back to look for dives (1 to 168) |
| `min_score` | 0.5 | Lowest detector score that counts |
| `min_depth_m` | 0.3 | Deeper than this is a dive |
| `dive_gap_s` | 300 | Surfacing for less than this stays the same dive |
| `refresh_s` | 20 | How long one read of OpenNVR is reused |

The first four can be changed in the catalog while the app runs.

## Quick start (compose)

```bash
docker compose -f docker-compose.yml -f docker-compose.apps.yml \
  --profile seabed-survey up -d seabed-survey
```

## See a dive (one command)

Beside a running OpenNVR (`./start.sh`), with Docker:

```bash
python3 examples/seabed-survey/demo/dive.py --install-model    # the first time
python3 examples/seabed-survey/demo/dive.py                    # after that
```

A small ROV gets ready at the surface. Open **Missions** and press Enter in
the terminal: it dives, surveys the bottom in four lines and comes up, about
three minutes. The page shows its camera with what the model finds, its depth
and its track. Then the mission report (HTML) and the litter list (CSV) are in
`demo/out/`.

| | |
|---|---|
| Real | The footage: an ROV over a harbour's floor in Marseille. What the `seabed` model finds in it, misses included: these recordings were kept out of its training. The autopilot: ArduSub, a BlueROV2's own |
| Not real | The ROV, a simulator, so the picture does not follow its dive; the film plays at a third of its speed and starts again after a minute and a half, so the same tyre is found more than once. Its pilot, a program |
| Not to expect from a small ROV | A position under water. It has none unless it carries an acoustic positioning system; the simulator stands in for one. Without it the finds still have their time, depth and picture |

- `--install-model` puts the model (36 MB) in the detector's weights and
  restarts OpenNVR's detector: a few seconds without detections on every
  camera. Only the ROV's camera uses the model.
- `--clip FILE` plays your own ROV's footage, `--depth 12` dives deeper,
  `--yes` does not wait for Enter, `--down` removes what it added (the camera
  stays, with its recordings).
- The first run fetches the footage and builds two images. After that it
  asks the internet for nothing.
- It uses the app ids `mavlink-bridge` and `seabed-survey`. If your site runs
  its own, it stops and says so; the drone demo's it takes over.

Footage: *SeaClear Marine Debris Dataset*, Đuraš, Ilioudi, Wolf, Palunko and
De Schutter, [doi:10.4121/4f1dff25-e157-4399-a5d4-478055461689](https://doi.org/10.4121/4f1dff25-e157-4399-a5d4-478055461689),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); its pictures joined
into a film and slowed down.

## Standalone

```bash
cd examples/seabed-survey && uv sync
cp config.example.yml config.yml      # set opennvr_url
uv run python seabed_survey.py --config config.yml serve
uv run pytest
```

## For app authors

`survey.py` holds the rules (what a label means, where a dive ends,
which finds belong to it) and talks to nothing. `seabed_survey.py` reads
`nvr.vehicles.track()` and `nvr.vehicles.findings()` in pages, and
treats "OpenNVR did not answer" as a different answer from "no dives":
the page keeps the last survey and says it is old, and a report refuses
to be built from it.
