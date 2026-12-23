# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
YOLOX ONNX detector for Tier-0 — an Apache-2.0 alternative to the default YOLO.

YOLOX (Megvii, Apache-2.0 code and COCO weights) is anchor-free like the
default detector but its official ONNX export differs from it in three ways,
which is why it is a family of its own and not a model path swap:

* input   — ``(1, 3, S, S)`` float32, **BGR**, raw ``0..255`` (no ``/255``, no
            mean/std; true of the official exports from release 0.1.1 on).
            ``S`` is the variant's square: 416 for nano/tiny, 640 for s/m/l/x.
* output  — ``(1, N, 5 + C)`` with ``N = (S/8)² + (S/16)² + (S/32)²``. The
            export leaves the head UNDECODED (``decode_in_inference=False``):
            box centres are offsets inside their grid cell and sizes are
            logarithms, both in units of the cell's stride.
* score   — objectness × class probability (already sigmoided by the graph),
            not a bare class score, so the usable confidence floor sits
            higher than the default detector's: measured on real footage,
            YOLOX-tiny at 0.6 matches YOLO26n at 0.4.

A second head layout is read too: **split**, two outputs in place of one,
``(1, 4, N)`` raw boxes and ``(1, C, N)`` scores with objectness already
multiplied in. It exists for 8-bit quantisation. In the stock single output
the box terms (about -2..3) and the scores (0..1) share one tensor, so they
share one 8-bit scale and the scores are left with a handful of steps;
measured on our footage, a quantised stock head found half the people the
float model did. Split, each output has its own scale and the quantised
model matches the float one. ``scripts/yolox_split_head.py`` rewrites a
stock export into this layout. It is also decoded directly, without first
rebuilding the single tensor (:func:`postprocess_yolox_split`).

NMS is per class, as in the reference implementation; the pipeline's own
cross-label and containment rules then run on top, as for every detector.

Unlike the DETR family this export loads in ``cv2.dnn``, so it runs on the
zero-dependency default backend as well as on ``ort`` (OpenVINO, QNN).

Builds for the Qualcomm QCS8275 NPU (YOLOX-s and YOLOX-m, split head, 8-bit,
precompiled) are kept in ``models/`` with their provenance; they are not in
the image.

Getting the stock weights (downloaded, not shipped in the image):

    curl -LO https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_tiny.onnx

