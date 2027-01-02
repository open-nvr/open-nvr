# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The recordings ownership fix must never hold up core's boot.

``docker-entrypoint.sh`` chowns whatever under ``/app/recordings`` is not
owned by opennvr (#243). It used to do that in the foreground, before
supervisord. On a mount where ownership does not stick (NFS with
root_squash, SMB, NTFS through Docker Desktop), every file is "not
opennvr" on every start, so every boot re-walked the whole archive and
core sat on "Fixing ownership of non-opennvr files in recordings tree..."
until its healthcheck marked it unhealthy. An operator worked around it
by mounting their own entrypoint without the line.

The walk must run in the background, and only where a probe shows chown
actually works on that mount.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
_ENTRYPOINT = (REPO_ROOT / "docker-entrypoint.sh").read_text(encoding="utf-8")


def _recordings_block() -> str:
    match = re.search(
        r'^if \[ -d "/app/recordings" \]; then\n(.*?)^fi\n', _ENTRYPOINT, re.M | re.S
    )
    assert match, "recordings ownership block not found in docker-entrypoint.sh"
    return match.group(1)


def test_the_walk_runs_in_the_background():
    block = _recordings_block()
    sub = re.search(r"^\s*\(\n(.*?)^\s*\) &\s*$", block, re.M | re.S)
    assert sub, "the recordings find is not inside a backgrounded ( ... ) & subshell"
    assert "find /app/recordings" in sub.group(1)
    # And nowhere outside it.
    assert "find /app/recordings" not in block.replace(sub.group(0), "")


def test_the_walk_is_skipped_where_chown_does_not_stick():
    block = _recordings_block()
    probe = block.index("chown opennvr:opennvr \"$_probe\"")
    walk = block.index("find /app/recordings")
    assert probe < walk, "the chown probe must run before, and gate, the walk"
    assert 'stat -c %U "$_probe"' in block, (
        "the probe must check the resulting owner: on some mounts chown "
        "returns 0 and changes nothing"
    )


# --- #1444: a recordings folder the recorder cannot write to is reported ----


def _writable_check() -> str:
    match = re.search(r"^recordings_writable_check\(\) \{\n.*?^\}\n", _ENTRYPOINT, re.M | re.S)
    assert match, "recordings_writable_check not found in docker-entrypoint.sh"
    return match.group(0)


def test_the_write_check_runs_as_the_recorders_user_and_before_the_handoff():
    """Root can write to almost anything, which is what hid an NFS share
    that refused uid 1000: the check has to run as the opennvr user."""
    body = _writable_check()
    assert "gosu opennvr sh -c 'touch" in body
    call = _ENTRYPOINT.index("\nrecordings_writable_check\n")
    assert call < _ENTRYPOINT.index("exec gosu opennvr /usr/bin/supervisord")


def test_the_write_check_never_stops_the_start():
    body = _writable_check()
    assert "exit" not in body
    assert body.rstrip().endswith("return 0\n}")


def _run_write_check(tmp_path, recordings: Path):
    import os
    import shutil
    import subprocess

    import pytest

    bash = shutil.which("bash")
    if os.name == "nt" or bash is None or not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("needs bash as an ordinary user")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # gosu <user> cmd... -> cmd...; id -u opennvr -> 1000
    (bin_dir / "gosu").write_text('#!/bin/sh\nshift\nexec "$@"\n')
    (bin_dir / "id").write_text("#!/bin/sh\necho 1000\n")
    for shim in ("gosu", "id"):
        (bin_dir / shim).chmod(0o755)
    script = _writable_check().replace("/app/recordings", str(recordings))
    script += "recordings_writable_check\necho rc=$?\n"
    return subprocess.run(
        [bash, "-c", script], capture_output=True, text=True, timeout=30,
        env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
    )


def test_a_writable_folder_says_nothing_and_leaves_nothing(tmp_path):
    rec = tmp_path / "rec"
    rec.mkdir()
    done = _run_write_check(tmp_path, rec)
    assert done.stdout.strip() == "rc=0" and done.stderr == ""
    assert list(rec.iterdir()) == []


def test_an_unwritable_folder_is_reported_with_both_fixes(tmp_path):
    rec = tmp_path / "rec"
    rec.mkdir()
    rec.chmod(0o555)
    try:
        done = _run_write_check(tmp_path, rec)
    finally:
        rec.chmod(0o755)
    assert done.stdout.strip() == "rc=0", "the check must not stop the start"
    assert "the recordings folder is not writable by uid 1000" in done.stderr
    assert "sudo chown -R 1000:1000" in done.stderr
    assert 'DOCKER_QUICKSTART.md, "Recordings on a NAS (NFS)"' in done.stderr


def test_the_nas_section_the_messages_point_at_exists():
    quickstart = (REPO_ROOT / "DOCKER_QUICKSTART.md").read_text(encoding="utf-8")
    assert "\n### Recordings on a NAS (NFS)\n" in quickstart
    for pointer in (_ENTRYPOINT,
                    (REPO_ROOT / ".env.example").read_text(encoding="utf-8"),
                    (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")):
        assert "Recordings on a NAS (NFS)" in pointer


def test_the_folder_itself_is_chowned_before_the_write_check():
    """The ownership walk runs in the background. On a folder Docker created
    as root, the write check raced it and reported "not writable" about one
    start in twelve (seen on a test server with the real image): the top
    folder has to be the recorder's before the check, not whenever the walk
    gets to it."""
    block = _recordings_block()
    top = block.index("chown opennvr:opennvr /app/recordings ")
    walk = block.index("find /app/recordings")
    assert top < walk
    sub = re.search(r"^\s*\(\n(.*?)^\s*\) &\s*$", block, re.M | re.S)
    assert "chown opennvr:opennvr /app/recordings " not in sub.group(1), (
        "the top-folder chown must be in the foreground, not in the walk"
    )
    assert _ENTRYPOINT.index("chown opennvr:opennvr /app/recordings ") < _ENTRYPOINT.index(
        "\nrecordings_writable_check\n"
    )
