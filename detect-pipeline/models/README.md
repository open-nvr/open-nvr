# YOLOX for the Qualcomm QCS8275 NPU

Detectors for the Hexagon NPU of the Qualcomm Dragonwing IQ-8275
(QCS8275), the chip on the Arduino Ventuno Q. They are YOLOX models:
Megvii's own (Apache-2.0) and two that OpenNVR trained from them (the
aerial and the seabed model; see Licence below), quantised to 8 bits with our own calibration frames and compiled
ahead of time for that chip.

| Folder | Model | Use it when |
| --- | --- | --- |
| `yolox-m-qcs8275/w8a8/` | YOLOX-m, 8-bit | **The default choice.** Same NPU time as YOLO26n, more found. |
| `yolox-s-qcs8275/w8a8/` | YOLOX-s, 8-bit | NPU time is tight (many cameras): about 60 % of the time. |
| `yolox-s-qcs8275/w8a16/` | YOLOX-s, 16-bit activations | Kept for comparison; slower for little gain. |

Each folder has a `SHA256SUMS`. These files are not in the container image
(`.dockerignore` leaves `models/` out). The Qualcomm compose overlay mounts
this folder into the detector container at `/app/models`, read-only, so an
install from a checkout has them without copying.

## Use

```bash
# .env, on a Ventuno Q with the Qualcomm NPU overlay
DETECT_PROFILE=accurate     # YOLOX-m; fast = YOLOX-s; auto = the best one present
```

That one line sets everything below. By hand, without a profile:

```bash
DETECT_DETECTOR=yolox
DETECT_ONNX_MODEL=/app/models/yolox-m-qcs8275/w8a8/model.onnx
DETECT_ONNX_INPUT=640
DETECT_ONNX_BACKEND=ort
DETECT_ONNX_PROVIDERS=QNNExecutionProvider:htp
DETECT_CONF=0.6
DETECT_MODEL_ID=yolox-m-w8a8      # the metrics label; the file is only called model.onnx
```

`model.onnx` is a few hundred bytes: it only points at `model.bin` beside
it, so the two must stay in one folder.

**A compiled model is tied to the chip and to the runtime version.** These
were compiled for QCS8275 with QAIRT 2.51, which is what `onnxruntime-qnn`
2.7.0 carries. On another chip, or after a runtime upgrade that changes the
QAIRT version, the pipeline refuses to start the detector and says so; it
does not fall back to the CPU. Compile again with the recipe below.

## Where they come from

1. `yolox_s.onnx` and `yolox_m.onnx` from the Megvii YOLOX release 0.1.1rc0
   (<https://github.com/Megvii-BaseDetection/YOLOX>, Apache-2.0, COCO
   weights). SHA-256 `c5c2d13e…98063` (s) and `21ff6cfd…15b3f` (m).
2. `scripts/yolox_split_head.py` rewrote the head into two outputs, boxes
   and scores. No weight changed; the float results are identical. Without
   this step an 8-bit model loses about half its detections, because boxes
   and scores share one 8-bit scale.
3. `scripts/yolox_aihub_qcs8275.py`: Qualcomm AI Hub quantised each model
   against 102 calibration samples (51 frames from three of our own test
   clips, each as a whole frame and as one square region) and compiled it
   with `--target_runtime precompiled_qnn_onnx` for the device "Arduino
   VENTUNO Q". AI Hub build `aihub-2026.12.03.0`.

The float and quantised-but-uncompiled models are not kept here; the two
scripts reproduce them.

The checksums in `SHA256SUMS` are also in the detector's catalogue
(`detect_pipeline/profiles.py`), which checks the files before a profile
uses them. A new build therefore needs both updated, and a test fails
until they agree.

## The aerial model

`aerial-yolox-s-qcs8275/w8a8/` is the catalogue's 8-bit build of the
YOLOX-s trained on drone footage (`aerial-yolox`, described in
`../README.md`). **Its files are not in this folder and not published
yet.** Where they are absent the `aerial-yolox` profile runs the float
model, which also runs on the NPU, at about 46 ms a whole 1080p frame
against 18.5 ms for this build.

It is made like the builds above, with three differences:

1. Start from `aerial-yolox-s-1280.onnx` (the release asset the weights
   image carries). `scripts/yolox_split_head.py` also removes the layers the
   new head no longer needs; an export that was not simplified kept them,
   and the compiler refused the model.
2. Calibrate on whole frames at the model's input size, fitted into the
   square with grey bars as the detector does, not on motion crops:
   `--images <folder> --size 1280`. Ours were 100 training images, 50 from
   each data set.
3. Quantise with `--range-scheme min_max`. With AI Hub's default the model
   never scored above about 0.5: small objects in a 1280 frame make
   confident scores rare, and the default range cut them off.

```bash
python scripts/yolox_split_head.py aerial-yolox-s-1280.onnx aerial-yolox-s-1280-split.onnx
python scripts/yolox_aihub_qcs8275.py aerial-yolox-s-1280-split.onnx out/ \
    --images calib/ --size 1280 --range-scheme min_max --activations 8
```

Measured on a Ventuno Q, on the 1,765 validation images: mAP50 0.825 and
mAP50-95 0.537, against 0.836 and 0.568 for the float model. Unpack
`model.onnx` and `model.bin` into `aerial-yolox-s-qcs8275/w8a8/` here or
under the weights volume. The catalogue holds the checksums of our build;
a build from other calibration images differs and is refused, so run that
one with `DETECT_PROFILE=manual` and the settings shown under "Use", with
`DETECT_ONNX_INPUT=1280`, `DETECT_CONF=0.45` and the aerial class names in
`DETECT_ONNX_LABELS`.

