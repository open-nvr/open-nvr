# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""`start.sh update --ref <branch|commit> --unsigned`: a test site on any build.

Only releases and main's edge builds carry a signed manifest, so this path
trusts CI's sha-<7> images instead, checked by their revision label. These
tests pin the parts that need no Docker: the refusals (it never runs
without --unsigned, and takes no release options), how a branch or a short
hash is found from a shallow one-branch clone, and which images it pulls.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _bash() -> str:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    uname = subprocess.run([bash, "-c", "uname -s"], capture_output=True, text=True).stdout
    if not uname.startswith(("Linux", "Darwin")):
        pytest.skip("start.sh runs on Linux and macOS only (start.ps1 on Windows)")
    return bash


def _git(cwd: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def _site(tmp_path: Path) -> tuple[Path, Path, dict]:
    site = tmp_path / "site"
    (site / "scripts").mkdir(parents=True)
    for f in ("start.sh", "docker-compose.yml"):
        shutil.copy(REPO_ROOT / f, site / f)
    for f in (REPO_ROOT / "scripts").glob("*.sh"):
        shutil.copy(f, site / "scripts" / f.name)
    (site / ".env").write_text("CORE_TAG=0.1.12\n", encoding="utf-8", newline="\n")
    _git(site, "init", "-q")
    fake = tmp_path / "bin"
    fake.mkdir()
    calls = tmp_path / "docker-calls"
    (fake / "docker").write_text(f'#!/bin/sh\necho "$*" >> "{calls.as_posix()}"\nexit 1\n',
                                 encoding="utf-8", newline="\n")
    (fake / "docker").chmod(0o755)
    environ = dict(os.environ, PATH=f"{fake}{os.pathsep}{os.environ['PATH']}")
    return site, calls, environ


@pytest.mark.parametrize("args,says", [
    (["--ref", "SRB-x"], "add --unsigned"),
    (["--unsigned"], "--unsigned is only for --ref"),
    (["--ref", "SRB-x", "--unsigned", "--to", "0.1.9"], "--ref goes alone"),
    (["--ref", "SRB-x", "--unsigned", "--channel", "edge"], "--ref goes alone"),
], ids=["no-unsigned", "unsigned-alone", "with-to", "with-channel"])
def test_refused_before_anything_is_touched(tmp_path, args, says):
    bash = _bash()
    site, calls, environ = _site(tmp_path)
    env_before = (site / ".env").read_text()
    r = subprocess.run([bash, "./start.sh", "update", *args], cwd=site, env=environ,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode != 0
    assert says in r.stdout + r.stderr
    assert not calls.exists()                       # Docker was never asked
    assert (site / ".env").read_text() == env_before


def _source(bash: str, cwd: Path, snippet: str, environ: dict | None = None) -> subprocess.CompletedProcess:
    script = f'. "{(REPO_ROOT / "scripts" / "update-host.sh").as_posix()}"\n{snippet}\n'
    return subprocess.run([bash, "-c", script], cwd=cwd, env=environ or dict(os.environ),
                          capture_output=True, text=True, timeout=60)


def test_a_branch_or_short_hash_is_found_from_a_shallow_one_branch_clone(tmp_path):
    bash = _bash()
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    (origin / "f").write_text("1")
    _git(origin, "add", "f")
    _git(origin, "commit", "-q", "-m", "one")
    _git(origin, "checkout", "-q", "-b", "SRB-feature/x")
    (origin / "f").write_text("2")
    _git(origin, "commit", "-q", "-am", "two")
    middle = _git(origin, "rev-parse", "HEAD")
    (origin / "f").write_text("3")
    _git(origin, "commit", "-q", "-am", "three")
    tip = _git(origin, "rev-parse", "HEAD")
    _git(origin, "checkout", "-q", "main")
    site = tmp_path / "site"
    _git(tmp_path, "clone", "-q", "--depth", "1", "--single-branch", "--branch", "main",
         origin.as_uri(), str(site))

    got = _source(bash, site, 'upd_ref_commit "SRB-feature/x"')
    assert got.returncode == 0, got.stderr
    assert got.stdout.strip() == tip
    got = _source(bash, site, f'upd_ref_commit "{middle[:8]}"')    # only on the branch, not main
    assert got.returncode == 0, got.stderr
    assert got.stdout.strip() == middle
    assert _source(bash, site, 'upd_ref_commit "no-such-branch"').returncode != 0
    assert _source(bash, site, 'upd_ref_commit "--upload-pack=x"').returncode != 0


def test_only_the_images_core_tag_picks_are_pulled(tmp_path):
    bash = _bash()
    fake = tmp_path / "bin"
    fake.mkdir()
    # compose config --images, as interpolated with the CORE_TAG it is given.
    (fake / "docker").write_text(
        '#!/bin/sh\n'
        'echo "ghcr.io/open-nvr/core:${CORE_TAG}"\n'
        'echo "ghcr.io/open-nvr/detect-pipeline:${CORE_TAG}-intel"\n'
        'echo "postgres:15-alpine"\n'
        'echo "ghcr.io/open-nvr/yolov8-adapter:main"\n',
        encoding="utf-8", newline="\n")
    (fake / "docker").chmod(0o755)
    environ = dict(os.environ, PATH=f"{fake}{os.pathsep}{os.environ['PATH']}")
    got = _source(bash, tmp_path, 'ARGS="-f docker-compose.yml"; upd_ref_images sha-6a003c7', environ)
    assert got.returncode == 0, got.stderr
    assert got.stdout.split() == ["ghcr.io/open-nvr/core:sha-6a003c7",
                                  "ghcr.io/open-nvr/detect-pipeline:sha-6a003c7-intel"]
