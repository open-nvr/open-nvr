#!/usr/bin/env python3
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The whole story on a running OpenNVR, with one command.

    python3 examples/drone-dispatch/demo/stack/demo.py

A person walks past a fixed camera; OpenNVR's detector finds them and the
Intrusion app raises an alert; a workflow asks the guard; on yes the drone
takes off and flies to that person; the Missions page shows it live; it
comes home and the mission report is saved.

Real: the detection, the alert, the workflow, the answer, both autopilots'
own flight code. Not real: the drone (a simulator), both cameras (clips on
a loop, so the drone's picture does not follow its flight), and where the
camera's ground is (made up, unless --ground gives surveyed spots).

Needs Docker and a running OpenNVR (./start.sh). Python alone, no packages.
Everything it adds is a Docker project of its own, "drone-demo"; --down
removes it.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
import select
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEMO = HERE.parent
REPO = HERE.parents[3]
OUT = DEMO / "out" / "stack"
CLIPS = DEMO / "clips"
CORE = "opennvr_core"
WORKFLOW = "Drone demo: send it to the person"
YARD, DRONE = "demo-yard", "demo-drone"
APPS = ("intrusion-detection", "mavlink-bridge", "drone-dispatch")
YES, NO = "Send the drone", "Not now"
#: OpenCV's own sample: people crossing a yard under a fixed camera.
YARD_CLIP_URL = "https://raw.githubusercontent.com/opencv/opencv/4.10.0/samples/data/vtest.avi"

#: Where the simulated drone sits (demo/compose.yml), and the yard: metres
#: east and north of it. The four spots are the sample clip's road, at made-up
#: places on the ground.
HOME = (12.9716, 77.5946)
YARD_AT = (0.0, 110.0)
SPOTS = [((0.02, 0.30), (-22, 22)), ((0.70, 0.27), (22, 22)),
         ((1.00, 0.70), (10, -18)), ((0.30, 0.80), (-8, -18))]

#: Runs inside core, as scripts/fakecams/register_fake_cameras.py does: it
#: signs in as the first administrator with core's own key, so no password is
#: asked for and no token leaves the container. One JSON request a line.
IN_CORE = r"""
import json, os, sys, urllib.error, urllib.request, warnings
warnings.filterwarnings("ignore")
sys.path.insert(0, "/app/server"); os.chdir("/app/server")
from core.auth import create_access_token
from core.database import SessionLocal
from models import User
def token():
    db = SessionLocal()
    try:
        u = (db.query(User).filter(User.is_active.is_(True), User.is_superuser.is_(True))
             .order_by(User.id).first())
        return create_access_token({"sub": u.username}) if u else None
    finally:
        db.close()
for line in sys.stdin:
    q = json.loads(line); t = token()
    if t is None:
        out = [0, "OpenNVR has no administrator yet: finish its set-up page first"]
    else:
        data = None if q["body"] is None else json.dumps(q["body"]).encode()
        r = urllib.request.Request("http://127.0.0.1:8000/api/v1" + q["path"], data=data,
            method=q["method"], headers={"Authorization": "Bearer " + t,
                                         "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=30) as a: out = [a.status, a.read().decode()]
        except urllib.error.HTTPError as e: out = [e.code, e.read().decode()]
        except OSError as e: out = [0, str(e)]
    print("@@" + json.dumps(out), flush=True)
"""


class Stop(Exception):
    """The demo cannot go on; the text says why and what to do."""


class Core:
    """OpenNVR's own API, called from inside its container."""

    def __init__(self) -> None:
        self.p = subprocess.Popen(["docker", "exec", "-i", CORE, "python", "-u", "-c", IN_CORE],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True)

    def ask(self, method: str, path: str, body=None) -> tuple[int, object]:
        self.p.stdin.write(json.dumps({"method": method, "path": path, "body": body}) + "\n")
        self.p.stdin.flush()
        for line in self.p.stdout:
            if line.startswith("@@"):
                status, text = json.loads(line[2:])
                try:
                    return status, json.loads(text)
                except ValueError:
                    return status, text
        raise Stop(f"lost contact with {CORE}")

    def must(self, method: str, path: str, body=None):
        status, out = self.ask(method, path, body)
        if status not in (200, 201):
            raise Stop(f"OpenNVR answered {status or 'nothing'} to {method} {path}: {str(out)[:400]}")
        return out


# ── small things ───────────────────────────────────────────────────


def docker(*args: str) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True)
    if r.returncode:
        raise Stop(f"docker {args[0]} failed: {(r.stderr or r.stdout).strip()[-600:]}")
    return r.stdout


