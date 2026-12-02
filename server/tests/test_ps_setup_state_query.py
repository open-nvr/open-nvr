# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""start.ps1 can ask the database whether first-time setup is done.

Windows PowerShell 5.1 mangles double quotes inside an argument passed to a
native program. Get-SetupStateFromDb passed `psql ... -c "SELECT ..."` as the
`sh -c` argument, so psql ran with a broken command line and printed nothing,
and every Windows start said "Could not ask the database whether first-time
setup is done" although setup was complete (2026-12-02). The query now goes
in on stdin and the argument holds no double quotes.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
START_PS1 = (REPO_ROOT / "start.ps1").read_text(encoding="utf-8-sig")


def _body() -> str:
    m = re.search(r"^function Get-SetupStateFromDb \{.*?\n^\}", START_PS1, re.M | re.S)
    assert m, "Get-SetupStateFromDb not found"
    return m.group(0)


def test_the_native_argument_holds_no_double_quotes():
    sh = re.search(r"^\s*\$sh = '([^']*)'\s*$", _body(), re.M)
    assert sh, "$sh must be one single-quoted string"
    assert '"' not in sh.group(1)
    assert "$query | & docker compose" in _body()        # the query on stdin


def test_the_answer_is_still_read_the_same_way():
    """The parsing after the call is unchanged: three numbers, or the
    "no users table" error. Run on PowerShell with a fake docker."""
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if ps is None:
        pytest.skip("no PowerShell")
    script = (
        "function docker { $in = @($input) -join ''; $global:LASTEXITCODE = 0; "
        "if ($in -match 'FROM users') { '2|0|3' } }\n"
        + _body() + "\nGet-SetupStateFromDb -ComposeArgs @('-f','x.yml')\n"
    )
    r = subprocess.run([ps, "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == "complete", r.stderr
