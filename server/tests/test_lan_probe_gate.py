# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The LAN prober is only started on a core whose prober can start. (#960)

The prober (docker-compose.lan-discovery.yml) runs the host agent binary
copied out of the core image, with its key folder mounted read-only. Up to
0.1.12 that binary took a lock file next to the key, could not create it
on the read-only mount, and restarted for ever. The fix (#959) is in no
release up to 0.1.12, yet start.sh still added the overlay for any core
from 0.1.11 on, so every fresh Linux install crash-looped (seen again on an
arm64 board on 2026-12-02: main's scripts with the 0.1.12 core pin).
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
START_SH = (REPO_ROOT / "start.sh").read_text(encoding="utf-8")


def _function(name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", START_SH, re.M | re.S)
    assert m, f"{name} not found in start.sh"
    return m.group(0)


def _gate_allows(tmp_path: Path, core_tag: str) -> bool:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    (tmp_path / ".env").write_text(f"CORE_TAG={core_tag}\n", encoding="utf-8")
    minimum = re.search(r'^LAN_DISCOVERY_MIN_CORE="([0-9.]+)"', START_SH, re.M).group(1)
    script = (f'LAN_DISCOVERY_MIN_CORE="{minimum}"\n' + _function("get_env_var")
              + _function("version_ge") + _function("lan_discovery_core_ok")
              + "lan_discovery_core_ok\n")
    r = subprocess.run([bash, "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=20)
    return r.returncode == 0


@pytest.mark.parametrize("tag", ["0.1.10", "0.1.11", "0.1.12"])
def test_no_prober_on_a_core_whose_prober_cannot_start(tmp_path, tag):
    # 0.1.10: no binary at all; 0.1.11 and 0.1.12: a binary that takes the
    # lock on the read-only key mount and restarts for ever.
    assert not _gate_allows(tmp_path, tag)


@pytest.mark.parametrize("tag", ["0.1.13", "0.2.0", "1.0", "main", "edge", "latest", "SRB-some-branch", ""])
def test_the_prober_runs_where_the_fix_is(tmp_path, tag):
    # The first release after #959, anything newer, and builds of main or a
    # branch (taken as current).
    assert _gate_allows(tmp_path, tag)


def test_the_binary_on_main_takes_no_lock_in_discovery_only_mode():
    """The gate is only right while main's prober really runs on the
    read-only mount: #959 must stay."""
    main_go = (REPO_ROOT / "host-agent" / "cmd" / "opennvr-host" / "main.go").read_text(encoding="utf-8")
    m = re.search(r"func lockPathFor\(keyFile string, discoveryOnly bool\) string \{(.*?)\n\}", main_go, re.S)
    assert m, "lockPathFor changed shape; re-check the LAN prober against its read-only mounts"
    assert re.search(r"if discoveryOnly \{\s*return \"\"", m.group(1))
    overlay = (REPO_ROOT / "docker-compose.lan-discovery.yml").read_text(encoding="utf-8")
    assert "./data/host-agent-key:/key:ro" in overlay and "-discovery-only" in overlay