def have_image(name: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", name],
                          capture_output=True).returncode == 0


def compose(env: dict[str, str], *args: str) -> str:
    r = subprocess.run(["docker", "compose", "--env-file", str(REPO / ".env"),
                        "-f", str(HERE / "compose.yml"), *args],
                       capture_output=True, text=True, env=os.environ | env)
    if r.returncode:
        raise Stop(f"docker compose {' '.join(args[-3:])} failed:\n"
                   f"{(r.stdout + r.stderr).strip()[-1500:]}")
    return r.stdout


def wait(what: str, ok, timeout: float, every: float = 1.0):
    """``ok()``'s first true answer; a dead end after ``timeout`` seconds."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if got := ok():
            return got
        time.sleep(every)
    raise Stop(f"gave up after {timeout:.0f} s waiting for {what}")


def ground(home: tuple[float, float]) -> tuple[dict, list[dict]]:
    """The yard's point and its four spots, as the app's config wants them."""
    def at(east: float, north: float) -> dict:
        return {"lat": round(home[0] + north / 111_195, 7),
                "lon": round(home[1] + east / (111_195 * math.cos(math.radians(home[0]))), 7)}

    x, y = YARD_AT
    return at(x, y), [{"image": list(i), **at(x + e, y + n)} for i, (e, n) in SPOTS]


def write_configs(yard: int, drone: int, autopilot: str, stay: float, follow: bool,
                  point: dict, spots: list[dict]) -> None:
    link = {"ardupilot": ("tcp:vehicle:5760", "tcp:vehicle:5763"),
            "px4": ("udpin:0.0.0.0:14550", "udpout:vehicle:18570")}[autopilot]
    common = {"nats_url": "nats://nats:4222", "nats_token": "@KEY@",
              "opennvr_url": "http://opennvr-core:8000"}
    configs = {
        "bridge": common | {"contract_port": 9200, "vehicles": [
            {"name": "patrol-1", "connection": link[0], "camera": drone}]},
        "dispatch": common | {
            "contract_port": 9200, "vehicle": {"name": "patrol-1", "connection": link[1]},
            "points": [{"camera": yard, "name": "Yard", **point, "ground": spots,
                        "follow": follow}],
            "limits": {"cruise_alt_m": 30, "max_range_m": 500, "on_scene_max_s": stay}},
        # Disarmed until the story starts, so the first person is the alert.
        "intrusion": common | {
            "contract_port": 9204, "contract_host": "intrusion-detection",
            "consume_tier0": True, "watch_labels": ["person"], "arm_mode": "manual",
            "override_minutes": 0, "min_presence_seconds": 1, "alarm_reset_seconds": 1,
            "alarm_cooldown_seconds": 1,
            "nats_alerts_url": "nats://nats:4222", "nats_alerts_token": "@KEY@",
            "cameras": [{"camera_id": f"cam{yard}", "zone_name": "Yard"}],
            "zones": {f"cam{yard}": [s["image"] for s in spots]}},
    }
    (OUT / "config").mkdir(parents=True, exist_ok=True)
    for name, cfg in configs.items():
        (OUT / "config" / f"{name}.yml").write_text(json.dumps(cfg, indent=1))   # JSON is YAML


def workflow_yaml() -> str:
    return f"""workflow: v1
name: "{WORKFLOW}"
limits: {{ cooldown: 1s, one_at_a_time: none, per_hour: 60 }}
when:
  alert: {{ app: intrusion-detection, type: intrusion, cameras: [{YARD}] }}
then:
  - ask_person:
      who: role:guard
      message: "Someone is in the yard ({{camera_name}}). Send the drone?"
      replies: ["{YES}", "{NO}"]
      default: "{NO}"
      timeout: 10m
    "{YES}":
      - app: {{ id: drone-dispatch, action: dispatch, args: {{ camera: "{{camera_id}}", track_id: "{{track_id}}" }} }}
    "{NO}": [ log: "Drone not sent" ]
    no_answer: [ log: "Nobody answered: the drone stayed home" ]
