# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0
"""Tier-0 is subscribed for the cameras selected for the app, not for all.

Before, a Detector subscribed to every camera's frames and dropped the
ones not selected for it after decoding them. Now the bus does not
deliver them. What is pinned here:

* which subjects are asked for, in every state ``camera_picked`` knows;
* that the app handles exactly what it handled before (old and new side
  by side over the same traffic);
* that a change of selection is followed while the app runs, with no
  frame delivered twice and none lost on a camera that stays selected.

The loop is the SDK's real one, over an in-process broker that matches
subjects as NATS does and honours an unsubscribe.
"""
from __future__ import annotations

import asyncio
import json
import random
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from opennvr_app_sdk import AlertDispatcher, AppManifest, Detector, load_app_config
from opennvr_app_sdk import contract as contract_mod
from opennvr_app_sdk import nats_loop
from opennvr_app_sdk.tier0 import tier0_camera_subjects

WILDCARD = ["opennvr.inference.tier0.*.completed", "opennvr.inference.tier0.*.*.>"]
PLATE = "opennvr.events.plate.recognized.v1.>"


def cam(n: int) -> list[str]:
    return [f"opennvr.inference.tier0.cam{n}.completed", f"opennvr.inference.tier0.cam{n}.*.>"]


# ── helpers ────────────────────────────────────────────────────────

def _match(pattern: str, subject: str) -> bool:
    p, s = pattern.split("."), subject.split(".")
    for i, tok in enumerate(p):
        if tok == ">":
            return len(s) > i
        if i >= len(s) or (tok != "*" and tok != s[i]):
            return False
    return len(p) == len(s)


class _Sub:
    def __init__(self, broker, subject, cb) -> None:
        self.broker, self.subject, self.cb = broker, subject, cb

    async def unsubscribe(self) -> None:
        await asyncio.sleep(0)          # a network call: other tasks run meanwhile
        self.broker.unsubscribed.append(self.subject)
        if self in self.broker.active:
            self.broker.active.remove(self)


class _Broker:
    """Subject matching and unsubscribe as NATS does them. Counts how many
    subscriptions each published message was delivered to."""

    def __init__(self) -> None:
        self.active: list[_Sub] = []
        self.subscribed: list[str] = []      # every subscribe, in order
        self.unsubscribed: list[str] = []
        self.deliveries: list[int] = []      # per publish: how many subscriptions took it
        self.fail_subscribe: list[Exception] = []
        self.fail_after_registering: list[Exception] = []

    async def connect(self, **kwargs):
        return self

    async def subscribe(self, subject, cb=None, **kwargs):
        if self.fail_subscribe:
            raise self.fail_subscribe.pop(0)
        sub = _Sub(self, subject, cb)
        self.active.append(sub)
        self.subscribed.append(subject)
        await asyncio.sleep(0)          # a network call: other tasks run meanwhile
        if self.fail_after_registering:
            # As nats-py can: the subscription is on its books, then the
            # send raises. The caller gets no handle to it.
            raise self.fail_after_registering.pop(0)
        return sub

    async def drain(self):
        return None

    async def close(self):
        return None

    async def publish(self, subject: str, payload) -> int:
        data = json.dumps(payload).encode()
        took = 0
        for sub in list(self.active):
            if _match(sub.subject, subject):
                took += 1
                await sub.cb(SimpleNamespace(subject=subject, data=data))
        self.deliveries.append(took)
        return took

    @property
    def subjects(self) -> list[str]:
        return [s.subject for s in self.active]


@pytest.fixture()
def broker(monkeypatch):
    b = _Broker()
    monkeypatch.setitem(sys.modules, "nats", SimpleNamespace(connect=b.connect))
    monkeypatch.setattr(nats_loop, "SUBSCRIPTION_CHECK_S", 0.02)
    return b


class _Quiet:
    name = "quiet"

    def send(self, alert) -> bool:
        return True


MANIFEST = AppManifest(id="yard", name="Yard", version="1.0.0", category="security",
                       summary="People in the yard.", requires_tasks=[],
                       subscribes="opennvr.inference.tier0.>")


