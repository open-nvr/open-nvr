#!/usr/bin/env python3
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""An ROV's dive on a running OpenNVR, with one command.

    python3 examples/seabed-survey/demo/dive.py

A small ROV dives, surveys the bottom line by line and comes up. The
Missions page shows its camera, its depth and what it finds, live; after it
the mission report and the litter list (CSV) are saved.

Real: the footage (an ROV over a harbour's floor in Marseille, from the
SeaClear data set, a part our model was not trained on), what the model
finds in it, and the autopilot (ArduSub, a BlueROV2's own). Not real: the
ROV (a simulator, so the picture does not follow its dive), its pilot (a
program) and its position under water: a small ROV has none, unless it
carries an acoustic positioning system, which the simulator stands in for.

Needs Docker and a running OpenNVR (./start.sh). Python alone, no packages.
Everything it adds is a Docker project of its own, "rov-demo"; --down
removes it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "scripts"))

import demo_stack  # noqa: E402
from demo_stack import (  # noqa: E402
    Core, Stop, camera, docker, have_image, leave_the_sites_own, pick, switch_on, wait)

OUT = HERE / "out"
CLIPS = HERE / "clips"
PROJECT = "rov-demo"
CAMERA = "demo-rov"
APPS = ("mavlink-bridge", "seabed-survey")
PLAYER = "bluenviron/mediamtx:1.15.5-ffmpeg"

#: The footage: SeaClear Marine Debris Dataset, CC BY 4.0 (Djuras, Ilioudi,
#: Wolf, Palunko, De Schutter; doi:10.4121/4f1dff25-e157-4399-a5d4-478055461689),
#: read from its mirror on Hugging Face. These rows are the last fifth of the
#: Marseille recordings: the part kept back when our seabed model was trained.
DATASET = "dronefreak/Seaclear-Marine-Debris"
ROWS = (7683, 8371)
FRAME = re.compile(r"/Cam1_[\d_]+\.mp4_\d+\.jpg$")
#: Played at about a third of its speed. A find counts once it has been in view
#: for 1.5 s, and a laptop without a graphics card looks about once a second.
FPS = 8

MODEL = "seabed-yolox-s"
MODEL_FILE = "seabed-yolox-s-1280.onnx"
MODEL_URL = ("https://github.com/open-nvr/ai-adapter/releases/download/seabed-detection-v1.0.0/"
             + MODEL_FILE)

compose = partial(demo_stack.compose, HERE / "compose.yml")
ours = partial(demo_stack.ours, PROJECT)


# ── what it needs, once ────────────────────────────────────────────


def get(url: str, tries: int = 4) -> bytes:
    for left in reversed(range(tries)):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except OSError:
            if not left:
                raise
            time.sleep(2 * (tries - left))
    raise AssertionError


def make_clip(to: Path) -> None:
    """The recordings' pictures, put back together as the film they were."""
    frames = OUT / "frames"
    shutil.rmtree(frames, ignore_errors=True)
    frames.mkdir(parents=True)
    rows = []
    for at in range(ROWS[0], ROWS[1], 100):
        q = urllib.parse.urlencode({"dataset": DATASET, "config": "default", "split": "train",
                                    "offset": at, "length": min(100, ROWS[1] - at)})
        rows += json.loads(get(f"https://datasets-server.huggingface.co/rows?{q}"))["rows"]
    films = sorted((r["row"]["file_name"], r["row"]["image"]["src"]) for r in rows
                   if FRAME.search(r["row"]["file_name"]))
    if len(films) < 300:
        raise OSError(f"only {len(films)} pictures there; the mirror has changed")

    def save(n: int, src: str) -> None:
        (frames / f"{n:05d}.jpg").write_bytes(get(src))
    with ThreadPoolExecutor(12) as pool:
        list(pool.map(save, range(len(films)), [src for _name, src in films]))
    part = OUT / "rov.part.mp4"
    docker("run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{OUT}:/out",
           "--entrypoint", "ffmpeg", PLAYER, "-y", "-loglevel", "error", "-framerate", str(FPS),
           "-i", "/out/frames/%05d.jpg", "-c:v", "libx264", "-preset", "medium", "-crf", "21",
           "-pix_fmt", "yuv420p", "-g", "16", "-movflags", "+faststart", f"/out/{part.name}")
    shutil.move(part, to)
    shutil.rmtree(frames)


def clip(given: str | None) -> None:
    CLIPS.mkdir(exist_ok=True)
    src = Path(given).expanduser() if given else next(iter(sorted(CLIPS.glob("rov.*"))), None)
    if src is None:
        src = CLIPS / "rov.mp4"
        print("   No footage yet: fetching a real ROV's (SeaClear data set, CC BY 4.0; once)")
        try:
            make_clip(src)
        except (OSError, KeyError, ValueError) as exc:
            raise Stop(f"could not fetch it ({exc}). Put an ROV's footage at "
                       f"{CLIPS}/rov.mp4") from None
    if not src.is_file():
        raise Stop(f"no such clip: {src}")
    to = OUT / "clips"
    to.mkdir(parents=True, exist_ok=True)
    dst = to / f"{CAMERA}{src.suffix.lower()}"
    for old in to.glob(f"{CAMERA}.*"):
        if old != dst:
            old.unlink()
    if not dst.exists() or dst.stat().st_size != src.stat().st_size:
        shutil.copyfile(src, dst)