"""


# ── the steps ──────────────────────────────────────────────────────


def find_stack() -> dict[str, str]:
    """The running OpenNVR's networks, and an address there for the cameras."""
    try:
        nets = json.loads(docker("inspect", CORE, "--format", "{{json .NetworkSettings.Networks}}"))
    except FileNotFoundError:
        raise Stop("Docker is not installed") from None
    except Stop:
        raise Stop("OpenNVR is not running here. Start it first: ./start.sh") from None
    found = {}
    for var, end in (("DEMO_NET_APPS", "_opennvr_apps"), ("DEMO_NET_STACK", "_opennvr_internal")):
        name = next((n for n in nets if n.endswith(end)), None)
        if name is None:
            raise Stop(f"{CORE} is not on a network named *{end}; is OpenNVR up to date?")
        found[var] = name
    subnet = json.loads(docker("network", "inspect", found["DEMO_NET_STACK"], "--format",
                               "{{json .IPAM.Config}}"))[0]["Subnet"]
    # Beside the fake-camera rig's own .90.10; the last addresses of a smaller net.
    net = ipaddress.ip_network(subnet)
    ip = net[90 * 256 + 11] if net.num_addresses > 91 * 256 else net[-12]
    return found | {"DEMO_CAMERAS_IP": str(ip), "DEMO_OUT": str(OUT)}


def clips(yard: str | None, drone: str | None) -> None:
    CLIPS.mkdir(exist_ok=True)

    def have(name: str) -> Path | None:
        return next((f for f in sorted(CLIPS.glob(f"{name}.*")) if f.suffix != ".part"), None)

    y = Path(yard).expanduser() if yard else have("yard")
    if y is None:
        print("   No clip for the fixed camera yet: fetching OpenCV's sample (8 MB, once)")
        y = CLIPS / "yard.avi"
        try:
            part = y.with_suffix(".part")
            with urllib.request.urlopen(YARD_CLIP_URL, timeout=60) as r, part.open("wb") as f:
                shutil.copyfileobj(r, f)
            part.rename(y)
        except OSError as exc:
            raise Stop(f"could not fetch it ({exc}). Put a clip of people walking past a fixed "
                       f"camera at {CLIPS}/yard.mp4") from None
    d = Path(drone).expanduser() if drone else have("drone")
    if d is None:
        d = REPO / "data" / "fake-cameras" / "demo1.mp4"
        print(f"   No clip for the drone's camera: showing a stand-in that is not aerial.\n"
              f"   Put one seen from a drone at {CLIPS}/drone.mp4 (docs/FAKE_CAMERAS.md says where)")
    to = OUT / "clips"
    to.mkdir(parents=True, exist_ok=True)
    for src, name in ((y, YARD), (d, DRONE)):
        if not src.is_file():
            raise Stop(f"no such clip: {src}")
        dst = to / f"{name}{src.suffix.lower()}"
        for old in to.glob(f"{name}.*"):
            if old != dst:
                old.unlink()
        if not dst.exists() or dst.stat().st_size != src.stat().st_size \
                or dst.stat().st_mtime < src.stat().st_mtime:
            shutil.copyfile(src, dst)


def camera(core: Core, name: str, ip: str) -> int:
    url = f"rtsp://{ip}:8554/{name}"
    got = core.must("GET", "/cameras/?limit=500&active_only=false")
    for c in got.get("cameras") or got.get("items") or []:
        if c["name"] == name:
            if c.get("rtsp_url") != url:
                raise Stop(f"there is already another camera named {name}; rename or remove it")
            return c["id"]
    return core.must("POST", "/cameras/?force=true", {
        "name": name, "description": "Drone demo: a clip on a loop", "location": "drone-demo",
        "ip_address": ip, "port": 8554, "rtsp_url": url})["id"]


def state(core: Core, app: str) -> dict:
    status, out = core.ask("GET", f"/apps/{app}/status")
    return (out.get("state") or {}) if status == 200 and isinstance(out, dict) else {}


