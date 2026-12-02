# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Install and start retry their network steps. (installation review, P0-3)

On a fresh install over Wi-Fi (arm64 board, 2026-12-02), three of six runs
ended on a single transient network error: a DNS lookup of the Docker Hub
registry during a build, twice, and one dropped connection to ghcr.io during
a pull. Each time the whole install stopped with Docker's raw error. Docker
keeps the layers it already has, so trying again continues where it stopped;
the launchers now do that themselves (3 attempts), and say so.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
START_SH = (REPO_ROOT / "start.sh").read_text(encoding="utf-8")
INSTALL_SH = (REPO_ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
START_PS1 = (REPO_ROOT / "start.ps1").read_text(encoding="utf-8-sig")
INSTALL_PS1 = (REPO_ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8-sig")
SOURCES = {"start.sh": START_SH, "scripts/install.sh": INSTALL_SH,
           "start.ps1": START_PS1, "scripts/install.ps1": INSTALL_PS1}
BASH = ["start.sh", "scripts/install.sh"]
POWERSHELL = ["start.ps1", "scripts/install.ps1"]


def _with_retry(src: str) -> str:
    m = re.search(r"^with_retry\(\) \{\n.*?^\}\n", src, re.M | re.S)
    assert m, "with_retry not found"
    return m.group(0)


def _run(src: str, fails_before_success: int, tmp_path: Path) -> tuple[int, int, str]:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    counter = tmp_path / "n"
    counter.write_text("0", encoding="utf-8")
    script = ("set -e\nOPENNVR_RETRY_DELAYS='0 0'\n" + _with_retry(src) + f"""
flaky() {{ n=$(cat "{counter.as_posix()}"); n=$((n+1)); echo $n > "{counter.as_posix()}"; [ $n -gt {fails_before_success} ] || return 7; }}
with_retry "Downloading the images" flaky
echo "after"
""")
    r = subprocess.run([bash, "-c", script], capture_output=True, timeout=30)
    return r.returncode, int(counter.read_text().strip()), (r.stdout + r.stderr).decode("utf-8", "replace")


@pytest.mark.parametrize("name", BASH)
def test_one_failure_is_tried_again_and_carries_on(tmp_path, name):
    rc, attempts, out = _run(SOURCES[name], 1, tmp_path)
    assert rc == 0 and attempts == 2 and "after" in out
    assert "attempt 1 of 3" in out and "kept" in out


@pytest.mark.parametrize("name", BASH)
def test_it_gives_up_after_three_with_the_failure_and_what_to_do(tmp_path, name):
    rc, attempts, out = _run(SOURCES[name], 99, tmp_path)
    # set -e still stops the script, with the command's own exit status.
    assert rc == 7 and attempts == 3 and "after" not in out
    # What to do is said once, by the failure report of the named step that
    # follows (test_installer_failure_report.py), not here as well.
    assert "failed 3 times (exit 7)" in out


@pytest.mark.parametrize("name", BASH)
def test_success_first_time_is_silent(tmp_path, name):
    rc, attempts, out = _run(SOURCES[name], 0, tmp_path)
    assert rc == 0 and attempts == 1 and out.strip() == "after"


def _bare_compose_network_calls(src: str, pattern: str) -> list[str]:
    out = []
    for line in src.splitlines():
        code = line.split("#", 1)[0]
        if (re.search(pattern, code) and "with_retry" not in code and "Invoke-WithRetry" not in code
                and "--help" not in code):        # asking Compose what it supports
            out.append(line.strip())
    return out


@pytest.mark.parametrize("name", BASH)
def test_every_pull_build_and_up_in_the_bash_launchers_is_retried(name):
    src = SOURCES[name]
    bare = _bare_compose_network_calls(src, r"^\s*docker compose\b.*\b(pull|build|up -d)\b")
    assert bare == [], f"{name}: not retried: {bare}"


@pytest.mark.parametrize("name", POWERSHELL)
def test_every_pull_build_and_up_in_the_windows_launchers_is_retried(name):
    src = SOURCES[name]
    bare = _bare_compose_network_calls(src, r"^\s*docker compose\b.*\b(pull|build|up -d)\b")
    assert bare == [], f"{name}: not retried: {bare}"
    assert "function Invoke-WithRetry" in src
