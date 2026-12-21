# Consuming Tier-0 in your app — answer from the always-on detector, reuse its best frame

OpenNVR's **Tier-0** detect-pipeline runs cheap detection full-time and publishes
the current tracks, per frame, to `opennvr.inference.tier0.<camera>.completed`. Your
app usually does **not** need to run its own expensive model for the common cases —
it can read what Tier-0 already produced. This is the same "the bus *is* the sharing
mechanism" principle the platform is built on: there is **no new contract**, just an
event to read and a best frame to fetch.

This is **opt-in**. Use it where it fits your app's semantics; ignore it where it
doesn't (see [When *not* to use it](#when-not-to-use-it)). Nothing here is mandatory,
and an app that doesn't configure it behaves exactly as before.

## The two things Tier-0 gives you

**1. Metadata — counts and presence, for free.** "How many cars?", "is anyone at the
door?", "is there a package?" are already answered by the latest event's `tracks`.
Read them; run no inference.

**2. The best frame — for when you *do* need a model.** Appearance questions ("what
colour is the car?", "what is the person wearing?") still need a vision model — but
it should run on Tier-0's **best frame**, the sharpest / largest / most-confident
frame Tier-0 already selected for that track, not an arbitrary live grab. That is
more accurate (a clean frame, not a blurred/backlit one) and cheaper (one inference
on the right frame). Tier-0 retains that crop and serves it at
`<pipeline>/best_frame?camera=&track=`; each track in the event carries a `best`
flag when one is available.

## The event shape (`opennvr.tier0.v1`)

```jsonc
{
  "schema": "opennvr.tier0.v1",
  "adapter": "tier0",
  "camera_id": "front",
  "seq": 128, "ts": 17532.4,
  "tracks": [
    { "id": 1, "label": "person", "score": 0.91, "box": [x1,y1,x2,y2],
      "stationary": false, "best": true }
  ]
}
```

`best: true` means a best-frame crop is fetchable for that track at
`GET <pipeline_metrics_origin>/best_frame?camera=<camera>&track=<id>` (JPEG, `404`
if none yet). Omit `&track=` to get the camera's most-recent best frame.

## The other record on the same subjects: gate decisions

The Tier-0 tree carries a second kind of record. For each processed frame the
gate may publish its decisions to `opennvr.inference.tier0.<camera>.gate`:

```jsonc
{
  "schema": "opennvr.tier0.gate.v1",
  "adapter": "tier0",
  "camera_id": "front",
  "escalated": 0, "suppressed": 1, "shadow": true,
  "decisions": [ { "id": 1, "label": "person", "escalate": false, "reason": "..." } ]
}
```

It has **no `tracks`**. A subscription to `opennvr.inference.tier0.>` receives
it, and `snapshot_from_event` turns it into an empty snapshot, which reads as
"nothing in view" right after a frame that showed two people.

* A `Detector` with `consume_tier0` skips it for you. It never reaches
  `on_detections` and does not count towards `/health`.
* Code that reads payloads itself checks first:

```python
from opennvr_app_sdk import is_tier0_frame, snapshot_from_event

if is_tier0_frame(event_payload):
    snap = snapshot_from_event(event_payload)
```

`is_tier0_frame` is true for `opennvr.tier0.v1` and for schema-less records
from older pipelines (null or missing `tracks` there means an empty scene),
false for the gate record, and for any other schema true only when it carries
a `tracks` list. Subscribing to `opennvr.inference.tier0.*.completed` avoids
receiving gate records at all.

A stock `Detector` does that for you. A `subject_pattern` of
`opennvr.inference.tier0.>` is subscribed as two subjects:

* `opennvr.inference.tier0.*.completed`, the detection frames;
* `opennvr.inference.tier0.*.*.>`, every longer Tier-0 subject: a camera id
  with a dot in it (a detect-pipeline run outside core), or a longer subject
  shape a later pipeline adds.

No message matches both. For the app, the only change is the traffic: about
half as many Tier-0 messages.

What the two leave out, exactly: `<camera>.gate`, and any other subject of the
form `<camera>.<kind>` that is not `<camera>.completed`. Tier-0 publishes no
such subject today. If a later pipeline adds one (say `<camera>.audit`), a stock
`Detector` will not receive it, and will not log a warning about it, until the
SDK's two subjects are updated.

Conditions, so you know when gate records still arrive:

* Only the exact subject `opennvr.inference.tier0.>` is narrowed. On
  `opennvr.inference.>`, `opennvr.inference.tier0.cam1.>` or anything else, the
  app gets what it asked for.
* An app that replaces `handle_event`, `_handle_raw` or `_note_skipped_tier0`
  (including one that calls `super()`) keeps the wide subject: it reads events
  itself and may want the gate records. It still needs `is_tier0_frame`.
* A gate record for a dotted camera id (`front.door.gate`) is still delivered,
  and dropped in `handle_event` as before.

### Only the selected cameras (0.16)

Once core has told the app which cameras are selected for it, the two subjects
are subscribed per selected camera, not for every camera:

* `opennvr.inference.tier0.cam3.completed`
* `opennvr.inference.tier0.cam3.*.>`

The frames of the other cameras are not delivered. Before, they were delivered,
decoded and dropped by `camera_picked`. Measured on one app with one camera
selected, the detector publishing at 5 fps per camera:

| Cameras on the site | Delivered in 15 s, before | Delivered in 15 s, now |
|---|---|---|
| 16 | 1,200 | 75 |
| 64 | 4,800 | 75 |

The app's own CPU for this went from about 0.7 % of a core to 0.2 % at 16
cameras, and from 2 to 3 % to under 0.3 % at 64 (a laptop; small either way,
and it grows with cameras times apps).

What stays the same: `on_detections` gets the same frames, each once, and
`camera_picked` still checks each one.

**Order.** One camera's frames arrive in the order they were sent. The order
between two cameras is the arrival order as long as the app keeps up. When
several frames are waiting (a handler slower than the frame rate, a burst), the
bus client hands over one camera's waiting frames before it turns to the next
camera's, so a frame of camera 4 can come ahead of an earlier frame of camera 3.
Measured with two cameras: none out of place while keeping up; with a handler
slower than the frame rate, 45 of 300 frames one place late; with 4,000 waiting
at once, up to 349 places. Before 0.16 (one subscription for every camera) the
order was the arrival order in every case. An app that compares frames across
cameras should order them by `wall_ts`, or set
`per_camera_subscriptions: false`.

**`--once`.** It ends after the first message. Connected to core, that is now
the first frame of a selected camera; before, a frame of any camera ended it,
handled or not. With nothing selected it waits. A standalone run is unchanged.

The loop asks the app about once a second what it should be subscribed to, and
subscribes or unsubscribes the difference:

* A camera selected in the catalog is followed without a restart; one taken
  away is released. A camera that stays selected keeps its subscription
  untouched, so it misses nothing.
* A frame already delivered for a camera just taken away is dropped by
  `camera_picked`, as before.
* Before core's first answer, with nothing selected, or with the app switched
  off, no Tier-0 subject is subscribed.
* `bus_status()["subjects"]` names the current subscriptions; each change logs
  one `subscriptions changed` line.
* `/health`'s `events_seen` and `last_event_age_s` now count the selected
  cameras' frames. They used to count every camera's.

Every camera is subscribed, as before 0.16, when any of these holds:

* no config poll is running (a standalone run);
* the manifest says `camera_picker=False`;
* the app replaces `camera_picked` (the SDK cannot know its answer), or one of
  the handlers above;
* `subject_pattern` is not exactly `opennvr.inference.tier0.>`;
* the config says `per_camera_subscriptions: false`.

Only the spelling `cam<N>` is subscribed, which is what core and the pipeline
it runs put on the bus. `camera_picked` also accepts `3` and `cam-3`; a site
whose pipeline publishes under one of those needs
`per_camera_subscriptions: false`.

`event_subscriptions` are not narrowed: domain events are few, and their camera
token is the publishing app's to spell.

This is a saving, not a permission: the apps bus still allows an app to
subscribe to any camera's detections.

`/manifest` and `cfg.subject_pattern` keep saying `opennvr.inference.tier0.>`:
they are what the app asked for. The `started: subject=` log line names the
subjects actually subscribed, which is what to use with `nats sub` when
debugging.

## Using the SDK helpers

The App SDK provides both primitives so you don't re-implement them:

```python
from opennvr_app_sdk import snapshot_from_event, BestFrameClient

# 1) Metadata — parse a Tier-0 event you received on the bus
#    (a detection frame: check is_tier0_frame on a tier0.> subscription):
snap = snapshot_from_event(event_payload)   # event_payload = decoded JSON dict
snap.counts            # {"person": 1, "car": 2}
snap.present("person") # True
snap.count("car")      # 2
snap.describe()        # "a person, 2 cars"  (speakable)
snap.has_best(1)       # a best frame is fetchable for track 1

# 2) Best frame — fetch it when you actually need to run a vision model:
best = BestFrameClient("http://tier0:9109")          # the pipeline metrics origin
jpeg = await best.fetch("front", track_id=1)         # bytes, or None
if jpeg is None:
    jpeg = await get_live_frame("front")             # graceful fallback
answer = await my_vlm.infer(frame_jpeg=jpeg, question="what colour is the car?")
```

`BestFrameClient` takes an optional `resolve_camera` to map your app's camera id →
the pipeline's camera id (the id on the Tier-0 subject), and an injectable
`http_get` for tests. `make_best_frame_fetch(...)` returns a bare
`async fetch(camera_id) -> bytes | None` if that shape is easier to plug in.

A `Detector`-archetype app already receives `opennvr.inference.*` events, so
`snapshot_from_event` slots straight into its handler; a `FrameApp` that drives its
own inference can call `BestFrameClient` before deciding to fetch a fresh frame.

## The decision rule

| Question is about… | Do this |
|---|---|
| **count / presence** ("how many", "is X there") | read `snapshot_from_event` — **no inference** |
| **appearance of one object** (colour, clothing, damage, plate) | run your model on `BestFrameClient.fetch(cam, track)` |
| **the whole scene / context** ("what's happening") | run your model on the **full live frame** |
| **right-now liveness** ("is it open *now*") | use a **live** frame, not the (slightly stale) best frame |

## When *not* to use it

- **Liveness-critical** checks need the *current* moment — the best frame may be a
  few seconds old (it's the best over the track's recent life). Fetch a live frame.
- **Whole-scene** questions need the full frame, not a single-track crop.
- **No-vision apps** (audio, LLM, relays) don't touch frames — this is irrelevant.
- If Tier-0 isn't running for a camera (`analyze=false`, or the pipeline is off),
  `latest_inference` / `fetch` return nothing — always keep a graceful fallback.

## Reference example

The camera-agent (`examples/camera-agent`) uses both: its `camera_snapshot` tool
answers counts/presence from `snapshot_from_event` with no inference, and
`describe_camera` runs the VLM on `BestFrameClient`'s best frame (configured via
`bestframe_base_url`), falling back to a live grab when none is available.

