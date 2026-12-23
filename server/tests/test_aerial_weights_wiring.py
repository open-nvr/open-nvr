# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The aerial model's weights image, kept in step with the detector.

The detect pipeline's ``aerial`` profile runs ``aerial-26n-1280.onnx``, and
``aerial-yolox`` runs ``aerial-yolox-s-1280.onnx``, only when the copy in the
weights volume passes the SHA-256 in ``profiles.py``. The image that puts
them there pins its own copy of each value, its compose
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
YOLOX_FILE = "aerial-yolox-s-1280.onnx"
# file -> (the Dockerfile's build arguments, the catalogue entry that names it)
FILES = {
    FILE: ("AERIAL_ONNX", "aerial-26n"),
    YOLOX_FILE: ("AERIAL_YOLOX_ONNX", "aerial-yolox-s"),
}


def _service_block(name: str) -> str:
    anchor = f"\n  {name}:\n"
    assert anchor in _COMPOSE, f"no {name} service in docker-compose.yml"
    rest = _COMPOSE[_COMPOSE.index(anchor) + len(anchor):]
    end = rest.find("\n\n  ")
    return rest if end == -1 else rest[:end]


def _detector_checksum(file: str) -> str:
    found = re.findall(rf'\("{re.escape(file)}",\s*"([0-9a-f]{{64}})"\)', _PROFILES)
    assert len(found) == 1, f"expected one checksum for {file} in profiles.py, found {found}"
    return found[0]


def test_the_image_pins_the_checksum_the_detector_accepts():
    for file, (arg, _entry) in FILES.items():
        pinned = re.search(rf"ARG {arg}_SHA256=([0-9a-f]{{64}})", _DOCKERFILE)
        assert pinned, f"the Dockerfile must pin the SHA-256 of {file}"
        assert pinned.group(1) == _detector_checksum(file), (
            f"the image would install a {file} the detector refuses — a "
            "re-trained model needs its new checksum in both places")
        assert f'fetch {file} "${{{arg}_URL}}" "${{{arg}_SHA256}}"' in _DOCKERFILE, (
            f"{file} must be downloaded from its own address and checked against its own checksum")


def test_the_image_downloads_the_file_the_profile_names():
    for file, (arg, entry) in FILES.items():
        url = re.search(rf"ARG {arg}_URL=(\S+)", _DOCKERFILE)
        assert url and url.group(1).endswith("/" + file)
        assert f'file="{file}"' in _PROFILES, f"the {entry} entry must name this file"


def test_the_image_carries_the_credits_of_both_models():
    # UAV-OBB is CC BY 4.0 and YOLOX is Apache-2.0: both ask that the notice travels with the file.
    # The YOLOX-s weights themselves are ours, and the notice says on what terms.
    notice = _DOCKERFILE[_DOCKERFILE.index("RUN printf"):_DOCKERFILE.index("> /NOTICE")]
    for file in FILES:
        assert file in notice
    assert "CC BY 4.0" in notice and "Megvii" in notice and "Apache-2.0" in notice
    assert "AGPL-3.0-or-later, Copyright (c) 2026 OpenNVR" in notice


def test_the_init_writes_into_the_volume_the_detector_reads():
    init = _service_block("aerial-weights-init")
    assert "opennvr_yolov8_weights:/weights" in init
    for file in FILES:
        assert f"/weights/{file}" in init, f"the init must say where it writes {file}"
    loop = re.search(r"for FILE in ([^;]+); do", init)
    assert loop and loop.group(1).split() == list(FILES), "the init must copy every file the image carries"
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
    # The image is named after the newest release it carries.
    releases = re.findall(r"^ARG \w+_URL=\S+/aerial-detection-v(\d+\.\d+\.\d+)/", _DOCKERFILE, re.M)
    assert len(releases) == len(FILES)
    newest = max(releases, key=lambda v: tuple(int(n) for n in v.split(".")))
    workflow = _WORKFLOW.read_text()
    default = re.search(r'default: "(\d+\.\d+\.\d+)"', workflow)
    fallback = re.search(r"inputs\.weights_tag \|\| '(\d+\.\d+\.\d+)'", workflow)
    label = re.search(r'aerial-detection\.version="(\d+\.\d+\.\d+)"', _DOCKERFILE)
    assert image and default and fallback and label
    assert image.group(1) == newest == default.group(1) == fallback.group(1) == label.group(1)
    assert f"aerial-detection-weights:v{newest}" in (REPO_ROOT / ".env.example").read_text()


def test_the_image_is_built_and_counted_in_the_release():
    assert _WORKFLOW.is_file()
    text = _WORKFLOW.read_text()
    assert "context: examples/aerial-detection-weights" in text
    # The tag input moves the newest file; the older one stays pinned in the Dockerfile.
    assert "AERIAL_YOLOX_ONNX_URL=" in text
    assert "aerial-detection-v${{ steps.tags.outputs.weights_tag }}/" + YOLOX_FILE in text
    assert "for FILE in " + " ".join(FILES) + "; do" in text, "the published image is checked for every file"
    assert "build-aerial-detection-weights" in _MANIFEST
    assert "build-aerial-detection-weights.yml" in _MANIFEST
