# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an app may publish on the domain-event tree.

One ``provides`` entry, of any value, used to grant ``opennvr.events.>``:
an app that counts people could publish ``access.decided``, and the gate
relay closes its contact on that event. Publishing is now held to the
event families the app's capabilities stand for.

The inventory test reads the shipped example apps and holds each to the
table, so an app that starts publishing a new event fails here instead of
being refused on the bus at a customer's site.

Run with:
    cd server && pytest tests/test_nats_event_publish_scope.py -v
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

from services import nats_users  # noqa: E402

EXAMPLES = REPO_ROOT / "examples"


def _publish(manifest: dict) -> list[str]:
    return [s for s in nats_users.app_permissions("some-app", manifest)["publish"]
            if s.startswith("opennvr.events")]


def test_providing_something_no_longer_grants_the_whole_event_tree():
    assert _publish({"provides": ["anything"]}) == []
    assert _publish({"provides": ["notifications"]}) == []
    for manifest in ({"provides": ["anything"]}, {"provides": ["vehicles", "occupancy", "guard_scan"]},
                     {"provides": ["anything"], "overlay": True}):
        assert "opennvr.events.>" not in _publish(manifest)
        assert not any(s.endswith("events.>") or "*" in s for s in _publish(manifest))


def test_a_gate_decision_is_for_apps_that_make_gate_decisions():
    decide = "opennvr.events.access.decided.>"
    assert decide in _publish({"provides": ["vehicles"]})
    assert decide in _publish({"provides": ["attendance"]})
    for capability in ("occupancy", "loitering", "crossings", "guard_scan", "gates", "people",
                       "intrusion", "notifications", "xray_screening", "bar_count", "x"):
        assert decide not in _publish({"provides": [capability]}), capability
    assert decide not in _publish({"overlay": True})


def test_each_capability_publishes_its_own_families_and_no_others():
    assert _publish({"provides": ["occupancy"]}) == [
        "opennvr.events.occupancy.changed.>", "opennvr.events.occupancy.heatmap.>",
        "opennvr.events.occupancy.footfall.>"]
    assert _publish({"provides": ["loitering"]}) == ["opennvr.events.occupancy.footfall.>"]
    assert _publish({"provides": ["guard_scan"], "overlay": True}) == [
        "opennvr.events.screening.completed.>", "opennvr.events.overlay.boxes.>"]
    # Two capabilities that share a family list it once.
    assert _publish({"provides": ["loitering", "crossings"]}) == ["opennvr.events.occupancy.footfall.>"]


@pytest.mark.parametrize("manifest", [
    None, {}, {"provides": None}, {"provides": []}, {"provides": "vehicles x"},
    {"provides": [None, 3, {"a": 1}]}, {"overlay": "yes"}, {"overlay": 1},
])
def test_a_manifest_that_declares_nothing_usable_publishes_no_event(manifest):
    assert _publish(manifest) == []


def test_a_capability_given_as_one_string_counts():
    assert _publish({"provides": "vehicles"}) == ["opennvr.events.access.decided.>"]


def test_the_alert_subject_and_the_inbox_are_untouched():
    perms = nats_users.app_permissions("my app!", {"provides": ["anything"]})
    assert perms["publish"] == ["_INBOX.>", "opennvr.alerts.app.my_app.>"]


# ── the shipped apps still publish what they publish today ─────────────

_SCHEMA = re.compile(r'"([a-z_]+\.[a-z_]+)\.v\d+"')


def _declared(source: str) -> dict:
    provides = re.search(r"provides=\[([^\]]*)\]", source)
    return {
        "provides": re.findall(r'"([^"]+)"', provides.group(1)) if provides else [],
        "overlay": bool(re.search(r"^\s*overlay=True", source, re.M)),
    }


def _published(source: str) -> set[str]:
    """Event families the source publishes through a DomainEventPublisher:
    the first argument of each ``.publish(`` call, a literal or a
    module-level constant, plus ``overlay.boxes`` for ``publish_overlay``."""
    constants = dict(re.findall(r'^([A-Z_]+)\s*=\s*"([a-z_]+\.[a-z_]+)\.v\d+"', source, re.M))
    families: set[str] = set()
    for arg in re.findall(r"[pP]ublisher\.publish\(\s*([A-Z_]+|\"[^\"]+\")", source) + \
            re.findall(r"\.events\.publish\(\s*([A-Z_]+|\"[^\"]+\")", source):
        if arg.startswith('"'):
            found = _SCHEMA.match(arg)
            assert found, f"unreadable schema {arg}"
            families.add(found.group(1))
        else:
            assert arg in constants, f"publish({arg}) names no schema constant"
            families.add(constants[arg])
    if ".events.publish_overlay(" in source or "publisher.publish_overlay(" in source:
        families.add(nats_users.OVERLAY_FAMILY)
    return families


def _publishing_examples() -> list[Path]:
    return sorted(p for p in EXAMPLES.glob("*/*.py")
                  if "tests" not in p.parts and "DomainEventPublisher(" in p.read_text(encoding="utf-8"))


def test_the_inventory_finds_the_apps_it_is_meant_to_hold():
    names = {p.parent.name for p in _publishing_examples()}
    assert {"license-plate-recognition", "occupancy-counting", "guard-scan-compliance",
            "line-crossing", "loitering-detection", "xray-screening", "gold-bar-desk"} <= names


@pytest.mark.parametrize("path", _publishing_examples(), ids=lambda p: p.parent.name)
def test_every_shipped_app_may_publish_what_it_publishes(path):
    source = path.read_text(encoding="utf-8")
    wanted = _published(source)
    assert wanted, f"{path.name} builds a publisher and the inventory found nothing it publishes"
    allowed = set(nats_users.event_families(_declared(source)))
    assert wanted <= allowed, (
        f"{path.parent.name} publishes {sorted(wanted - allowed)} and its manifest "
        f"({_declared(source)}) does not allow it: add the family to PROVIDES_PUBLISHES")


def test_the_gate_controller_cannot_be_told_to_open_by_an_app_that_only_counts():
    """The advisory's case: the relay acts on access.decided from anyone
    who can publish it."""
    counting = (EXAMPLES / "occupancy-counting" / "occupancy_counting.py").read_text(encoding="utf-8")
    assert "opennvr.events.access.decided.>" not in _publish(_declared(counting))
