# ============================================================
# OpenNVR — pre-baked aerial detection ONNX weights image
# ============================================================
#
# The detect pipeline's `aerial` profile (detect_pipeline/profiles.py,
# entry aerial-26n) runs a YOLO26n fine-tuned on drone footage. It is
# not part of the stock weights volume, so until this image a camera
# switched to Aerial stayed on its old model until someone downloaded
# the graph and copied it into the volume by hand. On a filtered
# network (reported from IN/CN/IR) the download is not always possible
# on the box itself; an image can be pulled or moved with docker save.
#
# The aerial-weights-init service in docker-compose.yml copies the graph
# from this image into the shared weights volume. It runs only when
# asked (`docker compose run --rm aerial-weights-init`), because most
# sites have no camera that looks down.
#
# The model is ours, so the graph comes from a release asset on the
# adapter repo, pinned below. Re-training publishes a new asset and
# bumps the tag and the checksum; nothing here re-trains.
#
#   aerial-detection v1.0.0
#   Data     SeaDronesSee object detection v2 (CC0 1.0)
#            + UAV-OBB v4 (CC BY 4.0)
#   Training YOLO26n, imgsz 1280, 73 epochs (early stop), seed 0
#   val      mAP50 0.846  mAP50-95 0.579
#   test     mAP50 0.891 (UAV-OBB test split, 16 images)
#   Export   ONNX opset 12, imgsz 1280, end2end off — 10.3 MB
#
# Build it yourself, if you would rather not pull:
#     docker build -t ghcr.io/open-nvr/aerial-detection-weights:v1.0.0 \
#       examples/aerial-detection-weights

FROM alpine:3.20

# Pinned to a release asset and to its SHA-256, which is the same value
# the detector checks the file against (profiles.py). A copy that does
# not match is refused there anyway, so refusing it here turns a quiet
# "the camera never switched" on site into a failed build in CI.
ARG AERIAL_ONNX_URL=https://github.com/open-nvr/ai-adapter/releases/download/aerial-detection-v1.0.0/aerial-26n-1280.onnx
ARG AERIAL_ONNX_SHA256=a5b3caaed094fbd881518744fdf74e8231f6eff6ea9acf730a5c75d1a3951f50

RUN apk add --no-cache wget \
 && if ! wget -q -O /aerial-26n-1280.onnx "${AERIAL_ONNX_URL}"; then \
      echo "" >&2; \
      echo "Could not download the weights:" >&2; \
      echo "  ${AERIAL_ONNX_URL}" >&2; \
      echo "" >&2; \
      echo "On a release asset this is almost always a 404: no release," >&2; \
      echo "or no asset under that exact tag and filename. Publish the" >&2; \
      echo "asset, or point AERIAL_ONNX_URL at one that exists." >&2; \
      exit 1; \
    fi \
 && SUM=$(sha256sum /aerial-26n-1280.onnx | cut -d' ' -f1) \
 && if [ "$SUM" != "${AERIAL_ONNX_SHA256}" ]; then \
      echo "" >&2; \
      echo "${AERIAL_ONNX_URL}" >&2; \
      echo "has SHA-256 ${SUM}," >&2; \
      echo "expected    ${AERIAL_ONNX_SHA256}." >&2; \
      echo "" >&2; \
      echo "The detector refuses a copy that does not match its" >&2; \
      echo "checksum, so this image would install a model that never" >&2; \
      echo "runs. A re-trained model ships under a new tag with its" >&2; \
      echo "own checksum, in profiles.py and here." >&2; \
      exit 1; \
    fi \
 && echo "Baked aerial-26n-1280.onnx ($(wc -c < /aerial-26n-1280.onnx) bytes, sha256 ${SUM})." \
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
      > /NOTICE

LABEL org.opencontainers.image.title="OpenNVR aerial detection weights"
LABEL org.opencontainers.image.description="Pre-built aerial-26n-1280.onnx (YOLO26n fine-tuned on drone footage, opset 12, imgsz 1280) for the detect pipeline's aerial profile."
LABEL org.opencontainers.image.source="https://github.com/open-nvr/open-nvr"
LABEL org.opencontainers.image.licenses="AGPL-3.0-or-later"
LABEL org.opencontainers.image.vendor="OpenNVR"
LABEL com.opennvr.aerial-detection.version="1.0.0"
LABEL com.opennvr.aerial-detection.opset="12"
LABEL com.opennvr.aerial-detection.imgsz="1280"
LABEL com.opennvr.aerial-detection.data="SeaDronesSee object detection v2 (CC0 1.0); UAV-OBB v4 (CC BY 4.0, Mendeley Data doi:10.17632/6snrjwcpkh.4)"
