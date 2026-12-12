# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The capture pool returns the CURRENT frame, not the next queued one."""
from __future__ import annotations

import sys
import time
from collections import deque
from pathlib import Path
from typing import cast

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import frame_capture
from services.frame_capture import CaptureFactory, PersistentCapturePool


class _QueuedCapture:
    """A cv2-shaped capture with a backlog: grabs of queued frames return
    at once; a grab past the queue 'waits' for the stream (sleeps) and
    then yields the live frame."""

    def __init__(self, url, queued, live_wait=0.03):
        self.url = url
        self.queued = list(queued)
        self.live_wait = live_wait
        self.live_no = 0
        self.current = None
        self.grabs = 0

    def isOpened(self):  # noqa: N802 - cv2 spelling
        return True

    def grab(self):
        self.grabs += 1
        if self.queued:
            self.current = self.queued.pop(0)
            return True
        time.sleep(self.live_wait)
        self.live_no += 1
        self.current = f"live-{self.live_no}"
        return True

    def retrieve(self):
        return (self.current is not None), self.current

    def read(self):
        ok = self.grab()
        return ok, self.current

    def release(self):
        pass


def _pool(cap):
    return PersistentCapturePool(capture_factory=lambda url: cap,
                                 encode_jpeg=lambda frame, q: str(frame).encode())


def test_a_stale_backlog_is_drained_and_the_live_frame_returned():
    cap = _QueuedCapture("rtsp://cam", queued=[f"old-{i}" for i in range(40)])
    pool = _pool(cap)
    assert pool.get_jpeg(1, "rtsp://cam") == b"live-1"
    assert cap.grabs == 41, "40 queued grabs, then the one that waited"
    # Next call: nothing queued, one grab waits, that is the frame.
    assert pool.get_jpeg(1, "rtsp://cam") == b"live-2"


def test_the_drain_is_bounded(monkeypatch):
    monkeypatch.setattr(frame_capture, "DRAIN_MAX_GRABS", 10)
    cap = _QueuedCapture("rtsp://cam", queued=[f"old-{i}" for i in range(500)])
    pool = _pool(cap)
    out = pool.get_jpeg(1, "rtsp://cam")
    assert out is not None and cap.grabs == 11


class _ReadOnlyCapture:
    def __init__(self, url):
        self.n = 0

    def isOpened(self):  # noqa: N802 - cv2 spelling
        return True

    def read(self):
        self.n += 1
        return True, f"frame-{self.n}"

    def release(self):
        pass


def test_a_capture_without_grab_still_works():
    pool = PersistentCapturePool(capture_factory=_ReadOnlyCapture,
                                 encode_jpeg=lambda frame, q: str(frame).encode())
    assert pool.get_jpeg(1, "rtsp://cam") == b"frame-1"
    assert pool.get_jpeg(1, "rtsp://cam") == b"frame-2"


def test_a_failed_first_grab_reopens_like_a_failed_read():
    class _Dead(_QueuedCapture):
        def grab(self):
            return False

    made = []

    def factory(url):
        cap = _Dead(url, queued=[]) if not made else _QueuedCapture(url, queued=["x"])
        made.append(cap)
        return cap

    pool = PersistentCapturePool(capture_factory=factory, encode_jpeg=lambda f, q: str(f).encode())
    assert pool.get_jpeg(1, "rtsp://cam") is not None
    assert len(made) == 2


# ── A gap longer than the drain can cover ──────────────────────────
#
# The gap decision is about elapsed time only, so these tests drive a
# clock instead of backdating pool state or sleeping. One clock is
# shared by the fake stream (a frame every 40 ms, i.e. 25 fps) and by
# the pool's ``time.monotonic()`` calls, which makes a minutes-long gap
# free and the 6 s boundary exact.

_TICKS_PER_SECOND = 3_000_000


