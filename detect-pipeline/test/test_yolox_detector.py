# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""YOLOX decode head: pure-tensor tests — no model file, no onnxruntime."""
from __future__ import annotations

import numpy as np
import pytest

from detect_pipeline.yolox_detector import (
    DEFAULT_CONF,
    OnnxYoloxDetector,
    merge_split_head,
    postprocess_yolox,
    preprocess_yolox,
    yolox_grid,
)

S = 416                       # yolox-tiny's input square
N = 52 * 52 + 26 * 26 + 13 * 13


def _head(rows: int = N, classes: int = 80) -> np.ndarray:
    """An empty raw head: every cell far below any confidence floor."""
    return np.zeros((1, rows, 5 + classes), dtype=np.float32)


def _put(head, row, *, dx, dy, w_cells, h_cells, obj, cls, prob):
    head[0, row, :4] = [dx, dy, np.log(w_cells), np.log(h_cells)]
    head[0, row, 4] = obj
    head[0, row, 5 + cls] = prob


def test_grid_orders_scales_and_rows():
    cells, strides = yolox_grid(S)
    assert cells.shape == (N, 2) and strides.shape == (N, 1)
    assert strides[0, 0] == 8 and strides[52 * 52, 0] == 16 and strides[-1, 0] == 32
    # row-major inside a scale: the second cell is one step along x
    assert cells[1].tolist() == [1.0, 0.0] and cells[52].tolist() == [0.0, 1.0]
    assert yolox_grid(640)[0].shape[0] == 8400


def test_postprocess_decodes_cell_offsets_and_log_sizes():
    head = _head()
    # stride-16 scale, cell (x=10, y=5): centre (10.5, 5.5) * 16 = (168, 88);
    # size 4 x 2 cells = 64 x 32 px
    row = 52 * 52 + 5 * 26 + 10
    _put(head, row, dx=0.5, dy=0.5, w_cells=4.0, h_cells=2.0, obj=0.9, cls=2, prob=0.8)
    out = postprocess_yolox(head, input_size=S, conf_threshold=0.5)
    assert len(out) == 1
    d = out[0]
    assert d.label == "car" and d.score == pytest.approx(0.72, abs=1e-5)   # obj * class
    assert d.box == pytest.approx(
        ((168 - 32) / S, (88 - 16) / S, (168 + 32) / S, (88 + 16) / S), abs=1e-5)


def test_score_is_objectness_times_class_probability():
    head = _head()
    _put(head, 0, dx=0.5, dy=0.5, w_cells=2, h_cells=2, obj=0.5, cls=0, prob=0.9)   # 0.45
    assert postprocess_yolox(head, input_size=S, conf_threshold=0.5) == []
    assert len(postprocess_yolox(head, input_size=S, conf_threshold=0.4)) == 1


def test_nms_is_per_class():
    head = _head()
    # two near-identical person boxes on neighbouring rows of the same cell area
    _put(head, 100, dx=0.5, dy=0.5, w_cells=6, h_cells=6, obj=0.9, cls=0, prob=0.9)
    _put(head, 101, dx=-0.4, dy=0.5, w_cells=6, h_cells=6, obj=0.9, cls=0, prob=0.8)
    # the same place read as a car: another class, so it survives this NMS
    # (the pipeline's cross-label rule is what settles car-vs-truck doubles)
    _put(head, 102, dx=-1.4, dy=0.5, w_cells=6, h_cells=6, obj=0.9, cls=2, prob=0.8)
    out = postprocess_yolox(head, input_size=S, conf_threshold=0.5)
    assert sorted(d.label for d in out) == ["car", "person"]
    assert max(d.score for d in out if d.label == "person") == pytest.approx(0.81, abs=1e-5)


def test_boxes_are_clamped_and_wild_logits_do_not_overflow():
    head = _head()
    _put(head, 0, dx=0.1, dy=0.1, w_cells=8, h_cells=8, obj=0.9, cls=0, prob=0.9)   # spills top-left
    head[0, 5, :4] = [0.5, 0.5, 500.0, 500.0]                                      # exp() would be inf
    head[0, 5, 4], head[0, 5, 5] = 0.9, 0.9
    out = postprocess_yolox(head, input_size=S, conf_threshold=0.5)
    assert out and all(0.0 <= v <= 1.0 for d in out for v in d.box)
    assert all(np.isfinite(v) for d in out for v in d.box)


