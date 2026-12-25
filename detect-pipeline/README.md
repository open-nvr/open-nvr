# detect-pipeline (OpenNVR Tier-0)

Always-on, low-risk detection for [compute-gated inference](../docs/ARCHITECTURE.md#compute-gated-inference-tier-0--agentsapps).
Pulls a camera **substream from MediaMTX**, hardware-decodes it, and runs
`motion → region select → cheap detector → tracker → best-frame`. **Nothing is
gated here** (the gate + shadow mode are PR B); recording stays MediaMTX's job
and is never touched.

Ported CV logic (motion, region geometry, best-frame, tracker metric) is derived
from Frigate `6f80bcd19` (MIT) — see [`NOTICE`](NOTICE).

## Install

```bash
cd detect-pipeline
pip install -e .          # numpy + opencv-python-headless
```

## Run the tests

```bash
python -m pytest -q       # 92 unit/integration/smoke tests (real-ffmpeg tests run if ffmpeg present, else skip)
```

## Manual verification

Run the **real pipeline** on a video file (or RTSP URL) and eyeball an annotated
MP4 — motion boxes (yellow), detector regions (blue), tracked objects with IDs
(green), and a CALIBRATING banner while motion warms up.

```bash
# real object detection (YOLOv8 ONNX) — point at a model
python -m detect_pipeline --source people.mp4 --out annotated.mp4 --detector onnx --model yolov8n.onnx

# quick "is the whole chain alive?" on any clip with motion — no model, any OpenCV (default)
python -m detect_pipeline --source clip.mp4 --out annotated.mp4 --detector blob

# straight off a real OpenNVR-provisioned camera (production ffmpeg path,
# hwaccel decode, auto-probed resolution, bounded to 20s)
python -m detect_pipeline \
  --source "rtsp://<user>:<pass>@<camera-ip>:554/<substream-path>" \
  --out out.mp4 --detector onnx --model yolov8n.onnx --hwaccel vaapi --seconds 20
```

(`--detector hog` also works on **OpenCV 4.x only** — HOG was removed in OpenCV 5.)

### Against a real camera

`rtsp(s)://` sources use the **production ffmpeg FrameSource** (hardware decode,
TCP transport, auto-restart) — not OpenCV — so this run validates the real decode
path. Resolution is auto-probed with `ffprobe` (override with `--width/--height`).

Fastest first test — point at the **camera's own substream** directly
(plaintext, no TLS): use the camera's low-res RTSP URL (Dahua/CP-Plus
`subtype=1`, Hikvision/Uniview `…/N02`), with credentials in the URL.

For the **MediaMTX republish** (the production single-connection path): MediaMTX
serves operator RTSP as `rtsps://` on `127.0.0.1:8322` (localhost, basic auth,
TLS cert required) — run this on the OpenNVR host and pass the rtsps URL with
credentials.

Pick `--hwaccel` for the host: `vaapi` (Intel/AMD), `nvidia`, `qsv`, `rpi`,
`rkmpp`, `jetson`, or `cpu`.

It prints a summary, e.g.:

```
processed 300 frames @ 640x360 | detector=hog | unique tracks=4 | max concurrent=2 | wrote annotated.mp4
```

Open the annotated MP4 to confirm: motion only fires on real movement, the
detector runs on regions (not the whole frame), track IDs stay stable as objects
move, and the banner shows the detector standing down during lighting changes.

Detectors: `onnx` (YOLOv8/YOLO11 via cv2.dnn — the production default; pass
`--model yolov8n.onnx`), `yolox` (YOLOX family, Apache-2.0, via cv2.dnn or
ONNX Runtime), `rfdetr` (RF-DETR family via ONNX Runtime — see
"Candidate detectors & the eval harness" below), `hog` (people, no model
download; the CLI default for a zero-asset demo), `blob` (deterministic, for
smoke checks), `stub` (motion + regions only).

### OpenCV 5: real inference through the new DNN engine

CI runs the suite on OpenCV 4.x and 5.x with fake networks and downloads no
model. This smoke test closes the gap by hand: it loads the model **the way
the service does** (`OnnxYoloDetector(model_path=...)`, which lets OpenCV
pick the engine and probes the input size), reports which engine OpenCV
chose, and then runs the same model with `ENGINE_NEW` forced and checks the
two agree. On the Ultralytics `bus.jpg` it expects one bus filling most of
the frame and at least three people standing in front of it, so a run that
returns garbage boxes fails rather than passing on "five detections".

Use the model the stack actually ships, not a third-party export: take it
from the weights image (or from a running stack's
`/app/model_weights/yolo26n.onnx` in the `detect-pipeline` container).

```bash
mkdir -p /tmp/opennvr-smoke
id=$(docker create ghcr.io/open-nvr/yolov8-weights:v8.4.0-yolo26n)
docker cp "$id:/yolo26n.onnx" /tmp/opennvr-smoke/yolo26n.onnx && docker rm "$id"
curl -L https://ultralytics.com/images/bus.jpg -o /tmp/opennvr-smoke/bus.jpg
shasum -a 256 /tmp/opennvr-smoke/yolo26n.onnx
# dba0b5ef0ede2168afe7714ed558b7b22bc6d43a81ef5f14a2b8398baea0f182  (v8.4.0-yolo26n)
```

Run from the repository root with an OpenCV 5 environment:

```bash
uv run --project detect-pipeline python detect-pipeline/scripts/smoke_test_opencv5_engine.py \
  --model /tmp/opennvr-smoke/yolo26n.onnx --image /tmp/opennvr-smoke/bus.jpg
```

It prints the engine the service path got (`engine=new` is the pass
condition), both detection lists, and `PASS`; exit status 1 on any failed
check, and an exception with its traceback if OpenCV rejects the graph.
Last verified: OpenCV 5.0.0, `yolo26n.onnx` (v8.4.0-yolo26n), auto-selection
chose the new engine, five detections identical between auto and forced.
This is a runtime smoke test, not an accuracy benchmark.

## As an OpenNVR service (integrated)

Ships as the `detect-pipeline` container in `docker-compose.yml`. It's an
**additive consumer**: it discovers cameras from opennvr-core's existing internal
endpoint, pulls the **same MediaMTX tap** the camera-agent uses (OpenNVR stays
the owner of the single camera connection), runs Tier-0 per camera, and publishes
detections to the existing `opennvr.inference.tier0.<camera_id>.completed` NATS
subjects. It changes nothing about ingest, recording, or serving.

**On by default** in the full stack.
**Why is my CPU high? → check for a pinned stationary object, lower
`DETECT_FPS`, then configure the substream.** As of stationary-track
gating, an object that stops moving (parked car, person sitting still)
is re-verified every `DETECT_STATIONARY_INTERVAL`-th frame (default 10,
staggered per object; motion touching it re-checks immediately) instead
of feeding the detector every frame — an idle scene with parked objects
now costs decode+motion, not inference. If CPU is still high on a still
scene, look for perpetual motion sources: a camera-OSD timestamp burned
into the substream ticks every second and defeats motion gating — draw a
**motion mask** over it (Settings → Camera-Config → Masks), or turn the
overlay off in the camera.

**Masks** (`masks.py`). Two per-camera polygon kinds, drawn in core and
delivered in the camera listing as `motion_masks` / `object_masks`:

* a **motion mask** is ANDed into the thresholded difference image, so
  pixels under it never count as motion — the OSD clock, a tree in the
  wind, a road at the edge of the frame, a flag. The detector still sees
  the whole frame once something else moves (regions are cut from the
  full frame), so a person walking under a masked tree is still found.
* an **object mask** drops a detection whose bottom-centre (where the
  object stands) is inside it, before it can start a track — the TV
  screen, the poster, the cars parked across the street. Optionally for
  some labels only. Dropped detections count in
  `tier0_object_masked_total{camera}` so a mask that swallows real
  objects is visible.

The polygons are rasterised once per worker; a redrawn mask restarts the
camera's worker on the next reconcile tick. Same semantics as Frigate's
`motion.mask` and `objects.filters.<label>.mask`.

**Per-camera tuning** (`tuning.py`). The `DETECT_*` knobs below are one
value for the whole pipeline; core's per-camera detection settings
(Settings → Camera-Config → Detection, delivered as `detection` in the
camera listing) override them for one camera: `fps`, `motion_enabled`,
`motion_threshold`, `motion_contour_area`, `min_spawn_score`,
`stationary_interval`, and `object_filters` — per label, `min_area` /
`max_area` as fractions of the frame area (so the same numbers hold on
the substream and the main stream), `min_ratio` / `max_ratio` on
width÷height, and `min_score`. Filters run after NMS and the object mask;
what they drop counts in `tier0_object_filtered_total{camera}`. Absent =
inherit, so a camera with nothing set behaves exactly as before, and a
changed record restarts the worker like a mask change does. Same
semantics as Frigate's per-camera `detect.fps`, `motion.threshold`,
`motion.contour_area` and `objects.filters`.

**Worst case is bounded by design.** A cluttered scene (a desk of wires
and boards) once drove the field failure this section exists for: at
confidence 0.25 across all 80 COCO classes, yolov8n hallucinated
"kite"/"banana" phantoms that confirmed into 181 standing tracks, and
re-verifying that population cost ~30 s of detector per frame. Four
guards now keep the worst case flat regardless of scene content, each
with an env dial and a metric (never a silent cap):

* `DETECT_LABELS` (default `person,car,truck,bus,motorcycle,bicycle,cat,dog`)
  — only these classes are tracked; `all` restores every COCO class.
* `DETECT_CONF` (default `0.4`) — detector confidence floor, plus
  `DETECT_MIN_SPAWN_SCORE` (default `0.5`): it takes solid evidence to
  *create* a track, weaker evidence still *matches* one (Frigate-style
  hysteresis).
