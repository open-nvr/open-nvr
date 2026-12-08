# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""A failed install says what failed and what to do. (installation review, P0-5)

A pull that lost the network ended the install with Docker's raw error and
nothing else. The long steps that can fail are now named (run_step); when
start.sh or scripts/install.sh exits with an error inside one, a short report
names the step, the likely cause read from the run's log, where the log is,
and that running the same command again continues. The tests run the real
functions from both scripts.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCES = {
    "start.sh": (REPO_ROOT / "start.sh").read_text(encoding="utf-8"),
    "scripts/install.sh": (REPO_ROOT / "scripts" / "install.sh").read_text(encoding="utf-8"),
}
FUNCS = ("start_run_log", "close_run_log", "failure_cause", "report_failure", "on_run_exit")


def _funcs(src: str) -> str:
    out = re.search(r"^stdout_tty\(\) \{.*\}$", src, re.M).group(0) + "\n"
    out += re.search(r"^RUN_STEP=\"\"\nrun_step\(\) \{.*\}$", src, re.M).group(0) + "\n"
    for name in FUNCS:
        m = re.search(rf"^{name}\(\) \{{.*?\n^\}}\n", src, re.M | re.S)
        assert m, f"{name} not found"
        out += m.group(0)
    return out


def _run(tmp_path, name: str, body: str) -> tuple[str, str]:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    script = "unset OPENNVR_LOG_FILE OPENNVR_STDOUT_TTY OPENNVR_LOG_PID\n" + _funcs(SOURCES[name]) + body
    r = subprocess.run([bash, "-c", script], cwd=tmp_path, capture_output=True, timeout=30)
    log = next((tmp_path / "data" / "logs").glob("*.log"), None)
    return r.stdout.decode("utf-8", "replace"), log.read_text(encoding="utf-8") if log else ""


NAMES = ["start.sh", "scripts/install.sh"]


@pytest.mark.parametrize("name", NAMES)
def test_a_network_failure_names_the_step_the_cause_and_the_way_on(tmp_path, name):
    out, log = _run(tmp_path, name, """
set -e
start_run_log install
run_step "Downloading the OpenNVR images"
echo 'Error response from daemon: Get "https://ghcr.io/v2/": dial tcp: lookup ghcr.io on 127.0.0.53:53: server misbehaving' >&2
false
""")
    assert '"Downloading the OpenNVR images" failed (exit 1)' in out
    assert "Likely cause: the network" in out
    assert "data/logs/install-" in out
    assert "Run the same command again" in out
    assert "Likely cause: the network" in log            # the report is in the log too


@pytest.mark.parametrize("name", NAMES)
def test_a_full_disk_is_named(tmp_path, name):
    out, _ = _run(tmp_path, name, """
start_run_log install
run_step "Building the services that have no published image"
echo 'failed to register layer: write /usr/lib/x: no space left on device' >&2
exit 17
""")
    assert "failed (exit 17)" in out and "Likely cause: the disk is full" in out


@pytest.mark.parametrize("name", NAMES)
def test_an_unknown_error_gets_no_guessed_cause(tmp_path, name):
    out, _ = _run(tmp_path, name, """
start_run_log up
run_step "Starting OpenNVR"
echo 'something odd' >&2
exit 3
""")
    assert '"Starting OpenNVR" failed (exit 3)' in out and "Likely cause" not in out


@pytest.mark.parametrize("name", NAMES)
def test_ctrl_c_is_a_stop_not_a_failure(tmp_path, name):
    out, _ = _run(tmp_path, name, """
start_run_log up
run_step "Starting OpenNVR"
echo 'dial tcp: i/o timeout' >&2
exit 130
""")
    assert '"Starting OpenNVR" was stopped' in out and "Likely cause" not in out


@pytest.mark.parametrize("name", NAMES)
def test_no_report_on_success_or_outside_a_named_step(tmp_path, name):
    ok, _ = _run(tmp_path, name, 'start_run_log up\nrun_step "Starting OpenNVR"\nrun_step ""\necho done\n')
    assert "did not finish" not in ok
    outside, _ = _run(tmp_path, name, "start_run_log up\necho 'Error: .env missing'\nexit 1\n")
    assert "did not finish" not in outside           # its own message already said it


def test_the_failure_prone_steps_are_named():
    assert 'run_step "Downloading the OpenNVR images"' in SOURCES["scripts/install.sh"]
    assert 'run_step "Building the services that have no published image"' in SOURCES["scripts/install.sh"]
    assert 'run_step "Starting OpenNVR"' in SOURCES["start.sh"]
    # A core that never gets healthy is the verdict's to report (P0-6), not this.
    for ps in ("start.ps1", "scripts/install.ps1"):
        assert "function Show-FailureReport" in (REPO_ROOT / ps).read_text(encoding="utf-8-sig")
