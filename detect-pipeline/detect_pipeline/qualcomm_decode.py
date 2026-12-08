# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hardware video decode on Qualcomm boards (``DETECT_HWACCEL=qualcomm``).

FFmpeg cannot use the board's decoder: its driver (``msm_vidc``, shown as
``/dev/video32``) is not a standard V4L2 memory-to-memory device. Qualcomm's
own GStreamer build can, and only that build: stock GStreamer finds the
decoder and then stops with "Video device uses an unsupported pixel format"
(measured on an Arduino Ventuno Q, QCS8275, 2026-12-07). So on this one
backend the frame source spawns ``gst-launch-1.0`` in place of ``ffmpeg``.
The contract with the reader is unchanged: raw I420 frames on stdout,
``width * height * 3 // 2`` bytes each.

The ``-qualcomm`` image carries the needed part of Qualcomm's build under
``/opt/qcom-gst`` (see the Dockerfile); the compose overlay passes the
decoder's device nodes in.

What was measured, one camera, share of one Cortex-A55 core for the detect
feed (5 fps, 640x360):

    H.265 1080p15   hardware  8 %   software 68 %   software keyframes only 19 %
    H.264 1080p25   hardware 12 %   software 82 %   software keyframes only 16 %
    H.265 1440p20   hardware 11 %   software 117 %  software keyframes only 22 %
    H.264 360p15    hardware  3 %   software 13 %   software keyframes only  4 %

Limits, all of them enforced here:

* **A limited number of sessions.** A test stepped through 4, 8 and 12 live
  hardware decodes at once (1080p15 H.265, each producing the detect feed,
  about 10 % of a core per stream, no errors) and the board reset itself as
  the 16-stream step started. The cause is not known: the count, or the
  fourth burst of opening and closing sessions. At most
  ``DETECT_HWACCEL_MAX_SESSIONS`` (default 8) decodes use the hardware at a
  time and every other source decodes in software.
* **Large streams only.** A sub stream saves a tenth of a core; a main
  stream saves most of one. Sources under ``DETECT_HWACCEL_MIN_PIXELS``
  (default 1280x720) stay on software so the sessions go where they pay.
* **H.264 and H.265.** Anything else decodes in software.
* **Not the keyframes-only evidence stream.** The hardware has no
  keyframes-only mode: it would write every full-size frame to the pipe.
  Evidence at a fixed rate may use it.
* **Software after two failed tries, if the camera is there.** A stream
  the hardware cannot decode would otherwise fail for ever; after two
  hardware sessions with no healthy stream the source moves to software
  and says so. Only when the stream itself can still be read: a camera
  that is switched off fails the same way, and it must come back on the
  hardware, not on software for the rest of the run.
* **Feed width a multiple of 8, height even.** GStreamer pads each plane's
  rows to 4 bytes, so any other size puts padding on the pipe and the
  reader's fixed-size frames drift (measured: 558 wide gives 1.0036 frames
  per frame).
"""
from __future__ import annotations

import glob
import os
import threading

DEFAULT_HOME = "/opt/qcom-gst"
DEFAULT_MAX_SESSIONS = 8
DEFAULT_MIN_PIXELS = 1280 * 720

#: Stream codec (as ffprobe names it) -> (RTP depayloader, parser, decoder).
_ELEMENTS = {
    "h264": ("rtph264depay", "h264parse", "v4l2h264dec"),
    "h265": ("rtph265depay", "h265parse", "v4l2h265dec"),
}
_CODEC_ALIASES = {"hevc": "h265", "avc": "h264", "avc1": "h264", "hev1": "h265", "hvc1": "h265"}


def home(env=None) -> str:
    return ((env if env is not None else os.environ).get("DETECT_QCOM_GST_HOME") or DEFAULT_HOME).rstrip("/")


def normalise_codec(codec: str | None) -> str | None:
    """``hevc`` -> ``h265``; None for a codec this path cannot decode."""
    name = (codec or "").strip().lower()
    name = _CODEC_ALIASES.get(name, name)
    return name if name in _ELEMENTS else None


def unavailable_reason(*, gst_home: str | None = None, _exists=None, _glob=None) -> str | None:
    """Why this container cannot use the board's decoder at all, or None."""
    exists = _exists or os.path.exists
    nodes = _glob or glob.glob
    base = gst_home or home()
    launcher = f"{base}/bin/gst-launch-1.0"
    if not exists(launcher):
        return (f"{launcher} is not in this image: Qualcomm's GStreamer build ships "
                f"only in the -qualcomm detect-pipeline image")
    if not nodes("/dev/video[0-9]*"):
        return ("this container sees no /dev/video* node: pass the decoder in with "
                "docker-compose.accel-qualcomm-decode.yml (on a Ventuno Q, /dev/video32 "
                "and /dev/video33)")
    return None


def stream_reason(width: int, height: int, *, fps: int = 1,
                  min_pixels: int = DEFAULT_MIN_PIXELS) -> str | None:
    """Why a stream of this shape stays on software decode, or None. Asked
    first: it costs nothing, and most streams (every sub stream) stop here
    without a probe or a session."""
    if fps <= 0:
        return ("it is read keyframes only (no rate limit): the hardware decodes every "
                "frame and would put all of them on the pipe at full size")
    if width * height < min_pixels:
        return (f"{width}x{height} is under the {min_pixels} pixel floor "
                f"(DETECT_HWACCEL_MIN_PIXELS): a small stream saves little, and the "
                f"hardware sessions (DETECT_HWACCEL_MAX_SESSIONS) are kept for the "
                f"large ones")
    if width % 8 or height % 2:
        return (f"{width}x{height}: the hardware path needs a width that is a multiple "
                f"of 8 and an even height (GStreamer pads other sizes on the pipe)")
    return None