def model(core: Core) -> dict:
    out = core.must("GET", "/ai-models/detector")
    return next((e for e in out.get("entries") or [] if e["id"] == MODEL), {}) | {
        "cameras": out.get("camera_models") or []}


def install_model(core: Core) -> None:
    """Into the detector's weights volume, as detect-pipeline/README.md does it
    by hand. The detector checks the file's SHA-256 itself."""
    if model(core).get("installed"):
        return
    print("   Installing the seabed model (36 MB) and restarting the detector")
    OUT.mkdir(parents=True, exist_ok=True)
    file = OUT / MODEL_FILE
    try:
        file.write_bytes(get(MODEL_URL))
    except OSError as exc:
        raise Stop(f"could not fetch {MODEL_URL}: {exc}") from None
    mounts = json.loads(docker("inspect", "opennvr_detect_pipeline", "--format", "{{json .Mounts}}"))
    weights = next(m for m in mounts if m["Destination"] == "/app/model_weights")
    docker("run", "--rm", "-v", f"{weights.get('Name') or weights['Source']}:/weights",
           "-v", f"{OUT}:/src:ro", "--entrypoint", "sh", PLAYER, "-c",
           f"cp /src/{MODEL_FILE} /weights/ && chmod 644 /weights/{MODEL_FILE}")
    file.unlink()
    docker("restart", "opennvr_detect_pipeline")
    wait("the detector to see the model", lambda: model(core).get("installed"), 120)


def look_under_water(core: Core, camera_id: int) -> None:
    """The ROV's camera runs the seabed model; the site's others keep theirs."""
    if not model(core).get("installed"):
        raise Stop("the seabed model is not installed. Run this once with --install-model: it "
                   "fetches the model and restarts OpenNVR's detector (a few seconds without "
                   "detections on every camera)")
    path = f"/cameras/{camera_id}/detection-settings"
    now = core.must("GET", path)["detection"]
    # No motion gate: under a gliding camera the whole picture moves.
    want = now | {"profile": "seabed", "motion_enabled": False}
    if now != want:
        core.must("PUT", path, want)

    def runs() -> bool:
        mine = next((c for c in model(core)["cameras"] if c["camera"] == f"cam{camera_id}"), {})
        return mine.get("model", "").startswith(MODEL) and not mine.get("problem")
    wait("the detector to use the seabed model on the ROV's camera", runs, 120)


def write_configs(camera_id: int) -> None:
    common = {"opennvr_url": "http://opennvr-core:8000", "contract_port": 9200}
    configs = {
        "bridge": common | {"nats_url": "nats://nats:4222", "nats_token": "@KEY@", "vehicles": [
            {"name": "rov-1", "connection": "tcp:vehicle:5762", "camera": camera_id}]},
        "survey": common | {"contract_port": 9217, "contract_bind_host": "0.0.0.0",
                            "contract_host": "seabed-survey", "refresh_s": 5,
                            # What is asked for here is this dive.
                            "lookback_hours": 1, "dive_gap_s": 20}}
    (OUT / "config").mkdir(parents=True, exist_ok=True)
    for name, cfg in configs.items():
        (OUT / "config" / f"{name}.yml").write_text(json.dumps(cfg, indent=1))   # JSON is YAML


# ── the dive ───────────────────────────────────────────────────────


def spoken(label: str) -> str:
    """tire_rubber -> tire (rubber)"""
    item, _, what = label.rpartition("_")
    if not item or item in ("animal", "rov"):
        return what
    return f"{item.replace('_', ' ')} ({what})"


def finds(core: Core, camera_id: int, since: str) -> list[dict]:
    q = urllib.parse.urlencode({"start": since})
    status, out = core.ask("GET", f"/vehicles/{camera_id}/findings?{q}")
    return out.get("findings") or [] if status == 200 else []


