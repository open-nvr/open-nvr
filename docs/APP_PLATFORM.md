# The app platform client — `opennvr_app_sdk.OpenNVR`

**Status:** shipped (SDK ≥ 0.3.0, server `api_version` 1.2; async client SDK ≥ 0.4.0).

Everything a vision app needs from the platform, behind one object that
already holds the app's credential ([APP_CREDENTIALS.md](APP_CREDENTIALS.md))
and therefore the app's camera roster. Nothing an app does with core,
KAI-C or the event bus needs a hand-written HTTP or NATS client any more.

**Three credentials, three kinds of caller — and the platform does not
blur them.** A *person* holds a JWT and uses the operator API, scoped by
their role and camera grants. An *app* — something installed from the
catalog and running on the platform — holds an app key and uses this
door, scoped to the roster it was granted. A *third-party consumer acting
on a person's behalf* — Home Assistant, a script, a dashboard — holds an
[API token](HOME_ASSISTANT.md) on the operator API: it acts as its owner,
can never exceed them (scopes ∩ owner permissions, cameras ∩ owner
visibility, an explicit route allow-list), and is audited as itself. An
integration is therefore never written as an app in disguise, and an app
never borrows a person's token; which door a piece of code uses tells you
what it is.

```python
from opennvr_app_sdk import OpenNVR

nvr = OpenNVR()                                   # OPENNVR_URL + app key

for cam in nvr.cameras():                         # the cameras picked for this app
    jpeg = nvr.snapshot(cam)                      # current frame, or None
    result = nvr.ai.infer("yolov8", jpeg, task="object_detection",
                          camera_id=cam.handle)   # KAI-C, HTTP
    with nvr.ai.stream("yolov8", camera_id=cam.handle) as session:
        result = session.infer(jpeg)              # KAI-C, persistent WebSocket

nvr.state.set("last_plate", "KA01AB1234")         # durable, survives restarts
last = nvr.state.get("last_plate")

for seg in nvr.recordings(cam).list(start=...): ...
clip = nvr.recordings(cam).url(seg.start, seg.duration)
still = nvr.recordings(cam).frame_at("2026-09-05T10:00:00Z")

visits = nvr.timeline.search(camera=cam, label="car", start=...)
photo  = nvr.timeline.evidence(visits[0]["id"])
stats  = nvr.timeline.plate_stats(days=7)

mine   = nvr.alerts.inbox(unacked=True)           # what the operator hasn't acked
caps   = nvr.ai.capabilities()                    # adapters, tasks, health
```

## Surface

| Method | Core / KAI-C route | Scoped to |
|---|---|---|
| `cameras()`, `camera(x)` | `GET /internal/camera-agent/cameras` | the app's roster |
| `snapshot(cam)` | `GET /internal/app/cameras/{id}/snapshot` | roster |
| `track_frame(cam, track=)` | `GET /internal/app/cameras/{id}/track-frame?track=` — the detector's picture of one track, else the newest decoded frame (≤10 s); 404 when neither | roster |
| `description(cam, max_age_s=, prefer_store=)` | `GET /internal/app/cameras/{id}/description` | roster |
| `camera.stream(cam)`, `stream_grant(cam)` | `GET /internal/app/cameras/{id}/stream` | roster |
| (no SDK helper yet) | `PUT /internal/app/cameras/{id}/stay-active` `{"until": iso\|null}` — keep the detector at full decode until then (a class running); a lease of at most 12 h that lapses on its own, held on the app's own claim on the camera (409 without one) | roster |
| `recordings(cam).list/url/frame_at` | `GET /internal/app/recordings/{id}[/url]`, `/internal/camera-agent/recordings/frame` | roster |
| `timeline.search/evidence` | `GET /internal/camera-agent/events[/{id}/evidence]` | roster |
| `timeline.plate_frame/plate_crop` | `GET /internal/camera-agent/events/{id}/plate-frame`, `.../plate-evidence` — the frame a plate was read from, and the plate cut out of it | roster |
| `timeline.find(text)` | `GET /internal/app/search` | roster |
| `timeline.plate_stats/summary/sessions` | `GET /internal/app/plates/*` | roster |
| `timeline.plates_inside()` | `GET /internal/app/plates/inside` | roster |
| `vehicles.track(cam, start=, end=, newest=)` | `GET /internal/app/vehicles/{id}/track` — a drone's or ROV's poses over a window (default the last hour, at most 7 days) and what they add up to; `truncated` says the window held more than one answer (20,000 poses), and `newest=true` returns the newest part | roster |
| `vehicles.findings(cam, start=, end=, label=, newest=)` | `GET /internal/app/vehicles/{id}/findings` — what the camera detected, each with where it was seen (position, depth, heading), or `null` when no pose was near in time; `truncated` and `newest=true` as for the track (2,000 finds an answer) | roster |
| `timeline.visit_at(cam, at)` | `GET /internal/app/visits/at` | roster |
| `timeline.add_claims(event_id, …)` | `POST /internal/app/visits/claims` | roster |
| `alerts.inbox()` | `GET /internal/app/alerts` | the app's own alerts |
| `site_mode()` | `GET /internal/app/site-mode` | the whole site (read-only: `disarmed` / `armed_home` / `armed_away`) |
| `state.get/set/delete/items` | `GET/PUT/DELETE /internal/app/state[/{key}]` | the app's own namespace |
| `save_evidence(jpeg)` | `POST /internal/app/evidence` | the app's own evidence store |
| `read_evidence(path)` | `GET /internal/app/evidence/{path}` | the app's own evidence store |
| `ai.capabilities()` | KAI-C `GET /api/v1/ai/capabilities` | — |
| `ai.infer()` | KAI-C `POST /api/v1/infer/{adapter}` | — |
| `ai.stream()` → `InferStream` | KAI-C `WS /api/v1/infer/{adapter}/stream` (contract §6) | — |

