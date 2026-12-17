# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sustained overload: a notice on a fixed profile, a step down on auto."""
import json
import os

from detect_pipeline.overload import OverloadMonitor, OverloadWatch, advise, sentence
from detect_pipeline.profiles import (
    CATALOGUE,
    STEPPED_KEY,
    DetectorStatus,
    faster_entry,
    profile_running,
    resolve,
)

REPO_MODELS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")
M, S = "yolox-m-qcs8275-w8a8", "yolox-s-qcs8275-w8a8"
everything = lambda _p: True       # noqa: E731
fine = lambda _p: None             # noqa: E731  (no checksum problem)


def qc(tmp_path, **more):
    return dict({"OPENNVR_ACCEL_FLAVOUR": "qualcomm", "DETECT_MODELS_DIR": REPO_MODELS,
                 "DETECT_WEIGHTS_DIR": str(tmp_path / "none")}, **more)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def run(mon, clock, minutes, dropped, seen, detect_s=6.0, busy_s=10.0, cameras=4):
    for _ in range(minutes):
        for c in range(cameras):
            mon.report(f"cam{c}", dropped, seen, detect_s, busy_s)
        clock.t += 60.0


def test_a_box_that_keeps_up_is_never_called_overloaded():
    clock = Clock()
    mon = OverloadMonitor(clock=clock)
    run(mon, clock, 30, dropped=5, seen=235)
    s = mon.state()
    assert s["overloaded"] is False and s["minutes_over"] == 0 and s["missed_pct"] == 2


def test_overload_needs_most_of_ten_whole_minutes():
    clock = Clock()
    mon = OverloadMonitor(clock=clock)
    run(mon, clock, 7, dropped=120, seen=120)
    assert mon.state()["overloaded"] is False         # seven minutes is not sustained
    run(mon, clock, 4, dropped=120, seen=120)
    s = mon.state()
    assert s["overloaded"] is True and s["since"] and s["missed_pct"] == 50
    assert s["detector_share_pct"] == 60 and s["window_minutes"] == 10


def test_a_burst_inside_a_calm_spell_is_not_overload():
    clock = Clock()
    mon = OverloadMonitor(clock=clock)
    run(mon, clock, 8, dropped=0, seen=240)
    run(mon, clock, 5, dropped=200, seen=40)
    assert mon.state()["overloaded"] is False


def test_one_camera_that_cannot_keep_up_among_many_is_not_the_box():
    clock = Clock()
    mon = OverloadMonitor(clock=clock)
    for _ in range(15):
        mon.report("slow", 180, 60, 6.0, 10.0)
        for c in range(11):
            mon.report(f"ok{c}", 0, 240, 1.0, 10.0)
        clock.t += 60.0
    assert mon.state()["overloaded"] is False


def test_overload_is_called_off_only_when_it_is_clearly_over():
    clock = Clock()
    mon = OverloadMonitor(clock=clock)
    run(mon, clock, 12, dropped=120, seen=120)
    assert mon.state()["overloaded"] is True
    run(mon, clock, 5, dropped=0, seen=240)
    assert mon.state()["overloaded"] is True          # five of ten still over
    run(mon, clock, 4, dropped=0, seen=240)
    s = mon.state()
    assert s["overloaded"] is False and s["since"] is None


def test_idle_minutes_with_a_handful_of_frames_say_nothing():
    clock = Clock()
    mon = OverloadMonitor(clock=clock)
    run(mon, clock, 15, dropped=1, seen=1, cameras=2)
    assert mon.state()["overloaded"] is False


def test_only_a_model_measured_faster_is_offered(tmp_path):
    env = qc(tmp_path)
    m, s = CATALOGUE[M], CATALOGUE[S]
    assert faster_entry(m, env, soc="QCS8275").id == S
    # Nothing is measured faster than the small model; the stock one is slower.
    assert faster_entry(s, env, soc="QCS8275") is None
    # Not installed, another chip, hand settings: nothing to offer.
    assert faster_entry(m, dict(env, DETECT_MODELS_DIR=str(tmp_path)), soc="QCS8275") is None
    assert faster_entry(m, env, soc="QCS6490") is None
    assert faster_entry(None, env, soc="QCS8275") is None
    assert profile_running(s, env) == "fast" and profile_running(None, env) is None


OVER = {"overloaded": True, "since": "x", "missed_pct": 40, "shed_pct": 7, "minutes_over": 9,
        "window_minutes": 10, "detector_share_pct": 70}


