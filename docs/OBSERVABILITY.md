# AI Observability

Every AI component in OpenNVR answers "which model, on which task, how
fast, failing how often, and what is it actually producing" from a
Prometheus `/metrics` scrape. There are three vantage points, and they
deliberately overlap — self-reporting misses queueing and dies with the
process; client-side observation can't see inside the model:

| Layer | Endpoint | What it knows |
|---|---|---|
| **Adapters** (self-reported) | `<adapter>:<port>/metrics` | identity (`adapter_model_info`: model, version, framework, weights fingerprint), per-task latency histogram + outcome counters, in-flight/queue gauges, and **domain series** per model family — see below |
| **KAI-C** (client-observed) | `opennvr-core:8100/metrics` | proxied-inference latency as callers experience it (network + adapter queue + inference), per-adapter result counters, and `kaic_adapter_up` / consecutive-health-failure gauges from the 60 s poll — still meaningful when an adapter is too wedged to answer its own `/metrics` |
| **Tier-0 detect-pipeline** | `detect-pipeline:9109/metrics` | frames/detector runs/skips, per-stage latency (decode/motion/detect/track), tracks, per-class detections, bounded-load guard counters |

No Prometheus? The **AI Adapters page** in the OpenNVR UI shows the same
signals with hour-long sparklines — KAI-C scrapes every registered
adapter on its 60 s poll and keeps a one-hour ring buffer, no external
stack required. (That's also why the camera-agent compose registers the
whisper/piper voice adapters with KAI-C even though the agent calls them
directly: registration is what puts them on the health panel.)

## Domain metrics per adapter

The generic series are identical everywhere; each model family also
reports the numbers that define *its* health:

| Adapter | Series | Reading it |
|---|---|---|
| whisper, piper | `adapter_audio_seconds_total`, `adapter_realtime_factor` (histogram) | RTF = compute-seconds per audio-second. **> 1.0 means it can't keep up** with speech (STT) or playback (TTS) on this hardware |
| yolov8 | `adapter_detections_total{label=…}` | per-class output volume — a class you don't expect climbing fast is the false-positive signature |
| blip, moondream, ollamavlm | `adapter_generated_chars_total` | generation volume; ollamavlm adds `adapter_upstream_latency_seconds` (time inside Ollama vs adapter overhead) |
| fast-plate-ocr | `adapter_plate_reads_total{result=accepted\|below_threshold}` | read quality trend |
| insightface | `adapter_faces_total{stage=detected\|recognized\|unrecognized}` | recognition hit-rate |
| bytetrack | `adapter_tracked_objects_total{result=tracked\|untracked}` | tracker association quality |

## Prometheus scrape config

**None of these ports are published to the host** — KAI-C (8100), the
adapters, and detect-pipeline (9109) all listen on the internal compose
network only. Run Prometheus as a service attached to
`opennvr_internal` (recommended: nothing new is exposed), or publish the
ports you need to a monitoring host yourself.

**Adapters require a bearer token.** Compose starts every adapter with
`OPENNVR_ADAPTER_TOKEN=${INTERNAL_API_KEY}`, and the contract's §3.8
middleware leaves only `/health` open — so `/metrics` answers 401
without it. Use the `INTERNAL_API_KEY` value from your `.env`. KAI-C's
and detect-pipeline's `/metrics` need no token (they are unpublished and
carry no adapter secrets).

```yaml
scrape_configs:
  # KAI-C: fleet view — client-observed latency, per-adapter up/health.
  - job_name: opennvr-kaic
    metrics_path: /metrics
    static_configs:
      - targets: ["opennvr-core:8100"]

  # Adapters: self-reported + domain series. List the ones you run.
  - job_name: opennvr-adapters
    metrics_path: /metrics
    authorization:
      type: Bearer
      credentials: "<INTERNAL_API_KEY from .env>"   # or credentials_file:
    static_configs:
      - targets:
          - "yolov8-adapter:9002"
          - "whisper-adapter:9003"     # camera-agent voice profile
          - "piper-adapter:9001"       # camera-agent voice profile
          - "caption-adapter:9006"     # moondream / blip / ollamavlm
    relabel_configs:
      - source_labels: [__address__]
        regex: "([^:]+):.*"
        target_label: adapter
        replacement: "$1"

  # Tier-0 detect-pipeline.
  - job_name: opennvr-tier0
    metrics_path: /metrics
    static_configs:
      - targets: ["detect-pipeline:9109"]

  # Footage search: latency by query shape, what operators did with the
  # answers, and how much of the footage search can actually see. Core's
  # internal door, so it takes the site key rather than a bearer token.
  - job_name: opennvr-search
    metrics_path: /api/v1/search/metrics
    http_headers:
      X-Internal-Api-Key:
        values: ["<INTERNAL_API_KEY from .env>"]   # or files:
    static_configs:
      - targets: ["opennvr-core:8000"]

  # The NVR itself: host resources, cameras online and recording, footage,
  # open alerts. The same internal door and site key as search.
  - job_name: opennvr-core
    metrics_path: /api/v1/system/metrics
    http_headers:
      X-Internal-Api-Key:
        values: ["<INTERNAL_API_KEY from .env>"]   # or files:
    static_configs:
      - targets: ["opennvr-core:8000"]
```