def test_malformed_heads_yield_nothing():
    assert postprocess_yolox(np.zeros((1, N, 4), np.float32), input_size=S) == []
    assert postprocess_yolox(np.zeros((N,), np.float32), input_size=S) == []
    # a 640 head decoded as 416 would put every box in the wrong place
    assert postprocess_yolox(_head(8400), input_size=S) == []


def test_unknown_class_index_falls_back_to_its_number():
    head = _head(classes=3)
    _put(head, 0, dx=0.5, dy=0.5, w_cells=2, h_cells=2, obj=0.9, cls=2, prob=0.9)
    out = postprocess_yolox(head, input_size=S, conf_threshold=0.5, labels=["a", "b"])
    assert [d.label for d in out] == ["2"]


def test_preprocess_keeps_bgr_and_the_0_255_range():
    crop = np.zeros((100, 200, 3), dtype=np.uint8)
    crop[..., 0] = 255                       # pure blue, BGR
    blob = preprocess_yolox(crop, S)
    assert blob.shape == (1, 3, S, S) and blob.dtype == np.float32
    assert blob[0, 0].min() == 255.0 and blob[0, 2].max() == 0.0   # not swapped, not scaled


class _FakeBackend:
    name = "fake"

    def __init__(self, head):
        self.head, self.blobs = head, []

    def infer(self, blob):
        self.blobs.append(blob)
        return self.head


def test_detector_runs_preprocess_backend_and_decode():
    head = _head()
    _put(head, 0, dx=0.5, dy=0.5, w_cells=4, h_cells=4, obj=0.95, cls=0, prob=0.9)
    backend = _FakeBackend(head)
    det = OnnxYoloxDetector(backend_impl=backend, input_size=S)
    out = det.detect(np.zeros((640, 640, 3), dtype=np.uint8))
    assert det.conf_threshold == DEFAULT_CONF and det.backend_name == "fake"
    assert backend.blobs[0].shape == (1, 3, S, S)
    assert [d.label for d in out] == ["person"]


def test_detector_raises_on_a_head_of_the_wrong_size():
    """resolve_input_size probes through detect(); a wrong square must fail
    there instead of reading as an empty scene."""
    det = OnnxYoloxDetector(backend_impl=_FakeBackend(_head(8400)), input_size=S)
    with pytest.raises(ValueError, match="8400 rows"):
        det.detect(np.zeros((S, S, 3), dtype=np.uint8))


def test_detector_needs_a_model_or_a_backend():
    with pytest.raises(ValueError):
        OnnxYoloxDetector()


# ── the split head (boxes and scores as two outputs) ───────────────

def _split(head):
    """The same head as a split export gives it: (1, 4, N) raw boxes and
    (1, C, N) scores with objectness multiplied in."""
    rows = head[0]
    return rows[:, :4].T[np.newaxis].copy(), (rows[:, 4:5] * rows[:, 5:]).T[np.newaxis].copy()


def test_a_split_head_decodes_to_the_same_detections_as_the_stock_one():
    head = _head()
    _put(head, 0, dx=0.5, dy=0.5, w_cells=4, h_cells=4, obj=0.95, cls=0, prob=0.9)
    _put(head, 52 * 52 + 30, dx=0.2, dy=0.7, w_cells=3, h_cells=2, obj=0.9, cls=2, prob=0.8)
    stock = postprocess_yolox(head, input_size=S)
    boxes, scores = _split(head)
    for outputs in ([boxes, scores], [scores, boxes]):          # either order
        merged = merge_split_head(outputs)
        assert merged.shape == (1, N, 85)
        got = postprocess_yolox(merged, input_size=S)
        assert [(d.label, round(d.score, 5)) for d in got] == [(d.label, round(d.score, 5)) for d in stock]
        assert np.allclose([d.box for d in got], [d.box for d in stock], atol=1e-6)


def test_merge_leaves_a_stock_head_and_strange_outputs_alone():
    head = _head()
    assert merge_split_head([head]) is not None and merge_split_head([head]).shape == head.shape
    # two outputs that are not boxes + scores: the first one, for the row check to refuse
    a, b = np.zeros((1, 7, N), np.float32), np.zeros((1, 9, N), np.float32)
    assert merge_split_head([a, b]).shape == a.shape
    # boxes and scores of different lengths are not a head
    assert merge_split_head([np.zeros((1, 4, N), np.float32), np.zeros((1, 80, N - 1), np.float32)]).shape == (1, 4, N)