* `DETECT_MAX_REGIONS` (built-in default `8`; the compose file sets `4`,
  the qualcomm overlay `3` with `DETECT_FPS` `4`; `.env.example` leaves
  it empty so the flavour's default applies, a number there outranks
  every flavour) —
  hard per-frame budget of detector crops. Motion regions win slots first;
  track re-verifies round-robin the remainder across frames (skipped
  tracks coast, they don't age). Capped frames count on
  `tier0_regions_capped_total`.

  Size it to the host: each region is a full detector pass, and the frame
  budget is `1/DETECT_FPS` seconds. Configure more than the host sustains
  and the budget controller sheds regions at runtime ("detector regions
  cut to N" warnings) — coverage then rotates across frames, and a fast
  object can cross the frame while its patch isn't scanned. The same
  arithmetic holds on an NPU: on a Qualcomm Hexagon a crop is ~15 ms, and
  two busy cameras at 5 fps with 8 crops each (~80 inferences/s) pinned
  the device at 100 % by themselves (Ventuno Q, 2026-11-13); 3 crops at
  4 fps fitted beside the plate reader and the captioner, and that is
  the qualcomm overlay's default. A pinned
  count the hardware actually delivers gives every frame the same
  complete coverage; `4` is the CPU-only sweet spot (laptops,
  macOS/Windows Docker VMs). With `DETECT_HWACCEL` and/or
  `DETECT_ONNX_BACKEND=ort` on a GPU/NPU provider, raise it to `8`+ for
  deeper coverage of small and distant objects.
* `DETECT_MAX_TRACKS` (default `50`) + `DETECT_TRACK_TTL` (default
  `300` s) — a hard ceiling on live tracks, and a wall-clock TTL so a
  track that is never positively re-detected always drains (frame-based
  miss counting stalls exactly when the pipeline is overloaded). Refused
  spawns show on `tier0_track_spawns_dropped`.

**Second dial: lower `DETECT_FPS`.**
Detection runs on every analyzed frame (the gate skips alarms, not
inference), so pipeline CPU scales almost linearly with the per-camera
analysis rate — `DETECT_FPS`, default 2 on the CPU/GPU compose and 4 on the qualcomm overlay (5 is Frigate's default; 2 is the CPU-friendly setting that
behaves well on laptops and any macOS/Windows Docker install, where the
VM has no GPU). Servers with headroom — and especially `DETECT_HWACCEL`
hosts — can raise it to 5-10 for finer motion/track granularity and a
larger candidate pool for best-frame selection; dropping to 1 buys a
last bit of CPU back. An explicit per-camera `fps` from the discovery
endpoint still wins.

One counter-intuitive trade to know before raising it: track confirmation
needs `fps // 2` **consecutive** matched frames, so a higher rate also
raises the bar an object must clear to exist at all. At the default 2 that
is a single frame; at 10 it is five in a row, and one dropped frame from an
occlusion resets it. Brief visits therefore get *harder* to record as you
give the box more CPU — watch `tier0_visits_dropped_total{reason="too_short"}`
after a change.


**The substream does not cost you the evidence.** Since 0.1.11 the
pipeline detects on the substream and cuts its evidence from the main
stream: each track's best-frame crop, the scene behind it, the plate
candidates the OCR adapter reads and the Tier-1 escalations come from a
full-resolution main frame captured at the same moment as the detect
frame. The main decode runs only while something is in front of the
camera (first motion box or track → start; `DETECT_EVIDENCE_IDLE_AFTER`
quiet seconds → stop), and a main frame further than
`DETECT_EVIDENCE_MAX_SKEW_S` from the detect frame is refused in favour of
the detect frame's own crop, so a crop is never of the wrong moment.
`tier0_evidence_crops_total{source="main"|"detect"}` says which stream
each camera's evidence came from; `tier0_evidence_active` whether its main
decode is running. `DETECT_EVIDENCE_STREAM=detect` turns it off.
By default (`DETECT_EVIDENCE_DECODE=nokey`) the main decode takes only the
stream's keyframes — the same `-skip_frame nokey` adaptive idle uses —
measured at ~5 % of a core while active on a 960x1080 H.265 camera with a
1 s GOP, against ~27 % for `full`; the price is a crop up to half a GOP
(0.5–1 s on most cameras) from the detect frame, so the skew window is
widened to at least 2 s so the lookups still hit, and the rate stage is
left out so each keyframe comes through once, the moment it is decoded. `DETECT_EVIDENCE_DECODE=full`
decodes every main frame for a crop from the same instant — for cameras
with a long GOP, or where decode is free and exact timing matters. Two
guards keep a keyframe crop honest without that dial: the source measures
the camera's keyframe interval and, above `DETECT_EVIDENCE_NOKEY_MAX_GOP_S`
(2 s, with 15 % slack for a camera running a little under its nominal fps),
switches that camera to full decode on its own (`tier0_evidence_gop_seconds`,
`tier0_evidence_keyframes_only`); and every main crop is compared with the
detect crop of the same box before it is used (Pearson correlation of the
two, `DETECT_EVIDENCE_MATCH_MIN`, 0.5) — a keyframe old enough for the
subject to have moved on, or a sub-stream the camera crops to a different
field of view, fails it, the detect crop is kept and
`tier0_evidence_mismatch_total` counts the refusal (the AI Adapters page
flags a camera whose evidence is going low-res). The guard is measured,
not assumed: `tier0_evidence_refused_total{reason}` splits refusals into
`low_corr` (the crops do not look alike) and `flat_main` (the sub saw a
textured subject where the main shows a blank — a wall after the subject
left, which used to pass as undecidable), `tier0_evidence_match_score` is
the score of every attempt in tenths and `tier0_evidence_skew_seconds` the
time between the two frames, so a camera whose refusals are timing (low
scores only at large gaps) reads differently from one whose streams
disagree. `DETECT_EVIDENCE_DEBUG_DIR` dumps every attempt's crops and
numbers for `tools/evidence_guard_report.py`, which prints the outcome
split, the score and gap distributions, what each floor would refuse, and
a contact sheet of the pairs.

**Evidence of the moment, from the recording.** A keyframe-only decode
hands over each keyframe about one GOP late (measured on the Ventuno Q:
ffmpeg holds a frame in its output path and, with keyframes only, the
next keyframe is what pushes it out), so the nearest decoded keyframe is of
where a moving subject *was*, and the guard refused it 52 times out of 98
on a walking person. The recorder has the right frame: MediaMTX's playback
server serves a range ending about a second before now, as a decodable
clip that starts at a keyframe and ends exactly at the requested time. So
with `DETECT_EVIDENCE_PLAYBACK=true` (the default, when core offers a
`playback_url` beside the main tap) the tracker *asks* for evidence: when
a track's best crop improves it files a request with the detect frame's
time, box and crop; a thread per camera (`playback.py`) waits until the
recorder can serve that moment, fetches the clip around it, decodes it
once (at most a GOP, ~0.3 core-seconds on a Qualcomm box), scores the
frames nearest the moment with the same guard, and hands back the best.
A live track takes the crop (`tier0_evidence_crops_total{source="playback"}`);
a visit whose track has already ended is held up to
`DETECT_EVIDENCE_HOLD_S` (6 s: the recorder's freshness wait, the turn
behind the fetch interval and the decode add up to about 4 s) for it and
posted with the crop patched in; `tier0_evidence_visits_hold_expired_total`
counts holds that ran out. Per camera one fetch at a time and at least
`DETECT_EVIDENCE_FETCH_MIN_INTERVAL_S` apart (a newer best moment replaces
a queued one); per box `DETECT_EVIDENCE_FETCH_PARALLEL` decodes at once; a
request the budget cannot serve is dropped and the detect crop stands.
`tier0_evidence_fetch_total{outcome}`, `tier0_evidence_fetch_seconds_total`,
`tier0_evidence_decode_seconds_total` and `tier0_evidence_visits_held` say
what it costs; `tier0_evidence_visits_patched_total` (held visits that got
their crop) against `tier0_evidence_results_late_total` (crops that found
neither a track nor a held visit) says whether the hold is long enough.
The guard histograms and the debug dump carry a `source` (`keyframe` or
`playback`), so `tools/evidence_guard_report.py` compares the two paths on
the same walk-through. A detect frame's stamp is later than the recorder's clock for the same
picture by the sub path's own latency (measured 0.56 s on a CP Plus through
the Qualcomm box); the request subtracts `DETECT_EVIDENCE_STAMP_LEAD_S`
(0.5 s) and each camera then calibrates its own lead from the frames it
accepts (`tier0_evidence_stamp_lead_seconds`). The keyframe source stays as
the synchronous fallback. (For comparison: Frigate
takes snapshots from the detect stream and never decodes the record
stream; ZoneMinder offers the same keyframes-only decoding as its
CPU-saving mode.) Core
offers the main tap as `evidence_url` beside a sub `frame_url` (the
`-sub` MediaMTX path), so this needs nothing but a stored substream URL.
If the sub tap cannot be opened at all (the camera's second stream
disabled, the path not yet served), the worker detects on the main
stream and warns, rather than retrying the sub forever with no detection.

The honest cost model: an idle camera pays only its sub decode; a camera
with something in front of it pays the main decode for as long as that
lasts, plus the sub. A camera that is never quiet (a busy road) therefore
costs what it did on the main stream, plus a few percent — measured on a
Ventuno Q with a 1114x720 clip: 3 % of a core for the 558x360 sub, 28-34 %
for the main decode while active, the same 28-34 % the main stream cost
before. The saving is on every camera that is quiet most of the day,
which is most cameras.

**Third dial: configure the substream.** Tier-0 decodes each
camera's *substream* (a low-res second stream every mainstream camera
provides). If a camera has no substream configured, Tier-0 falls back to
decoding the full main stream — that is the difference between ~0.3 and ~2
CPU cores per camera, and decode (not detection) is where the cost lives.
The service warns per camera at startup and exposes
`tier0_mainstream_fallback{camera=...}` on `/metrics` whenever it is on the
expensive path. Fix: set the camera's substream URL in OpenNVR (Camera
settings), or lower the main stream's resolution.

**Fourth dial: skip frames inside the decoder (`DETECT_DECODE_SKIP`).**
Even with the substream and a low `DETECT_FPS`, the decoder still
decompresses the camera's FULL frame rate — the rate stage drops frames
*after* they're decoded. `-skip_frame` moves the drop into the decoder so
skipped frames are never decompressed at all. The default is `nonref` —
skip frames that no other frame references — because it is provably
lossless: a dropped frame is by definition one nothing depends on, and the
analyzed rate stays far above `DETECT_FPS`. It saves wherever the stream
carries such frames and costs nothing where it doesn't (many IP cameras
encode without B-frames, so there may be nothing to skip — check with
ffprobe). Deeper cuts are opt-in: `bidir` drops ALL B-frames (can artifact
on the rare b-pyramid stream that uses B-frames as references), and
`nokey` decodes keyframes only — roughly one frame per GOP (usually
0.5-1 fps), cutting decode cost by about the GOP length, with real
motion/track granularity becoming the keyframe rate: plenty for presence
alarms and counting, coarse for fast-moving events. Each keyframe reaches
detection once, as soon as it is decoded; the gaps are not padded with
copies. `none` restores full decode.

