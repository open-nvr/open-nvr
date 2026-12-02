# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""One honest verdict at the end of up and build. (installation review, P0-6)

"✓ OpenNVR is running!" was printed the moment `compose up -d` returned,
before core was healthy. A core that then timed out aborted the run under
`set -e` and silently skipped the update-runner and time-sync steps, and the
LAN probe's crash loop (#960) was never mentioned. Now every step runs and
the last thing said is the verdict: running only when core is healthy, with
every container that is not well named. The tests run the real functions.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
START_SH = (REPO_ROOT / "start.sh").read_text(encoding="utf-8")
START_PS1 = (REPO_ROOT / "start.ps1").read_text(encoding="utf-8-sig")


def _func(src: str, name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{.*?\n^\}}\n", src, re.M | re.S)
    assert m, f"{name} not found"
    return m.group(0)


def _bash(script: str) -> str:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    r = subprocess.run([bash, "-c", script], capture_output=True, timeout=30)
    return r.stdout.decode("utf-8", "replace")


INSPECT = """/opennvr_core|running|healthy|0|0
/opennvr_lan_probe|restarting||1|7
/yolov8-weights-init|exited||0|0
/opennvr_bad_init|exited||2|0
/opennvr_nginx|created||0|0
/opennvr_mediamtx|running|unhealthy|0|0
/opennvr_flappy|running||0|4
/opennvr_db|running|healthy|0|1
"""


def test_the_containers_that_are_not_well_are_named():
    out = _bash(_func(START_SH, "stack_problems_from") + f"stack_problems_from <<'EOF'\n{INSPECT}EOF\n")
    assert out.splitlines() == [
        "opennvr_lan_probe: keeps crashing and restarting (7 restarts so far)",
        "opennvr_bad_init: stopped with an error (exit 2)",
        "opennvr_nginx: created but never started",
        "opennvr_mediamtx: running but unhealthy",
        "opennvr_flappy: running, but has restarted 4 times",
    ]


def _verdict(core: str, problems: str) -> tuple[str, int]:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    script = (
        "GREEN= YELLOW= RED= GRAY= CYAN= NC=\n"
        "get_env_var() { echo admin; }\n"
        "print_access_urls() { echo \"URLS for $1\"; }\n"
        f"stack_problems() {{ printf '%s' '{problems}'; }}\n"
        + _func(START_SH, "print_verdict")
        + f'print_verdict "-f x.yml" {core}; echo "RC=$?"\n'
    )
    r = subprocess.run([bash, "-c", script], capture_output=True, timeout=30)
    out = r.stdout.decode("utf-8", "replace")
    return out, int(re.search(r"RC=(\d+)", out).group(1))


def test_running_only_when_core_is_healthy_and_nothing_else_is_wrong():
    out, rc = _verdict("ok", "")
    assert "✓ OpenNVR is running." in out and "URLS for admin" in out and rc == 0


def test_a_crash_loop_is_reported_but_the_addresses_still_shown():
    out, rc = _verdict("ok", "opennvr_lan_probe: keeps crashing and restarting (7 restarts so far)")
    assert "✓" not in out
    assert "running, but not everything is well" in out
    assert "opennvr_lan_probe: keeps crashing" in out and "URLS for admin" in out
    assert rc == 0


def test_an_unhealthy_core_is_not_called_running():
    out, rc = _verdict("failed", "")
    assert "is running" not in out and "URLS" not in out
    assert "not ready: opennvr-core did not become healthy" in out
    assert rc == 1


def test_up_and_build_run_every_step_then_end_on_the_verdict():
    for name in ("run_up", "run_build"):
        body = _func(START_SH, name)
        assert "print_access_urls" not in body                  # only the verdict says it
        assert 'print_first_time_setup_token "$ARGS" || core=failed' in body
        assert body.index("print_first_time_setup_token") < body.index("print_verdict")
        assert re.search(r'print_verdict "\$ARGS" "\$core" \|\| verdict=1\n\s+print_community_links\n\s+return "\$verdict"', body)
    up = _func(START_SH, "run_up")
    # The host steps after the wait are no longer skipped by a slow core.
    assert up.index("|| core=failed") < up.index("run_update_runner_refresh") < up.index("print_verdict")
    assert up.index("run_time_sync_wait_refresh") < up.index("print_verdict")
    assert "OpenNVR is running!" not in _func(START_SH, "print_access_urls")


def test_powershell_says_the_same():
    assert "✓ OpenNVR is running!" not in START_PS1
    for fn in ("Invoke-Up", "Invoke-Build"):
        m = re.search(rf"^function {fn} \{{.*?\n^\}}", START_PS1, re.M | re.S)
        body = m.group(0)
        assert "Show-RunningInfo" not in body
        assert body.index("Show-FirstTimeSetupToken") < body.index("Show-Verdict")
        assert "if (-not $ok) { exit 1 }" in body
    assert START_PS1.count("$script:CoreReady = $false") == 2      # unhealthy and timed out


def test_only_this_runs_services_are_looked_at(tmp_path):
    """`ps -a` alone also lists the project's containers this compose set no
    longer has (kept by KEEP_ORPHANS, or stopped weeks ago), and their old
    exit codes read as failures of this start (Windows stack, 2026-12-02)."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    calls = tmp_path / "calls"
    script = (
        f"CALLS='{calls.as_posix()}'\n"
        "docker() {\n"
        '  case "$*" in\n'
        "    *'config --services'*) printf '%s\\n' core db ;;\n"
        "    *' ps -aq'*) echo \"$*\" >> \"$CALLS\"; echo c1 ;;\n"
        "    inspect*) echo '/opennvr_core|running|healthy|0|0' ;;\n"
        "  esac\n}\n"
        + _func(START_SH, "stack_problems_from") + _func(START_SH, "stack_problems")
        + 'stack_problems "-f docker-compose.yml"\n'
    )
    r = subprocess.run([bash, "-c", script], capture_output=True, timeout=30)
    assert r.stdout.decode().strip() == ""
    assert "ps -aq core db" in calls.read_text()
    assert "config --services" in START_PS1 and "ps -aq @services" in START_PS1
