# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for the worker-manager reconcile logic + a real CameraWorker run.

No OpenNVR / NATS / ffmpeg — provider, sink, and workers are fakes; the real
CameraWorker is exercised with an injected frame source.
"""
from __future__ import annotations

import time

from detect_pipeline.detector import RawDetection
from detect_pipeline.ffmpeg_presets import frame_size_bytes
from detect_pipeline.frame_source import Frame
from detect_pipeline.service import (
    CameraSpec,
    CameraWorker,
    WorkerManager,
)

W, H = 320, 240


class _FakeProvider:
    def __init__(self, specs):
        self.specs = specs

    def list_cameras(self):
        return None if self.specs is None else list(self.specs)


class _FakeSink:
    def __init__(self):
        self.events = []

    def publish(self, camera_id, result, frame):
        self.events.append((camera_id, len(result.tracks)))


class _FakeWorker:
    def __init__(self, spec, sink):
        self.spec = spec
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def is_alive(self):
        return self.started and not self.stopped


def _spec(cid, analyze=True, **kw):
    return CameraSpec(cid, cid, f"rtsp://h/{cid}", analyze=analyze, **kw)


# ── manager reconcile ───────────────────────────────────────────────

def test_starts_one_worker_per_analyze_camera():
    prov = _FakeProvider([_spec("a"), _spec("b"), _spec("c", analyze=False)])
    mgr = WorkerManager(prov, _FakeSink(), worker_factory=_FakeWorker)
    mgr.reconcile()
    assert mgr.running_ids() == {"a", "b"}          # c is analyze=False -> skipped


def test_reconcile_adds_and_removes_workers():
    prov = _FakeProvider([_spec("a"), _spec("b")])
    mgr = WorkerManager(prov, _FakeSink(), worker_factory=_FakeWorker)
    mgr.reconcile()
    assert mgr.running_ids() == {"a", "b"}
    prov.specs = [_spec("b"), _spec("d")]           # a removed, d added
    mgr.reconcile()
    assert mgr.running_ids() == {"b", "d"}


def test_removed_camera_leaves_no_worker_gauge_behind():
    """A deleted camera must not keep reporting tier0_worker_up=0.

    reconcile() dropped the camera's series and THEN stopped its worker, whose
    teardown wrote the DOWN gauge back — so a camera deleted from core counted
    as a down worker forever (dashboard "Detection 1/2 — Degraded" on a box
    with one camera) until the pipeline restarted.
    """
    from detect_pipeline import metrics as m

    class _GaugeWorker(_FakeWorker):
        # Mirrors CameraWorker: UP once at start, DOWN at teardown unless
        # the manager marked it superseded.
        def __init__(self, spec, sink):
            super().__init__(spec, sink)
            self._superseded = False

        def start(self):
            super().start()
            m.record_worker_state(self.spec.camera_id, True, target_fps=self.spec.fps)

        def mark_superseded(self):
            self._superseded = True

        def stop(self):
            super().stop()
            if not self._superseded:
                m.record_worker_state(self.spec.camera_id, False)

    m.metrics.reset()
    prov = _FakeProvider([_spec("a"), _spec("b")])
    mgr = WorkerManager(prov, _FakeSink(), worker_factory=_GaugeWorker)
    mgr.reconcile()
    assert 'tier0_worker_up{camera="a"} 1' in m.metrics.render()

    prov.specs = [_spec("b")]                        # a deleted from core
    mgr.reconcile()
    out = m.metrics.render()
    assert 'camera="a"' not in out, out
    assert 'tier0_worker_up{camera="b"} 1' in out    # the survivor is untouched
    m.metrics.reset()


def test_disabled_manager_runs_nothing_and_stops_all():
    prov = _FakeProvider([_spec("a")])
    mgr = WorkerManager(prov, _FakeSink(), worker_factory=_FakeWorker)
    mgr.reconcile()
    assert mgr.running_ids() == {"a"}
    mgr.enabled = False
    mgr.reconcile()
    assert mgr.running_ids() == set()               # global disable stops everything


def test_dead_worker_is_replaced():
    made = []

    def factory(spec, sink):
        w = _FakeWorker(spec, sink)
        made.append(w)
        return w

    prov = _FakeProvider([_spec("a")])
    mgr = WorkerManager(prov, _FakeSink(), worker_factory=factory)
    mgr.reconcile()
    made[0].stopped = True                          # simulate a crashed worker
    mgr.reconcile()
    assert len(made) == 2                            # a fresh worker was started
    assert mgr.running_ids() == {"a"}


# ── real CameraWorker with an injected frame source ─────────────────

class _FramesSource:
    def __init__(self, n):
        self.width, self.height = W, H
        self.n = n

    def stream(self):
        for i in range(self.n):
            yield Frame(bytes(frame_size_bytes(W, H)), W, H, i, float(i))


class _MotionAllDetector:
    """Detector that always returns one box, so tracks form deterministically."""

    def detect(self, crop):
        return [RawDetection("person", 0.9, (0.25, 0.25, 0.75, 0.75))]


def test_camera_worker_publishes_results(monkeypatch):
    # Force motion to be "not calibrating" so detection runs on the fake frames.
    import detect_pipeline.motion as motion_mod

    real_detect = motion_mod.MotionDetector.detect

    def fake_detect(self, luma):
        real_detect(self, luma)
        self.calibrating = False
        return [(80, 60, 160, 200)]

    monkeypatch.setattr(motion_mod.MotionDetector, "detect", fake_detect)

    sink = _FakeSink()
    worker = CameraWorker(
        _spec("cam-front"), sink,
        detector=_MotionAllDetector(), frame_source=_FramesSource(4),
    )
    worker.start()
    for _ in range(50):
        if len(sink.events) >= 4:
            break
        time.sleep(0.02)
    worker.stop()
    assert len(sink.events) == 4
    assert all(cid == "cam-front" for cid, _ in sink.events)
    assert sink.events[-1][1] >= 1                   # a track was published


class _GappySource:
    """Emits seq 0,1,5,6 then 0,1: the source's drain overwrote 2-4 while
    detection was busy (#507), and the second 0 is a restart, not a gap."""

    def __init__(self):
        self.width, self.height = W, H

    def stream(self):
        for i in (0, 1, 5, 6, 0, 1):
            yield Frame(bytes(frame_size_bytes(W, H)), W, H, i, float(i))


def test_dropped_frames_are_counted_from_seq_gaps_and_warned_about(monkeypatch, caplog):
    import logging

    import detect_pipeline.motion as motion_mod
    import detect_pipeline.service as svc
    from detect_pipeline.metrics import metrics

    real_detect = motion_mod.MotionDetector.detect

    def fake_detect(self, luma):
        real_detect(self, luma)
        self.calibrating = False
        return [(80, 60, 160, 200)]

    monkeypatch.setattr(motion_mod.MotionDetector, "detect", fake_detect)
    monkeypatch.setattr(svc, "DROP_REPORT_WINDOW_S", 0.0)   # report every frame
    before = metrics.value("tier0_frames_dropped_total", {"camera": "cam-gappy"})
    restarts_before = metrics.value("tier0_worker_restarts_total", {"camera": "cam-gappy"})
    sink = _FakeSink()
    worker = CameraWorker(_spec("cam-gappy"), sink, detector=_MotionAllDetector(),
                          frame_source=_GappySource())
    with caplog.at_level(logging.WARNING, logger="detect_pipeline.service"):
        worker.start()
        for _ in range(100):
            if len(sink.events) >= 6:
                break
            time.sleep(0.02)
        worker.stop()
    assert metrics.value("tier0_frames_dropped_total", {"camera": "cam-gappy"}) - before == 3
    assert metrics.value("tier0_worker_restarts_total", {"camera": "cam-gappy"}) - restarts_before == 1, (
        "seq back to 0 is a restart, never a drop")
    assert "exceeds this box's capacity" in caplog.text
    assert "3 of 4 decoded frames" in caplog.text
    # The warning says where the frame's time went, not only that it was lost.
    assert "Per frame this window: waited" in caplog.text
    assert "in the detection stages" in caplog.text and "after them" in caplog.text


def test_the_capacity_warning_is_a_share_of_what_was_decoded():
    """25% of decoded frames — dropped / (dropped + detected), as the
    knob's comment and the changelog say — not dropped / detected, which
    fired at a 20% share."""
    from detect_pipeline.service import DROP_WARN_SHARE
    assert DROP_WARN_SHARE == 0.25
    dropped, detected = 21, 79                       # 21% of 100 decoded
    assert not (dropped >= (dropped + detected) * DROP_WARN_SHARE)
    dropped, detected = 25, 75                       # exactly a quarter
    assert dropped >= (dropped + detected) * DROP_WARN_SHARE


class _SlowGappySource:
    """seq 0, 1, then 5 a second later: three frames detection ran on and
    three (2-4) the source delivered while it was busy."""

    def __init__(self):
        self.width, self.height = W, H

    def stream(self):
        for i in (0, 1, 5):
            if i == 5:
                time.sleep(1.05)        # past the 1 s rate window
            yield Frame(bytes(frame_size_bytes(W, H)), W, H, i, float(i))


def test_arrival_rate_counts_what_the_source_delivered_not_only_what_ran():
    """``tier0_arrival_fps`` is the denominator of "keeping up" for a
    camera that delivers fewer frames than the target: processed frames
    plus the ones detection was too busy for, over the same window as
    ``tier0_processing_fps``."""
    from detect_pipeline.metrics import metrics

    cam = "cam-arrival"
    sink = _FakeSink()
    worker = CameraWorker(_spec(cam), sink, detector=_MotionAllDetector(),
                          frame_source=_SlowGappySource())
    worker.start()
    for _ in range(150):
        if len(sink.events) >= 3:
            break
        time.sleep(0.02)
    worker.stop()
    processing = metrics.value("tier0_processing_fps", {"camera": cam})
    arrival = metrics.value("tier0_arrival_fps", {"camera": cam})
    assert processing > 0 and abs(arrival / processing - 2.0) < 1e-6, (processing, arrival)


class _RestartingFramesSource:
    """Emits seq 0,1,2 then 0,1 — the second 0 is an ffmpeg-restart signal."""

    def __init__(self):
        self.width, self.height = W, H

    def stream(self):
        for i in (0, 1, 2, 0, 1):
            yield Frame(bytes(frame_size_bytes(W, H)), W, H, i, float(i))


def test_camera_worker_records_restart_and_stores_best_frame(monkeypatch):
    import detect_pipeline.motion as motion_mod
    from detect_pipeline.bestframe import BestFrameStore
    from detect_pipeline.metrics import metrics

    real_detect = motion_mod.MotionDetector.detect

    def fake_detect(self, luma):
        real_detect(self, luma)
        self.calibrating = False
        return [(80, 60, 160, 200)]

    monkeypatch.setattr(motion_mod.MotionDetector, "detect", fake_detect)

    metrics.reset()
    store = BestFrameStore()
    sink = _FakeSink()
    worker = CameraWorker(
        _spec("cam-front"), sink,
        detector=_MotionAllDetector(), frame_source=_RestartingFramesSource(),
        best_frames=store,
    )
    worker.start()
    for _ in range(100):                             # wait for the 5 frames to drain
        if len(sink.events) >= 5:
            break
        time.sleep(0.02)
    worker.stop()

    # restart detected exactly once (the seq reset back to 0)
    assert metrics.value("tier0_worker_restarts_total", {"camera": "cam-front"}) == 1
    # worker liveness + target fps recorded; down after stop
    assert metrics.value("tier0_target_fps", {"camera": "cam-front"}) == 5
    assert metrics.value("tier0_worker_up", {"camera": "cam-front"}) == 0.0
    # a best-frame crop was retained and is fetchable as JPEG (encode path works)
    assert len(store) >= 1
    assert store.latest_jpeg("cam-front") is not None
    metrics.reset()


# ── Per-camera assignment labels (slice 3) ──────────────────────────
#
# "Camera 4 wants person + truck": the camera's object_detection
# assignment sets THAT worker's allowlist; every other camera keeps the
# global DETECT_LABELS. A label change on the settings page restarts
# just that worker on the next reconcile tick.


def test_allowed_labels_precedence(monkeypatch):
    from detect_pipeline.service import allowed_labels_for

    monkeypatch.setenv("DETECT_LABELS", "person,car")
    assigned = CameraSpec("a", "a", "rtsp://h/a", labels=frozenset({"truck"}))
    unassigned = CameraSpec("b", "b", "rtsp://h/b")
    assert allowed_labels_for(assigned) == frozenset({"truck"})
    assert allowed_labels_for(unassigned) == frozenset({"person", "car"})


def test_reconcile_restarts_worker_when_labels_change():
    made = []

    def factory(spec, sink):
        w = _FakeWorker(spec, sink)
        made.append(w)
        return w

    prov = _FakeProvider([_spec("a"), _spec("b")])
    mgr = WorkerManager(prov, _FakeSink(), worker_factory=factory)
    mgr.reconcile()
    assert len(made) == 2

    # Same cameras next tick → nothing restarts (frame_url JWT churn and
    # friends must never bounce workers).
    prov.specs = [_spec("a"), _spec("b")]
    mgr.reconcile()
    assert len(made) == 2

    # Operator narrows camera a to trucks → only a's worker is rebuilt.
    prov.specs = [
        CameraSpec("a", "a", "rtsp://h/a", labels=frozenset({"truck"})),
        _spec("b"),
    ]
    mgr.reconcile()
    assert len(made) == 3
    assert made[2].spec.labels == frozenset({"truck"})
    assert made[0].stopped and not made[1].stopped

    # ...and un-assigning restores the global default via one more restart.
    prov.specs = [_spec("a"), _spec("b")]
    mgr.reconcile()
    assert len(made) == 4 and made[3].spec.labels is None

    # An app picked for camera b widens its set → b's worker is rebuilt
    # with the wider allowlist; a is left alone.
    prov.specs = [
        _spec("a"),
        CameraSpec("b", "b", "rtsp://h/b", extra_labels=frozenset({"backpack"})),
    ]
    mgr.reconcile()
    assert len(made) == 5
    assert made[4].spec.extra_labels == frozenset({"backpack"})
    assert made[1].stopped and not made[3].stopped


def test_reconcile_restarts_worker_when_nvr_camera_id_changes():
    # The worker bakes nvr_camera_id into its VisitLifecycle at start, so a
    # late-arriving id (core upgraded mid-flight) must rebuild the worker.
    made = []

    def factory(spec, sink):
        w = _FakeWorker(spec, sink)
        made.append(w)
        return w

    prov = _FakeProvider([_spec("a")])
    mgr = WorkerManager(prov, _FakeSink(), worker_factory=factory)
    mgr.reconcile()
    assert len(made) == 1

    prov.specs = [_spec("a", nvr_camera_id=5)]
    mgr.reconcile()
    assert len(made) == 2 and made[1].spec.nvr_camera_id == 5
    assert made[0].stopped

    prov.specs = [_spec("a", nvr_camera_id=5)]
    mgr.reconcile()
    assert len(made) == 2                        # unchanged id → no bounce

    # A fetch that DEGRADES the id (mixed-version core replicas during a
    # rolling upgrade) must not flap the worker: None carries no new
    # information, and the running worker's baked-in id still works.
    prov.specs = [_spec("a")]
    mgr.reconcile()
    prov.specs = [_spec("a", nvr_camera_id=5)]
    mgr.reconcile()
    assert len(made) == 2                        # N → None → N: zero bounces


def test_reconcile_keeps_workers_when_discovery_fails():
    # provider.list_cameras() → None means "discovery failed", not "no
    # cameras" — a one-tick core outage must not tear down detection.
    made = []

    def factory(spec, sink):
        w = _FakeWorker(spec, sink)
        made.append(w)
        return w

    prov = _FakeProvider([_spec("a"), _spec("b")])
    mgr = WorkerManager(prov, _FakeSink(), worker_factory=factory)
    mgr.reconcile()
    assert len(made) == 2

    prov.specs = None                            # core briefly down
    mgr.reconcile()
    assert len(made) == 2 and not any(w.stopped for w in made)

    prov.specs = []                              # genuinely no cameras
    mgr.reconcile()
    assert all(w.stopped for w in made)


# ── DETECT_HWACCEL actually reaching the workers ────────────────────

def test_service_wide_hwaccel_reaches_the_worker():
    """The regression this pins: DETECT_HWACCEL was parsed and LOGGED but
    never passed to WorkerManager, so every camera decoded on CPU no matter
    what was configured — while core, keying off the same setting, handed
    the pipeline the full-resolution MAIN stream."""
    from detect_pipeline.service import CameraWorker

    mgr = WorkerManager(
        _FakeProvider([_spec("a")]), _FakeSink(),
        hwaccel="vaapi", device="/dev/dri/renderD128",
    )
    worker = mgr._default_factory(_spec("a"), _FakeSink())
    assert isinstance(worker, CameraWorker)
    assert worker.hwaccel == "vaapi"
    assert worker.device == "/dev/dri/renderD128"


def test_hwaccel_precedence_camera_declaration_then_global():
    from detect_pipeline.service import hwaccel_for

    # Nothing declared per camera → the service-wide value applies. This is
    # the normal case: core does not send `hwaccel` per camera.
    assert hwaccel_for(_spec("a"), "vaapi") == "vaapi"
    # A per-camera declaration wins, mirroring allowed_labels_for.
    assert hwaccel_for(_spec("a", hwaccel="qsv"), "vaapi") == "qsv"
    assert hwaccel_for(_spec("a"), "cpu") == "cpu"


def test_worker_degrades_to_cpu_when_the_device_is_absent():
    from detect_pipeline.ffmpeg_presets import HwAccel

    mgr = WorkerManager(
        _FakeProvider([_spec("a")]), _FakeSink(),
        hwaccel="vaapi", device="/definitely/not/here",
    )
    worker = mgr._default_factory(_spec("a"), _FakeSink())
    # Degrades rather than failing every camera at ffmpeg spawn.
    assert worker._effective_hwaccel() is HwAccel.CPU


# ── fleet shutdown: bounded, interruptible, and non-orphaning ───────

class _BlockingSource:
    """A source parked in a blocking read until close() releases it.

    Models the real failure: the worker only checks the stop flag BETWEEN
    frames, so a source that isn't producing frames leaves it unreachable.
    """

    width, height = W, H

    def __init__(self):
        import threading as _t
        self.released = _t.Event()
        self.closed = False

    def stream(self):
        self.released.wait(timeout=30)      # unblocked only by close()
        return
        yield                                # pragma: no cover - generator marker

    def close(self):
        self.closed = True
        self.released.set()


def test_stop_unblocks_a_worker_parked_in_a_blocking_read():
    """Before: join(5) always timed out here and the thread was orphaned."""
    import time as _time

    from detect_pipeline.service import CameraWorker

    src = _BlockingSource()
    worker = CameraWorker(_spec("cam-stuck"), _FakeSink(), frame_source=src)
    worker.start()
    for _ in range(200):                     # let it reach the blocking read
        if worker.is_alive():
            break
        _time.sleep(0.01)

    t0 = _time.monotonic()
    exited = worker.stop(timeout=5.0)
    elapsed = _time.monotonic() - t0

    assert exited, "worker did not exit — join timed out"
    assert src.closed, "stop() must close the source to unblock the reader"
    assert elapsed < 2.0, f"took {elapsed:.1f}s; the source was not interrupted"


def test_fleet_stop_costs_one_timeout_not_one_per_camera(monkeypatch):
    """The regression: reconcile stopped workers serially with a 5s join
    each, so a spec change across a fleet blocked the loop for minutes and
    an admin gate toggle took N x 5s with every camera dark."""
    import time as _time

    from detect_pipeline import service as svc

    monkeypatch.setattr(svc, "STOP_TIMEOUT_S", 0.4)

    class _Deaf:
        """Never exits — worst case for the join."""
        def __init__(self, *a):
            self.signalled = False
            self.superseded = False

        def start(self): pass
        def is_alive(self): return True
        def request_stop(self): self.signalled = True
        def join(self, timeout):
            _time.sleep(timeout)             # burn the whole budget
            return False
        def mark_superseded(self): self.superseded = True
        def stop(self, timeout=5.0): self.request_stop(); return self.join(timeout)

    made = []
    prov = _FakeProvider([_spec(c) for c in "abcdefgh"])   # 8 cameras
    mgr = WorkerManager(prov, _FakeSink(),
                        worker_factory=lambda s, k: (made.append(_Deaf()), made[-1])[1])
    mgr.reconcile()
    assert len(made) == 8

    prov.specs = []                                        # all removed
    t0 = _time.monotonic()
    mgr.reconcile()
    elapsed = _time.monotonic() - t0

    assert all(w.signalled for w in made), "every worker must be signalled first"
    # One shared budget, not 8 x 0.4s.
    assert elapsed < 8 * 0.4 * 0.6, f"{elapsed:.2f}s looks serial"
    # Stragglers are superseded so they cannot clobber a replacement's gauge.
    assert all(w.superseded for w in made)


def test_straggler_cannot_zero_the_replacement_gauge():
    from detect_pipeline import metrics as m
    from detect_pipeline.service import CameraWorker

    m.metrics.reset()
    src = _BlockingSource()
    old = CameraWorker(_spec("cam1"), _FakeSink(), frame_source=src)
    old.start()
    old.mark_superseded()                    # manager replaced it
    old.request_stop()
    old.join(5.0)

    # The replacement's UP gauge must survive the old worker's teardown.
    m.record_worker_state("cam1", True, target_fps=2)
    assert m.metrics.value("tier0_worker_up", {"camera": "cam1"}) == 1.0
    m.metrics.reset()


def test_manager_shares_one_detector_pool_across_workers():
    """One detector per camera made resident memory a function of the FLEET
    rather than the hardware — the first hard wall at scale."""
    made = []

    class _Det:
        def __init__(self): made.append(1)
        def detect(self, crop): return []

    mgr = WorkerManager(
        _FakeProvider([]), _FakeSink(),
        detector_factory=_Det, detector_pool=3,
    )
    workers = [mgr._default_factory(_spec(f"c{i}"), _FakeSink()) for i in range(20)]
    # Every worker holds the SAME pooled detector...
    assert len({id(w.detector) for w in workers}) == 1
    # ...and nothing is built until inference actually runs.
    assert made == []
    workers[0].detector.detect(None)
    assert len(made) == 1


def test_detector_pool_zero_restores_one_per_worker():
    made = []

    class _Det:
        def __init__(self): made.append(1)
        def detect(self, crop): return []

    mgr = WorkerManager(
        _FakeProvider([]), _FakeSink(),
        detector_factory=_Det, detector_pool=0,
    )
    workers = [mgr._default_factory(_spec(f"c{i}"), _FakeSink()) for i in range(5)]
    assert len({id(w.detector) for w in workers}) == 5
    assert len(made) == 5


# ── start stagger: N cameras must not dial RTSP in the same instant ──

def test_new_workers_get_spread_start_delays():
    """One tick starts every new camera at once, and each ffprobes then
    spawns ffmpeg — so a cold start (or a fleet-wide recovery) would hit
    MediaMTX with N simultaneous session setups. Exercises the real
    _make_worker path, no stubbing."""
    mgr = WorkerManager(_FakeProvider([]), _FakeSink(), start_spread_s=10.0)
    workers = [mgr._make_worker(_spec(f"c{i}"), 7.25) for i in range(30)]
    try:
        delays = [w.start_delay for w in workers]
        assert all(0.0 <= d <= 7.25 for d in delays), delays
        assert len(set(round(d, 3) for d in delays)) > 20, "delays are not spread"
    finally:
        for w in workers:
            w.request_stop()


def test_small_batches_are_not_delayed():
    """Two cameras must still come up immediately — the spread is
    proportional to the batch, so a small install pays nothing. Drives the
    real reconcile() rather than recomputing its arithmetic, so deleting the
    scaling actually fails this."""
    prov = _FakeProvider([_spec("a"), _spec("b")])
    mgr = WorkerManager(prov, _FakeSink(), start_spread_s=10.0)
    mgr.reconcile()
    try:
        delays = [mgr._workers[c].start_delay for c in mgr.running_ids()]
        assert len(delays) == 2
        assert all(d <= 0.25 for d in delays), delays
    finally:
        mgr.stop()


def test_large_batches_are_spread_through_reconcile():
    """The same path with a real fleet: 40 new cameras must not all dial at
    once. Pins reconcile's scaling, not a formula copied into the test."""
    prov = _FakeProvider([_spec(f"c{i}") for i in range(40)])
    mgr = WorkerManager(prov, _FakeSink(), start_spread_s=10.0)
    mgr.reconcile()
    try:
        delays = [mgr._workers[c].start_delay for c in mgr.running_ids()]
        assert len(delays) == 40
        assert max(delays) > 1.0, "batch was not spread at all"
        assert all(0.0 <= d <= 10.0 for d in delays), delays
        assert len(set(round(d, 3) for d in delays)) > 30
    finally:
        mgr.stop()


def test_start_stagger_is_interrupted_by_stop():
    """A worker waiting out its stagger must stop at once, not sit through it."""
    import time as _time

    from detect_pipeline.service import CameraWorker

    w = CameraWorker(_spec("slow"), _FakeSink(), frame_source=_FramesSource(1),
                     start_delay=30.0)
    w.start()
    _time.sleep(0.05)
    t0 = _time.monotonic()
    assert w.stop(timeout=5.0), "worker did not exit during its stagger"
    assert _time.monotonic() - t0 < 2.0


def test_superseded_worker_stopped_mid_stagger_keeps_the_gauge_up():
    """A fleet stop shares ONE deadline, so a worker still sitting in its
    start stagger can be marked superseded and only wake AFTERWARDS. The
    race that matters is that ordering: the replacement writes UP first, and
    the straggler must not then write DOWN over it — UP is emitted once at
    start, so the healthy camera would read down for good.
    """
    import time as _time

    from detect_pipeline import metrics as m
    from detect_pipeline.service import CameraWorker

    m.metrics.reset()
    old = CameraWorker(_spec("cam1"), _FakeSink(), frame_source=_FramesSource(1),
                       start_delay=30.0)
    old.start()
    _time.sleep(0.05)                       # parked in the stagger
    old.mark_superseded()                   # manager replaced it...
    m.record_worker_state("cam1", True, target_fps=2)   # ...replacement is UP

    old.request_stop()                      # only NOW does the straggler wake
    assert old.join(5.0)
    _time.sleep(0.05)

    assert m.metrics.value("tier0_worker_up", {"camera": "cam1"}) == 1.0, \
        "straggler zeroed its replacement's gauge"
    m.metrics.reset()


def test_non_superseded_worker_stopped_mid_stagger_reports_down():
    """The converse: a genuine stop must still be visible as DOWN."""
    import time as _time

    from detect_pipeline import metrics as m
    from detect_pipeline.service import CameraWorker

    m.metrics.reset()
    w = CameraWorker(_spec("cam2"), _FakeSink(), frame_source=_FramesSource(1),
                     start_delay=30.0)
    w.start()
    _time.sleep(0.05)
    assert w.stop(timeout=5.0)
    _time.sleep(0.05)
    assert m.metrics.value("tier0_worker_up", {"camera": "cam2"}) == 0.0
    m.metrics.reset()


def test_decode_mode_flips_are_not_counted_as_feed_restarts():
    """Adaptive decode is ON by default and respawns ffmpeg on every
    idle<->active flip, resetting seq to 0. Counting that as a feed restart
    made healthy cameras look like flapping ones on the metric operators are
    told to alert on."""
    from detect_pipeline import metrics as m
    from detect_pipeline.frame_source import Frame
    from detect_pipeline.service import CameraWorker

    size = frame_size_bytes(W, H)

    class _FlipSource:
        width, height = W, H

        def stream(self):
            yield Frame(bytes(size), W, H, 0, 0.0)
            yield Frame(bytes(size), W, H, 1, 1.0)
            # a deliberate decode flip: seq restarts, but it is not a failure
            yield Frame(bytes(size), W, H, 0, 2.0, True)
            yield Frame(bytes(size), W, H, 1, 3.0)
            # a real feed drop: seq restarts with no marker
            yield Frame(bytes(size), W, H, 0, 4.0)

    m.metrics.reset()
    w = CameraWorker(_spec("cam-flip"), _FakeSink(), frame_source=_FlipSource())
    w.start()
    for _ in range(200):
        if not w.is_alive():
            break
        time.sleep(0.01)
    w.stop(timeout=5)

    cam = {"camera": "cam-flip"}
    assert m.metrics.value("tier0_worker_restarts_total", cam) == 1.0
    assert m.metrics.value("tier0_decode_mode_changes_total", cam) == 1.0
    m.metrics.reset()


def test_stop_during_source_setup_is_not_lost():
    """request_stop() closes the source via self._src, which is still None
    while _make_source() runs. A stop arriving in that window closed nothing,
    so the worker went on to dial RTSP and — on a dead camera — kept
    respawning ffmpeg for a minute or more after being told to stop, while
    its replacement was already running."""
    import threading as _t

    from detect_pipeline.service import CameraWorker

    in_setup, may_finish = _t.Event(), _t.Event()

    class _SlowSource:
        width, height = W, H

        def __init__(self):
            self.closed = False

        def stream(self):
            raise AssertionError("stopped worker must never open the stream")

        def close(self):
            self.closed = True

    src = _SlowSource()
    w = CameraWorker(_spec("cam-slow"), _FakeSink(), frame_source=src)

    original = w._make_source

    def slow_make_source(decode_skip=None):
        in_setup.set()
        may_finish.wait(timeout=5)          # stop lands during this window
        return original(decode_skip)

    w._make_source = slow_make_source
    w.start()
    assert in_setup.wait(timeout=5)
    w.request_stop()                        # _src is still None right now
    may_finish.set()

    assert w.join(5.0), "worker did not exit"
    assert src.closed, "the source was never closed — stop was lost"


def test_gate_change_closes_the_outgoing_dispatcher():
    """_poll_gate_override builds a fresh KaicDispatcher on each transition
    into enforce and passes None on the way out; close() was never called
    anywhere, so every shadow<->enforce round trip from the promotion panel
    leaked a thread pool."""
    class _Disp:
        def __init__(self): self.closed = False
        def close(self): self.closed = True

    old, new = _Disp(), _Disp()
    mgr = WorkerManager(_FakeProvider([]), _FakeSink(), dispatcher=old)
    mgr.apply_gate_change(lambda: None, dispatcher=new)
    assert old.closed and not new.closed

    # ...and leaving enforce (dispatcher=None) must retire it too.
    mgr.apply_gate_change(lambda: None, dispatcher=None)
    assert new.closed
    assert mgr._dispatcher is None


def test_inference_threads_follow_the_fleet_size():
    """A fixed per-inference thread cap is right for a fleet and wrong for a
    small one. Measured on an 8-core box, one camera, yolov8n at 640: 2
    threads 449ms vs 8 threads 176ms — near-linear, so the shipped cap of 2
    left six cores idle and made every frame 2.5x more expensive than the
    hardware required."""
    import detect_pipeline.service as svc

    seen: list[int] = []

    class _Cv2:
        @staticmethod
        def setNumThreads(n): seen.append(n)

    import sys
    sys.modules["cv2"] = _Cv2                       # intercept the global cap

    prov = _FakeProvider([_spec(f"c{i}") for i in range(2)])
    mgr = WorkerManager(prov, _FakeSink(), worker_factory=_FakeWorker)
    mgr._shared_detector = None
    original = svc.os.cpu_count
    svc.os.cpu_count = lambda: 8
    try:
        mgr.reconcile()
        assert seen and seen[-1] == 4, seen        # 8 cores / 2 cameras

        prov.specs = [_spec(f"c{i}") for i in range(8)]
        mgr.reconcile()
        assert seen[-1] == 1, seen                 # 8 cores / 8 cameras
    finally:
        svc.os.cpu_count = original
        sys.modules.pop("cv2", None)


def test_pinned_cv_threads_are_never_retuned():
    """An operator who set DETECT_CV_THREADS meant it."""
    import sys

    import detect_pipeline.service as svc

    seen: list[int] = []

    class _Cv2:
        @staticmethod
        def setNumThreads(n): seen.append(n)

    sys.modules["cv2"] = _Cv2
    original = svc.os.cpu_count
    svc.os.cpu_count = lambda: 8
    try:
        mgr = WorkerManager(_FakeProvider([_spec("a")]), _FakeSink(),
                            worker_factory=_FakeWorker, cv_threads_pinned=True)
        mgr.reconcile()
        assert seen == [], seen
    finally:
        svc.os.cpu_count = original
        sys.modules.pop("cv2", None)


def test_worker_exports_the_region_ceiling_beside_the_budget(monkeypatch):
    """The budget gauge alone is unreadable on a dashboard — "3" means nothing
    without the ceiling it is being held under. The worker must export both,
    per camera, so the UI can render "3 / 8" and flag a shed camera."""
    import detect_pipeline.motion as motion_mod
    from detect_pipeline.metrics import metrics as _m

    real_detect = motion_mod.MotionDetector.detect

    def fake_detect(self, luma):
        real_detect(self, luma)
        self.calibrating = False
        return [(80, 60, 160, 200)]

    monkeypatch.setattr(motion_mod.MotionDetector, "detect", fake_detect)

    worker = CameraWorker(
        _spec("cam-gauges"), _FakeSink(),
        detector=_MotionAllDetector(), frame_source=_FramesSource(2),
    )
    worker.start()
    for _ in range(50):
        text = _m.render()
        if 'tier0_regions_configured{camera="cam-gauges"}' in text:
            break
        time.sleep(0.02)
    worker.stop()

    text = _m.render()
    assert 'tier0_regions_budget{camera="cam-gauges"}' in text
    assert 'tier0_regions_configured{camera="cam-gauges"}' in text


# ── tier0_decode_config carries the EFFECTIVE decode backend ───────────

def test_decode_config_metric_reports_the_hwaccel_actually_used(monkeypatch):
    """A camera configured for GPU decode that silently fell back to CPU must
    say ``cpu`` on /metrics.

    This is the whole reason the metric exists: resolve_hwaccel() downgrades
    to CPU when the device is unusable (missing render node, no driver), and
    the only previous evidence was one WARNING line at worker start. An
    operator watching a dashboard would see the configured intent, not the
    ~5x-more-expensive reality. Reporting ``self.hwaccel`` (the REQUEST)
    instead of the resolved backend re-hides exactly that.
    """
    import detect_pipeline.motion as motion_mod
    import detect_pipeline.service as service_mod
    from detect_pipeline.ffmpeg_presets import HwAccel
    from detect_pipeline.metrics import metrics

    real_detect = motion_mod.MotionDetector.detect

    def fake_detect(self, luma):
        real_detect(self, luma)
        self.calibrating = False
        return [(80, 60, 160, 200)]

    monkeypatch.setattr(motion_mod.MotionDetector, "detect", fake_detect)
    # The GPU the operator asked for is unusable here.
    monkeypatch.setattr(
        service_mod, "resolve_hwaccel",
        lambda requested, device=None: (HwAccel.CPU, "no render node"),
    )
    metrics.drop_series("tier0_decode_config", "camera", "cam-gpu")

    sink = _FakeSink()
    worker = CameraWorker(
        _spec("cam-gpu"), sink,
        detector=_MotionAllDetector(), frame_source=_FramesSource(2),
        hwaccel="vaapi",
    )
    worker.start()
    for _ in range(50):
        if sink.events:
            break
        time.sleep(0.02)
    worker.stop()

    series = [
        dict(key[1]) for key in metrics._gauges
        if key[0] == "tier0_decode_config" and ("camera", "cam-gpu") in key[1]
    ]
    assert len(series) == 1, "exactly one decode-config series per camera"
    assert series[0]["hwaccel"] == "cpu", (
        "the metric must report the EFFECTIVE backend after a downgrade — "
        "reporting the requested 'vaapi' hides the fallback it exists to show"
    )


# ── scene evidence knobs ────────────────────────────────────────────


def _tracker_from_a_worker_run(monkeypatch):
    """Start a worker on fake frames and hand back the Tracker it built."""
    import detect_pipeline.motion as motion_mod
    import detect_pipeline.service as svc

    real_detect = motion_mod.MotionDetector.detect

    def fake_detect(self, luma):
        real_detect(self, luma)
        self.calibrating = False
        return [(80, 60, 160, 200)]

    monkeypatch.setattr(motion_mod.MotionDetector, "detect", fake_detect)

    built = []
    real_tracker = svc.Tracker

    def spy(*a, **kw):
        tk = real_tracker(*a, **kw)
        built.append(tk)
        return tk

    monkeypatch.setattr(svc, "Tracker", spy)

    sink = _FakeSink()
    worker = CameraWorker(
        _spec("cam-front"), sink,
        detector=_MotionAllDetector(), frame_source=_FramesSource(4),
    )
    worker.start()
    for _ in range(50):
        if built and len(sink.events) >= 4:
            break
        time.sleep(0.02)
    worker.stop()
    assert built, "the worker never built a Tracker"
    return built[0]


def test_scene_evidence_is_on_by_default(monkeypatch):
    monkeypatch.delenv("DETECT_SCENE_EVIDENCE", raising=False)
    monkeypatch.delenv("DETECT_SCENE_MAX_PX", raising=False)
    monkeypatch.delenv("DETECT_SCENE_JPEG_QUALITY", raising=False)
    tk = _tracker_from_a_worker_run(monkeypatch)
    assert tk.retain_scene is True
    assert (tk.scene_max_px, tk.scene_quality) == (1280, 78)


def test_scene_evidence_can_be_switched_off(monkeypatch):
    """A full rollback must be an env change on the pipeline, with no core
    redeploy: the column simply stays NULL and the dialog falls back."""
    monkeypatch.setenv("DETECT_SCENE_EVIDENCE", "false")
    tk = _tracker_from_a_worker_run(monkeypatch)
    assert tk.retain_scene is False


def test_scene_knobs_are_clamped_not_merely_parsed(monkeypatch):
    """The clamp is a guard, not tidiness: an absurd setting would otherwise
    produce a payload core rejects for size, silently losing every scene."""
    monkeypatch.setenv("DETECT_SCENE_MAX_PX", "99999")
    monkeypatch.setenv("DETECT_SCENE_JPEG_QUALITY", "100")
    tk = _tracker_from_a_worker_run(monkeypatch)
    assert (tk.scene_max_px, tk.scene_quality) == (1920, 95)

    monkeypatch.setenv("DETECT_SCENE_MAX_PX", "16")
    monkeypatch.setenv("DETECT_SCENE_JPEG_QUALITY", "1")
    tk = _tracker_from_a_worker_run(monkeypatch)
    assert (tk.scene_max_px, tk.scene_quality) == (320, 40)


# ── detect stream: the sub-stream floor and the per-camera policy ──────

def _probe_for(answers):
    def probe(url, **_kw):
        for key, dims in answers.items():
            if key in url:
                return dims
        return None
    return probe


def test_the_floor_warning_names_the_setting_that_moves_it(monkeypatch, caplog):
    """#1445: nine cameras with 768x432 subs went to their main streams and
    23 cores, and the log line named the symptom but not the site-wide
    setting that decides it."""
    import logging

    import detect_pipeline.service as svc
    monkeypatch.setattr(svc, "probe_stream", _probe_for({"-sub": (768, 432, 7.0), "/cam-mid?": (2560, 1440, 15.0)}))
    spec = CameraSpec("cam-mid", "mid", "rtsp://m/cam-mid-sub?jwt=a",
                      evidence_url="rtsp://m/cam-mid?jwt=b")
    with caplog.at_level(logging.WARNING):
        CameraWorker(spec, _FakeSink(), sub_min_height=480)._make_source()
    line = next(r.getMessage() for r in caplog.records if "px floor" in r.getMessage())
    assert "768x432" in line and "2560x1440" in line
    assert "DETECT_SUB_MIN_HEIGHT (now 480)" in line


def test_the_default_floor_keeps_common_sub_streams_and_still_refuses_cif(monkeypatch):
    """#1445: 640x360 and 768x432 are the common sub streams. The default
    floor takes them and still sends a 352x288 camera to its main stream."""
    import detect_pipeline.service as svc
    monkeypatch.setattr(svc, "probe_stream", _probe_for({
        "cam-a-sub": (640, 360, 7.0), "cam-b-sub": (768, 432, 7.0),
        "cam-c-sub": (352, 288, 7.0), "?jwt=m": (1920, 1080, 15.0)}))
    on_main = {}
    for cam in ("cam-a", "cam-b", "cam-c"):
        spec = CameraSpec(cam, cam, f"rtsp://m/{cam}-sub?jwt=a", evidence_url=f"rtsp://m/{cam}?jwt=m")
        w = CameraWorker(spec, _FakeSink())
        w._make_source()
        on_main[cam] = w._detect_on_main
    assert on_main == {"cam-a": False, "cam-b": False, "cam-c": True}


def test_the_floor_is_360_wherever_it_is_stated():
    """One number in five places: the pipeline's two defaults, compose,
    .env.example and the acceptance tool must not drift apart."""
    import re
    from pathlib import Path

    import dataclasses

    from detect_pipeline.run import ServiceConfig, config_from_env

    root = Path(__file__).resolve().parents[2]
    field = {f.name: f.default for f in dataclasses.fields(ServiceConfig)}
    assert field["sub_min_height"] == 360
    assert config_from_env({}).sub_min_height == 360
    assert CameraWorker(CameraSpec("c", "c", "rtsp://m/c-sub"), _FakeSink()).sub_min_height == 360
    assert "DETECT_SUB_MIN_HEIGHT=${DETECT_SUB_MIN_HEIGHT:-360}" in (
        root / "docker-compose.yml").read_text(encoding="utf-8")
    assert re.search(r"^DETECT_SUB_MIN_HEIGHT=360$",
                     (root / ".env.example").read_text(encoding="utf-8"), re.M)
    assert re.search(r"^SUB_MIN_HEIGHT = 360$",
                     (root / "tools" / "acceptance.py").read_text(encoding="utf-8"), re.M)


def test_a_sub_stream_under_the_floor_moves_detection_to_the_main_stream(monkeypatch):
    """A 352x288 sub shows a person at 10 m as ~15 px: on 'auto' the worker
    detects on the main stream instead, says why in the metric, and runs no
    separate evidence source (detect and evidence are then one stream)."""
    import detect_pipeline.service as svc
    from detect_pipeline.metrics import metrics
    monkeypatch.setattr(svc, "probe_stream", _probe_for({"-sub": (352, 288, 7.0), "/cam-small?": (1920, 1080, 15.0)}))
    spec = CameraSpec("cam-small", "small", "rtsp://m/cam-small-sub?jwt=a",
                      evidence_url="rtsp://m/cam-small?jwt=b")
    w = CameraWorker(spec, _FakeSink(), sub_min_height=480)
    src, width, height = w._make_source()
    assert (width, height) == (1920, 1080) and w._detect_on_main
    assert metrics.value("tier0_detect_on_main", {"camera": "cam-small"}) == 4.0   # sub_too_small
    assert w._make_evidence(352, 288) is None, "detect and evidence are one stream now: no evidence source"


def test_a_tall_enough_sub_stream_stays_and_a_pinned_sub_is_never_moved(monkeypatch):
    import detect_pipeline.service as svc
    from detect_pipeline.metrics import metrics
    from detect_pipeline.tuning import parse_tuning
    monkeypatch.setattr(svc, "probe_stream", _probe_for({"-sub": (704, 576, 10.0), "/cam-ok?": (1920, 1080, 15.0)}))
    spec = CameraSpec("cam-ok", "ok", "rtsp://m/cam-ok-sub?jwt=a", evidence_url="rtsp://m/cam-ok?jwt=b")
    _, _, height = CameraWorker(spec, _FakeSink(), sub_min_height=480)._make_source()
    assert height == 576 and metrics.value("tier0_detect_on_main", {"camera": "cam-ok"}) == 0.0
    monkeypatch.setattr(svc, "probe_stream", _probe_for({"-sub": (352, 288, 7.0), "/cam-pin?": (1920, 1080, 15.0)}))
    pinned = CameraSpec("cam-pin", "pin", "rtsp://m/cam-pin-sub?jwt=a", evidence_url="rtsp://m/cam-pin?jwt=b",
                        tuning=parse_tuning({"detect_stream": "sub"}))
    _, _, height = CameraWorker(pinned, _FakeSink(), sub_min_height=480)._make_source()
    assert height == 288, "the operator pinned the sub: the floor does not move it"


def test_a_source_sized_from_the_stream_asks_for_the_size_again_after_a_drop(monkeypatch):
    """A camera whose resolution is changed while the service runs: the
    source was sized from a probe, so it is given the means to ask again
    (and ends itself when the answer differs — test_frame_source). A size
    that came from the camera listing is ours and is never asked about."""
    import detect_pipeline.service as svc
    sizes = {"/cam-rs?": (1114, 720, 15.0)}
    monkeypatch.setattr(svc, "probe_stream", _probe_for(sizes))
    spec = CameraSpec("cam-rs", "rs", "rtsp://m/cam-rs?jwt=a")
    src, width, height = CameraWorker(spec, _FakeSink())._make_source()
    assert (width, height) == (1114, 720)
    assert src._size_probe("rtsp://m/cam-rs?jwt=b") == (1114, 720)
    sizes["/cam-rs?"] = (1280, 720, 15.0)
    assert src._size_probe("rtsp://m/cam-rs?jwt=b") == (1280, 720)
    sizes.clear()
    assert src._size_probe("rtsp://m/cam-rs?jwt=b") is None      # camera not back yet

    listed = CameraSpec("cam-ls", "ls", "rtsp://m/cam-ls?jwt=a", width=640, height=360)
    src, _, _ = CameraWorker(listed, _FakeSink())._make_source()
    assert src._size_probe is None


def test_the_main_policy_detects_on_the_main_even_if_core_still_hands_the_sub(monkeypatch):
    import detect_pipeline.service as svc
    from detect_pipeline.metrics import metrics
    from detect_pipeline.tuning import parse_tuning
    monkeypatch.setattr(svc, "probe_stream", _probe_for({"-sub": (704, 576, 10.0), "/cam-main?": (1920, 1080, 15.0)}))
    spec = CameraSpec("cam-main", "main", "rtsp://m/cam-main-sub?jwt=a", evidence_url="rtsp://m/cam-main?jwt=b",
                      tuning=parse_tuning({"detect_stream": "main"}))
    _, _, height = CameraWorker(spec, _FakeSink(), sub_min_height=480)._make_source()
    assert height == 1080 and metrics.value("tier0_detect_on_main", {"camera": "cam-main"}) == 1.0   # policy


def test_manager_keeps_the_freshest_playback_url_per_camera_like_the_tap_urls():
    """The playback URL carries a rotating token like the tap URLs, so the
    manager hands workers a provider that reads the latest listing. The map
    was declared but never filled on the first deploy: every fetch failed
    with no_playback_url while the listing carried the URL."""
    spec = CameraSpec("a", "a", "rtsp://m/a-sub?jwt=1", evidence_url="rtsp://m/a?jwt=1",
                      playback_url="http://mediamtx:9996/get?path=a&jwt=1")
    prov = _FakeProvider([spec])
    mgr = WorkerManager(prov, _FakeSink(), worker_factory=_FakeWorker)
    mgr.reconcile()
    assert mgr.current_playback_url("a") == "http://mediamtx:9996/get?path=a&jwt=1"
    assert mgr.current_evidence_url("a") == "rtsp://m/a?jwt=1"
    prov.specs = [CameraSpec("a", "a", "rtsp://m/a-sub?jwt=2", evidence_url="rtsp://m/a?jwt=2",
                             playback_url="http://mediamtx:9996/get?path=a&jwt=2")]
    mgr.reconcile()
    assert mgr.current_playback_url("a").endswith("jwt=2"), "rotated token reaches the provider"
    prov.specs = []
    mgr.reconcile()
    assert mgr.current_playback_url("a") is None


def test_idle_keyframe_duplicates_are_not_drops_and_raise_no_warning(monkeypatch, caplog):
    """Same gappy source, but the camera is idling on keyframe-only decode:
    the gaps are the fps filter's fill copies the worker skipped, counted
    apart from drops, and the capacity warning stays quiet. On the Ventuno
    Q this read as a 28 % drop rate every idle minute (2026-11-09)."""
    import logging

    import detect_pipeline.motion as motion_mod
    import detect_pipeline.service as svc
    from detect_pipeline.metrics import metrics

    real_detect = motion_mod.MotionDetector.detect

    def fake_detect(self, luma):
        real_detect(self, luma)
        self.calibrating = False
        return [(80, 60, 160, 200)]

    monkeypatch.setattr(motion_mod.MotionDetector, "detect", fake_detect)
    monkeypatch.setattr(svc, "DROP_REPORT_WINDOW_S", 0.0)

    class _Idle:
        mode = svc.AdaptiveDecode.IDLE
        skip = "nokey"

        def observe(self, result, now=None):
            return False

    cam = "cam-idle-gappy"
    dropped_before = metrics.value("tier0_frames_dropped_total", {"camera": cam})
    dups_before = metrics.value("tier0_frames_idle_duplicates_total", {"camera": cam})
    sink = _FakeSink()
    worker = CameraWorker(_spec(cam), sink, detector=_MotionAllDetector(), frame_source=_GappySource())
    worker._make_adaptive = lambda: _Idle()
    with caplog.at_level(logging.WARNING, logger="detect_pipeline.service"):
        worker.start()
        for _ in range(100):
            if len(sink.events) >= 6:
                break
            time.sleep(0.02)
        worker.stop()
    assert metrics.value("tier0_frames_dropped_total", {"camera": cam}) - dropped_before == 0
    assert metrics.value("tier0_frames_idle_duplicates_total", {"camera": cam}) - dups_before == 3
    assert "exceeds this box's capacity" not in caplog.text


def test_a_camera_held_awake_never_idles_and_a_lease_change_restarts_it():
    """stay_active: no adaptive decode (no idle), and the lease starting or
    ending is a baked spec change (the worker restarts, starting active)."""
    awake = CameraWorker(_spec("cam9", stay_active=True), _FakeSink(),
                         detector=_MotionAllDetector(), decode_idle="nokey")
    assert awake._make_adaptive() is None
    normal = CameraWorker(_spec("cam9"), _FakeSink(), detector=_MotionAllDetector(),
                          decode_idle="nokey")
    assert normal._make_adaptive() is not None
    assert (WorkerManager._baked(_spec("cam9", stay_active=True))
            != WorkerManager._baked(_spec("cam9")))


def test_the_size_question_after_a_drop_waits_three_seconds_not_ten(monkeypatch):
    """Asked before every respawn while a camera is away, so it must not
    double the retry time the way the stream's own timeout did."""
    import detect_pipeline.service as svc
    seen = {}

    def probe(url, **kw):
        seen.update(kw)
        return (1280, 720, 15.0)

    monkeypatch.setattr(svc, "probe_stream", probe)
    worker = CameraWorker(CameraSpec("cam-t", "t", "rtsp://m/cam-t?jwt=a"), _FakeSink())
    assert worker._probe_size("rtsp://m/cam-t?jwt=a") == (1280, 720)
    assert seen == {"timeout": 6.0, "rtsp_timeout_s": 3.0}


def test_the_manager_reports_the_analysed_camera_count_when_it_changes():
    told = []
    cams = [CameraSpec("a", "a", "rtsp://m/a"), CameraSpec("b", "b", "rtsp://m/b", analyze=False)]
    provider = type("P", (), {"list_cameras": lambda self: list(cams)})()
    worker = type("W", (), {"start": lambda s: None, "stop": lambda s, timeout=5.0: True,
                            "is_alive": lambda s: True, "join": lambda s, timeout=None: None})
    mgr = WorkerManager(provider, _FakeSink(), worker_factory=lambda spec, sink: worker(),
                        on_fleet_size=told.append)
    mgr.reconcile(); mgr.reconcile()                 # noqa: E702
    assert told == [1]
    cams.append(CameraSpec("c", "c", "rtsp://m/c"))
    mgr.reconcile()
    assert told == [1, 2]

    def boom(_n):
        raise RuntimeError("advice failed")

    WorkerManager(provider, _FakeSink(), worker_factory=lambda spec, sink: worker(),
                  on_fleet_size=boom).reconcile()    # must not raise