def look_from_above(core: Core, camera_id: int) -> None:
    """The drone's camera runs the Aerial model, where it is installed: the
    stock ones find little from above. A model chosen by hand is kept."""
    now = core.must("GET", f"/cameras/{camera_id}/detection-settings")["detection"]
    if now.get("profile"):
        return
    status, models = core.ask("GET", "/ai-models/detector")
    entries = models.get("entries") or [] if status == 200 else []
    if any(e["id"] == "aerial-26n" and e.get("installed") for e in entries):
        core.must("PUT", f"/cameras/{camera_id}/detection-settings", now | {"profile": "aerial"})
    else:
        print("   The Aerial model is not installed, so the drone's camera may find nothing.\n"
              "   To install it: docker compose run --rm aerial-weights-init && "
              "docker compose restart detect-pipeline")


def px4_sends_to_the_bridge() -> None:
    """PX4 opens a second link of its own, to the bridge, as a real drone is
    set up to send to the box."""
    bridge = docker("ps", "-q", "--filter", "label=com.docker.compose.project=drone-demo",
                    "--filter", "label=com.docker.compose.service=mavlink-bridge").strip()
    nets = json.loads(docker("inspect", bridge, "--format", "{{json .NetworkSettings.Networks}}"))
    ip = next(n["IPAddress"] for name, n in nets.items() if name.endswith("_vehicle"))

    def started() -> bool:                          # not before PX4 itself has started
        return subprocess.run(["docker", "exec", "drone-demo-px4", "/opt/px4/bin/px4-mavlink",
                               "start", "-x", "-u", "14560", "-r", "100000", "-t", ip,
                               "-o", "14550"], capture_output=True).returncode == 0
    wait("PX4 to start", started, 60)


def switch_on(core: Core, app: str) -> None:
    """Registered and on: OpenNVR remembers that --down switched it off."""
    wait(f"{app} to register", lambda: core.ask("GET", f"/apps/{app}/cameras")[0] == 200, 60)
    core.must("POST", f"/apps/{app}/enable")


def pick(core: Core, app: str, camera_id: int) -> None:
    """Choose the camera for the app, as its owner does on the app's page: an
    app is given the detections of its own cameras only."""
    got = core.must("GET", f"/apps/{app}/cameras")
    if not any(c["id"] == camera_id and c["picked"] for c in got["cameras"]):
        core.must("PUT", f"/skills/{got['skill']}/cameras/{camera_id}",
                  {"consumer": got["consumer"]})


def hears(core: Core, app: str) -> bool:
    status, out = core.ask("GET", f"/apps/{app}/status")
    return status == 200 and bool(((out.get("health") or {}).get("bus") or {}).get("messages"))


def ours(app: str) -> bool:
    return bool(docker("ps", "-q", "--filter", "label=com.docker.compose.project=drone-demo",
                       "--filter", f"label=com.docker.compose.service={app}").strip())


def check_apps(core: Core) -> None:
    """An app of the same name that the site itself runs is left alone."""
    for a in core.must("GET", "/apps"):
        if a["id"] in APPS and not ours(a["id"]) and state(core, a["id"]):
            raise Stop(f"this site already runs its own {a['name']}. The demo would replace it: "
                       "use another machine, or stop that app first")
    if ours("drone-dispatch"):
        if (state(core, "drone-dispatch").get("dispatch") or {}).get("phase", "idle") != "idle":
            raise Stop("the drone of an earlier run is still out. Recall it on the Missions page "
                       "and start again when it has landed")


def set_workflow(core: Core, on: bool) -> None:
    mine = [w for w in core.must("GET", "/workflows") if w["name"] == WORKFLOW]
    if on:
        body = {"yaml": workflow_yaml()}
        w = (core.must("PUT", f"/workflows/{mine[0]['id']}", body) if mine
             else core.must("POST", "/workflows", body))
        core.must("POST", f"/workflows/{w['id']}/state", {"state": "on"})
    else:
        for w in mine:
            core.must("POST", f"/workflows/{w['id']}/state", {"state": "off"})


def questions(core: Core) -> list[dict]:
    return [a for a in core.must("GET", "/approvals?open=true") if a["workflow_name"] == WORKFLOW]


