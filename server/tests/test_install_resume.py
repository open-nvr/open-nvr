# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""An install that stops part-way is not treated as finished. (#1098)

The installer creates .env at its start and asks questions until the end.
When it stopped in between (an SSH session dropped on a board), the next
./start.sh saw .env, started "with the current configuration", and the
questions never reached (one-click apps among them) kept .env.example's
defaults, silently. The installer now writes SETUP_STATE=in_progress when
it opens .env and done after its last question; the launchers act on it.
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


def _function(src: str, name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", src, re.M | re.S)
    assert m, f"{name} not found"
    return m.group(0)


@pytest.mark.parametrize(("env", "unfinished"), [
    ("SETUP_STATE=in_progress\n", True),
    ("SETUP_STATE=done\n", False),
    ("SETUP_STATE=\n", False),
    ("OTHER=1\n", False),                       # a .env from before the marker
    ("SETUP_STATE=in_progress   # a comment\n", True),
])
def test_start_sh_reads_the_marker(tmp_path, env, unfinished):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    (tmp_path / ".env").write_text(env, encoding="utf-8")
    script = (_function(START_SH, "get_env_var") + _function(START_SH, "setup_unfinished")
              + "setup_unfinished\n")
    r = subprocess.run([bash, "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=20)
    assert (r.returncode == 0) is unfinished, r.stderr


def test_the_installer_marks_the_setup_in_progress_as_soon_as_env_exists():
    prep = _function(INSTALL_SH, "prepare_environment")
    created = prep.index("cp .env.example .env")
    marked = prep.index("env_set SETUP_STATE in_progress")
    first_question = prep.index("configure_admin_account")
    assert created < marked < first_question


def test_the_installer_marks_it_done_only_after_its_last_question():
    main = _function(INSTALL_SH, "main")
    done = main.index("env_set SETUP_STATE done")
    asks = [m.start() for m in re.finditer(r"ask_yes_no|pull_and_build|prepare_environment", main)]
    assert asks and max(asks) < done, "a question comes after the setup is marked done"
    assert done < main.index('exec "$PROJECT_ROOT/start.sh" up')


def test_the_front_door_continues_the_setup():
    """No menu: a choice between finishing and skipping confused people
    (2026-12-02), and finishing takes no longer, as every question accepts
    Enter. `start.sh up` still starts a half-configured install."""
    start = _function(START_SH, "run_start")
    resume = start.index("if setup_unfinished")
    assert resume < start.index("An existing OpenNVR configuration")
    branch = start[resume:start.index("An existing OpenNVR configuration")]
    # The installer in install mode asks every question with the answers so
    # far as defaults, then starts OpenNVR.
    assert 'exec bash "$INSTALLER"' in branch
    assert "read " not in branch and "run_up" not in branch
    assert "choose 1" not in START_SH
    ps1 = (REPO_ROOT / "start.ps1").read_text(encoding="utf-8-sig")
    ps_branch = ps1[ps1.index("(Test-SetupUnfinished)) {"):ps1.index("An existing OpenNVR configuration")]
    assert "& $installer; exit $LASTEXITCODE" in ps_branch and "Read-Host" not in ps_branch
    assert "choose 1" not in ps1


def test_up_warns_but_still_starts():
    """The updater and scripts call `start.sh up`: a half-configured install
    must not stop them, nor start silently."""
    up = _function(START_SH, "run_up")
    assert "if setup_unfinished; then warn_setup_unfinished" in up
    warn = _function(START_SH, "warn_setup_unfinished")
    assert "./start.sh" in warn


def test_an_install_over_ssh_warns_outside_tmux():
    main = _function(INSTALL_SH, "main")
    assert "SSH_CONNECTION" in main and "TMUX" in main and "STY" in main
    assert main.index("SSH_CONNECTION") < main.index("prepare_environment")


def test_the_example_env_documents_it_empty():
    example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^SETUP_STATE=$", example, re.M), "an old .env without it must count as done"


def test_windows_does_the_same():
    prep = INSTALL_PS1[INSTALL_PS1.index("function Prepare-Environment"):]
    prep = prep[: prep.index("\nfunction ", 1)]
    assert prep.index("Copy-Item '.env.example' '.env'") < prep.index("Set-EnvValue SETUP_STATE 'in_progress'")
    tail = INSTALL_PS1[INSTALL_PS1.rindex("Set-EnvValue SETUP_STATE 'done'"):]
    assert "start.ps1') up" in tail and "Ask-YesNo" not in tail
    start = START_PS1[START_PS1.index("function Invoke-Start"):]
    assert start.index("Test-SetupUnfinished") < start.index("An existing OpenNVR configuration")
    up = START_PS1[START_PS1.index("function Invoke-Up"):]
    assert "Show-SetupUnfinishedWarning" in up[: up.index("\nfunction ", 1)]
