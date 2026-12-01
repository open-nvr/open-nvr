# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The launchers ask the database before saying first-time setup is done. (#1092)

They used to infer it: core healthy and no setup token in its log meant
"First-time setup is already complete. Log in at http://localhost:8000".
A fresh install whose core never set up its database (#1090) looks exactly
like that, so the operator was told to log in to an install with no tables
and no admin, at an address only the server itself can open.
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


def _function(src: str, name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", src, re.M | re.S)
    assert m, f"{name} not found in start.sh"
    return m.group(0)


def _classify(rc: int, out: str) -> str:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    script = _function(START_SH, "classify_setup_state") + 'classify_setup_state "$1" "$2"\n'
    r = subprocess.run([bash, "-c", script, "classify", str(rc), out],
                       capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.mark.parametrize(("rc", "out", "state"), [
    (0, "1|0|1\n", "complete"),
    (0, "2|0|3", "complete"),
    (0, "0|1|1", "pending"),          # the seeded admin has no password yet
    (0, "1|1|2", "pending"),
    (0, "0|0|0", "no_admin"),
    (0, "0|0|2", "unknown"),          # users, but no active superuser with a password
    # What the board's psql said: core never created the schema.
    (1, 'ERROR:  relation "users" does not exist\nLINE 1: ...', "no_schema"),
    (1, "service \"db\" is not running", "unknown"),
    (0, "", "unknown"),
    (0, "garbage", "unknown"),
    (0, "1||1", "unknown"),
])
def test_the_database_decides(rc, out, state):
    assert _classify(rc, out) == state


def test_the_bash_launcher_asks_before_it_says_complete():
    fn = _function(START_SH, "print_first_time_setup_token")
    no_banner = fn[fn.index("else\n        # Healthy and no banner"):]
    assert "setup_state_from_db" in no_banner
    complete = no_banner[no_banner.index("complete)"):no_banner.index(";;")]
    assert "already complete" in complete
    # Core's port is 127.0.0.1 over HTTP: never send anyone there.
    assert "localhost:8000" not in fn
    assert 'url="https://' in no_banner


def test_the_query_matches_cores_own_rule():
    """Core arms a token while any user has password_set = false
    (services/first_time_setup_service.py); the launcher counts the same."""
    q = _function(START_SH, "setup_state_from_db")
    assert "NOT password_set" in q and "is_superuser AND is_active AND password_set" in q
    svc = (REPO_ROOT / "server" / "services" / "first_time_setup_service.py").read_text(encoding="utf-8")
    assert "User.password_set.is_(False)" in svc


def test_the_powershell_launcher_asks_too():
    fn = START_PS1[START_PS1.index("function Show-FirstTimeSetupToken"):]
    fn = fn[: fn.index("\nfunction ", 1)]
    assert "Get-SetupStateFromDb" in fn
    assert "localhost:8000" not in fn
    assert "relation \"users\" does not exist" in START_PS1