def guard_says(core: Core, q: dict, auto: float | None) -> str:
    """The guard's answer: typed here, or given anywhere else (Telegram, the
    API). ``auto`` says yes by itself after that many seconds."""
    t0, asked = time.monotonic(), False
    while True:
        rows = core.must("GET", "/approvals?open=false")
        now = next((a for a in rows if a["id"] == q["id"]), None)
        if now is None or now["state"] != "open":
            if asked:
                print()
            return (now or {}).get("reply") or "nobody answered"
        reply = None
        if auto is not None:
            if time.monotonic() - t0 >= auto:
                reply = YES
            time.sleep(0.5)
        else:
            if not asked:
                print("   Send the drone? [y/n] ", end="", flush=True)
                asked = True
            if select.select([sys.stdin], [], [], 1.0)[0]:
                line = sys.stdin.readline()
                if not line:
                    raise Stop("nobody is at this terminal to answer; use --yes for a rehearsal")
                reply = {"y": YES, "yes": YES, "n": NO, "no": NO}.get(line.strip().lower())
                asked = False
        if reply:
            status, out = core.ask("POST", f"/approvals/{q['id']}", {"reply": reply})
            if status == 200:
                return reply
            if status != 409:                       # 409: someone else was faster
                raise Stop(f"OpenNVR did not take the answer ({status}): {str(out)[:300]}")


def fly(core: Core, stay: float) -> dict:
    """Follow the dispatch until it is over; its last line in the history."""
    said, t0, started = 0, time.monotonic(), False
    while time.monotonic() - t0 < 600 + stay:
        d = state(core, "drone-dispatch").get("dispatch")
        if d:
            events = d["events"]
            for e in events[said:]:
                print(f"   [{time.monotonic() - t0:4.0f} s] {e['phase']:<10} {e['note']}")
            said = max(said, len(events))
            started = started or d["phase"] != "idle"
            if started and d["phase"] == "idle":
                return state(core, "drone-dispatch")["history"][-1]
        if not started and time.monotonic() - t0 > 20:
            raise Stop("the workflow did not reach the drone; see its last run "
                       "(GET /api/v1/workflows/{id}/runs)")
        time.sleep(1)
    raise Stop("the drone is still out; watch it on the Missions page")


