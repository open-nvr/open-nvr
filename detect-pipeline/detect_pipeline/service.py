# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
The Tier-0 service: one worker per camera, reconciled against OpenNVR's camera
list, publishing detections to the existing inference event bus.

This is an **additive consumer** — it subscribes to streams MediaMTX already
republishes and emits to the NATS subjects adapters already use. It changes
nothing about how cameras are ingested, recorded, or served.

Everything external is an injected interface so the core logic is unit-testable
without OpenNVR, NATS, or ffmpeg:

* :class:`CameraProvider` — where the camera list comes from (HTTP endpoint).
* :class:`ResultSink` — where detections go (NATS).
* the worker factory — so tests use fakes instead of spawning ffmpeg threads.

Enablement: **on by default**, globally disable-able via ``enabled=False``
(wired to ``DETECT_PIPELINE_ENABLED``); a camera with ``analyze=False`` is
skipped, so per-camera opt-out works without touching the rest.
"""
from __future__ import annotations

import logging
import os
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Protocol

from .detector import DetectorAdapter, DetectorPool, StubDetector
from .frame_source import FrameSource, probe_stream, redact_url
from .dispatch import dispatch_escalations, follow_up_faces
from .gate import Gate
from .ffmpeg_presets import DEFAULT_RTSP_TIMEOUT_S, HwAccel, resolve_hwaccel
from .metrics import (
    detector_backend_phrase,
    metrics as _metrics,
    record_evidence,
    record_frame,
    record_gate,
    record_arrival_fps,
    record_processing_fps,
    record_decode_config,
    record_mainstream_fallback,
    record_detect_stream,
    record_playback_evidence,
    record_published,
    record_sink_error,
    record_frames_dropped,
    record_load_window,
    record_frames_idle_duplicates,
    record_worker_restart,
    record_worker_state,
    record_worker_straggler,
    forget_camera,
)
from .masks import ObjectMask, ObjectMaskFilter, Polygon
from .motion import MotionConfig, MotionDetector
from .tuning import ObjectSizeFilter, Tuning
from .pipeline import DetectPipeline, FrameResult, RegionBudgetController
from .tracking import TrackConfig, Tracker

log = logging.getLogger("detect_pipeline.service")

# Labels Tier-0 TRACKS by default (#track-explosion). yolov8n predicts all 80
# COCO classes, but an NVR only cares about a handful — and every tracked
# phantom ("kite" on a wall of wires) is a standing per-frame re-verify cost.
# Frigate ships `person`-only for the same reason; we default a little wider.
# Override with DETECT_LABELS (comma-separated); "all" tracks everything.
DEFAULT_TRACK_LABELS = "person,car,truck,bus,motorcycle,bicycle,cat,dog"


def _env_int(name: str, default: int) -> int:
    import os as _os
    raw = (_os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        log.warning("%s=%r is not an integer; using %d", name, raw, default)
        return default


def _env_float(name: str, default: float) -> float:
    import os as _os
    raw = (_os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        log.warning("%s=%r is not a number; using %s", name, raw, default)
        return default


def _env_bool(name: str, default: bool) -> bool:
    import os as _os
    raw = (_os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    log.warning("%s=%r is not a boolean; using %s", name, raw, default)
    return default


def motion_config_from_env() -> "MotionConfig":
    """#373: the MotionConfig fields, operator-tunable at last. Before
    this, the worker constructed the motion gate from hardcoded defaults
    with no env plumbing — a camera whose scene never calibrated could
    not be tuned or un-gated without a code change. Factored out (and
    module-level) so tests pin the env-var names to the fields."""
    return MotionConfig(
        enabled=_env_bool("DETECT_MOTION_ENABLED", True),
        threshold=_env_int("DETECT_MOTION_THRESHOLD", 30),
        contour_area=_env_int("DETECT_MOTION_CONTOUR_AREA", 10),
        frame_alpha=_env_float("DETECT_MOTION_FRAME_ALPHA", 0.01),
        lightning_threshold=_env_float(
            "DETECT_MOTION_LIGHTNING_THRESHOLD", 0.8),
        calibration_max_frames=_env_int(
            "DETECT_MOTION_CALIBRATION_MAX_FRAMES", 150),
        calibration_max_forced_exits=_env_int(
            "DETECT_MOTION_MAX_FORCED_EXITS", 2),
    )


def _env_labels(name: str, default_csv: str) -> frozenset[str] | None:
    """Parse a comma-separated label allowlist; "all"/"*" → None (no filter)."""
    import os as _os
    raw = (_os.environ.get(name) or "").strip() or default_csv
    if raw.lower() in ("all", "*"):
        return None
    labels = frozenset(p.strip().lower() for p in raw.split(",") if p.strip())
    return labels or None


@dataclass(frozen=True)
class CameraSpec:
    """One camera to analyze, as returned by the provider."""

    camera_id: str
    name: str
    substream_url: str            # rtsp(s):// (creds inline) or MediaMTX republish
    analyze: bool = True
    width: int | None = None      # if the provider knows it; else we ffprobe
    height: int | None = None
    fps: int = 5
    # Per-camera decode backend, if the discovery endpoint ever declares one.
    # None = not declared → the service-wide DETECT_HWACCEL applies. It
    # defaulted to "cpu", which was indistinguishable from "core said cpu"
    # and silently pinned every camera to software decode.
    hwaccel: str | None = None
    # Per-camera label set from the camera's ``object_detection`` assignment
    # ("camera 4 wants person + truck"). None = no per-camera declaration →
    # the global DETECT_LABELS applies, exactly as before assignments
    # existed. Set by the provider from the internal endpoint's
    # ``assignments`` field; a change restarts the worker on the next
    # reconcile tick (see WorkerManager.reconcile).
    labels: frozenset[str] | None = None
    # Core's numeric Camera.id (from the endpoint's ``open_nvr_camera_id``).
    # camera_id above is the string handle ("cam1") used in topics/metrics —
    # core's events store keys on this numeric id instead. Appended LAST so
    # existing positional constructions keep their meaning.
    nvr_camera_id: int | None = None
    # The camera's assigned skill set (lowercased), from the assignment
    # table's projection. Activates per-camera Tier-1 routes (RFC-0002
    # Phase 4: license_plate_recognition adds the plate route). None =
    # nothing declared. In _baked, so an assignment change restarts the
    # worker on the next reconcile tick like a label change does.
    skills: frozenset[str] | None = None
    # ``(skill, adapter)`` pairs the camera's claims name (the face route
    # asks the claiming app's adapter). Baked like skills: a claim change
    # restarts the worker with the new route.
    skill_adapters: frozenset[tuple[str, str]] | None = None
    # Labels the camera's app picks ADD to its tracked set (from each
    # app's manifest ``tier0_labels``, projected onto the pick's entry by
    # core). Kept apart from ``labels`` because that field's None means
    # "the global set", and the union has to be taken against the real
    # global set — see allowed_labels_for. In _baked like the others, so
    # an app being picked for a camera restarts its worker with the
    # wider set on the next reconcile tick.
    extra_labels: frozenset[str] | None = None
    # The camera's MAIN stream, offered by core only when ``substream_url``
    # is the SUB tap (see evidence.py): where full-resolution evidence is
    # cut from while detection runs on the sub. None = detection and
    # evidence share one stream (no sub, or core predates the field).
    # Volatile like substream_url (its JWT rotates), so the manager keeps
    # the freshest one aside and bakes only its presence.
    evidence_url: str | None = None
    # MediaMTX playback ``/get?path=…&jwt=…`` for the main stream, offered
    # beside evidence_url: evidence of the same moment fetched from the
    # recording after the fact (playback.py). Volatile like the URLs
    # above (its token rotates); only its presence is baked.
    playback_url: str | None = None
    # The operator's masks for this camera (masks.py), normalised polygons
    # from core's ``motion_masks`` / ``object_masks`` fields. Tuples, so the
    # spec stays hashable and a redrawn mask is a spec change: the worker
    # restarts on the next reconcile tick with the new mask rasterised.
    motion_masks: tuple[Polygon, ...] = ()
    object_masks: tuple[ObjectMask, ...] = ()
    # This camera's overrides of the global DETECT_* knobs (tuning.py):
    # analysis rate, motion gate, spawn score, stationary interval and
    # per-label object filters. Tuning() = inherit everything. Hashable,
    # so a change restarts the worker on the next reconcile tick.
    tuning: Tuning = Tuning()
    # An app holds a stay-active lease on this camera (core's listing
    # ``stay_active``; Attendly while a class runs): no idle decode, and
    # people the face route has not named yet keep being tried on fresh
    # crops (dispatch.FACE_RETRY_EVERY_S). Baked, so the lease starting
    # or ending restarts the worker on the next reconcile tick — which
    # starts ACTIVE anyway.
    stay_active: bool = False


def _tap_kind(url: str | None) -> str:
    """``"sub"`` for a MediaMTX ``-sub`` tap, else ``"main"`` — the part of
    a stream URL that means something, with its rotating token left out."""
    path = (url or "").split("?", 1)[0].rstrip("/")
    return "sub" if path.endswith("-sub") else "main"


def hwaccel_for(spec: "CameraSpec", default: str) -> str:
    """The decode backend THIS camera should use.

    Same precedence as ``allowed_labels_for``: a per-camera declaration wins
    when present, otherwise the service-wide setting. Hardware decode is a
    property of the HOST, so the service-wide value is the one that normally
    applies — it just never used to reach here.
    """
    return spec.hwaccel or default


def allowed_labels_for(spec: "CameraSpec") -> frozenset[str] | None:
    """The label allowlist THIS camera's pipeline should run with.

    The camera's ``object_detection`` assignment wins when declared; else
    the global env (DETECT_LABELS, defaulting to the curated track set).
    On top of EITHER, the classes the camera's app picks asked for
    (``extra_labels``) are added — an operator narrowing to "person"
    still gets the bag the abandoned-object app needs, and the app still
    sees it. A global "all" (None) already tracks everything, so there
    is nothing to add. Factored out of the worker so the precedence is
    testable without opening a stream."""
    base = spec.labels if spec.labels is not None else _env_labels(
        "DETECT_LABELS", DEFAULT_TRACK_LABELS)
    if base is None or not spec.extra_labels:
        return base
    return base | spec.extra_labels


class CameraProvider(Protocol):
    def list_cameras(self) -> list[CameraSpec] | None:
        """The desired camera set; None = discovery failed (keep current)."""
        ...


class ResultSink(Protocol):
    def publish(self, camera_id: str, result: FrameResult, frame) -> bool:
        """Return True iff an event was actually published (not a no-op frame)."""
        ...


#: How far before the detect frame the guard's reference main frame is
#: taken (tracking.py _reference_sims): the scene without the subject,
#: for a moving one.
EVIDENCE_REF_BEFORE_S = 3.0

#: How often a worker reports frames the drain dropped while detection was
#: busy, and the share of decoded frames (dropped / (dropped + detected))
#: from which that report is a WARNING: a camera the box cannot serve is a
#: named warning, not a quiet success (#507).
DROP_REPORT_WINDOW_S = 60.0
DROP_WARN_SHARE = 0.25


class Worker(Protocol):
    """A per-camera worker handle (thread-backed in production, fake in tests).

    ``request_stop``/``join`` are optional: when a worker provides them the
    manager stops the fleet in two phases (signal everyone, then wait once).
    A worker with only the blocking ``stop`` still works — it is just stopped
    serially, which is fine for fakes and single cameras.
    """

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def is_alive(self) -> bool: ...


# How long the manager waits for the whole fleet to wind down. This is a
# budget for ALL workers together, not per worker: paying it serially is what
# turned a gate-mode toggle on 50 cameras into minutes of downtime.
STOP_TIMEOUT_S = 5.0


def _signal_stop(worker) -> None:
    """Phase 1 — tell a worker to stop without waiting for it."""
    request = getattr(worker, "request_stop", None)
    if request is not None:
        request()
    else:                       # legacy/fake worker: blocking stop is all it has
        worker.stop()


def _join_workers(workers: dict[str, Worker], timeout: float) -> list[str]:
    """Phase 2 — wait for signalled workers against ONE shared deadline.

    Returns the ids that did not exit in time.
    """
    deadline = time.monotonic() + timeout
    stragglers: list[str] = []
    for cid, worker in workers.items():
        join = getattr(worker, "join", None)
        if join is None:        # already stopped synchronously in phase 1
            continue
        if not join(max(0.0, deadline - time.monotonic())):
            stragglers.append(cid)
    return stragglers


# ── adaptive decode (Blue Iris-style "limit decoding unless required") ──

class AdaptiveDecode:
    """Per-camera decode-depth state machine.

    IDLE decodes with ``idle_skip`` (normally ``nokey`` — keyframes only, ~one
    frame per GOP) so a quiet scene costs almost nothing while motion is still
    watched at the keyframe rate. The FIRST motion box, live track, or
    calibration phase promotes to ACTIVE (the configured normal decode) by
    restarting the ffmpeg source; after ``idle_after`` seconds with no
    activity it demotes back. The restart is a reconnect to the LOCAL
    MediaMTX republish — sub-second — but promotion still costs one GOP of
    latency in the worst case (the event lands just after a keyframe), which
    is why this is opt-in rather than default.

    Pure logic — the worker owns the actual source restarts — so it unit-tests
    with a fake clock and hand-built results.
    """

    ACTIVE = "active"
    IDLE = "idle"

    def __init__(
        self,
        idle_skip: str,
        active_skip: str,
        idle_after: float = 60.0,
        *,
        _clock=time.monotonic,
    ) -> None:
        self.idle_skip = idle_skip
        self.active_skip = active_skip
        self.idle_after = max(1.0, float(idle_after))
        self._clock = _clock
        # Start ACTIVE: prove the full chain at boot and catch whatever is
        # already in front of the camera before the first quiet period.
        self.mode = self.ACTIVE
        self._last_activity = _clock()

    @property
    def skip(self) -> str:
        return self.idle_skip if self.mode == self.IDLE else self.active_skip

    def observe(self, result, now: float | None = None) -> bool:
        """Feed one FrameResult; returns True when the mode flipped (the
        caller must then rebuild its source with the new ``skip``)."""
        if now is None:
            now = self._clock()
        active = bool(
            getattr(result, "tracks", None)
            or getattr(result, "motion_boxes", None)
            or getattr(result, "calibrating", False)
        )
        if active:
            self._last_activity = now
            if self.mode == self.IDLE:
                self.mode = self.ACTIVE
                return True
            return False
        if self.mode == self.ACTIVE and now - self._last_activity >= self.idle_after:
            self.mode = self.IDLE
            return True
        return False


# ── the real per-camera worker ──────────────────────────────────────

class CameraWorker:
    """Runs the Tier-0 pipeline for one camera on a background thread."""

    def __init__(
        self,
        spec: CameraSpec,
        sink: ResultSink,
        *,
        detector: DetectorAdapter | None = None,
        model_size: int = 320,
        model_id: str | None = None,             # detector identity for benchmarking labels
        best_frames=None,                        # shared BestFrameStore (on-demand best frame)
        latest_frames=None,                      # shared LatestFrameStore (the newest decoded frame)
        device: str = "/dev/dri/renderD128",
        hwaccel: str = "cpu",             # service-wide DETECT_HWACCEL default
        decode_skip: str = "none",               # ffmpeg -skip_frame (decode-side CPU dial)
        decode_threads: int = 2,                 # ffmpeg decoder thread cap (0 = auto)
        fast_decode: bool = False,               # skip h264 loop filter (opt-in)
        rtsp_timeout_s: float = DEFAULT_RTSP_TIMEOUT_S,   # socket-I/O timeout
        url_provider=None,                       # freshest tap URL (its JWT rotates)
        start_delay: float = 0.0,                # stagger the first RTSP dial
        decode_idle: str = "",                   # idle skip mode ("" = adaptive off)
        decode_idle_after: float = 60.0,         # quiet seconds before idling
        frame_source=None,                       # injectable for tests
        gate: Gate | None = None,                # per-camera Tier-1 gate (PR B)
        gate_sink=None,                          # publishes gate decisions (audit)
        dispatcher=None,                         # Tier-1 dispatch (#10); shared, thread-safe
        router=None,                             # escalation → adapter routing
        visit_poster=None,                       # events store: post finished visits (RFC-0001 C1)
        attempt_poster=None,                     # multi-frame OCR: early plate attempts (shared)
        evidence_stream: str = "main",           # "main": crops from the main stream when core offers it; "detect": never
        evidence_fps: int = 5,                   # main-stream frames kept per second while active
        evidence_idle_after: float = 15.0,       # quiet seconds before the main decode stops
        evidence_max_skew_s: float = 0.35,       # a main frame further than this from the sub frame is refused
        evidence_decode: str = "nokey",          # "nokey": keyframes only while active (default); "full": every main frame
        evidence_nokey_max_gop_s: float = 2.0,   # nokey: measured GOP above this → this camera switches itself to full
        evidence_match_min: float = 0.5,         # a main crop must look this much like the detect crop (0 = no check)
        sub_min_height: int = 360,               # a shorter sub stream: 'auto' cameras detect on the main instead
        evidence_debug_dir: str | None = None,   # DETECT_EVIDENCE_DEBUG_DIR: dump every evidence attempt here
        playback_url_provider=None,              # freshest playback URL for this camera (its token rotates)
        evidence_playback: bool = True,          # fetch the moment's main frame from the recording (playback.py)
        evidence_hold_s: float = 6.0,            # how long a finished visit waits for its playback crop
        evidence_fetch_min_interval_s: float = 2.0,
        evidence_stamp_lead_s: float = 0.5,       # the sub path's stamp latency, calibrated per camera after
        evidence_url_provider=None,              # freshest main-tap URL (its JWT rotates)
        evidence_source_factory=None,            # injectable for tests: () -> source with stream()/close()
    ) -> None:
        self.spec = spec
        self.sink = sink
        self.evidence_stream = (evidence_stream or "main").strip().lower()
        self.evidence_fps = max(1, min(30, int(evidence_fps)))
        self.evidence_idle_after = evidence_idle_after
        self.evidence_max_skew_s = evidence_max_skew_s
        self.evidence_decode = (evidence_decode or "nokey").strip().lower()
        self.evidence_nokey_max_gop_s = max(0.0, float(evidence_nokey_max_gop_s or 0.0))
        self.evidence_match_min = max(0.0, min(1.0, float(evidence_match_min or 0.0)))
        self.sub_min_height = max(0, int(sub_min_height or 0))
        self.evidence_debug_dir = (evidence_debug_dir or "").strip() or None
        self.playback_url_provider = playback_url_provider
        self.evidence_playback = bool(evidence_playback)
        self.evidence_hold_s = max(0.0, float(evidence_hold_s or 0.0))
        self.evidence_fetch_min_interval_s = max(0.0, float(evidence_fetch_min_interval_s or 0.0))
        self.evidence_stamp_lead_s = float(evidence_stamp_lead_s)
        self._playback = None
        self._held: dict = {}                    # track id -> (visit, deadline mono)
        self._visits_patched = 0                 # held visits that got their recording crop
        self._results_late = 0                   # accepted results with no track and no held visit
        self._holds_expired = 0                  # held visits posted at the deadline without their crop
        self.evidence_url_provider = evidence_url_provider
        self._evidence_source_factory = evidence_source_factory
        self._evidence = None
        # Set when the sub tap could not be opened and the worker detects on
        # the main stream instead (see _make_source); no evidence source then.
        self._detect_on_main = False
        self.detector = detector or StubDetector()
        self.model_size = model_size
        self.model_id = model_id
        self.best_frames = best_frames
        self.latest_frames = latest_frames
        self.device = device
        self.hwaccel = hwaccel
        self.decode_skip = decode_skip
        self.decode_threads = decode_threads
        self.fast_decode = fast_decode
        self.rtsp_timeout_s = rtsp_timeout_s
        self.url_provider = url_provider
        self.start_delay = max(0.0, start_delay)
        self.decode_idle = decode_idle
        self.decode_idle_after = decode_idle_after
        self._frame_source = frame_source
        self.gate = gate
        self.gate_sink = gate_sink
        self.dispatcher = dispatcher
        # Per-camera routing: the shared base router plus whatever routes
        # this camera's assigned skills activate (identity when none —
        # unassigned cameras share the base). RFC-0002 Phase 4.
        from .dispatch import FaceFollowUp, OncePerTrack, router_for_skills
        self.router = router_for_skills(spec.skills, base=router,
                                        skill_adapters=spec.skill_adapters)
        self._dispatch_once = OncePerTrack()
        self._face_follow = FaceFollowUp()
        self.visit_poster = visit_poster
        self.attempt_poster = attempt_poster
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # The live source, so request_stop() can unblock the reader.
        self._src = None
        self._superseded = False

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name=f"tier0-{self.spec.camera_id}", daemon=True
        )
        self._thread.start()

    def request_stop(self) -> None:
        """Signal the worker to stop and unblock it — never waits.

        Split from the join so a manager stopping N cameras can signal them
        all first and then wait ONCE, instead of paying the timeout serially
        per camera. Closing the source is what makes the wait short: the
        thread is otherwise parked in a blocking read or the restart backoff
        and only notices the flag between frames.
        """
        self._stop.set()
        src = self._src
        if src is not None:
            close = getattr(src, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:  # pragma: no cover - defensive
                    log.debug("tier0 %s: error closing source",
                              self.spec.camera_id, exc_info=True)
        ev = self._evidence
        if ev is not None:
            try:
                ev.close()
            except Exception:  # pragma: no cover - defensive
                log.debug("tier0 %s: error closing the evidence source",
                          self.spec.camera_id, exc_info=True)

    def join(self, timeout: float) -> bool:
        """Wait up to ``timeout`` for the thread to exit; True if it did."""
        if self._thread is None:
            return True
        self._thread.join(timeout=max(0.0, timeout))
        return not self._thread.is_alive()

    def mark_superseded(self) -> None:
        """A replacement worker for this camera now owns the metrics.

        Without this, a worker that outlived its join would later write
        tier0_worker_up=0 and zero the gauge of the healthy replacement.
        """
        self._superseded = True

    def stop(self, timeout: float = 5.0) -> bool:
        self.request_stop()
        return self.join(timeout)

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _effective_hwaccel(self) -> HwAccel:
        """Resolve this camera's decode backend, degrading loudly if unusable.

        Announced per camera because the consequence is a ~6x CPU difference
        and it is otherwise invisible: core hands the pipeline the MAIN
        stream whenever hwaccel is configured (it assumes a GPU will absorb
        it), so silently falling back to software decode would leave the
        camera decoding full-resolution video on the CPU.
        """
        requested = hwaccel_for(self.spec, self.hwaccel)
        accel, downgrade = resolve_hwaccel(requested, device=self.device)
        if downgrade:
            log.warning(
                "tier0 %s: hwaccel %r unusable — falling back to CPU decode: %s",
                self.spec.camera_id, requested, downgrade,
            )
        elif accel is HwAccel.QUALCOMM:
            # Only a couple of streams get the board's decoder; the frame
            # source says which, when it opens.
            pass
        elif accel is not HwAccel.CPU:
            log.info(
                "tier0 %s: hardware decode via %s (%s)",
                self.spec.camera_id, accel.value, self.device,
            )
        return accel

    def _make_source(self, decode_skip: str | None = None):
        if self._frame_source is not None:
            return self._frame_source, self._frame_source.width, self._frame_source.height
        w, h = self.spec.width, self.spec.height
        # The size came from the camera listing, not from the stream: the
        # decoder scales to it, so the stream's own size cannot outdate it.
        size_from_stream = not (w and h)
        url = self.spec.substream_url
        policy = self.spec.tuning.detect_stream or "auto"
        reason = ""
        if policy == "main" and self.spec.evidence_url and _tap_kind(url) == "sub":
            # The operator chose the main stream for this camera. Core
            # normally hands the main tap for that policy; this is the
            # belt to that brace for a listing that still carries the sub.
            url = self.spec.evidence_url
            self._detect_on_main = True
            reason = "policy"
        if not (w and h):
            probed = probe_stream(url)
            if probed is None and self.spec.evidence_url and not self._detect_on_main:
                # The sub tap is dead but core also handed us the main one.
                # Detect on the main stream rather than on nothing: a
                # camera with a stored substream URL MediaMTX cannot serve
                # (the path not provisioned yet, the camera's second stream
                # disabled) used to retry the sub every tick and go dark.
                # Costlier, but visible — the warning names it, and the
                # evidence source is skipped (detect and evidence are then
                # the same stream).
                probed = probe_stream(self.spec.evidence_url)
                if probed is not None:
                    log.warning(
                        "tier0 %s: the substream tap is not reachable — detecting "
                        "on the MAIN stream instead (full-res decode; check the "
                        "camera's substream URL and the %s-sub MediaMTX path)",
                        self.spec.camera_id, redact_url(url).split("?")[0].rsplit("/", 1)[-1],
                    )
                    url = self.spec.evidence_url
                    self._detect_on_main = True
                    reason = "sub_unreachable"
            if probed is None:
                raise RuntimeError(f"could not probe {self.spec.camera_id} stream")
            w, h, _fps = probed
            if (policy == "auto" and not self._detect_on_main and _tap_kind(url) == "sub"
                    and self.spec.evidence_url and self.sub_min_height and h < self.sub_min_height):
                # The sub stream is too small for the detector to see a
                # person at mid-distance (a 352x288 "D1/CIF" sub shows one
                # as ~15 px). Detect on the main stream instead — costlier,
                # named in the log and the metric — unless the operator
                # pins this camera to 'sub'.
                main = probe_stream(self.spec.evidence_url)
                if main is not None:
                    log.warning(
                        "tier0 %s: the sub stream is %dx%d, under the %d px floor for "
                        "detection — detecting on the MAIN stream (%dx%d, full-res "
                        "decode, several times the CPU of the sub stream). Raise the "
                        "camera's sub stream resolution, or set this camera's detect "
                        "stream to 'sub' to use it anyway, or lower the floor for "
                        "every camera with DETECT_SUB_MIN_HEIGHT (now %d) in .env.",
                        self.spec.camera_id, w, h, self.sub_min_height, main[0], main[1],
                        self.sub_min_height,
                    )
                    url = self.spec.evidence_url
                    self._detect_on_main = True
                    reason = "sub_too_small"
                    w, h, _fps = main
        on_main = self._detect_on_main or _tap_kind(url) == "main"
        if on_main and not reason:
            reason = "policy" if policy == "main" else "no_substream"
        record_detect_stream(self.spec.camera_id, "main" if on_main else "sub", reason)
        src = FrameSource(
            url, width=w, height=h, fps=self.spec.fps,
            hwaccel=self._effective_hwaccel(), device=self.device,
            decode_skip=self.decode_skip if decode_skip is None else decode_skip,
            decode_threads=self.decode_threads,
            fast_decode=self.fast_decode,
            rtsp_timeout_s=self.rtsp_timeout_s,
            url_provider=(self.evidence_url_provider if self._detect_on_main
                          else self.url_provider),
            size_probe=self._probe_size if size_from_stream else None,
        )
        return src, w, h

    #: How long the question after a drop may wait on the network. Short on
    #: purpose: it is asked before every respawn while a camera is away, and
    #: at the stream's own 10 s timeout a powered-off camera took twice as
    #: long per retry (measured on a Ventuno Q, 2026-12-16). A probe that
    #: runs out of time decides nothing and is asked again.
    SIZE_PROBE_TIMEOUT_S = 3.0

    def _probe_size(self, url: str) -> tuple[int, int] | None:
        """The stream's size now, for a source that asks after a drop
        (FrameSource._stream_resized). None when it cannot be read."""
        probed = probe_stream(
            url, timeout=self.SIZE_PROBE_TIMEOUT_S * 2,
            rtsp_timeout_s=self.SIZE_PROBE_TIMEOUT_S,
        )
        if probed is None:
            return None
        return probed[0], probed[1]

    #: Keyframe-only evidence yields one main frame per GOP (1–4 s on most
    #: cameras), so the skew window must be at least half a typical GOP or
    #: every lookup would be refused and the mode would silently equal
    #: "detect". The operator's DETECT_EVIDENCE_MAX_SKEW_S still wins when
    #: it is wider.
    NOKEY_MIN_SKEW_S = 2.0

    @property
    def _evidence_nokey(self) -> bool:
        return self.evidence_decode == "nokey"

    def _evidence_skew(self) -> float:
        if self._evidence_nokey:
            return max(float(self.evidence_max_skew_s), self.NOKEY_MIN_SKEW_S)
        return float(self.evidence_max_skew_s)

    def _make_playback(self, evidence):
        """Evidence from the recording for this camera (playback.py), when
        core offered a playback URL and the dial is on; None otherwise."""
        if not self.evidence_playback or self._detect_on_main:
            return None
        if not (self.spec.playback_url or self.playback_url_provider):
            return None
        from .playback import PlaybackEvidence

        provider = self.playback_url_provider or (lambda: self.spec.playback_url)
        gop = (lambda: evidence.gop_s) if evidence is not None else None
        self._playback = PlaybackEvidence(
            self.spec.camera_id, provider, match_min=self.evidence_match_min,
            gop_s=gop, min_interval_s=self.evidence_fetch_min_interval_s,
            stamp_lead_s=self.evidence_stamp_lead_s)
        log.info("tier0 %s: evidence of the moment from the recording (playback), "
                 "min %.1fs between fetches, visits held up to %.1fs",
                 self.spec.camera_id, self.evidence_fetch_min_interval_s, self.evidence_hold_s)
        return self._playback

    def _drain_playback(self, tracker, now_mono: float) -> None:
        """Results from the recording: a live track takes its crop; a held
        visit is patched and posted; held visits past their deadline go as
        they are."""
        pb = self._playback
        if pb is None:
            return
        for res in pb.results():
            tracker.note_playback_result(res)
            if tracker.apply_evidence_result(res):
                continue
            held = self._held.pop(res.track_id, None)
            if held is None:
                if res.outcome == "accepted":
                    self._results_late += 1      # the visit went before its crop arrived
                continue
            visit, _deadline = held
            if res.outcome == "accepted" and res.crop is not None:
                self._visits_patched += 1
            self._post_visit(self._patch_visit(visit, res))
        for tid, (visit, deadline) in list(self._held.items()):
            if now_mono >= deadline or not pb.pending_for(tid):
                self._held.pop(tid, None)
                if now_mono >= deadline:
                    self._holds_expired += 1
                self._post_visit(visit)

    @staticmethod
    def _patch_visit(visit, res):
        """The visit with the recording's crop (and scene) when the result
        was accepted; unchanged otherwise."""
        if res.outcome != "accepted" or res.crop is None:
            return visit
        try:
            from dataclasses import replace
            from .bestframe import _encode_jpeg, encode_scene_jpeg
            jpeg = _encode_jpeg(res.crop)
            scene = encode_scene_jpeg(res.frame) if res.frame is not None else visit.scene_jpeg
            if not jpeg:
                return visit
            return replace(visit, jpeg=jpeg, scene_jpeg=scene or visit.scene_jpeg,
                           evidence_source="playback", evidence_skew_s=res.skew_s)
        except Exception:
            return visit

    def _post_visit(self, visit) -> None:
        if self.visit_poster is not None:
            self.visit_poster.submit(visit)

    def _offer_visit(self, visit, now_mono: float) -> None:
        """A finished visit: posted now, or held for its pending playback crop."""
        pb = self._playback
        try:
            tid = int(visit.track_id)
        except (TypeError, ValueError):
            tid = None
        if pb is not None and tid is not None and self.evidence_hold_s > 0 and pb.pending_for(tid):
            self._held[tid] = (visit, now_mono + self.evidence_hold_s)
            return
        self._post_visit(visit)

    def _make_evidence(self, sub_w: int, sub_h: int):
        """The main-stream evidence source for this camera, or None.

        Built only when core offered a main URL beside the sub tap and the
        operator left DETECT_EVIDENCE_STREAM at ``main``. The main stream is
        probed once here, which is also the check that it IS bigger than
        the detect stream: a main no larger than the sub would cost a second
        decode for nothing.
        """
        from .evidence import EvidenceSource

        url = self.spec.evidence_url
        if self.evidence_stream != "main" or not url or self._detect_on_main:
            return None
        if self._evidence_source_factory is not None:
            return EvidenceSource(
                self.spec.camera_id, self._evidence_source_factory,
                idle_after=self.evidence_idle_after,
                max_skew_s=self._evidence_skew(),
                keyframes_only=self._evidence_nokey,
                max_gop_s=self.evidence_nokey_max_gop_s,
                full_factory=self._evidence_source_factory,
                full_max_skew_s=float(self.evidence_max_skew_s),
            )
        probed = probe_stream(url)
        if probed is None:
            log.warning("tier0 %s: could not probe the main stream for evidence — "
                        "evidence stays on the detect stream", self.spec.camera_id)
            return None
        mw, mh, _fps = probed
        if (mw or 0) * (mh or 0) <= (sub_w or 0) * (sub_h or 0):
            log.info("tier0 %s: main stream (%dx%d) is no bigger than the detect "
                     "stream (%dx%d) — evidence stays on the detect stream",
                     self.spec.camera_id, mw, mh, sub_w, sub_h)
            return None
        hwaccel = self._effective_hwaccel()

        nokey = self._evidence_nokey

        def factory(_self=self, _w=mw, _h=mh, _hw=hwaccel, _nokey=nokey):
            # Keyframes only: the decoder skips everything but I-frames
            # (the ~10x cheaper decode measured for adaptive idle), and
            # the fps filter is left out (fps=0) because it would fill the
            # rate with DUPLICATES of each keyframe, stamped on arrival —
            # a seconds-old picture passing the skew check as fresh.
            return FrameSource(
                _self.evidence_url_provider() if _self.evidence_url_provider else _self.spec.evidence_url,
                width=_w, height=_h, fps=0 if _nokey else _self.evidence_fps,
                hwaccel=_hw, device=_self.device,
                decode_skip="nokey" if _nokey else _self.decode_skip,
                decode_threads=_self.decode_threads,
                fast_decode=_self.fast_decode,
                rtsp_timeout_s=_self.rtsp_timeout_s,
                url_provider=_self.evidence_url_provider,
            )

        # What keyframe-only mode falls back to when the camera's GOP turns
        # out too long for a keyframe crop to be of the same moment (the
        # source measures it — see EvidenceSource): the full-rate decode,
        # with the operator's (tight) skew window back in force.
        def full_factory(_factory=factory):
            return _factory(_nokey=False)

        skew = self._evidence_skew()
        if nokey:
            log.info("tier0 %s: evidence from the main stream's KEYFRAMES only "
                     "(%dx%d, idle after %.0fs, crops up to %.1fs from the detect "
                     "frame) — detecting on the %dx%d sub",
                     self.spec.camera_id, mw, mh, self.evidence_idle_after, skew,
                     sub_w, sub_h)
        else:
            log.info("tier0 %s: evidence from the main stream (%dx%d, %d fps while "
                     "active, idle after %.0fs) — detecting on the %dx%d sub",
                     self.spec.camera_id, mw, mh, self.evidence_fps,
                     self.evidence_idle_after, sub_w, sub_h)
        return EvidenceSource(
            self.spec.camera_id, factory,
            idle_after=self.evidence_idle_after,
            max_skew_s=skew,
            keyframes_only=nokey,
            max_gop_s=self.evidence_nokey_max_gop_s,
            full_factory=full_factory,
            full_max_skew_s=float(self.evidence_max_skew_s),
        )

    def _run(self) -> None:
        # Stagger the opening dial. A reconcile tick starts every new worker
        # at once, and each one ffprobes then spawns ffmpeg — so a fleet
        # coming up (or recovering together after a MediaMTX restart) hits it
        # with N simultaneous RTSP session setups. Interruptible: a stop
        # during the stagger returns immediately rather than waiting it out.
        if self.start_delay > 0 and self._stop.wait(self.start_delay):
            # Same guard the teardown path uses: a worker stopped during its
            # stagger may already have been replaced (the fleet stop shares
            # ONE deadline, so a late waker is marked superseded), and writing
            # DOWN here would zero the gauge its replacement just set — the
            # camera would then read down for good, since UP is only written
            # once at start.
            if not self._superseded:
                record_worker_state(
                    self.spec.camera_id, False, target_fps=self.spec.fps
                )
            return
        try:
            src, w, h = self._make_source()
            self._src = src
            # Settle the decode backend before anything reports it (on the
            # Qualcomm backend the source may decline the hardware).
            prepare = getattr(src, "prepare", None)
            if callable(prepare):
                prepare()
            # request_stop() reads self._src to close the source. Between the
            # stagger returning and this assignment it is still None, so a stop
            # arriving in that window closed NOTHING and left _closing False:
            # the worker went on to dial RTSP and, on a dead camera, kept
            # respawning ffmpeg for a minute or more AFTER being told to stop —
            # while the manager had already timed out and started its
            # replacement. Re-check now that the source is reachable; the flag
            # is set before _src is read, so one of the two orderings always
            # catches it.
            if self._stop.is_set():
                src.close()
                if not self._superseded:
                    record_worker_state(
                        self.spec.camera_id, False, target_fps=self.spec.fps
                    )
                return
        except Exception as exc:
            # Emit the DOWN gauge before bailing. Returning here used to skip
            # record_worker_state entirely, so a camera that never opens had
            # no tier0_worker_up series at all — not even 0 — and reconcile
            # silently re-attempted it every tick with nothing but a log line
            # to show for it. An absent series can't alert; a 0 can.
            record_worker_state(self.spec.camera_id, False, target_fps=self.spec.fps)
            # A camera that is simply unreachable — powered off, unplugged,
            # rebooting — is normal operation, not a code fault. ffprobe has
            # already logged WHY at warning level, so a full traceback every
            # reconcile tick just buries that reason and reads like a crash.
            # Anything unexpected still gets its stack.
            if isinstance(exc, RuntimeError) and "could not probe" in str(exc):
                log.warning(
                    "tier0 %s: source unavailable (%s) — retrying next tick",
                    self.spec.camera_id, exc,
                )
            else:
                log.exception("tier0 %s: could not open source", self.spec.camera_id)
            return
        # Substream guard: Tier-0 is designed to decode a LOW-RES substream.
        # Decoding a high-res main stream (no substream configured for this
        # camera) is the expensive path — the difference between ~0.3 and ~2
        # CPU cores. Say so loudly and expose it as a gauge so the panel and
        # the README's "why is my CPU high" section can point at it.
        mainstream = (w or 0) * (h or 0) > 1280 * 720
        record_mainstream_fallback(self.spec.camera_id, mainstream)
        # Publish the decode dials this camera actually opened with. Emitted
        # HERE — after the source opened — so the hwaccel label carries the
        # EFFECTIVE backend (resolve_hwaccel may have downgraded to CPU),
        # which is the discrepancy the metric exists to surface.
        record_decode_config(
            self.spec.camera_id,
            skip=self.decode_skip,
            threads=self.decode_threads,
            fast=self.fast_decode,
            hwaccel=getattr(getattr(src, "hwaccel", None), "value", None)
            or self._effective_hwaccel().value,
            idle=self.decode_idle,
        )
        if mainstream:
            log.warning(
                "tier0 %s: decoding a %dx%d stream — this looks like a MAIN "
                "stream (no substream configured). Configure the camera's "
                "substream to cut Tier-0's CPU cost by ~5x "
                "(see detect-pipeline/README.md).",
                self.spec.camera_id, w, h,
            )
        from .events_poster import VisitLifecycle
        lifecycle = VisitLifecycle(
            self.spec.camera_id, nvr_camera_id=self.spec.nvr_camera_id
        )
        # Multi-frame OCR: candidates + early attempts, only on cameras
        # whose assignments include the LPR skill (everyone else pays
        # nothing). See platecands.py / plate_attempts.py.
        lpr_camera = bool(
            self.spec.skills and "license_plate_recognition" in self.spec.skills
        )
        early_attempts = None
        if lpr_camera and self.attempt_poster is not None:
            from .plate_attempts import EarlyPlateAttempts
            early_attempts = EarlyPlateAttempts(
                self.attempt_poster, self.spec.camera_id,
                nvr_camera_id=self.spec.nvr_camera_id,
                max_attempts=_env_int("DETECT_PLATE_EARLY_ATTEMPTS", 2),
            )
            log.info("tier0 %s: multi-frame plate OCR active "
                     "(candidates=%d, early attempts=%d)",
                     self.spec.camera_id,
                     _env_int("DETECT_PLATE_CANDIDATES", 4),
                     _env_int("DETECT_PLATE_EARLY_ATTEMPTS", 2))
        tuning = self.spec.tuning
        if not tuning.is_default:
            log.info("tier0 %s: per-camera tuning: %s", self.spec.camera_id,
                     tuning.describe())
        motion = MotionDetector(
            (h, w), tuning.motion_config(motion_config_from_env()),
            label=self.spec.camera_id, mask=self.spec.motion_masks,
        )
        if self.spec.motion_masks:
            log.info("tier0 %s: motion mask active — %d polygon(s) blind %.0f%% "
                     "of the motion image", self.spec.camera_id,
                     len(self.spec.motion_masks), motion.masked_fraction * 100)
        object_mask = None
        if self.spec.object_masks:
            object_mask = ObjectMaskFilter(self.spec.object_masks, (h, w))
            log.info("tier0 %s: object mask active — %d polygon(s); detections "
                     "standing inside are dropped (tier0_object_masked_total)",
                     self.spec.camera_id, len(self.spec.object_masks))
        tracker = Tracker((h, w), TrackConfig(
            fps=self.spec.fps,
            max_tracks=_env_int("DETECT_MAX_TRACKS", 50),
            coast_ttl_seconds=float(_env_int("DETECT_TRACK_TTL", 300)),
            min_spawn_score=(
                tuning.min_spawn_score if tuning.min_spawn_score is not None
                else _env_float("DETECT_MIN_SPAWN_SCORE", 0.5)),
            # The field switch back to the greedy distance matcher: a
            # camera whose visits get worse under motion prediction can
            # say so in .env without a redeploy.
            motion=_env_bool("DETECT_TRACK_MOTION", True),
        ))
        # Evidence/candidate crop margin, clamped to something sane: 0
        # is the bare box, 2 is a crop five times the box on each axis.
        tracker.crop_margin = max(0.0, min(2.0, _env_float(
            "DETECT_CROP_MARGIN", 0.25)))
        # Best-frame blur veto: a candidate sharper than this fraction of
        # the current best's sharpness may still replace it; 0 = off.
        tracker.blur_veto = max(0.0, min(1.0, _env_float(
            "DETECT_BEST_FRAME_BLUR_VETO", 0.5)))
        if lpr_camera:
            tracker.retain_plate_candidates = True
            tracker.plate_candidates_max = _env_int("DETECT_PLATE_CANDIDATES", 4)
            tracker.plate_candidates_gap_s = _env_float(
                "DETECT_PLATE_CANDIDATE_GAP_S", 0.75)
        # Main-stream evidence: the tracker asks the source for the main
        # frame nearest to each detect frame it picks a best crop on.
        evidence = None
        try:
            evidence = self._make_evidence(w, h)
        except Exception:
            log.warning("tier0 %s: evidence source unavailable — evidence stays "
                        "on the detect stream", self.spec.camera_id, exc_info=True)
        self._evidence = evidence
        if evidence is not None:
            tracker.evidence = evidence.nearest
            tracker.evidence_match_min = self.evidence_match_min
            # The scene a few seconds before the detect frame, for the
            # guard's reference measurement (tracking.py _reference_sims).
            tracker.evidence_ref = (lambda ts, _e=evidence:
                                    _e.earliest_before(ts - EVIDENCE_REF_BEFORE_S)
                                    if ts is not None else None)
            tracker.evidence_debug_dir = self.evidence_debug_dir
            tracker.evidence_debug_camera = self.spec.camera_id
        playback = self._make_playback(evidence)
        if playback is not None:
            tracker.evidence_request = playback.request
            if self._stop.is_set():             # stopped during the probe
                evidence.close()
        if _env_bool("DETECT_SCENE_EVIDENCE", True):
            # A second JPEG per visit: the whole frame behind the best crop,
            # so the evidence dialog can show the car in its lane instead of
            # a crop of the car. Clamped, not merely parsed — the clamp is
            # the only thing between a mistyped knob and a payload core
            # rejects for size (2 MiB); 1920px at q95 is ~600 KB.
            tracker.retain_scene = True
            tracker.scene_max_px = max(
                320, min(_env_int("DETECT_SCENE_MAX_PX", 1280), 1920))
            tracker.scene_quality = max(
                40, min(_env_int("DETECT_SCENE_JPEG_QUALITY", 78), 95))
        object_filter = None
        if tuning.object_filters:
            object_filter = ObjectSizeFilter(tuning.filters(), (h, w))
        pipe = DetectPipeline(
            None, motion, self.detector, tracker,
            model_size=(self.model_size, self.model_size),
            stationary_interval=(
                tuning.stationary_interval if tuning.stationary_interval is not None
                else _env_int("DETECT_STATIONARY_INTERVAL", 10)),
            max_regions=_env_int("DETECT_MAX_REGIONS", 8),
            allowed_labels=allowed_labels_for(self.spec),
            cross_label_iou=_env_float("DETECT_NMS_CROSS_LABEL_IOU", 0.85),
            containment=_env_float("DETECT_NMS_CONTAINMENT", 0.85),
            object_mask=object_mask,
            object_filter=object_filter,
        )
        if self.spec.labels is not None:
            log.info(
                "tier0 %s: per-camera assignment labels active: %s",
                self.spec.camera_id, ", ".join(sorted(self.spec.labels)) or "-",
            )
        if self.spec.extra_labels:
            log.info(
                "tier0 %s: app picks widen the tracked set with: %s",
                self.spec.camera_id, ", ".join(sorted(self.spec.extra_labels)),
            )
        log.info("tier0 %s: started (%dx%d)", self.spec.camera_id, w, h)
        adaptive: AdaptiveDecode | None = self._make_adaptive()
        if adaptive is not None:
            _metrics.gauge(
                "tier0_decode_idle", 0.0, {"camera": self.spec.camera_id}
            )
            log.info(
                "tier0 %s: adaptive decode on (idle=%s after %.0fs quiet)",
                self.spec.camera_id, self.decode_idle, self.decode_idle_after,
            )
        record_worker_state(self.spec.camera_id, True, target_fps=self.spec.fps)
        budget = RegionBudgetController(pipe.max_regions, self.spec.fps)
        _metrics.gauge(
            "tier0_regions_budget", float(budget.current),
            {"camera": self.spec.camera_id},
        )
        # The budget gauge alone is unreadable on a dashboard — "3" is only
        # meaningful against what was configured. Export the ceiling once so
        # the UI can render "3 / 8" and flag a shed camera at a glance.
        _metrics.gauge(
            "tier0_regions_configured", float(budget.configured),
            {"camera": self.spec.camera_id},
        )
        prev_seq: int | None = None
        win_t0 = time.monotonic()
        win_n = 0
        win_missed = 0       # frames the source delivered that detection never ran on
        # Dropped-frame reporting window: frames the drain overwrote while
        # detection was busy (#507), reported once per window as a WARNING
        # when they are DROP_WARN_SHARE or more of what the camera decoded.
        drop_t0 = time.monotonic()
        drop_n = 0
        drop_seen = 0
        # Where a frame's wall time goes, per window: waiting for the next
        # frame, the detection stages (pipe.process_frame — decode, motion,
        # region, detect, track), and everything after them (publish, gate,
        # evidence, stores, adaptive decode). The stage timers alone could
        # not explain a 25 % drop rate on a camera whose detector took
        # 40 ms (Ventuno Q, 2026-11-09): the time was outside them.
        iter_end: float | None = None
        win_wait = win_proc = win_post = win_detect = 0.0
        win_shed = 0         # frames that lost a region to a budget cut below the configured one
        try:
            for frame in src.stream():
                if self._stop.is_set():
                    break
                t_recv = time.monotonic()
                wait_s = (t_recv - iter_end) if iter_end is not None else 0.0
                # Frame.seq resets to 0 when the source (ffmpeg) restarts — a truthful
                # restart signal without reaching into the source's internals.
                seq = getattr(frame, "seq", None)
                if seq == 0 and prev_seq is not None:
                    # Adaptive decode (on by default) respawns ffmpeg on every
                    # idle<->active flip, which also resets seq. Counting those
                    # as feed restarts made a healthy camera with intermittent
                    # activity look like a flapping one — on the very metric
                    # the docs tell operators to alert on.
                    if getattr(frame, "deliberate_restart", False):
                        _metrics.inc(
                            "tier0_decode_mode_changes_total",
                            {"camera": self.spec.camera_id},
                        )
                    else:
                        record_worker_restart(self.spec.camera_id)
                elif prev_seq is not None and seq is not None and seq > prev_seq + 1:
                    # The source's drain thread read these while detection
                    # was still busy with the previous frame, and overwrote
                    # them: the newest frame won, these did not run. Exact
                    # accounting from the seq gap; a restart (seq back to 0)
                    # is handled above and never reads as a drop.
                    gap = seq - prev_seq - 1
                    win_missed += gap
                    if adaptive is not None and adaptive.mode == AdaptiveDecode.IDLE:
                        # Idle = keyframes only. ffmpeg's fps filter (the
                        # rate stage before 2026-12) filled the rate with
                        # COPIES of each keyframe that arrived in a burst
                        # when the next keyframe did; the newest won and the
                        # copies were skipped. Nothing was lost, so they are
                        # not drops and never a capacity warning. The select
                        # stage makes no copies, so a gap here is now a
                        # keyframe the worker was too busy for; idle is not
                        # where capacity is judged, so it stays out of the
                        # warning.
                        # Measured on the Ventuno Q (2026-11-09): "86 of 305
                        # decoded frames never detected on" in idle minutes
                        # while the loop waited 280 ms per frame and spent
                        # 5 ms detecting — the very split #837 added.
                        record_frames_idle_duplicates(self.spec.camera_id, gap)
                    else:
                        record_frames_dropped(self.spec.camera_id, gap)
                        drop_n += gap
                prev_seq = seq
                drop_seen += 1
                now = time.monotonic()
                if now - drop_t0 >= DROP_REPORT_WINDOW_S:
                    if drop_n and drop_n >= (drop_n + drop_seen) * DROP_WARN_SHARE:
                        # Named with what the detector runs on: this warning
                        # on every camera at once was the only visible sign
                        # of a pipeline rebuilt without its NPU (Ventuno Q,
                        # 2026-11-01), and it read as "the box is too small".
                        log.warning(
                            "tier0 %s: detection exceeds this box's capacity — "
                            "%d of %d decoded frames in the last %.0fs were never "
                            "detected on (detection ran on %d); the stream is "
                            "intact, the frames are not. %sFewer regions, a smaller "
                            "input, a lower fps or more CPU. Per frame this window: "
                            "waited %.0f ms for the next frame, %.0f ms in the detection "
                            "stages, %.0f ms after them (publish, gate, evidence, stores).",
                            self.spec.camera_id, drop_n, drop_n + drop_seen,
                            now - drop_t0, drop_seen,
                            (detector_backend_phrase() + ". ") if detector_backend_phrase() else "",
                            1000.0 * win_wait / max(drop_seen, 1),
                            1000.0 * win_proc / max(drop_seen, 1),
                            1000.0 * win_post / max(drop_seen, 1),
                        )
                    # The same window, for the verdict about the whole box
                    # (overload.py): the counts, and how much of the time
                    # spent on frames was the detector.
                    record_load_window(self.spec.camera_id, drop_n, drop_seen,
                                       win_detect, win_proc + win_post, win_shed)
                    drop_t0, drop_n, drop_seen = now, 0, 0
                    win_shed = 0
                    win_wait = win_proc = win_post = win_detect = 0.0
                t0 = time.monotonic()
                result = pipe.process_frame(frame)
                frame_latency = time.monotonic() - t0
                win_wait += wait_s
                win_proc += frame_latency
                win_detect += getattr(result, "detect_latency_s", None) or 0.0
                # A region left out because the budget was cut for load (not
                # because the scene had more than the configured number):
                # the frame ran, but the box's load cost it part of its look.
                if budget.shedding and getattr(result, "regions_capped", False):
                    win_shed += 1
                # Spend fewer detector crops when we cannot finish a frame in
                # its budget. Since #507 falling behind no longer stalls the
                # decoder — the source's drain thread keeps ffmpeg moving and
                # drops what detection did not reach — so this is about not
                # wasting CPU on regions the box cannot afford, and about
                # detecting on more of the frames it decodes.
                delta = budget.observe(frame_latency, len(result.regions))
                if delta:
                    pipe.max_regions = budget.current
                    _metrics.gauge(
                        "tier0_regions_budget", float(budget.current),
                        {"camera": self.spec.camera_id},
                    )
                    # Shedding is a capability loss and deserves a warning;
                    # getting capacity back is routine. The direction comes
                    # from the DELTA — "shedding" (below configured) is still
                    # true while recovering, so keying off it reported a step
                    # UP as a cut.
                    log.log(
                        logging.WARNING if delta < 0 else logging.INFO,
                        "tier0 %s: frame latency %.2fs against a %.2fs budget — "
                        "detector regions %s %d (of %d configured)",
                        self.spec.camera_id, frame_latency, budget.budget_s,
                        "cut to" if delta < 0 else "restored to",
                        budget.current, budget.configured,
                    )
                record_frame(
                    self.spec.camera_id, result,
                    latency_s=frame_latency,
                    detector_latency_s=getattr(result, "detect_latency_s", None),
                    stage_latency_s=getattr(result, "stage_latency_s", None),
                    model=self.model_id,
                )
                # Bounded-load observability: spawns refused by the track
                # cap / spawn-score floor (monotonic; exported as a gauge).
                _metrics.gauge(
                    "tier0_track_spawns_dropped", float(tracker.spawns_dropped),
                    {"camera": self.spec.camera_id},
                )
                _metrics.gauge(
                    "tier0_track_spawns_absorbed_total", float(tracker.spawns_absorbed),
                    {"camera": self.spec.camera_id},
                )
                # Best-frame picks refused for blur, and plate candidates
                # whose pixels the recording replaced at full resolution.
                _metrics.gauge(
                    "tier0_best_frame_blur_vetoes_total", float(tracker.blur_vetoes),
                    {"camera": self.spec.camera_id},
                )
                _metrics.gauge(
                    "tier0_plate_candidates_upgraded_total", float(tracker.plate_upgrades),
                    {"camera": self.spec.camera_id},
                )
                # Retain each track's best crop for on-demand fetch (best-frame
                # store) — cheap: a reference, encoded lazily only if requested.
                # The newest decoded frame, for /latest_frame: a reference
                # per processed frame, encoded only if someone asks.
                if self.latest_frames is not None:
                    self.latest_frames.put(self.spec.camera_id, frame)
                if self.best_frames is not None:
                    ts = getattr(frame, "ts", None)
                    for tr in result.tracks:
                        crop = getattr(tr, "best_crop", None)
                        if crop is not None:
                            self.best_frames.put(self.spec.camera_id, tr.id, crop, ts)
                # Visit lifecycle: when a track id vanishes, that visit is over
                # and its best frame is final — exactly the moment it becomes
                # history in the canonical event store. Non-blocking: finished
                # visits go to the poster's bounded queue.
                # Multi-frame OCR: early attempts fire while the car is
                # still in frame — the read no longer waits for the track
                # to die (which, on a busy road, can take minutes).
                if early_attempts is not None:
                    early_attempts.observe(result.tracks)
                if self.visit_poster is not None:
                    fw, fh = getattr(frame, "width", None), getattr(frame, "height", None)
                    size = (fw, fh) if fw and fh else None
                    for visit in lifecycle.observe(result.tracks, time.time(), size):
                        self._offer_visit(visit, time.monotonic())
                self._drain_playback(tracker, time.monotonic())
                # Sustained fps over a ~1s window — compared to target_fps, this is
                # the "is the box keeping up with this camera" signal.
                win_n += 1
                now = time.monotonic()
                if now - win_t0 >= 1.0:
                    record_processing_fps(self.spec.camera_id, win_n / (now - win_t0))
                    record_arrival_fps(self.spec.camera_id, (win_n + win_missed) / (now - win_t0))
                    win_t0, win_n, win_missed = now, 0, 0
                try:
                    if self.sink.publish(self.spec.camera_id, result, frame):
                        record_published(self.spec.camera_id)   # count real publishes only
                except Exception:
                    # Counted, not just debug-logged: at the default INFO level
                    # a sink raising on EVERY frame produced no output at all,
                    # so a bus outage looked identical to a quiet scene —
                    # tier0_events_published_total simply stopped climbing with
                    # nothing to say why.
                    record_sink_error(self.spec.camera_id)
                    log.debug("tier0 %s: sink error", self.spec.camera_id, exc_info=True)
                if self.gate is not None:
                    self._run_gate(result, frame)
                if evidence is not None:
                    if evidence.observe(result):
                        log.info("tier0 %s: main-stream evidence decode %s",
                                 self.spec.camera_id,
                                 "started" if evidence.active else "stopped (idle)")
                    record_evidence(
                        self.spec.camera_id, evidence.active, tracker.evidence_stats,
                        frames=evidence.frames_total, starts=evidence.starts,
                        mismatches=tracker.evidence_mismatches,
                        refusals=tracker.evidence_refusals,
                        samples=tracker.drain_evidence_samples(),
                        gop_s=evidence.gop_s,
                        keyframes_only=evidence.keyframes_only,
                    )
                if self._playback is not None:
                    record_playback_evidence(self.spec.camera_id, self._playback, held=len(self._held),
                                             patched=self._visits_patched, late=self._results_late,
                                             expired=self._holds_expired)
                # Adaptive decode: promote on the first sign of activity,
                # demote after the quiet period. The flip terminates the
                # current ffmpeg; the source's restart loop respawns it with
                # the new -skip_frame immediately (no backoff).
                if adaptive is not None and adaptive.observe(result):
                    idle = adaptive.mode == AdaptiveDecode.IDLE
                    _metrics.gauge(
                        "tier0_decode_idle", 1.0 if idle else 0.0,
                        {"camera": self.spec.camera_id},
                    )
                    log.info(
                        "tier0 %s: decode %s (skip=%s)",
                        self.spec.camera_id, adaptive.mode, adaptive.skip,
                    )
                    src.set_decode_skip(adaptive.skip)
                # The rest of this iteration, after the detection stages:
                # exported beside them as stages "post" and "wait", so a
                # dashboard shows where a frame's time goes, not only how
                # long the detector took.
                iter_end = time.monotonic()
                post_s = iter_end - (t0 + frame_latency)
                win_post += post_s
                _metrics.observe("tier0_stage_latency_seconds", wait_s,
                                 {"camera": self.spec.camera_id, "stage": "wait"})
                _metrics.observe("tier0_stage_latency_seconds", post_s,
                                 {"camera": self.spec.camera_id, "stage": "post"})
        except Exception:
            log.exception("tier0 %s: worker loop crashed", self.spec.camera_id)
        finally:
            if self._evidence is not None:
                self._evidence.close()
            # Worker stopping: whatever is still live is a finished visit too.
            if self.visit_poster is not None:
                for visit in lifecycle.flush():
                    self.visit_poster.submit(visit)
            if not self._superseded:
                record_worker_state(self.spec.camera_id, False)
            log.info("tier0 %s: stopped", self.spec.camera_id)

    def _make_adaptive(self) -> "AdaptiveDecode | None":
        """The adaptive-decode state machine for this worker, or None when
        adaptive decode is off or the frames come from an injected source
        (no ffmpeg to flip). A seam: a test hands the loop an idle one."""
        if self.spec.stay_active:
            # A class is running: a student sitting still must not send
            # the camera to keyframes-only and out of the face route.
            log.info("tier0 %s: staying active (an app holds this camera awake)",
                     self.spec.camera_id)
            return None
        if self.decode_idle and self._frame_source is None:
            return AdaptiveDecode(self.decode_idle, self.decode_skip, self.decode_idle_after)
        return None

    def _fresh_crop_for(self, frame):
        """``track -> crop`` of THIS frame, for the face route's retries
        on a camera that stays active. The frame is converted once, and
        only if some track is actually due a retry."""
        from .detector import to_bgr
        from .tracking import _crop_bgr

        held: list = []

        def crop(track):
            if not held:
                held.append(to_bgr(frame.data, frame.width, frame.height))
            return _crop_bgr(held[0], track.box, margin=0.25)

        return crop

    def _run_gate(self, result, frame) -> None:
        """Gate the tracks (shadow by default) and publish the decisions (audit)."""
        try:
            now = getattr(frame, "ts", None)
            if now is None:
                now = time.monotonic()
            gres = self.gate.evaluate(result.tracks, now)
            record_gate(self.spec.camera_id, gres)
            if self.gate_sink is not None:
                self.gate_sink.publish(self.spec.camera_id, gres, frame)
            # Tier-1 dispatch (#10) — enforce-only; shadow/off dispatch nothing.
            if self.dispatcher is not None and self.router is not None:
                dispatch_escalations(
                    self.spec.camera_id, result.tracks, gres, self.router,
                    self.dispatcher, once=self._dispatch_once,
                    follow=self._face_follow,
                )
                # The face route keeps asking about people it started on
                # while their crop improves (none on other cameras).
                follow_up_faces(self.spec.camera_id, result.tracks, self.router,
                                self.dispatcher, self._face_follow,
                                fresh_crop=self._fresh_crop_for(frame)
                                if self.spec.stay_active else None)
        except Exception:
            log.debug("tier0 %s: gate error", self.spec.camera_id, exc_info=True)


WorkerFactory = Callable[[CameraSpec, ResultSink], Worker]


# ── the manager that reconciles workers to the camera list ──────────

class WorkerManager:
    """Keeps exactly one worker running per analyze-enabled camera."""

    def __init__(
        self,
        provider: CameraProvider,
        sink: ResultSink,
        *,
        enabled: bool = True,
        worker_factory: WorkerFactory | None = None,
        detector_factory: Callable[[], DetectorAdapter] | None = None,
        detector_pool: int = 0,                           # 0 = one detector per worker
        start_spread_s: float = 10.0,                     # spread simultaneous dials
        cv_threads_pinned: bool = False,                  # operator set DETECT_CV_THREADS
        on_fleet_size: Callable[[int], None] | None = None,   # told the analysed-camera count when it changes
        camera_models=None,                               # camera_models.CameraModels: a camera's own detector profile

        model_size: int = 320,
        model_id: str | None = None,                      # detector identity (benchmark labels)
        best_frames=None,                                 # shared BestFrameStore (thread-safe)
        latest_frames=None,                               # shared LatestFrameStore (thread-safe)
        device: str = "/dev/dri/renderD128",
        hwaccel: str = "cpu",                             # service-wide DETECT_HWACCEL
        decode_skip: str = "none",                        # ffmpeg -skip_frame (decode-side CPU dial)
        decode_threads: int = 2,                          # ffmpeg decoder thread cap (0 = auto)
        fast_decode: bool = False,                        # skip h264 loop filter (opt-in)
        rtsp_timeout_s: float = DEFAULT_RTSP_TIMEOUT_S,   # socket-I/O timeout
        decode_idle: str = "",                            # idle skip mode ("" = adaptive off)
        decode_idle_after: float = 60.0,                  # quiet seconds before idling
        gate_factory: Callable[[], Gate] | None = None,   # fresh gate per camera (stateful)
        gate_sink=None,
        dispatcher=None,                                  # Tier-1 dispatch (#10), shared
        router=None,
        visit_poster=None,                                # events store (RFC-0001 C1), shared
        attempt_poster=None,                              # multi-frame OCR early attempts, shared
        evidence_stream: str = "main",                    # main-stream evidence (evidence.py)
        evidence_fps: int = 5,
        evidence_idle_after: float = 15.0,
        evidence_max_skew_s: float = 0.35,
        evidence_decode: str = "nokey",
        evidence_nokey_max_gop_s: float = 2.0,
        evidence_match_min: float = 0.5,
        sub_min_height: int = 360,
        evidence_debug_dir: str | None = None,
        evidence_playback: bool = True,
        evidence_hold_s: float = 6.0,
        evidence_fetch_min_interval_s: float = 2.0,
        evidence_stamp_lead_s: float = 0.5,
        evidence_fetch_parallel: int = 2,
    ) -> None:
        self._evidence_stream = evidence_stream
        self._evidence_fps = evidence_fps
        self._evidence_idle_after = evidence_idle_after
        self._evidence_max_skew_s = evidence_max_skew_s
        self._evidence_decode = evidence_decode
        self._evidence_nokey_max_gop_s = evidence_nokey_max_gop_s
        self._evidence_match_min = evidence_match_min
        self._sub_min_height = sub_min_height
        self._evidence_debug_dir = evidence_debug_dir
        self._evidence_playback = evidence_playback
        self._evidence_hold_s = evidence_hold_s
        self._evidence_fetch_min_interval_s = evidence_fetch_min_interval_s
        self._evidence_stamp_lead_s = evidence_stamp_lead_s
        from .playback import set_box_parallel
        set_box_parallel(evidence_fetch_parallel)
        # Freshest main-tap URL per camera, beside _latest_url (same reason:
        # the JWT rotates; the running worker's source reads it on respawn).
        self._latest_evidence_url: dict[str, str] = {}
        self._latest_playback_url: dict[str, str] = {}
        self.provider = provider
        self.sink = sink
        self.enabled = enabled
        # cv2 detectors are not safe to call concurrently on one instance, so
        # a worker can never SHARE a detector — but it does not need a private
        # one either. A pool borrows an instance for the duration of a single
        # detect() call, which keeps the exclusivity while capping how many
        # models are resident: one per camera was this service's memory wall
        # (each holds its own weights + activation arenas), and it grew with
        # the fleet rather than with the hardware.
        #
        # detector_pool=0/None keeps the old behaviour (one per worker) so a
        # caller can opt out; the pool grows lazily, so below the cap nothing
        # changes anyway.
        # NOT `self._factory is self._default_factory`: attribute access
        # builds a NEW bound method each time, so that identity check is
        # always False and the stagger would never apply.
        self._own_factory = worker_factory is None
        factory = detector_factory or (lambda: StubDetector())
        self._detector_factory = factory
        self._shared_detector = (
            DetectorPool(factory, detector_pool) if detector_pool else None
        )
        self._model_size = model_size
        self._model_id = model_id
        self._camera_models = camera_models
        self._best_frames = best_frames
        self._latest_frames = latest_frames
        self._device = device
        self._hwaccel = hwaccel
        # Max window over which a batch of new workers opens its streams.
        self._start_spread_s = max(0.0, start_spread_s)
        self._rand = random.random
        self._decode_skip = decode_skip
        self._decode_threads = decode_threads
        self._fast_decode = fast_decode
        self._rtsp_timeout_s = rtsp_timeout_s
        self._decode_idle = decode_idle
        self._decode_idle_after = decode_idle_after
        # The gate is stateful per camera, so each worker gets its own instance.
        self._gate_factory = gate_factory
        self._gate_sink = gate_sink
        # The dispatcher is thread-safe (semaphore + pool) → shared across workers.
        self._dispatcher = dispatcher
        self._router = router
        self._visit_poster = visit_poster
        self._attempt_poster = attempt_poster
        self._factory = worker_factory or self._default_factory
        self._workers: dict[str, Worker] = {}
        # The spec each running worker was built with — reconcile restarts
        # on any change to the fields a worker bakes in at start (see
        # _baked: everything except the volatile substream_url, whose JWT
        # is re-minted on every fetch, and nvr_camera_id, compared
        # asymmetrically) so a settings-page change takes effect within
        # one tick.
        self._specs: dict[str, CameraSpec] = {}
        # Freshest tap URL seen per camera, refreshed every reconcile. The URL
        # embeds a 60-minute JWT; a long-running worker's baked-in copy WILL
        # expire, so the frame source consults this before each respawn
        # instead of 401-ing until the worker dies. Kept out of _baked (a
        # re-minted JWT must not bounce a healthy worker) precisely because
        # this is the cheaper way to deliver it.
        self._latest_url: dict[str, str] = {}
        # Inference width, retuned as the fleet changes size. Pinned means
        # the operator set DETECT_CV_THREADS and we leave it alone.
        self._cv_threads = 0
        self._cv_threads_pinned = cv_threads_pinned
        self._on_fleet_size = on_fleet_size
        self._fleet_size_told: int | None = None

    def current_url(self, camera_id: str) -> str | None:
        """The freshest known stream URL for a camera (see _latest_url)."""
        return self._latest_url.get(camera_id)

    def current_evidence_url(self, camera_id: str) -> str | None:
        """The freshest known main-tap URL for a camera's evidence source."""
        return self._latest_evidence_url.get(camera_id)

    def current_playback_url(self, camera_id: str) -> str | None:
        """The freshest known playback URL for a camera (playback.py)."""
        return self._latest_playback_url.get(camera_id)

    def _make_worker(self, spec: CameraSpec, spread: float) -> Worker:
        """Build a worker, giving it a random slot inside the start window.

        Only the built-in factory is offered a stagger: an injected factory
        (tests, fakes) has the two-argument shape and opens no stream, so
        there is nothing to spread.
        """
        if not self._own_factory:
            return self._factory(spec, self.sink)
        delay = self._rand() * spread if spread > 0 else 0.0
        return self._default_factory(spec, self.sink, delay)

    def _default_factory(self, spec: CameraSpec, sink: ResultSink,
                         start_delay: float = 0.0) -> Worker:
        # The camera's own detector profile, when it chose one this box can
        # run and it is not the model the service runs anyway.
        own = (self._camera_models.for_camera(spec.camera_id, spec.tuning.profile)
               if self._camera_models is not None else None)
        return CameraWorker(
            spec, sink,
            detector=own.detector if own else (self._shared_detector or self._detector_factory()),
            model_size=own.model_size if own else self._model_size,
            model_id=own.model_id if own else self._model_id,
            best_frames=self._best_frames, latest_frames=self._latest_frames,
            device=self._device,
            hwaccel=self._hwaccel,
            decode_skip=self._decode_skip,
            decode_threads=self._decode_threads,
            fast_decode=self._fast_decode,
            rtsp_timeout_s=self._rtsp_timeout_s,
            url_provider=lambda cid=spec.camera_id: self.current_url(cid),
            start_delay=start_delay,
            decode_idle=self._decode_idle,
            decode_idle_after=self._decode_idle_after,
            gate=self._gate_factory() if self._gate_factory else None,
            gate_sink=self._gate_sink,
            dispatcher=self._dispatcher, router=self._router,
            visit_poster=self._visit_poster,
            attempt_poster=self._attempt_poster,
            evidence_stream=self._evidence_stream,
            evidence_fps=self._evidence_fps,
            evidence_idle_after=self._evidence_idle_after,
            evidence_max_skew_s=self._evidence_max_skew_s,
            evidence_decode=self._evidence_decode,
            evidence_nokey_max_gop_s=self._evidence_nokey_max_gop_s,
            evidence_match_min=self._evidence_match_min,
            sub_min_height=self._sub_min_height,
            evidence_debug_dir=self._evidence_debug_dir,
            playback_url_provider=lambda cid=spec.camera_id: self.current_playback_url(cid),
            evidence_playback=self._evidence_playback,
            evidence_hold_s=self._evidence_hold_s,
            evidence_fetch_min_interval_s=self._evidence_fetch_min_interval_s,
            evidence_stamp_lead_s=self._evidence_stamp_lead_s,
            evidence_url_provider=lambda cid=spec.camera_id: self.current_evidence_url(cid),
        )

    def running_ids(self) -> set[str]:
        return set(self._workers)

    def apply_gate_change(self, gate_factory, *, dispatcher=None, router=None) -> None:
        """Swap the gate (and optionally Tier-1 dispatch) for ALL workers.

        Used by guided promotion: the admin flips shadow->enforce in the UI
        and the pipeline applies it live. Gates are stateful per camera, so
        the only correct swap is stop-everything — the next reconcile tick
        rebuilds every worker with the new factory. A few seconds of gap on
        an explicit admin action is fine; a redeploy is not.

        "A few seconds" is now true at fleet scale: the wind-down signals
        every worker first and then waits ONCE (see _retire). Stopping them
        serially made this cost STOP_TIMEOUT_S per camera — minutes of total
        blackout on a large install, from one click in the UI."""
        self._gate_factory = gate_factory
        # Retire the outgoing dispatcher. _poll_gate_override builds a FRESH
        # KaicDispatcher on every transition into enforce and passes None on
        # the way out, and close() was never called anywhere — so an admin
        # A/B-ing shadow vs enforce from the promotion panel leaked a 4-thread
        # pool per round trip, and on the way out the old one stayed wired up
        # (disarmed only accidentally, by the gate returning nothing to
        # dispatch in shadow).
        if dispatcher is not self._dispatcher:
            self._close_dispatcher(self._dispatcher)
            self._dispatcher = dispatcher
        if router is not None:
            self._router = router
        self._stop_all()

    @staticmethod
    def _close_dispatcher(dispatcher) -> None:
        close = getattr(dispatcher, "close", None)
        if close is None:
            return
        try:
            close()
        except Exception:  # pragma: no cover - defensive
            log.debug("error closing the outgoing dispatcher", exc_info=True)

    @staticmethod
    def _baked(spec: CameraSpec) -> CameraSpec:
        """The spec with volatile fields masked — what a restart-worthy
        change means. substream_url carries a freshly minted JWT on every
        fetch; nvr_camera_id is compared separately (asymmetric: a fetch
        that degrades it to None must not bounce the worker)."""
        # The tap's KIND is baked (not its token): core moving a camera from
        # the main tap to its sub, or offering a main URL for evidence, is
        # a change of what the worker decodes and must restart it — before
        # this it was masked with the JWT and only took effect on the next
        # ffmpeg respawn.
        return replace(
            spec,
            substream_url=_tap_kind(spec.substream_url),
            evidence_url="main" if spec.evidence_url else None,
            playback_url="playback" if spec.playback_url else None,
            nvr_camera_id=None,
        )

    def reconcile(self) -> None:
        """Start workers for new analyze-enabled cameras, stop the rest."""
        if not self.enabled:
            self._stop_all()
            return
        cams = self.provider.list_cameras()
        if cams is None:
            # Discovery failed (core briefly down / timeout) — an empty
            # answer would read as "no cameras" and tear down every worker.
            # Keep what's running; the next tick retries.
            return
        desired = {c.camera_id: c for c in cams if c.analyze}
        if self._on_fleet_size is not None and len(desired) != self._fleet_size_told:
            self._fleet_size_told = len(desired)
            try:
                self._on_fleet_size(len(desired))
            except Exception:  # noqa: BLE001 - advice must never stop a reconcile
                log.debug("tier0: fleet-size callback failed", exc_info=True)
        # Every camera we just heard about, analyzed or not — a running
        # worker's source reads this to pick up a re-minted JWT.
        for c in cams:
            if c.substream_url:
                self._latest_url[c.camera_id] = c.substream_url
            if c.evidence_url:
                self._latest_evidence_url[c.camera_id] = c.evidence_url
                self._latest_playback_url[c.camera_id] = c.playback_url
            else:
                self._latest_evidence_url.pop(c.camera_id, None)
                self._latest_playback_url.pop(c.camera_id, None)

        doomed: dict[str, Worker] = {}
        for cid in list(self._workers):
            worker = self._workers[cid]
            spec_changed = (
                cid in desired
                and self._specs.get(cid) is not None
                and (
                    self._baked(desired[cid]) != self._baked(self._specs[cid])
                    or (
                        desired[cid].nvr_camera_id is not None
                        and desired[cid].nvr_camera_id
                        != self._specs[cid].nvr_camera_id
                    )
                )
            )
            if cid not in desired or not worker.is_alive() or spec_changed:
                doomed[cid] = worker
                del self._workers[cid]
                self._specs.pop(cid, None)
                if cid not in desired:
                    # Gone from core entirely — drop its frame-age entry so
                    # it stops being reported stale forever. Its metric
                    # series are dropped AFTER the worker is retired (below):
                    # dropping them here, while the worker still runs, let
                    # its teardown write tier0_worker_up=0 back, and the
                    # deleted camera then counted as a down worker forever
                    # (dashboard "Detection 1/2 — Degraded" with one camera).
                    self._latest_url.pop(cid, None)
                    self._latest_evidence_url.pop(cid, None)
                    self._latest_playback_url.pop(cid, None)
                if spec_changed:
                    log.info(
                        "tier0: restarting %s — baked-in spec changed "
                        "(labels=%s, nvr_camera_id=%s)",
                        cid,
                        sorted(desired[cid].labels) if desired[cid].labels is not None
                        else "(global default)",
                        desired[cid].nvr_camera_id,
                    )

        # Stop them together. Signalling every doomed worker BEFORE waiting on
        # any of them is what keeps the wind-down bounded by one timeout
        # instead of one-per-camera; the old serial loop turned a spec change
        # across a fleet into minutes of blocked reconcile.
        # Cameras still in `desired` are being REPLACED this tick, not removed.
        # Removed ones are superseded too: nothing owns their gauges any more,
        # so their teardown must not write a DOWN that outlives the drop below.
        removed = {c for c in doomed if c not in desired}
        self._retire(doomed, replaced={c for c in doomed if c in desired} | removed)
        for cid in removed:
            forget_camera(cid)

        starting = [c for c in desired if c not in self._workers]
        # Spread this batch's opening dials. One tick starting N cameras means
        # N ffprobes and N RTSP session setups in the same instant — the shape
        # of a cold start AND of a fleet-wide recovery. Proportional so a
        # couple of cameras still come up immediately.
        spread = min(self._start_spread_s, 0.25 * max(0, len(starting) - 1))
        for cid, spec in desired.items():
            if cid not in self._workers:
                worker = self._make_worker(spec, spread)
                worker.start()
                self._workers[cid] = worker
                self._specs[cid] = spec
                log.info("tier0: started worker for camera %s", cid)
        self._tune_inference_threads()

    def _tune_inference_threads(self) -> None:
        """Give each concurrent inference the cores it can actually use.

        A FIXED per-inference thread cap is right for a fleet and wrong for a
        small one. Measured on an 8-core box, one camera, yolov8n at 640:

            1 thread   874 ms      4 threads  241 ms
            2 threads  449 ms      8 threads  176 ms

        Near-linear — so the shipped cap of 2 left six cores idle and made
        every frame 2.5x more expensive than the hardware required. That is
        what pushed this deployment six times over its frame budget.

        At most min(pool, cameras) inferences run at once, so that is what the
        cores divide between. Process-global (cv2's cap is), recomputed only
        when the camera count changes, and never overridden when the operator
        pinned DETECT_CV_THREADS themselves.
        """
        if self._cv_threads_pinned or not self._workers:
            return
        concurrent = len(self._workers)
        if self._shared_detector is not None:
            concurrent = min(concurrent, self._shared_detector.max_size)
        cores = os.cpu_count() or 2
        want = max(1, cores // max(1, concurrent))
        if want == self._cv_threads:
            return
        try:
            import cv2

            cv2.setNumThreads(want)
        except Exception:  # pragma: no cover - cv2 optional (stub/hog)
            return
        log.info(
            "tier0: %d camera(s) on %d cores — %d inference thread(s) each "
            "(was %d)", len(self._workers), cores, want, self._cv_threads,
        )
        self._cv_threads = want

    def _retire(self, workers: dict[str, Worker], replaced: set[str] | None = None) -> None:
        """Wind down a set of workers: signal all, then wait once.

        A straggler is reported rather than silently orphaned. Its source has
        already been closed by the signal, so it is no longer decoding or
        publishing — but it is marked superseded so that when it finally
        exits it cannot zero the health gauge of its replacement.
        """
        if not workers:
            return
        # Mark the ones a replacement is already queued for BEFORE signalling.
        # Doing it only for post-timeout stragglers left a race: a worker that
        # exits microseconds after the deadline runs its teardown concurrently
        # with the manager's loop, reads _superseded as False, and writes
        # tier0_worker_up=0. If that lands after the replacement's UP — likely,
        # since the replacement must clear a stagger, an ffprobe and an ffmpeg
        # spawn while the straggler only has to flush — the gauge stays 0
        # forever, because UP is written exactly once per worker at start.
        for cid in (replaced or set()):
            supersede = getattr(workers.get(cid), "mark_superseded", None)
            if supersede is not None:
                supersede()
        for worker in workers.values():
            _signal_stop(worker)
        stragglers = _join_workers(workers, STOP_TIMEOUT_S)
        for cid in stragglers:
            supersede = getattr(workers[cid], "mark_superseded", None)
            if supersede is not None:
                supersede()
            record_worker_straggler(cid)
        if stragglers:
            log.warning(
                "tier0: %d worker(s) did not exit within %.0fs: %s — their "
                "sources are closed; they are superseded and will not report "
                "state for the cameras that replace them",
                len(stragglers), STOP_TIMEOUT_S, ", ".join(sorted(stragglers)),
            )

    def _stop_all(self) -> None:
        self._retire(dict(self._workers))
        self._workers.clear()
        self._specs.clear()

    def stop(self) -> None:
        self._stop_all()
        self._close_dispatcher(self._dispatcher)
