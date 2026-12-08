# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0

"""Tier-0 consumption helpers — snapshot parsing + the best-frame client."""
from __future__ import annotations

import pytest

from opennvr_app_sdk import (
    BestFrameClient,
    Tier0Snapshot,
    describe_counts,
    is_tier0_subject,
    make_best_frame_fetch,
    snapshot_from_event,
)

_EVENT = {
    "schema": "opennvr.tier0.v1",
    "camera_id": "front",
    "ts": 123.0,
    "seq": 9,
    "tracks": [
        {"id": 1, "label": "person", "best": True},
        {"id": 2, "label": "car", "best": False},
        {"id": 3, "label": "car", "best": True},
    ],
}


def test_snapshot_counts_presence_and_best():
    s = snapshot_from_event(_EVENT)
    assert s.camera_id == "front" and s.ts == 123.0 and s.total == 3
    assert s.counts == {"person": 1, "car": 2}
    assert s.count("car") == 2 and s.present("person") and not s.present("dog")
    assert s.has_best(1) is True and s.has_best(2) is False
    assert [t["id"] for t in s.tracks_with_best()] == [1, 3]


def test_snapshot_is_defensive_on_junk():
    s = snapshot_from_event({})
    assert s.tracks == [] and s.counts == {} and s.total == 0
    assert s.describe() == ""
    assert isinstance(snapshot_from_event(None), Tier0Snapshot)  # type: ignore[arg-type]
    # non-dict track entries are dropped, not crashed on
    s2 = snapshot_from_event({"tracks": ["junk", 3, {"label": "person"}]})
    assert s2.total == 1 and s2.counts == {"person": 1}


def test_describe_counts_skips_empty_label():
    assert describe_counts({"": 2, "car": 1}) == "a car"     # empty label ignored


def test_describe_counts_phrasing():
    assert describe_counts({"person": 1}) == "a person"
    assert describe_counts({"person": 2, "car": 1}) == "a car, 2 people"  # sorted by label
    assert describe_counts({"apple": 1}) == "an apple"      # vowel article
    assert describe_counts({}) == ""


def test_is_tier0_subject():
    assert is_tier0_subject("opennvr.inference.tier0.front.completed")
    assert not is_tier0_subject("opennvr.inference.yolov8.front.completed")


@pytest.mark.asyncio
async def test_best_frame_client_maps_camera_and_status():
    seen = {}

    async def http_get(url):
        seen["url"] = url
        return (200, b"IMG") if "camera=7" in url else (404, b"")

    client = BestFrameClient("http://tier0:9109/", resolve_camera=lambda c: "7",
                             http_get=http_get)
    assert await client.fetch("front", track_id=5) == b"IMG"
    assert seen["url"] == "http://tier0:9109/best_frame?camera=7&track=5"
    # no track id -> camera-latest URL
    await client.fetch("front")
    assert seen["url"] == "http://tier0:9109/best_frame?camera=7"


@pytest.mark.asyncio
async def test_best_frame_client_returns_none_on_miss_and_blank_camera():
    async def http_get(url):
        return (404, b"")

    client = BestFrameClient("http://t:9109", http_get=http_get)
    assert await client.fetch("front") is None
    # a resolver that yields empty -> no fetch, None
    blank = BestFrameClient("http://t:9109", resolve_camera=lambda c: "", http_get=http_get)
    assert await blank.fetch("front") is None


@pytest.mark.asyncio
async def test_make_best_frame_fetch_binds_a_simple_callable():
    async def http_get(url):
        return (200, b"J")

    fetch = make_best_frame_fetch("http://t:9109", http_get=http_get)
    assert await fetch("cam") == b"J"


# ── tier0_to_detections bridge ─────────────────────────────────────

def _tier0_event(**over):
    ev = {
        "schema": "opennvr.tier0.v1",
        "adapter": "tier0",
        "camera_id": "front",
        "frame": {"w": 1920, "h": 1080},
        "tracks": [
            {"id": 7, "label": "person", "score": 0.91,
             "box": [192, 108, 384, 540], "stationary": False, "best": True},
        ],
    }
    ev.update(over)
    return ev


def test_bridge_maps_track_to_contract_detection():
    from opennvr_app_sdk import tier0_to_detections

    dets = tier0_to_detections(_tier0_event())
    assert len(dets) == 1
    d = dets[0]
    assert d["label"] == "person"
    assert d["track_id"] == 7
    assert d["stationary"] is False and d["best"] is True
    bbox = d["bbox"]
    assert abs(bbox["x"] - 0.1) < 1e-6
    assert abs(bbox["y"] - 0.1) < 1e-6
    assert abs(bbox["w"] - 0.1) < 1e-6
    assert abs(bbox["h"] - 0.4) < 1e-6


def test_bridge_without_frame_dims_omits_bbox_keeps_label():
    from opennvr_app_sdk import tier0_to_detections

    dets = tier0_to_detections(_tier0_event(frame={}))
    assert len(dets) == 1
    assert "bbox" not in dets[0]
    assert dets[0]["label"] == "person"


