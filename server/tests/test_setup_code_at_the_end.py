# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The setup code is shown at the end, next to the address. (2026-12-03)

The launcher printed core's log banner as it is, in the middle of the run
("Pass this token in the `setup_token` field of POST /auth/first-time-setup
..."), then the update runner's lines, the URLs, a certificate tip and the
API docs; "paste the setup token shown above" pointed at something that had
scrolled away. Now only the code is taken from the banner and it is printed
in the last lines, beside the address, with what to do with it.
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
CODE = "yJ24zN8SI8KLF6knXvGv1z8ZvmEQM1XS02R2M-WtYjA"


def _core_banner() -> str:
    """The banner exactly as server/main.py prints it, with CODE as the token."""
    src = (REPO_ROOT / "server" / "main.py").read_text(encoding="utf-8")
    m = re.search(r"banner = \(\n(.*?)\n\s*\)\n", src, re.S)
    assert m, "core's banner not found in server/main.py"
    parts = re.findall(r'f?"((?:[^"\\]|\\.)*)"', m.group(1))
    text = "".join(parts).replace("\\n", "\n").replace("{token}", CODE)
    assert CODE in text and "POST /auth/first-time-setup" in text
    return text


def _func(name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{.*?\n^\}}\n", START_SH, re.M | re.S)
    assert m, f"{name} not found"
    return m.group(0)


def _bash(script: str) -> str:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    stubs = ("GREEN= YELLOW= RED= GRAY= CYAN= WHITE= NC=\n"
             "get_env_var() { :; }\ndetect_lan_ip() { echo 192.168.2.30; }\n")
    r = subprocess.run([bash, "-c", stubs + script], capture_output=True, text=True, timeout=30)
    return r.stdout


def test_bash_takes_only_the_code_from_cores_banner():
    banner = _core_banner().replace("'", "'\\''")
    out = _bash(_func("setup_code_from_banner") + f"setup_code_from_banner '{banner}'\n")
    assert out.strip() == CODE


def test_the_last_lines_are_the_address_and_the_code():
    out = _bash(_func("print_access_urls") + f"SETUP_CODE={CODE}\nprint_access_urls\n")
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    assert lines[0].startswith("Open") and "https://192.168.2.30/" in lines[0]
    assert lines[1] == f"Setup code  {CODE}"
    assert "Paste the code on the first page" in out and "./start.sh restart" in out
    for gone in ("API Docs", "POST /auth", "OPENNVR_HOST_IP", "login:", "shown above"):
        assert gone not in out


def test_without_a_code_only_the_address():
    out = _bash(_func("print_access_urls") + "SETUP_CODE=\nprint_access_urls\n")
    assert [l.strip() for l in out.splitlines() if l.strip()] == [
        "Open        https://192.168.2.30/      (on this machine: https://localhost/)"]


def test_the_banner_is_no_longer_printed_as_it_is():
    body = _func("print_first_time_setup_token")
    assert 'SETUP_CODE=$(setup_code_from_banner "$banner")' in body
    assert "Rejected as missing or invalid" not in START_SH


def test_powershell_takes_the_code_and_shows_it_at_the_end():
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if ps is None:
        pytest.skip("no PowerShell")
    block = re.search(r"(?ms)^    if \(\$banner\) \{\r?\n        foreach.*?^    \}", START_PS1)
    assert block, "the code extraction in Show-FirstTimeSetupToken not found"
    banner = _core_banner().replace("'", "''")
    script = f"$banner = '{banner}'\n$script:SetupCode = $null\n{block.group(0)}\n$script:SetupCode\n"
    r = subprocess.run([ps, "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == CODE, r.stderr
    show = re.search(r"(?ms)^function Show-RunningInfo \{.*?^\}", START_PS1).group(0)
    assert "Setup code" in show and "API Docs" not in show and "localhost:8000" not in show
