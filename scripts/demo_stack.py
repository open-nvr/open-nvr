# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the demos that run beside a running OpenNVR share: its API, called
from inside its own container; cameras that play clips; choosing cameras for
an app. Python alone, no packages.

Used by examples/drone-dispatch/demo/stack/demo.py and
examples/seabed-survey/demo/dive.py.
"""
from __future__ import annotations

import ipaddress
import json
import os
import subprocess
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = "opennvr_core"
#: The demos' Docker projects. They share an app, so only one is up at a time.
PROJECTS = ("drone-demo", "rov-demo")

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


def docker(*args: str) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True)
    if r.returncode:
        raise Stop(f"docker {args[0]} failed: {(r.stderr or r.stdout).strip()[-600:]}")
    return r.stdout


def have_image(name: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", name],
                          capture_output=True).returncode == 0


def compose_command(file: Path, *args: str) -> list[str]:
    return ["docker", "compose", "--env-file", str(REPO / ".env"), "-f", str(file), *args]


def compose(file: Path, env: dict[str, str], *args: str) -> str:
    r = subprocess.run(compose_command(file, *args), capture_output=True, text=True,
                       env=os.environ | env)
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


def find_stack(out: Path, host: int) -> dict[str, str]:
    """What a demo's compose file needs to know: the running OpenNVR's networks,
    and an address there for its cameras (``host``: a number of its own)."""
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
    ip = net[90 * 256 + host] if net.num_addresses > 91 * 256 else net[-1 - host]
    return found | {"DEMO_CAMERAS_IP": str(ip), "DEMO_OUT": str(out)}


def camera(core: Core, name: str, ip: str, demo: str) -> int:
    """The camera of that name, added if it is not there yet."""
    url = f"rtsp://{ip}:8554/{name}"
    got = core.must("GET", "/cameras/?limit=500&active_only=false")
    for c in got.get("cameras") or got.get("items") or []:
        if c["name"] == name:
            if c.get("rtsp_url") != url:
                raise Stop(f"there is already another camera named {name}; rename or remove it")
            return c["id"]
    return core.must("POST", "/cameras/?force=true", {
        "name": name, "description": f"{demo}: a clip on a loop", "location": demo,
        "ip_address": ip, "port": 8554, "rtsp_url": url})["id"]


def state(core: Core, app: str) -> dict:
    status, out = core.ask("GET", f"/apps/{app}/status")
    return (out.get("state") or {}) if status == 200 and isinstance(out, dict) else {}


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


def ours(project: str, app: str) -> bool:
    return bool(docker("ps", "-q", "--filter", f"label=com.docker.compose.project={project}",
                       "--filter", f"label=com.docker.compose.service={app}").strip())


def leave_the_sites_own(core: Core, project: str, apps: tuple[str, ...]) -> None:
    """An app of the same name that the site itself runs is left alone; one
    that another of these demos left running makes room."""
    for other in PROJECTS:
        for app in apps if other != project else ():
            if ours(other, app):
                docker("stop", *docker("ps", "-q", "--filter",
                                       f"label=com.docker.compose.project={other}", "--filter",
                                       f"label=com.docker.compose.service={app}").split())
                print(f"   Stopped the {app} of {other}: both use it")
    for a in core.must("GET", "/apps"):
        if a["id"] in apps and not ours(project, a["id"]) and state(core, a["id"]):
            raise Stop(f"this site already runs its own {a['name']}. The demo would replace it: "
                       "use another machine, or stop that app first")