class _SplitBackend:
    name = "fake-split"

    def __init__(self, head):
        self.outs = list(_split(head))

    def infer(self, blob):                   # what a single-output caller would get
        return self.outs[0]

    def infer_all(self, blob):
        return self.outs


def test_detector_reads_a_split_head_through_infer_all():
    head = _head()
    _put(head, 0, dx=0.5, dy=0.5, w_cells=4, h_cells=4, obj=0.95, cls=0, prob=0.9)
    det = OnnxYoloxDetector(backend_impl=_SplitBackend(head), input_size=S)
    assert [d.label for d in det.detect(np.zeros((640, 640, 3), dtype=np.uint8))] == ["person"]


def _sig(dets):
    return sorted((d.label, round(d.score, 5), tuple(round(v, 5) for v in d.box)) for d in dets)


def test_the_direct_split_decode_matches_the_merged_one():
    from detect_pipeline.yolox_detector import postprocess_yolox_split, split_head

    head = _head()
    _put(head, 0, dx=0.5, dy=0.5, w_cells=4, h_cells=4, obj=0.95, cls=0, prob=0.9)
    _put(head, 52 * 52 + 30, dx=0.2, dy=0.7, w_cells=3, h_cells=2, obj=0.9, cls=2, prob=0.8)
    _put(head, 52 * 52 + 31, dx=0.2, dy=0.7, w_cells=3, h_cells=2, obj=0.9, cls=2, prob=0.7)   # NMS removes it
    boxes, scores = _split(head)
    for outputs in ([boxes, scores], [scores, boxes]):
        pair = split_head(outputs)
        assert pair is not None and pair[0].shape[1] == 4
        direct = postprocess_yolox_split(*pair, input_size=S)
        merged = postprocess_yolox(merge_split_head(outputs), input_size=S)
        assert len(direct) == 2 and _sig(direct) == _sig(merged)


def test_the_direct_split_decode_matches_on_random_heads():
    from detect_pipeline.yolox_detector import postprocess_yolox_split

    rng = np.random.default_rng(3)
    for trial in range(20):
        boxes = rng.normal(0.0, 1.0, (1, 4, N)).astype(np.float32)
        scores = (rng.random((1, 80, N)) ** 12).astype(np.float32)       # sparse high scores
        conf = (0.3, 0.6, 0.9)[trial % 3]
        direct = postprocess_yolox_split(boxes, scores, input_size=S, conf_threshold=conf)
        merged = postprocess_yolox(merge_split_head([boxes, scores]), input_size=S, conf_threshold=conf)
        assert _sig(direct) == _sig(merged), trial


def test_the_direct_split_decode_of_an_empty_scene_and_a_wrong_grid():
    from detect_pipeline.yolox_detector import postprocess_yolox_split

    boxes = np.zeros((1, 4, N), np.float32)
    assert postprocess_yolox_split(boxes, np.zeros((1, 80, N), np.float32), input_size=S) == []
    assert postprocess_yolox_split(boxes[:, :, :100], np.ones((1, 80, 100), np.float32), input_size=S) == []


def test_split_head_recognises_only_the_split_layout():
    from detect_pipeline.yolox_detector import split_head

    assert split_head([np.zeros((1, N, 85), np.float32)]) is None
    assert split_head([np.zeros((1, 4, N)), np.zeros((1, 4, N))]) is None
    assert split_head([np.zeros((1, 4, N)), np.zeros((1, 80, N - 1))]) is None
    assert split_head([np.zeros((4, N)), np.zeros((80, N))]) is None


def test_detector_with_a_split_head_of_the_wrong_size_raises():
    class Backend:
        name = "fake"

        def infer_all(self, blob):
            return [np.zeros((1, 4, 100), np.float32), np.zeros((1, 80, 100), np.float32)]

    det = OnnxYoloxDetector(backend_impl=Backend(), input_size=S)
    with pytest.raises(ValueError, match="cells"):
        det.detect(np.zeros((S, S, 3), np.uint8))


# --- a model of its own: its names, and a word when they do not fit ---------

AERIAL = ["person", "car", "truck", "bus", "motorcycle", "vehicle",
          "boat", "jetski", "life_saving", "buoy"]