The rate stage (`DETECT_FPS`) has a frame due every `1/fps` of stream time
and passes the first frame at or just before each due time at once (up to
a quarter interval early, so a camera running at exactly `DETECT_FPS`
keeps every frame whatever its timestamps' jitter). A camera slower than
`DETECT_FPS` passes at its own rate; nothing is repeated. ffmpeg's `fps` filter, used before 2026-12, held
every frame until the next one arrived: frames are stamped with the wall
clock on arrival and apps read the recording at that stamp, so each
looked-up picture came from after the moment detected (0.12 s at 2 fps on
a 15 fps camera, a whole GOP on a keyframe-only decode).

**Fifth dial: decoder threads (`DETECT_DECODE_THREADS`, default 2).**
ffmpeg's auto default spawns up to 16 frame threads *per camera* — pure
scheduling overhead on substream-sized video, multiplied across the fleet
(Frigate pins 2 for the same reason). Thread count never changes decoded
output, so the cap is lossless; `0` restores ffmpeg auto for a single
high-res camera on a big machine.

**Opt-in extra: `DETECT_DECODE_FAST=true`** skips the h264/h265 in-loop
deblocking filter (`-skip_loop_filter all -flags2 fast`) — worth ~10-20%
of software-decode CPU. Deblocking exists for viewing quality; detection
is robust to the blockiness, but decoded pixels drift slightly from the
encoder between keyframes, so it's not bit-exact and stays off by
default. CPU decode only (hardware decoders deblock in silicon for free).

**The free lever is in the camera.** Decode cost scales with the
*source* frame rate before any of these dials apply: a substream encoded
at 25 fps costs 5× the decode of the same substream at 5 fps, and Tier-0
analyzes `DETECT_FPS` (5) either way. Most cameras let you set the
substream to 5-10 fps and a ~1-2 s keyframe interval in their encode
settings — do that first; it's the cheapest CPU you'll ever save.

**Sixth dial: adaptive decode (`DETECT_DECODE_IDLE`, default `nokey`).**
The pattern Blue Iris ships as "limit decoding unless required", ON by
default: a camera whose scene is quiet decodes ONLY keyframes (~one frame
per GOP) — near-zero cost — while motion is still watched at that rate.
The first motion box or live track flips the camera back to full decode by
respawning its ffmpeg against the local MediaMTX republish (no backoff,
but budget 2-6s end to end: a GOP to notice, process teardown, a fresh RTSP
handshake, then a wait for the next keyframe); after `DETECT_DECODE_IDLE_AFTER` quiet seconds (default 60) it
idles again. `tier0_decode_idle{camera=...}` on `/metrics` shows who is
idling. Recording is unaffected — the full main stream is always recorded;
this shapes only what the detector looks at. The trade the default accepts:
the detector's reaction to a brand-new event on a quiet scene can lag up to
one GOP (~1-2 s), and an event briefer than the keyframe interval can pass
undetected while idle (it is still in the recording). Set
`DETECT_DECODE_IDLE=none` for always-full decode when sub-second detector
reaction matters more than CPU.

Per camera and for a while, an app can ask for the same: a **stay-active
lease** (`PUT /internal/app/cameras/{id}/stay-active`, core's listing
then says `stay_active: true`). Attendly takes one on a room's camera
for each class, because students sit still and an idling camera missed
their faces for minutes. While it holds, the camera never idles, and a
person the face route has not named after its attempts gets a crop of
the current frame tried every 6 s (`FACE_RETRY_EVERY_S`) while in view
— their best crop does not improve when they merely look up. The lease
starting or ending restarts the camera's worker on the next reconcile
tick.

## Candidate detectors & the eval harness

YOLOv8n is the shipped default, but the detector rides a seam — and the
ROADMAP names candidates (RF-DETR nano first). Two pieces make trying one a
measured decision instead of vibes:

**The `rfdetr` detector.** RF-DETR's NMS-free DETR head is implemented
behind `DETECT_DETECTOR=rfdetr`: ImageNet-normalized RGB input, `dets`
(cxcywh, normalized) + `labels` (logits → sigmoid → top-k) outputs, COCO-91
class mapping. Transformer exports exceed cv2.dnn's operator coverage, so
this family defaults to the `ort` backend (`DETECT_ONNX_BACKEND=auto`
resolves per family; an explicit `cvdnn` is attempted and falls back to
`ort` automatically). Weights are never vendored — export locally:

```bash
pip install rfdetr onnxruntime
python -c "from rfdetr import RFDETRNano; RFDETRNano().export()"   # → onnx file
# .env
DETECT_DETECTOR=rfdetr
DETECT_ONNX_MODEL=/app/model_weights/rfdetr-nano.onnx   # mount it into the volume
DETECT_ONNX_INPUT=384                                   # the variant's resolution
```

**Detector profiles.** `DETECT_PROFILE` chooses the detector with one
setting. It picks a measured model for the hardware the image was built for
and sets that model's file, input size, confidence floor, backend and
provider together, so they cannot disagree:

| `DETECT_PROFILE` | Qualcomm NPU image | CPU and other images |
| --- | --- | --- |
| `auto` | YOLOX-m 8-bit up to 12 cameras, YOLOX-s 8-bit beyond; YOLO26n when neither is installed | YOLOX-tiny; YOLO26n when it is not installed |
| `accurate` | YOLOX-m 8-bit | YOLOX-tiny |
| `fast` | YOLOX-s 8-bit (about 60 % of the NPU time) | YOLOX-tiny |
| `classic` | YOLO26n | YOLO26n |
| `aerial` | YOLO26n trained on drone footage (below) | the same |
| `aerial-yolox` | YOLOX-s trained on the same footage (below): its 8-bit build compiled for the NPU where that is installed, the float model otherwise | YOLOX-s trained on the same footage |
| `seabed` | YOLOX-s trained on underwater ROV footage (below): its 8-bit build compiled for the NPU where that is installed, the float model otherwise | YOLOX-s trained on underwater ROV footage |
| `pool` | YOLOX-s trained on swimming pools seen from above (below) | the same |
| `pool-underwater` | YOLOX-s trained on one pool filmed from under the water (below) | the same |
| `pool-distress` | YOLOX-s trained on pools seen from many cameras, over and under the water (below) | the same |
| `manual` | the `DETECT_*` settings as written | the same |
| *(empty)* | `auto`, unless a detector was chosen by hand (below) | CPU image: `auto`, unless a detector was chosen by hand. Intel image: `manual` |

**`auto` and the camera count.** When the detector starts it asks core how
many cameras are analysed and takes the first model measured to hold that
many. The lines come from a Ventuno Q with every camera busy at once
(4 frames a second, 3 crops a frame): YOLOX-m held 16 and is used up to 12,
YOLOX-s held 20, the most that was tried, and is used beyond. Real cameras
are quiet most of the time, so these are cautious. Past 20 `auto` stays on
YOLOX-s and says the count is beyond what was measured. The model is chosen
once, at start, and never swapped under a running system: when cameras are
added or removed across a line, the log names the model `auto` would now
run and a restart of the detector makes the change. If core does not answer
within half a minute, the choice is made without a count.

**When the box does not keep up.** Each camera already warns in the log
when a quarter of its decoded frames were never detected on. The same
counts are judged for the whole box (`overload.py`): when that share is
reached across all cameras in 8 of the last 10 whole minutes, the box is
called overloaded. What happens then depends on the profile:

- On a fixed profile nothing is changed. The log and the AI page say so
  and, when a model measured faster is installed, name the profile that
  runs it (one click on the page).
- On `auto` the detector steps down to that faster model. It records the
  step with core, leaves cleanly and is started again on the faster model.
  The page shows the step with its date and reason, and "Go back to the
  more accurate model" takes it back. Until then `auto` starts from the
  faster model. If the step cannot be recorded with core it is not made.

A faster model is only offered, or stepped to, when the detector accounts
for at least half of the time spent on frames; otherwise the notice says
the time goes elsewhere and that fewer cameras or a lower rate would help.
"Faster" means measured faster on the same hardware, so on Qualcomm the
only step is YOLOX-m to YOLOX-s, and there is none on CPU yet. One camera
that cannot keep up among many that can does not count as the box. The
overload is called off when 2 or fewer of the last 10 minutes are over.

**One camera on another model.** A camera's detection settings (Settings,
Detection) have a Detection model field: Accurate, Fast, Classic, Aerial,
Aerial (YOLOX-s), Seabed, Pool or Pool underwater, or empty for the model the system runs. `auto` is not offered per camera,
because it chooses by the size of the whole fleet. The extra model is
loaded the first time a camera asks for it and shared by every camera that
asks for the same one (`camera_models.py`); the camera's worker restarts
on the next tick, like any other change to its settings.

- A camera that chooses the model the system already runs gets the
  system's detector. A model is never loaded twice.
- A choice this box cannot run (another chip, the file missing or changed,
  or the model did not load) leaves the camera on the system's detector.
  The reason is in the log and on the AI page. The answer is kept until the
  detector restarts, so after installing a missing model, restart it.
- A model, once loaded, stays loaded until the detector restarts, even
  after the last camera that chose it goes back to the system's. On a
  Ventuno Q, three extra models took the detector's NPU memory from 83 to
  354 MiB and its own memory from 0.2 to 1.0 GB, and all of it stayed.
  The log says so when the last camera leaves a model, `/detector` lists
  such models under `idle_models`, and the AI page shows them. Restart
  the detector to get the memory back (`docker compose restart
  detect-pipeline`; detection pauses for up to a minute). They are not
  unloaded while it runs because a model released on the Qualcomm NPU can
  leave buffers behind in the kernel.
- Each extra model takes memory and shares the same compute. `/detector`
  lists the cameras with their own model under `camera_models`. Measured
  on a Ventuno Q with one camera on YOLOX-m (8-bit): its detector call
  took 35 ms alone and 52 to 63 ms while a second camera ran a 1280-pixel
  model (115 to 140 ms a call); both cameras kept 4 frames a second.
- The camera-count lines of `auto` and the overload verdict above are
  about the whole box and do not look at which camera runs which model. A
  step down by `auto` moves only the cameras without a choice of their own.

**The aerial model.** The stock models learned from photos taken at eye
level. Seen from a drone, a car is a small rectangle from above and they
find nothing, or call it something else (bushes came out as "broccoli" on a
survey clip). `aerial` runs a YOLO26n fine-tuned on footage from drones, for
a camera that looks down: a drone's video feed, or a mast over a car park
or a harbour. `auto` never chooses it; it is a model for another view, not
a better one. It is usually a camera's own choice. `DETECT_PROFILE=aerial`
runs it for the whole box.

| | |
| --- | --- |
| File | `aerial-26n-1280.onnx` in the weights volume (`DETECT_WEIGHTS_DIR`), checked against its SHA-256 |
| Input | 1280 pixels: objects seen from above are small |
| Floor | 0.35 (best mean F1 on the validation split) |
| Classes | `person`, `car`, `truck`, `bus`, `motorcycle`, `vehicle`, `boat`, `jetski`, `life_saving`, `buoy` |
| Validation | mAP50 0.846, mAP50-95 0.579 (1,765 images: 218 UAV-OBB, 1,547 SeaDronesSee) |
| Training | from the COCO YOLO26n weights, 73 epochs (early stop), 1280 px, seed 0, Ultralytics 8.4.200 |

Per class (mAP50 on validation): boat 0.97, truck 0.99, bus 0.93, car 0.93,
buoy 0.92, jetski 0.88, vehicle 0.83, person 0.81, motorcycle 0.70,
life_saving 0.51. How far to trust these:

- UAV-OBB's images are frames of a few videos (roads in India), so its
  validation frames resemble its training frames. Its numbers are likely
  higher than on footage the model has never seen.
- `motorcycle` is UAV-OBB's "bike" class, mostly motorbikes on these roads;
  `vehicle` is its "other vehicle" (auto-rickshaws and the like); its
  "taxi" class is counted as `car`.
- Life-saving gear (rings, vests) is found less than half the time.
- Not yet timed through this pipeline on a labelled clip, so the catalogue
  carries no measured numbers for it and the AI page shows none.

The model's own class names travel with the profile
(`DETECT_ONNX_LABELS`), because the detector otherwise reads every model's
classes as COCO's 80: with them, class 1 would come out as "bicycle". The
detector says once in the log when a model's class count does not match the
names it was given. The tracked classes are still `DETECT_LABELS` (default
`person,car,truck,bus,motorcycle,bicycle,cat,dog`) or the camera's own
assignment: add `boat`, `jetski`, `life_saving`, `buoy` there for a camera
over water.