## The seabed model

`seabed-yolox-s-qcs8275/w8a8/` is the catalogue's 8-bit build of the
YOLOX-s trained on underwater ROV footage (`seabed`, described in
`../README.md`). **Its files are not in this folder and not published
yet.** Where they are absent the `seabed` profile runs the float model,
which also runs on the NPU.

It is made exactly like the aerial build above, from
`seabed-yolox-s-1280.onnx` (the `seabed-detection-v1.0.0` release asset).
Ours was calibrated on 100 training images, taken evenly across the
recordings, none of them in the validation or test split:

```bash
python scripts/yolox_split_head.py seabed-yolox-s-1280.onnx seabed-yolox-s-1280-split.onnx
python scripts/yolox_aihub_qcs8275.py seabed-yolox-s-1280-split.onnx out/ \
    --images calib/ --size 1280 --range-scheme min_max --activations 8
```

Measured on a Ventuno Q with the scoring script, the NPU shared with a
running stack: validation mAP50 0.476 and mAP50-95 0.302 (862 images),
against 0.490 and 0.328 for the float model; test 0.397 and 0.260 (856
images), against 0.413 and 0.278. The model call takes 11.9 ms
back-to-back and 15.2 ms over the validation set. In the running detector
a call on a whole 1080p frame takes 30.5 ms against 61 ms for the float
model, and 57 ms against about 140 ms once objects are tracked
(`../README.md` has the table). The floor stays at 0.4: the build's mean
F1 is flat from 0.3 to 0.45. Unpack `model.onnx` and `model.bin` into
`seabed-yolox-s-qcs8275/w8a8/` here or under the weights volume. As with
the aerial build, the catalogue holds the checksums of our build; run one
made from other calibration images with `DETECT_PROFILE=manual`,
`DETECT_ONNX_INPUT=1280`, `DETECT_CONF=0.4` and the seabed class names in
`DETECT_ONNX_LABELS`.

## Measured

Labels: 570 objects (445 people, 125 vehicles) on 125 frames of three clips,
checked by two large models and by eye, not drawn by hand. Found = share of
labelled objects detected at IoU 0.5, through this pipeline (motion crops,
2 fps). NPU time is per crop on a Ventuno Q whose NPU was shared with a
running stack, back-to-back and paced.

| Model | People found | Vehicles found | False alarms | NPU time |
| --- | --- | --- | --- | --- |
| YOLO26n at 0.4 (the default) | 64 % | 58 % | 4 | 7.5 ms |
| **YOLOX-m 8-bit at 0.6** | **72 %** | **59 %** | **4** | **6.5–7.0 ms** |
| YOLOX-m 8-bit at 0.5 | 76 % | 62 % | 10 | 6.5–7.0 ms |
| YOLOX-s 8-bit at 0.6 | 67 % | 50 % | 2 | 4.1–4.7 ms |
| YOLOX-s 8-bit at 0.45 | 73 % | 57 % | 8 | 4.1–4.7 ms |
| YOLOX-s 16-bit at 0.6 | 71 % | 54 % | 3 | 8.5–9.2 ms |

Accuracy was measured on a CPU with the quantised models before compiling.
On the board's NPU, on whole frames, the compiled models gave the same
results as on the CPU for YOLOX-s, and for YOLOX-m at 0.5 found 58 % of
people and 86 % of vehicles with no false alarm (YOLO26n: 34 % and 76 %).

Keep the floor at 0.6: below it the models find more, but false alarms rise
faster than with the default detector.

### Known difference: number plates

On a looping road clip, one Ventuno Q, a day each: the plate reader raised
about 158 plate alerts an hour with YOLO26n, 143–150 with YOLOX-m at 0.6 and
137 with YOLOX-s at 0.6. The boxes are the same size where both detectors
find a vehicle. The difference is that YOLOX multiplies objectness into its
score, and objectness drops when a close vehicle is cut by the edge of the
crop the detector is given; those frames fall under 0.6, and they are the
frames plate crops are taken from. On identical crops YOLOX-m passed 0.6 on
96 % of large vehicles inside the crop and 82 % of those touching its edge.
Not fixed; the count includes misread variants of one plate, so it is a
rough gauge.

## Licence

**The stock models** (`yolox-s-qcs8275`, `yolox-m-qcs8275`). The weights
derive from Megvii's YOLOX-s and YOLOX-m, Apache License 2.0, Copyright (c)
2021-2022 Megvii Inc. Changes made: head split into two outputs; quantised;
compiled for the QCS8275 with Qualcomm AI Hub. They stay Apache-2.0.

**The aerial and the seabed model** (`aerial-yolox-s-1280.onnx`,
`seabed-yolox-s-1280.onnx` and every build made from them). OpenNVR trained
these from Megvii's COCO YOLOX-s weights on the data credited in
`../README.md`. The trained weights are Copyright (c) 2026 OpenNVR and
licensed AGPL-3.0-or-later, like the rest of OpenNVR. A commercial licence
is available for a product that cannot ship AGPL: contact@opennvr.org.
Megvii's Apache-2.0 notice and the data credits still travel with them.

See `../NOTICE`.