## NVR metrics

The recorder's own questions: is the box healthy, are the cameras up,
and are they recording. Every number here is one OpenNVR already shows
(the dashboard's health card, the camera list's badges, the alert inbox), read
at scrape time. A scrape never probes a camera or MediaMTX.

| Series | What it says |
|---|---|
| `opennvr_build_info{version}`, `opennvr_uptime_seconds` | which core, and since when. Uptime runs on the monotonic clock, so a drop is a restart, never a clock step |
| `opennvr_mediamtx_up` | whether core's last camera-status pass (every 30 s) could read MediaMTX's path list. At 0 core cannot see stream state: the online values below are the last ones seen, and recording may or may not be continuing (check `opennvr_camera_last_recording_timestamp_seconds`) |
| `opennvr_host_cpu_percent`, `opennvr_host_memory_total_bytes`, `opennvr_host_memory_used_bytes` | the dashboard's CPU and memory. Measured by the [host agent](HOST_AGENT.md) when it runs; otherwise by core, which on Docker Desktop sees Docker's VM rather than the machine |
| `opennvr_recordings_disk_total_bytes`, `…_used_bytes`, `…_free_bytes` | the volume recordings are written to |
| `opennvr_host_sample_age_seconds` | how old the host numbers are. They are sampled every 15 s, so much more than that means the monitor has stopped |
| `opennvr_cameras{state}` | cameras registered, `active` (switched on) or `inactive` |
| `opennvr_camera_info{camera, name, ip_address}` | one series per camera, value 1: join it onto the others for names. This puts camera names and addresses into Prometheus, so treat that store as you treat the camera list |
| `opennvr_camera_online{camera}` | 1 when the stream is up, 0 when it is down, and **absent** when unknown: a camera switched off, or core restarted less than 30 s ago. A restart never reads as the whole site going offline |
| `opennvr_camera_recording_state{camera, state}` | the camera list's recording badge, as one series per state with 1 on the current one: `recording`, `degraded` (segments arrive but hold no playable video), `not_recording`, `stalled` (the recording watchdog's alarm), `never`, `off` |
| `opennvr_camera_last_recording_timestamp_seconds{camera}` | when the newest indexed segment started |
| `opennvr_camera_footage_last_24h_bytes{camera}`, `…_seconds{camera}` | the footage indexed over the last 24 hours: what a day of this camera costs on disk, and how much of the day it covers |
| `opennvr_camera_footage_sample_age_seconds` | how old the two footage values above are. Summing a day of segments is the one cost here that grows with cameras × footage, so it is taken at most every 5 minutes, on a scrape; a camera added since the last sum has no footage sample until the next |
| `opennvr_alerts_unacknowledged{severity}` | alerts in the inbox nobody has acknowledged, by severity, on every camera; `low` to `critical` are reported even at 0 |
| `opennvr_task_up{task, kind}` | 1 while a background loop (`kind="periodic"`: camera status, recording watchdog, reconciler, retention, disk pressure, system monitor, DB maintenance, apps-bus watch) or supervised consumer (`kind="consumer"`: alerts inbox, plate/occupancy/Tier-0 consumers, workflow engine, …) is working. 0 when a periodic loop has not completed a pass in three of its intervals (and never sooner than 5 minutes), or a consumer restarted three times in the last hour. One crash is not 0: the supervisor restarts it a minute later |
| `opennvr_task_last_success_timestamp_seconds{task}` | when a periodic loop last completed a pass |
| `opennvr_task_restarts_total{task}` | how often a consumer crashed and was restarted since core started |

