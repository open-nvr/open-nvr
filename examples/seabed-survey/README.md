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
