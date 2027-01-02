# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cloud pushes end with the server (issue #1468).

A push is an FFmpeg child of the server process and a child does not end
with its parent. Nothing stopped it when the server shut down, so after a
restart of the backend alone the old FFmpeg kept pushing, untracked, and
the start-up resume ran a second one for the same target.

These tests run real child processes (a sleeping Python in place of
FFmpeg): what matters is that the process is gone, not that a method was
called.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture

SLEEPER = "import time; print('ready', flush=True); time.sleep(120)"
# Ignores the polite request to stop, as an FFmpeg stuck on a dead
# connection does.
STUBBORN = (
    "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    "print('ready', flush=True); time.sleep(120)"
)


@pytest.fixture
def service(env, monkeypatch):  # noqa: F811 - the shared fixture
    import services.cloud_streaming_service as css

    svc = css.CloudStreamingService.get_instance()
    monkeypatch.setattr(css.CloudStreamingService, "_streams", {})
    monkeypatch.setattr(svc, "_monitor_task", None, raising=False)
    monkeypatch.setattr(svc, "_shutting_down", False, raising=False)
    monkeypatch.setattr(svc, "shutdown_grace_seconds", 2.0, raising=False)
    svc.code = SLEEPER
    monkeypatch.setattr(
        svc, "_build_ffmpeg_command",
        lambda camera_id, target, **kw: [sys.executable, "-c", svc.code],
        raising=False,
    )
    svc.css = css
    started: list[subprocess.Popen] = []
    svc.started = started
    yield svc
    for process in started:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


async def _start(svc, target_id: str) -> subprocess.Popen:
    target = svc.css.CloudStreamTarget(
        target_id=target_id, camera_id=1, enabled=True,
        server_url="rtmp://example.invalid/live", stream_key="k")
    outcome = await svc.start_stream(target_id, target)
    assert outcome["status"] == "started", outcome
    process = svc._streams[target_id].process
    svc.started.append(process)
    # The child has installed its signal handling once it says so.
    assert (await asyncio.to_thread(process.stdout.readline)).strip() == b"ready"
    return process


def test_shutdown_stops_every_push(service):
    async def run():
        processes = [await _start(service, "a"), await _start(service, "b")]
        monitor = service._monitor_task
        assert all(p.poll() is None for p in processes)
        await service.shutdown()
        return processes, monitor

    processes, monitor = asyncio.run(run())
    assert all(p.poll() is not None for p in processes)
    assert service._streams == {}
    assert monitor is not None and monitor.done()


def test_a_push_that_ignores_the_request_is_killed(service):
    service.code = STUBBORN
    service.shutdown_grace_seconds = 0.3

    async def run():
        process = await _start(service, "stuck")
        began = time.monotonic()
        await service.shutdown()
        return process, time.monotonic() - began

    process, took = asyncio.run(run())
    assert process.poll() is not None
    assert took < 5


def test_nothing_starts_once_shutdown_has_begun(service):
    async def run():
        await service.shutdown()
        target = service.css.CloudStreamTarget(
            target_id="late", camera_id=1, enabled=True,
            server_url="rtmp://example.invalid/live", stream_key="k")
        return await service.start_stream("late", target)

    outcome = asyncio.run(run())
    assert outcome["status"] == "error"
    assert service._streams == {}


def test_the_monitor_does_not_bring_a_push_back_during_shutdown(service):
    """The monitor restarts a push that has ended; it is stopped first."""
    service.code = "print('ready', flush=True)"  # ends at once

    async def run():
        target = service.css.CloudStreamTarget(
            target_id="flap", camera_id=1, enabled=True,
            server_url="rtmp://example.invalid/live", stream_key="k",
            reconnect_delay_seconds=0)
        await service.start_stream("flap", target)
        service.started.append(service._streams["flap"].process)
        await asyncio.sleep(0.2)  # the monitor is now mid-reconnect
        await service.shutdown()
        await asyncio.sleep(0.3)
        return service._monitor_task

    assert asyncio.run(run()) is None
    assert service._streams == {}


def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    # Field 3, after the "(name)": Z is a process that has ended and is
    # only waiting to be collected.
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


@pytest.mark.skipif(sys.platform != "linux", reason="parent-death signal is Linux only")
def test_a_child_ends_when_its_parent_is_killed(tmp_path):
    """The crash case: no shutdown code runs, the kernel ends the child."""
    server_dir = Path(__file__).resolve().parents[1]
    script = tmp_path / "parent.py"
    script.write_text(textwrap.dedent(f"""
        import os, signal, subprocess, sys
        sys.path.insert(0, {str(server_dir)!r})
        from core.child_process import parent_death_preexec

        preexec = parent_death_preexec() if sys.argv[1] == "guarded" else None
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=preexec)
        print(child.pid, flush=True)
        os.kill(os.getpid(), signal.SIGKILL)
    """))

    def orphan(mode: str) -> int:
        out = subprocess.run([sys.executable, str(script), mode],
                             capture_output=True, timeout=30)
        return int(out.stdout.split()[0])

    plain = orphan("plain")
    try:
        # The control: without the request the child is left running. If
        # this ever fails the test below proves nothing.
        time.sleep(0.5)
        assert _alive(plain)
    finally:
        with contextlib.suppress(OSError):
            os.kill(plain, 9)

    guarded = orphan("guarded")
    deadline = time.monotonic() + 5
    while _alive(guarded) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(guarded)
