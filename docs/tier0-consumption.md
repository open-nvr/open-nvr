# Consuming Tier-0 from an app

A default OpenNVR install runs the **detect-pipeline** (Tier-0) and no
per-frame adapter loop. That makes Tier-0 the *only* detection stream on
the bus out of the box — so an app that ignores it sees nothing, forever,
on a stock system. This page is how an app consumes it.

## The two event shapes

Adapter events (what apps were originally written for) and Tier-0 events
are deliberately different, and the difference is why an app can look
"installed and healthy" while doing nothing:

```jsonc
// adapter, e.g. opennvr.inference.yolov8.cam1.completed
{ "camera_id": "cam1", "completed_at": "2026-08-21T05:16:08Z",
  "result": { "detections": [ { "label": "person",
                                "bbox": {"x":0.4,"y":0.4,"w":0.1,"h":0.1} } ] } }

// Tier-0, opennvr.inference.tier0.cam1.completed
{ "schema": "opennvr.tier0.v1", "adapter": "tier0", "camera_id": "cam1",
  "seq": 41, "ts": 1234.5, "wall_ts": 1755700000.0,
  "capture_wall_ts": 1755699999.71,
  "frame": { "w": 1920, "h": 1080 }, "calibrating": false,
  "tracks": [ { "id": 3, "label": "person", "score": 0.91,
                "box": [768, 432, 960, 540],     // PIXELS, not normalised
                "stationary": false, "best": true } ] }
```

Three traps live in that payload:

* **`tracks`, not `result.detections`.** There is no `result` block at all.
* **Pixel boxes.** `box` is `[x1, y1, x2, y2]` in frame pixels; the
  contract's `bbox` is normalised 0–1. `frame.w/h` is there to convert.
* **`ts` is `time.monotonic()`, not a date.** It counts from an arbitrary
  origin (typically boot). Store it as a timestamp and every record lands
  near 1970. Use **`wall_ts`** (epoch seconds) for anything time-related.
  `wall_ts` is when the result was published, after inference; for
  lining a frame up against recorded video use **`capture_wall_ts`**
  (when the frame was decoded, epoch seconds; absent from older images).

## Gate records share the subject tree

`opennvr.inference.tier0.>` also delivers the gate's decision records
(`opennvr.tier0.gate.v1`, on `<camera>.gate`). They carry `decisions`
and no `tracks`, so code that reads every Tier-0 message as a frame sees
an empty scene between real frames.

* A stock `Detector` with `consume_tier0` skips them: they never reach
  `on_detections` and do not refresh `/health`. On
  `subject_pattern: opennvr.inference.tier0.>` it is not sent them
  either: it subscribes to `opennvr.inference.tier0.*.completed` and
  `opennvr.inference.tier0.*.*.>`. The second one keeps camera ids that
  contain a dot working.
  - What that leaves out is `<camera>.gate`, and any other subject of the
    form `<camera>.<kind>` that is not `<camera>.completed`. Tier-0
    publishes no such subject today. If a later pipeline adds one, a
    stock `Detector` will not receive it until the SDK is updated.
  - This holds only for that exact subject, and only while the app does
    not replace `handle_event`, `_handle_raw` or `_note_skipped_tier0`.
    An app that does, even one that calls `super()`, or one on
    `opennvr.inference.>`, still receives gate records.
  - `/manifest` and the config still show `opennvr.inference.tier0.>`.
    That is what the app asked for; the `started: subject=` log line
    names the subjects actually subscribed.
* A whole-event app checks `opennvr_app_sdk.is_tier0_frame(event)` before
  reading `tracks`, or subscribes to `opennvr.inference.tier0.*.completed`.

## Only the selected cameras are delivered

From App SDK 0.16 a stock `Detector` on `opennvr.inference.tier0.>` is
subscribed one selected camera at a time
(`opennvr.inference.tier0.cam3.completed`, `opennvr.inference.tier0.cam3.*.>`),
not to every camera. The frames of cameras not selected for the app are
not delivered to it. Before, they were delivered, decoded and dropped.

* The app handles the frames it handled before, each once.
  `on_detections` is unchanged, and `camera_picked` still checks every
  frame.
* One camera's frames arrive in order. Between two cameras the order is
  the arrival order while the app keeps up; when it is behind, a frame
  of one camera can come ahead of an earlier frame of another. An app
  that compares frames across cameras orders them by `wall_ts`, or sets
  `per_camera_subscriptions: false`.
* `--once` on an app connected to core now ends on the first frame of a
  selected camera, not on any camera's.
* A camera selected in the App Catalog is followed, and one taken away
  released, within about a second of the app's config poll seeing it. No
  restart.
* Until core has answered the first time, with nothing selected, or with
  the app switched off, no Tier-0 subject is subscribed at all.
* `bus_status()["subjects"]` and the `subscriptions changed` log line
  name what is subscribed now.
* `/health`: `events_seen` and `last_event_age_s` used to count every
  camera's frames. They now count the selected cameras' frames, which is
  what the app can act on.

Every camera is still subscribed, as before, when:

* the app runs standalone (no core, so no selection to follow);
* its manifest says `camera_picker=False`;
* it replaces `camera_picked`, or one of the handlers named above;
* its `subject_pattern` is anything other than `opennvr.inference.tier0.>`;
* its config says `per_camera_subscriptions: false`. Use that on a site
  whose pipeline does not name cameras `cam<N>` on the bus: only that
  spelling is subscribed.

Domain events (`event_subscriptions`) stay on every camera and are
filtered in the app. They are few, and other apps publish them.

This saves deliveries; it is not access control. The apps bus still
lets an app subscribe to any camera's detections.

## Detector apps: one flag

For apps built on the SDK's `Detector`, the bridge is built in — turn it
on and `on_detections` receives normal contract-shaped detections
(`label`, `score`, `bbox`, plus `track_id`, `stationary`, `best`):

```yaml
# config.yml
subject_pattern: "opennvr.inference.tier0.>"   # Tier-0 only
consume_tier0: true
```

Add the field to the app's config dataclass and parse it (the SDK reads
`getattr(config, "consume_tier0", False)`, so a flag the config object
doesn't carry is silently ignored):

```python
@dataclass
class AppConfig:
    ...
    consume_tier0: bool = True

# in load_config(...)
consume_tier0=bool(raw.get("consume_tier0", True)),
```

**Why the narrow subject.** With `opennvr.inference.>` *and* the flag on,
an app that later gains a heavy adapter processes the same object twice —
once from Tier-0, once from the adapter — and fires double alerts.
Subscribing to `opennvr.inference.tier0.>` makes that impossible by
construction. Widen it (and accept the dedup problem) only when you
actually want adapter events too.

## Whole-event apps

An app that overrides `handle_event` (an indexer, a relay) bypasses the
flag entirely and receives Tier-0 events whether or not it understands
them — so it must parse `tracks` itself:

```python
labels = [d["label"] for d in (event.get("result") or {}).get("detections", [])]
if not labels and is_tier0_frame(event):        # Tier-0 shape, not a gate record
    labels = list(dict.fromkeys(
        str(t["label"]) for t in event.get("tracks") or [] if t.get("label")))
```

Use `opennvr_app_sdk.tier0.tier0_to_detections(event)` instead of
hand-rolling the bbox maths — it does the pixel→normalised conversion and
skips malformed tracks.

## Classes Tier-0 does not track by default

Tier-0 tracks only the deployment's `DETECT_LABELS` (default `person,
car, truck, bus, motorcycle, bicycle, cat, dog`). An app that rides it for
anything else — a bag, a parcel — sees nothing on a stock install, with
no error anywhere. Declare what you need in the manifest:

```python
MANIFEST = AppManifest(..., tier0_labels=["backpack", "handbag", "suitcase"])
```

When an operator picks a camera for the app, the platform stores those
labels on the app's pick and Tier-0 **widens** that camera's tracked set
with them (an upgraded manifest reaches cameras picked earlier on the
app's next registration). Widening is additive: the global set, or an
operator's `object_detection` narrowing on the camera page, still
decides the base — narrowing keeps winning for what it names — and every
picked app's classes are added on top. Cameras the app is not picked
for are untouched. Lowercase COCO names; a custom Tier-0 model's classes
work the same way.

A manifest may name at most 128 labels, each at most 64 characters. The
server refuses the app's registration above that, and
`opennvr-app validate` reports it first: the labels are stored on every
camera picked for the app, and the camera list could not read a longer
list back.

## What Tier-0 gives you for free

Beyond costing nothing (one detector, N subscribers — versus every app
driving its own inference stream):

* **`track_id`** — stable across frames, so "the same person" is free.
* **`stationary`** — the object has held still for 50 frames (~25 s at
  the default `DETECT_FPS=2`; it counts frames, not seconds). Dwell and
  abandoned-object rules can read it instead of re-deriving it.
* **`best: true`** — Tier-0 retained the sharpest crop for that track and
  serves it at `<pipeline>/best_frame?camera=&track=`. Run an expensive
  model on *that*, never an arbitrary live grab.

## Lost tracks

The pipeline keeps a track the detector can no longer find for about ten
looks, at its last place, so a person hidden for a moment keeps their id.
Each track carries `matched` (found in this frame), `misses` (looks in a
row that did not find it; 0 as well when the frame was not looked at) and
`since_match_s`. An app that counts people or times a stay leaves the
lost ones out, or a person who has walked out is "still there" for about
5 s at 2 frames a second:

```yaml
lost_after_misses: 2     # config.yml; unset = every track, as before SDK 0.18
```

Code that reads payloads itself uses `tier0_to_detections(payload,
lost_after_misses=2)` or `seen_now(detections)`. Rule 11 of
[BUILDING_EFFICIENT_APPS.md](BUILDING_EFFICIENT_APPS.md) has the reasons.

## Checklist when an app indexes/alerts nothing

1. Is `consume_tier0` on the config **object**, not just the YAML?
2. Does `subject_pattern` match `opennvr.inference.tier0.>`?
3. Do the configured `camera_id`s match what Tier-0 publishes? The
   classic failure is `cam-1` in config vs `cam1` on the bus — apps
   should log once per unknown camera id rather than counting nothing in
   silence.
4. Is anything being published at all? Tier-0 skips empty frames by
   default, so a still scene is legitimately quiet:
   `docker compose logs detect-pipeline | grep published`.
