# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Detector catalogue and profiles: one setting in place of six.

Choosing a detector by hand means getting six settings right together: the
family, the model file, its input square, a confidence floor that differs
per family, the backend and the execution provider. A wrong combination is
not an error, it is a detector that quietly finds less (a YOLOX model at the
default detector's 0.4 floor) or nothing (a model compiled for one chip
started on another).

So the settings travel together, as one **catalogue entry** per model, and
the operator states an intent, ``DETECT_PROFILE``:

    auto       the best entry for this hardware whose files are present
    accurate   the most accurate entry for this hardware
    fast       the cheapest entry for this hardware: more cameras per box
    classic    YOLO26n, the detector every release so far has shipped

``DETECT_PROFILE`` unset keeps the hand-set ``DETECT_*`` values exactly as
they were; nothing changes for an existing install.

The hardware is the image flavour (``OPENNVR_ACCEL_FLAVOUR``: ``qualcomm``,
``intel``, …; anything without its own row is ``cpu``). An entry only enters
this file with measured numbers behind it; ``models/README.md`` has them.

Model files are looked up in two places, in this order: ``DETECT_WEIGHTS_DIR``
(default ``/app/model_weights``, the weights volume) and ``DETECT_MODELS_DIR``
(default ``/app/models``, where the Qualcomm overlay mounts the repository's
``detect-pipeline/models`` read-only). The volume comes first so a file an
operator put there wins over the one that came with the checkout.

``auto`` skips an entry whose file is missing, or that was compiled for
another chip than this one (``/sys/devices/soc0/machine``), and says so,
ending at ``classic``. A profile named outright is not second-
guessed: if its file is missing the detector fails the usual way (stub, and
the health check reports it), because quietly running a different model
than the one asked for is the failure this module exists to prevent.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass

log = logging.getLogger("detect_pipeline.profiles")

DEFAULT_WEIGHTS_DIR = "/app/model_weights"
DEFAULT_MODELS_DIR = "/app/models"
PROFILE_NAMES = ("auto", "accurate", "fast", "classic")


@dataclass(frozen=True)
class CatalogueEntry:
    """Everything needed to run one model correctly."""

    id: str
    summary: str
    licence: str             # of the weights
    family: str              # DETECT_DETECTOR
    file: str                # relative to the weights directory
    input: int               # DETECT_ONNX_INPUT
    conf: float              # the floor this model was measured at
    backend: str | None = None      # DETECT_ONNX_BACKEND; None = leave as configured
    providers: str | None = None    # DETECT_ONNX_PROVIDERS; None = leave as configured
    soc: str | None = None          # the one chip a precompiled build runs on


CATALOGUE: dict[str, CatalogueEntry] = {
    e.id: e
    for e in (
        CatalogueEntry(
            id="yolo26n",
            summary="YOLO26n",
            licence="AGPL-3.0 (Ultralytics)",
            family="onnx", file="yolo26n.onnx", input=640, conf=0.4,
        ),
        CatalogueEntry(
            id="yolox-tiny",
            summary="YOLOX-tiny",
            licence="Apache-2.0 (Megvii)",
            family="yolox", file="yolox_tiny.onnx", input=416, conf=0.6,
        ),
        CatalogueEntry(
            id="yolox-m-qcs8275-w8a8",
            summary="YOLOX-m, 8-bit, compiled for the QCS8275 NPU",
            licence="Apache-2.0 (Megvii)",
            family="yolox", file="yolox-m-qcs8275/w8a8/model.onnx", input=640, conf=0.6,
            backend="ort", providers="QNNExecutionProvider:htp", soc="QCS8275",
        ),
        CatalogueEntry(
            id="yolox-s-qcs8275-w8a8",
            summary="YOLOX-s, 8-bit, compiled for the QCS8275 NPU",
            licence="Apache-2.0 (Megvii)",
            family="yolox", file="yolox-s-qcs8275/w8a8/model.onnx", input=640, conf=0.6,
            backend="ort", providers="QNNExecutionProvider:htp", soc="QCS8275",
        ),
    )
}

#: hardware -> profile -> catalogue ids, best first. ``auto`` walks its list
#: and takes the first whose file is present; the others take the first.
#:
#: cpu: no Apache-2.0 model has beaten YOLO26n at its CPU cost on our labels
#: yet, so ``accurate`` and ``auto`` stay on it there; YOLOX-tiny costs the
#: same and finds somewhat less, which is why it is only ``fast``.
PROFILES: dict[str, dict[str, tuple[str, ...]]] = {
    "qualcomm": {
        "auto": ("yolox-m-qcs8275-w8a8", "yolox-s-qcs8275-w8a8", "yolo26n"),
        "accurate": ("yolox-m-qcs8275-w8a8",),
        "fast": ("yolox-s-qcs8275-w8a8",),
        "classic": ("yolo26n",),
    },
    "cpu": {
        "auto": ("yolo26n",),
        "accurate": ("yolo26n",),
        "fast": ("yolox-tiny",),
        "classic": ("yolo26n",),
    },
}


def hardware_of(env: Mapping[str, str]) -> str:
    """The row of ``PROFILES`` this image belongs to."""
    flavour = (env.get("OPENNVR_ACCEL_FLAVOUR") or "cpu").strip().lower()
    return flavour if flavour in PROFILES else "cpu"


SOC_FILE = "/sys/devices/soc0/machine"


