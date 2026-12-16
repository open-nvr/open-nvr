# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Continuous frame source for the Tier-0 pipeline.

Spawns the hwaccel ffmpeg command from :mod:`ffmpeg_presets` against MediaMTX's
substream republish and reads fixed-size raw ``yuv420p`` (I420) frames from its
stdout. Camera/stream drops are normal, so the source restarts ffmpeg with a
small backoff and keeps going.

The frame-reading core (:func:`read_frames`) is a pure generator over any binary
stream, so it is unit-tested with an in-memory buffer; the process lifecycle
(:class:`FrameSource`) takes an injectable ``spawn`` so tests never touch ffmpeg.
"""
from __future__ import annotations

import logging
import random
import re
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from . import qualcomm_decode
from .ffmpeg_presets import (
    DEFAULT_RTSP_TIMEOUT_S,
    HwAccel,
    build_decode_command,
    frame_size_bytes,
    rtsp_timeout_args,
)

log = logging.getLogger("detect_pipeline.frame_source")

# A spawn function takes an argv and returns something Popen-like (``.stdout``
# readable, ``.terminate()``, ``.wait(timeout=...)``, ``.poll()``).
SpawnFn = Callable[[list[str]], "subprocess.Popen[bytes]"]


@dataclass(frozen=True)
class Frame:
    """One decoded I420 frame plus light metadata."""

    data: bytes          # raw yuv420p, len == width*height*3//2
    width: int
    height: int
    seq: int             # monotonic counter since the stream (re)started
    ts: float            # time.monotonic() when the frame was fully read
    # True on the first frame after a DELIBERATE decode-mode flip. seq also
    # resets to 0 there, and the worker counted that as a feed restart — so
    # adaptive decode (on by default) made every healthy camera with
    # intermittent activity look like a flapping feed on the very metric
    # operators alert on.
    deliberate_restart: bool = False

    @property
    def y_plane(self) -> bytes:
        """The luma (Y) plane — the first ``width*height`` bytes.

        Motion detection and downscaling operate on Y only, so this avoids
        touching the chroma planes on the hot path.
        """
        return self.data[: self.width * self.height]


def _read_exact(stream, n: int) -> bytes | None:
    """Read exactly ``n`` bytes; ``None`` at EOF (a partial tail is discarded)."""
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_frames(stream, width: int, height: int, *, _clock=time.monotonic,
                deliberate: bool = False) -> Iterator[Frame]:
    """Yield full I420 frames from a binary readable ``stream`` until EOF.

    A trailing partial frame (torn read at stream end) is discarded, never
    yielded — a half-frame must not reach the detector.
    """
    size = frame_size_bytes(width, height)
    seq = 0
    while True:
        buf = _read_exact(stream, size)
        if buf is None:
            return
        yield Frame(buf, width, height, seq, _clock(), seq == 0 and deliberate)
        seq += 1


def _default_spawn(argv: list[str]) -> "subprocess.Popen[bytes]":
    return subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _jittered(delay: float, rand: Callable[[], float]) -> float:
    """Spread a retry delay over [delay/2, delay] ("equal jitter").

    Cameras fail TOGETHER — MediaMTX restarts, core restarts, the switch
    blips — and identical backoff makes them retry together too, so the
    fleet re-dials in lockstep and the herd never thins. Jitter is what
    turns a synchronised storm into a spread of reconnects; halving the
    floor also means the fleet is not uniformly slower to come back.
    """
    if delay <= 0:
        return 0.0
    return delay * 0.5 + delay * 0.5 * rand()


def scrub_secrets(text: str) -> str:
    """Strip signed query strings out of arbitrary text before logging it.

    Redacting the URL we pass in is not enough: ffmpeg and ffprobe print the
    URL THEY were given in their own diagnostics, and this service surfaces
    that output deliberately (it is what makes a failure diagnosable). So the
    credential comes back through the child's stderr even when every format
    argument is clean.
    """
    return re.sub(r"(\?|&)jwt=[^\s\"'&\]]+", r"\1jwt=<redacted>", text or "")


def redact_url(url: str) -> str:
    """Drop the query string from a stream URL before logging it.

    The MediaMTX tap URL carries a signed ``?jwt=`` granting wildcard read
    access to every camera. Logging it verbatim writes a live credential to
    disk and to any log shipper — and buries the actual message under a
    900-character token. Path is kept; secrets are not.
    """
    base, sep, _query = str(url).partition("?")
    return f"{base}?<redacted>" if sep else base


class _StderrTail:
    """Drain an ffmpeg process's stderr on a daemon thread, keeping the tail.

    stderr is a pipe with a ~64KB kernel buffer. ffmpeg at ``-loglevel
    warning`` chatters on a lossy RTSP feed, and if NOBODY reads that pipe it
    fills, ffmpeg BLOCKS writing to it, and it stops producing frames on
    stdout — a permanent stall that looks exactly like a dead camera and gets
    worse the flakier the feed is. Draining is what keeps the decoder alive.

    Keeping the last few lines is the second half: "source ended" with
    ffmpeg's own reason attached is diagnosable; without it, every failure
    (401, refused, unsupported codec, timeout) reads identically.
    """

    def __init__(self, stream, *, keep: int = 6) -> None:
        self._lines: deque[str] = deque(maxlen=keep)
        self._stream = stream
        if stream is None:          # injected fake proc in tests
            return
        threading.Thread(
            target=self._drain, name="ffmpeg-stderr", daemon=True
        ).start()

    def _drain(self) -> None:
        try:
            for raw in iter(self._stream.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    self._lines.append(line)
        except Exception:  # pragma: no cover - pipe torn down on terminate
            pass

    def text(self) -> str:
        return scrub_secrets(" | ".join(self._lines))


#: Returned by ``_FrameSlot.take(timeout)`` when the wait ran out with the
#: slot still open and empty: the decoder is alive but has produced nothing.
STALLED = object()

#: How long a running ffmpeg may go without decoding a single frame before
#: the source gives up on that session and respawns it. A stream can keep
#: FLOWING while nothing decodes: the Ventuno Q's office camera (2026-11-09)
#: had its RTP clock wrap after 13 h 15 min and the relay in front of it
#: clamped every timestamp to "previous + 1 tick", so ffmpeg received 15
#: packets a second, the fps filter never saw time advance, and the reader
#: sat in a blocking read for hours — /health said "stale", nothing
#: recovered. Keyframe-only decode of a stream without keyframes looks the
#: same. 60 s is far above any GOP (keyframe-only idle decode yields a frame
#: per GOP, 1–4 s) and the RTSP socket timeout (10 s), so it only ever fires
#: when ffmpeg truly decodes nothing.
DEFAULT_STALL_SECONDS = 60.0


class _FrameSlot:
    """Single-slot handoff between the stdout drain thread and the detect loop.

    Why a thread at all: the detect loop used to read ffmpeg's stdout
    itself, so detection latency was backpressure on the decoder. The only
    slack was the kernel pipe — 64 KiB on Linux, ~2% of one 1080p I420
    frame — so a detector over its frame budget stalled ffmpeg almost at
    once, MediaMTX dropped the reader, and the session died: a "flaky
    camera" (``Failed reading RTSP data: End of file``) that was really us,
    and the region budget shedding accuracy in the busiest scenes to avoid
    it (#507). Now a drain thread reads at line rate into THIS slot and the
    detect loop takes the newest frame; what the detector did not get to is
    overwritten and counted. Frames are dropped; sessions are not.

    One slot, so memory stays O(1) per camera: a queue that grows under
    load would only move the stall into RAM.

    Two rules keep the contract the worker relies on:

    * **seq 0 is never overwritten.** ``Frame.seq`` resetting to 0 is how the
      worker sees a restart (and ``deliberate_restart`` rides on that frame).
      The drain waits for the consumer to take it — one frame of the old
      blocking behaviour, at session start only.
    * ``drop=False`` blocks the drain whenever the slot is full — the
      pre-#507 behaviour, kept for tests that count exact frames and for
      a caller that would rather stall the decoder than lose frames.
    """

    def __init__(self, *, drop: bool = True) -> None:
        self._cond = threading.Condition()
        self._frame: Frame | None = None
        self._closed = False
        self._drop = drop
        self.dropped = 0

    def put(self, frame: Frame) -> None:
        with self._cond:
            while not self._closed and self._frame is not None and (
                not self._drop or self._frame.seq == 0
            ):
                self._cond.wait()
            if self._closed:
                return
            if self._frame is not None:
                self.dropped += 1
            self._frame = frame
            self._cond.notify_all()

    def take(self, timeout: float | None = None) -> "Frame | None | object":
        """The newest frame, blocking until one arrives; None once closed
        and empty; ``STALLED`` when ``timeout`` seconds pass with neither.

        The timeout is what lets the source notice a decoder that is alive
        but silent. Without it the consumer parks here for as long as
        ffmpeg lives, and a stream that keeps flowing without ever decoding
        (see FrameSource.stall_seconds) keeps it parked for hours."""
        with self._cond:
            deadline = None if timeout is None else time.monotonic() + timeout
            while self._frame is None and not self._closed:
                if deadline is None:
                    self._cond.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._cond.wait(remaining):
                    if self._frame is None and not self._closed:
                        return STALLED
            frame, self._frame = self._frame, None
            self._cond.notify_all()
            return frame

    def close(self) -> None:
        """No more frames will come (EOF, or the consumer is gone). A frame
        already in the slot is still delivered; a blocked put returns."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()


def _drain_frames(stream, width: int, height: int, slot: _FrameSlot, *,
                  deliberate: bool, proc=None) -> None:
    """The drain thread: read frames at line rate into the slot until EOF.

    A read error while ffmpeg is still running is a real fault and is
    logged as one; the same error after the process was terminated is the
    pipe being torn down and is not worth a line. Either way the session
    ends the way EOF ends it — the consumer sees None and restarts.
    """
    try:
        for frame in read_frames(stream, width, height, deliberate=deliberate):
            slot.put(frame)
    except Exception:
        alive = proc is not None and proc.poll() is None
        log.log(logging.WARNING if alive else logging.DEBUG,
                "frame source: reading the decoder's output failed%s",
                "" if alive else " (process already gone)", exc_info=True)
    finally:
        slot.close()


def _terminate(proc) -> None:
    """Best-effort teardown of an ffmpeg process."""
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
    except Exception:  # pragma: no cover - defensive
        log.debug("frame source: error terminating ffmpeg", exc_info=True)


class FrameSource:
    """Continuous, self-restarting I420 frame source for one camera substream."""

    def __init__(
        self,
        rtsp_url: str,
        *,
        width: int,
        height: int,
        fps: int,
        hwaccel: HwAccel = HwAccel.CPU,
        device: str = "/dev/dri/renderD128",
        codec: str = "h264",
        decode_skip: str = "none",
        decode_threads: int = 2,
        fast_decode: bool = False,
        rtsp_transport: str = "tcp",
        rtsp_timeout_s: float = DEFAULT_RTSP_TIMEOUT_S,
        url_provider: Callable[[], str | None] | None = None,
        spawn: SpawnFn | None = None,
        max_restarts: int | None = None,
        max_fruitless_restarts: int = 5,
        backoff_seconds: float = 1.0,
        max_backoff_seconds: float = 8.0,
        min_healthy_seconds: float = 5.0,
        stall_seconds: float | None = DEFAULT_STALL_SECONDS,
        drop_late_frames: bool = True,
        hw_sessions: "qualcomm_decode.SessionBudget | None" = None,
        size_probe: Callable[[str], tuple[int, int] | None] | None = None,
        _probe_codec: Callable[[str], str | None] | None = None,
        _sleep: Callable[[float], None] | None = None,
        _rand: Callable[[], float] | None = None,
    ) -> None:
        self.rtsp_url = rtsp_url
        # Qualcomm hardware decode (qualcomm_decode): the board has few
        # sessions, so a source asks for one at its first spawn and keeps it
        # until it is closed. The stream's codec is read once, then: the
        # hardware path names its decoder by codec, and nothing upstream
        # knows it.
        self._hw_sessions = hw_sessions if hw_sessions is not None else qualcomm_decode.sessions
        self._probe_codec = _probe_codec or probe_codec
        self._hw_slot = False
        self._hw_lock = threading.Lock()
        self._hw_fruitless = 0
        # "What size is this stream now?", asked before a respawn that
        # follows a stream drop (see _stream_resized). Given by a caller
        # that took width and height from the stream itself; None when the
        # size was chosen by the caller, which a camera cannot outdate.
        self._size_probe = size_probe
        self._size_check_due = False
        # The decoder is drained on its own thread and the consumer takes the
        # newest frame; a frame the consumer did not get to is dropped — the
        # worker counts those exactly from the gaps in Frame.seq (see
        # _FrameSlot). False stalls the decoder instead.
        self.drop_late_frames = drop_late_frames
        self.width = width
        self.height = height
        self.fps = fps
        self.hwaccel = hwaccel
        self.device = device
        self.codec = codec
        self.rtsp_transport = rtsp_transport
        self.rtsp_timeout_s = rtsp_timeout_s
        # Optional "give me the current URL for this camera" callback, checked
        # before each respawn. The tap URL embeds a 60-MINUTE JWT resolved at
        # worker start, so without this every respawn past the first hour
        # re-authenticates with a dead token and 401s — the camera can only
        # recover by dying and waiting for a reconcile tick.
        self._url_provider = url_provider
        self.decode_skip = decode_skip
        self.decode_threads = decode_threads
        self.fast_decode = fast_decode
        self._spawn = spawn or _default_spawn
        # None = restart forever (production); an int caps restarts (tests).
        self.max_restarts = max_restarts
        # Consecutive restarts that produced ZERO frames before ending the
        # stream. A dead credential (expired signed tap URL) makes ffmpeg exit
        # instantly forever — restarting with the same URL can never recover.
        # Giving up ends the worker, and the manager's next reconcile
        # resurrects it with a FRESH tap URL from the provider.
        self.max_fruitless_restarts = max_fruitless_restarts
        self.backoff_seconds = backoff_seconds
        # Reachable by construction: with the default schedule the last
        # delay before give-up is backoff * 2**(max_fruitless-2) = 8s, so a
        # 15s cap could never bind and read as dead config.
        self.max_backoff_seconds = max_backoff_seconds
        # How long a session must last to count as "the stream works". Below
        # this, a restart is treated as fruitless (see stream()).
        self.min_healthy_seconds = min_healthy_seconds
        # A session whose ffmpeg is alive but has decoded nothing for this
        # long is ended and respawned (DEFAULT_STALL_SECONDS explains why a
        # live process can be silent). None or <= 0 disables the watchdog.
        self.stall_seconds = stall_seconds
        # Set by close(): ends the restart loop and interrupts the backoff
        # sleep, so a worker parked in backoff stops in milliseconds instead
        # of holding its caller's join() open for the full delay.
        self._closing = False
        # Injectable so retry timing is deterministic in tests.
        self._rand = _rand or random.random
        self._wake = threading.Event()
        self._sleep = _sleep or (lambda secs: self._wake.wait(secs))
        self._current_proc = None
        self._skip_backoff_once = False

    def command(self) -> list[str]:
        return build_decode_command(
            self.rtsp_url,
            width=self.width,
            height=self.height,
            fps=self.fps,
            hwaccel=self.hwaccel,
            device=self.device,
            codec=self.codec,
            rtsp_transport=self.rtsp_transport,
            rtsp_timeout_s=self.rtsp_timeout_s,
            decode_skip=self.decode_skip,
            decode_threads=self.decode_threads,
            fast_decode=self.fast_decode,
        )

    def prepare(self) -> None:
        """Settle the decode backend now, before the first frame is asked
        for. The worker calls it once the source exists, so that what it
        reports (the decode metric, the log) is the backend this stream
        really got. ``stream()`` does the same if nobody did."""
        self._prepare_hardware()

    @property
    def _decoder_said(self) -> str:
        """Who the quoted stderr in a restart log came from: the Qualcomm
        path runs GStreamer, every other path ffmpeg."""
        return "GStreamer said:" if self.hwaccel is HwAccel.QUALCOMM else "ffmpeg said:"

    def _prepare_hardware(self) -> None:
        """On the Qualcomm backend: settle, once, whether this stream may
        use the board's decoder, and take one of its sessions. Any "no"
        moves this source to software decode for good and says why.

        In order of cost: the stream's shape (free), a session (a counter),
        then the codec (an ffprobe). Most streams stop at the first."""
        if self.hwaccel is not HwAccel.QUALCOMM or self._hw_slot:
            return
        reason = qualcomm_decode.stream_reason(
            self.width, self.height, fps=self.fps, min_pixels=qualcomm_decode.min_pixels())
        if reason is None and not self._hw_sessions.acquire():
            reason = (f"all {self._hw_sessions.limit} hardware decode sessions are in use "
                      f"(DETECT_HWACCEL_MAX_SESSIONS)")
        if reason is None:
            try:
                codec = self._probe_codec(self.rtsp_url)
            except Exception as exc:  # noqa: BLE001 — a failed probe is a "no", not a crash
                codec = None
                log.debug("frame source: codec probe failed: %s", scrub_secrets(str(exc)))
            reason = qualcomm_decode.codec_reason(codec)
            if reason is None:
                self.codec = qualcomm_decode.normalise_codec(codec) or self.codec
                with self._hw_lock:
                    self._hw_slot = True
                self._hw_fruitless = 0
                log.info("frame source for %s: decoding on the Qualcomm video hardware "
                         "(%s, %dx%d; %d of %d sessions in use)", redact_url(self.rtsp_url),
                         self.codec, self.width, self.height,
                         self._hw_sessions.held, self._hw_sessions.limit)
                return
            self._hw_sessions.release()
        log.warning("frame source for %s: software decode — %s",
                    redact_url(self.rtsp_url), reason)
        self.hwaccel = HwAccel.CPU

    def _stream_resized(self) -> bool:
        """True when the stream no longer has the size this source was
        built for, which ends the source.

        Width and height are read once, by whoever builds the source, and
        everything downstream is sized from them: the frames on the pipe,
        the motion model, and on the Qualcomm backend the choice between
        the hardware and software. A camera whose resolution is changed
        while the service runs drops its stream and comes back at the new
        size; the decoder would scale that to the old size and the old
        choices would stand until the service restarted (seen on a Ventuno
        Q, 2026-12-14: a 1114x720 stream refused by the hardware stayed on
        software after it became 1280x720). So the size is asked again
        after a drop, and a changed answer ends the stream: the worker
        exits and the next reconcile builds a new one from a fresh probe,
        the same way a dead tap URL heals.

        A probe that fails (the camera is still coming back) decides
        nothing and the question stays open for the next respawn."""
        if self._size_probe is None:
            self._size_check_due = False
            return False
        try:
            size = self._size_probe(self.rtsp_url)
        except Exception as exc:  # noqa: BLE001 — a failed probe is "not known yet"
            log.debug("frame source: size probe failed: %s", scrub_secrets(str(exc)))
            size = None
        if not size or not (size[0] and size[1]):
            return False
        self._size_check_due = False
        if (size[0], size[1]) == (self.width, self.height):
            return False
        log.warning(
            "frame source for %s: the stream is now %dx%d and this reader was "
            "built for %dx%d — ending it so the camera's worker is rebuilt "
            "for the new size",
            redact_url(self.rtsp_url), size[0], size[1], self.width, self.height,
        )
        return True

    def _release_hardware(self) -> None:
        """Give the session back. From the stream's own end, and from
        close() for a source that was prepared and never streamed; whichever
        comes first, once."""
        with self._hw_lock:
            held, self._hw_slot = self._hw_slot, False
        if held:
            self._hw_sessions.release()

    def _hardware_session_ended(self, healthy: bool, reason: str) -> bool:
        """After a session on the hardware. True when this source has just
        been moved to software: two hardware sessions in a row gave no
        healthy stream, which restarting on the hardware cannot fix."""
        if not self._hw_slot:
            return False
        if healthy:
            self._hw_fruitless = 0
            return False
        self._hw_fruitless += 1
        if self._hw_fruitless < qualcomm_decode.HW_FRUITLESS_LIMIT:
            return False
        # Is it the hardware, or is the camera away? Both look the same from
        # here: sessions with no frame. A probe tells them apart. A camera
        # that is off cannot be read by anything, and moving it to software
        # would leave it there when it comes back: full-resolution video
        # decoded in software for the rest of the run.
        try:
            readable = self._probe_codec(self.rtsp_url) is not None
        except Exception:  # noqa: BLE001
            readable = False
        if not readable:
            self._hw_fruitless = 0
            return False
        log.warning(
            "frame source for %s: %d hardware decode sessions in a row gave no healthy "
            "stream, and the stream itself can be read — moving it to software decode%s",
            redact_url(self.rtsp_url), self._hw_fruitless,
            f"; the decoder said: {reason}" if reason else "",
        )
        self._release_hardware()
        self.hwaccel = HwAccel.CPU
        return True

    def set_decode_skip(self, mode: str) -> None:
        """Adaptive decode: change the skip mode for the NEXT ffmpeg spawn and
        terminate the current process so the built-in restart loop picks the
        new mode up immediately (without the restart backoff — this is a
        deliberate flip, not a stream failure). Called from the same worker
        thread that consumes ``stream()``, between frames."""
        if self.hwaccel is HwAccel.QUALCOMM and self._hw_slot:
            # The hardware decodes every frame whatever the mode, so a flip
            # changes nothing but would end and reopen a hardware session on
            # every idle<->active change. Remember the mode (a later fall
            # back to software uses it) and leave the session running.
            self.decode_skip = mode
            return
        self.decode_skip = mode
        self._skip_backoff_once = True
        proc = self._current_proc
        if proc is not None:
            # Signal only — _terminate() waits up to 3s reaping the child, and
            # this runs on the WORKER'S FRAME LOOP. Adaptive decode is on by
            # default, so every idle<->active flip stalled that camera for
            # however long ffmpeg took to die. close() was deliberately written
            # not to block for exactly this reason; this path was missed.
            # The reader unblocks when the pipe closes and the loop's own
            # finally does the full reap.
            try:
                if proc.poll() is None:
                    proc.terminate()
            except Exception:  # pragma: no cover - defensive
                log.debug("frame source: error signalling a decode flip", exc_info=True)

    def close(self) -> None:
        """Stop the restart loop and unblock the reader NOW.

        Without this a stopping worker is unreachable: it is parked in a
        blocking ``proc.stdout.read()`` (up to the RTSP timeout) or in the
        restart backoff (up to max_backoff_seconds), and only notices the
        stop flag between frames. Terminating the process makes the read
        return at once, and waking the sleep drops the backoff — so join()
        succeeds in milliseconds instead of timing out and leaving an
        orphaned thread and ffmpeg behind.

        Safe to call from another thread, and more than once.

        Signals only — it must NOT wait for the process. ``_terminate``
        blocks up to 3s reaping the child, which would make a caller
        stopping N sources pay that serially (measured: 15s for 6 real
        cameras). SIGTERM is enough: the child exits, its stdout closes, the
        blocked read returns, and the stream loop's own ``finally`` does the
        full terminate-and-reap.
        """
        self._closing = True
        self._wake.set()
        proc = self._current_proc
        if proc is None:
            # Prepared and never streamed (or between sessions): nothing
            # else will give the hardware session back.
            self._release_hardware()
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except Exception:  # pragma: no cover - defensive
                log.debug("frame source: error signalling ffmpeg", exc_info=True)

    def _refresh_url(self) -> None:
        """Adopt the freshest known URL for this camera, if one is offered.

        Cheap and best-effort: the manager hands over the URL it already
        fetched on its last reconcile, so this costs no I/O. It is what lets
        an expired tap JWT heal on the next respawn instead of 401-ing until
        the worker dies and a reconcile tick rebuilds it.
        """
        if self._url_provider is None:
            return
        try:
            fresh = self._url_provider()
        except Exception:  # pragma: no cover - defensive
            log.debug("frame source: url provider failed", exc_info=True)
            return
        if fresh and fresh != self.rtsp_url:
            log.info(
                "frame source for %s: adopted refreshed URL",
                redact_url(self.rtsp_url),
            )
            self.rtsp_url = fresh

    def stream(self) -> Iterator[Frame]:
        """Yield frames until the source is unrecoverable.

        Restarts ffmpeg on exit (camera/stream drops are normal) and on a
        stall: a running ffmpeg that has decoded nothing for
        ``stall_seconds`` is terminated and respawned, since a blocked read
        would otherwise hold the session for as long as the process lives.
        A stalled session counts like any other for the give-up rule
        below (no frame in it = fruitless). Ends the
        stream after ``max_fruitless_restarts`` consecutive restarts that
        produced no frames at all — the signature of a dead credential (e.g.
        an expired signed tap URL), which no amount of restarting with the
        same URL can fix. The caller's worker then exits and the reconcile
        loop resurrects it with a freshly resolved URL.
        """
        restarts = 0
        fruitless = 0
        # True while respawning after a deliberate decode flip: the flag that
        # requested the flip is cleared when that session ends, so the
        # respawn has to be told on its own — otherwise its first frame is
        # unmarked and the worker counts every idle<->active flip as a feed
        # restart (the metric operators are told to alert on).
        flipped = False
        try:
            yield from self._sessions(restarts, fruitless, flipped)
        finally:
            # Whatever ended the stream (closed, gave up, the consumer went
            # away), the hardware session goes back to the budget.
            self._release_hardware()

    def _sessions(self, restarts: int, fruitless: int, flipped: bool) -> Iterator[Frame]:
        while True:
            if self._closing:
                return
            self._refresh_url()
            was_deliberate = flipped or self._skip_backoff_once
            flipped = False
            if self._size_check_due and not self._closing and self._stream_resized():
                return
            self._prepare_hardware()
            # The probe in there can take seconds; a close() that arrived
            # meanwhile found no process to end, so look again before
            # starting one that nothing would stop.
            if self._closing:
                return
            # Named now: this session may end by moving the source to
            # software, and its last words are still this decoder's.
            said = self._decoder_said
            proc = self._spawn(self.command())
            self._current_proc = proc
            stderr_tail = _StderrTail(getattr(proc, "stderr", None))
            got_frame = False
            started = time.monotonic()
            # Decode and detect are decoupled here: the drain thread keeps
            # ffmpeg's stdout moving whatever the detector is doing, and the
            # loop below takes whatever is newest when it comes back. The
            # session ends when the drain sees EOF (ffmpeg exited or was
            # terminated), never because the detector was slow.
            slot = _FrameSlot(drop=self.drop_late_frames)
            try:
                # Inside the try: a thread that cannot start (a box at its
                # thread limit — the overloaded box this exists for) must
                # still reach the finally and reap the ffmpeg it spawned.
                threading.Thread(
                    target=_drain_frames,
                    args=(proc.stdout, self.width, self.height, slot),
                    kwargs={"deliberate": was_deliberate, "proc": proc},
                    name="ffmpeg-stdout", daemon=True,
                ).start()
                wait = (self.stall_seconds
                        if self.stall_seconds and self.stall_seconds > 0 else None)
                while True:
                    frame = slot.take(timeout=wait)
                    if frame is None:
                        break
                    if frame is STALLED:
                        if proc.poll() is not None:
                            # ffmpeg has exited; the drain is about to see
                            # EOF and close the slot. Let it end the session.
                            continue
                        log.warning(
                            "frame source for %s: no decoded frame for %.0fs while "
                            "the decoder is still running — the stream flows but nothing "
                            "decodes (timestamps that stopped advancing, as after an "
                            "RTP clock wrap, or no keyframes in a keyframe-only "
                            "mode); restarting the reader%s",
                            redact_url(self.rtsp_url), wait,
                            f"; {said} {stderr_tail.text()}" if stderr_tail.text() else "",
                        )
                        break
                    got_frame = True
                    yield frame
            finally:
                self._current_proc = None
                # Release a drain blocked in put() (the consumer is gone)
                # before the reap, so the thread never outlives its session.
                slot.close()
                _terminate(proc)
            if self._closing:      # closed mid-session: do not respawn
                return
            reason = stderr_tail.text()
            # A decode-mode flip terminates ffmpeg ON PURPOSE (adaptive
            # decode). It is not a stream failure, so it must not touch the
            # give-up budget at all — otherwise a camera whose scene keeps
            # waking it would be killed as though its feed were dead.
            deliberate = self._skip_backoff_once
            if not deliberate:
                # The stream dropped: its size is asked again before the
                # next session (a decode flip is ours and changes nothing).
                self._size_check_due = True
                # A session only clears the give-up counter if it actually
                # STAYED up. Counting any single frame as healthy (the old
                # rule) let a stream that connects, emits one frame and drops
                # reset the counter forever — an unbounded restart loop that
                # never reaches give-up and so never gets a fresh URL.
                healthy = (
                    got_frame
                    and (time.monotonic() - started) >= self.min_healthy_seconds
                )
                fruitless = 0 if healthy else fruitless + 1
                if self._hardware_session_ended(healthy, reason):
                    # A fresh start on software: the hardware's failures
                    # are not the stream's.
                    fruitless = 0
                if fruitless >= self.max_fruitless_restarts:
                    log.error(
                        "frame source for %s: %d consecutive restarts with no "
                        "healthy session (dead stream or expired ticket) — giving "
                        "up so the worker is resurrected with a fresh URL%s",
                        redact_url(self.rtsp_url), fruitless,
                        f"; {said} {reason}" if reason else "",
                    )
                    return
            if self.max_restarts is not None and restarts >= self.max_restarts:
                return
            restarts += 1
            if deliberate:
                # Restart immediately, quietly — no backoff, no penalty.
                self._skip_backoff_once = False
                flipped = True
                log.info("frame source for %s: decode mode -> %s",
                         redact_url(self.rtsp_url), self.decode_skip)
                continue
            # Escalating backoff, capped. A flat delay meant a stream failing
            # instantly was re-dialled at a fixed rate forever, each cycle a
            # full ffmpeg spawn + RTSP handshake; healthy sessions reset it.
            delay = _jittered(
                min(
                    self.backoff_seconds * (2 ** max(0, fruitless - 1)),
                    self.max_backoff_seconds,
                ),
                self._rand,
            )
            log.warning(
                "frame source for %s ended; restart #%d (retry in %.1fs)%s",
                redact_url(self.rtsp_url), restarts, delay,
                f"; {said} {reason}" if reason else "",
            )
            self._sleep(delay)


class VideoFileSource:
    """Frame source backed by a video file or RTSP URL via OpenCV VideoCapture.

    For manual verification and the demo CLI: yields the same I420 ``Frame``
    objects the ffmpeg path produces, so it exercises the real pipeline. (The
    production path uses the hwaccel ffmpeg FrameSource; this is the convenient
    "run it on a clip" path.)
    """

    def __init__(self, path: str, *, max_frames: int | None = None) -> None:
        self.path = path
        self.max_frames = max_frames

    def set_decode_skip(self, mode: str) -> None:
        """No-op: OpenCV decodes every frame, so there is no skip mode.

        This used to be a copy of FrameSource's version, referencing
        ``_current_proc``/``_skip_backoff_once`` — attributes this class never
        defines — so calling it raised AttributeError. Unreachable only
        because the worker gates adaptive decode on the ffmpeg path; accepting
        and ignoring the call is the honest behaviour for a file source.
        """
        self.decode_skip = mode

    def stream(self) -> Iterator[Frame]:
        import cv2  # local import: only the demo path needs OpenCV here

        cap = cv2.VideoCapture(self.path)
        if not cap.isOpened():
            raise RuntimeError(f"could not open video source: {self.path!r}")
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        seq = 0
        try:
            while True:
                ok, bgr = cap.read()
                if not ok:
                    return
                h, w = bgr.shape[:2]
                # I420 needs even dimensions
                w -= w % 2
                h -= h % 2
                bgr = bgr[:h, :w]
                yuv = cv2.cvtColor(bgr, cv2.COLOR_BGR2YUV_I420)
                yield Frame(yuv.tobytes(), w, h, seq, seq / fps)
                seq += 1
                if self.max_frames is not None and seq >= self.max_frames:
                    return
        finally:
            cap.release()


def _parse_ffprobe(text: str) -> tuple[int, int, float]:
    """Parse ffprobe -show_entries stream=width,height,avg_frame_rate -of json."""
    import json

    stream = json.loads(text)["streams"][0]
    w, h = int(stream["width"]), int(stream["height"])
    rate = stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "0/1"
    num, _, den = rate.partition("/")
    fps = float(num) / float(den) if den and float(den) != 0 else 0.0
    return w, h, fps


def probe_codec(
    url: str,
    *,
    rtsp_transport: str = "tcp",
    timeout: float = 15.0,
    rtsp_timeout_s: float = DEFAULT_RTSP_TIMEOUT_S,
) -> str | None:
    """The first video stream's codec as ffprobe names it (``h264``,
    ``hevc``, ...), or None when it cannot be read. Only the Qualcomm
    hardware path asks: it names its decoder by codec."""
    cmd = [
        "ffprobe", "-v", "error",
        "-rtsp_transport", rtsp_transport,
        *rtsp_timeout_args(rtsp_timeout_s),
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name",
        "-of", "default=noprint_wrappers=1:nokey=1", url,
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        log.warning("ffprobe (codec) timed out after %.0fs for %s", timeout, redact_url(url))
        return None
    except Exception as e:  # noqa: BLE001
        log.warning("ffprobe (codec) error for %s: %s", redact_url(url), scrub_secrets(str(e)))
        return None
    name = (out.stdout or "").strip().splitlines()[0].strip().lower() if (out.stdout or "").strip() else ""
    if out.returncode != 0 or not name:
        log.warning("ffprobe (codec) failed for %s (rc=%s): %s", redact_url(url), out.returncode,
                    scrub_secrets((out.stderr or "").strip()) or "no output")
        return None
    return name


def probe_stream(
    url: str,
    *,
    rtsp_transport: str = "tcp",
    timeout: float = 15.0,
    rtsp_timeout_s: float = DEFAULT_RTSP_TIMEOUT_S,
) -> tuple[int, int, float] | None:
    """Return (width, height, fps) of a stream via ffprobe, or None on failure.

    Failure is logged with ffprobe's own reason: "could not probe" alone
    cannot distinguish a camera that is off from a rejected JWT from a tap
    path MediaMTX isn't publishing, and the worker retries this every
    reconcile tick until someone can tell which it is.
    """
    cmd = [
        "ffprobe", "-v", "error",
        "-rtsp_transport", rtsp_transport,
        *rtsp_timeout_args(rtsp_timeout_s),
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height,avg_frame_rate",
        "-of", "json", url,
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if out.returncode != 0 or not out.stdout.strip():
            log.warning(
                "ffprobe failed for %s (rc=%s): %s",
                redact_url(url), out.returncode,
                scrub_secrets((out.stderr or "").strip()) or "no output",
            )
            return None
        return _parse_ffprobe(out.stdout)
    except subprocess.TimeoutExpired:
        log.warning("ffprobe timed out after %.0fs for %s", timeout, redact_url(url))
        return None
    except Exception as e:
        log.warning("ffprobe error for %s: %s", redact_url(url), scrub_secrets(str(e)))
        return None
