# ============================================================
# OpenNVR — pre-baked aerial detection ONNX weights image
# ============================================================
#
# The detect pipeline's `aerial` profile (detect_pipeline/profiles.py,
# entry aerial-26n) runs a YOLO26n fine-tuned on drone footage, and
# `aerial-yolox` (entry aerial-yolox-s) a YOLOX-s fine-tuned on the same
# footage, built on YOLOX. Neither is part of the stock weights
# volume, so until this image a camera switched to an aerial model
# stayed on its old model until someone downloaded the graph and copied
# it into the volume by hand. On a filtered
# network (reported from IN/CN/IR) the download is not always possible
# on the box itself; an image can be pulled or moved with docker save.
#
# The aerial-weights-init service in docker-compose.yml copies both graphs
# from this image into the shared weights volume. It runs only when
# asked (`docker compose run --rm aerial-weights-init`), because most
# sites have no camera that looks down.
#
# The models are ours, so each graph comes from a release asset on the
# adapter repo, pinned below. Re-training publishes a new asset and
# bumps the tag and the checksum; nothing here re-trains. The image tag
# is the newest release it carries.
#
#   aerial-detection v1.0.0
#   Data     SeaDronesSee object detection v2 (CC0 1.0)
#            + UAV-OBB v4 (CC BY 4.0)
#   Training YOLO26n, imgsz 1280, 73 epochs (early stop), seed 0
#   val      mAP50 0.846  mAP50-95 0.579
#   test     mAP50 0.891 (UAV-OBB test split, 16 images)
#   Export   ONNX opset 12, imgsz 1280, end2end off — 10.3 MB
#
#   aerial-detection v1.1.0 (the same data, split and classes)
#   Training YOLOX-s from Megvii's COCO weights, imgsz 1280, 60 epochs
#   val      mAP50 0.836  mAP50-95 0.568 (pycocotools)
#   Export   ONNX, imgsz 1280, stock YOLOX head — 35.8 MB
#
# Build it yourself, if you would rather not pull:
#     docker build -t ghcr.io/open-nvr/aerial-detection-weights:v1.1.0 \
#       examples/aerial-detection-weights

FROM alpine:3.20

# Pinned to a release asset and to its SHA-256, which is the same value
# the detector checks the file against (profiles.py). A copy that does
# not match is refused there anyway, so refusing it here turns a quiet
# "the camera never switched" on site into a failed build in CI.
ARG AERIAL_ONNX_URL=https://github.com/open-nvr/ai-adapter/releases/download/aerial-detection-v1.0.0/aerial-26n-1280.onnx
ARG AERIAL_ONNX_SHA256=a5b3caaed094fbd881518744fdf74e8231f6eff6ea9acf730a5c75d1a3951f50
ARG AERIAL_YOLOX_ONNX_URL=https://github.com/open-nvr/ai-adapter/releases/download/aerial-detection-v1.1.0/aerial-yolox-s-1280.onnx
ARG AERIAL_YOLOX_ONNX_SHA256=a6fbb2224ebe8f4059697052b49a23bcff50fc49428a8a0d4d7c003e794d3570

RUN apk add --no-cache wget \
 && fetch() { \
      if ! wget -q -O "/$1" "$2"; then \
        echo "" >&2; \
        echo "Could not download the weights:" >&2; \
        echo "  $2" >&2; \
        echo "" >&2; \
        echo "On a release asset this is almost always a 404: no release," >&2; \
        echo "or no asset under that exact tag and filename. Publish the" >&2; \
        echo "asset, or point the build argument at one that exists." >&2; \
        exit 1; \
      fi; \
      SUM=$(sha256sum "/$1" | cut -d' ' -f1); \
      if [ "$SUM" != "$3" ]; then \
        echo "" >&2; \
        echo "$2" >&2; \
        echo "has SHA-256 ${SUM}," >&2; \
        echo "expected    $3." >&2; \
        echo "" >&2; \
        echo "The detector refuses a copy that does not match its" >&2; \
        echo "checksum, so this image would install a model that never" >&2; \
        echo "runs. A re-trained model ships under a new tag with its" >&2; \
        echo "own checksum, in profiles.py and here." >&2; \
        exit 1; \
      fi; \
      echo "Baked $1 ($(wc -c < "/$1") bytes, sha256 ${SUM})."; \
    } \
 && fetch aerial-26n-1280.onnx "${AERIAL_ONNX_URL}" "${AERIAL_ONNX_SHA256}" \
 && fetch aerial-yolox-s-1280.onnx "${AERIAL_YOLOX_ONNX_URL}" "${AERIAL_YOLOX_ONNX_SHA256}" \
 && apk del wget

# The credits travel with the file: UAV-OBB is CC BY 4.0, which asks for
# attribution wherever the model goes, and a comment in this Dockerfile
# is not in the image.
RUN printf '%s\n' \
      'aerial-26n-1280.onnx (aerial-detection v1.0.0)' \
      'YOLO26n (Ultralytics, AGPL-3.0) fine-tuned by OpenNVR.' \
      'Training data:' \
      '  SeaDronesSee object detection v2, CC0 1.0' \
      '  UAV-OBB v4, CC BY 4.0, Mendeley Data doi:10.17632/6snrjwcpkh.4' \
      '' \
      'aerial-yolox-s-1280.onnx (aerial-detection v1.1.0)' \
      'YOLOX-s (Megvii, Apache-2.0, Copyright (c) 2021-2022 Megvii Inc.)' \
      'fine-tuned by OpenNVR on the same training data.' \
      'These weights: AGPL-3.0-or-later, Copyright (c) 2026 OpenNVR.' \
      'A commercial licence is available: contact@opennvr.org' \
      > /NOTICE

LABEL org.opencontainers.image.title="OpenNVR aerial detection weights"
LABEL org.opencontainers.image.description="Pre-built aerial-26n-1280.onnx (YOLO26n) and aerial-yolox-s-1280.onnx (YOLOX-s), both fine-tuned on drone footage at imgsz 1280, for the detect pipeline's aerial and aerial-yolox profiles."
LABEL org.opencontainers.image.source="https://github.com/open-nvr/open-nvr"
LABEL org.opencontainers.image.licenses="AGPL-3.0-or-later"
LABEL org.opencontainers.image.vendor="OpenNVR"
LABEL com.opennvr.aerial-detection.version="1.1.0"
LABEL com.opennvr.aerial-detection.opset="12"
LABEL com.opennvr.aerial-detection.imgsz="1280"
LABEL com.opennvr.aerial-detection.data="SeaDronesSee object detection v2 (CC0 1.0); UAV-OBB v4 (CC BY 4.0, Mendeley Data doi:10.17632/6snrjwcpkh.4)"
