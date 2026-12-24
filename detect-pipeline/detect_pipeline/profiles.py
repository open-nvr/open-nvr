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

    auto       the best entry for this hardware whose files are present and
               that holds the number of cameras this box analyses
    accurate   the most accurate entry for this hardware
    fast       the cheapest entry for this hardware: more cameras per box
    classic    YOLO26n, the detector every release so far has shipped
    aerial     a YOLO26n trained on drone footage, for a camera that looks
               straight down (a drone, a mast over a car park); never chosen
               by ``auto``: a model for the view from above, not a better one
    seabed     a YOLOX-s trained on underwater footage from small ROVs: litter
               by item and material, animals, plants and the vehicle's own
               parts; never chosen by ``auto``, for the same reason
    pool       a YOLOX-s trained on swimming pools seen from above: people
               in the water, at the surface or under it, and their heads;
               never chosen by ``auto``, for the same reason
    pool-underwater
               a YOLOX-s trained on one pool filmed from under the water: a
               person named ``swimming``, ``struggling`` or ``drowning``;
               never chosen by ``auto``, for the same reason
    pool-distress
               a YOLOX-s trained on pools seen from many kinds of camera,
               over and under the water: a person named ``swimming`` or
               ``distress``; never chosen by ``auto``, for the same reason
    aerial-yolox
               the same job built on YOLOX: a YOLOX-s trained on the same
               footage, split and classes. Its weights are OpenNVR's own
               (AGPL-3.0-or-later, or a commercial licence from us), with
               no part from Ultralytics

    manual     the hand-set ``DETECT_*`` values, exactly as written

``DETECT_PROFILE`` unset means ``manual``, except on hardware with a default
profile (``DEFAULT_PROFILE``: the Qualcomm and CPU images run ``auto``, the
Intel image does not until YOLOX-tiny has been measured there). The default
steps aside for an operator who chose a detector by hand: it applies only
while ``DETECT_DETECTOR`` and the model file are the stock ones, and when
all it would select is the stock model it changes nothing at all.

``auto`` and the camera count. Each compiled entry carries the number of
busy cameras it was measured to hold on its chip (4 frames a second, 3
crops a frame, every camera busy at once). ``auto`` takes the first entry
that holds the cameras core lists for analysis when the service starts.
The model is chosen once, at start: a detector that changed under a running
system would change what is detected with nobody having asked. When the
count later crosses a line, the log says which model ``auto`` would now run
and that a restart of the detector makes the change.

The hardware is the image flavour (``OPENNVR_ACCEL_FLAVOUR``: ``qualcomm``,
``intel``, …; anything without its own row is ``cpu``). An entry only enters
this file with measured numbers behind it; ``models/README.md`` has them.

Model files are looked up in two places, in this order: ``DETECT_WEIGHTS_DIR``
(default ``/app/model_weights``, the weights volume) and ``DETECT_MODELS_DIR``
(default ``/app/models``: the CPU and Intel images carry YOLOX-tiny there,
and the Qualcomm overlay mounts the repository's ``detect-pipeline/models``
over it read-only). Of two copies, the one whose files
pass the checksums below is used; a copy in the volume that does not pass
never hides a good one from the checkout.

``auto`` skips an entry whose file is missing, that was compiled for
another chip than this one (``/sys/devices/soc0/machine``), or whose files
are not the build this version was measured with (``checksums``), and says
so, ending at ``classic``.