class Yard(Detector):
    manifest = MANIFEST

    def setup(self) -> None:
        self.seen: list[tuple] = []

    def on_detections(self, camera_id, detections, event):
        self.seen.append((camera_id, event.get("n")))
        return None


def _cfg(**over) -> SimpleNamespace:
    base = {"contract_port": 0, "contract_bind_host": "127.0.0.1", "consume_tier0": True,
            "nats_url": "nats://broker:4222", "nats_token": None,
            "subject_pattern": "opennvr.inference.tier0.>"}
    base.update(over)
    return SimpleNamespace(**base)


def _make(cls=Yard, **cfg):
    return cls(_cfg(**cfg), AlertDispatcher([_Quiet()]))


def _connected(det, picked=None, enabled=None):
    """As after the config poll has started: a thread is there, and core
    has (or has not yet) said which cameras are selected."""
    thread = threading.Thread(target=lambda: None)
    thread.start()
    thread.join()
    det._config_poll_thread = thread
    det.picked_cameras = None if picked is None else frozenset(picked)
    det.app_enabled = enabled
    return det


def frame(camera: str, n: int = 0) -> dict:
    return {"schema": "opennvr.tier0.v1", "adapter": "tier0", "camera_id": camera, "n": n,
            "frame": {"w": 100, "h": 100},
            "tracks": [{"id": 1, "label": "person", "score": 0.9, "box": [10, 10, 50, 90]}]}


def gate(camera: str) -> dict:
    return {"schema": "opennvr.tier0.gate.v1", "adapter": "tier0", "camera_id": camera,
            "decisions": [{"id": 1, "label": "person", "escalate": False}]}


def completed(n: int) -> str:
    return f"opennvr.inference.tier0.cam{n}.completed"