def follow(core: Core, camera_id: int, env: dict[str, str], depth: float) -> list[dict]:
    """Fly the dive, and say what the camera finds as it finds it."""
    since = datetime.now(UTC).isoformat()
    pilot = subprocess.Popen(
        demo_stack.compose_command(HERE / "compose.yml", "--profile", "pilot", "run", "--rm", "-T",
                                   "pilot", "dive", "tcp:vehicle:5760", str(depth)),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=os.environ | env,
        start_new_session=True)                     # Ctrl+C is ours to pass on
    threading.Thread(target=lambda: [print(ln, end="", flush=True) for ln in pilot.stdout],
                     daemon=True).start()
    said: set[str] = set()
    try:
        while pilot.poll() is None:
            time.sleep(2)
            for f in finds(core, camera_id, since):
                where = f.get("where") or {}
                # The vehicle's own parts are no find; each kind is said once.
                if f["label"] in said or f["label"].startswith("rov_") or where.get("depth_m") is None:
                    continue
                said.add(f["label"])
                print(f"            FOUND  {spoken(f['label'])}, {f['score']:.0%} sure, "
                      f"at {where['depth_m']:.1f} m", flush=True)
    except KeyboardInterrupt:
        print("\nStopping: the ROV comes up first", flush=True)
        docker("stop", *docker("ps", "-q", "--filter", f"label=com.docker.compose.project={PROJECT}",
                               "--filter", "label=com.docker.compose.service=pilot").split())
        raise
    # Out of the water. Left alone with its motors off, the simulated ROV
    # would sink, and Missions would show it.
    compose(env, "stop", "-t", "1", "rov")
    if pilot.returncode:
        raise Stop(f"the dive was cut short: {pilot.stderr.read().strip()[-400:]}")
    return finds(core, camera_id, since)


def run(args: argparse.Namespace) -> None:
    env = demo_stack.find_stack(OUT, 12)
    core = Core()

    print("1. Setting the stage (the first time takes a few minutes)")
    leave_the_sites_own(core, PROJECT, APPS)
    if args.install_model:
        install_model(core)
    elif not model(core).get("installed"):
        look_under_water(core, 0)                   # says what to do
    clip(args.clip)
    compose(env, "up", "-d", "cameras")
    cam = camera(core, CAMERA, env["DEMO_CAMERAS_IP"], PROJECT)
    write_configs(cam)
    # Once: a build asks the internet for its base image even when nothing has
    # changed, and the room the demo is shown in may have none.
    if args.build or not all(have_image(f"opennvr/{a}:demo") for a in APPS):
        compose(env, "build", *APPS)
    # A fresh ROV each time: full battery, at the surface.
    compose(env, "up", "-d", "--force-recreate", "--no-build", "rov", *APPS)
    for app in APPS:
        switch_on(core, app)
    pick(core, "seabed-survey", cam)                # also has litter tracked on it
    look_under_water(core, cam)
    print(f"   Camera {CAMERA}, a simulated ArduSub ROV, two apps, our seabed model")

    print("2. The ROV gets ready (about a minute)")
    looking = datetime.now(UTC).isoformat()
    compose(env, "--profile", "pilot", "run", "--rm", "-T", "pilot", "ready", "tcp:vehicle:5760")
    t0 = datetime.now(UTC).isoformat()
    wait("its position in OpenNVR", lambda: any(
        v["camera_id"] == cam and v["last"]["t"] >= t0 for v in core.must("GET", "/vehicles")), 60)
    wait("the model's first find", lambda: finds(core, cam, looking), 150, 2)
    print("   rov-1: at the surface, its camera is on")

    print("\n   Ready. Open OpenNVR in a browser, on Missions.")
    if not args.yes:
        input("   Press Enter to dive... ")

    print("\n3. The dive")
    found = follow(core, cam, env, args.depth)

    print("4. The reports")
    time.sleep(6)                                   # the last finds are on their way
    (OUT / "dive-report.html").write_text(core.must("GET", f"/vehicles/{cam}/report?format=html"))
    print(f"   {OUT / 'dive-report.html'}")
    out = core.must("POST", "/apps/seabed-survey/actions/export_csv", {})
    if not out.get("csv"):
        raise Stop(f"Seabed Survey has no list of this dive: {str(out)[:300]}")
    (OUT / "litter.csv").write_text(out["csv"])
    print(f"   {OUT / 'litter.csv'}")
    if not found:
        raise Stop("the camera found nothing on this dive")


def down() -> None:
    env = {"DEMO_OUT": str(OUT), "INTERNAL_API_KEY": "unused"}
    try:
        env = demo_stack.find_stack(OUT, 12)
        core = Core()
        for app in APPS:
            if ours(app):
                core.ask("POST", f"/apps/{app}/disable")
    except Stop as exc:
        print(f"OpenNVR was not told: {exc}")
    compose(env, "--profile", "*", "down")
    print(f"Removed. In OpenNVR the camera {CAMERA} stays, with its recordings; the two apps are "
          "off. The seabed model stays installed; only that camera uses it.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--yes", action="store_true", help="a rehearsal: dive without waiting for Enter")
    ap.add_argument("--depth", type=float, default=6.0, help="metres, of the first lines (6)")
    ap.add_argument("--clip", help="your own ROV's footage")
    ap.add_argument("--install-model", action="store_true",
                    help="once: fetch the seabed model and restart OpenNVR's detector")
    ap.add_argument("--build", action="store_true", help="build the two apps again, after a "
                                                         "change to their code")
    ap.add_argument("--down", action="store_true", help="remove what the demo added")
    args = ap.parse_args()
    if not 2 <= args.depth <= 50:
        ap.error("--depth is between 2 and 50")
    try:
        down() if args.down else run(args)
    except Stop as exc:
        print(f"\nStopped: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped here.")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
