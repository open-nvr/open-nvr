# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Container entrypoint for the Tier-0 service (``opennvr-tier0``).

Reads config from the environment, discovers cameras from opennvr-core, runs one
worker per camera, and publishes detections to NATS. Enabled by default; set
``DETECT_PIPELINE_ENABLED=false`` to disable (the container stays up but idle, so
it can be re-enabled without a redeploy).

Env:
  DETECT_PIPELINE_ENABLED   on/off (default true)
  OPENNVR_INTERNAL_URL      opennvr-core base (default http://opennvr-core:8000)
  INTERNAL_API_KEY          shared secret for opennvr-core's internal endpoint
                            (the same INTERNAL_API_KEY the deployment already uses)
  NATS_URL                  e.g. nats://nats:4222 (best-effort; down != fatal)
  NATS_TOKEN                bus auth token; defaults to INTERNAL_API_KEY (the
                            compose broker runs with --auth $INTERNAL_API_KEY)
  DETECT_CV_THREADS         cv2 intra-op thread cap (default 2; 0 = uncapped)
  DETECT_DETECTOR           onnx (YOLO) | yolox (YOLOX) | rfdetr (DETR) | hog | blob | stub
  DETECT_ONNX_BACKEND       auto (default: cvdnn for onnx and yolox, ort for rfdetr)
                            | cvdnn | ort
  DETECT_ONNX_PROVIDERS     ort execution providers, comma-separated, each with an
                            optional ":device" (OpenVINOExecutionProvider:NPU,
                            OpenVINOExecutionProvider:AUTO:NPU,GPU,CPU,
                            CUDAExecutionProvider:1), e.g.
                            "OpenVINOExecutionProvider" (Intel N100),
                            "QNNExecutionProvider:htp" (Qualcomm Hexagon) or
                            "TensorrtExecutionProvider,CUDAExecutionProvider"
  DETECT_ONNX_PROVIDER_OPTIONS  extra provider options, key=value,key=value
                            (QNN: htp_performance_mode, vtcm_mb, ...)
  DETECT_HWACCEL            cpu | vaapi | nvidia | qsv | rpi | rkmpp | jetson | qualcomm
  DETECT_NMS_CROSS_LABEL_IOU  IoU above which boxes of DIFFERENT labels are one
                            object (default 0.85; 0 or 1 = off). Off for
                            per-label benchmarking (evalcmp).
  DETECT_NMS_CONTAINMENT  share of a same-label box inside a larger one above which
                       it is a part of that object, not a second one (0.85; 0 or 1 = off)
  DETECT_DECODE_SKIP        nonref (default) | bidir | nokey | none (decode CPU dial)
  DETECT_DECODE_THREADS     ffmpeg decoder thread cap (default 2; 0 = auto)
  DETECT_BESTFRAME_PER_CAMERA  best-frame crops retained per camera (default 16)
  DETECT_START_SPREAD_S     window over which a batch of workers opens its
                            streams (default 10; 0 = all at once)
  DETECT_PROFILE            auto | accurate | fast | classic | manual: one setting
                            that picks a measured model for this hardware and
                            its file, input and confidence floor (profiles.py).
                            auto also goes by the number of cameras analysed.
                            Empty = manual (the DETECT_* values as written),
                            except on a Qualcomm image, where it is auto.
  DETECT_DETECTOR_POOL      max resident detector instances (default: auto
                            from CPU count). One per camera was the memory
                            wall; 0 restores that.
  DETECT_RTSP_TIMEOUT_S     RTSP socket-I/O timeout in seconds (default 10;
                            0 disables). Without it a half-open TCP session
                            blocks the decode FOREVER and the camera goes
                            silently dead with no restart.
  DETECT_DECODE_FAST        true = skip h264 loop filter (CPU decode only; opt-in)
  DETECT_DECODE_IDLE        adaptive decode while quiet (default nokey; none = off)
  DETECT_DECODE_IDLE_AFTER  quiet seconds before idling (default 60)
  DETECT_HWACCEL_DEVICE     e.g. /dev/dri/renderD128
  DETECT_REFRESH_SECONDS    camera-list reconcile interval (default 30)
"""
from __future__ import annotations

import logging
import os
import random
import signal
import threading
from dataclasses import dataclass

from .bus import EventSink, GateEventSink
from .metrics import record_sink_error
from .ffmpeg_presets import DEFAULT_RTSP_TIMEOUT_S, resolve_hwaccel
from .providers import HttpCameraProvider
from .service import WorkerManager

log = logging.getLogger("detect_pipeline.run")


@dataclass
class ServiceConfig:
    enabled: bool
    core_url: str
    api_key: str | None
    nats_url: str | None
    detector: str
    onnx_model: str
    onnx_input: int
    onnx_backend: str
    onnx_providers: str
    hwaccel: str
    device: str
    # ffmpeg -skip_frame: none | bidir | nonref | nokey. Moves the frame drop
    # from the fps filter (post-decode) into the DECODER — see ffmpeg_presets.
    decode_skip: str
    # ffmpeg decoder thread cap (0 = ffmpeg auto, up to 16/camera) and the
    # opt-in loop-filter skip — see ffmpeg_presets.build_decode_command.
    decode_threads: int
    fast_decode: bool
    # Adaptive decode (Blue Iris-style "limit decoding unless required"):
    # DETECT_DECODE_IDLE names the skip mode used while a camera is quiet
    # ("" = off). Promotion back to full decode happens on the first motion
    # box / track; demotion after DETECT_DECODE_IDLE_AFTER quiet seconds.
    decode_idle: str
    decode_idle_after: float
    model_size: int
    model_id: str            # detector identity for benchmarking labels (see below)
    refresh_seconds: float
    # PR B — the gate (off by default; shadow measures; enforce acts). Note:
    # `always_analyze` is deliberately NOT a global env — it is per-camera by
    # design (a global "analyze everything" would silently disable the gate).
    gate_mode: str
    gate_heartbeat_s: float
    gate_critical_classes: str
    gate_cooldown_s: float
    metrics_port: int
    # #10 Tier-1 dispatch — off unless a KAI-C URL is set; only fires in enforce.
    dispatch_kaic_url: str
    dispatch_task: str
    # Bounded-load guards (#track-explosion): detector confidence floor.
    # yolov8n at 0.25 on a cluttered scene (wires, boards) hallucinates
    # kites/bananas endlessly; each becomes a standing track. 0.4 keeps real
    # people/vehicles (typically >0.6) while starving the phantom supply.
    detect_conf: float = 0.4
    # True when a profile wrote the floor: a catalogue entry's measured
    # value, not a hand-set one, so the per-family advice is not for it.
    conf_from_profile: bool = False
    # The face route's KAI-C (dispatch.FACE_SKILL), apart from
    # dispatch_kaic_url on purpose: setting it runs ONLY the per-camera
    # face route (cameras a face app claimed), never the default routes,
    # whatever the gate mode, so shipping it on changes nothing for a
    # site without a face app, nor for one whose gate is in enforce.
    face_kaic_url: str = ""
    rtsp_timeout_s: float = DEFAULT_RTSP_TIMEOUT_S
    bestframe_per_camera: int = 16
    detector_pool: int = 0
    start_spread_s: float = 10.0
    dispatch_max_inflight: int = 4
    bestframe_max_entries: int = 0
    visits_enabled: bool = True
    # Main-stream evidence while detecting on the sub (evidence.py):
    # "main" cuts crops/scenes/plate candidates from the camera's main
    # stream when core offers it beside the sub tap; "detect" keeps them
    # on the detect stream (the pre-feature behaviour).
    evidence_stream: str = "main"
    evidence_fps: int = 5
    evidence_idle_after: float = 15.0
    evidence_max_skew_s: float = 0.35
    # "nokey" (default) decodes only the main stream's keyframes while
    # active — a fraction of the cost, crops up to a GOP old (the skew
    # window is widened to at least 2 s to match); "full" decodes every
    # main-stream frame for a crop from the same instant as the detect
    # frame. Measured on a 960x1080 H.265 camera with a 1 s GOP: full
    # ~27 % of a core while active, nokey ~5 %.
    evidence_decode: str = "nokey"
    # nokey's two guards. The source measures the camera's keyframe
    # interval and, above this many seconds, switches that camera to full
    # decode on its own (a keyframe crop would be too old to be of the
    # same moment); and a main crop is only kept when it looks at least
    # this much like the detect crop of the same box (Pearson correlation
    # of the two, 0 = off) — else the detect crop is used and the refusal
    # counted (tier0_evidence_mismatch_total).
    evidence_nokey_max_gop_s: float = 2.0
    evidence_match_min: float = 0.5
    # A sub stream shorter than this (px) cannot show the detector a person at
    # mid-distance: 'auto' cameras then detect on the main stream instead.
    sub_min_height: int = 480
    # DETECT_EVIDENCE_DEBUG_DIR: write every evidence attempt (crops + numbers)
    # under this folder for tools/evidence_guard_report.py. Empty = off.
    evidence_debug_dir: str = ""
    # Evidence of the moment from the recording (playback.py): on when core
    # offers a playback URL; how long a finished visit waits for its crop;
    # the minimum gap between fetches per camera; concurrent decodes per box.
    evidence_playback: bool = True
    evidence_hold_s: float = 6.0
    evidence_fetch_min_interval_s: float = 2.0
    evidence_fetch_parallel: int = 2
    # How much later a detect frame's stamp is than the recorder's clock
    # (the sub path's latency); the starting point of a per-camera calibration.
    evidence_stamp_lead_s: float = 0.5
    # DETECT_ONNX_LABELS: the class names of a YOLO model not trained on
    # COCO, in the model's order (a profile writes them; profiles.py).
    # Empty = the 80 COCO names.
    onnx_labels: tuple[str, ...] = ()


def _clean_env(value: str | None) -> str:
    """Strip a value that is really a leaked inline comment.

    `VAR=` followed by a trailing `# comment` in a .env file parses as the
    COMMENT, not as empty — only the empty case, values carry their comment
    off correctly. Seen in the wild on this project's own .env.example:
    DETECT_DISPATCH_KAIC_URL arrived literally set to "# set (e.g. ...",
    which is truthy, so the service reported Tier-1 dispatch as configured
    against a URL that could never resolve.
    """
    v = (value or "").strip()
    return "" if v.startswith("#") else v


def _env_url(env: dict, name: str) -> str:
    """A URL setting, or empty. Anything that is not http(s) is not a URL."""
    v = _clean_env(env.get(name))
    if v and not v.startswith(("http://", "https://")):
        log.warning("%s=%r is not an http(s) URL; treating it as unset", name, v)
        return ""
    return v


def _truthy(v: str) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _decode_skip_from_env(env: dict) -> str:
    """DETECT_DECODE_SKIP, degraded safely: a typo must not kill every worker
    at spawn time (build_decode_command raises on unknown modes), so an
    invalid value logs loudly and falls back to full decode."""
    from .ffmpeg_presets import DECODE_SKIP_MODES

    value = str(env.get("DETECT_DECODE_SKIP", "nonref")).strip().lower()
    if value == "noref":                 # ffmpeg's own spelling of nonref
        value = "nonref"
    if value not in DECODE_SKIP_MODES:
        log.warning(
            "DETECT_DECODE_SKIP=%r is not one of %s; using 'none' (full decode)",
            env.get("DETECT_DECODE_SKIP"), list(DECODE_SKIP_MODES),
        )
        return "none"
    return value


def _derive_model_id(env: dict) -> str:
    """Identity of the active detector, for benchmarking labels.

    Explicit ``DETECT_MODEL_ID`` wins (set it when A/B-ing two builds of the same
    family). Otherwise, for the onnx detector, use the model file's basename
    (e.g. ``/app/model_weights/yolo26n.onnx`` → ``yolo26n``); else the detector
    type. This is what labels ``tier0_detector_*`` so models are comparable.
    """
    explicit = (env.get("DETECT_MODEL_ID") or "").strip()
    if explicit:
        return explicit
    detector = env.get("DETECT_DETECTOR", "onnx")
    if detector in ("onnx", "yolox"):
        model_path = env.get("DETECT_ONNX_MODEL", "/app/model_weights/yolo26n.onnx")
        base = os.path.basename(model_path)
        stem = base.rsplit(".", 1)[0] if "." in base else base
        return stem or "onnx"
    return detector


def _default_conf(env: dict) -> float:
    """The confidence floor when DETECT_CONF is not set. Per family, because
    the families score differently: YOLOX multiplies objectness into the class
    score, and matched the default detector's 0.4 only at 0.6 on real footage
    (lower floors report more boxes that larger models do not confirm).
    """
    if (env.get("DETECT_DETECTOR") or "onnx").strip().lower() == "yolox":
        from .yolox_detector import DEFAULT_CONF
        return DEFAULT_CONF
    return 0.4


def _detector_pool_from_env(env: dict) -> int:
    """Max resident detectors. Auto = one per core-pair, clamped to [2, 8].

    Each detector holds its own model weights and activation arenas, so one
    per CAMERA made resident memory a function of the fleet instead of the
    hardware — the first hard wall this service hits. The pool grows lazily,
    so an install with fewer cameras than this is completely unaffected.

    Sized against cores rather than cameras because inference is CPU-bound
    and releases the GIL: more concurrent detectors than the box can run
    buys memory, not throughput. DETECT_CV_THREADS is each one's internal
    width, so cores/threads is the number that actually fit.
    """
    raw = (env.get("DETECT_DETECTOR_POOL") or "").strip()
    if raw:
        try:
            return max(0, int(raw))          # 0 = opt out, one per worker
        except ValueError:
            log.warning("DETECT_DETECTOR_POOL=%r is not an integer; using auto", raw)
    cores = os.cpu_count() or 2
    per_detector = max(1, _env_int(env, "DETECT_CV_THREADS", 2))
    return max(2, min(8, cores // per_detector))


def _evidence_stream_from_env(env: dict) -> str:
    """DETECT_EVIDENCE_STREAM: ``main`` (default) or ``detect``; anything
    else is named and treated as the default, never as "off"."""
    raw = (env.get("DETECT_EVIDENCE_STREAM") or "main").strip().lower()
    if raw in ("main", "detect"):
        return raw
    log.warning("DETECT_EVIDENCE_STREAM=%r is not main|detect; using main", raw)
    return "main"


def _evidence_decode_from_env(env: dict) -> str:
    """DETECT_EVIDENCE_DECODE: ``nokey`` (default) or ``full``; anything
    else is named and treated as the default."""
    raw = (env.get("DETECT_EVIDENCE_DECODE") or "nokey").strip().lower()
    if raw in ("full", "nokey"):
        return raw
    log.warning("DETECT_EVIDENCE_DECODE=%r is not nokey|full; using nokey", raw)
    return "nokey"


def count_analysed_cameras(provider, *, tries: int = 4, wait_s: float = 5.0,
                           sleep=None) -> int | None:
    """How many cameras core lists for analysis, for ``DETECT_PROFILE=auto``.

    Asked once, before the detector is chosen. Compose starts this service
    after core is healthy, so the first answer is the usual one; a failed
    listing is retried for under half a minute (well inside the health
    check's start period). None after that means "not known", and auto then
    selects as if every model held them.
    """
    import time as _time

    sleep = sleep or _time.sleep
    for attempt in range(max(1, tries)):
        try:
            cams = provider.list_cameras()
        except Exception:  # noqa: BLE001 - not known yet
            cams = None
        if cams is not None:
            return sum(1 for c in cams if c.analyze)
        if attempt + 1 < tries:
            sleep(wait_s)
    log.warning("detector profile auto: core did not list the cameras; choosing the "
                "model without a camera count")
    return None


def read_managed_profile(fetch, *, tries: int = 3, wait_s: float = 2.0, sleep=None) -> str | None:
    """The profile chosen in the web interface, asked of core once at start.

    ``fetch`` returns core's detect-config answer or None on failure. A
    failure is retried briefly: starting on the install's setting while a
    choice exists means a second start a tick later, when the poll sees it.
    Asked whether or not the pipeline is enabled, so the poll always
    compares against what this process really started with (comparing
    against "nothing" restarted a disabled pipeline on every tick).
    """
    import time as _time

    from .profiles import managed_profile

    sleep = sleep or _time.sleep
    for attempt in range(max(1, tries)):
        conf = fetch()
        if conf is not None:
            return managed_profile(conf)
        if attempt + 1 < tries:
            sleep(wait_s)
    return None


def step_in(conf: dict | None) -> dict | None:
    """The step down core holds, from its detect-config answer: a record
    with at least ``to`` naming a catalogue entry, else None."""
    from .profiles import CATALOGUE

    step = (conf or {}).get("step_down")
    if isinstance(step, dict) and step.get("to") in CATALOGUE:
        return step
    return None


def step_changed(conf: dict | None, started_with: dict | None, *, auto: bool) -> bool:
    """True when the step down core holds is not the one this process
    started with. Only ``auto`` follows a step, so on any other profile
    nothing changes; nor does an answer without the field (an older core)."""
    if not auto or not conf or "step_down" not in conf:
        return False
    now = step_in(conf)
    return (now or {}).get("to") != (started_with or {}).get("to")


def profile_changed(conf: dict | None, started_with: str | None) -> bool:
    """True when core's detect-config names another managed profile than the
    one this process started with. An answer without the field (an older
    core) changes nothing."""
    if not conf or "profile" not in conf:
        return False
    from .profiles import managed_profile

    return managed_profile(conf) != started_with


def config_from_env(env: dict, *, cameras: int | None = None) -> ServiceConfig:
    # DETECT_PROFILE, when set, writes the detector settings of one
    # catalogue entry over the hand-set ones (profiles.py). Unset, this is
    # a plain copy and nothing changes.
    from .profiles import apply_profile

    hand_set = env
    env = apply_profile(env, cameras=cameras)
    return ServiceConfig(
        enabled=_truthy(env.get("DETECT_PIPELINE_ENABLED", "true")),
        core_url=env.get("OPENNVR_INTERNAL_URL", "http://opennvr-core:8000"),
        api_key=env.get("INTERNAL_API_KEY") or None,
        nats_url=env.get("NATS_URL") or None,
        detector=env.get("DETECT_DETECTOR", "onnx"),
        onnx_model=env.get("DETECT_ONNX_MODEL", "/app/model_weights/yolo26n.onnx"),
        onnx_input=_env_int(env, "DETECT_ONNX_INPUT", 640),
        onnx_backend=env.get("DETECT_ONNX_BACKEND", "auto"),
        onnx_providers=_clean_env(env.get("DETECT_ONNX_PROVIDERS")),
        hwaccel=env.get("DETECT_HWACCEL", "cpu"),
        device=env.get("DETECT_HWACCEL_DEVICE", "/dev/dri/renderD128"),
        decode_skip=_decode_skip_from_env(env),
        decode_threads=_env_int(env, "DETECT_DECODE_THREADS", 2),
        rtsp_timeout_s=_env_float(env, "DETECT_RTSP_TIMEOUT_S", DEFAULT_RTSP_TIMEOUT_S),
        bestframe_per_camera=_env_int(env, "DETECT_BESTFRAME_PER_CAMERA", 16),
        detector_pool=_detector_pool_from_env(env),
        start_spread_s=_env_float(env, "DETECT_START_SPREAD_S", 10.0),
        dispatch_max_inflight=_env_int(env, "DETECT_DISPATCH_MAX_INFLIGHT", 4),
        bestframe_max_entries=_env_int(env, "DETECT_BESTFRAME_MAX_ENTRIES", 0),
        fast_decode=_truthy(env.get("DETECT_DECODE_FAST", "false")),
        decode_idle=_decode_idle_from_env(env),
        decode_idle_after=_env_float(env, "DETECT_DECODE_IDLE_AFTER", 60.0),
        model_size=_env_int(env, "DETECT_MODEL_SIZE", 320),
        model_id=_derive_model_id(env),
        refresh_seconds=_env_float(env, "DETECT_REFRESH_SECONDS", 30.0),
        gate_mode=env.get("DETECT_GATE_MODE", "shadow").strip().lower(),
        visits_enabled=_truthy(env.get("DETECT_VISITS_ENABLED", "true")),
        evidence_stream=_evidence_stream_from_env(env),
        evidence_fps=_env_int(env, "DETECT_EVIDENCE_FPS", 5),
        evidence_idle_after=_env_float(env, "DETECT_EVIDENCE_IDLE_AFTER", 15.0),
        evidence_max_skew_s=_env_float(env, "DETECT_EVIDENCE_MAX_SKEW_S", 0.35),
        evidence_decode=_evidence_decode_from_env(env),
        evidence_nokey_max_gop_s=_env_float(env, "DETECT_EVIDENCE_NOKEY_MAX_GOP_S", 2.0),
        evidence_match_min=_env_float(env, "DETECT_EVIDENCE_MATCH_MIN", 0.5),
        sub_min_height=int(_env_float(env, "DETECT_SUB_MIN_HEIGHT", 480)),
        evidence_debug_dir=(env.get("DETECT_EVIDENCE_DEBUG_DIR") or "").strip(),
        evidence_playback=_env_bool(env, "DETECT_EVIDENCE_PLAYBACK", True),
        evidence_hold_s=_env_float(env, "DETECT_EVIDENCE_HOLD_S", 6.0),
        evidence_fetch_min_interval_s=_env_float(env, "DETECT_EVIDENCE_FETCH_MIN_INTERVAL_S", 2.0),
        evidence_fetch_parallel=_env_int(env, "DETECT_EVIDENCE_FETCH_PARALLEL", 2),
        evidence_stamp_lead_s=_env_float(env, "DETECT_EVIDENCE_STAMP_LEAD_S", 0.5),
        gate_heartbeat_s=_env_float(env, "DETECT_GATE_HEARTBEAT_S", 0.0),
        gate_critical_classes=env.get("DETECT_GATE_CRITICAL_CLASSES", ""),
        gate_cooldown_s=_env_float(env, "DETECT_GATE_COOLDOWN_S", 30.0),
        metrics_port=_env_int(env, "DETECT_METRICS_PORT", 9109),
        dispatch_kaic_url=_env_url(env, "DETECT_DISPATCH_KAIC_URL"),
        dispatch_task=env.get("DETECT_DISPATCH_TASK", "caption"),
        face_kaic_url=_env_url(env, "DETECT_FACE_KAIC_URL"),
        detect_conf=_env_float(env, "DETECT_CONF", _default_conf(env)),
        # apply_profile hands back an unchanged copy when no profile applies.
        conf_from_profile=env != hand_set,
        onnx_labels=tuple(
            p.strip() for p in (env.get("DETECT_ONNX_LABELS") or "").split(",") if p.strip()),
    )


def _decode_idle_from_env(env: dict) -> str:
    """DETECT_DECODE_IDLE: a skip mode used while the camera is quiet, or
    empty/none/off = adaptive decode disabled. Invalid values warn and
    disable rather than killing workers at spawn time."""
    from .ffmpeg_presets import DECODE_SKIP_MODES

    value = str(env.get("DETECT_DECODE_IDLE", "nokey")).strip().lower()
    if value == "noref":                 # ffmpeg's own spelling of nonref
        value = "nonref"
    if value in ("", "none", "off", "false"):
        return ""
    if value not in DECODE_SKIP_MODES:
        log.warning(
            "DETECT_DECODE_IDLE=%r is not one of %s; adaptive decode disabled",
            env.get("DETECT_DECODE_IDLE"), list(DECODE_SKIP_MODES),
        )
        return ""
    return value


def _env_bool(env: dict, name: str, default: bool) -> bool:
    """``true/1/yes/on`` → True, ``false/0/no/off`` → False, anything else → default."""
    raw = (env.get(name) or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def _env_int(env: dict, name: str, default: int) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        log.warning("%s=%r is not an integer; using %s", name, raw, default)
        return default


def _env_float(env: dict, name: str, default: float) -> float:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        log.warning("%s=%r is not a number; using %s", name, raw, default)
        return default


def _gate_factory(cfg: ServiceConfig):
    """Return a fresh-Gate factory (gate is stateful per camera), or None when off.

    Default is off → PR A behavior is byte-for-byte unchanged. `shadow` computes +
    audits decisions but never enforces; `enforce` actually gates the expensive tier.
    """
    mode = (cfg.gate_mode or "off").lower()
    if mode not in ("shadow", "enforce"):
        if mode != "off":
            log.warning("unknown DETECT_GATE_MODE=%r; gate disabled", cfg.gate_mode)
        return None
    from .gate import Gate, GateConfig

    crit = frozenset(c.strip() for c in cfg.gate_critical_classes.split(",") if c.strip())
    gcfg = GateConfig(
        shadow=(mode == "shadow"),           # always_analyze stays per-camera (GateConfig default)
        critical_classes=crit,
        heartbeat_s=cfg.gate_heartbeat_s,
        escalate_cooldown_s=cfg.gate_cooldown_s,
    )
    return lambda: Gate(gcfg)


def _build_dispatch(cfg):
    """(dispatcher, base router) for the gate mode, or (None, None).

    No KAI-C URL: nothing (the default install). Enforce: the default
    routes (caption) on every escalation, as before. Any other mode: the
    dispatcher exists but the base router is EMPTY, so only the opt-in
    per-camera routes that answer to their claim rather than the mode
    (the face route) can run; every other camera dispatches nothing,
    exactly as before. A gate mode of ``off`` builds no gate, so nothing
    escalates and nothing runs.

    No dispatch URL but a face URL (DETECT_FACE_KAIC_URL): the face route
    only, in every mode."""
    from .dispatch import DispatchRouter, KaicDispatcher

    if not cfg.dispatch_kaic_url:
        face_url = getattr(cfg, "face_kaic_url", "")
        if not face_url:
            return None, None
        log.info("tier1 face route -> %s (cameras a face app claimed; nothing else)", face_url)
        return (KaicDispatcher(face_url, api_key=cfg.api_key, task=cfg.dispatch_task,
                               max_inflight=cfg.dispatch_max_inflight),
                DispatchRouter(routes={}))

    dispatcher = KaicDispatcher(
        cfg.dispatch_kaic_url, api_key=cfg.api_key, task=cfg.dispatch_task,
        max_inflight=cfg.dispatch_max_inflight,
    )
    if (cfg.gate_mode or "").lower() == "enforce":
        log.info("tier1 dispatch enabled -> %s (task=%s)", cfg.dispatch_kaic_url, cfg.dispatch_task)
        return dispatcher, DispatchRouter()
    log.info("tier1 dispatch -> %s: gate mode=%s, so only claimed per-camera "
             "routes (faces) run; default routes wait for enforce",
             cfg.dispatch_kaic_url, cfg.gate_mode)
    return dispatcher, DispatchRouter(routes={})


def _resolve_onnx_backend(configured: str, family_default: str, providers=None) -> str:
    """DETECT_ONNX_BACKEND: '' / 'auto' resolve per detector family — cvdnn
    for the YOLO head (runs everywhere, zero deps), ort for the DETR head
    (transformer exports exceed cv2.dnn's operator coverage) — unless
    execution providers were requested: an accelerator is only reachable
    through ort, so ``auto`` + DETECT_ONNX_PROVIDERS is ort (the flavour
    overlays set the providers and leave the backend alone). An explicit
    cvdnn/ort is honored; anything else warns and uses the family default."""
    value = (configured or "auto").strip().lower()
    if value in ("", "auto"):
        return "ort" if providers else family_default
    if value in ("cvdnn", "ort"):
        return value
    log.warning("unknown DETECT_ONNX_BACKEND=%r; using %s", configured, family_default)
    return family_default


def _stub_factory():
    from .detector import StubDetector
    return StubDetector


def _export_detector_backend(det) -> None:
    """``tier0_detector_backend``: the providers the ORT session really got."""
    from .metrics import record_detector_backend
    from .onnx_detector import describe_providers

    backend = getattr(det, "_backend", None)
    requested = describe_providers(getattr(backend, "requested", None) or [])
    effective = ", ".join(getattr(backend, "effective", None) or [])
    record_detector_backend(getattr(det, "backend_name", "unknown"), requested, effective)


def _detector_factory(cfg: ServiceConfig):
    """Return a zero-arg factory that builds one detector per worker.

    Every path degrades to the stub (worker runs, tracks motion regions, detects
    nothing) rather than crash-looping the container — so a missing/broken model,
    or an OpenCV build without a detector, is never fatal.
    """
    name = cfg.detector
    if name == "onnx":
        if not cfg.onnx_model or not os.path.exists(cfg.onnx_model):
            log.warning("ONNX model not found at %s; using stub detector", cfg.onnx_model)
            return _stub_factory()
        from .onnx_detector import OnnxYoloDetector

        providers = [p.strip() for p in cfg.onnx_providers.split(",") if p.strip()] or None
        backend = _resolve_onnx_backend(cfg.onnx_backend, "cvdnn", providers)
        if providers and backend != "ort":
            log.warning(
                "DETECT_ONNX_PROVIDERS is set but backend=%s ignores it "
                "(set DETECT_ONNX_BACKEND=ort to use execution providers)", backend,
            )

        def make_onnx():
            try:
                det = OnnxYoloDetector(
                    model_path=cfg.onnx_model, input_size=cfg.onnx_input,
                    backend=backend, providers=providers,
                    conf_threshold=cfg.detect_conf,
                    labels=list(cfg.onnx_labels) or None,
                )
                log.info(
                    "tier0 detector loaded: family=yolo model=%s backend=%s input=%d",
                    os.path.basename(cfg.onnx_model), det.backend_name, cfg.onnx_input,
                )
                _export_detector_backend(det)
                return det
            except Exception:
                log.warning(
                    "failed to load ONNX model %s (backend=%s)",
                    cfg.onnx_model, cfg.onnx_backend, exc_info=True,
                )
                log.error(
                    "DETECTION IS OFF for this worker: running the STUB detector "
                    "(motion/tracking only, no objects). Fix the model/backend."
                )
                from .detector import StubDetector
                return StubDetector()

        return make_onnx
    if name == "yolox":
        # YOLOX family (Apache-2.0). Reuses DETECT_ONNX_MODEL / DETECT_ONNX_INPUT
        # / DETECT_ONNX_BACKEND / DETECT_ONNX_PROVIDERS — point the model path
        # at an official YOLOX ONNX export and set the input to the variant's
        # square (tiny/nano 416, s and up 640). The export loads in cv2.dnn,
        # so the backend default is cvdnn, as for the YOLO head.
        if not cfg.onnx_model or not os.path.exists(cfg.onnx_model):
            log.warning("YOLOX model not found at %s; using stub detector", cfg.onnx_model)
            return _stub_factory()
        from .yolox_detector import OnnxYoloxDetector

        providers = [p.strip() for p in cfg.onnx_providers.split(",") if p.strip()] or None
        backend = _resolve_onnx_backend(cfg.onnx_backend, "cvdnn", providers)
        if providers and backend != "ort":
            log.warning(
                "DETECT_ONNX_PROVIDERS is set but backend=%s ignores it "
                "(set DETECT_ONNX_BACKEND=ort to use execution providers)", backend,
            )

        if cfg.detect_conf < 0.5 and not cfg.conf_from_profile:
            log.warning(
                "DETECT_DETECTOR=yolox with DETECT_CONF=%.2f: YOLOX scores "
                "objectness x class, so this floor lets through more weak "
                "boxes than it does for the default detector. 0.6 matched the "
                "default's 0.4 on recorded footage; leave DETECT_CONF empty to "
                "get it.", cfg.detect_conf,
            )

        def make_yolox():
            try:
                det = OnnxYoloxDetector(
                    model_path=cfg.onnx_model, input_size=cfg.onnx_input,
                    backend=backend, providers=providers,
                    conf_threshold=cfg.detect_conf,
                    labels=list(cfg.onnx_labels) or None,
                )
                log.info(
                    "tier0 detector loaded: family=yolox model=%s backend=%s input=%d",
                    os.path.basename(cfg.onnx_model), det.backend_name, det.input_size,
                )
                _export_detector_backend(det)
                return det
            except Exception:
                log.warning(
                    "failed to load YOLOX model %s (backend=%s)",
                    cfg.onnx_model, cfg.onnx_backend, exc_info=True,
                )
                log.error(
                    "DETECTION IS OFF for this worker: running the STUB detector "
                    "(motion/tracking only, no objects). Fix the model/backend."
                )
                from .detector import StubDetector
                return StubDetector()

        return make_yolox
    if name == "rfdetr":
        # RF-DETR family (NMS-free DETR head). Reuses DETECT_ONNX_MODEL /
        # DETECT_ONNX_INPUT / DETECT_ONNX_BACKEND — point the model path at an
        # rf-detr ONNX export and set the input to the variant's resolution
        # (nano 384). Transformer exports usually exceed cv2.dnn's operator
        # coverage, so the backend default for this family is ort.
        if not cfg.onnx_model or not os.path.exists(cfg.onnx_model):
            log.warning("RF-DETR model not found at %s; using stub detector", cfg.onnx_model)
            return _stub_factory()
        from .detr_detector import OnnxDetrDetector

        providers = [p.strip() for p in cfg.onnx_providers.split(",") if p.strip()] or None
        backend = _resolve_onnx_backend(cfg.onnx_backend, "ort")
        if backend == "cvdnn":
            log.warning(
                "DETECT_DETECTOR=rfdetr with backend=cvdnn: cv2.dnn often lacks "
                "the transformer ops this export uses — will fall back to ort "
                "automatically if loading fails"
            )

        def make_rfdetr():
            for attempt in ([backend, "ort"] if backend == "cvdnn" else [backend]):
                try:
                    det = OnnxDetrDetector(
                        model_path=cfg.onnx_model, input_size=cfg.onnx_input,
                        backend=attempt, providers=providers,
                        conf_threshold=cfg.detect_conf,
                    )
                    log.info(
                        "tier0 detector loaded: family=detr model=%s backend=%s input=%d",
                        os.path.basename(cfg.onnx_model), det.backend_name, cfg.onnx_input,
                    )
                    return det
                except Exception:
                    log.warning(
                        "failed to load RF-DETR model %s (backend=%s)",
                        cfg.onnx_model, attempt, exc_info=True,
                    )
            log.error(
                "DETECTION IS OFF for this worker: RF-DETR could not load on any "
                "backend — running the STUB detector (motion/tracking only, no "
                "objects). Fix the model path/backend; do not mistake this for a "
                "working detector."
            )
            from .detector import StubDetector
            return StubDetector()

        return make_rfdetr
    if name == "hog":
        from .detectors_local import HogPersonDetector, hog_available
        if hog_available():
            return HogPersonDetector
        log.warning("detector 'hog' unavailable in this OpenCV build; using stub")
        return _stub_factory()
    if name == "blob":
        from .detectors_local import BrightBlobDetector
        return BrightBlobDetector
    if name != "stub":
        # A typo, or a detector this build does not have (an older image under
        # a newer .env): say it, because the stub detects nothing.
        log.error(
            "DETECT_DETECTOR=%r is not a detector this build knows; DETECTION IS "
            "OFF (stub detector: motion and tracking only, no objects).", name,
        )
    return _stub_factory()


def _input_size(cfg: ServiceConfig) -> int:
    """The square the detector's crops are sized for."""
    return cfg.onnx_input if cfg.detector in ("onnx", "yolox", "rfdetr") else cfg.model_size


def camera_model_builder(env: dict, service: ServiceConfig, *, exists=os.path.exists,
                         soc: str | None = None, digest=None, factory=None):
    """``build(profile)`` for camera_models.CameraModels: the detector one
    camera's own profile needs, made exactly as the service's own is (same
    settings path, the profile written in), or the reason it cannot run."""
    from .camera_models import Built
    from .profiles import camera_entry

    make = factory or _detector_factory

    def build(profile: str):
        entry, problem = camera_entry(profile, env, exists, soc, digest)
        if entry is None:
            return None, problem
        # Without the install's DETECT_MODEL_ID: that names the service's
        # detector, and two models under one name would be added together
        # in every per-model metric. The entry's own id is used instead.
        own = {k: v for k, v in env.items() if k != "DETECT_MODEL_ID"}
        cfg = config_from_env(dict(own, DETECT_PROFILE=profile))
        same = (cfg.detector, cfg.onnx_model, cfg.onnx_input) == (
            service.detector, service.onnx_model, service.onnx_input)
        return Built(entry.id, entry.summary, make(cfg), _input_size(cfg),
                     cfg.model_id or entry.id, same_as_service=same), None

    return build


def build_manager(cfg: ServiceConfig, sink, *, gate_sink=None, on_fleet_size=None,
                  camera_models=None) -> WorkerManager:
    # Resolve the decode backend ONCE here and tell core what we can actually
    # do. Core hands out the full-resolution main stream only when the reader
    # really can hardware-decode, so this must be the post-resolution value:
    # claiming vaapi without the render node is what used to buy us the main
    # stream AND software decode.
    effective_hwaccel, hw_downgrade = resolve_hwaccel(cfg.hwaccel, device=cfg.device)
    if hw_downgrade:
        log.warning(
            "hwaccel %r unusable — reporting 'cpu' to core so it keeps us on "
            "the substream: %s", cfg.hwaccel, hw_downgrade,
        )
    from .qualcomm_decode import reported_to_core

    provider = HttpCameraProvider(
        cfg.core_url, api_key=cfg.api_key, hwaccel=reported_to_core(effective_hwaccel.value),
    )
    # Region crops match the detector input so the model sees full-detail crops.
    # Crop to the detector's real input. The rfdetr branch was missing, so
    # DETR variants cropped to DETECT_MODEL_SIZE (320) and then upsampled to
    # their 384-560 input — paying DETR-sized inference on 320px of actual
    # detail, throwing away the small-object recall the region sizing exists
    # to protect.
    model_size = _input_size(cfg)
    # #10 Tier-1 dispatch: built only when a KAI-C URL is configured (off by
    # default); see _build_dispatch for what runs in which gate mode.
    dispatcher, router = _build_dispatch(cfg)
    # Best-frame store: retains each track's best crop for on-demand fetch (served
    # on the metrics port at /best_frame). Only built when there's a metrics port to
    # serve it on — no point doing per-frame store work nothing can ever read.
    best_frames = None
    if cfg.metrics_port:
        from .bestframe import BestFrameStore
        # Per-camera quota keeps one busy camera from evicting the rest;
        # the global cap stays as the memory backstop.
        best_frames = BestFrameStore(
            max_per_camera=cfg.bestframe_per_camera,
            # Scale the global backstop with the fleet, or the per-camera
            # quota is unreachable: 20 cameras x 16 = 320 > the old fixed
            # 256, so from camera 17 every put evicted someone.
            max_entries=cfg.bestframe_max_entries,
        )
    # The newest decoded frame per camera, served at /latest_frame: the
    # camera agent's live look reads it instead of opening its own RTSP
    # session (5.6–6.2 s a look on a Ventuno Q; bestframe.LatestFrameStore).
    latest_frames = None
    if cfg.metrics_port:
        from .bestframe import LatestFrameStore
        latest_frames = LatestFrameStore()
    # Events store (RFC-0001 C1): post finished visits + best-frame evidence
    # to core. Best-effort by design — core down loses history, not detection.
    visit_poster = None
    attempt_poster = None
    if cfg.visits_enabled and cfg.core_url:
        from .events_poster import VisitPoster
        visit_poster = VisitPoster(cfg.core_url, cfg.api_key)
        visit_poster.start()
        # Multi-frame OCR: early plate attempts ride their own bounded
        # queue to core's attempt endpoint. Same lifecycle as visits —
        # no core_url, no attempts.
        from .plate_attempts import AttemptPoster
        attempt_poster = AttemptPoster(cfg.core_url, cfg.api_key)
        attempt_poster.start()
    manager = WorkerManager(
        provider, sink,
        enabled=cfg.enabled,
        detector_factory=_detector_factory(cfg),
        on_fleet_size=on_fleet_size,
        camera_models=camera_models,
        model_size=model_size,
        model_id=cfg.model_id,
        best_frames=best_frames,
        latest_frames=latest_frames,
        device=cfg.device,
        hwaccel=cfg.hwaccel,
        decode_skip=cfg.decode_skip,
        detector_pool=cfg.detector_pool,
        start_spread_s=cfg.start_spread_s,
        cv_threads_pinned=_env_int(dict(os.environ), "DETECT_CV_THREADS", 0) > 0,
        decode_threads=cfg.decode_threads,
        rtsp_timeout_s=cfg.rtsp_timeout_s,
        fast_decode=cfg.fast_decode,
        decode_idle=cfg.decode_idle,
        decode_idle_after=cfg.decode_idle_after,
        gate_factory=_gate_factory(cfg),
        gate_sink=gate_sink,
        dispatcher=dispatcher,
        router=router,
        visit_poster=visit_poster,
        attempt_poster=attempt_poster,
        evidence_stream=cfg.evidence_stream,
        evidence_fps=cfg.evidence_fps,
        evidence_idle_after=cfg.evidence_idle_after,
        evidence_max_skew_s=cfg.evidence_max_skew_s,
        evidence_decode=cfg.evidence_decode,
        evidence_nokey_max_gop_s=cfg.evidence_nokey_max_gop_s,
        evidence_match_min=cfg.evidence_match_min,
        sub_min_height=cfg.sub_min_height,
        evidence_debug_dir=cfg.evidence_debug_dir or None,
        evidence_playback=cfg.evidence_playback,
        evidence_hold_s=cfg.evidence_hold_s,
        evidence_fetch_min_interval_s=cfg.evidence_fetch_min_interval_s,
        evidence_fetch_parallel=cfg.evidence_fetch_parallel,
        evidence_stamp_lead_s=cfg.evidence_stamp_lead_s,
    )
    manager.best_frames = best_frames            # expose so main() can serve it
    manager.latest_frames = latest_frames
    # Same reason: main() wires this into /health. It is a LOCAL of this
    # function, so referring to it from main() is a NameError at startup.
    manager.visit_poster = visit_poster
    return manager


# Delay between reconnect attempts. This — not a retry cap — is what keeps a
# misconfigured broker from error-looping hot, while still recovering from an
# ordinary restart whenever it finishes.
_NATS_RECONNECT_WAIT_S = 2.0


def _nats_connect_options(nats_url: str, token: str | None) -> dict:
    """kwargs for ``nats.connect`` against the compose broker.

    The bus runs with token auth (``--auth $INTERNAL_API_KEY`` in
    docker-compose) — connecting without the token is an Authorization
    Violation and the reconnect loop spams the log while every publish is
    silently dropped. Reuse the same INTERNAL_API_KEY the service already
    holds for opennvr-core.

    Reconnects are UNBOUNDED. They used to stop after 10 attempts to keep a
    misconfigured broker from error-looping, but nothing rebuilt the client
    afterwards: an ordinary broker restart that outlasted ten tries left
    every camera's live events dead until the container was restarted. That
    is the wrong trade for a service meant to run for months. The retry WAIT
    is what stops the hot loop; giving up is not.
    """
    opts: dict = {
        "servers": [nats_url],
        "name": "opennvr-tier0",
        "max_reconnect_attempts": -1,     # never stop trying
        "reconnect_time_wait": _NATS_RECONNECT_WAIT_S,
    }
    if token:
        opts["token"] = token
    return opts


def _make_publisher(nats_url: str | None, token: str | None = None):  # pragma: no cover - needs a broker
    """Return (publish_fn, close_fn, connected_fn).

    Best-effort: NATS down never breaks a worker — but ``connected_fn`` feeds
    /health so "down" is VISIBLE instead of silently dropping events."""
    if not nats_url:
        # No bus configured: nothing is published, and saying so keeps
        # tier0_events_published_total honest rather than counting no-ops.
        return (lambda subject, data: False), (lambda: None), (lambda: False)
    import asyncio

    import nats

    loop = asyncio.new_event_loop()
    box: dict = {}

    def _connect_forever():
        """Keep trying the FIRST connect; unbounded reconnects only cover a
        client that connected at least once.

        nats-py's ``max_reconnect_attempts`` governs an ESTABLISHED client.
        If the very first connect raised — the ordinary compose start race,
        where tier0 is up before the broker accepts connections — nothing
        retried, ``box["nc"]`` stayed unset, and publishing was disabled for
        the life of the process. A five-second startup race cost every live
        event, permanently.
        """
        attempt = 0
        while not box.get("stopping"):
            try:
                box["nc"] = loop.run_until_complete(
                    nats.connect(**_nats_connect_options(nats_url, token))
                )
                log.info("connected to NATS at %s", nats_url)
                return True
            except Exception as e:
                attempt += 1
                # Loud once, then occasional: a broker that is simply slow to
                # start must not look the same as one that is misconfigured.
                if attempt == 1 or attempt % 30 == 0:
                    log.warning(
                        "NATS connect to %s failed (attempt %d): %s — retrying "
                        "every %.0fs; publishing is disabled until it succeeds",
                        nats_url, attempt, e, _NATS_RECONNECT_WAIT_S,
                    )
                loop.run_until_complete(asyncio.sleep(_NATS_RECONNECT_WAIT_S))
        return False

    def _serve():
        asyncio.set_event_loop(loop)
        _connect_forever()
        loop.run_forever()

    threading.Thread(target=_serve, name="tier0-nats", daemon=True).start()

    def _note_async_failure(fut) -> None:
        """Count a publish that failed AFTER we handed it to the loop.

        The future is otherwise discarded, so a broker rejecting writes
        looked identical to success from the worker's side.
        """
        try:
            if fut.exception() is not None:
                record_sink_error("bus")
        except Exception:  # pragma: no cover - cancelled/loop torn down
            pass

    def publish(subject: str, data: bytes) -> bool:
        """True iff the payload reached a connected client.

        Returning None here (the old signature) is what let
        ``tier0_events_published_total`` count events that never left the
        process: the sink took "no exception" as "published", and a NATS
        client that had given up reconnecting raised nothing at all.

        Honest limit: True means accepted by the client, not acknowledged
        by the broker — awaiting that would block the frame loop. Failures
        after hand-off are counted asynchronously above instead.
        """
        nc = box.get("nc")
        if nc is None:
            # Counted, not merely absent: "published_total stopped climbing"
            # alone is indistinguishable from every camera going quiet.
            record_sink_error("bus")
            return False                     # never connected, or gave up
        try:
            fut = asyncio.run_coroutine_threadsafe(nc.publish(subject, data), loop)
        except Exception:
            log.debug("bus publish could not be scheduled", exc_info=True)
            return False
        fut.add_done_callback(_note_async_failure)
        return True

    def close() -> None:
        box["stopping"] = True          # break the initial-connect retry loop
        loop.call_soon_threadsafe(loop.stop)

    def connected() -> bool:
        nc = box.get("nc")
        return bool(nc is not None and not getattr(nc, "is_closed", False))

    return publish, close, connected


def main() -> int:  # pragma: no cover - integration entrypoint
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # The detector choice. An administrator's pick in the web interface is
    # kept by core and wins over this install's DETECT_PROFILE; it is read
    # once here, and a later change restarts this process (see the poll
    # below), because a model is never swapped under a running system.
    # DETECT_PROFILE=auto chooses by how many cameras are analysed, so core
    # is also asked for the list before the detector is built.
    from . import metrics as _metrics_mod
    from .overload import OverloadMonitor, OverloadWatch
    from .profiles import (
        CATALOGUE, STEPPED_KEY, DetectorStatus, FleetAdvisor, managed_profile,
        resolve as resolve_profile, selected_profile, wants_camera_count,
    )
    from .providers import fetch_detect_config, post_step_down

    env = dict(os.environ)
    core_url = env.get("OPENNVR_INTERNAL_URL", "http://opennvr-core:8000")
    core_key = env.get("INTERNAL_API_KEY") or None
    enabled = _truthy(env.get("DETECT_PIPELINE_ENABLED", "true"))
    start_conf: dict = {}

    def _first_config():
        conf = fetch_detect_config(core_url, core_key)
        if conf is not None:
            start_conf.update(conf)
        return conf

    managed = read_managed_profile(_first_config)
    if managed:
        log.info("detector profile %s was chosen in the web interface; it replaces "
                 "DETECT_PROFILE=%r from the environment", managed, env.get("DETECT_PROFILE") or "")
        env["DETECT_PROFILE"] = managed
    # A step down recorded after sustained overload (overload.py): auto
    # starts from that model until an administrator takes the step back.
    on_auto = selected_profile(env)[0] == "auto"
    stepped = step_in(start_conf) if on_auto else None
    env.pop(STEPPED_KEY, None)
    if stepped:
        env[STEPPED_KEY] = stepped["to"]
        log.warning(
            "detector profile auto stepped down to %s on %s because this box did not keep "
            "up; it starts from that model. Take the step back on the AI page.",
            CATALOGUE[stepped["to"]].summary, stepped.get("at") or "an earlier run",
        )
    cameras = None
    advisor = None
    if wants_camera_count(env) and enabled:
        cameras = count_analysed_cameras(HttpCameraProvider(core_url, api_key=core_key, timeout=3.0))
        advisor = FleetAdvisor(env, resolve_profile(env, cameras=cameras, say=False))
    cfg = config_from_env(env, cameras=cameras)
    overload = OverloadMonitor()
    _metrics_mod.load_listener = overload.report
    detector_status = DetectorStatus(
        env, cameras=cameras, managed=managed, detector=cfg.detector,
        model_id=cfg.model_id or "", advisor=advisor, overload=overload, stepped=stepped,
    )
    if stepped and (detector_status.running is None
                    or detector_status.running.id != stepped["to"]):
        # Recorded, but not what auto runs here (the file is gone, or auto
        # chose a model past it for this many cameras): not in effect.
        detector_status.stepped = None
    # Cap OpenCV's intra-op threads. cv2.dnn defaults to every core, which
    # starves CPU-bound co-tenants (the camera-agent's adapters) far more
    # than it helps a 320px detector. 0 disables the cap.
    # Same variable _detector_pool_from_env reads through the safe helper.
    # Reading it raw here crash-looped the container on an empty or
    # typo'd value — and "declared but empty" is what compose passes for
    # an unset ${VAR}, so env.get's default never applies.
    # Unset means "let the manager size it to the fleet" (see
    # WorkerManager._tune_inference_threads): a fixed cap is right for many
    # cameras and wastes most of the box for one. An explicit value is
    # honoured and never retuned.
    threads = _env_int(dict(os.environ), "DETECT_CV_THREADS", 0)
    if threads > 0:
        try:
            import cv2

            cv2.setNumThreads(threads)
        except Exception:  # cv2 optional (stub/hog detectors)
            pass
    # The flavour this image was built as and the providers it was asked
    # for, on the first line: a `-qualcomm` image started without the
    # overlay says "flavour=qualcomm providers=(default)" here, which is
    # the whole diagnosis, instead of eighteen capacity warnings later.
    log.info("tier0 service starting (enabled=%s, detector=%s, hwaccel=%s, cv_threads=%s, "
             "flavour=%s, providers=%s)",
             cfg.enabled, cfg.detector, cfg.hwaccel, threads or "uncapped",
             os.environ.get("OPENNVR_ACCEL_FLAVOUR") or "cpu",
             cfg.onnx_providers or "(default)")

    publish, close, nats_connected = _make_publisher(
        cfg.nats_url, os.environ.get("NATS_TOKEN") or cfg.api_key
    )
    # A camera's own detector profile (its detection settings): the extra
    # models, loaded only when a camera asks for one.
    from .camera_models import CameraModels

    camera_models = CameraModels(
        camera_model_builder(env, cfg),
        detector_status.running.id if detector_status.running else None,
        pool=cfg.detector_pool,
    )
    manager = build_manager(cfg, EventSink(publish), gate_sink=GateEventSink(publish),
                            on_fleet_size=detector_status.on_fleet_size,
                            camera_models=camera_models)
    detector_status.camera_models = lambda: camera_models.report(set(manager.running_ids()))
    detector_status.idle_models = lambda: camera_models.idle(set(manager.running_ids()))

    # Probe the detector factory ONCE so /health (and the log) can tell the
    # truth about degradation: requested onnx but got the stub means the model
    # is missing/broken — the container would otherwise sit "healthy" while
    # detecting nothing (the exact zombie QA found).
    detector_actual = type(_detector_factory(cfg)()).__name__
    detector_status.loaded = detector_actual
    from .health import HealthState, evaluate as health_evaluate
    from .metrics import newest_frame_age_s, stale_cameras
    hstate = HealthState(
        enabled=cfg.enabled,
        detector_requested=cfg.detector,
        detector_actual=detector_actual,
        nats_configured=bool(cfg.nats_url),
        nats_connected=nats_connected,
        workers_running=lambda: len(manager.running_ids()),
        newest_frame_age_s=newest_frame_age_s,
        stale_cameras=stale_cameras,
        visits_running=(
            manager.visit_poster.is_alive
            if getattr(manager, "visit_poster", None) is not None else None
        ),
    )

    # Effective config — one truthful block. Half of every support/QA thread
    # was "what state is it in"; this answers it at startup and at /health.
    log.info(
        "tier0 effective config:\n"
        "  enabled            = %s\n"
        "  detector           = %s (loaded: %s)\n"
        "  onnx backend       = %s  providers = %s\n"
        "  hwaccel            = %s\n"
        "  gate mode          = %s\n"
        "  tier1 dispatch     = %s\n"
        "  event bus          = %s\n"
        "  metrics/health     = %s\n"
        "  visit persistence  = %s\n"
        "  cv threads         = %s",
        cfg.enabled,
        cfg.detector, detector_actual,
        cfg.onnx_backend, cfg.onnx_providers or "(default)",
        cfg.hwaccel,
        cfg.gate_mode,
        cfg.dispatch_kaic_url or "off",
        cfg.nats_url or "unconfigured",
        f":{cfg.metrics_port}/metrics,/health,/best_frame,/latest_frame" if cfg.metrics_port else "off",
        "on (events store)" if cfg.visits_enabled else "off",
        threads or "uncapped",
    )

    if cfg.metrics_port:
        from .metrics import serve_metrics
        serve_metrics(
            cfg.metrics_port,
            best_frames=getattr(manager, "best_frames", None),
            latest_frames=getattr(manager, "latest_frames", None),
            health_fn=lambda: health_evaluate(hstate),
            detector_fn=detector_status.document,
        )
        log.info("tier0 metrics on :%d/metrics (+ /health, /detector, /best_frame, /latest_frame)", cfg.metrics_port)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    # Guided promotion: the admin's gate-mode choice lives in core's DB
    # (set from the Compute-gated panel). Poll it on the same tick as camera
    # reconcile and apply changes live — no redeploy. Env stays the bootstrap
    # default; a DB override wins once set.
    effective_mode = cfg.gate_mode

    def _poll_gate_override() -> None:
        nonlocal effective_mode, cfg
        from dataclasses import replace

        conf = fetch_detect_config(cfg.core_url, cfg.api_key)
        if not conf:
            return
        if profile_changed(conf, managed):
            # Chosen (or cleared) in the web interface since this process
            # started. Leave cleanly; the supervisor (Docker's restart
            # policy) starts it again and the new choice is read above.
            log.warning(
                "detector profile changed in the web interface (%s -> %s): restarting "
                "the detector to apply it", managed or "install setting",
                managed_profile(conf) or "install setting",
            )
            stop.set()
            return
        if step_changed(conf, stepped, auto=on_auto):
            log.warning("the step down of detector profile auto was %s in the web "
                        "interface: restarting the detector to apply it",
                        "taken back" if step_in(conf) is None else "changed")
            stop.set()
            return
        override = (conf.get("gate_mode") or "").strip().lower()
        if not override or override == effective_mode:
            return
        log.info("tier0 gate mode change (managed): %s -> %s", effective_mode, override)
        cfg = replace(cfg, gate_mode=override)
        dispatcher, router = _build_dispatch(cfg)
        manager.apply_gate_change(_gate_factory(cfg), dispatcher=dispatcher, router=router)
        effective_mode = override

    # Sustained overload (overload.py): say so once per verdict; on auto,
    # record the step with core and leave, to be started on the faster model.
    overload_watch = OverloadWatch(
        detector_status.advice,
        lambda entry_id: CATALOGUE[entry_id].summary if entry_id in CATALOGUE else entry_id,
        lambda step: post_step_down(cfg.core_url, cfg.api_key, step),
        stop.set,
        cameras=lambda: detector_status.cameras,
    )

    try:
        while not stop.is_set():
            try:
                _poll_gate_override()
            except Exception:
                log.exception("gate-override poll failed; keeping current mode")
            try:
                if cfg.enabled and not stop.is_set():
                    running = detector_status.running
                    overload_watch.tick(running.id if running else None)
            except Exception:
                log.exception("overload watch failed")
            try:
                manager.reconcile()
            except Exception:
                log.exception("reconcile failed; will retry")
            # Jitter the tick so this process does not poll core in lockstep
            # with anything else that restarted alongside it, and so a fleet
            # that gave up together does not all re-queue on the same instant.
            stop.wait(cfg.refresh_seconds * random.uniform(0.85, 1.15))
    finally:
        manager.stop()
        close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
