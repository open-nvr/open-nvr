# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one-command dive (demo/dive.py): the apps take what it writes, and its
pilot steers the right way. The dive itself needs a running OpenNVR."""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

from seabed_survey import load_config

DEMO = Path(__file__).resolve().parents[1] / "demo"


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"rov_demo_{name}", DEMO / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def pilot(monkeypatch):
    # pymavlink is in the pilot's container, not here.
    fake = types.ModuleType("pymavlink")
    fake.mavutil = types.SimpleNamespace(mavlink=types.SimpleNamespace())
    monkeypatch.setitem(sys.modules, "pymavlink", fake)
    return load("pilot")


def test_the_apps_take_the_configs_and_the_site_key_is_not_in_them(tmp_path, monkeypatch):
    dive = load("dive")
    monkeypatch.setattr(dive, "OUT", tmp_path)
    dive.write_configs(7)
    cfg = load_config(str(tmp_path / "config" / "survey.yml"))
    assert cfg.contract_port == 9217
    bridge = json.loads((tmp_path / "config" / "bridge.yml").read_text())
    assert bridge["vehicles"][0]["camera"] == 7 and bridge["nats_token"] == "@KEY@"


def test_what_was_found_is_said_in_words():
    spoken = load("dive").spoken
    assert spoken("tire_rubber") == "tire (rubber)"
    assert spoken("container_middle_size_metal") == "container middle size (metal)"
    assert spoken("animal_fish") == "fish" and spoken("plant") == "plant"


def test_the_pilot_steers_the_short_way_and_to_its_depth(pilot):
    still = (0.0, 0.0, 0.0)
    assert pilot.turn(350, 10) == 20 and pilot.turn(10, 350) == -20
    throttle, yaw, ahead, side = pilot.sticks(2.0, 6.0, 90, 90, still, pilot.SPEED)
    assert throttle < 1500 and yaw == side == 1500 and ahead > 1500      # down, and on its way
    throttle, yaw, ahead, _ = pilot.sticks(6.0, 6.0, 90, 270, still, pilot.SPEED)
    assert throttle == ahead == 1500 and yaw != 1500                     # turns before it goes
    assert pilot.sticks(6.0, 0.0, 90, 90, still)[0] > 1500


def test_the_pilot_brakes(pilot):
    """The simulator's water hardly slows it down: a stick is not a speed."""
    throttle, _, ahead, side = pilot.sticks(6.0, 6.0, 90, 90, (2.0, 0.5, 0.5), pilot.SPEED)
    assert ahead < 1500 and side < 1500 and throttle > 1500


def test_the_survey_is_lines_there_and_back(pilot):
    lines = [(heading, seconds) for what, heading, seconds, _ in pilot.LINES if what.startswith("line")]
    assert [h for h, _ in lines] == [90, 270, 90, 270] and len({s for _, s in lines}) == 1
