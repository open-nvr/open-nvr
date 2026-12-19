# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shipped workflow is one the platform accepts, and the platform
refuses one that sends the drone without a person."""
from __future__ import annotations

from pathlib import Path

from opennvr_app_sdk.workflows.validate import validate

EXAMPLE = (Path(__file__).resolve().parents[1] / "demo" / "workflow.example.yml").read_text()


def test_the_example_workflow_is_valid_and_is_known_to_move_things():
    report = validate(EXAMPLE)
    assert report.ok, report.errors
    assert report.moves_things is True          # so only an admin can turn it On
    assert "drone-dispatch" in report.needs["apps"]


def test_dispatch_straight_under_an_ai_outcome_is_refused():
    head = EXAMPLE.split("then:")[0]
    unsafe = head + """then:
  - ai:
      mode: look
      input: picture
      prompt: Is a person in the water?
      decision: [person, nobody]
      person: [ app: { id: drone-dispatch, action: dispatch, args: { camera: "{camera_id}" } } ]
      nobody: []
      unsure: []
"""
    report = validate(unsafe)
    assert not report.ok
    assert any("moves things" in p.message for p in report.errors)


def test_dispatch_on_nobody_answering_is_refused():
    unsafe = EXAMPLE.replace(
        '      - notify: { who: role:guard, message: "Nobody answered: the drone stayed home.", '
        'severity: medium }',
        '      - app: { id: drone-dispatch, action: dispatch, args: { camera: "{camera_id}" } }')
    assert unsafe != EXAMPLE
    assert not validate(unsafe).ok