def read_soc(path: str = SOC_FILE) -> str:
    """The chip's name as the kernel reports it ("QCS8275"), or "" when it
    does not say (not a Qualcomm board, or the file is hidden)."""
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            return f.read().strip().upper()
    except OSError:
        return ""


def wrong_chip(entry: CatalogueEntry, soc: str) -> bool:
    """True when the entry was compiled for a chip and this is known to be
    another. An unknown chip is not "wrong": nothing is ruled out on a guess."""
    return bool(entry.soc and soc and entry.soc.upper() != soc.upper())


def _path(entry: CatalogueEntry, env: Mapping[str, str], exists=os.path.exists) -> str:
    """Where the entry's file is: the first search directory that has it,
    or its place in the weights directory when none does (so the "not found"
    message names the place an operator would put it)."""
    dirs = [
        (env.get("DETECT_WEIGHTS_DIR") or DEFAULT_WEIGHTS_DIR).strip(),
        (env.get("DETECT_MODELS_DIR") or DEFAULT_MODELS_DIR).strip(),
    ]
    for d in dirs:
        candidate = os.path.join(d, entry.file)
        if exists(candidate):
            return candidate
    return os.path.join(dirs[0], entry.file)


def resolve(env: Mapping[str, str], exists=os.path.exists, soc: str | None = None,
            ) -> CatalogueEntry | None:
    """The catalogue entry ``DETECT_PROFILE`` selects, or None when it is
    unset or not a profile (logged: a typo must not change the detector)."""
    raw = (env.get("DETECT_PROFILE") or "").strip().lower()
    if not raw:
        return None
    if raw not in PROFILE_NAMES:
        log.error(
            "DETECT_PROFILE=%r is not one of %s; ignoring it and using the DETECT_* "
            "settings as they are.", raw, ", ".join(PROFILE_NAMES),
        )
        return None
    hardware = hardware_of(env)
    ids = PROFILES[hardware][raw]
    if raw != "auto":
        return CATALOGUE[ids[0]]
    soc = read_soc() if soc is None else soc
    for i in ids:
        entry = CATALOGUE[i]
        if wrong_chip(entry, soc):
            log.info(
                "detector profile auto (%s): %s is compiled for %s and this chip is %s; "
                "trying the next", hardware, entry.summary, entry.soc, soc,
            )
            continue
        path = _path(entry, env, exists)
        if exists(path):
            return entry
        log.info(
            "detector profile auto (%s): %s is not installed (%s missing); trying the next",
            hardware, entry.summary, path,
        )
    return CATALOGUE[ids[-1]]       # nothing present: fail on the last, visibly


def apply_profile(env: Mapping[str, str], exists=os.path.exists, soc: str | None = None,
                  ) -> dict[str, str]:
    """``env`` with the detector settings of the selected profile written in.

    Returns a copy; the input is never changed. With no profile the copy is
    identical, so callers can apply this unconditionally. A profile is
    authoritative for the settings it owns: a ``DETECT_CONF`` left over in
    ``.env`` from another detector is replaced, and named in the log, because
    a floor tuned for one family is wrong for another.
    """
    out = dict(env)
    soc = read_soc() if soc is None else soc
    entry = resolve(env, exists, soc)
    if entry is None:
        return out
    profile = (env.get("DETECT_PROFILE") or "").strip().lower()
    # A named profile is not swapped for another, so say loudly why it is
    # about to fail: the detector's own message for a missing file is a
    # warning that does not mention the profile.
    path = _path(entry, env, exists)
    if not exists(path):
        log.error(
            "DETECT_PROFILE=%s needs %s, which is not installed: no %s under %s or %s. "
            "DETECTION WILL BE OFF until the file is there or the profile is changed.",
            profile, entry.summary, entry.file,
            (env.get("DETECT_WEIGHTS_DIR") or DEFAULT_WEIGHTS_DIR).strip(),
            (env.get("DETECT_MODELS_DIR") or DEFAULT_MODELS_DIR).strip(),
        )
    elif wrong_chip(entry, soc):
        log.error(
            "DETECT_PROFILE=%s runs %s, compiled for %s, and this chip is %s: it will "
            "not load and DETECTION WILL BE OFF. Use DETECT_PROFILE=classic here.",
            profile, entry.summary, entry.soc, soc,
        )
    wanted = {
        "DETECT_DETECTOR": entry.family,
        "DETECT_ONNX_MODEL": path,
        "DETECT_ONNX_INPUT": str(entry.input),
        "DETECT_CONF": str(entry.conf),
    }
    if entry.backend:
        wanted["DETECT_ONNX_BACKEND"] = entry.backend
    if entry.providers:
        wanted["DETECT_ONNX_PROVIDERS"] = entry.providers
    previous = (env.get("DETECT_CONF") or "").strip()
    if previous:
        try:
            differs = abs(float(previous) - entry.conf) > 1e-9
        except ValueError:
            differs = True
        if differs:
            log.warning(
                "DETECT_CONF=%s is ignored: DETECT_PROFILE=%s runs %s at its measured "
                "floor of %s. Unset DETECT_PROFILE to tune the detector by hand.",
                previous, profile, entry.summary, entry.conf,
            )
    out.update(wanted)
    if not (env.get("DETECT_MODEL_ID") or "").strip():
        out["DETECT_MODEL_ID"] = entry.id
    log.info(
        "detector profile %s on %s: %s (weights %s), floor %s",
        profile, hardware_of(env), entry.summary, entry.licence, entry.conf,
    )
    return out
