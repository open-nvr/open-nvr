# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Camera discovery via OpenNVR's existing internal endpoint.

Reuses opennvr-core's ``GET /api/v1/internal/camera-agent/cameras`` — the same
internal, ``X-Internal-Api-Key``-authenticated endpoint the camera-agent uses. It
already resolves each active camera to a pullable ``frame_url`` (the MediaMTX tap
with a signed JWT — i.e. OpenNVR keeps ownership of the single camera connection —
or the stored RTSP URL as a fallback). So the Tier-0 service needs **no new
server endpoint**: it consumes the exact frame source OpenNVR already exposes.

Stdlib-only (urllib); the opener is injectable for tests. Discovery failure
returns ``None`` — distinct from ``[]`` (genuinely no cameras) — so the
manager keeps its current workers and retries next tick.
"""
from __future__ import annotations

import json
import logging
import os
import urllib.request

from .masks import parse_motion_masks, parse_object_masks
from .service import CameraSpec
from .tuning import parse_tuning

log = logging.getLogger("detect_pipeline.providers")

DEFAULT_PATH = "/api/v1/internal/camera-agent/cameras"


class HttpCameraProvider:
    """Reads active cameras (as frame sources) from opennvr-core."""

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        *,
        path: str = DEFAULT_PATH,
        opener=None,
        timeout: float = 10.0,
        hwaccel: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.path = path
        self._opener = opener or urllib.request.urlopen
        self.timeout = timeout
        # Our RESOLVED decode backend, sent with every discovery request. Core
        # picks the tap stream from it: full-resolution main only when the
        # reader can genuinely hardware-decode. Must be the effective value
        # (post resolve_hwaccel), never the configured one — reporting an
        # intent we cannot honour is the whole bug this closes.
        self.hwaccel = hwaccel
        # Rows already reported as unusable — warn once, not every tick.
        self._warned_bad_rows: set = set()

    def list_cameras(self) -> list[CameraSpec] | None:
        req = urllib.request.Request(f"{self.base_url}{self.path}")
        if self.api_key:
            req.add_header("X-Internal-Api-Key", self.api_key)
        if self.hwaccel:
            req.add_header("X-Detect-Hwaccel", self.hwaccel)
        try:
            with self._opener(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            log.warning("camera discovery failed at %s%s", self.base_url, self.path, exc_info=True)
            return None
        # Parse per ROW. A single malformed camera — frame_url absent because
        # MediaMTX has not published that path yet, a null fps, a row caught
        # mid-provisioning — used to raise inside the comprehension and make
        # the whole call return None. reconcile reads None as "discovery
        # failed, keep the current workers and come back later", so it also
        # stopped refreshing _latest_url: every tap JWT then aged out and, an
        # hour later, the ENTIRE fleet was dark with nothing in the log but a
        # repeating warning. One bad row must cost one camera, not all of them.
        specs: list[CameraSpec] = []
        for c in data.get("cameras", []) or []:
            try:
                specs.append(_to_spec(c))
            except Exception:
                cid = c.get("camera_id") if isinstance(c, dict) else None
                if cid not in self._warned_bad_rows:
                    self._warned_bad_rows.add(cid)
                    log.warning(
                        "skipping unusable camera row %r from discovery; the rest "
                        "of the fleet is unaffected", cid, exc_info=True,
                    )
        return specs


def _default_fps() -> int:
    """Per-camera analysis rate: DETECT_FPS env, else 5 (Frigate's default; 2 on
    a CPU-only box that needs the headroom — the camera's detection settings
    override it per camera).

    Detection runs on every analyzed frame the gate lets through, so this
    is the single biggest CPU dial the pipeline has; CPU scales ~linearly
    with it. 5 is what the tracker, the gate and the plate reader are tuned
    against; a laptop, a macOS/Windows Docker install (the VM has no GPU)
    or a CPU-only box short of headroom lowers it to 2. Clamped to
    [1, 30]; a camera dict carrying an explicit per-camera ``fps`` still
    wins.
    """
    try:
        fps = int(os.environ.get("DETECT_FPS", "5"))
    except ValueError:
        log.warning("DETECT_FPS=%r is not an integer; using 5",
                    os.environ.get("DETECT_FPS"))
        return 5
    return max(1, min(30, fps))


# Skills whose consumers ride the Tier-0 detection stream. Used ONLY by the
# opt-in DETECT_SKIP_UNASSIGNED mode: a camera whose assignments contain
# none of these (e.g. LPR-only) can skip Tier-0 analysis entirely — a CPU
# saving. Kept deliberately broad, and the mode ships OFF, because Tier-0
# feeds many subscribers (footage-search indexes everything, the agent's
# events skill reads every camera): skipping must be an explicit operator
# choice, never an inference.
DETECTION_SHAPED_SKILLS: frozenset[str] = frozenset({
    "object_detection", "occupancy_counting", "people_counting",
    "line_crossing", "intrusion_detection", "loitering_detection",
    "abandoned_object", "package_delivery", "smart_doorbell",
    "footage_search", "motion_detection",
    # The face route starts from Tier-0's person tracks.
    "face_recognition",
})


def _skip_unassigned() -> bool:
    """DETECT_SKIP_UNASSIGNED=true opts in to skipping cameras whose
    assignments are detection-free. Default OFF (see above)."""
    return os.environ.get("DETECT_SKIP_UNASSIGNED", "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _clean_labels(raw: object) -> frozenset[str]:
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset()
    return frozenset(str(s).strip().lower() for s in raw if str(s).strip())


def _assignment_view(
    c: dict,
) -> tuple[frozenset[str] | None, bool, frozenset[str] | None, frozenset[str] | None]:
    """(per-camera labels, analyze, skills, extra labels) from a camera
    dict's ``assignments``.

    Two label sources, with opposite meanings:

    * ``labels`` on the ``object_detection`` entry is the operator's
      NARROWING — "camera 4 wants person + truck" — and REPLACES the
      global DETECT_LABELS for that camera only (unset → global applies,
      as ever).
    * ``labels`` on ANY OTHER entry is an app's WIDENING: core fills an
      app pick's labels from the app manifest's ``tier0_labels`` (the
      classes the app needs Tier-0 to track — a bag, a parcel — that the
      global set does not name). These are ADDED to whatever the camera
      would otherwise track, never a replacement, so an operator's
      narrowing still stands for what it names and an app still sees
      its classes. Returned separately (``extra``) rather than merged
      here because "narrowed to None" means "the global set" and the
      global set lives with the worker (``service.allowed_labels_for``),
      which is where the union is taken.

    ``analyze`` stays True unless the opt-in skip mode is on AND the
    camera carries assignments, none of them detection-shaped. The
    back-compat rule everywhere: NO assignments = no restriction declared
    = analyze with global labels, exactly as before assignments existed.
    """
    assignments = c.get("assignments")
    if not isinstance(assignments, list) or not assignments:
        return None, True, None, None
    labels: frozenset[str] | None = None
    extra: set[str] = set()
    skills: set[str] = set()
    for a in assignments:
        if not isinstance(a, dict):
            continue
        skill = str(a.get("skill", "")).strip().lower()
        if not skill:
            continue
        skills.add(skill)
        if skill == "object_detection":
            if a.get("labels"):
                labels = _clean_labels(a["labels"]) or None
        else:
            extra |= _clean_labels(a.get("labels"))
    analyze = True
    if _skip_unassigned() and skills and not (skills & DETECTION_SHAPED_SKILLS):
        analyze = False
        log.info(
            "tier0: skipping %s — assignments (%s) need no Tier-0 detection "
            "and DETECT_SKIP_UNASSIGNED is on",
            c.get("camera_id"), ", ".join(sorted(skills)),
        )
    return labels, analyze, (frozenset(skills) or None), (frozenset(extra) or None)


def _skill_adapters(c: dict) -> frozenset[tuple[str, str]] | None:
    """``(skill, adapter)`` pairs a camera's assignment entries name.

    A claim may say which adapter serves its skill on this camera
    (``{"skill": "face_recognition", "adapters": ["insightface_x"]}``):
    face apps each keep their own gallery, so the platform cannot pick
    one. None when no entry names an adapter."""
    assignments = c.get("assignments")
    if not isinstance(assignments, list):
        return None
    pairs: set[tuple[str, str]] = set()
    for a in assignments:
        if not isinstance(a, dict):
            continue
        skill = str(a.get("skill", "")).strip().lower()
        adapters = a.get("adapters")
        if not skill or not isinstance(adapters, (list, tuple)):
            continue
        for ad in adapters:
            name = str(ad).strip()
            if name:
                pairs.add((skill, name))
    return frozenset(pairs) or None


# Cameras already warned about a missing/garbled open_nvr_camera_id — the
# provider re-fetches every reconcile tick, so warn once per handle, not
# once per 30 seconds.
_warned_no_nvr_id: set[str] = set()


def _to_spec(c: dict) -> CameraSpec:
    # The endpoint returns active cameras with a resolved ``frame_url``. All
    # active cameras are analyzed by default (on-by-default); an ``analyze`` flag
    # is honoured if the endpoint ever adds per-camera opt-out.
    labels, assignment_analyze, skills, extra_labels = _assignment_view(c)
    # Core's numeric Camera.id, sent alongside the "cam{id}" handle — the
    # events store keys on the number (see CameraSpec.nvr_camera_id). The
    # str() round-trip rejects bools/floats (int(True) == 1 would file
    # events under camera 1) instead of silently accepting them.
    handle = str(c.get("camera_id"))
    try:
        nvr_id = int(str(c["open_nvr_camera_id"]))
        _warned_no_nvr_id.discard(handle)   # healed — re-warn if it breaks again
    except (KeyError, TypeError, ValueError):
        nvr_id = None
        if handle not in _warned_no_nvr_id:
            _warned_no_nvr_id.add(handle)
            log.warning(
                "camera %s: no usable open_nvr_camera_id (%r) — visit posts "
                "will fall back to parsing the handle",
                handle, c.get("open_nvr_camera_id"),
            )
    tuning = parse_tuning(c.get("detection"))
    return CameraSpec(
        camera_id=str(c["camera_id"]),
        nvr_camera_id=nvr_id,
        name=c.get("name", str(c["camera_id"])),
        substream_url=c["frame_url"],
        analyze=bool(c.get("analyze", True)) and assignment_analyze,
        width=c.get("width"),
        height=c.get("height"),
        fps=tuning.fps if tuning.fps is not None else int(c.get("fps", _default_fps())),
        hwaccel=(c.get("hwaccel") or None),   # None = not declared → global applies
        labels=labels,
        extra_labels=extra_labels,
        skills=skills,
        skill_adapters=_skill_adapters(c),
        # Core offers the main tap beside a sub tap so evidence can be cut
        # at full resolution (evidence.py). Absent on older cores and on
        # cameras whose frame_url already IS the main stream.
        evidence_url=(str(c.get("evidence_url")).strip() or None)
        if c.get("evidence_url") else None,
        # The recorder's playback endpoint for this camera's main stream
        # (playback.py): evidence of the same moment, asked for after the
        # fact. Absent on older cores and when there is no second stream.
        playback_url=(str(c.get("playback_url")).strip() or None)
        if c.get("playback_url") else None,
        # The operator's masks (masks.py). Absent on older cores = none.
        motion_masks=parse_motion_masks(c.get("motion_masks")),
        object_masks=parse_object_masks(c.get("object_masks")),
        # This camera's overrides of the global knobs (tuning.py); the
        # per-camera fps there wins over the listing's fps and the env.
        tuning=tuning,
        # An app keeps this camera at full decode right now (a class
        # running). Absent on older cores = no lease.
        stay_active=c.get("stay_active") is True,
    )


DETECT_CONFIG_PATH = "/api/v1/internal/camera-agent/detect-config"


def fetch_detect_config(
    base_url: str,
    api_key: str | None = None,
    *,
    opener=None,
    timeout: float = 5.0,
) -> dict | None:
    """Fetch the managed Tier-0 config override from core (guided promotion).

    Returns e.g. ``{"gate_mode": "enforce"}`` — ``gate_mode: None`` means "no
    override, follow env". Any failure returns None (caller keeps current
    settings; this must never disturb the pipeline)."""
    _opener = opener or urllib.request.urlopen
    req = urllib.request.Request(f"{base_url.rstrip('/')}{DETECT_CONFIG_PATH}")
    if api_key:
        req.add_header("X-Internal-Api-Key", api_key)
    try:
        with _opener(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        log.debug("detect-config fetch failed", exc_info=True)
        return None


DETECT_STEP_DOWN_PATH = "/api/v1/internal/camera-agent/detect-step-down"


def post_step_down(
    base_url: str,
    api_key: str | None,
    record: dict,
    *,
    opener=None,
    timeout: float = 5.0,
) -> bool:
    """Record with core that ``auto`` steps down to a faster model
    (overload.py). True only when core stored it: the caller steps down on
    True and stays as it is on False, because a step that is not recorded
    would be undone by the next start and never shown to anyone."""
    _opener = opener or urllib.request.urlopen
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{DETECT_STEP_DOWN_PATH}",
        data=json.dumps(record).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    if api_key:
        req.add_header("X-Internal-Api-Key", api_key)
    try:
        with _opener(req, timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        log.debug("detect-step-down post failed", exc_info=True)
        return False