async def _until(predicate, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        await asyncio.sleep(0.002)
    return predicate()


def _run(det, broker, body):
    """det's real loop around ``body()`` (a coroutine), then stop."""
    async def scenario():
        task = asyncio.create_task(det._run_nats_loop(once=False))
        assert await _until(lambda: det.bus_status()["connected"]), "the loop never joined"
        try:
            await body()
        finally:
            det.stop()
            await asyncio.wait_for(task, 3.0)

    asyncio.run(scenario())


# ── which subjects ─────────────────────────────────────────────────

def test_a_standalone_run_subscribes_to_every_camera_as_before():
    """No config poll: there is no core to say which cameras."""
    assert _make()._nats_subjects() == WILDCARD


def test_selected_cameras_are_subscribed_one_by_one_in_order():
    det = _connected(_make(), picked={5, 3})
    assert det._nats_subjects() == cam(3) + cam(5)


def test_the_subjects_of_one_camera():
    assert tier0_camera_subjects(3) == ["opennvr.inference.tier0.cam3.completed",
                                        "opennvr.inference.tier0.cam3.*.>"]


@pytest.mark.parametrize("picked, enabled", [(None, None), (set(), None), ({3}, False), (None, False)])
def test_nothing_is_subscribed_when_no_camera_would_be_let_through(picked, enabled):
    """Not told yet, nothing selected, or switched off: ``camera_picked``
    says no to every camera, so none is asked for."""
    det = _connected(_make(), picked=picked, enabled=enabled)
    assert det._nats_subjects() == []
    assert not det.camera_picked("cam3")


def test_event_subscriptions_are_left_on_every_camera():
    """Domain events are few, and other apps publish them: their camera
    token is theirs to spell. Only Tier-0 is narrowed."""
    class _D(Yard):
        event_subscriptions = ["plate.recognized.v1"]

    assert _connected(_make(_D), picked={3})._nats_subjects() == cam(3) + [PLATE]
    assert _connected(_make(_D), picked=set())._nats_subjects() == [PLATE]


def test_an_app_with_no_camera_selection_keeps_every_camera():
    class _D(Yard):
        manifest = AppManifest(id="relay", name="Relay", version="1.0.0", category="security",
                               summary="s", requires_tasks=[], camera_picker=False,
                               subscribes="opennvr.inference.tier0.>")

    det = _connected(_make(_D), picked=set())
    assert det._nats_subjects() == WILDCARD and det.camera_picked("cam9")


def test_an_app_that_answers_camera_picked_itself_keeps_every_camera():
    """The SDK cannot know which cameras it will say yes to."""
    class _D(Yard):
        def camera_picked(self, camera) -> bool:
            return str(camera) == "cam7"

    assert _connected(_make(_D), picked={3})._nats_subjects() == WILDCARD
    det = _connected(_make(), picked={3})
    det.camera_picked = lambda camera: True          # on the instance, as a test double does
    assert det._nats_subjects() == WILDCARD


def test_a_wrapped_camera_picked_on_the_base_class_keeps_every_camera(monkeypatch):
    original = contract_mod.ContractMixin.camera_picked
    monkeypatch.setattr(contract_mod.ContractMixin, "camera_picked",
                        lambda self, camera: original(self, camera))
    assert _connected(_make(), picked={3})._nats_subjects() == WILDCARD


def test_the_config_switch_keeps_every_camera(tmp_path):
    assert _connected(_make(per_camera_subscriptions=False), picked={3})._nats_subjects() == WILDCARD
    path = tmp_path / "config.yml"
    path.write_text("nats_url: nats://bus:4222\nsubject_pattern: opennvr.inference.tier0.>\n"
                    "consume_tier0: true\nper_camera_subscriptions: false\n")
    cfg = load_app_config(path)                      # the loader an app really uses
    assert cfg.per_camera_subscriptions is False
    assert _connected(Yard(cfg, AlertDispatcher([_Quiet()])), picked={3})._nats_subjects() == WILDCARD
    path.write_text("nats_url: nats://bus:4222\nsubject_pattern: opennvr.inference.tier0.>\n"
                    "consume_tier0: true\n")
    cfg = load_app_config(path)
    assert cfg.per_camera_subscriptions is True      # the default
    assert _connected(Yard(cfg, AlertDispatcher([_Quiet()])), picked={3})._nats_subjects() == cam(3)


def test_an_app_that_reads_events_itself_keeps_the_whole_tier0_tree():
    class _D(Yard):
        def handle_event(self, event):
            return []

    assert _connected(_make(_D), picked={3})._nats_subjects() == ["opennvr.inference.tier0.>"]


@pytest.mark.parametrize("pattern", ["opennvr.inference.>", "opennvr.inference.yolov8.>",
                                     "opennvr.inference.tier0.*.completed"])
def test_any_other_subject_is_left_as_configured(pattern):
    assert _connected(_make(subject_pattern=pattern), picked={3})._nats_subjects() == [pattern]


# ── what is delivered ──────────────────────────────────────────────

def test_only_the_selected_cameras_frames_are_delivered(broker):
    det = _connected(_make(), picked={3})

    async def body():
        for n in range(4):
            for c in (3, 4, 5, 6):
                await broker.publish(completed(c), frame(f"cam{c}", n))
                await broker.publish(f"opennvr.inference.tier0.cam{c}.gate", gate(f"cam{c}"))
        assert await _until(lambda: len(det.seen) == 4)
        await asyncio.sleep(0.02)

    _run(det, broker, body)
    assert det.seen == [("cam3", n) for n in range(4)]
    assert det.bus_status()["messages"] == 4          # of 32 published
    assert det.bus_status()["subjects"] == cam(3)
    assert sum(broker.deliveries) == 4


def test_a_longer_subject_of_a_selected_camera_still_arrives(broker):
    """What ``tier0.*.*.>`` was kept for, kept per camera."""
    det = _connected(_make(), picked={3})

    async def body():
        await broker.publish("opennvr.inference.tier0.cam3.zone.completed", frame("cam3", 1))
        await broker.publish("opennvr.inference.tier0.cam4.zone.completed", frame("cam4", 2))
        assert await _until(lambda: len(det.seen) == 1)

    _run(det, broker, body)
    assert det.seen == [("cam3", 1)]


def test_a_camera_selected_while_running_is_followed_without_a_restart(broker):
    det = _connected(_make(), picked={3})

    async def body():
        await broker.publish(completed(4), frame("cam4", 0))
        det.picked_cameras = frozenset({3, 4})        # what the config poll does
        assert await _until(lambda: broker.subjects == cam(3) + cam(4))
        await broker.publish(completed(4), frame("cam4", 1))
        await broker.publish(completed(3), frame("cam3", 2))
        assert await _until(lambda: len(det.seen) == 2)

    _run(det, broker, body)
    assert det.seen == [("cam4", 1), ("cam3", 2)]
    assert det.bus_status()["subjects"] == cam(3) + cam(4)
    # Camera 3 stayed selected: its subscription was never touched.
    assert broker.subscribed.count(completed(3)) == 1
    assert completed(3) not in broker.unsubscribed[:-4]     # only the final clean-up


def test_a_camera_taken_away_while_running_is_released(broker):
    det = _connected(_make(), picked={3, 4})

    async def body():
        det.picked_cameras = frozenset({4})
        assert await _until(lambda: broker.subjects == cam(4))
        assert broker.unsubscribed == cam(3)
        await broker.publish(completed(3), frame("cam3", 0))
        await broker.publish(completed(4), frame("cam4", 1))
        assert await _until(lambda: len(det.seen) == 1)

    _run(det, broker, body)
    assert det.seen == [("cam4", 1)]
    assert broker.deliveries == [0, 1]


def test_switched_off_and_on_again_in_the_catalog(broker):
    det = _connected(_make(), picked={3})

    async def body():
        det.app_enabled = False
        assert await _until(lambda: broker.subjects == [])
        assert await broker.publish(completed(3), frame("cam3", 0)) == 0
        det.app_enabled = True
        assert await _until(lambda: broker.subjects == cam(3))
        await broker.publish(completed(3), frame("cam3", 1))
        assert await _until(lambda: len(det.seen) == 1)

    _run(det, broker, body)
    assert det.seen == [("cam3", 1)]


def test_nothing_selected_then_one_selected(broker):
    """The first answer from core arrives a poll interval after start."""
    det = _connected(_make(), picked=None)

    async def body():
        assert broker.subjects == [] and det.bus_status()["subjects"] == []
        assert await broker.publish(completed(3), frame("cam3", 0)) == 0
        det.picked_cameras = frozenset({3})
        assert await _until(lambda: broker.subjects == cam(3))
        await broker.publish(completed(3), frame("cam3", 1))
        assert await _until(lambda: len(det.seen) == 1)

    _run(det, broker, body)
    assert det.seen == [("cam3", 1)]


def test_every_camera_to_selected_cameras_delivers_no_frame_twice(broker):
    """The poll starting under a running loop: the wildcard subscription
    covers the per-camera ones. Both at once would hand the app every
    frame twice, and a counting app would count double."""
    det = _make()                                     # no poll yet: every camera

    async def body():
        assert broker.subjects == WILDCARD
        sent = 0

        async def traffic():
            # Frames without a pause, until the change is through and a
            # little longer: the change happens under traffic.
            nonlocal sent
            end = time.monotonic() + 3.0
            after = 0
            while time.monotonic() < end and after < 50:
                await broker.publish(completed(3), frame("cam3", sent))
                sent += 1
                after += broker.subjects == cam(3)
                await asyncio.sleep(0)

        pump = asyncio.create_task(traffic())
        await asyncio.sleep(0.01)
        _connected(det, picked={3})
        await pump
        assert broker.subjects == cam(3)
        # A number the traffic cannot have used, however many frames a
        # fast machine got through.
        await broker.publish(completed(3), frame("cam3", -1))
        assert await _until(lambda: det.seen and det.seen[-1] == ("cam3", -1))

    _run(det, broker, body)
    assert max(broker.deliveries) == 1, "a frame was delivered to two subscriptions"
    numbers = [n for _, n in det.seen]
    assert len(numbers) == len(set(numbers))


def test_a_subscribe_that_fails_is_tried_again_and_the_loop_lives(broker, caplog):
    det = _connected(_make(), picked={3})

    async def body():
        broker.fail_subscribe.append(RuntimeError("connection is reconnecting"))
        det.picked_cameras = frozenset({3, 4})
        assert await _until(lambda: broker.subjects == cam(3) + cam(4))
        await broker.publish(completed(4), frame("cam4", 1))
        assert await _until(lambda: len(det.seen) == 1)

    with caplog.at_level("WARNING", logger="opennvr_app_sdk.nats_loop"):
        _run(det, broker, body)
    assert det.seen == [("cam4", 1)]
    assert any("could not update the subscriptions" in r.message for r in caplog.records)


def test_a_subscription_left_behind_by_a_failed_subscribe_delivers_nothing(broker):
    """The client registers the subscription, then the call raises. The
    retry makes a second one for the same camera. Both receive every
    frame; the app must handle each once."""
    det = _connected(_make(), picked={3})

    async def body():
        broker.fail_after_registering.append(RuntimeError("write failed"))
        det.picked_cameras = frozenset({3, 4})
        assert await _until(lambda: det.bus_status()["subjects"] == cam(3) + cam(4))
        assert broker.subjects.count(completed(4)) == 2          # the stray and the real one
        for n in range(5):
            assert await broker.publish(completed(4), frame("cam4", n)) == 2
            await broker.publish(completed(3), frame("cam3", 100 + n))
        assert await _until(lambda: len(det.seen) >= 10)
        await asyncio.sleep(0.05)

    _run(det, broker, body)
    assert [n for c, n in det.seen if c == "cam4"] == [0, 1, 2, 3, 4]
    assert [n for c, n in det.seen if c == "cam3"] == [100, 101, 102, 103, 104]
    assert det.bus_status()["messages"] == 10


def test_a_frame_arriving_before_subscribe_returns_is_not_lost(broker, monkeypatch):
    """The server can send on a subscription before the client's call has
    returned to the loop."""
    det = _connected(_make(), picked={3})
    real = broker.subscribe

    async def eager(subject, cb=None, **kwargs):
        sub = await real(subject, cb=cb, **kwargs)
        if subject == completed(4):
            await cb(SimpleNamespace(subject=subject, data=json.dumps(frame("cam4", 7)).encode()))
        return sub

    async def body():
        monkeypatch.setattr(broker, "subscribe", eager)
        det.picked_cameras = frozenset({3, 4})
        assert await _until(lambda: det.seen == [("cam4", 7)])

    _run(det, broker, body)


def test_a_released_camera_s_late_message_is_not_handled(broker):
    """A callback the client still runs after the unsubscribe."""
    det = _connected(_make(), picked={3, 4})

    async def body():
        late = next(s for s in broker.active if s.subject == completed(3))
        det.picked_cameras = frozenset({3, 4, 5})      # 3 stays: its ticket must stay good
        assert await _until(lambda: completed(5) in broker.subjects)
        await late.cb(SimpleNamespace(subject=completed(3), data=json.dumps(frame("cam3", 1)).encode()))
        assert await _until(lambda: det.seen == [("cam3", 1)])
        det.picked_cameras = frozenset({4, 5})
        assert await _until(lambda: completed(3) not in broker.subjects)
        det.picked_cameras = frozenset({3, 4, 5})      # selected again: a new subscription
        assert await _until(lambda: completed(3) in broker.subjects)
        await late.cb(SimpleNamespace(subject=completed(3), data=json.dumps(frame("cam3", 2)).encode()))
        await asyncio.sleep(0.05)

    _run(det, broker, body)
    assert det.seen == [("cam3", 1)]                   # the old subscription's ticket is void


class _ClientLikeBroker(_Broker):
    """Delivery as nats-py does it: every subscription has its own waiting
    line, and the client empties one line before it turns to the next."""

    def __init__(self) -> None:
        super().__init__()
        self.waiting: dict[int, list] = {}

    async def publish(self, subject: str, payload) -> int:
        data = json.dumps(payload).encode()
        took = 0
        for sub in list(self.active):
            if _match(sub.subject, subject):
                took += 1
                self.waiting.setdefault(id(sub), []).append((sub, SimpleNamespace(subject=subject, data=data)))
        self.deliveries.append(took)
        return took

    async def hand_over(self) -> None:
        for line in list(self.waiting.values()):
            for sub, msg in line:
                await sub.cb(msg)
        self.waiting.clear()


@pytest.mark.parametrize("per_camera", [True, False])
def test_each_camera_s_frames_stay_in_order_when_the_app_is_behind(per_camera, monkeypatch):
    """What is promised: one camera's frames in the order they were sent.
    What is not, with one subscription per camera: the order BETWEEN two
    cameras while several frames are waiting. An app that needs that
    compares ``wall_ts``, or sets ``per_camera_subscriptions: false``
    (one subscription, one waiting line, arrival order, the second case
    here)."""
    b = _ClientLikeBroker()
    monkeypatch.setitem(sys.modules, "nats", SimpleNamespace(connect=b.connect))
    monkeypatch.setattr(nats_loop, "SUBSCRIPTION_CHECK_S", 0.02)
    det = _connected(_make(per_camera_subscriptions=per_camera), picked={3, 4})
    sent = [(f"cam{3 + n % 2}", n) for n in range(40)]

    async def body():
        for camera, n in sent:                         # a backlog: all waiting before any is handed over
            await b.publish(f"opennvr.inference.tier0.{camera}.completed", frame(camera, n))
        await b.hand_over()
        assert await _until(lambda: len(det.seen) == 40)

    _run(det, b, body)
    assert sorted(det.seen, key=lambda x: x[1]) == sent            # all of them, each once
    for camera in ("cam3", "cam4"):
        assert [n for c, n in det.seen if c == camera] == [n for c, n in sent if c == camera]
    if per_camera:
        assert det.seen != sent, "arrival order between cameras now holds: the docs can promise it"
    else:
        assert det.seen == sent


def test_an_unchanged_selection_touches_no_subscription(broker):
    det = _connected(_make(), picked={3, 4})

    async def body():
        await asyncio.sleep(0.2)                      # ten checks

    _run(det, broker, body)
    assert broker.subscribed == cam(3) + cam(4)
    assert broker.unsubscribed == cam(3) + cam(4)     # the clean-up at the end, once


def test_a_handler_replaced_while_running_gets_the_whole_tree(broker):
    """An app that starts reading events itself may want the gate records."""
    det = _connected(_make(), picked={3})

    async def body():
        det.handle_event = lambda event: []
        assert await _until(lambda: broker.subjects == ["opennvr.inference.tier0.>"])

    _run(det, broker, body)


def test_stop_is_prompt_on_a_quiet_bus_and_once_still_ends(broker, monkeypatch):
    monkeypatch.setattr(nats_loop, "SUBSCRIPTION_CHECK_S", 1.0)
    det = _connected(_make(), picked={3})

    async def quiet():
        task = asyncio.create_task(det._run_nats_loop(once=False))
        assert await _until(lambda: broker.subjects == cam(3))
        started = time.monotonic()
        det.stop()
        await asyncio.wait_for(task, 2.0)
        return time.monotonic() - started

    assert asyncio.run(quiet()) < 0.3

    det2 = _connected(_make(), picked={3})

    async def once():
        task = asyncio.create_task(det2._run_nats_loop(once=True))
        assert await _until(lambda: completed(3) in broker.subjects)
        await broker.publish(completed(3), frame("cam3", 1))
        await asyncio.wait_for(task, 2.0)

    asyncio.run(once())
    assert det2.seen == [("cam3", 1)]


# ── the same app as before ─────────────────────────────────────────

@pytest.mark.parametrize("seed", range(8))
def test_the_app_handles_exactly_what_it_handled_before(seed, monkeypatch):
    """Old and new over the same traffic and the same changes of
    selection: what reaches ``on_detections`` is the same, in the same
    order. Only the number of deliveries differs."""
    rng = random.Random(seed)
    steps = []
    for n in range(300):
        roll = rng.random()
        if roll < 0.04:
            steps.append(("pick", frozenset(rng.sample(range(1, 9), rng.randint(0, 4)))))
        elif roll < 0.06:
            steps.append(("enabled", rng.random() < 0.5))
        else:
            c = rng.randint(1, 8)
            kind = rng.random()
            if kind < 0.45:
                steps.append(("pub", completed(c), frame(f"cam{c}", n)))
            elif kind < 0.9:
                steps.append(("pub", f"opennvr.inference.tier0.cam{c}.gate", gate(f"cam{c}")))
            else:
                steps.append(("pub", f"opennvr.inference.tier0.cam{c}.zone.completed", frame(f"cam{c}", n)))

    def play(per_camera: bool):
        b = _Broker()
        monkeypatch.setitem(sys.modules, "nats", SimpleNamespace(connect=b.connect))
        monkeypatch.setattr(nats_loop, "SUBSCRIPTION_CHECK_S", 0.005)
        det = _connected(_make(per_camera_subscriptions=per_camera), picked={1, 2})

        async def body():
            for step in steps:
                if step[0] != "pub":
                    # Everything sent so far is handled under the selection
                    # it was sent under, in both runs.
                    assert await _until(lambda: det.bus_status()["messages"] == sum(b.deliveries))
                if step[0] == "pick":
                    det.picked_cameras = step[1]
                elif step[0] == "enabled":
                    det.app_enabled = step[1]
                if step[0] != "pub":
                    want = sorted(det._nats_subjects())   # let the loop follow, as a poll interval does
                    assert await _until(lambda: sorted(b.subjects) == want)
                    continue
                await b.publish(step[1], step[2])
                await asyncio.sleep(0)
            await asyncio.sleep(0.05)

        _run(det, b, body)
        return det.seen, sum(b.deliveries)

    old_seen, old_deliveries = play(False)
    new_seen, new_deliveries = play(True)
    assert new_seen == old_seen
    assert old_seen, "the scenario exercised nothing"
    assert new_deliveries < old_deliveries


# ── with the real config poll ──────────────────────────────────────

def test_end_to_end_with_the_real_config_poll(broker, monkeypatch):
    """``run()`` as an app runs it: the poll thread fetches the selection
    from core and the bus loop follows it."""
    answers = {"body": {"config": {}, "cameras": [3], "enabled": True}}

    def fake_get(url, **kwargs):
        return httpx.Response(200, json=answers["body"], request=httpx.Request("GET", url))

    monkeypatch.setattr(contract_mod.httpx, "get", fake_get)
    monkeypatch.setattr(contract_mod.httpx, "post",
                        lambda url, **kw: httpx.Response(200, json={}, request=httpx.Request("POST", url)))
    det = _make(opennvr_url="http://core:8000", opennvr_token="k", config_poll_seconds=0.03,
                advertise_host="app", registration_retry_seconds=0)

    async def scenario():
        task = asyncio.create_task(det.run())
        assert await _until(lambda: broker.subjects == cam(3)), broker.subjects
        assert await broker.publish(completed(4), frame("cam4", 0)) == 0
        await broker.publish(completed(3), frame("cam3", 1))
        answers["body"] = {"config": {}, "cameras": [3, 4], "enabled": True}
        assert await _until(lambda: broker.subjects == cam(3) + cam(4))
        await broker.publish(completed(4), frame("cam4", 2))
        answers["body"] = {"config": {}, "cameras": [], "enabled": False}
        assert await _until(lambda: broker.subjects == [])
        assert await broker.publish(completed(3), frame("cam3", 3)) == 0
        assert await _until(lambda: len(det.seen) == 2)
        det.stop()
        await asyncio.wait_for(task, 5.0)

    asyncio.run(scenario())
    assert det.seen == [("cam3", 1), ("cam4", 2)]
    assert max(broker.deliveries) == 1
