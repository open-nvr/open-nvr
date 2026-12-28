# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one-command demo (demo/stack): what it writes is what the app and the
platform accept. The flight itself needs a running OpenNVR."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from opennvr_app_sdk.workflows.validate import validate

from dispatch.geo import distance_m
from drone_dispatch import load_config

DEMO = Path(__file__).resolve().parents[1] / "demo" / "stack" / "demo.py"
spec = importlib.util.spec_from_file_location("stack_demo", DEMO)
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


@pytest.fixture()
def written(tmp_path, monkeypatch):
    monkeypatch.setattr(demo, "OUT", tmp_path)

    def write(autopilot="ardupilot", follow=False):
        demo.write_configs(3, 4, autopilot, 45.0, follow, *demo.ground(demo.HOME))
        return tmp_path / "config"
    return write


@pytest.mark.parametrize("autopilot", ["ardupilot", "px4"])
@pytest.mark.parametrize("follow", [False, True])
def test_the_dispatch_config_is_one_the_app_takes(written, autopilot, follow):
    cfg = load_config(str(written(autopilot, follow) / "dispatch.yml"))
    assert set(cfg.grounds) == {"cam3"} and cfg.follow == ({"cam3"} if follow else set())
    # The whole yard is inside the 300 m geofence the demo's owner sets.
    _, spots = demo.ground(demo.HOME)
    assert max(distance_m(demo.HOME, (s["lat"], s["lon"])) for s in spots) < 200


def test_someone_on_the_road_is_placed_in_the_yard(written):
    cfg = load_config(str(written() / "dispatch.yml"))
    point = cfg.points[0]
    at = cfg.grounds["cam3"].locate(0.6, 0.45)
    assert at is not None and distance_m(point.at, at) < 30


def test_the_site_key_is_never_written(written):
    folder = written()
    for f in folder.iterdir():
        for key, value in json.loads(f.read_text()).items():
            if "token" in key:
                assert value == "@KEY@"


def test_the_workflow_asks_a_person_before_the_drone_moves():
    report = validate(demo.workflow_yaml())
    assert report.ok, report.errors
    assert report.moves_things is True
    assert set(report.needs["apps"]) == {"drone-dispatch", "intrusion-detection"}
