# Docker Quickstart

Five minutes from `git clone` to YOLOv8 detection running on your camera feed, using pre-built images from GHCR — no source build, no toolchain, no manual model downloads. If you intend to modify the code rather than just run it, see [CONTRIBUTING.md](CONTRIBUTING.md) and [`docs/LOCAL_SETUP.md`](docs/LOCAL_SETUP.md) for the bare-metal dev path.

## Prerequisites

- **Docker Engine 24+** with Compose v2 (Linux) or **Docker Desktop**
  (macOS / Windows). On a Linux host without Docker, `./start.sh` offers to
  install it from Docker's own repository (`--install-docker` or
  `OPENNVR_INSTALL_DOCKER=1` says yes unattended).
- **x86-64 (amd64) or ARM64.** `opennvr-core`, `detect-pipeline`,
  `camera-agent` and `yolov8-weights` publish both. The AI adapter images
  (`yolov8-adapter`, `moondream-adapter`, `whisper-adapter`,
  `piper-adapter`, ...) are built in the separate
  [`open-nvr/ai-adapter`](https://github.com/open-nvr/ai-adapter) repo and
  **older pinned tags are amd64-only** — see
  [ARM64 / Apple Silicon](#no-matching-manifest-for-linuxarm64v8-apple-silicon--arm) below.
- **8 GB RAM** recommended (4 GB will work, but YOLOv8 cold-start is
  tight).
- **macOS / Windows: check Docker Desktop's VM allowance.** Every
  container shares one VM whose CPUs/RAM are a Docker Desktop setting
  (Settings → Resources; WSL2 backend: `%UserProfile%\.wslconfig`) and
  the default is often half the machine. Give it ≥4 CPUs and ≥6 GB
  (≥8 GB if you run the camera-agent with the bundled LLM container).
  The installer measures the allowance and warns when it's undersized —
  it cannot raise it for you.
- **Disk: about 10 GB free for OpenNVR itself**, plus room for recordings.
  A default install downloads about 7 GB of images (more with apps or the
  camera agent's local LLM); the database and the app are small. The
  launcher stops with less than 2 GB free and warns below 8 GB, because a
  release upgrade or a new model may then not fit. Recordings grow with
  cameras and retention: 1080p H.264 recorded 24×7 is roughly 25 GB per
  camera per week.
- A camera with **ONVIF or RTSP** support. Most modern IP cameras
  qualify. Phone webcams via apps like IP Webcam also work for testing.

## standard stack — NVR + YOLOv8

**One command:**

```bash
git clone https://github.com/open-nvr/open-nvr.git
cd open-nvr
./start.sh            # Windows: start.ps1
```

On a fresh checkout `./start.sh` creates `.env`, generates all secrets, walks you
through a few settings (Enter accepts the local defaults), optionally sets up an
example (pick **Camera Agent** to bring up core + agent together), then builds and
starts the stack and prints the first-time setup token. Run it again later to
**start as-is** or **reconfigure**; `./start.sh up` starts without prompting.

<details>
<summary>Prefer to drive Compose by hand?</summary>

```bash
cp .env.example .env
./scripts/generate-secrets.sh --write          # Windows: .\scripts\generate-secrets.ps1 -Write
docker compose up -d
```

The launcher also picks a bindable WebRTC ICE port and pre-flights every
published port before starting. Driving Compose by hand skips both, so on
Windows — where WinNAT reserves port ranges that are re-rolled at every
boot — a collision surfaces as an opaque `ports are not available` error
rather than an explanation. Set `WEBRTC_ICE_PORT` in `.env` if you hit
one. See #298.

</details>

The generate-secrets script writes cryptographically random values into
`.env` for the four secrets the core validates at boot (`SECRET_KEY`,
`CREDENTIAL_ENCRYPTION_KEY`, `INTERNAL_API_KEY`, `MEDIAMTX_SECRET`) plus
the PostgreSQL password. **There are no shipped default credentials** —
the core refuses to boot if any of those four are placeholders or shorter
than the minimum length.

### First boot

On first start the core prints a **setup token** to its log. Grab it:

```bash
docker compose logs opennvr-core | grep -i 'setup token'
```

Open <http://localhost:8000>, paste the token on the setup screen, choose
an admin username and password, and you're in. The token is single-use —
subsequent restarts skip the setup flow because an admin already exists.

### What you should see

```bash
docker compose ps
```

```
NAME                                STATUS
opennvr_core                        Up (healthy)
opennvr_db                          Up (healthy)
opennvr_mediamtx                    Up (healthy)
opennvr_nats                        Up (healthy)
opennvr_yolov8_adapter              Up (healthy)
opennvr_yolov8_weights_init         Exited (0)         # one-shot, done
opennvr_mediamtx_certs_init         Exited (0)         # one-shot, done
```

The two `Exited (0)` rows are correct — they're init containers that
finish after their setup work is done.

### Endpoints

| Service | URL |
|---|---|
| Web UI | <http://localhost:8000> |
| API docs (OpenAPI / Swagger) | <http://localhost:8000/docs> |
| MediaMTX HLS playback | <http://localhost:8888> — needs `OPENNVR_DEBUG_PORTS=1` |
| MediaMTX WebRTC | <http://localhost:8889> — needs `OPENNVR_DEBUG_PORTS=1` |

MediaMTX’s HLS, WebRTC, playback and admin ports are **not published on
the host by default** — browsers reach them through nginx (`/hls/`,
`/webrtc/`, `/playback/`), so publishing them only widens the surface for
one unbindable port to take the whole service down. Set
`OPENNVR_DEBUG_PORTS=1` in `.env` to publish them on loopback for debugging.

The MediaMTX endpoints are gated by JWT — the frontend handles the
exchange transparently when you open a stream from the web UI.

## Adding the camera-agent voice overlay

Once standard stack is running, the camera-agent overlay layers Whisper STT,
Piper TTS, and an Ollama-hosted LLM on top so you can talk to your
cameras. The simplest way is `./start.sh reconfigure` and picking
**Camera Agent**. By hand, add it in `.env` and let the launcher start it
(it adds the hardware flavour and the apps overlay the agent needs):

```bash
# in .env
OPENNVR_EXAMPLE_COMPOSE=docker-compose.camera-agent.yml
OPENNVR_EXAMPLE_PROFILE=camera-agent

./start.sh up

# Pull the LLM model the agent uses (~2 GB, one-time)
docker compose --profile camera-agent run --rm ollama-model-pull
```

Open <http://localhost:9100/demo>, click "Start", and ask
*"is there a person at the front door?"* — the agent fetches a live
frame, runs YOLOv8 + BLIP via tool calls, and speaks the answer back.

## Compose file reference

The repo ships one base stack plus optional overlays. Name the overlays and
profiles you want in `.env` (`OPENNVR_EXAMPLE_COMPOSE`,
`OPENNVR_EXAMPLE_PROFILE`) and run `./start.sh up`: the launcher adds the
hardware flavour (Intel, NVIDIA, Qualcomm, ...) and the default apps, and
writes the resolved set to `.env` as `COMPOSE_FILE`. After that, a plain
`docker compose ...` in this folder uses the same set. Passing `-f` by
hand replaces it, dropping the flavour and the apps.

| File | What it is | How to use |
|---|---|---|
| `docker-compose.yml` | **Core stack** — Postgres, MediaMTX, NATS, the YOLOv8 adapter, `opennvr-core` (backend + frontend + KAI-C), and nginx. | always included: `./start.sh up` |
| `docker-compose.apps.yml` | **Detector apps overlay** — every App Catalog app (intrusion, loitering, LPR, …), each also under its own profile, plus the enrichment adapters: the captioner (profile `descriptions`, enabled by `start.sh` when the description flags are on), the embedders (`embeddings`) and the speech adapter for voice search (`voice`, `VOICE_SEARCH=on`) (`--profile license-plate-recognition` starts that app and its adapters alone — what the installer's app picker persists). Two of them — occupancy-counting and footage-search — are ON BY DEFAULT via `start.sh`/`start.ps1` (profile `default-apps`; neither needs an extra adapter, model or GPU — occupancy-counting rides the always-on Tier-0 stream, footage-search consumes nothing at all and just queries the event store; opt out with `OPENNVR_DEFAULT_APPS=off` in `.env`). | everything else: `docker compose up -d <id>` from the App Catalog, or the id in `OPENNVR_EXAMPLE_PROFILE` |
| `docker-compose.camera-agent.yml` | **Camera-agent overlay** — the voice/chat agent plus its Piper and Ollama adapters (the captioner and the speech adapter it depends on are in the apps overlay, which `start.sh` adds with this file). | `OPENNVR_EXAMPLE_COMPOSE=docker-compose.camera-agent.yml` and `OPENNVR_EXAMPLE_PROFILE=camera-agent` (or `camera-agent-chat`) in `.env`, then `./start.sh up` |
| `docker-compose.installer.yml` | **App-installer** — the single privileged reconciler for one-click installs (holds the Docker socket). Opt-in only. | `APP_INSTALLER=on` and `APPS_INSTALL_ENABLED=true` in `.env`, then `./start.sh up` |

MediaMTX config lives in `mediamtx.docker.yml` (mounted into the container);
`mediamtx.yml` / `mediamtx.local.yml` are for running MediaMTX outside Docker.

## Common operations

Run these in the OpenNVR folder after `./start.sh` has started the stack
once: plain `docker compose` then uses the same files the launcher chose.

```bash
# Stop everything
docker compose down

# Tail logs (all services, or a specific one)
docker compose logs -f
docker compose logs -f opennvr-core

# Restart a single service after editing .env
docker compose restart opennvr-core
```

### Upgrading to a new release

`.env` pins the images to a release (`CORE_TAG`, `ADAPTER_TAG`), so
`docker compose pull` alone re-fetches the version you already run. A
release also changes the compose files, so the checkout moves with it.
Replace `X.Y.Z` with the release you are moving to, and read its
**Upgrading** note in [`CHANGELOG.md`](CHANGELOG.md) first: some releases
need a new `.env` value.

```bash
# 1. Back up the database. Dump inside the container and copy the file
#    out (in PowerShell, never redirect pg_dump with ">": it corrupts it).
docker exec opennvr_db sh -c 'pg_dump -U "$POSTGRES_USER" -Fc -d "$POSTGRES_DB" -f /tmp/opennvr.dump'
docker cp opennvr_db:/tmp/opennvr.dump ./opennvr-before-X.Y.Z.dump

# 2. Move the checkout to the release. Git refuses if you changed a
#    tracked file; keep your change somewhere else first.
git fetch --tags
git checkout -B opennvr-release vX.Y.Z

# 3. In .env, pin the images to that release:
#      CORE_TAG=X.Y.Z
#      ADAPTER_TAG=X.Y.Z

# 4. Start it. Images are pulled and the database migrates on boot.
./start.sh up            # Windows: .\start.ps1 up

# 5. Once it is up, drop the previous release's image tags. Nothing
#    removes them otherwise, and three releases fill a small disk.
./start.sh prune
```

To go back, restore the dump into a stopped core, check out the previous
tag and set the previous pins:
`docker exec -i opennvr_db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < opennvr-before-X.Y.Z.dump`
(from bash; in PowerShell, `docker cp` the file into the container and
restore from there).

## Connect Home Assistant

Once the stack is up: create an API token (*Settings → API Tokens*, the
Home Assistant preset), add an **MQTT** integration in OpenNVR pointing at
the broker Home Assistant uses, with discovery on — and Home Assistant
lists every camera, zone and app as a device. Details, automations and
troubleshooting: [docs/HOME_ASSISTANT_USER_GUIDE.md](docs/HOME_ASSISTANT_USER_GUIDE.md).

## Customisation

### Turn off object detection entirely

Running OpenNVR for models that aren't about detection (captioning/VQA,
LPR, face recognition, your own adapters) — or just as an NVR? Two lines:

```bash
# .env
DETECT_PIPELINE_ENABLED=false
```

then `./start.sh up`. The Tier-0 detection loop idles (zero inference,
zero decode), while recording, playback, live view, the camera-agent, and
every other adapter keep working. Flip it back to `true` any time.

### Change recording storage location

Recording volume is mapped via `RECORDINGS_PATH` in `.env`. Defaults to
`./recordings` (relative to the compose file). Set an absolute path for
production:

```bash
# Linux
RECORDINGS_PATH=/var/lib/opennvr/recordings

# macOS
RECORDINGS_PATH=/Users/Shared/opennvr-recordings

# Windows
RECORDINGS_PATH=D:/opennvr-recordings
```

Then `docker compose up -d` to remount.

### Recordings on a NAS (NFS)

`RECORDINGS_PATH` can be a folder on a NAS, mounted on the host over NFS.
One rule decides whether it works: **the recorder and the backend both
run as user id 1000, and that user must be able to create and delete
files in the folder.** NFS (version 3 in particular) trusts the numeric
user id the client sends, so what matters is what the NAS does with id
1000, not the name of the user you log in with.

1. Mount the share on the host, and make it come back after a reboot
   (`/etc/fstab`):

   ```
   nas.lan:/volume1/opennvr  /mnt/opennvr-recordings  nfs  rw,hard,noatime,_netdev,nofail  0  0
   ```

2. Let id 1000 write there. Any one of these:

   - **Map every client user to one NAS user that owns the folder.**
     Synology: the share's NFS rule, Squash = "Map all users to admin".
     TrueNAS: the share's Mapall User and Group. A Linux NFS server:
     `rw,sync,no_subtree_check,all_squash,anonuid=1000,anongid=1000`.
   - **Give the folder to id 1000 on the NAS** (`chown -R 1000:1000` on
     the exported folder) and export it without mapping.

   "Map root" options (`no_root_squash`, "Map root to admin") are not
   enough by themselves: nothing in OpenNVR writes recordings as root.

3. Check it from the host, as id 1000, before starting the stack:

   ```bash
   sudo -u '#1000' sh -c 'touch /mnt/opennvr-recordings/.probe && rm /mnt/opennvr-recordings/.probe' && echo writable
   ```

4. Point OpenNVR at it and start:

   ```bash
   # .env
   RECORDINGS_PATH=/mnt/opennvr-recordings
   ```

When the folder is not writable, core says so at every start, in
`docker logs opennvr_core`: "the recordings folder is not writable".
Nothing is recorded until that line is gone.

Two things to know:

- **If the NAS is not mounted when the stack starts, Docker uses the
  empty mount point, which is a folder on the local disk**, and
  recordings quietly go there. Make the unmounted mount point
  unwritable so this fails loudly instead:
  `sudo umount /mnt/opennvr-recordings; sudo chmod 000 /mnt/opennvr-recordings; sudo mount /mnt/opennvr-recordings`.
- Do not change the compose files to run the recorder or core as root
  (`user: "0:0"`) to get past a permission error. It works until the
  two disagree about who owns a file, and then retention and camera
  deletion cannot remove recordings.

The same applies to any NFS server (QNAP, Proxmox, a Linux box). SMB
shares work the same way with the mount's `uid=1000,gid=1000` options.

### Use a different YOLOv8 model

The default is `yolov8n` (nano, ~6 MB). Because Ultralytics retired the pre-built ONNX from its public URLs, the standard stack init container downloads the official `yolov8n.pt` checkpoint and exports it to ONNX with `ultralytics` on first boot — one-time, takes 1–3 min on x86 and 10–15 min on a Raspberry Pi 5, cached on the `opennvr_yolov8_weights` volume thereafter.

If you have a fine-tuned model or a private mirror that already serves a pre-built ONNX, point `YOLOV8_WEIGHTS_URL` at it in `.env`; the init container skips the `.pt` → ONNX export entirely:

```bash
YOLOV8_WEIGHTS_URL=https://example.com/internal/yolov8s-people.onnx
```

To pin a different upstream checkpoint instead, override `YOLOV8_PT_URL` (any `yolov8{n,s,m,l,x}.pt` URL from the ultralytics assets releases).

Wipe the cached weights volume to force a re-download/re-export after changing either:

```bash
docker compose down
docker volume rm open-nvr_opennvr_yolov8_weights
docker compose up -d
```

### Change the admin password

Use the web UI: profile menu → change password. Don't try to do it via
`.env` — admin credentials live in the database, not in environment
variables.

### Increase log verbosity

```bash
LOG_LEVEL=DEBUG
```

in `.env`, then restart `opennvr-core`. Note this is verbose — only flip
it for troubleshooting.

## Troubleshooting

### "no matching manifest for linux/arm64/v8" (Apple Silicon / ARM)

The pull aborts partway through with something like:

```
 ✘ Image ghcr.io/open-nvr/yolov8-adapter:0.1.1  Error no matching manifest
   for linux/arm64/v8 in the manifest list entries
Error response from daemon: no matching manifest for linux/arm64/v8 in the
manifest list entries: no match for platform in manifest: not found
```

That image has no ARM64 build. The daemon names the platform but not the
cause, and every other image in the pull reports `Interrupted` — which
looks like a network failure and is not.

`./scripts/install.sh` (and `install.ps1`) now check every pinned image's
manifest list *before* pulling and print the full list of images that lack
a build for your architecture, so you find out in one shot rather than one
image at a time.

**Fixing it depends on which image is named:**

- **`core`, `detect-pipeline`, `camera-agent`** — built
  in this repo and published for `linux/amd64` **and** `linux/arm64`. If one
  of these is named, you are on a tag published before ARM64 support landed;
  move to `:main`/`:latest` or a release tag newer than that.
- **`*-adapter`** — built in
  [`open-nvr/ai-adapter`](https://github.com/open-nvr/ai-adapter).
  ARM64 manifest lists start at adapter tag **0.1.3**; tags 0.1.1 and
  earlier are amd64-only. The current `.env.example` pin is **0.1.4**, so a
  fresh install is already clear of this. If you are named one of these,
  your `.env` carries a stale `ADAPTER_TAG` — raise it to 0.1.3 or later,
  or run the adapters emulated.

**Running the amd64 images under emulation** works and is the fastest way to
get a demo up on an M-series Mac, at a real cost in inference latency:

1. Docker Desktop → **Settings → General → "Use Rosetta for x86_64/amd64
   emulation on Apple Silicon"** → Apply & restart. (Without this, emulated
   containers frequently fail to start at all rather than merely running
   slowly.)
2. Re-run the installer with the opt-in flag:

   ```bash
   OPENNVR_ALLOW_EMULATION=1 ./scripts/install.sh
   ```

   ```powershell
   $env:OPENNVR_ALLOW_EMULATION = "1"; .\scripts\install.ps1
   ```

   This exports `DOCKER_DEFAULT_PLATFORM=linux/amd64` for the pull and every
   subsequent `docker compose` call, so the stack does not come up half
   emulated and half native.

Emulation is a workaround, not a supported configuration — treat detection
throughput numbers measured this way as meaningless.

### Core refuses to start: "Refusing to boot on placeholder secret"

You skipped the `generate-secrets.sh` step or `.env` still has the
`dev_` defaults from `.env.example`. Re-run:

```bash
./scripts/generate-secrets.sh --write
docker compose up -d
```

### Port already in use

Another service is listening on 8000, 8888, 8889, or 5432. Find and
stop it, or override the host-side port in
`docker-compose.yml` (change `"127.0.0.1:8000:8000"` to
`"127.0.0.1:8080:8000"` for example).

### YOLOv8 adapter never goes healthy

Check the init container's logs:

```bash
docker compose logs yolov8-weights-init
```

The init container downloads `yolov8n.pt` (with retries) and exports it to ONNX via `ultralytics`. Failure modes worth checking: a network blocked from reaching `github.com/ultralytics/assets/releases/...` (set `YOLOV8_PT_URL` to your own mirror); pip can't install `ultralytics` (offline or proxied environment — same fix, host the wheels on a private index, or set `YOLOV8_WEIGHTS_URL` to a pre-built ONNX you already have). The container retries transient errors five times with backoff before failing.

### Camera shows up but no detections

Check the inference event bus:

```bash
docker compose logs nats
docker compose logs opennvr-core | grep -i kai_c
```

KAI-C polls the YOLOv8 adapter on a per-camera schedule; if the schedule
is paused (e.g., camera is offline), no events fire. The web UI's
"Cameras" page shows the current schedule state.

### Disk filling up

```bash
docker system df              # see where the space went
docker system prune -a        # ⚠ removes ALL unused Docker data, not just OpenNVR
```

For OpenNVR specifically, recordings under `RECORDINGS_PATH` grow most
aggressively. Configure retention in the web UI's per-camera settings.

## Production deployment

standard stack is intended for the demo + homelab use case. For an internet-
facing deployment you'll want:

1. **Front the service with a real reverse proxy.** Caddy, Traefik, or
   nginx with a real TLS certificate. Don't expose 127.0.0.1:8000
   directly.
2. **Keep Docker bridge networking enabled.** Discover cameras through
   explicit IPs or operator-approved unicast subnet scanning; do not expose
   the application stack through host networking.
3. **Restrict the MediaMTX listeners.** The standard stack compose binds them
   to 127.0.0.1; expose only via your reverse proxy with auth.
4. **Back up the database.** The `opennvr_db_data` volume holds your
   camera list, user accounts, and audit log.
5. **Configure retention.** Default retention is 7 days per camera —
   adjust per-camera in the web UI based on your disk budget.

Full production hardening checklist in
[`docs/SECURITY_ARCHITECTURE.md`](docs/SECURITY_ARCHITECTURE.md).

## Next steps

1. **Add a camera.** Web UI → Cameras → Add. ONVIF discovery is the
   easiest route; RTSP URL works if ONVIF isn't supported.
2. **Configure AI detection.** Web UI → AI Models. YOLOv8 is enabled by
   default in standard stack; toggle per-camera as needed.
3. **Configure retention.** Web UI → Cameras → per-camera recording
   settings. Default is 7 days.
4. **Browse the API.** <http://localhost:8000/docs> — every endpoint is
   documented with example payloads.

## Support

User questions go in [Discussions](https://github.com/open-nvr/open-nvr/discussions); bug reports in [Issues](https://github.com/open-nvr/open-nvr/issues); security via [SECURITY.md](SECURITY.md). If you want to send patches back, [CONTRIBUTING.md](CONTRIBUTING.md) covers the flow.