def test_auto_steps_down_and_a_fixed_profile_only_suggests():
    m, s = CATALOGUE[M], CATALOGUE[S]
    a = advise(OVER, profile="auto", running=m, faster=s, faster_profile="fast")
    assert (a["action"], a["faster"], a["suggest_profile"]) == ("step_down", S, None)
    a = advise(OVER, profile="accurate", running=m, faster=s, faster_profile="fast")
    assert (a["action"], a["faster"], a["suggest_profile"]) == ("suggest", S, "fast")
    assert "Nothing is changed" in sentence(a, m.summary, s.summary)


def test_nothing_is_offered_without_a_faster_model_or_when_time_goes_elsewhere():
    m, s = CATALOGUE[M], CATALOGUE[S]
    a = advise(OVER, profile="auto", running=s, faster=None, faster_profile=None)
    assert (a["action"], a["reason"]) == ("none", "fastest")
    slow_decode = dict(OVER, detector_share_pct=20)
    a = advise(slow_decode, profile="auto", running=m, faster=s, faster_profile="fast")
    assert (a["action"], a["reason"]) == ("none", "not_detector")
    assert "would not fix it" in sentence(a, m.summary, s.summary)
    a = advise(dict(OVER, detector_share_pct=None), profile="auto", running=m, faster=s,
               faster_profile="fast")
    assert a["action"] == "none"
    a = advise(OVER, profile="", running=None, faster=None, faster_profile=None)
    assert (a["action"], a["reason"]) == ("none", "manual")
    calm = advise(dict(OVER, overloaded=False), profile="auto", running=m, faster=s,
                  faster_profile="fast")
    assert calm["action"] == "none" and calm["reason"] is None


def test_auto_starts_from_the_model_it_stepped_down_to(tmp_path):
    env = qc(tmp_path, DETECT_PROFILE="auto")
    assert resolve(env, soc="QCS8275", cameras=4, say=False).id == M
    stepped = dict(env, **{STEPPED_KEY: S})
    assert resolve(stepped, soc="QCS8275", cameras=4, say=False).id == S
    assert resolve(stepped, soc="QCS8275", cameras=30, say=False).id == S
    # A fixed profile is not moved by it; a record auto cannot run is ignored.
    assert resolve(dict(stepped, DETECT_PROFILE="accurate"), soc="QCS8275", say=False).id == M
    assert resolve(dict(env, **{STEPPED_KEY: "gone"}), soc="QCS8275", cameras=4, say=False).id == M


def test_the_status_document_carries_the_verdict_and_the_step(tmp_path):
    clock = Clock()
    mon = OverloadMonitor(clock=clock)
    st = DetectorStatus(qc(tmp_path, DETECT_PROFILE="accurate"), cameras=14, managed="accurate",
                        soc="QCS8275", overload=mon)
    d = st.document()
    assert d["overload"]["overloaded"] is False and d["stepped_down"] is None
    run(mon, clock, 12, dropped=120, seen=120)
    d = st.document()
    json.dumps(d)
    assert (d["overload"]["action"], d["overload"]["suggest_profile"]) == ("suggest", "fast")

    step = {"from": M, "to": S, "at": "2026-12-17T10:00:00+00:00", "missed_pct": 50, "cameras": 14}
    st = DetectorStatus(qc(tmp_path, DETECT_PROFILE="auto", **{STEPPED_KEY: S}), cameras=14,
                        managed=None, soc="QCS8275", overload=mon, stepped=step)
    d = st.document()
    assert d["running"] == S and d["stepped_down"] == step and d["restart_would_switch"] is False
    # Already on the fastest measured model: said, and no further step.
    assert (d["overload"]["action"], d["overload"]["reason"]) == ("none", "fastest")


def test_a_step_taken_back_or_made_restarts_only_profile_auto():
    from detect_pipeline.run import step_changed, step_in

    step = {"from": M, "to": S}
    assert step_in({"step_down": step}) == step
    assert step_in({"step_down": {"to": "no-such-model"}}) is None and step_in(None) is None
    assert not step_changed({"profile": None}, step, auto=True)            # core without the field
    assert not step_changed({"step_down": step}, step, auto=True)
    assert step_changed({"step_down": None}, step, auto=True)              # taken back
    assert step_changed({"step_down": step}, None, auto=True)              # made elsewhere
    assert not step_changed({"step_down": None}, step, auto=False)