def test_a_model_of_its_own_reports_its_own_names():
    head = _head(classes=10)
    _put(head, 0, dx=0.5, dy=0.5, w_cells=4, h_cells=4, obj=0.95, cls=1, prob=0.9)
    det = OnnxYoloxDetector(backend_impl=_FakeBackend(head), input_size=S, labels=AERIAL)
    assert [d.label for d in det.detect(np.zeros((S, S, 3), dtype=np.uint8))] == ["car"]


def test_names_that_do_not_fit_the_model_are_said_once(caplog):
    head = _head(classes=10)
    _put(head, 0, dx=0.5, dy=0.5, w_cells=4, h_cells=4, obj=0.95, cls=1, prob=0.9)
    det = OnnxYoloxDetector(backend_impl=_FakeBackend(head), input_size=S)   # COCO's 80
    with caplog.at_level("ERROR", logger="detect_pipeline.yolox_detector"):
        out = det.detect(np.zeros((S, S, 3), dtype=np.uint8))
        det.detect(np.zeros((S, S, 3), dtype=np.uint8))
    assert [d.label for d in out] == ["bicycle"]                # the wrong name, as warned
    said = [r for r in caplog.records if "class names are set" in r.getMessage()]
    assert len(said) == 1 and "predicts 10 classes and 80" in said[0].getMessage()


def test_the_stock_model_with_coco_names_says_nothing(caplog):
    det = OnnxYoloxDetector(backend_impl=_FakeBackend(_head()), input_size=S)
    with caplog.at_level("ERROR", logger="detect_pipeline.yolox_detector"):
        det.detect(np.zeros((S, S, 3), dtype=np.uint8))
    assert not [r for r in caplog.records if "class names are set" in r.getMessage()]


def test_a_pool_over_one_model_file_says_it_once(caplog, tmp_path, monkeypatch):
    # Eight pooled detectors and the probe load the same file: one line, not nine.
    import detect_pipeline.yolox_detector as yd
    monkeypatch.setattr(yd, "_CLASSES_SAID", set())
    head = _head(classes=10)
    monkeypatch.setattr(yd, "build_backend", lambda *a, **k: _FakeBackend(head))
    monkeypatch.setattr("detect_pipeline.detector.resolve_input_size", lambda det, size: size)
    with caplog.at_level("ERROR", logger="detect_pipeline.yolox_detector"):
        for _ in range(9):
            det = OnnxYoloxDetector(str(tmp_path / "m.onnx"), input_size=S)
            det.detect(np.zeros((S, S, 3), dtype=np.uint8))
    said = [r for r in caplog.records if "class names are set" in r.getMessage()]
    assert len(said) == 1


def test_eighty_names_that_are_not_coco_on_an_eighty_class_model_are_said(caplog):
    # A stock COCO export with names left over from another 80-name model:
    # the counts match, so only the names themselves can show it.
    others = [f"thing{i}" for i in range(80)]
    det = OnnxYoloxDetector(backend_impl=_FakeBackend(_head()), input_size=S, labels=others)
    with caplog.at_level("WARNING", logger="detect_pipeline.yolox_detector"):
        det.detect(np.zeros((S, S, 3), dtype=np.uint8))
    said = [r for r in caplog.records if "as COCO models do" in r.getMessage()]
    assert len(said) == 1 and "thing0" in said[0].getMessage()


def test_a_tall_frame_is_padded_on_the_right_as_yolox_trains():
    head = _head()
    _put(head, 0, dx=0.5, dy=0.5, w_cells=4, h_cells=4, obj=0.95, cls=0, prob=0.9)
    backend = _FakeBackend(head)
    det = OnnxYoloxDetector(backend_impl=backend, input_size=S)
    found = det.detect(np.zeros((S, S // 2, 3), dtype=np.uint8))      # twice as tall as wide
    blob = backend.blobs[0][0]
    assert (blob[:, :, -1] == 114).all() and (blob[:, :, 0] == 0).all()   # right padded, left is the picture
    plain = OnnxYoloxDetector(backend_impl=_FakeBackend(head), input_size=S).detect(
        np.zeros((S, S, 3), dtype=np.uint8))
    # The same head, read through the padding: x doubles, y stays.
    assert found[0].box[1] == pytest.approx(plain[0].box[1])
    assert found[0].box[0] == pytest.approx(min(1.0, plain[0].box[0] * 2))