**Built on YOLOX: `aerial-yolox`.** The same job, data, split and
classes, fine-tuned from Megvii's COCO YOLOX-s weights instead of
Ultralytics' YOLO26n. No part of it comes from Ultralytics, so its licence
is OpenNVR's to give: AGPL-3.0-or-later, or a commercial licence from us
for a product that cannot ship AGPL (see "Licence of our own models"
below). Both
models were scored by one script (pycocotools, up to 300 boxes an image) on
the same images; the table's YOLO26n numbers are from that script, so they
differ a little from Ultralytics' own above:

| | `aerial` (YOLO26n) | `aerial-yolox` (YOLOX-s) |
| --- | --- | --- |
| Validation mAP50 / mAP50-95 | 0.816 / 0.567 | 0.836 / 0.568 |
| Test mAP50 / mAP50-95 (16 UAV-OBB images) | 0.854 / 0.657 | 0.865 / 0.640 |
| Floor (best mean F1 on validation) | 0.35 | 0.45 |
| File | `aerial-26n-1280.onnx`, 10 MB | `aerial-yolox-s-1280.onnx`, 36 MB |
| Training | 73 epochs, Ultralytics 8.4.200 | 60 epochs (the last 10 without mosaic), YOLOX at 6ddff48 |

YOLOX-s finds more people (mAP50 0.81 against 0.80), jetskis (0.89 against
0.87) and life-saving gear (0.57 against 0.47), and about as many cars and
trucks; buses a little less (0.90 against 0.91). Its floor is higher
because YOLOX scores objectness times class. It is read as the `yolox`
family: BGR, 0 to 255, its own class names, the decode done here.

