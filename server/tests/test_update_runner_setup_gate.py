# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The update runner waits for a finished setup. (installation review, P0-7)

On a board (2026-12-02) an uninstall could not remove the runner's systemd
timer (that needs sudo) and advised `sudo ./start.sh auto-update disable`,
which start.sh refuses. The timer kept firing every minute in the folder;
the next clone there had no .env yet, and the runner's `docker compose run`
made Docker create data/host-agent, data/net-hints and data/plugin-keys as
root, so the new install could not write them.

Now a tick (`start.sh update --from-queue`) does nothing, not even create a
folder or call Docker, until .env exists and SETUP_STATE is not in_progress;
and the uninstaller prints the plain systemctl commands that work.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _folder(tmp_path: Path, env: str | None) -> tuple[Path, Path, dict]:
    site = tmp_path / "site"
    (site / "scripts").mkdir(parents=True)
    for f in ("start.sh", "docker-compose.yml"):
        shutil.copy(REPO_ROOT / f, site / f)
    for f in (REPO_ROOT / "scripts").glob("*.sh"):
        shutil.copy(f, site / "scripts" / f.name)
    if env is not None:
        (site / ".env").write_text(env, encoding="utf-8", newline="\n")
    # A docker that only records that it was called.
    fake = tmp_path / "bin"
    fake.mkdir()
    calls = tmp_path / "docker-calls"
    (fake / "docker").write_text(f'#!/bin/sh\necho "$*" >> "{calls.as_posix()}"\nexit 1\n',
                                 encoding="utf-8", newline="\n")
    (fake / "docker").chmod(0o755)
    environ = dict(os.environ, PATH=f"{fake}{os.pathsep}{os.environ['PATH']}")
    return site, calls, environ


def _tick(site: Path, environ: dict) -> subprocess.CompletedProcess:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    uname = subprocess.run([bash, "-c", "uname -s"], capture_output=True, text=True).stdout
    if not uname.startswith(("Linux", "Darwin")):
        pytest.skip("start.sh runs on Linux and macOS only (start.ps1 on Windows)")
    return subprocess.run([bash, "./start.sh", "update", "--from-queue"], cwd=site, env=environ,
                          capture_output=True, timeout=60)


@pytest.mark.parametrize("env", [None, "SETUP_STATE=in_progress\nCORE_TAG=0.1.12\n"],
                         ids=["fresh-clone-no-env", "setup-in-progress"])
def test_a_tick_touches_nothing_before_setup_is_finished(tmp_path, env):
    site, calls, environ = _folder(tmp_path, env)
    before = sorted(p.relative_to(site).as_posix() for p in site.rglob("*"))
    r = _tick(site, environ)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    after = sorted(p.relative_to(site).as_posix() for p in site.rglob("*"))
    assert after == before                       # no data/, no runner.env, nothing
    assert not calls.exists()                    # Docker was never asked


@pytest.mark.parametrize("env", ["SETUP_STATE=done\n", "CORE_TAG=0.1.12\n"],
                         ids=["setup-done", "older-env-without-setup-state"])
def test_a_finished_install_is_served(tmp_path, env):
    site, _, environ = _folder(tmp_path, env)
    _tick(site, environ)
    assert (site / "data" / "updates" / "runner.env").read_text().startswith("LAST_SEEN=")


def test_the_uninstaller_advice_works_without_start_sh_under_sudo():
    src = (REPO_ROOT / "scripts" / "uninstall.sh").read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
    assert "sudo ./start.sh" not in code.replace("Not sudo ./start.sh", "")
    assert "sudo systemctl disable --now opennvr-update.timer" in src


def test_powershell_runner_waits_too():
    src = (REPO_ROOT / "scripts" / "update-host.ps1").read_text(encoding="utf-8-sig")
    body = src.split("function Invoke-UpdateQueue {", 1)[1].split("New-Item", 1)[0]
    assert "if (-not (Test-Path .env)) { return }" in body
    assert '(Get-EnvVar "SETUP_STATE") -eq "in_progress"' in body
