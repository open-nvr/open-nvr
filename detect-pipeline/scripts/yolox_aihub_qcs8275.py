#!/usr/bin/env python3
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Quantise and compile a split-head YOLOX for a Qualcomm NPU on Qualcomm AI Hub.

This is the recipe that produced the builds in ``models/``. It runs on a
workstation, not on the board, and it UPLOADS the calibration frames to
Qualcomm's cloud: pass only footage you are allowed to send there, never a
customer's cameras.

Steps:

1. Calibration set: from each clip, frames spread over its length, each one
   twice: the whole frame resized to the model square, and one random square
   region resized to it (what a motion crop looks like). BGR, 0..255,
   float32, NCHW: YOLOX's own input.
2. ``submit_quantize_job`` with 8-bit weights and 8- or 16-bit activations.
3. ``submit_compile_job --target_runtime precompiled_qnn_onnx`` for the
   device: a small ``model.onnx`` that points at a ``model.bin`` compiled for
   that chip and that runtime version.

Needs an AI Hub account and ``pip install qai-hub opencv-python numpy``, with
the token configured once (``qai-hub configure --api_token ...``).

    python scripts/yolox_aihub_qcs8275.py yolox_s_split.onnx out/ \\
        --clip road.mp4 --clip lobby.mp4 --clip cafe.mp4

Two things that do not work, so nobody tries them twice: the target runtime
``qnn_context_binary`` is not accepted for this device, and a 16-bit
activation model does not compile to ``tflite``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def calibration(clips: list[str], per_clip: int, size: int, seed: int):
    import cv2
    import numpy as np

    rng = np.random.default_rng(seed)
    out = []
    for path in clips:
        cap = cv2.VideoCapture(path)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if total <= 0:
            raise SystemExit(f"{path}: cannot read the clip")
        want = {int(i) for i in np.linspace(0, total - 1, per_clip + 2)[1:-1]}
        index = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if index in want:
                h, w = frame.shape[:2]
                out.append(cv2.resize(frame, (size, size)))
                side = min(int(h * rng.uniform(0.35, 0.8)), w)
                x = int(rng.integers(0, w - side + 1))
                y = int(rng.integers(0, h - side + 1))
                out.append(cv2.resize(frame[y : y + side, x : x + side], (size, size)))
            index += 1
        cap.release()
    return np.stack(out).transpose(0, 3, 1, 2).astype(np.float32)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("model", help="split-head YOLOX ONNX (see yolox_split_head.py)")
    ap.add_argument("out", help="directory for the results")
    ap.add_argument("--clip", action="append", required=True, help="footage to calibrate on; repeat")
    ap.add_argument("--per-clip", type=int, default=17, help="frames taken from each clip (two samples each)")
    ap.add_argument("--size", type=int, default=640, help="the model's input square")
    ap.add_argument("--input-name", default="images")
    ap.add_argument("--device", default="Arduino VENTUNO Q", help="AI Hub device name")
    ap.add_argument("--activations", choices=["8", "16", "both"], default="both")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    import qai_hub as hub

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    samples = calibration(args.clip, args.per_clip, args.size, args.seed)
    print(f"calibration: {len(samples)} samples from {len(args.clip)} clips; uploading to AI Hub")
    dataset = hub.upload_dataset({args.input_name: [samples[i : i + 1] for i in range(len(samples))]})
    model = hub.upload_model(args.model)
    ids: dict = {"dataset": dataset.dataset_id, "model": model.model_id, "quantize": {}, "compile": {}}

    wanted = {"8": ["w8a8"], "16": ["w8a16"], "both": ["w8a8", "w8a16"]}[args.activations]
    dtype = {"w8a8": hub.QuantizeDtype.INT8, "w8a16": hub.QuantizeDtype.INT16}
    for tag in wanted:
        quant = hub.submit_quantize_job(
            model, dataset, weights_dtype=hub.QuantizeDtype.INT8, activations_dtype=dtype[tag], name=f"yolox {tag}"
        )
        ids["quantize"][tag] = quant.job_id
        status = quant.wait()
        if not status.success:
            raise SystemExit(f"quantise {tag} failed: {status.message}")
        quant.get_target_model().download(str(out / f"qdq-{tag}"))
        compiled = hub.submit_compile_job(
            model=quant.get_target_model(),
            device=hub.Device(args.device),
            options="--target_runtime precompiled_qnn_onnx",
            name=f"yolox {tag} precompiled",
        )
        ids["compile"][tag] = compiled.job_id
        status = compiled.wait()
        if not status.success:
            raise SystemExit(f"compile {tag} failed: {status.message}")
        compiled.get_target_model().download(str(out / tag))
        print(f"{tag}: done")
    (out / "aihub-ids.json").write_text(json.dumps(ids, indent=2))
    print(f"results in {out}; the downloads are zip files holding model.onnx and model.bin")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