class _FakeClock:
    """A ``time`` stand-in with integer ticks and a frame counter."""

    def __init__(self, fps: int = 25) -> None:
        self.ticks = 0
        self.frame_ticks = _TICKS_PER_SECOND // fps

    def monotonic(self) -> float:
        return self.ticks / _TICKS_PER_SECOND

    @property
    def frame(self) -> int:
        """Index of the newest frame the stream has produced."""
        return self.ticks // self.frame_ticks

    def advance(self, seconds: float) -> None:
        self.ticks += round(seconds * _TICKS_PER_SECOND)

    def wait_until(self, frame: int) -> None:
        self.ticks = max(self.ticks, frame * self.frame_ticks)


class _Stream:
    """A cv2-shaped capture fed by a ``_FakeClock``.

    The queue is whatever arrived since the last grab: frames the clock
    has already produced come back immediately, and a grab that has
    caught up waits for the next frame and moves the clock one interval.
    That is what the drain's ``DRAIN_LIVE_EDGE_SECONDS`` check sees as
    the live edge.
    """

    def __init__(
        self, clock: _FakeClock, url: str, name: str, *, opened: bool = True
    ) -> None:
        self.clock = clock
        self.url = url
        self.name = name
        self.opened = opened
        self.next_frame = clock.frame
        self.grabs = 0
        self.releases = 0
        self.grabs_after_release = 0
        self.fail_grab = False
        self.fail_retrieve = False
        self.raise_on_retrieve = False

    def isOpened(self) -> bool:  # noqa: N802 - cv2 spelling
        return self.opened

    def fail(self, mode: str) -> None:
        """Make the next read fail in the named way, once."""
        if mode == "grab":
            self.fail_grab = True
        elif mode == "retrieve":
            self.fail_retrieve = True
        else:
            self.raise_on_retrieve = True

    def grab(self) -> bool:
        self.grabs += 1
        if self.releases:
            self.grabs_after_release += 1
        if self.fail_grab:
            self.fail_grab = False
            return False
        self.next_frame += 1
        if self.next_frame > self.clock.frame:
            self.clock.wait_until(self.next_frame)
        return True

    def retrieve(self) -> tuple[bool, str | None]:
        if self.fail_retrieve:
            self.fail_retrieve = False
            return False, None
        if self.raise_on_retrieve:
            self.raise_on_retrieve = False
            raise RuntimeError("decoder failed")
        return True, f"{self.name}-{self.next_frame}"

    def read(self) -> tuple[bool, str | None]:
        """cv2's one-call read; the pool prefers ``grab``/``retrieve``."""
        if not self.grab():
            return False, None
        return self.retrieve()

    def release(self) -> None:
        self.releases += 1


