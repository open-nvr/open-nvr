# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Uninstall removes digest-pinned images and the cosign image. (vms, 2026-12-02)

After `./start.sh uninstall` on a Linux box, three images stayed:
- ghcr.io/open-nvr/sites and ghcr.io/open-nvr/attendly, pulled by digest by
  the App Catalog. `docker images` prints them as "repo:<none>", which is not
  a reference Docker accepts, so `docker image rm` failed every time and the
  uninstaller said "still in use" with no container left at all. Docker 29
  prints no digest for them either; only the image id works.
- ghcr.io/sigstore/cosign/cosign:v2.4.1, pulled by the updater and built into
  the app-installer (scripts/app-installer/Dockerfile, one folder deeper
  than the uninstaller looked).
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
UNINSTALL_SH = (REPO_ROOT / "scripts" / "uninstall.sh").read_text(encoding="utf-8")
UNINSTALL_PS1 = (REPO_ROOT / "scripts" / "uninstall.ps1").read_text(encoding="utf-8-sig")


def _func(name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{.*?\n^\}}\n", UNINSTALL_SH, re.M | re.S)
    assert m, f"{name} not found"
    return m.group(0)


def _bash(script: str) -> str:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    return subprocess.run([bash, "-c", script], capture_output=True, text=True, timeout=30).stdout


@pytest.mark.parametrize("line,id_,digest,want", [
    ("ghcr.io/open-nvr/sites:<none>", "d8cc532bd0ab", "", "d8cc532bd0ab"),          # Docker 29
    ("ghcr.io/open-nvr/sites:<none>", "d8cc532bd0ab", "sha256:abc", "ghcr.io/open-nvr/sites@sha256:abc"),
    ("<none>:<none>", "0123456789ab", "<none>", "0123456789ab"),
    ("ghcr.io/open-nvr/core:0.1.12", "aaaa", "sha256:x", "ghcr.io/open-nvr/core:0.1.12"),
])
def test_every_image_gets_a_reference_docker_accepts(line, id_, digest, want):
    out = _bash(_func("image_ref") + f'image_ref "{line}" "{id_}" "{digest}"\n')
    assert out == want


def test_whose_image_it_is_goes_by_the_repository():
    # Classified on the repository before the name becomes an id.
    body = _func("collect")
    assert 'line=$(image_ref "$name" "$id" "$digest")' in body
    assert 'case "$name" in' in body and "ghcr.io/open-nvr/*|opennvr/*) ours=1" in body
    assert "|{{.Digest}}" in body
    assert "$parts[0] -like \"ghcr.io/open-nvr/*\"" in UNINSTALL_PS1
    assert "function Get-ImageRef" in UNINSTALL_PS1


def test_the_cosign_image_is_a_base_image_of_opennvr():
    out = _bash(f"ROOT='{REPO_ROOT.as_posix()}'\n" + _func("pinned_images") + "pinned_images\n")
    assert "ghcr.io/sigstore/cosign/cosign:v2.4.1" in out.split()
    assert "scripts\\*\\Dockerfile" in UNINSTALL_PS1 and "$UpdCosign" in UNINSTALL_PS1
