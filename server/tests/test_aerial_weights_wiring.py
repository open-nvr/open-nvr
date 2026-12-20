# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The aerial model's weights image, kept in step with the detector.

The detect pipeline's ``aerial`` profile runs ``aerial-26n-1280.onnx`` only
when the copy in the weights volume passes the SHA-256 in ``profiles.py``.
The image that puts it there pins its own copy of that value, its compose
service writes to the volume the detector reads, and its workflow builds
it. If any of these drifts apart, the camera switched to Aerial quietly
keeps its old model, so each link is checked here, as text, like the other
weights images.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE = (REPO_ROOT / "docker-compose.yml").read_text()
_DOCKERFILE = (REPO_ROOT / "examples/aerial-detection-weights/Dockerfile").read_text()
_PROFILES = (REPO_ROOT / "detect-pipeline/detect_pipeline/profiles.py").read_text()
_WORKFLOW = REPO_ROOT / ".github/workflows/build-aerial-detection-weights.yml"
_MANIFEST = (REPO_ROOT / ".github/workflows/release-manifest.yml").read_text()

FILE = "aerial-26n-1280.onnx"


def _service_block(name: str) -> str:
    anchor = f"\n  {name}:\n"
    assert anchor in _COMPOSE, f"no {name} service in docker-compose.yml"
    rest = _COMPOSE[_COMPOSE.index(anchor) + len(anchor):]
    end = rest.find("\n\n  ")
    return rest if end == -1 else rest[:end]


def _detector_checksum() -> str:
    found = re.findall(rf'\("{re.escape(FILE)}",\s*"([0-9a-f]{{64}})"\)', _PROFILES)
    assert len(found) == 1, f"expected one checksum for {FILE} in profiles.py, found {found}"
    return found[0]


def test_the_image_pins_the_checksum_the_detector_accepts():
    pinned = re.search(r"ARG AERIAL_ONNX_SHA256=([0-9a-f]{64})", _DOCKERFILE)
    assert pinned, "the Dockerfile must pin the graph's SHA-256"
    assert pinned.group(1) == _detector_checksum(), (
        "the image would install a file the detector refuses — a re-trained "
        "model needs its new checksum in both places")


def test_the_image_downloads_the_file_the_profile_names():
    url = re.search(r"ARG AERIAL_ONNX_URL=(\S+)", _DOCKERFILE)
    assert url and url.group(1).endswith("/" + FILE)
    assert f'file="{FILE}"' in _PROFILES, "the aerial-26n entry must name this file"


def test_the_init_writes_into_the_volume_the_detector_reads():
    init = _service_block("aerial-weights-init")
    assert "opennvr_yolov8_weights:/weights" in init
    assert f"/weights/{FILE}" in init
    detector = _service_block("detect-pipeline")
    assert "opennvr_yolov8_weights:/app/model_weights" in detector


def test_the_init_runs_only_when_asked():
    # Most sites have no camera that looks down; `up` must not pull it.
    init = _service_block("aerial-weights-init")
    assert re.search(r"profiles:\s*\[aerial\]", init)
    assert 'entrypoint: ["sh", "-ec"]' in init, (
        "a string command is word-split by compose and copies nothing — "
        "see yolov8-weights-init")


def test_the_image_tag_matches_the_release_the_dockerfile_pins():
    image = re.search(r"aerial-detection-weights:v(\d+\.\d+\.\d+)", _COMPOSE)
    release = re.search(r"aerial-detection-v(\d+\.\d+\.\d+)/", _DOCKERFILE)
    default = re.search(r'default: "(\d+\.\d+\.\d+)"', _WORKFLOW.read_text())
    assert image and release and default
    assert image.group(1) == release.group(1) == default.group(1)


def test_the_image_is_built_and_counted_in_the_release():
    assert _WORKFLOW.is_file()
    text = _WORKFLOW.read_text()
    assert "context: examples/aerial-detection-weights" in text
    assert "aerial-detection-v${{ steps.tags.outputs.weights_tag }}/" + FILE in text
    assert "build-aerial-detection-weights" in _MANIFEST
    assert "build-aerial-detection-weights.yml" in _MANIFEST