def codec_reason(codec: str | None) -> str | None:
    """Why a stream of this codec stays on software decode, or None."""
    if normalise_codec(codec) is None:
        return (f"the stream's codec is {codec or 'unknown'}; the hardware path decodes "
                f"H.264 and H.265")
    return None


def unsupported_reason(width: int, height: int, codec: str | None, *, fps: int = 1,
                       min_pixels: int = DEFAULT_MIN_PIXELS) -> str | None:
    """Both of the above: why this one stream stays on software, or None."""
    return (stream_reason(width, height, fps=fps, min_pixels=min_pixels)
            or codec_reason(codec))


#: Hardware sessions in a row that give no healthy stream before a source
#: moves to software for good. One could be the camera being away; two say
#: the hardware cannot take this stream (10-bit or interlaced video, an
#: rtsps:// address the bundle has no TLS for, a decoder that is not there).
HW_FRUITLESS_LIMIT = 2


def _quote(value: str) -> str:
    """One gst-launch property value. gst-launch joins its arguments and
    parses the result, so a value is quoted and its quotes escaped."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_gst_decode_command(
    rtsp_url: str,
    *,
    width: int,
    height: int,
    fps: int,
    codec: str,
    rtsp_transport: str = "tcp",
    rtsp_timeout_s: float = 10.0,
    gst_home: str | None = None,
) -> list[str]:
    """The argv that pulls ``rtsp_url``, decodes it on the board's video
    hardware and writes raw I420 ``width``x``height`` frames to stdout.

    ``fps=0`` leaves the rate limit out: every decoded frame is written.
    Raises ValueError for a stream :func:`unsupported_reason` would refuse
    on codec or size (the pixel floor is the caller's policy, not checked
    here)."""
    name = normalise_codec(codec)
    if name is None:
        raise ValueError(f"the Qualcomm hardware path decodes H.264 and H.265, got {codec!r}")
    if width <= 0 or height <= 0 or width % 8 or height % 2:
        raise ValueError(f"the Qualcomm hardware path needs a width that is a multiple of 8 "
                         f"and an even height, got {width}x{height}")
    if fps < 0:
        raise ValueError(f"fps must be positive or 0 (no rate limit), got {fps}")
    if not rtsp_url.startswith(("rtsp://", "rtsps://")):
        raise ValueError(f"expected an rtsp(s):// URL, got {rtsp_url!r}")
    base = gst_home or home()
    depay, parse, decoder = _ELEMENTS[name]
    source = ["rtspsrc", f"location={_quote(rtsp_url)}",
              f"protocols={'udp' if rtsp_transport == 'udp' else 'tcp'}", "latency=0"]
    if rtsp_timeout_s > 0:
        source.append(f"tcp-timeout={int(rtsp_timeout_s * 1_000_000)}")
    rate = (["!", "videorate", "drop-only=true", "!", f"video/x-raw,framerate={fps}/1"]
            if fps > 0 else [])
    return [
        # The bundle is Qualcomm's build of GStreamer, private to this
        # process: nothing else in the image may load its libraries.
        "env",
        f"LD_LIBRARY_PATH={base}/lib",
        f"GST_PLUGIN_SYSTEM_PATH={base}/plugins",
        "GST_PLUGIN_PATH=",
        f"GST_PLUGIN_SCANNER={base}/libexec/gst-plugin-scanner",
        "GST_REGISTRY=/tmp/opennvr-qcom-gst-registry.bin",
        f"{base}/bin/gst-launch-1.0",
        # -q: gst-launch prints its progress on stdout, which is the frame pipe.
        "-q",
        *source,
        "!", depay, "!", parse, "!", decoder,
        # Named, or the decoder offers its compressed format first
        # (NV12_Q08C), which nothing downstream can read.
        "!", "video/x-raw,format=NV12",
        *rate,
        "!", "videoscale", "!", "videoconvert",
        "!", f"video/x-raw,format=I420,width={width},height={height}",
        "!", "fdsink", "fd=1",
    ]


class SessionBudget:
    """How many decodes may be on the hardware at once, in this process.

    Workers are threads of one process, so a counter is enough. A source
    holds its session from its first spawn until it is closed."""

    def __init__(self, limit: int = DEFAULT_MAX_SESSIONS) -> None:
        self.limit = max(0, int(limit))
        self._held = 0
        self._lock = threading.Lock()

    def acquire(self) -> bool:
        with self._lock:
            if self._held >= self.limit:
                return False
            self._held += 1
            return True

    def release(self) -> None:
        with self._lock:
            if self._held > 0:
                self._held -= 1

    @property
    def held(self) -> int:
        with self._lock:
            return self._held


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


#: The process's budget. Read from the environment once, at import.
sessions = SessionBudget(_env_int("DETECT_HWACCEL_MAX_SESSIONS", DEFAULT_MAX_SESSIONS))


def min_pixels() -> int:
    return max(0, _env_int("DETECT_HWACCEL_MIN_PIXELS", DEFAULT_MIN_PIXELS))


def reported_to_core(accel_value: str) -> str:
    """What the service tells core its decode backend is.

    Core hands every camera's MAIN stream to a reader that reports hardware
    decode. Here the sessions are limited, so past the limit a camera would
    decode full-resolution video in software. Reporting ``cpu`` keeps each
    camera on its sub stream where it has one; the hardware then serves the
    main-stream decodes that remain (a camera with no sub stream, and the
    evidence stream)."""
    return "cpu" if accel_value == "qualcomm" else accel_value
