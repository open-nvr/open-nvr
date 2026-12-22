#!/usr/bin/env python3
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rewrite an official YOLOX ONNX export so its head has two outputs.

The stock export ends in one tensor, ``(1, N, 5 + C)``: four raw box terms
(about -2..3), objectness and the class probabilities (0..1) side by side.
Quantised to 8 bits that tensor gets ONE scale, the box terms set it, and the
scores are left with a handful of steps. Measured on our footage, a stock
head quantised that way found half the people the float model did.

This script cuts the graph just before that final concat and writes:

    boxes   (1, 4, N)   raw box terms, exactly as the stock head has them
    scores  (1, C, N)   objectness x class probability

Each output then gets its own scale. The float results are unchanged: the
script checks them against the stock model when onnxruntime is installed.
``detect_pipeline.yolox_detector`` reads both layouts.

Needs the ``onnx`` package (not a pipeline dependency):

    pip install onnx onnxruntime
    python scripts/yolox_split_head.py yolox_s.onnx yolox_s_split.onnx
"""

from __future__ import annotations

import argparse
import sys


def split_head(src: str, dst: str) -> tuple[int, int]:
    """Write the split model to ``dst``; return ``(classes, cells)``."""
    import numpy as np
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    model = onnx.load(src)
    graph = model.graph
    if len(graph.output) != 1:
        raise SystemExit(f"{src}: expected one output, found {len(graph.output)}; is it already split?")
    out_name = graph.output[0].name
    dims = [d.dim_value for d in graph.output[0].type.tensor_type.shape.dim]
    if len(dims) != 3 or dims[2] < 6:
        raise SystemExit(f"{src}: output shape {dims} is not a stock YOLOX head (1, N, 5 + C)")
    cells, classes = dims[1], dims[2] - 5

    by_out = {o: n for n in graph.node for o in n.output}
    # Stock tail: per level Concat(reg, obj, cls) -> Reshape, then Concat over
    # the levels -> Transpose -> output.
    transpose = by_out[out_name]
    final_cat = by_out[transpose.input[0]]
    reshapes = [by_out[r] for r in final_cat.input]
    levels = [by_out[r.input[0]] for r in reshapes]
    if transpose.op_type != "Transpose" or final_cat.op_type != "Concat" or any(
        lv.op_type != "Concat" or len(lv.input) != 3 for lv in levels
    ):
        raise SystemExit(f"{src}: the last layers are not the stock YOLOX head; nothing written")

    drop = {id(transpose), id(final_cat)} | {id(r) for r in reshapes} | {id(lv) for lv in levels}
    keep = [n for n in graph.node if id(n) not in drop]
    graph.initializer.extend(
        [
            numpy_helper.from_array(np.array([1, 4, -1], np.int64), "sh_box"),
            numpy_helper.from_array(np.array([1, classes, -1], np.int64), "sh_sc"),
        ]
    )
    new, boxes, scores = [], [], []
    for i, level in enumerate(levels):
        reg, obj, cls = level.input
        new += [
            helper.make_node("Reshape", [reg, "sh_box"], [f"box_l{i}"]),
            helper.make_node("Mul", [cls, obj], [f"sc_mul{i}"]),
            helper.make_node("Reshape", [f"sc_mul{i}", "sh_sc"], [f"sc_l{i}"]),
        ]
        boxes.append(f"box_l{i}")
        scores.append(f"sc_l{i}")
    new += [
        helper.make_node("Concat", boxes, ["boxes"], axis=2),
        helper.make_node("Concat", scores, ["scores"], axis=2),
    ]
    # An export that was not simplified keeps the Shape and Gather nodes that
    # fed the Reshapes removed above. Left in, they are dead ends the compiler
    # refuses, so drop every node the two outputs do not need.
    nodes = keep + new
    need, live = {"boxes", "scores"}, []
    for n in reversed(nodes):
        if any(o in need for o in n.output):
            live.append(n)
            need.update(n.input)
    del graph.node[:]
    graph.node.extend(live[::-1])
    del graph.output[:]
    graph.output.extend(
        [
            helper.make_tensor_value_info("boxes", TensorProto.FLOAT, [1, 4, cells]),
            helper.make_tensor_value_info("scores", TensorProto.FLOAT, [1, classes, cells]),
        ]
    )
    onnx.checker.check_model(model)
    onnx.save(model, dst)
    return classes, cells


def check(src: str, dst: str) -> float | None:
    """Largest difference between the two models on a random input, or None."""
    try:
        import numpy as np
        import onnxruntime as ort
    except ImportError:
        return None
    a = ort.InferenceSession(src, providers=["CPUExecutionProvider"])
    b = ort.InferenceSession(dst, providers=["CPUExecutionProvider"])
    inp = a.get_inputs()[0]
    x = (np.random.default_rng(0).random([d if isinstance(d, int) else 1 for d in inp.shape]) * 255).astype(np.float32)
    stock = a.run(None, {inp.name: x})[0][0]
    box, score = b.run(None, {inp.name: x})
    return float(max(np.abs(stock[:, :4].T - box[0]).max(), np.abs((stock[:, 4:5] * stock[:, 5:]).T - score[0]).max()))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("src", help="official YOLOX ONNX export")
    ap.add_argument("dst", help="where to write the split model")
    args = ap.parse_args()
    classes, cells = split_head(args.src, args.dst)
    print(f"wrote {args.dst}: boxes (1, 4, {cells}), scores (1, {classes}, {cells})")
    diff = check(args.src, args.dst)
    if diff is None:
        print("onnxruntime is not installed: results not compared with the stock model")
    else:
        print(f"largest difference from the stock model: {diff:.2e}")
        if diff > 1e-3:
            print("the split model does not match the stock one", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
