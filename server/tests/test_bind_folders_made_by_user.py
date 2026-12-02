# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Every bind-mount folder inside the project is made by this user. (installation review, P0-10)

A bind mount whose source is missing is created by the Docker daemon, as
root. start.sh made three folders beforehand; the rest of ./data came out
root-owned on Linux and the user's next write there failed. start.sh now
reads the bind sources from the resolved compose set and makes the missing
ones inside the project folder before `up`. The test runs the real functions
with a `docker` that prints a `compose config` in the real format.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
START_SH = (REPO_ROOT / "start.sh").read_text(encoding="utf-8")


def _func(name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{.*?\n^\}}\n", START_SH, re.M | re.S)
    assert m, f"{name} not found"
    return m.group(0)


CONFIG = """\
services:
  opennvr-core:
    volumes:
      - type: bind
        source: {root}/mediamtx.docker.yml
        target: /app/mediamtx.yml
        read_only: true
      - type: bind
        source: {root}/data/net-hints
        target: /net-hints
        bind:
          create_host_path: true
      - type: volume
        source: opennvr_jwt_keys
        target: /keys
      - type: bind
        source: "{root}/data/plugin keys/sites"
        target: /plugin-keys
      - type: bind
        source: /var/run/docker.sock
        target: /var/run/docker.sock
      - type: bind
        source: /srv/elsewhere/recordings
        target: /recordings
volumes:
  opennvr_jwt_keys: {{}}
"""


def test_missing_folders_inside_the_project_are_made_and_nothing_else(tmp_path):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    (tmp_path / "mediamtx.docker.yml").write_text("x", encoding="utf-8")
    script = (
        'root=$(pwd)\n'
        'docker() { cat <<EOF\n' + CONFIG.replace("{root}", "$root").replace("{{}}", "{}") + 'EOF\n}\n'
        + _func("compose_bind_sources") + _func("ensure_bind_folders")
        + 'ensure_bind_folders "-f docker-compose.yml"\n'
          'find . -mindepth 1 | sort\n'
    )
    r = subprocess.run([bash, "-c", script], cwd=tmp_path, capture_output=True, timeout=30)
    made = r.stdout.decode().split("\n")
    assert "./data/net-hints" in made
    assert "./data/plugin keys/sites" in made                 # quoted, with a space
    assert (tmp_path / "mediamtx.docker.yml").is_file()      # an existing file is left alone
    assert not any("elsewhere" in m or "docker.sock" in m or "opennvr_jwt_keys" in m for m in made)


def test_up_and_build_make_them_before_compose_up():
    for fn in ("run_up", "run_build"):
        body = _func(fn)
        assert body.index('ensure_bind_folders "$ARGS"') < body.index("up -d")