class _World:
    """A pool wired to the fake clock, with per-open fault injection.

    ``plan`` holds one mode per upcoming open: ``ok``, ``raises``,
    ``unopened``, or a read failure (``grab`` / ``retrieve`` /
    ``raise``) on that capture's first read.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.clock = _FakeClock()
        self.streams: list[_Stream] = []
        self.opens: list[str] = []
        self.plan: deque[str] = deque()
        monkeypatch.setattr(frame_capture, "time", self.clock)
        self.pool = PersistentCapturePool(
            capture_factory=cast(CaptureFactory, self._open),
            encode_jpeg=self._encode,
        )

    def _open(self, url: str) -> _Stream:
        self.opens.append(url)
        mode = self.plan.popleft() if self.plan else "ok"
        if mode == "raises":
            raise RuntimeError("camera unavailable")
        stream = _Stream(
            self.clock, url, f"cap{len(self.streams) + 1}", opened=mode != "unopened"
        )
        self.streams.append(stream)
        if mode in {"grab", "retrieve", "raise"}:
            stream.fail(mode)
        return stream

    @staticmethod
    def _encode(frame: object, quality: int) -> bytes:
        return str(frame).encode()

    def live(self) -> bytes:
        """The newest frame of the most recently opened capture."""
        return f"{self.streams[-1].name}-{self.clock.frame}".encode()


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    return _World(monkeypatch)


# A first read succeeds at t=0.04 s (frame 1). At 25 fps the 150-grab
# drain covers exactly 6 s = 150 frames, so a gap of 6.0 s is still
# drainable and 6.000001 s is not.
@pytest.mark.parametrize(
    ("gap", "reopens", "old_grabs"),
    [
        (2.0, 0, 51),
        (5.96, 0, 150),
        (6.0, 0, 151),
        (6.000001, 1, 0),
        (6.04, 1, 0),
        (150.0, 1, 0),
    ],
)
def test_a_gap_is_reopened_only_once_the_drain_cannot_cover_it(
    world: _World, gap: float, reopens: int, old_grabs: int
) -> None:
    assert world.pool.get_jpeg(1, "cam") == world.live()
    first = world.streams[0]
    before = first.grabs

    world.clock.advance(gap)

    assert world.pool.get_jpeg(1, "cam") == world.live(), "a stale frame was returned"
    assert len(world.opens) == 1 + reopens
    assert first.grabs - before == old_grabs
    if reopens:
        assert first.releases == 1
        assert first.grabs_after_release == 0, "the old capture was drained before reopening"
        assert world.streams[-1].grabs == 1, "a fresh capture is live on its first grab"
    else:
        assert first.releases == 0


def test_repeated_short_gaps_keep_using_the_drain(world: _World) -> None:
    assert world.pool.get_jpeg(1, "cam") == world.live()
    for _ in range(6):
        world.clock.advance(3.0)
        assert world.pool.get_jpeg(1, "cam") == world.live()
    assert len(world.opens) == 1, "each read resets the age; no single gap exceeded 6 s"
    assert world.streams[0].releases == 0


def test_repeated_long_gaps_each_reopen_once(world: _World) -> None:
    assert world.pool.get_jpeg(1, "cam") == world.live()
    for expected_opens in (2, 3):
        world.clock.advance(150.0)
        assert world.pool.get_jpeg(1, "cam") == world.live()
        assert len(world.opens) == expected_opens
        world.clock.advance(2.0)
        assert world.pool.get_jpeg(1, "cam") == world.live()
        assert len(world.opens) == expected_opens, "a short gap after a reopen still drains"
    assert [stream.releases for stream in world.streams[:-1]] == [1, 1]


def test_a_failed_open_after_a_long_gap_is_retried_once_by_the_next_call(
    world: _World,
) -> None:
    assert world.pool.get_jpeg(1, "cam") == world.live()
    world.clock.advance(150.0)

    world.plan.append("raises")
    assert world.pool.get_jpeg(1, "cam") is None
    assert len(world.opens) == 2, "the failed reopen is attempted once"
    assert world.streams[0].releases == 1

    assert world.pool.get_jpeg(1, "cam") == world.live()
    assert len(world.opens) == 3, "recovery opens once; the stale age was cleared"


@pytest.mark.parametrize("before", ["first", "short", "long"])
@pytest.mark.parametrize("failure", ["grab", "retrieve", "raise"])
def test_a_failed_read_and_retry_leaves_no_stale_handle(
    world: _World, before: str, failure: str
) -> None:
    if before != "first":
        assert world.pool.get_jpeg(1, "cam") == world.live()
        world.clock.advance(1.0 if before == "short" else 150.0)
    if before == "short":
        world.streams[-1].fail(failure)
        world.plan.append(failure)
    else:
        # The first open (if any) and the one retry both fail their read.
        world.plan.extend([failure, failure])

    assert world.pool.get_jpeg(1, "cam") is None
    attempts = len(world.opens)
    failed = world.streams[-1]
    assert failed.releases == 1, "the failed capture was left open"
    assert failed.grabs_after_release == 0

    # The next poll must open once and return the live frame, not drain
    # the failed capture's backlog.
    world.clock.advance(150.0)
    assert world.pool.get_jpeg(1, "cam") == world.live()
    assert len(world.opens) == attempts + 1
    assert failed.grabs_after_release == 0

    world.pool.release_all()
    assert [stream.releases for stream in world.streams] == [1] * len(world.streams)