The decode is a pure function tested on synthetic tensors; the backend is
injectable, so nothing here needs a model file or onnxruntime at test time.
"""
from __future__ import annotations

import logging

import cv2
import numpy as np

from .detector import RawDetection
from .onnx_detector import COCO_LABELS, build_backend

log = logging.getLogger("detect_pipeline.yolox_detector")

# Model files whose class names were already found wrong (_check_classes):
# a pool of detectors over one file says it once, not once each.
_CLASSES_SAID: set[str] = set()

#: The three detection scales of every stock YOLOX variant.
STRIDES = (8, 16, 32)

#: Confidence floor at which YOLOX-tiny matched the default detector's 0.4 on
#: recorded camera footage (people and vehicles, found and agreed). Used when
#: DETECT_CONF is not set; see the module docstring for why it is higher.
DEFAULT_CONF = 0.6


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def yolox_grid(input_size: int, strides=STRIDES) -> tuple[np.ndarray, np.ndarray]:
    """Cell origins ``(N, 2)`` and strides ``(N, 1)`` for a square input, in
    the order the head concatenates its scales (stride 8 first, row-major)."""
    grids, expanded = [], []
    for s in strides:
        n = input_size // s
        xv, yv = np.meshgrid(np.arange(n), np.arange(n))
        grids.append(np.stack((xv, yv), axis=2).reshape(-1, 2))
        expanded.append(np.full((n * n, 1), s))
    return (np.concatenate(grids).astype(np.float32),
            np.concatenate(expanded).astype(np.float32))


def postprocess_yolox(
    output: np.ndarray,
    *,
    input_size: int,
    conf_threshold: float = DEFAULT_CONF,
    iou_threshold: float = 0.45,
    labels: list[str] | None = None,
    grid: tuple[np.ndarray, np.ndarray] | None = None,
) -> list[RawDetection]:
    """Decode a raw YOLOX head into normalized detections. Pure.

    ``output``: ``(1, N, 5 + C)`` or ``(N, 5 + C)`` — per row ``dx, dy, log w,
    log h, objectness, class probabilities``. A tensor whose ``N`` does not
    match the grid for ``input_size`` (another input square, or an export made
    with the decode baked in) yields nothing rather than boxes in the wrong
    place.
    """
    labels = labels or COCO_LABELS
    arr = np.asarray(output, dtype=np.float32)
    if arr.ndim == 3:
        arr = arr[0]                       # strip the batch dim only
    if arr.ndim != 2 or arr.shape[1] < 6:
        return []
    cells, strides = grid if grid is not None else yolox_grid(input_size)
    if arr.shape[0] != cells.shape[0]:
        return []

    class_scores = arr[:, 4:5] * arr[:, 5:]
    class_ids = np.argmax(class_scores, axis=1)
    confidences = class_scores[np.arange(class_scores.shape[0]), class_ids]
    keep = confidences >= conf_threshold
    if not np.any(keep):
        return []

    centre = (arr[keep, :2] + cells[keep]) * strides[keep]
    # A wild logit must not overflow exp() into inf (and then NaN in NMS).
    size = np.exp(np.minimum(arr[keep, 2:4], 12.0)) * strides[keep]
    top_left = centre - size / 2.0
    class_ids, confidences = class_ids[keep], confidences[keep]

    return _finish(top_left, size, confidences, class_ids, input_size=input_size,
                   conf_threshold=conf_threshold, iou_threshold=iou_threshold, labels=labels)


def _finish(top_left, size, confidences, class_ids, *, input_size, conf_threshold,
            iou_threshold, labels) -> list[RawDetection]:
    """Per-class NMS over decoded boxes, then normalized detections."""
    rects = np.concatenate([top_left, size], axis=1).tolist()   # [x, y, w, h]
    idxs = cv2.dnn.NMSBoxesBatched(
        rects, confidences.tolist(), class_ids.tolist(), conf_threshold, iou_threshold)
    if idxs is None or len(idxs) == 0:
        return []

    out: list[RawDetection] = []
    for i in np.asarray(idxs).reshape(-1):
        cid = int(class_ids[i])
        label = labels[cid] if 0 <= cid < len(labels) else str(cid)
        x, y = top_left[i]
        w, h = size[i]
        out.append(
            RawDetection(
                label,
                float(confidences[i]),
                (
                    _clamp01(float(x) / input_size),
                    _clamp01(float(y) / input_size),
                    _clamp01(float(x + w) / input_size),
                    _clamp01(float(y + h) / input_size),
                ),
            )
        )
    return out


def split_head(outputs) -> tuple[np.ndarray, np.ndarray] | None:
    """``(boxes, scores)`` when the outputs are the split layout, else None.

    Split is two outputs shaped ``(1, 4, N)`` and ``(1, C, N)``, in either
    order. Pure; copies nothing.
    """
    outs = [np.asarray(o) for o in outputs]
    if len(outs) != 2 or any(o.ndim != 3 for o in outs):
        return None
    boxes = next((o for o in outs if o.shape[1] == 4), None)
    scores = next((o for o in outs if o is not boxes), None)
    if (boxes is None or scores is None or scores.shape[1] == 4
            or boxes.shape[2] != scores.shape[2]):
        return None
    return boxes, scores


def postprocess_yolox_split(
    boxes: np.ndarray,
    scores: np.ndarray,
    *,
    input_size: int,
    conf_threshold: float = DEFAULT_CONF,
    iou_threshold: float = 0.45,
    labels: list[str] | None = None,
    grid: tuple[np.ndarray, np.ndarray] | None = None,
) -> list[RawDetection]:
    """Decode a split head, ``(1, 4, N)`` boxes and ``(1, C, N)`` scores. Pure.

    Gives the detections :func:`postprocess_yolox` gives for the same head
    merged into one tensor, without building that tensor: the best score per
    cell is one pass over the scores as the model laid them out, and boxes
    are decoded for the cells that pass the floor only. Measured on a
    QCS8275, 0.3 ms against 2.6 ms a crop for the merge and the full decode.
    """
    labels = labels or COCO_LABELS
    cells, strides = grid if grid is not None else yolox_grid(input_size)
    if boxes.shape[2] != cells.shape[0]:
        return []
    per_class = scores[0]                                  # (C, N), no copy
    best = per_class.max(axis=0)
    keep = np.flatnonzero(best >= conf_threshold)
    if keep.size == 0:
        return []
    class_ids = per_class[:, keep].argmax(axis=0)
    confidences = best[keep].astype(np.float32)
    raw = boxes[0][:, keep].T.astype(np.float32)           # (kept, 4)
    centre = (raw[:, :2] + cells[keep]) * strides[keep]
    size = np.exp(np.minimum(raw[:, 2:4], 12.0)) * strides[keep]
    return _finish(centre - size / 2.0, size, confidences, class_ids, input_size=input_size,
                   conf_threshold=conf_threshold, iou_threshold=iou_threshold, labels=labels)


def merge_split_head(outputs) -> np.ndarray:
    """The model's outputs as the one raw head :func:`postprocess_yolox`
    reads. Pure.

    One output is returned as it is. Two outputs shaped ``(1, 4, N)`` and
    ``(1, C, N)`` (the split layout, in either order) become ``(1, N, 5 + C)``
    with objectness 1, since the graph multiplied it into the scores.
    Anything else is returned as its first output and left to the row check.
    """
    pair = split_head(outputs)
    if pair is None:
        return np.asarray(outputs[0])
    boxes, scores = pair
    ones = np.ones((boxes.shape[0], 1, boxes.shape[2]), dtype=np.float32)
    return np.concatenate(
        [boxes.astype(np.float32), ones, scores.astype(np.float32)], axis=1
    ).transpose(0, 2, 1)


def preprocess_yolox(crop: np.ndarray, input_size: int) -> np.ndarray:
    """BGR crop → ``(1, 3, S, S)`` float32 blob, still BGR, still 0..255.

    The reference implementation letterboxes; the pipeline's regions are
    square, so a plain resize is the same thing, and :meth:`detect` pads
    anything that is not square before it gets here.
    """
    if crop.shape[0] != input_size or crop.shape[1] != input_size:
        crop = cv2.resize(crop, (input_size, input_size), interpolation=cv2.INTER_LINEAR)
    return np.ascontiguousarray(crop.transpose(2, 0, 1)[np.newaxis], dtype=np.float32)


class OnnxYoloxDetector:
    """YOLOX ONNX detector over the shared backend seam (``cvdnn`` or ``ort``).

    Same ``DetectorAdapter`` contract as the other families — hand it a BGR
    crop, get back normalized ``RawDetection``s.
    """

    def __init__(
        self,
        model_path: str | None = None,
        *,
        input_size: int = 416,
        conf_threshold: float = DEFAULT_CONF,
        iou_threshold: float = 0.45,
        labels: list[str] | None = None,
        backend: str = "cvdnn",
        providers=None,
        backend_impl=None,                 # inject a fake backend for tests
    ) -> None:
        self.input_size = input_size
        self.conf_threshold = conf_threshold
        self.iou_threshold = iou_threshold
        self.labels = labels or COCO_LABELS
        self._model_key = model_path or f"injected:{id(backend_impl)}"
        self._grids: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        if backend_impl is not None:
            self._backend = backend_impl
        elif model_path:
            self._backend = build_backend(backend, model_path, providers=providers)
        else:
            raise ValueError("OnnxYoloxDetector needs a model_path or backend_impl")
        self.backend_name = getattr(self._backend, "name", "custom")
        # The stock exports are fixed-shape (416 or 640): settle the square
        # against the real graph once instead of failing on every region.
        if model_path:
            from .detector import resolve_input_size
            self.input_size = resolve_input_size(self, self.input_size)

    _classes_checked = False

    def _check_classes(self, classes: int) -> None:
        """Say if the model predicts another number of classes than it has
        names for: a model of its own (not COCO) run without its names puts
        COCO's names on its boxes, a car reported as a bicycle. Also an
        80-class model given 80 names that are not COCO's, which the count
        alone cannot see (names left over from another model). Said once
        per model file per process, however many detectors load it."""
        self._classes_checked = True
        if self._model_key in _CLASSES_SAID:
            return
        if classes != len(self.labels):
            _CLASSES_SAID.add(self._model_key)
            log.error(
                "the YOLOX model predicts %d classes and %d class names are set: its "
                "detections carry the wrong names. A model of your own needs its names "
                "in DETECT_ONNX_LABELS, in the model's order (a profile sets them).",
                classes, len(self.labels),
            )
        elif classes == len(COCO_LABELS) and list(self.labels) != list(COCO_LABELS):
            _CLASSES_SAID.add(self._model_key)
            log.warning(
                "the YOLOX model predicts %d classes, as COCO models do, and "
                "DETECT_ONNX_LABELS gives other names (first: %s). If this is a stock "
                "COCO model, clear DETECT_ONNX_LABELS: its boxes now carry those names.",
                classes, ", ".join(self.labels[:3]),
            )

    def _grid(self, size: int) -> tuple[np.ndarray, np.ndarray]:
        grid = self._grids.get(size)
        if grid is None:
            grid = self._grids[size] = yolox_grid(size)
        return grid

    def detect(self, crop: np.ndarray) -> list[RawDetection]:
        # Square regions (the pipeline's) are resized; anything else is padded
        # at the bottom and right, as YOLOX trains, not stretched.
        if crop.shape[0] != crop.shape[1]:
            from .detector import letterbox, unletterbox
            square, placed = letterbox(crop, self.input_size, centre=False)
            return unletterbox(self._detect_square(square), placed)
        return self._detect_square(crop)

    def _detect_square(self, crop: np.ndarray) -> list[RawDetection]:
        size = self.input_size
        blob = preprocess_yolox(crop, size)
        infer_all = getattr(self._backend, "infer_all", None)
        if infer_all is not None:
            outputs = infer_all(blob)
            pair = split_head(outputs)
            if pair is not None:
                boxes, scores = pair
                if not self._classes_checked:
                    self._check_classes(int(scores.shape[1]))
                cells = self._grid(size)[0].shape[0]
                if boxes.shape[2] != cells:
                    raise ValueError(
                        f"YOLOX head has {boxes.shape[2]} cells; a {size}px input needs "
                        f"{cells} (wrong DETECT_ONNX_INPUT)")
                return postprocess_yolox_split(
                    boxes, scores, input_size=size, conf_threshold=self.conf_threshold,
                    iou_threshold=self.iou_threshold, labels=self.labels, grid=self._grid(size),
                )
            output = np.asarray(outputs[0])
        else:
            output = np.asarray(self._backend.infer(blob))
        rows = output.shape[-2] if output.ndim >= 2 else 0
        cells = self._grid(size)[0].shape[0]
        if rows == cells and not self._classes_checked:
            self._check_classes(int(output.shape[-1]) - 5)
        if rows != cells:
            # Raise, not return []: resolve_input_size probes through detect()
            # and must see a wrong square as a failure, and the pipeline
            # counts a raising region in detector_errors instead of letting a
            # mis-sized model look like an empty scene.
            raise ValueError(
                f"YOLOX head has {rows} rows; a {size}px input needs {cells} "
                "(wrong DETECT_ONNX_INPUT, or an export with the decode baked in)")
        return postprocess_yolox(
            output, input_size=size, conf_threshold=self.conf_threshold,
            iou_threshold=self.iou_threshold, labels=self.labels, grid=self._grid(size),
        )
