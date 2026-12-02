# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Every install and start keeps a log. (installation review, P0-4)

After a failed install on a board (2026-12-02) the user had only the
terminal's scrollback. start.sh and scripts/install.sh now send what the
terminal shows to data/logs/<command>-<time>.log as well: colour codes
stripped, the newest 20 kept, the path printed at the start. A run that
hands over to another script (start.sh -> install.sh -> start.sh up) keeps
one log, and the prompts still know they are at a terminal although stdout
now goes through tee.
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


def _funcs(src: str) -> str:
    out = ""
    one = re.search(r"^stdout_tty\(\) \{.*\}$", src, re.M)
    assert one, "stdout_tty not found"
    out += one.group(0) + "\n"
    # The exit trap (P0-5) reports a failed step, then closes the log.
    out += re.search(r"^RUN_STEP=\"\"\nrun_step\(\) \{.*\}$", src, re.M).group(0) + "\n"
    for name in ("start_run_log", "close_run_log", "failure_cause", "report_failure", "on_run_exit"):
        m = re.search(rf"^{name}\(\) \{{.*?\n^\}}\n", src, re.M | re.S)
        assert m, f"{name} not found"
        out += m.group(0)
    return out


def _bash() -> str:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    return bash


@pytest.mark.parametrize("name", ["start.sh", "scripts/install.sh"])
def test_a_run_is_logged_without_colour_codes_and_says_where(tmp_path, name):
    src = START_SH if name == "start.sh" else INSTALL_SH
    script = ("unset OPENNVR_LOG_FILE OPENNVR_STDOUT_TTY OPENNVR_LOG_PID\n" + _funcs(src) + r"""
start_run_log up
printf '\033[0;32m  ✓ OpenNVR is running\033[0m\n'
echo "  an error line" >&2
echo "LOG=$OPENNVR_LOG_FILE"
sleep 1
""")
    r = subprocess.run([_bash(), "-c", script], cwd=tmp_path, capture_output=True, timeout=30)
    out = r.stdout.decode("utf-8", "replace")
    logs = list((tmp_path / "data" / "logs").glob("up-*.log"))
    assert len(logs) == 1, out
    text = logs[0].read_text(encoding="utf-8")
    assert "Log of this run: data/logs/up-" in out            # told where, at the start
    assert "OpenNVR is running" in text and "an error line" in text   # stdout and stderr
    assert "\x1b[" not in text                                   # no colour codes in the file
    assert "\x1b[0;32m" in out                                   # the terminal keeps its colours


@pytest.mark.parametrize("name", ["start.sh", "scripts/install.sh"])
def test_the_log_gets_the_last_lines_without_any_wait(tmp_path, name):
    """The terminal saw the menu and "Nothing started" while the file kept
    only its first line: the shell exited before the log was written. The
    exit trap now waits for it, so no sleep is needed here."""
    src = START_SH if name == "start.sh" else INSTALL_SH
    script = ("unset OPENNVR_LOG_FILE OPENNVR_STDOUT_TTY OPENNVR_LOG_PID\n" + _funcs(src)
              + "start_run_log up\nfor i in $(seq 1 200); do echo \"line $i\"; done\necho LAST-LINE\n")
    subprocess.run([_bash(), "-c", script], cwd=tmp_path, capture_output=True, timeout=30)
    text = next((tmp_path / "data" / "logs").glob("up-*.log")).read_text(encoding="utf-8")
    assert "line 200" in text and text.rstrip().endswith("LAST-LINE")


def test_a_handed_over_run_keeps_one_log(tmp_path):
    script = ("unset OPENNVR_LOG_FILE OPENNVR_STDOUT_TTY OPENNVR_LOG_PID\n" + _funcs(START_SH) + """
start_run_log start
first=$OPENNVR_LOG_FILE
start_run_log up          # what start.sh -> install.sh -> start.sh up does
[ "$OPENNVR_LOG_FILE" = "$first" ] && echo SAME
sleep 1
""")
    r = subprocess.run([_bash(), "-c", script], cwd=tmp_path, capture_output=True, timeout=30)
    assert b"SAME" in r.stdout
    assert [p.name.split("-")[0] for p in (tmp_path / "data" / "logs").glob("*.log")] == ["start"]


def test_only_the_newest_twenty_are_kept(tmp_path):
    logs = tmp_path / "data" / "logs"
    logs.mkdir(parents=True)
    for i in range(25):
        (logs / f"old-{i:02d}.log").write_text("x", encoding="utf-8")
    script = ("unset OPENNVR_LOG_FILE OPENNVR_STDOUT_TTY OPENNVR_LOG_PID\n"
              "for f in data/logs/old-*.log; do touch -d '2026-01-01' \"$f\"; done\n"
              + _funcs(START_SH) + "start_run_log up\nsleep 1\n")
    subprocess.run([_bash(), "-c", script], cwd=tmp_path, capture_output=True, timeout=30)
    left = sorted(p.name for p in logs.glob("*.log"))
    assert len(left) == 20 and any(n.startswith("up-") for n in left)


def test_prompts_ask_whether_the_terminal_was_there_before_tee():
    # Every interactive check uses stdout_tty, which remembers a terminal
    # from before the redirect; a bare `[ -t 1 ]` would be false under tee.
    for name, src in (("start.sh", START_SH), ("scripts/install.sh", INSTALL_SH)):
        code = "\n".join(l.split("#", 1)[0] for l in src.splitlines())
        bare = [l.strip() for l in code.splitlines()
                if re.search(r"\[\[? -t 1\b", l) and "stdout_tty()" not in l and "export OPENNVR_STDOUT_TTY" not in l]
        assert bare == [], f"{name}: {bare}"
    assert "[[ -t 0 ]] && stdout_tty" in INSTALL_SH


def test_start_sh_logs_the_commands_that_install_or_start():
    m = re.search(r'^case "\$COMMAND" in\n\s+(\S+)\) start_run_log "\$COMMAND" ;;', START_SH, re.M)
    assert m, "start.sh does not start a log for its commands"
    assert set(m.group(1).split("|")) >= {"start", "up", "build", "install", "reconfigure"}