**No Prometheus needed for the task alert.** The same check runs inside
core once a minute and turns a change of health into one system event,
`background_task_<task>`: critical while the task is down, info when it
recovers. It shows where the other system alerts show: a toast in the open
app (red when raised, green when resolved; a desktop notification too if
the tab is in the background and notifications are allowed), and a row on
**Alerts → System**, e.g. "Background Task Recording Watchdog · raised —
Recording watchdog has not completed a run for 3 h (it normally runs
every 2 min)…". A loop that is alive and fails on every pass reads the same
as one that died, so the message says to look at core's log first. The
disk-pressure loop is given two hours instead of three intervals: one pass
of a purge on a full, slow disk can honestly run that long. With **Send alerts to enabled integrations** on
(Configuration → System Health), a task going down is also sent to email,
webhook, Slack and Teams, at most once per task per re-notify cooldown;
recoveries are not sent. While everything works nothing is shown. It costs a read
of an in-memory table; the database is written only when a task's health changes.

`camera` is `cam<id>`, the label the Tier-0 pipeline's series carry, so
the two join without relabelling.

```promql
# Cameras online, and cameras recording right now
sum(opennvr_camera_online)
sum(opennvr_camera_recording_state{state="recording"})

# Alert: a camera that should be recording is not
opennvr_camera_recording_state{state=~"stalled|never"} == 1

# Alert (for: 5m): a camera is down, by name
(opennvr_camera_online == 0) * on (camera) group_left (name) opennvr_camera_info

# What one day of footage costs across the site, in GB
sum(opennvr_camera_footage_last_24h_bytes) / 1e9
```

## Search metrics

Search fails in three unrelated ways, and one latency number hides all
of them — so the series are split accordingly.

**Is it fast?** `opennvr_search_seconds{shape}` is labelled by the cost
class of the query, because a structured search (class, camera, window)
is an index seek and a ranked text search over a common word has to
score the entire match set before it can name the best 24. Those differ
by two orders of magnitude; a p95 across both means nothing.
`opennvr_search_count_seconds` times the exact-total query separately —
it is the one cost this API adds over simply fetching a page, and
watching it is how you decide whether the total is worth keeping exact.

**Was the answer any good?** Nobody labels footage, so there is no
ground truth to score against; these are the honest proxies.
`opennvr_search_query_words_total{state="ignored"}` over `matched` is
the share of each sentence the parser could not use — the one accuracy
signal that needs no human to volunteer it.
`opennvr_search_refinements_total` counts searches that arrived with the
interpretation edited, which means the first parse was wrong in the
operator's view. `opennvr_search_queries_total{outcome="empty"}` is the
top-line "search does not work" number, and it is also the trigger to
reach for semantic retrieval: a rising empty rate followed by a
successful rephrase is vocabulary mismatch, which is the one problem
embeddings actually solve. `opennvr_search_open_rank` is the position of
the result somebody opened — consistently 1–3 means ranking works,
nothing opened at all means the search did not.

**What can search even see?** Recall is capped by enrichment, and no
query tuning lifts that cap. The gap between `opennvr_search_visits` and
`opennvr_search_enriched_visits` is how much of the footage word queries
cannot reach; `opennvr_search_described_visits{kind}` says which
claim kinds exist at all, so "colour search does not work here" can be
answered with the reason rather than a guess. `opennvr_search_skills`
reports what KAI-C has registered and healthy, which is what produces
that coverage — a drop there is tomorrow's recall complaint, and is
worth alerting on today.
`opennvr_search_descriptor_conflicts_total{kind}` counts two skills
disagreeing about the same visit, which is how one quietly going wrong
becomes visible. `opennvr_search_journeys_total{method}` is the honesty
signal for cross-camera routes: mostly `identity` means plates and faces
are carrying the answers, mostly `time-only` means the deployment is
guessing and the answers should be read that way.

The coverage gauges are sampled on a timer rather than computed per
scrape, and `opennvr_search_coverage_age_seconds` says how old the
sample is — a two-minute-old number is fine as long as it admits it.
Nothing here is labelled by camera, by user, or by query text: who
searched for what is not an operational metric, and a search log full of
names and plates is a liability rather than an asset.

Quick check that a target is reachable and authorised, from inside the
compose network:

```bash
docker compose exec opennvr-core \
  curl -s localhost:8100/metrics | head            # KAI-C, no token
docker compose exec opennvr-core sh -c \
  'curl -s -H "Authorization: Bearer $INTERNAL_API_KEY" \
     http://yolov8-adapter:9002/metrics | head'    # adapter, token required
docker compose exec opennvr-core sh -c \
  'curl -s -H "X-Internal-Api-Key: $INTERNAL_API_KEY" \
     localhost:8000/api/v1/system/metrics | head'  # core, site key required
```

## Grafana starter dashboard

Import [`grafana/opennvr-ai-health.json`](grafana/opennvr-ai-health.json)
(Dashboards → New → Import). It assumes a Prometheus datasource and the
scrape config above, and gives you: fleet up/down, client-observed p95
per adapter, request + error rates, per-class detection volume, audio
realtime factor, and Tier-0 stage latency. Treat it as a starting point —
every panel is a single PromQL expression to copy and adapt.

Useful queries to build on:

```promql
# Client-observed p95 per adapter (as callers experience it)
histogram_quantile(0.95, sum by (adapter, le)
  (rate(kaic_proxy_infer_latency_seconds_bucket[5m])))

# Self-reported p95 per task for one adapter
histogram_quantile(0.95, sum by (task, le)
  (rate(adapter_infer_latency_seconds_bucket{adapter="moondream"}[5m])))

# Error ratio per adapter
sum by (adapter) (rate(kaic_proxy_infer_total{result!="ok"}[5m]))
  / sum by (adapter) (rate(kaic_proxy_infer_total[5m]))

# Detections per class per minute (false-positive watch)
sum by (label) (rate(adapter_detections_total[5m])) * 60

# Audio realtime factor, windowed mean (>1 = can't keep up)
rate(adapter_realtime_factor_sum[10m]) / rate(adapter_realtime_factor_count[10m])

# Detector time share of each Tier-0 frame
sum by (stage) (rate(tier0_stage_latency_seconds_sum[5m]))
```

## Model identity & tamper visibility

`adapter_model_info{model, model_version, framework, fingerprint}` is an
info-metric (value always 1; the labels are the payload) refreshed on
every capabilities poll. Join it in PromQL to annotate any panel with the
exact weights that produced the numbers:

```promql
histogram_quantile(0.95, sum by (le) (rate(adapter_infer_latency_seconds_bucket[5m])))
  * on () group_left (model, fingerprint) adapter_model_info
```

A fingerprint label change on a running adapter is the same §11.3 drift
signal KAI-C's tamper detection audits — visible on a chart as a series
break.


## Logs

Every container's stdout is its log, and every service in the compose files
now carries a bounded rotation policy — three 10 MB json files (~30 MB per
container, always). Two consequences: `docker logs --since 1h <container>`
always has the recent story when something goes wrong, and no container can
ever fill the disk by being chatty. There is no flag to turn logging off —
bounded-by-default replaces on/off, because the log you turned off is always
the one you needed.

Reading them, three ways:

**One container, after an incident** (the usual case):

```bash
docker logs --since 1h opennvr_camera_agent
docker logs --since 1h opennvr_detect_pipeline | grep -iE "error|warn"
```

**Everything at once, into a shareable snapshot** — attach this to a bug
report and the whole stack's last hour travels as one file:

```bash
docker compose -f docker-compose.yml -f docker-compose.camera-agent.yml \
  logs --since 1h --no-color > opennvr-logs-$(date +%Y%m%d-%H%M).txt
```

**Live, centrally, in a browser** — opt-in profile `logs` adds
[Dozzle](https://dozzle.dev) at `http://127.0.0.1:9999`, streaming every
`opennvr_*` container side by side with search:

```bash
COMPOSE_PROFILES=logs ./start.sh up      # or add --profile logs to compose
```

Security note, stated plainly: Dozzle mounts the Docker socket read-only,
and any socket access is host-level visibility. That is why the viewer is
OFF by default, binds to loopback only, and belongs on a dev/operator
machine — never on an exposed host. The bounded per-container logs above
need no socket, no extra container, and are always there.

Verbosity per unit: the core honors `OPENNVR_DEBUG=true`, the agent and
pipeline log at INFO with WARN/ERROR reserved for real degradation (see the
system self-check — every silent failure mode is a named ERROR line at
boot), so grep-for-ERROR is a meaningful triage step, not noise.