def run(args: argparse.Namespace) -> None:
    env = find_stack()
    core = Core()
    core.must("GET", "/apps")

    print("1. Setting the stage (the first time takes a few minutes)")
    check_apps(core)
    clips(args.yard_clip, args.drone_clip)
    compose(env, "up", "-d", "cameras")
    yard, drone = (camera(core, n, env["DEMO_CAMERAS_IP"]) for n in (YARD, DRONE))
    look_from_above(core, drone)
    point, spots = ground(HOME)
    if args.ground:
        given = json.loads(Path(args.ground).read_text())
        point, spots = given["point"], given["ground"]
    write_configs(yard, drone, args.autopilot, args.stay, args.follow, point, spots)
    # Once: a build asks the internet for its base image even when nothing has
    # changed, and the room the demo is shown in may have none.
    if args.build or not all(have_image(f"opennvr/{a}:demo") for a in APPS):
        compose(env, "build", *APPS)
    # A fresh drone each time: full battery, on the ground at home.
    other = "px4" if args.autopilot == "ardupilot" else "ardupilot"
    compose(env, "--profile", "*", "rm", "-sf", other)
    compose(env, "--profile", args.autopilot, "up", "-d", "--force-recreate", "--no-build",
            args.autopilot, *APPS)
    print(f"   Cameras {YARD} (fixed) and {DRONE} (on the drone), a simulated "
          f"{'PX4' if other == 'ardupilot' else 'ArduPilot'} drone, three apps")

    if args.autopilot == "px4":
        px4_sends_to_the_bridge()
    for app in APPS:
        switch_on(core, app)
    pick(core, "intrusion-detection", yard)

    print("2. The drone gets ready")
    wait("the simulated drone", lambda: (state(core, "drone-dispatch").get("vehicle") or {})
         .get("contact"), 180)
    compose(env, "--profile", "owner", "run", "--rm", "-T", "owner", args.autopilot)

    def ready():
        v = state(core, "drone-dispatch").get("vehicle") or {}
        return v if v.get("gps_fix") and v["failsafes"].get("geofence_on") else None
    v = wait("its geofence", ready, 60)
    print(f"   {v['name']}: battery {v['battery_pct']} %, geofence "
          f"{v['failsafes']['geofence_radius_m']:.0f} m")
    wait("its position in OpenNVR", lambda: any(
        x.get("camera_id") in (drone, f"cam{drone}") for x in core.must("GET", "/vehicles")), 60)
    for app in ("intrusion-detection", "drone-dispatch"):
        wait(f"{YARD}'s detections to reach {app}", lambda a=app: hears(core, a), 90)
    for q in questions(core):                       # left over from a run that was cut short
        core.ask("POST", f"/approvals/{q['id']}", {"reply": NO})
    set_workflow(core, True)

    print("\n   Ready. Open OpenNVR in a browser, on Missions.")
    if args.yes is None:
        input("   Press Enter to start the story... ")

    print("\n3. The yard is armed; the camera is watching")
    core.must("POST", "/apps/intrusion-detection/actions/arm", {})
    try:
        q = wait("a person in the yard", lambda: next(iter(questions(core)), None), 120, 0.5)
    finally:
        core.ask("POST", "/apps/intrusion-detection/actions/disarm", {})
        set_workflow(core, False)
    print(f"   ALERT, and the guard is asked: {q['question']}")
    reply = guard_says(core, q, args.yes)
    print(f"   The guard: {reply}")
    if reply != YES:
        print("   The drone stays home.")
        return

    print("4. The drone flies")
    last = fly(core, args.stay)
    print(f"   {last['outcome']}, {last['took_s']:.0f} s in all")

    print("5. The report")
    time.sleep(3)                                   # the last position is on its way
    page = core.must("GET", f"/vehicles/{drone}/report?format=html")
    report = OUT / "mission-report.html"
    report.write_text(page)
    print(f"   {report}")
    if not any(e["phase"] == "on_scene" for e in last["events"]):
        raise Stop(f"the drone never got there: {last['outcome']}")


def down() -> None:
    env = {"DEMO_OUT": str(OUT), "INTERNAL_API_KEY": "unused"}
    try:
        env = find_stack()
        core = Core()
        phase = (state(core, "drone-dispatch").get("dispatch") or {}).get("phase", "idle") \
            if ours("drone-dispatch") else "idle"
        if phase != "idle":
            print("The drone is out: its simulator is stopped with it.")
        set_workflow(core, False)
        for app in APPS:
            if ours(app):
                core.ask("POST", f"/apps/{app}/disable")
    except Stop as exc:
        print(f"OpenNVR was not told: {exc}")
    compose(env, "--profile", "*", "down")
    print(f"Removed. In OpenNVR the cameras {YARD} and {DRONE} stay, with their recordings; the "
          "three apps are off and so is the workflow. Remove them there if you like.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--autopilot", default="ardupilot", choices=["ardupilot", "px4"])
    ap.add_argument("--yes", nargs="?", type=float, const=3.0, metavar="SECONDS",
                    help="a rehearsal: ask nobody here, and say yes after SECONDS (3)")
    ap.add_argument("--stay", type=float, default=45.0, help="seconds over the person (45)")
    ap.add_argument("--follow", action="store_true", help="the yes also covers following them")
    ap.add_argument("--yard-clip", help="people walking past a fixed camera")
    ap.add_argument("--drone-clip", help="seen from a drone")
    ap.add_argument("--ground", help="surveyed spots of the yard clip, as JSON: {point: {lat, lon}, "
                                     "ground: [{image, lat, lon}, ...]}, within 300 m of the drone")
    ap.add_argument("--build", action="store_true", help="build the three apps again, after a "
                                                         "change to their code")
    ap.add_argument("--down", action="store_true", help="remove what the demo added")
    args = ap.parse_args()
    if not 10 <= args.stay <= 600:
        ap.error("--stay is between 10 and 600")
    try:
        down() if args.down else run(args)
    except Stop as exc:
        print(f"\nStopped: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped here. If the drone is out it comes home by itself; Recall on the "
              "Missions page brings it now.")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
