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
   ``--images`` takes a folder of stills instead, each one fitted into the
   square with grey bars, the way the detector feeds a whole frame. That is
   the set for a model run at 1280 on whole frames, such as the aerial one.
2. ``submit_quantize_job`` with 8-bit weights and 8- or 16-bit activations.
   ``--range-scheme min_max`` keeps the full range every layer showed during
   calibration. AI Hub's default cuts the rare high values off, and a model
   whose confident scores are rare (small objects in a 1280 frame) then never
   reports above about 0.5: the aerial 8-bit build needed ``min_max``.
3. ``submit_compile_job --target_runtime precompiled_qnn_onnx`` for the
   device: a small ``model.onnx`` that points at a ``model.bin`` compiled for
   that chip and that runtime version.

Needs an AI Hub account and ``pip install qai-hub opencv-python numpy``, with
the token configured once (``qai-hub configure --api_token ...``).

    python scripts/yolox_aihub_qcs8275.py yolox_s_split.onnx out/ \\
        --clip road.mp4 --clip lobby.mp4 --clip cafe.mp4

    python scripts/yolox_aihub_qcs8275.py aerial-yolox-s-1280-split.onnx out/ \\
        --images calib/ --size 1280 --range-scheme min_max --activations 8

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


def stills(folder: str, count: int, size: int):
    """Up to ``count`` stills spread over the folder, letterboxed like a whole frame."""
    import cv2
    import numpy as np

    names = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
    if not names:
        raise SystemExit(f"{folder}: no .jpg or .png stills")
    step = max(1.0, len(names) / count)
    out = []
    for i in range(min(count, len(names))):
        img = cv2.imread(str(names[int(i * step)]))
        if img is None:
            raise SystemExit(f"{names[int(i * step)]}: cannot read the still")
        ratio = min(size / img.shape[0], size / img.shape[1])
        small = cv2.resize(img, (int(img.shape[1] * ratio), int(img.shape[0] * ratio)))
        square = np.full((size, size, 3), 114, np.uint8)
        square[: small.shape[0], : small.shape[1]] = small
        out.append(square)
    return np.stack(out).transpose(0, 3, 1, 2).astype(np.float32)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("model", help="split-head YOLOX ONNX (see yolox_split_head.py)")
    ap.add_argument("out", help="directory for the results")
    ap.add_argument("--clip", action="append", default=[], help="footage to calibrate on; repeat")
    ap.add_argument("--images", help="folder of stills to calibrate on instead, letterboxed whole")
    ap.add_argument("--image-count", type=int, default=100, help="stills taken from --images")
    ap.add_argument(
        "--range-scheme",
        choices=["auto", "mse_minimizer", "min_max"],
        default="auto",
        help="how AI Hub sets each layer's range; min_max keeps rare high scores",
    )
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
    if bool(args.clip) == bool(args.images):
        ap.error("give either --clip (one or more) or --images")
    if args.images:
        samples = stills(args.images, args.image_count, args.size)
        print(f"calibration: {len(samples)} stills from {args.images}; uploading to AI Hub")
    else:
        samples = calibration(args.clip, args.per_clip, args.size, args.seed)
        print(f"calibration: {len(samples)} samples from {len(args.clip)} clips; uploading to AI Hub")
    dataset = hub.upload_dataset({args.input_name: [samples[i : i + 1] for i in range(len(samples))]})
    model = hub.upload_model(args.model)
    ids: dict = {"dataset": dataset.dataset_id, "model": model.model_id, "quantize": {}, "compile": {}}

    wanted = {"8": ["w8a8"], "16": ["w8a16"], "both": ["w8a8", "w8a16"]}[args.activations]
    dtype = {"w8a8": hub.QuantizeDtype.INT8, "w8a16": hub.QuantizeDtype.INT16}
    for tag in wanted:
        quant = hub.submit_quantize_job(
            model,
            dataset,
            weights_dtype=hub.QuantizeDtype.INT8,
            activations_dtype=dtype[tag],
            options="" if args.range_scheme == "auto" else f"--range_scheme {args.range_scheme}",
            name=f"yolox {tag}",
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
