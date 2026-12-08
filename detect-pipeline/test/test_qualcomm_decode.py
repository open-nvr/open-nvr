# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hardware decode on Qualcomm boards: the GStreamer command, when a stream
may use it, the session limit, and what core is told.

No GStreamer and no board here: the command is checked as text, and the
reader runs over fake processes. The pipeline itself was run on a Ventuno Q
(see qualcomm_decode's module docstring for what was measured).
"""
from __future__ import annotations

import io

import pytest

from detect_pipeline import qualcomm_decode as qd
from detect_pipeline.ffmpeg_presets import HwAccel, build_decode_command, frame_size_bytes, resolve_hwaccel
from detect_pipeline.frame_source import FrameSource

URL = "rtsp://mediamtx:8554/cam-3?jwt=aaa.bbb-ccc_ddd"
W, H = 1920, 1080


# ── the command ────────────────────────────────────────────────────

def test_h265_command_is_qualcomms_gstreamer_writing_i420_to_stdout():
    argv = qd.build_gst_decode_command(URL, width=1280, height=720, fps=5, codec="h265")
    assert argv[0] == "env" and "LD_LIBRARY_PATH=/opt/qcom-gst/lib" in argv
    assert "GST_PLUGIN_SYSTEM_PATH=/opt/qcom-gst/plugins" in argv and "GST_PLUGIN_PATH=" in argv
    launcher = argv.index("/opt/qcom-gst/bin/gst-launch-1.0")
    assert argv[launcher + 1] == "-q"                    # its progress lines would land in the frame pipe
    pipeline = " ".join(argv[launcher + 2:])
    assert pipeline == (
        f'rtspsrc location="{URL}" protocols=tcp latency=0 tcp-timeout=10000000 '
        "! rtph265depay ! h265parse ! v4l2h265dec ! video/x-raw,format=NV12 "
        "! videorate drop-only=true ! video/x-raw,framerate=5/1 "
        "! videoscale ! videoconvert ! video/x-raw,format=I420,width=1280,height=720 "
        "! fdsink fd=1")


def test_h264_names_its_own_elements_and_hevc_is_h265():
    h264 = " ".join(qd.build_gst_decode_command(URL, width=W, height=H, fps=5, codec="h264"))
    assert "rtph264depay ! h264parse ! v4l2h264dec" in h264 and "h265" not in h264
    hevc = " ".join(qd.build_gst_decode_command(URL, width=W, height=H, fps=5, codec="HEVC"))
    assert "rtph265depay ! h265parse ! v4l2h265dec" in hevc


def test_the_decoder_is_asked_for_nv12_by_name():
    """Left to itself the decoder offers its compressed format first."""
    argv = qd.build_gst_decode_command(URL, width=W, height=H, fps=5, codec="h264")
    assert argv[argv.index("v4l2h264dec") + 1: argv.index("v4l2h264dec") + 3] == ["!", "video/x-raw,format=NV12"]


def test_fps_zero_writes_every_decoded_frame():
    argv = qd.build_gst_decode_command(URL, width=W, height=H, fps=0, codec="h264")
    assert "videorate" not in argv and not any("framerate" in a for a in argv)


def test_timeout_and_transport():
    off = qd.build_gst_decode_command(URL, width=W, height=H, fps=5, codec="h264", rtsp_timeout_s=0)
    assert not any(a.startswith("tcp-timeout") for a in off)
    udp = qd.build_gst_decode_command(URL, width=W, height=H, fps=5, codec="h264", rtsp_transport="udp")
    assert "protocols=udp" in udp


def test_a_url_with_quotes_cannot_break_out_of_its_property():
    argv = qd.build_gst_decode_command('rtsp://h/p?x="a b" ! fakesink', width=W, height=H, fps=5, codec="h264")
    location = next(a for a in argv if a.startswith("location="))
    assert location == 'location="rtsp://h/p?x=\\"a b\\" ! fakesink"'
    assert argv.count("fdsink") == 1 and "fakesink" not in argv


def test_another_home_is_used_throughout():
    argv = qd.build_gst_decode_command(URL, width=W, height=H, fps=5, codec="h264", gst_home="/x")
    assert "/x/bin/gst-launch-1.0" in argv and "LD_LIBRARY_PATH=/x/lib" in argv
    assert not any("/opt/qcom-gst" in a for a in argv)


@pytest.mark.parametrize("w, h, codec", [
    (558, 360, "h264"),      # width not a multiple of 8: 1.0036 frames per frame on the pipe, measured
    (636, 358, "h264"),      # a multiple of 4 is not enough: the chroma rows are padded
    (1280, 721, "h264"),
    (0, 720, "h264"),
    (1280, 720, "mjpeg"),
    (1280, 720, None),
])
def test_the_command_refuses_what_would_corrupt_the_pipe(w, h, codec):
    with pytest.raises(ValueError):
        qd.build_gst_decode_command(URL, width=w, height=h, fps=5, codec=codec)


def test_refuses_a_non_rtsp_url_and_a_negative_rate():
    with pytest.raises(ValueError):
        qd.build_gst_decode_command("/tmp/a.mp4", width=W, height=H, fps=5, codec="h264")
    with pytest.raises(ValueError):
        qd.build_gst_decode_command(URL, width=W, height=H, fps=-1, codec="h264")


def test_build_decode_command_hands_qualcomm_to_gstreamer_and_leaves_the_rest():
    hw = build_decode_command(URL, width=W, height=H, fps=5, hwaccel=HwAccel.QUALCOMM, codec="h265",
                              decode_skip="nokey", decode_threads=2, fast_decode=True)
    assert "/opt/qcom-gst/bin/gst-launch-1.0" in hw and "ffmpeg" not in hw
    assert "-skip_frame" not in hw and "-threads" not in hw       # software-decoder options
    cpu = build_decode_command(URL, width=W, height=H, fps=5, hwaccel=HwAccel.CPU)
    assert cpu[0] == "ffmpeg" and "gst-launch-1.0" not in " ".join(cpu)


# ── may this container, and this stream, use it ────────────────────

def test_unavailable_without_the_bundle_or_without_a_video_device():
    no_bundle = qd.unavailable_reason(_exists=lambda p: False, _glob=lambda p: ["/dev/video32"])
    assert "-qualcomm" in no_bundle and "gst-launch-1.0" in no_bundle
    no_device = qd.unavailable_reason(_exists=lambda p: True, _glob=lambda p: [])
    assert "/dev/video32" in no_device
    assert qd.unavailable_reason(_exists=lambda p: True, _glob=lambda p: ["/dev/video32"]) is None


def test_resolve_hwaccel_degrades_qualcomm_to_cpu_with_the_reason(monkeypatch):
    monkeypatch.setattr(qd.glob, "glob", lambda p: ["/dev/video32"])
    accel, why = resolve_hwaccel("qualcomm", _exists=lambda p: False)
    assert accel is HwAccel.CPU and "gst-launch-1.0" in why
    accel, why = resolve_hwaccel("qualcomm", _exists=lambda p: True)
    assert accel is HwAccel.QUALCOMM and why is None
    accel, why = resolve_hwaccel("QUALCOMM ", _exists=lambda p: True)
    assert accel is HwAccel.QUALCOMM


@pytest.mark.parametrize("w, h, codec, word", [
    (1920, 1080, "h264", None),
    (1920, 1080, "hevc", None),
    (2560, 1440, "h265", None),
    (640, 360, "h264", "pixel floor"),          # a sub stream: little to save
    (1114, 720, "h264", "pixel floor"),
    (1284, 720, "h264", "multiple of 8"),
    (1920, 1080, "mjpeg", "codec"),
    (1920, 1080, None, "codec"),
])
def test_which_streams_stay_on_software(w, h, codec, word):
    reason = qd.unsupported_reason(w, h, codec)
    assert (reason is None) if word is None else (word in reason)


def test_the_pixel_floor_is_a_setting(monkeypatch):
    assert qd.unsupported_reason(640, 360, "h264", min_pixels=0) is None
    monkeypatch.setenv("DETECT_HWACCEL_MIN_PIXELS", "100")
    assert qd.min_pixels() == 100
    monkeypatch.setenv("DETECT_HWACCEL_MIN_PIXELS", "nonsense")
    assert qd.min_pixels() == qd.DEFAULT_MIN_PIXELS


# ── the session limit ──────────────────────────────────────────────

def test_the_budget_counts_and_refuses_past_its_limit():
    b = qd.SessionBudget(2)
    assert b.acquire() and b.acquire() and not b.acquire() and b.held == 2
    b.release()
    assert b.held == 1 and b.acquire() and not b.acquire()
    b.release(); b.release(); b.release()                # one too many is not a negative count
    assert b.held == 0
    assert not qd.SessionBudget(0).acquire()


def test_the_default_limit_is_eight():
    """Twelve at once ran cleanly on the board; sixteen reset it."""
    assert qd.DEFAULT_MAX_SESSIONS == 8 and qd.SessionBudget().limit == 8


# ── what core is told ──────────────────────────────────────────────

def test_core_is_told_cpu_so_cameras_keep_their_sub_stream():
    """Core gives every camera's MAIN stream to a reader that reports
    hardware decode. With eight sessions, the ninth camera on would decode
    full-resolution video in software."""
    assert qd.reported_to_core("qualcomm") == "cpu"
    assert qd.reported_to_core("vaapi") == "vaapi" and qd.reported_to_core("cpu") == "cpu"


def test_the_service_reports_cpu_to_core_when_it_runs_on_qualcomm(monkeypatch):
    """Through the service's own start-up: the backend resolves to
    qualcomm, and the discovery requests still say cpu."""
    from detect_pipeline import run as run_mod
    from detect_pipeline.run import build_manager, config_from_env

    class _Sink:
        def publish(self, *a): return True

    monkeypatch.setattr(run_mod, "resolve_hwaccel", lambda requested, device=None: (HwAccel.QUALCOMM, None))
    mgr = build_manager(config_from_env({"DETECT_HWACCEL": "qualcomm"}), _Sink())
    assert mgr.provider.hwaccel == "cpu"
    monkeypatch.setattr(run_mod, "resolve_hwaccel", lambda requested, device=None: (HwAccel.VAAPI, None))
    assert build_manager(config_from_env({"DETECT_HWACCEL": "vaapi"}), _Sink()).provider.hwaccel == "vaapi"


def test_without_the_bundle_the_service_runs_on_cpu_and_says_so(caplog):
    """DETECT_HWACCEL=qualcomm on an image with no bundle (any image but
    -qualcomm): every camera decodes in software, nothing crash-loops."""
    from detect_pipeline.run import build_manager, config_from_env

    class _Sink:
        def publish(self, *a): return True

    with caplog.at_level("WARNING"):
        mgr = build_manager(config_from_env({"DETECT_HWACCEL": "qualcomm"}), _Sink())
    assert mgr.provider.hwaccel == "cpu"
    assert any("gst-launch-1.0" in r.message or "gst-launch-1.0" in str(r.args) for r in caplog.records)


# ── the reader ─────────────────────────────────────────────────────

class _Proc:
    def __init__(self, payload: bytes = b"") -> None:
        self.stdout, self.stderr = io.BytesIO(payload), None
        self.terminated = 0
        self._done = False

    def poll(self):
        return 0 if self._done else None

    def terminate(self):
        self.terminated += 1
        self._done = True

    def wait(self, timeout=None):
        self._done = True
        return 0


def _source(budget, *, width=W, height=H, codec="hevc", frames=2, max_restarts=0, **kw):
    spawned: list[list[str]] = []
    probes: list[str] = []
    size = frame_size_bytes(width, height)

    def spawn(argv):
        spawned.append(argv)
        return _Proc(b"\x01" * size * frames)

    def probe(url):
        probes.append(url)
        if isinstance(codec, Exception):
            raise codec
        return codec

    fs = FrameSource(URL, width=width, height=height, fps=5, hwaccel=HwAccel.QUALCOMM, spawn=spawn,
                     max_restarts=max_restarts, hw_sessions=budget, _probe_codec=probe,
                     _sleep=lambda s: None, min_healthy_seconds=0.0, **kw)
    return fs, spawned, probes


def _is_hw(argv) -> bool:
    return "/opt/qcom-gst/bin/gst-launch-1.0" in argv


def test_a_large_h265_stream_decodes_on_the_hardware_and_gives_its_session_back():
    budget = qd.SessionBudget(2)
    fs, spawned, probes = _source(budget)
    frames = list(fs.stream())
    assert len(frames) == 2 and len(spawned) == 1 and _is_hw(spawned[0])
    assert "v4l2h265dec" in spawned[0] and probes == [URL]
    assert budget.held == 0                               # released when the stream ended


def test_the_session_is_held_while_the_stream_runs_and_across_restarts():
    budget = qd.SessionBudget(1)
    fs, spawned, probes = _source(budget, max_restarts=2)
    it = fs.stream()
    next(it)
    assert budget.held == 1
    rest = list(it)
    assert len(spawned) == 3 and all(_is_hw(a) for a in spawned)   # every respawn on the hardware
    assert probes == [URL]                                         # the codec is read once
    assert len(rest) == 5 and budget.held == 0


def test_past_the_limit_the_next_source_decodes_in_software(caplog):
    budget = qd.SessionBudget(1)
    first, spawned_1, _ = _source(budget)
    it = first.stream()
    next(it)                                               # the first source holds the only session
    second, spawned_2, _ = _source(budget)
    with caplog.at_level("WARNING", logger="detect_pipeline.frame_source"):
        list(second.stream())
    assert spawned_2[0][0] == "ffmpeg" and second.hwaccel is HwAccel.CPU
    assert any("hardware decode sessions are in use" in r.message for r in caplog.records)
    assert budget.held == 1
    list(it)
    assert budget.held == 0
    third, spawned_3, _ = _source(budget)                  # the session is free again
    list(third.stream())
    assert _is_hw(spawned_3[0])


@pytest.mark.parametrize("kw, word", [
    ({"width": 640, "height": 360}, "pixel floor"),
    ({"width": 1284, "height": 720}, "multiple of 8"),
    ({"codec": "mjpeg"}, "codec"),
    ({"codec": None}, "codec"),
    ({"codec": RuntimeError("ffprobe blew up")}, "codec"),
])
def test_a_stream_the_hardware_cannot_take_decodes_in_software_and_takes_no_session(kw, word, caplog):
    budget = qd.SessionBudget(2)
    fs, spawned, _ = _source(budget, **kw)
    with caplog.at_level("WARNING", logger="detect_pipeline.frame_source"):
        list(fs.stream())
    assert spawned[0][0] == "ffmpeg" and fs.hwaccel is HwAccel.CPU and budget.held == 0
    assert any(word in r.message for r in caplog.records)


def test_closing_the_consumer_early_still_gives_the_session_back():
    budget = qd.SessionBudget(1)
    fs, _, _ = _source(budget, frames=5)
    it = fs.stream()
    next(it)
    assert budget.held == 1
    it.close()                                             # the worker stops reading
    assert budget.held == 0


def test_an_idle_or_active_flip_does_not_end_a_hardware_session():
    """Adaptive decode flips the software decoder's skip mode by ending the
    process. On the hardware that would open and close a session on every
    change of scene, for nothing: it decodes every frame either way."""
    budget = qd.SessionBudget(1)
    fs, spawned, _ = _source(budget, frames=3)
    it = fs.stream()
    next(it)
    proc = fs._current_proc
    fs.set_decode_skip("nokey")
    assert proc.terminated == 0 and fs.decode_skip == "nokey" and fs._skip_backoff_once is False
    list(it)
    assert len(spawned) == 1


def test_a_software_source_still_flips_as_before():
    spawned = []

    def spawn(argv):
        spawned.append(argv)
        return _Proc(b"\x01" * frame_size_bytes(8, 6) * 2)

    fs = FrameSource(URL, width=8, height=6, fps=5, spawn=spawn, max_restarts=0, _sleep=lambda s: None)
    it = fs.stream()
    next(it)
    proc = fs._current_proc
    fs.set_decode_skip("nokey")
    assert proc.terminated == 1 and fs._skip_backoff_once is True
    list(it)


def test_other_backends_never_probe_the_codec_or_touch_the_budget():
    budget = qd.SessionBudget(1)
    probes = []
    fs = FrameSource(URL, width=W, height=H, fps=5, hwaccel=HwAccel.VAAPI, max_restarts=0,
                     spawn=lambda argv: _Proc(b""), hw_sessions=budget,
                     _probe_codec=lambda u: probes.append(u), _sleep=lambda s: None)
    list(fs.stream())
    assert probes == [] and budget.held == 0


# ── review fixes, each one reproduced before it was fixed ──────────

def test_keyframes_only_evidence_stays_on_software(caplog):
    """The evidence stream in its default mode asks for keyframes only
    (fps=0, no rate limit). The hardware has no such mode: it would write
    every full-size frame to the pipe, 15 to 25 a second, and take one of
    the sessions to do it."""
    budget = qd.SessionBudget(2)
    fs, spawned, probes = _source(budget, decode_skip="nokey")
    fs.fps = 0
    with caplog.at_level("WARNING", logger="detect_pipeline.frame_source"):
        list(fs.stream())
    assert spawned[0][0] == "ffmpeg" and "-skip_frame" in spawned[0] and fs.hwaccel is HwAccel.CPU
    assert probes == [] and budget.held == 0
    assert any("keyframes only" in r.message for r in caplog.records)
    assert "keyframes only" in qd.stream_reason(1920, 1080, fps=0)
    assert qd.stream_reason(1920, 1080, fps=5) is None           # evidence at a fixed rate may use it


def test_the_cheap_checks_come_first_so_most_streams_never_probe():
    """A sub stream is refused on its size; a probe of it would add an
    ffprobe to every camera's start for nothing."""
    budget = qd.SessionBudget(1)
    small, _, probes_small = _source(budget, width=640, height=360)
    list(small.stream())
    assert probes_small == []
    holder, _, _ = _source(budget)
    it = holder.stream()
    next(it)                                                      # the only session is taken
    late, _, probes_late = _source(budget)
    list(late.stream())
    assert probes_late == [] and late.hwaccel is HwAccel.CPU      # no session, so no probe either
    list(it)


def test_a_refused_codec_gives_the_session_back():
    budget = qd.SessionBudget(1)
    fs, _, probes = _source(budget, codec="mjpeg")
    list(fs.stream())
    assert probes == [URL] and budget.held == 0 and fs.hwaccel is HwAccel.CPU
    nxt, spawned, _ = _source(budget)                             # so the next stream can have it
    list(nxt.stream())
    assert _is_hw(spawned[0])


def _failing_hw_source(budget, *, hw_frames=0, max_restarts=6, max_fruitless=5):
    """Hardware sessions give ``hw_frames`` frames; software ones give two."""
    spawned: list[list[str]] = []
    size = frame_size_bytes(W, H)

    def spawn(argv):
        spawned.append(argv)
        return _Proc(b"\x01" * size * (hw_frames if _is_hw(argv) else 2))

    fs = FrameSource(URL, width=W, height=H, fps=5, hwaccel=HwAccel.QUALCOMM, spawn=spawn,
                     max_restarts=max_restarts, max_fruitless_restarts=max_fruitless,
                     hw_sessions=budget, _probe_codec=lambda u: "h264",
                     _sleep=lambda s: None, min_healthy_seconds=0.0)
    return fs, spawned


def test_a_stream_the_hardware_cannot_decode_moves_to_software(caplog):
    """10-bit or interlaced video, an rtsps:// address, a decoder that is
    not there: every hardware session ends with nothing. Before, the source
    gave up, its worker was rebuilt, and it tried the hardware again, for
    ever. The camera stayed dark where software would have worked."""
    budget = qd.SessionBudget(1)
    fs, spawned = _failing_hw_source(budget, max_restarts=3)
    with caplog.at_level("WARNING", logger="detect_pipeline.frame_source"):
        frames = list(fs.stream())
    kinds = ["hw" if _is_hw(a) else "sw" for a in spawned]
    assert kinds == ["hw", "hw", "sw", "sw"]                      # two tries, then software
    assert len(frames) == 4 and fs.hwaccel is HwAccel.CPU
    assert budget.held == 0                                       # the session went back at once
    assert any("moving it to software decode" in r.message and "can be read" in r.message
               for r in caplog.records)


def test_a_camera_that_is_switched_off_is_not_blamed_on_the_hardware(caplog):
    """Sessions with no frame look the same whether the hardware cannot
    decode the stream or the camera is away. Moved to software, a camera
    that reboots came back on software for the rest of the run:
    full-resolution video decoded on the CPU. A probe tells the two apart."""
    budget = qd.SessionBudget(1)
    spawned, probes = [], []

    def spawn(argv):
        spawned.append(argv)
        return _Proc(b"")                                         # nothing decodes: the camera is off

    def probe(url):
        probes.append(url)
        return "h264" if len(probes) == 1 else None               # readable at start, then gone

    fs = FrameSource(URL, width=W, height=H, fps=5, hwaccel=HwAccel.QUALCOMM, spawn=spawn,
                     max_fruitless_restarts=5, hw_sessions=budget, _probe_codec=probe,
                     _sleep=lambda s: None, min_healthy_seconds=0.0)
    with caplog.at_level("WARNING", logger="detect_pipeline.frame_source"):
        assert list(fs.stream()) == []
    assert all(_is_hw(a) for a in spawned) and len(spawned) == 5  # the ordinary give-up, on the hardware
    assert fs.hwaccel is HwAccel.QUALCOMM
    assert not any("software decode" in r.message for r in caplog.records)
    assert budget.held == 0


def test_a_probe_that_raises_counts_as_a_camera_that_is_away():
    budget = qd.SessionBudget(1)
    spawned, calls = [], []

    def probe(url):
        calls.append(url)
        if len(calls) > 1:
            raise OSError("ffprobe is gone")
        return "h264"

    fs = FrameSource(URL, width=W, height=H, fps=5, hwaccel=HwAccel.QUALCOMM,
                     spawn=lambda argv: (spawned.append(argv), _Proc(b""))[1],
                     max_fruitless_restarts=4, hw_sessions=budget, _probe_codec=probe,
                     _sleep=lambda s: None, min_healthy_seconds=0.0)
    assert list(fs.stream()) == []
    assert all(_is_hw(a) for a in spawned) and fs.hwaccel is HwAccel.QUALCOMM


def test_a_stop_that_arrives_during_the_codec_probe_starts_no_decoder():
    """close() ends the running process. During the probe there is none
    yet, so the source has to look again before it starts one."""
    budget = qd.SessionBudget(1)
    spawned = []
    holder = {}

    def probe(url):
        holder["fs"].close()                                      # the worker is told to stop, mid-probe
        return "h264"

    fs = FrameSource(URL, width=W, height=H, fps=5, hwaccel=HwAccel.QUALCOMM,
                     spawn=lambda argv: (spawned.append(argv), _Proc(b"\x01" * frame_size_bytes(W, H)))[1],
                     hw_sessions=budget, _probe_codec=probe, _sleep=lambda s: None)
    holder["fs"] = fs
    assert list(fs.stream()) == []
    assert spawned == [] and budget.held == 0


def test_the_hardware_s_failures_do_not_use_up_the_stream_s_own_give_up_budget():
    """With a give-up limit of 3, two hardware failures used to leave
    software one try. The counter starts again on software."""
    budget = qd.SessionBudget(1)
    spawned = []

    def spawn(argv):
        spawned.append(argv)
        return _Proc(b"")                                         # nothing decodes anywhere: a dead camera

    fs = FrameSource(URL, width=W, height=H, fps=5, hwaccel=HwAccel.QUALCOMM, spawn=spawn,
                     max_fruitless_restarts=3, hw_sessions=budget, _probe_codec=lambda u: "h264",
                     _sleep=lambda s: None, min_healthy_seconds=0.0)
    assert list(fs.stream()) == []
    kinds = ["hw" if _is_hw(a) else "sw" for a in spawned]
    assert kinds == ["hw", "hw", "sw", "sw", "sw"]                # software gets its full three


def test_one_bad_hardware_session_is_not_a_reason_to_leave_it():
    """A camera that drops once and comes back stays on the hardware."""
    budget = qd.SessionBudget(1)
    spawned = []
    size = frame_size_bytes(W, H)
    plan = iter([0, 2, 0, 2])                                     # bad, good, bad, good

    def spawn(argv):
        spawned.append(argv)
        return _Proc(b"\x01" * size * next(plan))

    fs = FrameSource(URL, width=W, height=H, fps=5, hwaccel=HwAccel.QUALCOMM, spawn=spawn,
                     max_restarts=3, hw_sessions=budget, _probe_codec=lambda u: "h264",
                     _sleep=lambda s: None, min_healthy_seconds=0.0)
    list(fs.stream())
    assert all(_is_hw(a) for a in spawned) and len(spawned) == 4


def test_prepare_settles_the_backend_before_the_first_frame_and_close_gives_it_back():
    budget = qd.SessionBudget(1)
    fs, spawned, probes = _source(budget)
    fs.prepare()
    assert fs.hwaccel is HwAccel.QUALCOMM and budget.held == 1 and spawned == []
    fs.prepare()                                                  # again: nothing new
    assert probes == [URL] and budget.held == 1
    fs.close()                                                    # prepared, never streamed
    assert budget.held == 0
    fs.close()
    assert budget.held == 0

    declined, _, _ = _source(budget, width=640, height=360)
    declined.prepare()
    assert declined.hwaccel is HwAccel.CPU and budget.held == 0


def test_the_worker_records_the_backend_the_stream_really_got(monkeypatch):
    """The decode metric and the log said "qualcomm" for every camera,
    though only some streams are on the hardware."""
    import threading

    from detect_pipeline import service as svc
    from detect_pipeline.service import CameraSpec, CameraWorker

    recorded = {}
    done = threading.Event()

    def record(camera_id, **kw):
        recorded.update(kw)
        done.set()

    monkeypatch.setattr(svc, "record_decode_config", record)
    monkeypatch.setattr(svc, "resolve_hwaccel", lambda requested, device=None: (HwAccel.QUALCOMM, None))

    class _Source:
        width, height = 320, 240
        prepared = False

        def __init__(self, got):
            self.hwaccel = HwAccel.QUALCOMM                       # asked for
            self._got = got

        def prepare(self):
            self.prepared = True
            self.hwaccel = self._got                              # what it got

        def stream(self):
            return iter(())

        def close(self):
            pass

    class _Sink:
        def publish(self, *a): return True

    for got in (HwAccel.CPU, HwAccel.QUALCOMM):
        recorded.clear(); done.clear()
        src = _Source(got)
        worker = CameraWorker(CameraSpec(camera_id="cam9", name="c", substream_url="rtsp://x/y"),
                              _Sink(), frame_source=src, hwaccel="qualcomm")
        worker.start()
        assert done.wait(5.0), "the decode config was never recorded"
        worker.stop(timeout=5.0)
        assert src.prepared and recorded["hwaccel"] == got.value


def test_the_worker_does_not_announce_hardware_decode_for_every_camera(monkeypatch, caplog):
    from detect_pipeline import service as svc
    from detect_pipeline.service import CameraSpec, CameraWorker

    monkeypatch.setattr(svc, "resolve_hwaccel", lambda requested, device=None: (HwAccel.QUALCOMM, None))

    class _Sink:
        def publish(self, *a): return True

    worker = CameraWorker(CameraSpec(camera_id="cam9", name="c", substream_url="rtsp://x/y"),
                          _Sink(), hwaccel="qualcomm")
    with caplog.at_level("INFO", logger="detect_pipeline.service"):
        assert worker._effective_hwaccel() is HwAccel.QUALCOMM
    assert not any("hardware decode via" in r.getMessage() for r in caplog.records)


# ── the codec probe ────────────────────────────────────────────────

@pytest.mark.parametrize("stdout, rc, expected", [
    ("hevc\n", 0, "hevc"),
    ("h264\n", 0, "h264"),
    ("H264\n\n", 0, "h264"),
    ("mjpeg\n", 0, "mjpeg"),
    ("", 0, None),
    ("h264\n", 1, None),
])
def test_probe_codec_reads_ffprobes_answer(monkeypatch, stdout, rc, expected):
    from types import SimpleNamespace

    from detect_pipeline import frame_source as fsm

    seen = {}

    def run(cmd, **kw):
        seen["cmd"] = cmd
        return SimpleNamespace(returncode=rc, stdout=stdout, stderr="boom")

    monkeypatch.setattr(fsm.subprocess, "run", run)
    assert fsm.probe_codec(URL) == expected
    assert seen["cmd"][0] == "ffprobe" and "stream=codec_name" in seen["cmd"] and seen["cmd"][-1] == URL


def test_probe_codec_survives_a_timeout_and_keeps_the_token_out_of_the_log(monkeypatch, caplog):
    from detect_pipeline import frame_source as fsm

    def run(cmd, **kw):
        raise fsm.subprocess.TimeoutExpired(cmd, 15)

    monkeypatch.setattr(fsm.subprocess, "run", run)
    with caplog.at_level("WARNING", logger="detect_pipeline.frame_source"):
        assert fsm.probe_codec(URL) is None
    assert caplog.records and not any("aaa.bbb-ccc_ddd" in r.getMessage() for r in caplog.records)


def test_restart_logs_name_the_decoder_that_spoke(caplog):
    """The restart log quotes the decoder's last words. On the hardware path
    that decoder is GStreamer; the log said "ffmpeg said:" over its output,
    which sends whoever reads it to the wrong tool."""
    budget = qd.SessionBudget(1)

    def spawn(argv):
        proc = _Proc(b"\x01" * frame_size_bytes(W, H) * (0 if _is_hw(argv) else 2))
        words = b"ERROR: from element rtspsrc0\n" if _is_hw(argv) else b"Connection refused\n"
        proc.stderr = io.BytesIO(words)
        return proc

    fs = FrameSource(URL, width=W, height=H, fps=5, hwaccel=HwAccel.QUALCOMM, spawn=spawn,
                     max_restarts=3, hw_sessions=budget, _probe_codec=lambda u: "h264",
                     _sleep=lambda s: None, min_healthy_seconds=0.0)
    with caplog.at_level("WARNING", logger="detect_pipeline.frame_source"):
        list(fs.stream())
    quoted = [r.getMessage() for r in caplog.records if "restart #" in r.getMessage()]
    hw = [m for m in quoted if "rtspsrc0" in m]
    sw = [m for m in quoted if "Connection refused" in m]
    assert hw and all("GStreamer said:" in m and "ffmpeg said:" not in m for m in hw)
    assert sw and all("ffmpeg said:" in m for m in sw)


def test_the_pixel_floor_reason_names_both_settings():
    reason = qd.stream_reason(640, 360, fps=5)
    assert "DETECT_HWACCEL_MIN_PIXELS" in reason and "DETECT_HWACCEL_MAX_SESSIONS" in reason
    assert "few hardware sessions" not in reason       # eight by default is not few