## Zero-code path for detector apps: `consume_tier0`

Every `DetectorApp` can consume Tier-0 without new code. Set `consume_tier0: true`
in the app's config and the SDK bridges each Tier-0 event's `tracks` into
contract-shaped detections (`tier0_to_detections`) — your existing
`on_detections(camera_id, detections, event)` runs unchanged, with
`det["bbox"]` as the usual NormalizedBBox (computed from the event's `frame`
size) plus Tier-0 extras: `track_id`, `stationary`, `best`, and (0.18) `misses`,
`matched`, `since_match_s`.

It is **off by default** on purpose: an app also subscribed to a heavy adapter
(e.g. yolov8) would otherwise see the same object twice and double-alert. Turn
it on when Tier-0 *replaces* the heavy adapter for your app, or when you filter
by adapter in `on_detections`. When off, Tier-0 events are ignored **and not
counted** toward `/health` `events_seen` / `last_event_age_s`, so the
per-frame Tier-0 stream can never mask a stalled adapter.

## Lost tracks (0.18)

The pipeline does not drop a track the moment the detector fails to find it. It
keeps the track for about ten looks, at its last place, so a person who is
hidden for a moment keeps their id. Each track says where it stands:

| Field | Meaning |
|---|---|
| `matched` | The detector found this track in this frame. |
| `misses` | Looks in a row that did not find it. 0 when found, and 0 when the frame was not looked at (motion gating on a still scene). |
| `since_match_s` | Seconds since it was last found. |

An app that counts people, or times how long somebody stays, must leave out the
tracks that are lost, or a person who has walked out is "still there" for about
5 s at 2 frames a second:

```yaml
# config.yml — a Detector then never delivers a lost track to on_detections
lost_after_misses: 2
```

```python
from opennvr_app_sdk import seen_now, tier0_to_detections

detections = tier0_to_detections(payload, lost_after_misses=2)   # reading payloads yourself
detections = seen_now(detections)                                # or on detections in hand
```

It is unset by default, so an existing app receives every track as before. Use
2, not 1: one missed look is common for a person who is still there. A track
with no `misses` field (an older pipeline) is always kept.

Two related tools: `Tripwire(max_step=…)` refuses a crossing made by an id that
jumped from one person to another, and `MomentFrames` fetches the recording's
frame of a past moment for an evidence photo. The reasons and the measurements
are in [BUILDING_EFFICIENT_APPS.md](https://github.com/open-nvr/open-nvr/blob/main/docs/BUILDING_EFFICIENT_APPS.md), rule 11.