Checksums. A compiled entry lists the SHA-256 of each of its files. The
catalogue is in the image and the files come with the checkout, so the
check is that the two belong together: a half-finished checkout, a file
replaced by hand, or models from another release are caught before the
detector starts, with the reason in the log. An entry without checksums
(the stock model, which operators re-export) is not checked. A profile named outright is not second-
guessed: if its file is missing the detector fails the usual way (stub, and
the health check reports it), because quietly running a different model
than the one asked for is the failure this module exists to prevent.
"""
from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass

log = logging.getLogger("detect_pipeline.profiles")

DEFAULT_WEIGHTS_DIR = "/app/model_weights"
DEFAULT_MODELS_DIR = "/app/models"
PROFILE_NAMES = ("auto", "accurate", "fast", "classic", "aerial", "aerial-yolox", "seabed", "pool", "pool-underwater",
                 "pool-distress")
#: Set by the service, not by hand: the entry ``auto`` stepped down to after
#: sustained overload (overload.py). ``auto`` starts from it.
STEPPED_KEY = "DETECT_AUTO_STEPPED_TO"
MANUAL_NAMES = ("manual", "off", "none")
STOCK_ID = "yolo26n"
#: image flavour -> the profile an unset DETECT_PROFILE means there. The
#: Intel image is not here: YOLOX-tiny has not been run through OpenVINO, so
#: an install that says nothing keeps the model it has.
DEFAULT_PROFILE: dict[str, str] = {"qualcomm": "auto", "cpu": "auto"}


@dataclass(frozen=True)
class Measured:
    """What an entry scored, for a person choosing between entries.

    Found = share of the labelled objects detected at IoU 0.5 through this
    pipeline (motion crops, 2 fps) on our label set: 445 people and 125
    vehicles on 125 frames of three clips. ``models/README.md`` has the
    method and the full table.
    """

    people_found: int                # percent
    vehicles_found: int              # percent
    false_alarms: int                # on the 125 frames
    ms_per_crop: tuple[float, float]  # lowest and highest seen, on ``timed_on``
    timed_on: str


QCS8275_NPU = "Ventuno Q (QCS8275 NPU, shared with a running stack)"
# The CPU image under Docker on an Apple M1 Pro. A CPU time holds for that
# host only; it is here to compare entries timed the same way, not as a
# promise for another machine.
M1_DOCKER_CPU = "Apple M1 Pro, 4 threads, CPU image in Docker"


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
    max_cameras: int | None = None  # busy cameras it was measured to hold; None = not measured
    measured: Measured | None = None
    # (file name beside ``file``, SHA-256): the build the numbers belong to.
    checksums: tuple[tuple[str, str], ...] = ()
    # The class names, in the model's own order, for a model not trained on
    # COCO. Empty = the 80 COCO classes the stock models predict.
    labels: tuple[str, ...] = ()


# The licence of the weights OpenNVR trained from Megvii's YOLOX weights (the
# aerial YOLOX-s, the seabed and the two pool models, in every build). Megvii's Apache-2.0
# notice still travels with them (NOTICE); the stock YOLOX entries, which are
# Megvii's weights unchanged or only quantised, stay Apache-2.0.
_OURS_ON_YOLOX = ("AGPL-3.0-or-later (OpenNVR), commercial licence on request; "
                  "built on YOLOX (Megvii, Apache-2.0)")

#: The seabed model's class names, the SeaClear data set's own, in the
#: model's order: litter is item_material, the rov_ classes are the
#: vehicle's own parts. Both builds of the model share them.
_SEABED_LABELS = (
    "can_metal", "tarp_plastic", "container_plastic",
    "bottle_plastic", "tube_cement", "plant",
    "container_middle_size_metal", "animal_etc", "animal_sponge",
    "bottle_glass", "wreckage_metal", "unknown_instance",
    "pipe_plastic", "net_plastic", "animal_shells",
    "rope_fiber", "animal_urchin", "cup_plastic",
    "brick_clay", "bag_plastic", "sanitaries_plastic",
    "clothing_fiber", "cup_ceramic", "boot_rubber",
    "tire_rubber", "jar_glass", "rov_cable",
    "rov_tortuga", "branch_wood", "furniture_wood",
    "snack_wrapper_plastic", "lid_plastic", "cardboard_paper",
    "rope_plastic", "cable_metal", "animal_fish",
    "snack_wrapper_paper", "rov_vehicle_leg", "rov_bluerov",
    "animal_starfish",
)

CATALOGUE: dict[str, CatalogueEntry] = {
    e.id: e
    for e in (
        CatalogueEntry(
            id="yolo26n",
            summary="YOLO26n",
            licence="AGPL-3.0 (Ultralytics)",
            family="onnx", file="yolo26n.onnx", input=640, conf=0.4,
            measured=Measured(64, 58, 4, (7.5, 7.5), QCS8275_NPU),
        ),
        CatalogueEntry(
            id="yolox-tiny",
            summary="YOLOX-tiny",
            licence="Apache-2.0 (Megvii)",
            # 0.5, not the 0.6 of the larger YOLOX models: the small model
            # scores lower, and at 0.6 it found 59 % / 52 %.
            family="yolox", file="yolox_tiny.onnx", input=416, conf=0.5,
            # Scored 2026-12-17 through the product's own detector path. On
            # the same run YOLO26n at 0.4 found 64 % / 58 % with 7 false
            # alarms at 138 to 157 ms a crop: this model finds as much, with
            # as many false alarms, for about the same time, which makes it
            # the CPU default.
            measured=Measured(65, 59, 7, (156.0, 184.0), M1_DOCKER_CPU),
            # The Megvii release file (YOLOX 0.1.1rc0); the CPU and Intel
            # images carry it at /app/models.
            checksums=(
                ("yolox_tiny.onnx", "427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7"),
            ),
        ),
        CatalogueEntry(
            id="yolox-m-qcs8275-w8a8",
            summary="YOLOX-m, 8-bit, compiled for the QCS8275 NPU",
            licence="Apache-2.0 (Megvii)",
            family="yolox", file="yolox-m-qcs8275/w8a8/model.onnx", input=640, conf=0.6,
            backend="ort", providers="QNNExecutionProvider:htp", soc="QCS8275",
            # Held 16 on a Ventuno Q, 3.26 of 4 fps at 20: 12 leaves a margin.
            max_cameras=12,
            measured=Measured(72, 59, 4, (6.5, 7.0), QCS8275_NPU),
            checksums=(
                ("model.onnx", "b237a4ce50f4203cf96755b3148dbffc76f4280ef26ede885c81d24e8d6909e1"),
                ("model.bin", "c9653729ecd0d89c902fb6cde0eb0e8448d898160e5c4f27b0d04ab15552f141"),
            ),
        ),
        CatalogueEntry(
            id="yolox-s-qcs8275-w8a8",
            summary="YOLOX-s, 8-bit, compiled for the QCS8275 NPU",
            licence="Apache-2.0 (Megvii)",
            family="yolox", file="yolox-s-qcs8275/w8a8/model.onnx", input=640, conf=0.6,
            backend="ort", providers="QNNExecutionProvider:htp", soc="QCS8275",
            # Held 20 on a Ventuno Q, the most that was tried.
            max_cameras=20,
            measured=Measured(67, 50, 2, (4.1, 4.7), QCS8275_NPU),
            checksums=(
                ("model.onnx", "b237a4ce50f4203cf96755b3148dbffc76f4280ef26ede885c81d24e8d6909e1"),
                ("model.bin", "4d89f134df0ed3b1a50fdd4f684b4563ac18e1717c8424c7a35669a661b7294a"),
            ),
        ),
        CatalogueEntry(
            id="aerial-26n",
            summary="YOLO26n trained on drone footage (aerial)",
            # Fine-tuned from the Ultralytics YOLO26n weights on SeaDronesSee
            # (CC0) and UAV-OBB (CC BY 4.0); models/README.md credits both.
            licence="AGPL-3.0 (Ultralytics); data CC0 + CC BY 4.0",
            family="onnx", file="aerial-26n-1280.onnx", input=1280, conf=0.35,
            labels=("person", "car", "truck", "bus", "motorcycle", "vehicle",
                    "boat", "jetski", "life_saving", "buoy"),
            # Not timed here: no Measured until it has been through the
            # pipeline on a labelled clip (models/README.md has the val split).
            checksums=(
                ("aerial-26n-1280.onnx", "a5b3caaed094fbd881518744fdf74e8231f6eff6ea9acf730a5c75d1a3951f50"),
            ),
        ),
        CatalogueEntry(
            id="aerial-yolox-s",
            summary="YOLOX-s trained on drone footage (aerial)",
            # The same data, split and classes as aerial-26n, fine-tuned from
            # Megvii's COCO YOLOX-s weights: the aerial model with no part
            # from Ultralytics, so its licence is ours to give. Scored next
            # to aerial-26n by one script on the same images, it finds as much or more (detect-pipeline/README.md).
            # With no backend set it takes the overlay's NPU provider on
            # Qualcomm, as aerial-26n does, and runs there as a float model:
            # 46 ms a whole 1080p frame on a Ventuno Q. The precompiled 8-bit
            # build below is first choice on that chip where it is installed.
            licence=_OURS_ON_YOLOX + "; data CC0 + CC BY 4.0",
            # 0.45: its best mean F1 on the validation split. Higher than
            # aerial-26n's 0.35 because YOLOX scores objectness x class.
            family="yolox", file="aerial-yolox-s-1280.onnx", input=1280, conf=0.45,
            labels=("person", "car", "truck", "bus", "motorcycle", "vehicle",
                    "boat", "jetski", "life_saving", "buoy"),
            checksums=(
                ("aerial-yolox-s-1280.onnx", "a6fbb2224ebe8f4059697052b49a23bcff50fc49428a8a0d4d7c003e794d3570"),
            ),
        ),
        CatalogueEntry(
            id="aerial-yolox-s-qcs8275-w8a8",
            summary="YOLOX-s trained on drone footage, 8-bit, compiled for the QCS8275 NPU",
            # aerial-yolox-s with the head split into boxes and scores,
            # quantised on Qualcomm AI Hub against 100 of its own training
            # images (range scheme min_max: the default clipped every score
            # to nothing) and compiled for the chip. models/README.md has
            # the recipe and the numbers: on a Ventuno Q 18.5 ms a whole
            # 1080p frame against 46 ms for the float model, validation
            # mAP50 0.825 against 0.836.
            licence=_OURS_ON_YOLOX + "; data CC0 + CC BY 4.0",
            family="yolox", file="aerial-yolox-s-qcs8275/w8a8/model.onnx", input=1280, conf=0.45,
            backend="ort", providers="QNNExecutionProvider:htp", soc="QCS8275",
            labels=("person", "car", "truck", "bus", "motorcycle", "vehicle",
                    "boat", "jetski", "life_saving", "buoy"),
            checksums=(
                ("model.onnx", "478d662d8d0d20155997da1eb33b1cbe954a8396e664ff35f61dff98d4d10724"),
                ("model.bin", "0e70b8575f816c9179e1d8ea2d791d39b7a35a02315e41a91036406bc8ffebef"),
            ),
        ),
        CatalogueEntry(
            id="seabed-yolox-s",
            summary="YOLOX-s trained on underwater ROV footage (seabed litter)",
            # Fine-tuned from Megvii's COCO YOLOX-s weights on the SeaClear
            # Marine Debris Dataset (CC BY 4.0); the pipeline README credits it.
            # A first model: on water it has not seen it scores mAP50 0.41.
            # On Qualcomm it runs on the NPU as a float model; the
            # precompiled 8-bit build below is first choice on that chip
            # where it is installed.
            licence=_OURS_ON_YOLOX + "; data CC BY 4.0",
            # 0.4: its best mean F1 on the validation and on the test split.
            family="yolox", file="seabed-yolox-s-1280.onnx", input=1280, conf=0.4,
            labels=_SEABED_LABELS,
            checksums=(
                ("seabed-yolox-s-1280.onnx", "172f1dd3690b352037eec13b39f029580f673bdfbffd001b2f1f2c5243cc58ae"),
            ),
        ),
        CatalogueEntry(
            id="pool-yolox-s",
            summary="YOLOX-s trained on swimming pools seen from above (people in the water)",
            # Fine-tuned from Megvii's COCO YOLOX-s weights on the RF100
            # "aerial pool" set (CC BY 4.0); the pipeline README credits it.
            # A first model: 946 images of underwater hockey and lane racing.
            licence=_OURS_ON_YOLOX + "; data CC BY 4.0",
            # 0.4: where people found and false boxes balance on the held-out
            # videos (87 % found, 90 % of boxes right on the view from above).
            family="yolox", file="pool-yolox-s-640.onnx", input=640, conf=0.4,
            # In the model's order. ``umpire`` is the data set's referee in
            # the water (underwater hockey): a person in the water all the same.
            labels=("swimmer", "swimmer_under", "head", "umpire"),
            checksums=(
                ("pool-yolox-s-640.onnx", "a481f4ea56201ab79cd0fa8b800772b665d9111f3da0a24d8fa5e69f54024940"),
            ),
        ),
        CatalogueEntry(
            id="pool-underwater-yolox-s",
            summary="YOLOX-s trained on one pool filmed from under the water (swimming, struggling, drowning)",
            # Fine-tuned from Megvii's COCO YOLOX-s weights on the Underwater
            # Drowning Detection Dataset (Figshare 29497235, CC BY 4.0); the
            # pipeline README credits it. A first model: one pool, one
            # session, staged, one person in each picture.
            licence=_OURS_ON_YOLOX + "; data CC BY 4.0",
            # 0.3: its best mean F1 on the part of the recording kept for
            # validation (0.15 on the test part; flat from 0.1 to 0.3).
            family="yolox", file="pool-underwater-yolox-s-640.onnx", input=640, conf=0.3,
            # In the model's order: a name out of place calls a swimmer drowning.
            labels=("swimming", "struggling", "drowning"),
            checksums=(
                ("pool-underwater-yolox-s-640.onnx", "42b05444076e775de0550d9320114fe548fb7018cbe327183ce046048c217706"),
            ),
        ),
        CatalogueEntry(
            id="pool-distress-yolox-s",
            summary="YOLOX-s trained on pools seen from many cameras, over and under the water (swimming, distress)",
            # Fine-tuned from Megvii's COCO YOLOX-s weights on the Underwater
            # Drowning Detection Dataset (Figshare 29497235, CC BY 4.0) and
            # the "Drowning Detect" set (Roboflow, published as CC BY 4.0);
            # the pipeline README credits both and says where the second
            # set's pictures come from. A first model.
            licence="Apache-2.0 (Megvii); data published as CC BY 4.0",
            # 0.3: where its mean F1 levels off on the validation pictures
            # (0.675; 0.677 at 0.4) and is best on the videos kept for testing.
            family="yolox", file="pool-distress-yolox-s-640.onnx", input=640, conf=0.3,
            # In the model's order: a name out of place calls a swimmer in distress.
            labels=("swimming", "distress"),
            checksums=(
                ("pool-distress-yolox-s-640.onnx", "c1e99c535c8510c0f927d50c1f03c421948de8a75979981cf3a7591e6ab682b3"),
            ),
        ),
        CatalogueEntry(
            id="seabed-yolox-s-qcs8275-w8a8",
            summary="YOLOX-s trained on underwater ROV footage, 8-bit, compiled for the QCS8275 NPU",
            # seabed-yolox-s made the way the 8-bit aerial build is: head
            # split into boxes and scores, quantised on Qualcomm AI Hub
            # against 100 of its own training images (range scheme min_max)
            # and compiled for the chip. models/README.md has the recipe and
            # the numbers: in the running detector on a Ventuno Q a whole
            # 1080p frame takes 30.5 ms against 61 ms for the float model,
            # and validation mAP50 is 0.476 against 0.490. The 0.4 floor was
            # checked for this build too: its mean F1 is flat from 0.3 to 0.45.
            licence=_OURS_ON_YOLOX + "; data CC BY 4.0",
            family="yolox", file="seabed-yolox-s-qcs8275/w8a8/model.onnx", input=1280, conf=0.4,
            backend="ort", providers="QNNExecutionProvider:htp", soc="QCS8275",
            labels=_SEABED_LABELS,
            checksums=(
                ("model.onnx", "4c2dfffad1c405568b874a747266639ef39939d7d282de1168a59797ac255cd3"),
                ("model.bin", "9f353f01156ec163fb3ff4b66bcbd34264033dfdc808f9c78b7b267493cdec29"),
            ),
        ),
    )
}

#: hardware -> profile -> catalogue ids, best first. ``auto`` walks its list
#: and takes the first whose file is present. A named profile with one id
#: runs that one. A named profile with more than one runs the first this box
#: can run (present, the right chip, the right checksum) and, when none is,
#: the last: the plain build every install can fetch. That is one model in
#: two builds (``aerial-yolox``, ``seabed``: compiled for the chip, else
#: float), never a choice between two models, which a named profile does
#: not make.
#:
#: cpu: YOLOX-tiny at 0.5 finds what YOLO26n finds for about the same time
#: (measured 2026-12-17) and is Apache-2.0, so every profile but ``classic``
#: runs it. No other model has been measured there, which is why
#: ``accurate`` and ``fast`` are the same model.
PROFILES: dict[str, dict[str, tuple[str, ...]]] = {
    "qualcomm": {
        "auto": ("yolox-m-qcs8275-w8a8", "yolox-s-qcs8275-w8a8", "yolo26n"),
        "accurate": ("yolox-m-qcs8275-w8a8",),
        "fast": ("yolox-s-qcs8275-w8a8",),
        "classic": ("yolo26n",),
        "aerial": ("aerial-26n",),
        "aerial-yolox": ("aerial-yolox-s-qcs8275-w8a8", "aerial-yolox-s"),
        "seabed": ("seabed-yolox-s-qcs8275-w8a8", "seabed-yolox-s"),
        "pool": ("pool-yolox-s",),
        "pool-underwater": ("pool-underwater-yolox-s",),
        "pool-distress": ("pool-distress-yolox-s",),
    },
    "cpu": {
        "auto": ("yolox-tiny", "yolo26n"),
        "accurate": ("yolox-tiny",),
        "fast": ("yolox-tiny",),
        "classic": ("yolo26n",),
        "aerial": ("aerial-26n",),
        "aerial-yolox": ("aerial-yolox-s",),
        "seabed": ("seabed-yolox-s",),
        "pool": ("pool-yolox-s",),
        "pool-underwater": ("pool-underwater-yolox-s",),
        "pool-distress": ("pool-distress-yolox-s",),
    },
}


def flavour_of(env: Mapping[str, str]) -> str:
    """The flavour the image was built as (``ACCEL`` in the Dockerfile)."""
    return (env.get("OPENNVR_ACCEL_FLAVOUR") or "cpu").strip().lower()


def hardware_of(env: Mapping[str, str]) -> str:
    """The row of ``PROFILES`` this image belongs to."""
    flavour = flavour_of(env)
    return flavour if flavour in PROFILES else "cpu"


def _stock_detector(env: Mapping[str, str]) -> bool:
    """True while the detector settings are the ones every install starts
    with. Anything else is an operator's choice, which a default profile
    must not overrule."""
    stock = CATALOGUE[STOCK_ID]

    def value(name: str) -> str:
        return (env.get(name) or "").strip().lower()

    return (
        value("DETECT_DETECTOR") in ("", "onnx")
        and (os.path.basename(value("DETECT_ONNX_MODEL")) or stock.file) == stock.file
        and value("DETECT_ONNX_INPUT") in ("", str(stock.input))
        # What the hardware overlays pass when .env says nothing. Another
        # backend, or the NPU provider swapped for its CPU one, is a choice.
        and value("DETECT_ONNX_BACKEND") in ("", "auto", "ort")
        and value("DETECT_ONNX_PROVIDERS") in ("", "qnnexecutionprovider:htp")
    )


def selected_profile(env: Mapping[str, str], *, say: bool = False) -> tuple[str, bool]:
    """``(profile, implicit)``: the profile in effect ("" for manual) and
    whether it is the hardware's default, not the operator's word. ``say``
    logs a name that is not a profile (once, by :func:`apply_profile`)."""
    raw = (env.get("DETECT_PROFILE") or "").strip().lower()
    if raw in MANUAL_NAMES:
        return "", False
    if raw:
        if raw in PROFILE_NAMES:
            return raw, False
        if say:
            log.error(
                "DETECT_PROFILE=%r is not one of %s, manual; ignoring it and using the "
                "DETECT_* settings as they are.", raw, ", ".join(PROFILE_NAMES),
            )
        return "", False
    default = DEFAULT_PROFILE.get(flavour_of(env), "")
    if default and _stock_detector(env):
        return default, True
    return "", False


def wants_camera_count(env: Mapping[str, str]) -> bool:
    """True when the selection depends on how many cameras are analysed."""
    return selected_profile(env)[0] == "auto"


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


def _locate(entry: CatalogueEntry, env: Mapping[str, str], exists, check
            ) -> tuple[str, str | None]:
    """``(path, problem)`` for the entry: the first copy that passes its
    checksums, else the first copy there is with what is wrong with it,
    else the place an operator would put it (problem None; the caller sees
    that it does not exist)."""
    dirs = [
        (env.get("DETECT_WEIGHTS_DIR") or DEFAULT_WEIGHTS_DIR).strip(),
        (env.get("DETECT_MODELS_DIR") or DEFAULT_MODELS_DIR).strip(),
    ]
    first: tuple[str, str | None] | None = None
    for d in dict.fromkeys(dirs):
        candidate = os.path.join(d, entry.file)
        if not exists(candidate):
            continue
        problem = integrity(entry, candidate, check) if check else None
        if problem is None:
            return candidate, None
        first = first or (candidate, problem)
    return first or (os.path.join(dirs[0], entry.file), None)


_digest_cache: dict[tuple[str, int, int], str] = {}


def sha256_file(path: str) -> str:
    """SHA-256 of a file, remembered until the file changes (the selection
    is worked out more than once in a run, and a model is tens of MB)."""
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime_ns)
    known = _digest_cache.get(key)
    if known is None:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        known = _digest_cache[key] = h.hexdigest()
    return known


def _digest_for(exists, digest):
    """The digest to check with. A caller that brings its own view of the
    filesystem (a test, a dry run) gets no hashing unless it brings a
    digest too: there is nothing real to read."""
    if digest is not None:
        return digest
    return sha256_file if exists is os.path.exists else None


def integrity(entry: CatalogueEntry, path: str, digest=sha256_file) -> str | None:
    """Why the files at ``path`` are not the build this entry was measured
    with, or None when they are (or the entry lists no checksums)."""
    folder = os.path.dirname(path)
    for name, want in entry.checksums:
        target = os.path.join(folder, name)
        try:
            got = digest(target)
        except OSError:
            return f"{target} is missing or unreadable"
        if got != want:
            return (f"{target} is not the build this version was measured with "
                    f"(sha256 {got[:12]}…, expected {want[:12]}…)")
    return None


def resolve(env: Mapping[str, str], exists=os.path.exists, soc: str | None = None,
            cameras: int | None = None, digest=None, *, say: bool = True,
            ) -> CatalogueEntry | None:
    """The catalogue entry the profile in effect selects, or None for manual.

    ``cameras`` is the number of cameras analysed, for ``auto``; None when
    it is not known, which selects as if every entry held them. ``say``
    logs the entries ``auto`` passed over; a caller that asks often (the
    fleet advisor, a settings page) turns it off."""
    profile, _implicit = selected_profile(env)
    if not profile:
        return None
    hardware = hardware_of(env)
    ids = PROFILES[hardware][profile]
    if profile != "auto" and len(ids) == 1:
        return CATALOGUE[ids[0]]
    soc = read_soc() if soc is None else soc
    usable, passed_over = _usable(ids, env, exists, soc, digest)
    if profile != "auto":
        # One model in more than one build: the first build this box can
        # run, else the last, which fails visibly like any named profile.
        chosen = usable[0] if usable else CATALOGUE[ids[-1]]
        for i in ids[: ids.index(chosen.id)]:
            if say and i in passed_over:
                log.info("detector profile %s (%s): %s; running %s",
                         profile, hardware, passed_over[i], chosen.summary)
        return chosen
    # A step down made earlier (see overload.py): auto starts from that
    # entry instead of the best one. Ignored when the entry is not one auto
    # can run here, so a stale record never turns detection off.
    stepped = (env.get(STEPPED_KEY) or "").strip()
    at = next((n for n, e in enumerate(usable) if e.id == stepped), 0)
    usable = usable[at:]
    chosen = _for_fleet(usable, cameras) if usable else CATALOGUE[ids[-1]]
    # Nothing present: fail on the last, visibly. Only the entries that
    # ranked above the chosen one are worth a line.
    for i in ids[: ids.index(chosen.id)]:
        if say and i in passed_over:
            log.info("detector profile auto (%s): %s; trying the next", hardware, passed_over[i])
    return chosen


def _usable(ids, env: Mapping[str, str], exists, soc: str, digest,
            ) -> tuple[list[CatalogueEntry], dict[str, str]]:
    """The entries of ``ids`` this box can run, in order, and why each of
    the others cannot."""
    usable: list[CatalogueEntry] = []
    passed_over: dict[str, str] = {}
    check = _digest_for(exists, digest)
    for i in ids:
        entry = CATALOGUE[i]
        if wrong_chip(entry, soc):
            passed_over[i] = f"{entry.summary} is compiled for {entry.soc} and this chip is {soc}"
            continue
        path, problem = _locate(entry, env, exists, check)
        if not exists(path):
            passed_over[i] = f"{entry.summary} is not installed ({path} missing)"
            continue
        if problem:
            passed_over[i] = f"{entry.summary}: {problem}"
            continue
        usable.append(entry)
    return usable, passed_over


def faster_entry(running: CatalogueEntry | None, env: Mapping[str, str],
                 exists=os.path.exists, soc: str | None = None, digest=None,
                 ) -> CatalogueEntry | None:
    """The usable entry of this hardware's ``auto`` list that was MEASURED
    faster than ``running``, or None.

    Only numbers decide: both entries must have been timed on the same
    hardware, and the candidate's slowest time must beat the running
    entry's fastest. An entry with no numbers is never offered as faster.
    """
    if running is None or running.measured is None:
        return None
    soc = read_soc() if soc is None else soc
    usable, _ = _usable(PROFILES[hardware_of(env)]["auto"], env, exists, soc, digest)
    best = None
    for e in usable:
        m = e.measured
        if e.id == running.id or m is None or m.timed_on != running.measured.timed_on:
            continue
        if m.ms_per_crop[1] < running.measured.ms_per_crop[0] and (
                best is None or m.ms_per_crop[1] < best.measured.ms_per_crop[1]):
            best = e
    return best


def camera_entry(profile: str, env: Mapping[str, str], exists=os.path.exists,
                 soc: str | None = None, digest=None) -> tuple[CatalogueEntry | None, str | None]:
    """``(entry, problem)`` for a profile one camera chose for itself.

    Exactly one is None. A choice this box cannot run (another chip, the
    file missing or changed) is a problem, never a detector that finds
    nothing: the caller keeps that camera on the service's detector.
    """
    ids = PROFILES[hardware_of(env)].get(profile)
    if not ids or profile == "auto":
        return None, f"{profile!r} is not a profile a camera can choose"
    soc = read_soc() if soc is None else soc
    usable, passed_over = _usable(ids, env, exists, soc, digest)
    if usable:
        return usable[0], None
    # The last build is the one every install can fetch: its problem is the
    # one worth telling the operator.
    return None, passed_over.get(ids[-1], "not usable on this box")


def profile_running(entry: CatalogueEntry | None, env: Mapping[str, str]) -> str | None:
    """The fixed profile (not ``auto``) that runs ``entry`` on this hardware."""
    if entry is None:
        return None
    for name, ids in PROFILES[hardware_of(env)].items():
        if name != "auto" and entry.id in ids:
            return name
    return None


def _for_fleet(usable: list[CatalogueEntry], cameras: int | None) -> CatalogueEntry:
    """The first of ``usable`` (best first) measured to hold ``cameras``."""
    if cameras is None:
        return usable[0]
    for entry in usable:
        if entry.max_cameras is not None and entry.max_cameras >= cameras:
            return entry
    measured = [e for e in usable if e.max_cameras is not None]
    if not measured:
        return usable[0]                # no entry here has a measured capacity
    # More cameras than anything was measured to hold: the entry that holds
    # the most, never an unmeasured one that may well be slower.
    return max(measured, key=lambda e: e.max_cameras or 0)


def apply_profile(env: Mapping[str, str], exists=os.path.exists, soc: str | None = None,
                  cameras: int | None = None, digest=None) -> dict[str, str]:
    """``env`` with the detector settings of the selected profile written in.

    Returns a copy; the input is never changed. With no profile the copy is
    identical, so callers can apply this unconditionally. A profile is
    authoritative for the settings it owns: a ``DETECT_CONF`` left over in
    ``.env`` from another detector is replaced, and named in the log, because
    a floor tuned for one family is wrong for another.
    """
    out = dict(env)
    profile, implicit = selected_profile(env, say=True)
    if not profile:
        return out
    soc = read_soc() if soc is None else soc
    entry = resolve(env, exists, soc, cameras, digest)
    if entry is None:
        return out
    if implicit and entry.id == STOCK_ID:
        # The hardware's default found nothing better installed than the
        # model this install already runs: leave every setting as it is,
        # a hand-tuned DETECT_CONF included.
        return out
    if implicit:
        log.info(
            "DETECT_PROFILE is not set: this %s image runs the %s profile. "
            "Set DETECT_PROFILE=manual to use the DETECT_* settings by hand.",
            hardware_of(env), profile,
        )
    # A named profile is not swapped for another, so say loudly why it is
    # about to fail: the detector's own message for a missing file is a
    # warning that does not mention the profile.
    path, problem = _locate(entry, env, exists, _digest_for(exists, digest))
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
    else:
        if problem:
            # Not swapped for another model (a named profile never is), but
            # said: it may fail to load, and its numbers are not these files'.
            log.error(
                "DETECT_PROFILE=%s: %s. The detector will try to load it; if this is a "
                "half-finished checkout, run `git checkout -- detect-pipeline/models`. "
                "For a build of your own use DETECT_PROFILE=manual.",
                profile, problem,
            )
    wanted = {
        "DETECT_DETECTOR": entry.family,
        "DETECT_ONNX_MODEL": path,
        "DETECT_ONNX_INPUT": str(entry.input),
        "DETECT_CONF": str(entry.conf),
        # Always written, so a model of the 80 COCO classes never inherits
        # another model's names: the wrong names on the right boxes.
        "DETECT_ONNX_LABELS": ",".join(entry.labels),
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
            # The stock floor under the hardware's default is what every
            # .env starts with, not a hand-tuned value being overruled.
            stock_floor = implicit and previous == str(CATALOGUE[STOCK_ID].conf)
            log.log(
                logging.INFO if stock_floor else logging.WARNING,
                "DETECT_CONF=%s is ignored: DETECT_PROFILE=%s runs %s at its measured "
                "floor of %s. Set DETECT_PROFILE=manual to tune the detector by hand.",
                previous, profile or "auto", entry.summary, entry.conf,
            )
    out.update(wanted)
    if not (env.get("DETECT_MODEL_ID") or "").strip():
        out["DETECT_MODEL_ID"] = entry.id
    fleet = ""
    if profile == "auto" and cameras is not None:
        fleet = f", for {cameras} camera(s)"
        if entry.max_cameras is not None and cameras > entry.max_cameras:
            log.warning(
                "detector profile auto: %d cameras are analysed and %s was measured to "
                "hold %d busy ones. It is the fastest model installed; expect dropped "
                "frames when many cameras are busy at once.",
                cameras, entry.summary, entry.max_cameras,
            )
    log.info(
        "detector profile %s on %s: %s (weights %s), floor %s%s",
        profile, hardware_of(env), entry.summary, entry.licence, entry.conf, fleet,
    )
    return out


class FleetAdvisor:
    """Says so when the camera count crosses a line ``auto`` chooses by.

    The model is chosen once, at start. This is called with the number of
    cameras analysed whenever it changes, and logs (once per change of
    answer) which model ``auto`` would run for that many and that a restart
    makes the change. It never changes the running detector.
    """

    def __init__(self, env: Mapping[str, str], running: CatalogueEntry | None,
                 exists=os.path.exists, soc: str | None = None, digest=None) -> None:
        self._env = dict(env)
        self._running = running
        self._exists = exists
        self._digest = digest
        self._soc = read_soc() if soc is None else soc
        self._told: str | None = running.id if running else None

    def wanted(self, cameras: int) -> CatalogueEntry | None:
        """The entry ``auto`` would select for ``cameras`` now."""
        return resolve(self._env, self._exists, self._soc, cameras, self._digest, say=False)

    def __call__(self, cameras: int) -> None:
        if self._running is None or cameras <= 0:
            return
        wanted = self.wanted(cameras)
        if wanted is None or wanted.id == self._told:
            return
        self._told = wanted.id
        if wanted.id == self._running.id:
            log.info("detector profile auto: %d camera(s) analysed; %s still fits.",
                     cameras, self._running.summary)
            return
        log.warning(
            "detector profile auto: %d camera(s) are analysed now and auto would run %s "
            "for that many; this detector started with %s and keeps it. Restart the "
            "detector (opennvr_detect_pipeline) to switch.",
            cameras, wanted.summary, self._running.summary,
        )


def managed_profile(conf: Mapping | None) -> str | None:
    """The profile an administrator chose in the web interface, from core's
    detect-config answer; None when there is none (or the answer is not one
    this version knows, which must not change the detector)."""
    raw = str((conf or {}).get("profile") or "").strip().lower()
    return raw if raw in PROFILE_NAMES or raw == "manual" else None


class DetectorStatus:
    """What this detector runs and what it would run now: the document the
    settings page shows (``/detector`` on the metrics port).

    ``env`` is the environment the selection was made from, the managed
    profile already written in. The camera count is updated by the manager;
    the selection is worked out again for it on every read, quietly, so the
    page can say "a restart would switch to the faster model".
    """

    def __init__(self, env: Mapping[str, str], *, cameras: int | None, managed: str | None,
                 detector: str = "", model_id: str = "", advisor=None,
                 exists=os.path.exists, soc: str | None = None, digest=None,
                 overload=None, stepped: Mapping | None = None) -> None:
        self._env = dict(env)
        self._exists, self._digest = exists, digest
        # The load monitor (overload.OverloadMonitor), and the record of the
        # step down this start applied, if any.
        self._overload = overload
        self.stepped = dict(stepped) if stepped else None
        # Set by the service: the cameras that chose a profile of their own
        # (camera_models.CameraModels.report).
        self.camera_models = None
        # Set by the service: extra models still loaded that no camera runs
        # now (camera_models.CameraModels.idle).
        self.idle_models = None
        self._soc = read_soc() if soc is None else soc
        self.managed = managed
        self.cameras_at_start = cameras
        self.cameras = cameras
        self._detector, self._model_id = detector, model_id
        # The class the detector factory really built, set once it is known.
        # "StubDetector" means the model did not load: detection is off.
        self.loaded: str | None = None
        self._advisor = advisor
        running = resolve(self._env, exists, self._soc, cameras, digest, say=False)
        profile, implicit = selected_profile(self._env)
        if implicit and running is not None and running.id == STOCK_ID:
            running = None              # the default stepped aside: hand settings run
        self.running = running

    def on_fleet_size(self, cameras: int) -> None:
        """The manager's word on how many cameras are analysed now."""
        self.cameras = cameras
        if self._advisor is not None:
            self._advisor(cameras)

    def advice(self) -> dict:
        """What the load monitor says and what follows from it here."""
        from .overload import advise

        state = self._overload.state() if self._overload is not None else {"overloaded": False}
        profile, _ = selected_profile(self._env)
        faster = faster_entry(self.running, self._env, self._exists, self._soc, self._digest)
        return advise(state, profile=profile, running=self.running, faster=faster,
                      faster_profile=profile_running(faster, self._env))

    def document(self) -> dict:
        d = describe(self._env, self._exists, self._soc, self.cameras, self._digest)
        d["overload"] = self.advice()
        # The step down in effect: auto runs ``to`` because ``from`` did not
        # keep up. Cleared in the web interface.
        d["stepped_down"] = self.stepped
        # Cameras with a profile of their own: which model each runs, or
        # why it stays on the service's detector.
        d["camera_models"] = self.camera_models() if self.camera_models else []
        # Extra models that are loaded and that no camera runs any more:
        # they keep their memory until the detector restarts.
        d["idle_models"] = self.idle_models() if self.idle_models else []
        running = self.running.id if self.running else None
        d.update({
            # What the detector process loaded when it started.
            "running": running,
            "running_detector": self._detector,
            "running_model_id": self._model_id,
            "loaded": self.loaded,
            "detection_off": self.loaded == "StubDetector" and self._detector != "stub",
            "cameras_at_start": self.cameras_at_start,
            # The administrator's choice, when there is one; else the
            # install's own setting (``profile`` / ``implicit``) is in effect.
            "managed": self.managed,
            # True when the same profile would pick another model for the
            # cameras analysed now. Applied by a restart, never on its own.
            "restart_would_switch": bool(running and d["selected"] and d["selected"] != running),
        })
        return d