def test_the_step_is_recorded_with_core_or_not_made():
    from detect_pipeline.providers import post_step_down

    sent = {}

    class Resp:
        status = 201

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def ok(req, timeout):
        sent.update(url=req.full_url, body=json.loads(req.data), key=req.get_header("X-internal-api-key"))
        return Resp()

    def down(req, timeout):
        raise OSError("refused")

    rec = {"from": M, "to": S, "missed_pct": 40, "cameras": 14}
    assert post_step_down("http://core:8000/", "k", rec, opener=ok) is True
    assert sent == {"url": "http://core:8000/api/v1/internal/camera-agent/detect-step-down",
                    "body": rec, "key": "k"}
    assert post_step_down("http://core:8000", "k", rec, opener=down) is False


def test_the_worker_window_reaches_the_monitor_and_never_raises():
    from detect_pipeline import metrics

    got = []
    old = metrics.load_listener
    try:
        metrics.load_listener = lambda *a: got.append(a)
        metrics.record_load_window("cam1", 3, 9, 0.5, 1.0)
        metrics.load_listener = lambda *a: 1 / 0
        metrics.record_load_window("cam1", 3, 9, 0.5, 1.0)
    finally:
        metrics.load_listener = old
    assert got == [("cam1", 3, 9, 0.5, 1.0, 0)]


def test_frames_looked_at_only_in_part_count_as_much_as_frames_missed():
    """The region budget is cut so that frames stop being dropped: a box
    judged on drops alone would look fine while it sheds."""
    clock = Clock()
    mon = OverloadMonitor(clock=clock)
    for _ in range(12):
        for c in range(4):
            mon.report(f"cam{c}", 5, 235, 6.0, 10.0, shed=120)
        clock.t += 60.0
    s = mon.state()
    assert s["overloaded"] is True and s["missed_pct"] == 2 and s["shed_pct"] == 50
    assert "2 % of decoded frames were never detected on and 50 % were detected on with regions left out" \
        in sentence(advise(s, profile="accurate", running=CATALOGUE[M], faster=None, faster_profile=None))


def watch(advice, stored=True):
    import logging

    class Keep(logging.Handler):
        def __init__(self):
            super().__init__()
            self.lines = []

        def emit(self, record):
            self.lines.append(record.getMessage())

    log = logging.getLogger("test.overload.%d" % id(advice))
    keep = Keep()
    log.addHandler(keep)
    log.setLevel(logging.INFO)
    log.propagate = False
    steps, left = [], []
    w = OverloadWatch(lambda: advice, lambda i: CATALOGUE[i].summary,
                      lambda step: steps.append(step) or stored, lambda: left.append(1),
                      cameras=lambda: 14, log=log)
    return w, steps, left, keep.lines


def test_the_watch_records_the_step_then_leaves_and_only_on_auto():
    m, s = CATALOGUE[M], CATALOGUE[S]
    step = advise(OVER, profile="auto", running=m, faster=s, faster_profile="fast")
    w, steps, left, lines = watch(step)
    assert w.tick(M) is True
    assert steps == [{"from": M, "to": S, "missed_pct": 40, "shed_pct": 7, "cameras": 14}]
    assert left == [1]
    assert "steps down" in lines[0]

    suggest = advise(OVER, profile="accurate", running=m, faster=s, faster_profile="fast")
    w, steps, left, lines = watch(suggest)
    assert [w.tick(M) for _ in range(5)] == [False] * 5
    assert steps == [] and left == [] and len(lines) == 1      # said once, nothing changed


def test_a_step_that_core_does_not_store_is_not_made_and_is_said_once():
    step = advise(OVER, profile="auto", running=CATALOGUE[M], faster=CATALOGUE[S], faster_profile="fast")
    w, steps, left, lines = watch(step, stored=False)
    assert [w.tick(M) for _ in range(4)] == [False] * 4
    assert len(steps) == 4 and left == []                      # keeps trying, never leaves
    assert sum("could not be recorded" in line for line in lines) == 1


def test_the_watch_says_when_the_box_keeps_up_again():
    advice = advise(OVER, profile="accurate", running=CATALOGUE[M], faster=None, faster_profile=None)
    w, _, _, lines = watch(advice)
    w.tick(M)
    advice.update(overloaded=False)
    w.tick(M)
    w.tick(M)
    assert lines[-1] == "detection keeps up with this box again" and len(lines) == 2