def test_bridge_skips_malformed_tracks():
    from opennvr_app_sdk import tier0_to_detections

    ev = _tier0_event(tracks=[{"no": "label"}, "junk",
                              {"label": "car", "box": [0, 0, 960, 540]}])
    dets = tier0_to_detections(ev)
    assert [d["label"] for d in dets] == ["car"]


@pytest.mark.asyncio
async def test_latest_frame_fetch_asks_for_the_newest_decoded_frame():
    from opennvr_app_sdk import make_latest_frame_fetch
    seen = {}

    async def http_get(url):
        seen["url"] = url
        return (200, b"LIVE") if "camera=7" in url else (404, b"")

    fetch = make_latest_frame_fetch("http://tier0:9109/", resolve_camera=lambda c: "7",
                                    http_get=http_get, max_age_s=2.5)
    assert await fetch("front") == b"LIVE"
    assert seen["url"] == "http://tier0:9109/latest_frame?camera=7&max_age=2.5"
    client = BestFrameClient("http://t:9109", http_get=http_get)
    assert await client.fetch_latest("front") is None      # 404: stale or unknown → the caller's own grab



# ── is_tier0_frame / is_tier0_event ────────────────────────────────

import pytest as _pytest

from opennvr_app_sdk import is_tier0_event, is_tier0_frame


@_pytest.mark.parametrize("payload, expected", [
    ({"schema": "opennvr.tier0.v1", "tracks": [{"label": "person"}]}, True),
    ({"schema": "opennvr.tier0.v1", "tracks": []}, True),          # empty scene
    ({"schema": "opennvr.tier0.v1", "tracks": None}, True),        # empty scene, null
    ({"schema": "opennvr.tier0.v1"}, True),                        # empty scene, absent
    ({"adapter": "tier0", "tracks": [{"label": "car"}]}, True),    # older pipeline, no schema
    ({"adapter": "tier0"}, True),
    ({"schema": "opennvr.tier0.v2", "tracks": []}, True),          # later detection schema
    ({"schema": "opennvr.tier0.gate.v1", "decisions": []}, False),
    ({"schema": "opennvr.tier0.gate.v1", "tracks": []}, False),    # gate is never a frame
    ({"schema": "opennvr.tier0.gate.v2", "decisions": []}, False),
    ({"schema": "opennvr.tier0.audit.v1"}, False),
    ({"schema": "opennvr.tier0.v2", "tracks": None}, False),
    ({"schema": "", "tracks": None}, False),
    (None, False), ("text", False), ([], False),
])
def test_is_tier0_frame(payload, expected):
    assert is_tier0_frame(payload) is expected


@_pytest.mark.parametrize("payload, expected", [
    ({"adapter": "tier0"}, True),
    ({"schema": "opennvr.tier0.v1"}, True),
    ({"schema": "opennvr.tier0.gate.v1"}, True),                   # no adapter field
    ({"schema": "opennvr.tier0.v2"}, True),
    ({"adapter": "yolov8", "schema": "plate.recognized.v1"}, False),
    ({"adapter_name": "tier0"}, False),                            # another field
    ({"schema": 7}, False), ({}, False), (None, False), ("tier0", False),
])
def test_is_tier0_event(payload, expected):
    assert is_tier0_event(payload) is expected


def test_gate_record_read_as_a_snapshot_is_the_trap_the_check_avoids():
    """snapshot_from_event cannot refuse a record (it returns a snapshot),
    so a gate record parses as an empty scene. is_tier0_frame is the guard."""
    gate = {"schema": "opennvr.tier0.gate.v1", "adapter": "tier0",
            "camera_id": "cam-1", "decisions": [{"id": 1, "escalate": True}]}
    assert snapshot_from_event(gate).total == 0
    assert not is_tier0_frame(gate)


def test_schema_names_match_the_detect_pipeline_that_publishes_them():
    """The SDK's copies of the Tier-0 schema names must equal the
    publisher's (detect-pipeline/detect_pipeline/bus.py). Read as text: the
    pipeline is not a dependency of the SDK. Skipped outside the repo."""
    import pathlib
    import re

    from opennvr_app_sdk.tier0 import TIER0_ADAPTER, TIER0_FRAME_SCHEMA, TIER0_GATE_SCHEMA

    bus = pathlib.Path(__file__).resolve().parents[3] / "detect-pipeline/detect_pipeline/bus.py"
    if not bus.is_file():
        _pytest.skip("detect-pipeline is not next to the SDK here")
    src = bus.read_text()

    def const(name):
        return re.search(rf'^{name} = "([^"]+)"', src, re.M).group(1)

    assert const("SCHEMA") == TIER0_FRAME_SCHEMA
    assert const("GATE_SCHEMA") == TIER0_GATE_SCHEMA
    assert const("ADAPTER") == TIER0_ADAPTER
