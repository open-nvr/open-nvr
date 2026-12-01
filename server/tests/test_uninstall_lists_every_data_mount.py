# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Uninstall removes every folder OpenNVR creates under ./data. (#1100)

``./start.sh uninstall`` promises a clean slate, but its list of generated
files missed three folders the stack mounts: data/plugin-keys (each plugin's
one-time bootstrap token, which core keeps if present, so an old install's
token carried into the next one), data/acme and data/acme-webroot (the
Let's Encrypt account key, certificates and challenge files).

The rule this keeps: every ``./data/<folder>`` a compose file mounts is on
both uninstallers' lists, or is tracked in git (shipped content, not state).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _data_mounts() -> set[str]:
    found: set[str] = set()
    for f in list(REPO_ROOT.glob("docker-compose*.yml")) + list(REPO_ROOT.glob("examples/*/docker-compose*.yml")):
        found |= set(re.findall(r"\./data/([A-Za-z0-9_.-]+)", f.read_text(encoding="utf-8")))
    return found


def _tracked_data_folders() -> set[str]:
    out = subprocess.run(["git", "ls-files", "data"], cwd=REPO_ROOT, capture_output=True, text=True)
    if out.returncode != 0:  # not a git checkout (a source tarball): nothing is "tracked"
        return set()
    return {line.split("/")[1] for line in out.stdout.splitlines() if line.count("/") >= 2}


def _sh_files() -> set[str]:
    src = (REPO_ROOT / "scripts" / "uninstall.sh").read_text(encoding="utf-8")
    m = re.search(r'^FILES="(.*?)"', src, re.M | re.S)
    assert m, "FILES not found in scripts/uninstall.sh"
    return set(m.group(1).split())


def _ps1_files() -> set[str]:
    src = (REPO_ROOT / "scripts" / "uninstall.ps1").read_text(encoding="utf-8-sig")
    m = re.search(r"^\$Files = @\((.*?)\)", src, re.M | re.S)
    assert m, "$Files not found in scripts/uninstall.ps1"
    return {p.replace("\\", "/") for p in re.findall(r'"([^"]+)"', m.group(1))}


def test_every_data_mount_is_removed_or_shipped():
    mounts = _data_mounts()
    assert {"plugin-keys", "acme", "acme-webroot"} <= mounts  # the scan sees what it is meant to
    tracked = _tracked_data_folders()
    for name, listed in (("uninstall.sh", _sh_files()), ("uninstall.ps1", _ps1_files())):
        missing = sorted(m for m in mounts if f"data/{m}" not in listed and m not in tracked)
        assert not missing, f"{name} leaves these ./data folders behind: {missing}"


def test_shipped_data_is_not_on_the_list():
    """data/fake-cameras and data/images are in git: an uninstall must not
    delete files of the checkout itself."""
    for listed in (_sh_files(), _ps1_files()):
        assert "data/fake-cameras" not in listed and "data/images" not in listed


def test_both_uninstallers_list_the_same_data_folders():
    sh = {p for p in _sh_files() if p.startswith("data/")}
    ps1 = {p for p in _ps1_files() if p.startswith("data/")}
    assert sh == ps1