Two `stream`s, and they are unrelated. `camera.stream(cam)` above is
the platform's LIVE view of a camera the app is assigned. `ai.stream()`
at the bottom of the table is a KAI-C inference session. Having both
named `stream` in one table is a trap the table used to set by listing
only the second one.

`description(cam)` is how an app learns what is on a camera *now*, in
words, without calling a caption model. Core answers from one shared
path: a description younger than `max_age_s` if it has one, else one
look that every asker arriving meanwhile shares, so several apps asking
about one camera cost one inference, inside the budget that protects
the detector. The answer says where it came from (`source`), how old it
is (`age_s`) and whether this call cost a model call (`model_called`).
Ask on a trigger, not on a timer
([BUILDING_EFFICIENT_APPS.md](BUILDING_EFFICIENT_APPS.md), rules 2 and 4).

`timeline.search()` and `timeline.find()` are different questions.
`search` filters by label and time — "cars on cam3 yesterday". `find`
matches the WORDS an enricher wrote into the caption and attributes, so
"red van" reaches a visit nobody labelled a van, and returns what each
skill claimed about each hit. `find` is the one an app should reach for
when the operator typed something; it is also the reason an app no
longer needs an index of its own.

Both return `None` when the store cannot be reached, which is NOT an
empty result. An app that reports those the same way tells an operator
that no red van came past when the truth is that nobody looked.

The evidence store is how an app keeps a photo and gets it back later.
`save_evidence` returns a content-addressed path; `read_evidence` takes
one back. The path is the capability — it is derived from the bytes, so
it cannot be guessed, and an app can hold it in its own state and fetch
the picture again after a restart. The Smart Doorbell uses exactly this
to enrol a face from a visit it saw before it was restarted.

Cameras are accepted as a `Camera`, an int id, or a `camN` / `cam-N`
handle everywhere. Reads return `None` / `[]` and log when the platform
is unreachable (an app must not die to a blip); writes raise
`PlatformError` so a lost state write is never silent.

## On an event loop: `opennvr_app_sdk.aio.AsyncOpenNVR`

The sync client is right for a detector loop. An app that serves a
`/ui` page, a FastAPI/Starlette service, or an agent loop that must
never block gets the same surface `await`-ed — same method names,
arguments, return types and degrade/raise rules, sharing the route
paths, request builders and parsers with the sync client (a parity test
in the SDK keeps the two identical):

```python
from opennvr_app_sdk.aio import AsyncOpenNVR

async with AsyncOpenNVR() as nvr:                 # or AsyncOpenNVR(http_client=pool)
    for cam in await nvr.cameras():
        jpeg = await nvr.snapshot(cam)
        result = await nvr.ai.infer("yolov8", jpeg, task="object_detection",
                                    camera_id=cam.handle)
    await nvr.state.set("last_seen", {"cam1": 12.5})
    recent = await nvr.timeline.search(camera="cam1", limit=5)
```

Pass `http_client=` to share one `httpx.AsyncClient` (a FastAPI
lifespan pool, a test transport); the client then leaves it open.
Streaming inference has its async form too:

```python
async with nvr.ai.stream("yolov8", camera_id=cam.handle) as session:
    while running:
        result = await session.infer(jpeg)       # same §5.1 shape, same teardown rules
```

Every public method of the sync client has its awaited twin — a test
pins that, so a feature added to one cannot be forgotten on the other.
The OpenNVR Agent's capabilities probe is the first consumer.

## Durable state

`state` is a small key/value store in core, namespaced by app id: keys ≤
200 chars, JSON values ≤ 256 KB, ≤ 2000 keys per app — state, not
storage. It replaces the SQLite files and in-memory dicts apps invented
for cooldowns, registers and "last seen". `KeyedState` remains the right
tool for high-churn per-track TTL state.

## Consuming domain events

The read half of `docs/EVENT_CONTRACTS.md`:

```python
from opennvr_app_sdk import DomainEventSubscriber, domain_event_app

class Gate(DomainEventSubscriber):
    subscriptions = ["plate.recognized.v1", "access.decided.v1"]

    def on_event(self, event):          # DomainEvent: schema, camera_id, ts, payload
        ...

if __name__ == "__main__":
    raise SystemExit(domain_event_app(Gate, load_config=load_config).run())
```

Every message is decoded and checked against the envelope contract;
anything else is logged and skipped. The archetype runs the contract
server, self-registration and the config poll exactly like `Detector`
and `AlertSubscriber`.