def describe(env: Mapping[str, str], exists=os.path.exists, soc: str | None = None,
             cameras: int | None = None, digest=None) -> dict:
    """The catalogue as this box sees it, as plain data: what a settings
    page needs to show the choice (which profile is in effect, what each
    profile would run here, and each entry's numbers, licence and state).
    """
    soc = read_soc() if soc is None else soc
    hardware = hardware_of(env)
    profile, implicit = selected_profile(env)
    chosen = resolve(env, exists, soc, cameras, digest, say=False)
    check = _digest_for(exists, digest)
    entries = []
    for i in dict.fromkeys(x for ids in PROFILES[hardware].values() for x in ids):
        e = CATALOGUE[i]
        path, problem = _locate(e, env, exists, check)
        installed = bool(exists(path))
        if wrong_chip(e, soc):
            problem = f"compiled for {e.soc}; this chip is {soc}"
        m = e.measured
        entries.append({
            "id": e.id, "summary": e.summary, "licence": e.licence, "family": e.family,
            "input": e.input, "conf": e.conf, "chip": e.soc, "max_cameras": e.max_cameras,
            "installed": installed,
            # None = nothing to check it against (no checksums listed).
            "verified": (problem is None) if (installed and e.checksums and check) else None,
            "problem": problem,
            "measured": None if m is None else {
                "people_found_pct": m.people_found, "vehicles_found_pct": m.vehicles_found,
                "false_alarms": m.false_alarms, "ms_per_crop": list(m.ms_per_crop),
                "timed_on": m.timed_on,
            },
        })
    return {
        "hardware": hardware, "chip": soc or None, "cameras": cameras,
        "profile": profile or "manual", "implicit": implicit,
        "selected": chosen.id if chosen else None,
        "profiles": {name: list(ids) for name, ids in PROFILES[hardware].items()},
        # What each profile would run on this box, for this many cameras.
        "would_run": {
            name: resolve(dict(env, DETECT_PROFILE=name), exists, soc, cameras, digest, say=False).id
            for name in PROFILE_NAMES
        },
        "entries": entries,
    }