The file is a release asset:
<https://github.com/open-nvr/ai-adapter/releases/download/aerial-detection-v1.1.0/aerial-yolox-s-1280.onnx>
(35.8 MB; SHA-256 `a6fbb222…94d3570`, the full value is in `profiles.py`).
It ships in the aerial weights image beside the YOLO26n file ("Installing
it" below) and is checked against its SHA-256 like the others.

**`aerial-yolox` on the Qualcomm NPU.** The float model runs on the NPU as
it is. An 8-bit build compiled for the QCS8275 is about two and a half
times faster. Measured on a Ventuno Q through this detector, one whole
1080p frame a call at 1280, 60 frames of drone footage, the NPU shared with
a running stack:

| | Float | 8-bit, compiled |
| --- | --- | --- |
| NPU time a frame, back-to-back | 45.8 ms | 18.5 ms |
| NPU time a frame, paced at 4 fps | 47.0 ms | 24.8 ms |
| Load | 5.9 s | 0.3 s |
| Validation mAP50 / mAP50-95, on the board | 0.836 / 0.568 (on a CPU) | 0.825 / 0.537 |

On those 60 frames the 8-bit build found 99.3 % of what the float model
found. It loses a little on how tightly the boxes fit (mAP50-95), not on
what it finds.

The profile names both builds and runs the first one the box can run: the
8-bit build when its two files are installed, pass their checksums and the
chip is a QCS8275, the float model otherwise, and the log says which and
why. Both have the same class names, floor and input size, so a camera's
settings fit either. **The compiled build is not published yet.** A site
that makes its own with the recipe in `models/README.md` ("The aerial
model") puts `model.onnx` and `model.bin` in
`aerial-yolox-s-qcs8275/w8a8/` under the weights volume or under
`models/`. A build from a different calibration set has different
checksums and is refused: select it by hand with `DETECT_PROFILE=manual`.

**The seabed model.** `seabed` runs a YOLOX-s fine-tuned on underwater
footage from small ROVs, for a vehicle's camera that looks at the seabed.
It names litter by item and material (`bottle_plastic`, `can_metal`, 27
classes), six kinds of animal, plants, and the vehicle's own parts (the
`rov_` classes: its tether is not a cable on the seabed). Like the aerial
models it is never chosen by `auto` and is usually a camera's own choice.
The Seabed Survey example app (`examples/seabed-survey`) turns its
detections into a litter survey per dive.

It is a first model, good for trying the whole path, not for a survey
anyone will rely on:

| | |
| --- | --- |
| File | `seabed-yolox-s-1280.onnx` in the weights volume (`DETECT_WEIGHTS_DIR`), checked against its SHA-256 |
| Input | 1280 pixels |
| Floor | 0.4 (best mean F1 on the validation and on the test split) |
| Classes | 40, the SeaClear data set's own names; the list is in `profiles.py` |
| Validation | mAP50 0.490, mAP50-95 0.328 (862 images) |
| Test | mAP50 0.413, mAP50-95 0.278 (856 images) |
| Training | from Megvii's COCO YOLOX-s weights, 60 epochs (the last 10 without mosaic), 1280 px, YOLOX at 6ddff48 |

- Each recording was split by time (first 80 % training, next 10 %
  validation, last 10 % test). The test number is the one to expect on
  water the model has not seen, or lower at a new site.
- Plastic bags and fish are not found (mAP50 0.00 and 0.02 on test) and
  plastic bottles about one time in five. Tyres, urchins, cans and glass
  bottles are found most of the time (0.84, 0.80, 0.64, 0.60).
- Twelve classes have fewer than 60 training images, and four have no
  box in either scored split.
- The footage is from five sites (four in Croatia, and Marseille). Not
  tried on other water. The catalogue carries no camera count for it: it
  has been timed on one camera only (below).
- Data: SeaClear Marine Debris Dataset, CC BY 4.0 (TU Delft and the
  SeaClear project, doi:10.4121/4f1dff25-e157-4399-a5d4-478055461689).
- Licence of the weights: AGPL-3.0-or-later, or a commercial licence from
  OpenNVR (see "Licence of our own models" below).

**Licence of our own models.** Six detectors here were trained by
OpenNVR, and their weights carry these terms:

| Model | Built on | Licence of the weights |
| --- | --- | --- |
| `aerial` (YOLO26n) | Ultralytics YOLO26n, AGPL-3.0 | AGPL-3.0. A commercial licence for it is Ultralytics' to give, not ours |
| `aerial-yolox` (YOLOX-s), float and compiled | Megvii YOLOX-s, Apache-2.0 | AGPL-3.0-or-later, Copyright (c) 2026 OpenNVR. A commercial licence is available from us |
| `seabed` (YOLOX-s), float and compiled | Megvii YOLOX-s, Apache-2.0 | AGPL-3.0-or-later, Copyright (c) 2026 OpenNVR. A commercial licence is available from us |
| `pool` (YOLOX-s) | Megvii YOLOX-s, Apache-2.0 | AGPL-3.0-or-later, Copyright (c) 2026 OpenNVR. A commercial licence is available from us |
| `pool-underwater` (YOLOX-s) | Megvii YOLOX-s, Apache-2.0 | AGPL-3.0-or-later, Copyright (c) 2026 OpenNVR. A commercial licence is available from us |
| `pool-distress` (YOLOX-s) | Megvii YOLOX-s, Apache-2.0 | AGPL-3.0-or-later, Copyright (c) 2026 OpenNVR. A commercial licence is available from us |

For a commercial licence write to contact@opennvr.org. The stock YOLOX
models (`accurate`, `fast`, and YOLOX-tiny on a CPU) are Megvii's weights,
unchanged or only quantised, and stay Apache-2.0. Megvii's notice and the
data credits travel with every file (`NOTICE`).

The tracked classes are still `DETECT_LABELS` or the camera's own
assignment, and none of the seabed names are in the default: add the ones
to track there, or select the camera for an app that declares them. The
file is a release asset of `open-nvr/ai-adapter`
(`seabed-detection-v1.0.0`, `seabed-yolox-s-1280.onnx`, 35.8 MB; the
SHA-256 is in `profiles.py`). It is not in a weights image yet: copy it
into the weights volume the way the offline step below shows, and restart
the detector.

**The pool model.** The stock models find few people in a pool seen from
above: a body lying in the water, half of it under the surface, is not the
standing person they learned. `pool` runs a YOLOX-s fine-tuned on pools
filmed from above, for a camera over a swimming pool. Its classes are
`swimmer` (a body at the surface), `swimmer_under` (a body under the
surface), `head` (a cap or head above the water) and `umpire` (the data
set's referee in the water, a person in the water like any other). Like
the aerial and seabed models it is never chosen by `auto` and is usually a
camera's own choice.

It is a first model, good for trying the whole path, not for watching
swimmers:

| | |
| --- | --- |
| File | `pool-yolox-s-640.onnx` in the weights volume (`DETECT_WEIGHTS_DIR`), checked against its SHA-256 |
| Input | 640 pixels |
| Floor | 0.4 |
| Classes | 4: `swimmer`, `swimmer_under`, `head`, `umpire` |
| People in the water found, view straight down | 1,100 of 1,271 (87 %), 90 % of its boxes right; under the surface 164 of 216 |
| People in the water found, angled view | 419 of 510 (82 %), 86 % of its boxes right; under the surface 57 of 92 |
| The stock YOLOX-s on the same images, at 0.25 | 166 of 1,271 and 6 of 510 |
| Training | from Megvii's COCO YOLOX-s weights, 100 epochs (the last 15 without mosaic), 640 px, YOLOX at 6ddff48 |

- Found means a box of any of the three body classes over a labelled
  person at IoU 0.5, on videos and venues kept out of training (8 drone
  videos, 4 venues), through this pipeline's detector class on whole
  images. Heads are not counted.
- Surface or under is the weak part. Of the people labelled under the
  surface, the model says `swimmer_under` for 128 of 216 from straight
  above and 30 of 92 from an angle; the rest are missed or called
  `swimmer`. Of the people at the surface it calls 45 of 836 and 8 of 362
  `swimmer_under`. A timer built on this class needs footage of the pool
  it watches.
- The data is 946 images: a drone straight above games of underwater
  hockey, and lane races filmed from the stands. No leisure pool, wave
  pool, slide, crowd, child or float is in it, and no ordinary CCTV camera.
  Expect less at a new site until footage from it has been added.
- The images were stretched to a square before labelling, so people in
  them are narrower than a camera shows them.
- Not yet run through this pipeline's motion crops, and not timed on a CPU
  or an NPU, so the catalogue carries no measured numbers for it.
- Data: the "aerial pool" set of Roboflow 100, published as CC BY 4.0
  (Ciaglia et al., arXiv:2211.13523). Its race images come from Swimm400
  (Jacquelin, Vuillemot and Duffner, 2021).
- Licence of the weights: AGPL-3.0-or-later, or a commercial licence from
  OpenNVR (see "Licence of our own models" above).

The tracked classes are still `DETECT_LABELS` or the camera's own
assignment, and none of the pool names are in the default: add the ones to
track there, or select the camera for an app that declares them. The file
is not a public download: `pool-yolox-s-640.onnx` (35.8 MB; the SHA-256
is in `profiles.py`) comes with the Splashwise app, whose installation
copies it into the weights volume. Without the file the profile reports
the model as not installed and the camera stays on the system's model.

**The underwater pool model.** `pool-underwater` is for a camera fixed
under the water of a pool, looking along it. It runs a YOLOX-s fine-tuned
on one such recording and names the person it finds by what they are
doing: `swimming`, `struggling` or `drowning`. Like the other models of
their own it is never chosen by `auto` and is a camera's own choice.

It is a first model, good for trying the whole path. **It is not a
drowning detector**, and nothing should act on one frame of it:

| | |
| --- | --- |
| File | `pool-underwater-yolox-s-640.onnx` in the weights volume (`DETECT_WEIGHTS_DIR`), checked against its SHA-256 |
| Input | 640 pixels |
| Floor | 0.3 |
| Classes | 3: `swimming`, `struggling`, `drowning` |
| Later frames of the same recording, AP50 | validation part 0.860, test part 0.771 |
| The same, by class, test part | `swimming` 0.815, `struggling` 0.954, `drowning` 0.545 |
| Named right, through this pipeline's detector, validation part | `swimming` 251 of 251, `struggling` 251 of 251, `drowning` 133 of 251 |
| The same, test part | `swimming` 266 of 266, `struggling` 235 of 266, `drowning` 78 of 266 |
| Training | from Megvii's COCO YOLOX-s weights, 12 epochs (the last 2 without mosaic), 640 px, YOLOX at 6ddff48 |

- **One pool, one session.** The data is 5,613 frames of one pool, with
  one person in each, staged with a lifeguard present. The frames kept
  for scoring are later stretches of the same recording (split by time,
  30 frames dropped between the parts), so the scores above say nothing
  about another pool, camera, light or person. `struggling` is a single
  stretch of 62 seconds.
- **`drowning` is mostly called `swimming`.** Of the frames labelled
  `drowning` the model names 133 of 251 so on the validation part and 78
  of 266 on the test part; the rest it calls `swimming` (117 and 188). It
  finds the person in all but one of those frames: the name is what is
  wrong. No frame labelled `swimming` was named anything else. A person
  treading water is labelled `swimming` in this data. Named right means a
  box over the labelled person at IoU 0.5 with the right name, on whole
  frames at the 0.3 floor; 34 and 154 further boxes were drawn.
- **A second model, trained with pictures from many other videos, found
  36 % of the people in trouble on videos it had not seen.** Expect far
  less than the table at a new pool until footage from it has been added.
- An app that uses these names should hold them over time. Splashwise
  alerts only when one body has been named `struggling` or `drowning` on
  most sightings across some seconds.
- Not run through this pipeline's motion crops, and not timed on a CPU
  or an NPU, so the catalogue carries no measured numbers for it.
- Data: the Underwater Drowning Detection Dataset (Alzaabi, Alzaabi and
  Kohail, Zayed University; Figshare, doi:10.6084/m9.figshare.29497235),
  published as CC BY 4.0.
- Licence of the weights: AGPL-3.0-or-later, or a commercial licence from
  OpenNVR (see "Licence of our own models" above).

The tracked classes are still `DETECT_LABELS` or the camera's own
assignment, and none of these names are in the default: add them there,
or select the camera for an app that declares them. The file is not a
public download: `pool-underwater-yolox-s-640.onnx` (35.8 MB; the SHA-256
is in `profiles.py`) comes with the Splashwise app. Without the file the
profile reports the model as not installed and the camera stays on the
system's model.

**The pool distress model.** `pool-distress` is for a pool camera of any
kind, over the water or under it. It runs a YOLOX-s that names the person
it finds `swimming` or `distress`. Like the other models of their own it
is never chosen by `auto` and is a camera's own choice.

It is a first model, good for trying the whole path. **It is not a
drowning detector**: on videos it had not seen it names about one person
in trouble in three, and nothing should act on one frame of it.

| | |
| --- | --- |
| File | `pool-distress-yolox-s-640.onnx` in the weights volume (`DETECT_WEIGHTS_DIR`), checked against its SHA-256 |
| Input | 640 pixels |
| Floor | 0.3 |
| Classes | 2: `swimming`, `distress` |
| Videos kept out of training (232 pictures), AP50 | 0.471: `swimming` 0.429, `distress` 0.513 |
| Named right on those, through this pipeline's detector | `distress` 59 of 167 (34 more found but called `swimming`), `swimming` 115 of 215 (7 more called `distress`) |
| The underwater pool's test part (798 frames), AP50 | 0.852 |
| Named right on those, through this pipeline's detector | `swimming` 266 of 266, `distress` 266 of 532 (the other 266 called `swimming`) |
| Training | from Megvii's COCO YOLOX-s weights, 15 epochs, 640 px, YOLOX at 6ddff48 |

- **Unseen videos are the number to read.** The pictures from many
  videos were split by source video, so the 232 above come from videos
  the model never saw. There it draws a box over 93 of the 167 people
  labelled in trouble and names 59 of them `distress`; it draws 113
  boxes over no labelled person, 9 of them named `distress`. Named right
  means a box over the labelled person at IoU 0.5 with the right name,
  on whole pictures at the 0.3 floor.
- **On the underwater pool it is no better than `pool-underwater`.**
  That pool's frames are in its training too, and on the test part it
  names half of the people in trouble `swimming` (the model of that pool
  alone names 313 of the same 532 `struggling` or `drowning`).
- **A person treading water or standing is labelled `swimming`** in
  part of this data, and play is labelled either way. Expect alerts on
  play and misses of real trouble until footage of the pool in question
  has been added.
- An app that uses these names should hold them over time. Splashwise
  alerts only when one body has been named in trouble on most sightings
  across some seconds.
- Not run through this pipeline's motion crops, and not timed on a CPU
  or an NPU, so the catalogue carries no measured numbers for it.
- Data: the Underwater Drowning Detection Dataset (Alzaabi, Alzaabi and
  Kohail, Zayed University; Figshare, doi:10.6084/m9.figshare.29497235),
  published as CC BY 4.0, 1,941 of its frames in training; and the
  "Drowning Detect" set (Roboflow Universe, uploader mibugi, published
  as CC BY 4.0), re-split by source video, 1,523 pictures in training. Many of the second set's
  pictures are frames of videos found on the web whose own terms the
  set does not state, which is why the file is not a public download.
- Licence of the weights: AGPL-3.0-or-later, or a commercial licence from
  OpenNVR (see "Licence of our own models" above).

The file, `pool-distress-yolox-s-640.onnx` (35.8 MB; the SHA-256 is in
`profiles.py`), comes with the Splashwise app, as the underwater one
does. Without it the profile reports the model as not installed and the
camera stays on the system's model.

**`seabed` on the Qualcomm NPU.** The float model runs on the NPU as it
is. An 8-bit build compiled for the QCS8275, made the way the aerial one
is, takes about half the time in the running detector. Measured on a
Ventuno Q in a running stack, the test camera playing a 1080p ROV clip
with its motion gate off, a second camera on YOLOX-m throughout:

| | Float | 8-bit, compiled |
| --- | --- | --- |
| Detector call, nothing tracked (one whole frame) | 61 ms | 30.5 ms |
| Detector call, objects tracked (up to three regions) | about 140 ms | 57 ms |
| Frames a second, the seabed camera | 3.8 to 4.0 | 3.8 to 3.9 |
| NPU memory, both models loaded | 157 MiB | 117 MiB |
| Load | 5.5 s | 0.24 s |
| One whole frame through the detector class, back-to-back | 48.7 ms | 17.9 ms |
| Model call alone, back-to-back | not measured | 11.9 ms |

The second camera held about 4 frames a second in every run. The float
figure with objects tracked is from an earlier run of the same clip.

What it finds, scored on the labelled splits (the float model on a CPU,
the 8-bit build on the board):

| | Float | 8-bit, compiled |
| --- | --- | --- |
| Validation mAP50 / mAP50-95 (862 images) | 0.490 / 0.328 | 0.476 / 0.302 |
| Test mAP50 / mAP50-95 (856 images) | 0.413 / 0.278 | 0.397 / 0.260 |
| Validation, at the 0.4 floor: mean F1 / precision / recall | 0.531 / 0.625 / 0.462 | 0.514 / 0.626 / 0.435 |
| Test, at the 0.4 floor: mean F1 / precision / recall | 0.479 / 0.604 / 0.396 | 0.460 / 0.580 / 0.381 |

- The 8-bit build keeps the 0.4 floor. Its mean F1 is flat from 0.3 to
  0.45 (0.510 to 0.514 on validation), so no other floor is better.
- It loses about 6 % of the float model's recall on validation and 4 % on
  test.
- On 60 frames of the unlabelled clip it made 370 detections against 474
  for the float model and matched 70.7 % of them (same class, IoU 0.5);
  90.5 % of its own matched one of the float model's. Lowering its floor
  does not close that gap (79 % at 0.25, with as many detections as the
  float model). Neither model is the truth on that clip: this is two weak
  models disagreeing, more than the aerial builds do (99.3 %).
- In ten minutes of the clip in the running detector, picked by the
  Seabed Survey app, it wrote 460 events in 15 classes with scores from
  0.48 to 0.95. The clip has no labels, so that count says it works, not
  how right it is.

The `seabed` profile names both builds and follows the rule
`aerial-yolox` follows: the 8-bit build when its two files are installed,
pass their checksums and the chip is a QCS8275, the float model otherwise,
and the log says which and why. Both have the same forty names in the
same order, the same floor and input size. **The compiled build is not
published yet**, so every box runs the float model until a site installs
one: `model.onnx` and `model.bin` in `seabed-yolox-s-qcs8275/w8a8/` under
the weights volume or under `models/` (`models/README.md`, "The seabed
model").

**Installing it.** Both aerial models (`aerial-26n-1280.onnx` and
`aerial-yolox-s-1280.onnx`) ship in one weights image of their own, which is
not pulled by `up` because most sites have no camera that looks down. Copy
them into the weights volume the detector reads, then restart the detector:

```bash
docker compose run --rm aerial-weights-init
docker compose restart detect-pipeline
```

The image carries release assets pinned by tag, so one tag always carries the
same graphs:
<https://github.com/open-nvr/ai-adapter/releases/download/aerial-detection-v1.0.0/aerial-26n-1280.onnx>
(10.3 MB; SHA-256 `a5b3caae…3951f50`) and the YOLOX-s asset named above
(35.8 MB). The full checksums are in `profiles.py`, and the image's build
refuses any other file. On a box that cannot reach ghcr.io, download the
file you need elsewhere and copy it in through the weights service:

```bash
docker compose run --rm --no-deps -v "$PWD":/src --entrypoint sh \
  yolov8-weights-init -c 'cp /src/aerial-26n-1280.onnx /weights/'
docker compose restart detect-pipeline
```

Data (both credited as their licences ask):

- SeaDronesSee object detection v2, CC0 1.0. Varga, Kiefer, Messmer,
  Zell: *SeaDronesSee: A Maritime Benchmark for Detecting Humans in Open
  Water*, WACV 2022. 8,930 training and 1,547 validation images; its
  "swimmer" class is `person` here.
- UAV-OBB v4, CC BY 4.0 (Mendeley Data, doi:10.17632/6snrjwcpkh.4), annotated
  on Roboflow Universe ("My First Project", user bobo-48pem). 1,383
  training, 218 validation and 16 test images at 1920 x 1080; its oriented
  boxes were turned into the upright box around them.

The weights are a derivative of Ultralytics YOLO26n and so AGPL-3.0, like
the stock model.

**Chosen in the web interface.** The AI page has a Detection model panel
with one card per profile. A profile chosen there is stored by core and
wins over `DETECT_PROFILE` here; the detector reads it when it starts, and
when it changes the detector leaves cleanly and its restart policy starts
it again with the new model (it does not swap models while running). The
panel reads `/detector` on the metrics port: the catalogue as this box sees
it, what runs, and what each profile would run for the cameras analysed now.

**Checked before use.** The catalogue lists the SHA-256 of each file of a
compiled model. Before a profile uses one, the files are checked against
it, so a half-finished checkout, a file replaced by hand or models from
another release are caught before the detector starts. Where both the
weights volume and the checkout hold a copy, the one that passes is used.
`auto` passes over
such a model and logs why. A profile named outright keeps it, logs an error
with the reason, and lets the detector try. A build of your own belongs
under `DETECT_PROFILE=manual`. The stock YOLO26n file is not checked,
because operators re-export it. The catalogue also carries each model's
measured numbers (people and vehicles found, false alarms, time per crop)
for the settings page to show.

**The Qualcomm default.** With `DETECT_PROFILE` empty, a Qualcomm image runs
`auto`. It steps aside for a choice made by hand: with `DETECT_DETECTOR`,
the model file, its input size, the backend or the provider set to anything
but what a Qualcomm install starts with, it does nothing, and
when the stock model is all it would select (another Qualcomm chip, or no
models folder) every setting, a tuned `DETECT_CONF` included, is left alone.
`DETECT_PROFILE=manual` turns it off outright.


The model files are looked up under `DETECT_WEIGHTS_DIR` (default
`/app/model_weights`, the weights volume) and then `DETECT_MODELS_DIR`
(default `/app/models`). The Qualcomm overlay mounts this repository's
`detect-pipeline/models` there read-only, so on a Qualcomm install the
YOLOX builds need no copying: set the profile and restart the detector.
`auto` skips a model that is not installed, or that was compiled for another
chip than the board's (the builds here run on the QCS8275 only), and logs it. A profile named
outright is never swapped for another: if its file is missing the detector
fails the usual way and the health check reports it. While a profile is set
it owns the confidence floor: a `DETECT_CONF` left in `.env` is ignored with
a warning, because a floor tuned for one family is wrong for another. The
metrics label becomes the catalogue id (`yolox-m-qcs8275-w8a8`) unless
`DETECT_MODEL_ID` is set. The
catalogue is `detect_pipeline/profiles.py`.

**The CPU default is YOLOX-tiny.** A CPU image with `DETECT_PROFILE` empty
and the stock detector settings runs `auto`, which there is YOLOX-tiny at a
floor of 0.5: Apache-2.0 weights that found as much as YOLO26n for about the
same time (table below). The CPU and Intel images carry the file at
`/app/models/yolox_tiny.onnx` (fetched from the Megvii release when the
image is built and checked against its checksum), so nothing is downloaded
on the box. An install that updates its image changes detector at the next
start, and the log says so. Where the file is missing or is another file (a
source install, an older image), `auto` keeps YOLO26n and every hand setting
and logs why. `DETECT_PROFILE=classic` runs YOLO26n as before;
`DETECT_PROFILE=manual` keeps the `DETECT_*` values as written. `accurate`
and `fast` are the same model on a CPU: no other has been measured there.
The Intel image has no default profile, because YOLOX-tiny has not been run
through OpenVINO yet: it keeps YOLO26n unless a profile is set.

**CPU, measured 2026-12-17.** The same label set as the Qualcomm table in
`models/README.md` (445 people, 125 vehicles, 125 frames, through this
pipeline at 2 fps and 4 crops), each detector built by the service's own
code in the CPU image, under Docker on an Apple M1 Pro with 4 threads:

| Model | People found | Vehicles found | False alarms | Per crop, default engine | Per crop, `ort` |
| --- | --- | --- | --- | --- | --- |
| YOLO26n at 0.4 (AGPL-3.0) | 64 % | 58 % | 7 | 138–141 ms | 152–157 ms |
| **YOLOX-tiny at 0.5 (Apache-2.0), the default** | 65 % | 59 % | 7 | 177–182 ms | not run |
| YOLOX-tiny at 0.6 (Apache-2.0) | 59 % | 52 % | 1 | 179–184 ms | 156–164 ms |
| YOLOX-s at 0.6 (Apache-2.0) | 72 % | 54 % | 2 | 692–710 ms | 605–621 ms |

The two engines gave identical detections. YOLOX-tiny scores lower than
the larger YOLOX models, so their floor of 0.6 costs it 6 to 7 points; at
0.5 it finds what YOLO26n finds, with as many false alarms, for the same
time or a little more. It is the licence-free equal on a CPU, not a quicker
model. The false-alarm counts are small numbers and move from run to run
with the floor (a separate run at 0.45 scored 69 % / 61 % with 5), so they
show no difference between the two models. YOLOX-s finds more people and fewer
vehicles for four to five times the time. With 2 threads a crop took
262 ms (YOLO26n) and 341 ms (YOLOX-tiny) on the default engine, 278 and
298 ms on `ort`. The times are for that host only
(the same models ran in about 40 ms a crop outside Docker on the same
machine); no Intel or AMD hardware has been measured.

**The `yolox` detector.** YOLOX (Megvii) is Apache-2.0 for both the code and
the COCO weights, which the default detector's weights are not. It is
implemented behind `DETECT_DETECTOR=yolox` for the official ONNX exports:
BGR input in the raw 0–255 range, an undecoded `(1, N, 85)` head (grid
offsets and log sizes per stride), objectness × class score, per-class NMS.
Unlike the DETR family the export loads in cv2.dnn, so it runs on the
default backend, and on `ort` with OpenVINO or QNN. On a CPU image it is
the default through the `auto` profile (above). By hand, with a file of
your own:

```bash
curl -LO https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_tiny.onnx
echo "427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7  yolox_tiny.onnx" | sha256sum -c
# .env
DETECT_DETECTOR=yolox
DETECT_ONNX_MODEL=/app/model_weights/yolox_tiny.onnx    # mount it into the volume
DETECT_ONNX_INPUT=416                                   # tiny/nano 416; s and up 640
DETECT_CONF=0.5                                         # tiny; 0.6 for s and m, see below
```

Two things differ from the default detector and both matter:

- **The confidence floor is higher.** YOLOX multiplies objectness into the
  class score. On 13 recorded clips run through this pipeline (1,791 frames
  at 2 fps, scored against two large reference models, no hand labels),
  YOLOX-tiny at 0.6 matched YOLO26n at 0.4 on people and vehicles. At 0.5
  it reported 16 % more people boxes than YOLO26n and at 0.3 65 % more, with
  the share the larger reference confirmed falling from 83 % (at 0.6) to
  75 % and 60 %. Against hand labels (the CPU table above) YOLOX-tiny at
  0.6 found 6 to 7 points less than YOLO26n and at 0.5 the same, with as
  many false alarms, so the catalogue runs tiny at 0.5 and YOLOX-s and
  YOLOX-m at 0.6. By hand, `DETECT_CONF` left empty resolves to 0.6 for
  this detector; a `.env` that still says 0.4 gets a warning in the log.
- **The input square is the variant's own.** The stock exports are fixed
  shape. On `ort` a wrong `DETECT_ONNX_INPUT` is corrected with a warning;
  cv2.dnn will run a 416 model at 640 without complaint, slower and outside
  what it was trained for, so set it.

Measured for YOLOX-tiny against YOLO26n, detector only: the same time per
crop on CPU (ONNX Runtime, 4 threads: 37 ms against 39 ms on an Apple M1
Pro, 85 ms against 85 ms on a Qualcomm QCS8275) and 4.4 ms against 7.4 ms on
the QCS8275's Hexagon NPU through QNN, sharing the NPU with a live stack. It
opened about 13 % more visits on the same clips, all of the excess seen on
one or two frames. Not measured: Intel hardware. YOLOX-s costs about three times YOLOX-tiny on CPU for no gain on
that footage.

**YOLOX on the Qualcomm NPU.** `models/` holds YOLOX-m and YOLOX-s
quantised to 8 bits with our own calibration frames and compiled for the
QCS8275 (Arduino Ventuno Q). Against checked labels, in this pipeline and at
the same number of false alarms, YOLOX-m found 72 % of people and 59 % of
vehicles (YOLO26n: 64 % and 58 %) at 6.5–7.0 ms per crop on the NPU
(YOLO26n: 7.5 ms). YOLOX-s found 67 % and 50 % at 4.1–4.7 ms.
`models/README.md` has the settings, the provenance, the full table and one
known difference for number plates. Two things make it work:

- **A split head.** The stock head puts boxes and scores in one tensor; at
  8 bits the scores are crushed and half the detections go. The detector
  also reads a two-output layout, `(1, 4, N)` boxes and `(1, C, N)` scores,
  and `scripts/yolox_split_head.py` rewrites a stock export into it.
  `scripts/yolox_aihub_qcs8275.py` is the quantise-and-compile recipe.
- **Precompiled models load as they are.** A model compiled ahead of time
  for one chip (a small `model.onnx` that points at a `model.bin`) is handed
  to the accelerator directly, with no compile on first start. It runs only
  on that chip and that runtime version: anywhere else the detector fails
  with that message and does not fall back to the CPU.

**The eval harness.** Replays a clip (or recorded site footage) through two
or more detectors and prints per-frame latency, per-label volume, and
agreement vs a reference (matched / missed / extra at IoU ≥ 0.5, same
label). With a stronger reference (yolov8m) the "missed" column is a recall
proxy; between peers it is drift to eyeball:

```bash
python -m detect_pipeline.evalcmp --source footage.mp4 \
  --model yolov8n=weights/yolov8n.onnx:yolo:cvdnn:640 \
  --model rfdetr=weights/rfdetr-nano.onnx:detr:ort:384 \
  --model yoloxt=weights/yolox_tiny.onnx:yolox:cvdnn:416:0.6 \
  --reference yolov8m=weights/yolov8m.onnx:yolo:cvdnn:640 \
  --json eval.json
```

The optional fifth field of a spec is that model's own confidence floor
(`…:416:0.6`), overriding `--conf`: the families score differently, so one
floor for every model is not a like-for-like run.

The swap rule stays the same as every default in
[`docs/DETECT_CPU.md`](../docs/DETECT_CPU.md): a candidate becomes the
default only when the harness shows equal-or-better recall on real footage
at equal-or-less cost.

**To turn the measurements into savings** (enforce + Tier-1 dispatch), follow
the staged runbook in [ENABLEMENT.md](ENABLEMENT.md). Disable without a redeploy:

```bash
# .env
DETECT_PIPELINE_ENABLED=false     # container stays up but idle
DETECT_FPS=                       # frames analyzed /s /camera (1-30; empty = the flavour's default: 2 on CPU/GPU, 4 on qualcomm) — the main CPU dial
DETECT_DECODE_SKIP=nonref         # nonref (default, lossless) | bidir | nokey | none — dial 4
DETECT_DECODE_THREADS=2           # ffmpeg decoder thread cap (0 = auto) — dial 5, lossless
DETECT_DECODE_FAST=false          # true = skip h264 loop filter (opt-in, not bit-exact)
DETECT_DECODE_IDLE=nokey          # adaptive decode while quiet (dial 6, default on; none = off)
DETECT_DECODE_IDLE_AFTER=60       # quiet seconds before a camera idles
DETECT_STATIONARY_INTERVAL=10     # re-verify stationary tracks every Nth frame (0 = every frame)
DETECT_NMS_CROSS_LABEL_IOU=0.85   # boxes of different labels this coincident are one object (0 or 1 = off)
DETECT_NMS_CONTAINMENT=0.85       # a same-label box this far inside a larger one is a part of it, not a second object (0 or 1 = off)
DETECT_MOTION_ENABLED=true        # false = motion gate OFF: detector runs on every frame (costly)
DETECT_MOTION_THRESHOLD=30        # pixel-diff threshold 1-255 (raise on noisy sensors)
DETECT_MOTION_CONTOUR_AREA=10     # min contour area counted as motion (raise to ignore small flicker)
DETECT_MOTION_FRAME_ALPHA=0.01    # background adapt rate, steady state
DETECT_MOTION_LIGHTNING_THRESHOLD=0.8  # frame fraction that re-triggers calibration (dawn/IR flash)
DETECT_MOTION_CALIBRATION_MAX_FRAMES=150  # calibration deadline (#373): force the gate open after
                                  # N consecutive calibrating frames (0 = old wedge-able behavior)
DETECT_PLATE_CANDIDATES=4         # multi-frame OCR: plate-scored crops kept per vehicle track (LPR cameras)
DETECT_PLATE_EARLY_ATTEMPTS=2     # OCR attempts fired while the car is still in frame (0 = ingest sweep only)
DETECT_PLATE_CANDIDATE_GAP_S=0.75 # min seconds between retained candidates (diversity across the pass)
DETECT_DETECTOR=onnx              # onnx (YOLOv8, default) | hog | blob | stub
DETECT_ONNX_BACKEND=auto          # auto (default: ort if installed, else cvdnn) | cvdnn | ort
DETECT_ONNX_PROVIDERS=            # ort EPs, e.g. OpenVINOExecutionProvider (Intel N100)
DETECT_HWACCEL=vaapi              # + uncomment devices: /dev/dri in compose
                                  # qualcomm: the board's own decoder, see "Qualcomm hardware decode" below
DETECT_HWACCEL_MAX_SESSIONS=8     # qualcomm only: streams on the hardware at once
DETECT_HWACCEL_MIN_PIXELS=921600  # qualcomm only: smaller streams stay on software
DETECT_GATE_MODE=shadow           # shadow (default: measure only) | off | enforce (act) — see ENABLEMENT.md
DETECT_GATE_HEARTBEAT_S=0         # >0: force a periodic escalate even on static scenes
DETECT_GATE_CRITICAL_CLASSES=     # e.g. person,weapon — always escalate, bypass suppression
DETECT_GATE_COOLDOWN_S=30         # re-escalate the same track at most once per N seconds
DETECT_METRICS_PORT=9109          # Prometheus /metrics (0 to disable)
DETECT_CV_THREADS=                # empty (default) = AUTO: cores / concurrent cameras,
                                  # retuned as cameras come and go. An explicit value
                                  # opts out of that and is never retuned; compose also
                                  # exports OMP_NUM_THREADS from it
DETECT_DISPATCH_KAIC_URL=         # set to enable Tier-1 dispatch (#10); empty = off
DETECT_DISPATCH_TASK=caption      # default task for routed adapters
# always_analyze is per-camera (gate config), deliberately not a global env.
```

Entrypoint: `opennvr-tier0` (`detect_pipeline.run:main`). NATS is best-effort —
a broker outage never stops a worker — but it **must authenticate**: the compose
bus runs with `--auth $INTERNAL_API_KEY`, and the publisher connects with that
token (override with `NATS_TOKEN`). An unauthenticated connect is rejected
(`Authorization Violation`) and every event is dropped.

## Event schema (what it publishes)

Tier-0 reuses OpenNVR's **existing** inference bus — no new contract. Consumers
(the camera-agent, apps, dashboards) subscribe to the same subject convention
adapters already use:

```
opennvr.inference.tier0.<camera_id>.completed
```

Payload (`schema = opennvr.tier0.v1`), published only for frames that produced
tracks (a 5 fps stream of empty results would be bus noise — set
`publish_empty` to change):

```jsonc
{
  "schema": "opennvr.tier0.v1",
  "adapter": "tier0",
  "camera_id": "cam_3",
  "seq": 44120,                 // frame counter since the stream (re)started
  "ts": 1837.42,                // monotonic seconds when the frame was read
  "calibrating": false,         // motion detector still warming up / lighting flash
  "tracks": [
    { "id": 7, "label": "person", "score": 0.88,
      "box": [x1, y1, x2, y2],  // full-frame pixels
      "stationary": false,      // settled object (the PR B gate will suppress these)
      "best": true }            // a best-frame crop is fetchable for this track
  ]
}
```

This is the **stable slice consumers code against.** It is intentionally the whole
"shareable" surface — the existing NATS bus + this schema. Apps get Tier-0's
benefit by subscribing here; no separate perception contract is needed.

**Best frame.** When a track has `"best": true`, its best-frame crop (the sharpest /
largest / most-confident frame Tier-0 already selected: Frigate's edge, score and
area rules, plus a blur veto, `DETECT_BEST_FRAME_BLUR_VETO`, that keeps a much
blurrier frame from winning on score or area; the recording is asked for the
best frame's moment, so the pick decides how sharp the main-stream evidence is)
is fetchable at
`GET :<DETECT_METRICS_PORT>/latest_frame?camera=<cam>&max_age=<s>` (JPEG, the newest
frame the camera's worker decoded, `X-Frame-Age-Seconds` in the reply; 404 when none is
fresher than `max_age`, default 3 s). The camera agent's live look reads this instead of
opening its own RTSP session — 5.6–6.2 s a look on a Ventuno Q, now a memory read.

`GET :<DETECT_METRICS_PORT>/best_frame?camera=<cam>&track=<id>` (JPEG; omit `&track=`
for the camera's most-recent best). A consumer that needs to run a vision model
should use this instead of grabbing an arbitrary live frame — more accurate, cheaper.

**For app authors**, the App SDK wraps both of these (`snapshot_from_event` for
counts/presence, `BestFrameClient` for the best frame) so they're one shared
implementation, not per-app glue — see the SDK's
`docs/tier0-consumption.md`. The camera-agent is the reference consumer (FOLLOWUPS #8).

## Detector

The default detector is **YOLOv8 ONNX** (`onnx_detector.py`), loading the same
`yolo26n.onnx` the stack builds for the `yolov8-adapter`. The decode (YOLOv8/YOLO11/YOLO26
`(1, 4+nc, N)` → transpose → NMS) is a pure, unit-tested function; the net/session
is injectable so tests need no model file.

### Pluggable inference backend — plug in an accelerator for more speed

The model runs through a **pluggable backend** (preprocessing + decode are shared,
so the backend is interchangeable):

- **`cvdnn`** *(default)* — OpenCV's `cv2.dnn`. Already a dependency, so **nothing
  extra to install**, runs anywhere. CPU only; the OpenCV 5 engine is much faster
  than 4.x. This is the zero-dependency floor.
- **`ort`** — **ONNX Runtime** with selectable *execution providers*. On the
  **same ONNX model**, this is the on-ramp to hardware acceleration:

| Hardware | Install | Select |
|---|---|---|
| Intel iGPU / NPU (N100, Core Ultra, Arc) | the **`-intel` image flavour** (`ACCEL=intel`: `onnxruntime-openvino` + Intel OpenCL/NPU runtime); bare: `pip install onnxruntime-openvino` | `DETECT_ONNX_PROVIDERS=OpenVINOExecutionProvider:NPU` (or `:GPU`, `:CPU`); avoid `AUTO:…`, which warms up on CPU and may stay there |
| Qualcomm Hexagon NPU (Dragonwing IQ8 / QCS, Snapdragon) | the **`-qualcomm` image flavour** (`ACCEL=qualcomm`: `onnxruntime-qnn`, the QNN *plugin* provider, next to plain `onnxruntime`); bare: `pip install onnxruntime-qnn` | `DETECT_ONNX_PROVIDERS=QNNExecutionProvider:htp`; the service registers the plugin library itself. Needs `/dev/fastrpc-cdsp` and the host's `libcdsprpc.so.1` (see `docker-compose.accel-qualcomm.yml`) |
| Nvidia / Jetson | `pip install onnxruntime-gpu` | `DETECT_ONNX_PROVIDERS=TensorrtExecutionProvider,CUDAExecutionProvider` |
| Apple Silicon | `pip install onnxruntime` | `DETECT_ONNX_PROVIDERS=CoreMLExecutionProvider` |
| Any CPU | already in the container image (`[service]` extra); bare pip installs: `pip install 'detect-pipeline[onnxruntime]'` | `DETECT_ONNX_BACKEND=ort` |

```bash
# .env — Intel N100 example
DETECT_DETECTOR=onnx
DETECT_ONNX_BACKEND=ort
DETECT_ONNX_PROVIDERS=OpenVINOExecutionProvider,CPUExecutionProvider
```

CPU is always appended as a fallback, so a missing accelerator provider degrades
instead of failing — and because ORT does that *silently*, the service logs a
warning when the first requested provider is not the one the session runs on,
and exports `tier0_detector_backend{backend,requested,effective}` so a dashboard
can see it. A `:device` after a provider name sets its device option
(`device_type` for OpenVINO, `device_id` for CUDA/TensorRT, `backend_type` for
QNN); OpenVINO's multi-device forms keep their commas:
`OpenVINOExecutionProvider:AUTO:NPU,GPU,CPU`. Anything else a provider takes goes
in `DETECT_ONNX_PROVIDER_OPTIONS=key=value,key=value` (QNN's HTP defaults:
sustained clocks, fp16 for an fp32 model, the slowest/best graph finalisation).
A plugin provider (QNN) is registered by the service and attached by device;
its compiled graph is cached in `.opennvr-accel/` inside the model's directory
(`<model>.<Provider>.ctx.onnx`; under the temp dir when the weights volume is
read-only) so every session
after the first loads in a fraction of the compile time, and the cache's
existence is what `tier0_detector_backend{effective}` reports for it —
`get_providers()` keeps naming a plugin whose device never came up.
CLI equivalent: `--backend ort --providers OpenVINOExecutionProvider:NPU`.

**Coral (EdgeTPU)** and **Hailo** are *also* backends on this same seam, but they
need their own model format + SDK (not ORT providers), so they land with the
KAI-C accelerator adapter — see `FOLLOWUPS.md`. **YOLO26 / RF-DETR** (NMS-free)
are a detector-family follow-up: they need a different decode, independent of the
backend chosen here.

## The gate (PR B)

The **gate** (`gate.py`) decides which Tier-0 tracks are worth the *expensive*
Tier-1 model — so the costly model runs **once per event on the best frame**, not
every frame. It is **off by default** (PR A behavior unchanged); `shadow` computes
and audits every escalate/suppress decision without enforcing (so you *measure*
the miss rate first); `enforce` actually gates.

> **Rolling it out?** Follow [`ENABLEMENT.md`](ENABLEMENT.md) — the staged
> `off → shadow → enforce → +dispatch` path, the validation criteria, and the
> recommended production flags once you've measured it on your hardware.

- **Safety rails:** `always_analyze` (disable the gate for critical cameras),
  `critical_classes` (always escalate), a `heartbeat` pass (bound worst-case
  latency), stationary suppression, and a per-track cooldown.
- **Audit of non-events:** every decision — escalations *and* suppressions — is
  published to `opennvr.inference.tier0.<camera>.gate` (`opennvr.tier0.gate.v1`).
- **Trigger-agnostic:** authored against `TriggerPolicy` (motion is the shipped
  default; scene-change/interval/… plug in on the same seam).

### Metrics & measuring the win

The service exposes Prometheus text at `:9109/metrics` (`DETECT_METRICS_PORT`):
`tier0_frames_total`, `tier0_detector_runs_total` vs `tier0_detector_skipped_total{reason}`
(the motion-gate ratio), `gate_escalations_total{reason}` / `gate_suppressions_total{reason}`,
`gate_shadow_would_suppress_total`, and `tier0_frame_latency_seconds`.

**Process resource use** (same shape the AI adapters already export, so the app can
show detect-pipeline CPU/RAM next to them): `tier0_process_cpu_percent`,
`tier0_process_resident_memory_bytes` — sampled from `/proc` on each scrape (Linux).

**Operator health — "is it running and keeping up?"** (the capacity signal for a
fixed box): `tier0_worker_up{camera}`, `tier0_processing_fps{camera}` vs
`tier0_target_fps{camera}` (a ratio well under 1 = the box can't keep up with that
camera; judge it against `tier0_arrival_fps{camera}`, the frames the rate stage
actually delivered, when that is lower than the target: a camera slower than
`DETECT_FPS`, or one idling on keyframes, delivers fewer frames than the target
and is not behind), and `tier0_frames_dropped_total{camera}` (decoded frames detection never reached because it was still busy — near the camera's fps, the box cannot serve it at this budget; the worker WARNs). Detectors before 2026-12 padded an idling camera's keyframes with copies that arrived in a burst; the worker skipped them and counted them as `tier0_frames_idle_duplicates_total{camera}`, not drops. The rate stage makes no copies, so that counter now stays at zero. `tier0_worker_restarts_total{camera}` (repeated feed restarts = an
unhealthy camera; a reader whose ffmpeg is still running but has decoded nothing for
60 s — timestamps that stopped advancing after an RTP clock wrap, no keyframes in a
keyframe-only mode — is restarted and counted here instead of being left hanging
until the process dies). Plus `tier0_stage_latency_seconds{camera,stage}` — per-stage time
(`decode|motion|region|detect|track`, plus `wait` — blocked until the next frame arrived —
and `post` — everything after the detection stages: publish, gate, evidence, stores) so
you can see *where* a frame's time goes, not just the end-to-end total. The capacity
warning prints the same three-way split as per-frame averages for its window.

**Model-benchmarking signals** (compare two detectors of the same kind on speed +
output): `tier0_detector_latency_seconds{camera,model}` (pure detector inference
time — region loop only, excluding decode/motion/track), `tier0_detector_runs_total{camera,model}`,
and `tier0_detections_total{camera,label}` (per-class output volume). `model` is the
detector identity — the onnx model file's basename (e.g. `yolov8n`) or an explicit
`DETECT_MODEL_ID`. Swap the model, keep the same clip, and the two `model` series are
directly comparable. **Accuracy** (mAP / precision-recall / miss-rate) is *not* a live
metric — production has no ground truth; get it from `bench.py --model-id` on a
labelled clip set (see #1/#9c) and record it beside these speed numbers.

**Expensive-model (Tier-1) calls** — the attributes of the AI calls the gate
dispatches: `tier1_dispatch_total{camera,adapter}` (calls issued),
`tier1_dispatch_errors_total{camera,adapter}`, `tier1_dispatch_dropped_total{camera,adapter}`
(shed under backpressure), `tier1_dispatch_inflight` (gauge), and
`tier1_dispatch_latency_seconds{adapter}` (histogram — how long the expensive model
takes). Together these show *how often* the costly path runs and *what it costs*.

The **benchmark harness** quantifies the expensive-tier saving — baseline
(always-on) vs gated — with a miss rate:

```bash
python -m detect_pipeline.bench --source people.mp4 --detector blob --model-id yolov8n --repeat 5
# [yolov8n] fps=… | frames=… | expensive calls: baseline=… gated=… (Nx fewer) | events=… missed=… (miss-rate …)
# [yolov8n] fps over 5 runs: mean=… std=…    ← --repeat reports variance so a small delta isn't noise
```

`--model-id` tags the row (A/B two builds of the same family); `--repeat N` reports
the Tier-0 throughput (fps) as mean ± std across runs. `--max-frames N` bounds the
run, which a live `rtsp://` source needs.

**Per-device detector latency** (`--latency N`) times `detect()` on N whole frames
after `--warmup` untimed ones (an NPU or iGPU compiles its graph there) and reports
ms/frame as median / p90 / min, which is the single-stream table in
[`docs/HARDWARE.md`](../docs/HARDWARE.md#benchmark-protocol). `--providers` takes the
`DETECT_ONNX_PROVIDERS` syntax, so one model on one clip gives a row per device:

```bash
for dev in CPU GPU NPU; do
  python -m detect_pipeline.bench --source clip.mp4 --detector onnx \
    --model /app/model_weights/yolo26n.onnx \
    --providers OpenVINOExecutionProvider:$dev --latency 30
done
python -m detect_pipeline.bench ... --providers CPUExecutionProvider --threads 0 --latency 30
# [yolo26n] OpenVINOExecutionProvider, CPUExecutionProvider: median=… ms p90=… ms min=… ms over 30 frames | session build … s
```

Each row prints the provider ONNX Runtime **actually** ran on, the input size the
model accepted (a fixed-shape export overrides `--input`) and the CPU thread count
that ran (`--threads`; unset is ORT's service default of 2, `0` = all cores, so set
it for a CPU baseline). If the requested accelerator could not start (wheel without
it, device not passed through, driver missing), either mode prints
`WARNING: … NOT accelerator numbers` and exits 2, so a CPU fallback can't pass for
an NPU result.

Run it on your real clip set / hardware — **do not publish invented numbers**.

### Tier-1 dispatch (#10) — closing the loop

When enabled, an **enforce** escalation actually runs the expensive model: the
worker routes the track (declarative class→adapter map, `dispatch.py`) and sends
its **best-frame crop** to KAI-C's governed `POST /api/v1/infer/{adapter}` — once,
best-effort, concurrency-capped. KAI-C runs it (sovereignty + audit), and publishes
to the existing `opennvr.inference.<adapter>.<camera>.completed` subject, so
apps/agents consume it unchanged. **Off by default** — set `DETECT_DISPATCH_KAIC_URL`
to enable; it still only fires in `enforce` (`shadow`/`off` dispatch nothing).

- **Default routing:** `caption` on person/vehicle (light, non-biometric). `face`/`plate`
  are opt-in rows. A custom model adds a row keyed on its own class/trigger, and
  `TriggerPolicy.none`/`always` let a model opt out/in — see
  `TriggerPolicy` in [`detect_pipeline/gate.py`](detect_pipeline/gate.py),
  which is where the policy is defined rather than described.
- **Discipline:** validate the shadow-mode miss rate on real hardware before flipping
  `enforce` + dispatch.

## Not yet (deliberately)
- Accelerator detector adapters (Coral/Hailo/RKNN), RF-DETR/YOLO26, and the
  on-hardware capacity/energy numbers → follow-ups (`FOLLOWUPS.md`).
- Kalman motion prediction in the tracker, and the learned per-camera region
  grid → documented follow-ups.
- The KAI-C-backed **accelerator** detector adapter (Coral/Hailo/OpenVINO/
  TensorRT) — the local ONNX detector is CPU via cv2.dnn until then.

OpenCV 4.x **and** 5.x are supported (the suite passes on both). Real
inference of the shipped model on 5.x's new DNN engine is verified by hand
with the smoke test under "Manual verification" above, not in CI.

## Qualcomm hardware decode

`DETECT_HWACCEL=qualcomm` decodes video on a Qualcomm board's own decoder
(Arduino Ventuno Q, QCS8275). It is opt-in.

ffmpeg cannot drive this decoder, and stock GStreamer cannot either. Only
Qualcomm's GStreamer build can, so on this backend the frame source runs
`gst-launch-1.0` from a bundle of that build in the `-qualcomm` image
(`/opt/qcom-gst`, 18 MB) in place of `ffmpeg`. Frames reach the pipeline
the same way: raw I420 on stdout.

Measured on a Ventuno Q, live RTSP, share of one core for one camera's
detect feed (5 fps, 640x360):

| Stream | Hardware | Software, every frame | Software, keyframes only |
|---|---|---|---|
| H.265 1080p, 15 fps | 8 % | 68 % | 19 % |
| H.264 1080p, 25 fps | 12 % | 82 % | 16 % |
| H.265 1440p, 20 fps | 11 % | 117 % | 22 % |
| H.264 360p, 15 fps | 3 % | 13 % | 4 % |

Keyframes only gives the detector one new picture per GOP (every 1 to 2 s
on these streams). The hardware gives it the full rate.

To switch it on: `DETECT_HWACCEL=qualcomm` in `.env`, then `./start.sh`.
start.sh adds `docker-compose.accel-qualcomm-decode.yml`, which passes
`/dev/video32` and `/dev/video33` to the container.

What it does and does not use the hardware for:

- **At most eight streams at once** (`DETECT_HWACCEL_MAX_SESSIONS`). A test
  stepped through 4, 8 and 12 live hardware decodes at once (about 10 % of
  a core per stream, no errors) and the board reset itself as the 16-stream
  step started; the cause is not known. Raise the limit past 12 only on a
  board you can afford to have reset.
- **Streams of 1280x720 or more** (`DETECT_HWACCEL_MIN_PIXELS`). A sub
  stream saves a tenth of a core, so the sessions go to main streams.
- **Not keyframes-only evidence.** The hardware has no keyframes-only mode,
  so that stream stays on software; evidence at a fixed rate may use it.
- **Software when the hardware cannot decode a stream.** After two hardware
  sessions in a row with no healthy stream, and only if the stream itself
  can still be read, the stream moves to software and the log says so. A
  camera that is switched off stays on the hardware path for its return.
- **H.264 and H.265,** with a feed width that is a multiple of 8 and an
  even height. Other sizes put padding on the pipe.
- **Cameras keep their sub stream.** The service reports `cpu` to core, so
  core does not move every camera to its main stream. The hardware serves
  the main-stream decodes that remain: a camera with no sub stream, and
  the evidence stream.

Every stream the hardware does not take decodes in software as before,
and the log says which and why (`software decode — ...`). The adaptive
idle/active decode flip does not apply to a stream on the hardware.

Not yet measured: the pipeline end to end on a board with this image
(the decode command was run by hand in the image), and detection quality
at the full frame rate.
