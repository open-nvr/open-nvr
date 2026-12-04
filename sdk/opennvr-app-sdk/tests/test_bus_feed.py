# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0
"""One app, one bus connection: detections and domain events together,
handlers off the loop, a bus status, and running beside another server.

What a full application (its own web server, database and rules) needed
from the bus and had to write by hand. The loop under test is the SDK's
real ``_run_nats_loop`` / ``run()``, over an in-process broker that
matches subjects as NATS does.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from opennvr_app_sdk import (
    Alert, AlertDispatcher, App, AppManifest, BaseAppConfig, Detector, DomainEvent,
    load_app_config,
)

TIER0_NARROWED = ["opennvr.inference.tier0.*.completed", "opennvr.inference.tier0.*.*.>"]
PLATE = "opennvr.events.plate.recognized.v1.>"
ACCESS = "opennvr.events.access.decided.v1.>"


# ── helpers ────────────────────────────────────────────────────────

class _Recorder:
    name = "recorder"

    def __init__(self) -> None:
        self.alerts: list[Alert] = []

    def send(self, alert: Alert) -> bool:
        self.alerts.append(alert)
        return True


def _cfg(**over) -> SimpleNamespace:
    base = {"contract_port": 0, "contract_bind_host": "127.0.0.1", "consume_tier0": True,
            "nats_url": "nats://broker:4222", "nats_token": None,
            "subject_pattern": "opennvr.inference.tier0.>"}
    base.update(over)
    return SimpleNamespace(**base)


def _match(pattern: str, subject: str) -> bool:
    p, s = pattern.split("."), subject.split(".")
    for i, tok in enumerate(p):
        if tok == ">":
            return len(s) > i
        if i >= len(s) or (tok != "*" and tok != s[i]):
            return False
    return len(p) == len(s)


class _Broker:
    """Subscriptions and delivery by NATS subject matching; the callbacks
    nats-py would call on a disconnect are kept so a test can fire them."""

    def __init__(self, *, fail_connect: Exception | None = None) -> None:
        self.subs: list = []
        self.subscribed: list[str] = []
        self.callbacks: dict = {}
        self.connects = 0
        self.fail_connect = fail_connect

    async def connect(self, **kwargs):
        self.connects += 1
        self.callbacks = {k: v for k, v in kwargs.items() if k.endswith("_cb")}
        if self.fail_connect is not None:
            raise self.fail_connect
        return _Client(self)

    async def publish(self, subject: str, payload) -> None:
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        for pattern, cb in list(self.subs):
            if _match(pattern, subject):
                await cb(SimpleNamespace(subject=subject, data=data))


class _Client:
    def __init__(self, broker: _Broker) -> None:
        self._broker = broker

    async def subscribe(self, subject, cb=None, **kwargs):
        self._broker.subs.append((subject, cb))
        self._broker.subscribed.append(subject)
        return SimpleNamespace(unsubscribe=_noop)

    async def drain(self):
        return None

    async def close(self):
        return None


async def _noop():
    return None


@pytest.fixture()
def broker(monkeypatch):
    b = _Broker()
    monkeypatch.setitem(sys.modules, "nats", SimpleNamespace(connect=b.connect))
    return b


def frame(camera: str, n: int = 1, **over) -> dict:
    ev = {"schema": "opennvr.tier0.v1", "adapter": "tier0", "camera_id": camera,
          "frame": {"w": 100, "h": 100},
          "tracks": [{"id": i, "label": "person", "score": 0.9, "box": [10, 10, 50, 90]}
                     for i in range(n)]}
    ev.update(over)
    return ev


def gate(camera: str) -> dict:
    return {"schema": "opennvr.tier0.gate.v1", "adapter": "tier0", "camera_id": camera,
            "decisions": [{"id": 0, "label": "person", "escalate": False}]}


def envelope(schema: str, camera: str, payload: dict, **over) -> dict:
    env = {"id": f"e-{schema}-{camera}-{len(payload)}", "schema": schema, "camera_id": camera,
           "ts": "2026-12-04T10:00:00Z", "producer": "lpr", "payload": payload}
    env.update(over)
    return env


def plate(camera: str, text: str) -> dict:
    return envelope("plate.recognized.v1", camera, {"plate_text": text, "confidence": 0.93})


MANIFEST = AppManifest(
    id="gate-and-yard", name="Gate and yard", version="1.0.0", category="security",
    summary="Tracks and plate reads in one app.", requires_tasks=[],
    subscribes="opennvr.inference.tier0.>",
    requires_scopes=["events:plate.recognized", "events:access.decided"])


class GateAndYard(Detector):
    """The shape of a full app's bus side: Tier-0 tracks for its watches,
    plate reads for its gate, other apps' decisions so two never answer."""
    manifest = MANIFEST
    event_subscriptions = ["plate.recognized.v1", "access.decided.v1"]

    def setup(self) -> None:
        self.log: list[tuple] = []          # everything, in the order handled
        self.threads: set[str] = set()

    def on_detections(self, camera_id, detections, event):
        self.threads.add(threading.current_thread().name)
        self.log.append(("frame", camera_id, len(detections)))
        if len(detections) >= 5:
            return [Alert(title="crowd", description="d", camera_id=camera_id)]
        return None

    def on_domain_event(self, event: DomainEvent):
        self.threads.add(threading.current_thread().name)
        self.log.append((event.schema, event.camera_id, event.payload.get("plate_text")))
        if event.payload.get("plate_text") == "BLOCKED1":
            return [Alert(title="blocked plate", description="d", camera_id=event.camera_id)]
        return None


def _make(cls=GateAndYard, **cfg):
    rec = _Recorder()
    det = cls(_cfg(**cfg), AlertDispatcher([rec]))
    return det, rec


async def _until(predicate, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        await asyncio.sleep(0.005)
    return predicate()


def _drive(det, broker: _Broker, stream, *, expect: int | None = None, during=None):
    """Run det's real loop, publish ``stream`` ([(subject, payload)]), wait
    for ``expect`` log entries (default: nothing more to wait for), stop."""
    async def scenario():
        task = asyncio.create_task(det._run_nats_loop(once=False))
        assert await _until(lambda: bool(broker.subs)), "the loop never subscribed"
        for subject, payload in stream:
            await broker.publish(subject, payload)
        if expect is not None:
            assert await _until(lambda: len(det.log) >= expect), det.log
        else:
            await asyncio.sleep(0.05)
        if during is not None:
            await during()
        det.stop()
        await asyncio.wait_for(task, 3.0)

    asyncio.run(scenario())


# ── subjects ───────────────────────────────────────────────────────

def test_subjects_are_the_narrowed_tier0_pair_then_the_events():
    det, _ = _make()
    assert det._nats_subjects() == TIER0_NARROWED + [PLATE, ACCESS]


def test_subjects_with_another_inference_pattern_keep_it_and_add_the_events():
    det, _ = _make(subject_pattern="opennvr.inference.>")
    assert det._nats_subjects() == ["opennvr.inference.>", PLATE, ACCESS]


def test_a_full_subject_passes_through_and_repeats_are_dropped():
    class _D(GateAndYard):
        event_subscriptions = ["plate.recognized.v1", "opennvr.events.plate.recognized.v1.cam1",
                               "plate.recognized.v1"]

    det, _ = _make(_D)
    # The cam1 subject is inside the schema's: subscribing to both would
    # deliver every cam1 read twice.
    assert det._nats_subjects() == TIER0_NARROWED + [PLATE]


def test_event_subjects_that_do_not_overlap_are_all_kept():
    class _D(GateAndYard):
        event_subscriptions = ["opennvr.events.plate.recognized.v1.cam1",
                               "opennvr.events.plate.recognized.v1.cam2", "access.decided.v1"]

    det, _ = _make(_D)
    assert det._nats_subjects() == TIER0_NARROWED + [
        "opennvr.events.plate.recognized.v1.cam1", "opennvr.events.plate.recognized.v1.cam2", ACCESS]


@pytest.mark.parametrize("wide, narrow, covers", [
    ("opennvr.events.plate.recognized.v1.>", "opennvr.events.plate.recognized.v1.cam1", True),
    ("opennvr.events.plate.recognized.v1.>", "opennvr.events.plate.recognized.v1.a.b", True),
    ("opennvr.events.plate.recognized.v1.*", "opennvr.events.plate.recognized.v1.cam1", True),
    ("opennvr.events.>", "opennvr.events.plate.recognized.v1.>", True),
    ("opennvr.events.plate.recognized.v1.cam1", "opennvr.events.plate.recognized.v1.>", False),
    ("opennvr.events.plate.recognized.v1.*", "opennvr.events.plate.recognized.v1.>", False),
    ("opennvr.events.plate.recognized.v1.cam1", "opennvr.events.plate.recognized.v1.cam2", False),
    ("opennvr.events.plate.recognized.v1.>", "opennvr.events.access.decided.v1.>", False),
    ("opennvr.events.plate.recognized.v1.>", "opennvr.events.plate.recognized.v1", False),
])
def test_subject_covers(wide, narrow, covers):
    from opennvr_app_sdk.domain_subscriber import subject_covers
    assert subject_covers(wide, narrow) is covers


def test_an_app_with_no_event_subscriptions_is_unchanged():
    class _Plain(Detector):
        manifest = MANIFEST

        def on_detections(self, camera_id, detections, event):
            return None

    det, _ = _make(_Plain)
    assert det._nats_subjects() == TIER0_NARROWED


def test_declaring_events_does_not_cost_the_tier0_narrowing():
    """event_subscriptions and on_domain_event are not handlers the
    narrowing looks at: the app still is not sent gate records."""
    det, _ = _make()
    assert not any(_match(p, "opennvr.inference.tier0.cam1.gate") for p in det._nats_subjects())


# ── a domain event through the raw handler ─────────────────────────

def test_a_domain_event_reaches_on_domain_event_as_a_domain_event():
    det, _ = _make()
    det._handle_raw(json.dumps(plate("cam1", "KA01AB1234")).encode(),
                    subject="opennvr.events.plate.recognized.v1.cam1")
    assert det.log == [("plate.recognized.v1", "cam1", "KA01AB1234")]
    assert det._events_seen == 1


def test_the_event_handed_over_is_typed_and_carries_its_subject():
    seen = []

    class _D(GateAndYard):
        def on_domain_event(self, event):
            seen.append(event)

    det, _ = _make(_D)
    det._handle_raw(json.dumps(plate("cam1", "KA01AB1234")).encode(),
                    subject="opennvr.events.plate.recognized.v1.cam1")
    (event,) = seen
    assert isinstance(event, DomainEvent)
    assert event.subject == "opennvr.events.plate.recognized.v1.cam1"
    assert event.producer == "lpr"
    assert event.typed().plate_text == "KA01AB1234"


def test_alerts_returned_from_a_domain_event_are_fired_and_counted():
    det, rec = _make()
    fired = det._handle_raw(json.dumps(plate("cam1", "BLOCKED1")).encode(),
                            subject="opennvr.events.plate.recognized.v1.cam1")
    assert [a.title for a in fired] == ["blocked plate"]
    assert [a.title for a in rec.alerts] == ["blocked plate"]
    assert det._alerts_fired == 1


def test_an_off_contract_message_on_the_event_tree_is_skipped(caplog):
    det, _ = _make()
    for bad in (b"not json", json.dumps({"schema": "plate.recognized.v1"}).encode(),
                json.dumps(["a", "list"]).encode()):
        assert det._handle_raw(bad, subject="opennvr.events.plate.recognized.v1.cam1") == []
    assert det.log == [] and det._events_seen == 0


def test_an_event_for_a_camera_not_selected_for_the_app_is_ignored():
    det, _ = _make()
    det.camera_picked = lambda camera: camera == "cam1"
    det._handle_raw(json.dumps(plate("cam2", "KA02")).encode(),
                    subject="opennvr.events.plate.recognized.v1.cam2")
    det._handle_raw(json.dumps(plate("cam1", "KA01")).encode(),
                    subject="opennvr.events.plate.recognized.v1.cam1")
    assert det.log == [("plate.recognized.v1", "cam1", "KA01")]
    # Both count as seen, as a detection for an unselected camera does:
    # "seen" says the pipe delivers, not that the app acted.
    assert det._events_seen == 2


def test_a_raising_domain_handler_does_not_stop_the_feed():
    class _D(GateAndYard):
        def on_domain_event(self, event):
            if event.payload["plate_text"] == "BOOM":
                raise RuntimeError("handler bug")
            return super().on_domain_event(event)

    det, _ = _make(_D)
    assert det._handle_raw(json.dumps(plate("cam1", "BOOM")).encode(),
                           subject="opennvr.events.plate.recognized.v1.cam1") == []
    det._handle_raw(json.dumps(plate("cam1", "KA01")).encode(),
                    subject="opennvr.events.plate.recognized.v1.cam1")
    assert det.log == [("plate.recognized.v1", "cam1", "KA01")]


def test_a_detection_is_still_a_detection():
    """The event route is by subject; an inference message goes the old way."""
    det, _ = _make()
    det._handle_raw(json.dumps(frame("cam1", 2)).encode(),
                    subject="opennvr.inference.tier0.cam1.completed")
    assert det.log == [("frame", "cam1", 2)]


def test_the_default_on_domain_event_does_nothing():
    class _Plain(Detector):
        manifest = MANIFEST
        event_subscriptions = ["plate.recognized.v1"]

        def on_detections(self, camera_id, detections, event):
            return None

    det, rec = _make(_Plain)
    assert det._handle_raw(json.dumps(plate("cam1", "KA01")).encode(),
                           subject="opennvr.events.plate.recognized.v1.cam1") == []
    assert rec.alerts == []


# ── the real loop: both kinds, one connection, in order ────────────

def _mixed_stream():
    return [
        ("opennvr.inference.tier0.cam1.completed", frame("cam1", 2)),
        ("opennvr.inference.tier0.cam1.gate", gate("cam1")),
        ("opennvr.events.plate.recognized.v1.cam1", plate("cam1", "KA01AB1234")),
        ("opennvr.inference.tier0.cam1.completed", frame("cam1", 3)),
        ("opennvr.inference.tier0.cam1.gate", gate("cam1")),
        ("opennvr.events.access.decided.v1.cam1",
         envelope("access.decided.v1", "cam1", {"decision": "allow"}, producer="lpr")),
        ("opennvr.events.plate.recognized.v1.cam2", plate("cam2", "MH12CD5678")),
        ("opennvr.inference.tier0.cam2.completed", frame("cam2", 6)),
        ("opennvr.events.occupancy.changed.v1.cam1",
         envelope("occupancy.changed.v1", "cam1", {"count": 4})),          # not subscribed
        ("opennvr.inference.yolov8.cam1.completed",
         {"camera_id": "cam1", "result": {"detections": [{"label": "car"}]}}),  # not subscribed
    ]


EXPECTED_LOG = [
    ("frame", "cam1", 2),
    ("plate.recognized.v1", "cam1", "KA01AB1234"),
    ("frame", "cam1", 3),
    ("access.decided.v1", "cam1", None),
    ("plate.recognized.v1", "cam2", "MH12CD5678"),
    ("frame", "cam2", 6),
]


def test_tracks_and_events_arrive_on_one_connection_in_order(broker):
    det, rec = _make()
    _drive(det, broker, _mixed_stream(), expect=len(EXPECTED_LOG))
    assert broker.connects == 1                      # one bus connection for both
    assert broker.subscribed == TIER0_NARROWED + [PLATE, ACCESS]
    assert det.log == EXPECTED_LOG                   # no gate record, nothing unsubscribed
    assert det._events_seen == len(EXPECTED_LOG)
    assert [a.title for a in rec.alerts] == ["crowd"]   # the 6-person frame on cam2


def test_the_same_stream_with_handlers_in_a_thread_gives_the_same_result(broker):
    det, rec = _make(handlers_in_thread=True)
    _drive(det, broker, _mixed_stream(), expect=len(EXPECTED_LOG))
    assert det.log == EXPECTED_LOG
    assert [a.title for a in rec.alerts] == ["crowd"]
    assert det.threads and threading.current_thread().name not in det.threads


# ── handlers off the loop ──────────────────────────────────────────

class _Slow(GateAndYard):
    """Blocks like a database write or an HTTP call would."""
    delay = 0.08

    def on_detections(self, camera_id, detections, event):
        time.sleep(self.delay)
        return super().on_detections(camera_id, detections, event)


def _ticks_while_handling(broker, *, in_thread: bool) -> tuple[int, list]:
    det, _ = _make(_Slow, handlers_in_thread=in_thread)
    ticks = 0

    async def scenario():
        nonlocal ticks
        task = asyncio.create_task(det._run_nats_loop(once=False))
        assert await _until(lambda: bool(broker.subs))

        async def heartbeat():                      # stands for the bus client's own traffic
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        beat = asyncio.create_task(heartbeat())
        for n in range(1, 6):
            await broker.publish("opennvr.inference.tier0.cam1.completed", frame("cam1", n))
        ticks = 0
        assert await _until(lambda: len(det.log) >= 5)
        beat.cancel()
        det.stop()
        await asyncio.wait_for(task, 3.0)

    asyncio.run(scenario())
    return ticks, det.log


def test_a_blocking_handler_in_a_thread_leaves_the_loop_free(broker):
    """Five handlers of 80 ms: on the loop nothing else runs for 400 ms; in
    a thread the loop keeps ticking, which is what keeps a bus connection
    answering its server."""
    ticks, log = _ticks_while_handling(broker, in_thread=True)
    assert [n for _, _, n in log] == [1, 2, 3, 4, 5]          # still in order
    assert ticks >= 15, f"the loop ran only {ticks} times while handlers blocked"


def test_without_it_a_blocking_handler_holds_the_loop(broker):
    """The contrast, so the test above is known to measure something."""
    ticks, log = _ticks_while_handling(broker, in_thread=False)
    assert [n for _, _, n in log] == [1, 2, 3, 4, 5]
    assert ticks <= 6, f"expected the loop to be held, it ran {ticks} times"


def test_handlers_in_thread_is_read_by_the_config_loader(tmp_path):
    """Through the real loader: a key the config class does not carry is
    dropped without a word, which is how an option turns out to do nothing."""
    path = tmp_path / "config.yml"
    path.write_text('nats_url: "nats://x:4222"\nhandlers_in_thread: true\n')
    assert load_app_config(str(path), BaseAppConfig).handlers_in_thread is True
    path.write_text('nats_url: "nats://x:4222"\n')
    assert load_app_config(str(path), BaseAppConfig).handlers_in_thread is False
    app = App("threaded", name="Threaded")
    path.write_text('nats_url: "nats://x:4222"\nhandlers_in_thread: true\n')
    assert app.load_config(str(path)).handlers_in_thread is True


def test_an_async_raw_handler_is_awaited_not_threaded(broker):
    """home-assistant-relay style: a coroutine _handle_raw stays on the loop."""
    handled = []

    class _Async(GateAndYard):
        async def _handle_raw(self, data, *, subject=""):
            handled.append((subject, threading.current_thread().name))
            self.log.append(("raw", subject, None))

    det, _ = _make(_Async, handlers_in_thread=True)
    _drive(det, broker, [("opennvr.inference.tier0.cam1.completed", frame("cam1"))], expect=1)
    assert handled == [("opennvr.inference.tier0.cam1.completed", threading.current_thread().name)]


# ── bus status ─────────────────────────────────────────────────────

def test_bus_status_before_the_app_has_joined():
    det, _ = _make()
    assert det.bus_status() == {"connected": False, "subjects": [], "messages": 0,
                                "last_message_age_s": None, "last_error": None}


def test_bus_status_while_running_and_after(broker):
    det, _ = _make()
    during: dict = {}

    async def look():
        during.update(det.bus_status())

    _drive(det, broker, _mixed_stream(), expect=len(EXPECTED_LOG), during=look)
    assert during["connected"] is True
    assert during["subjects"] == TIER0_NARROWED + [PLATE, ACCESS]   # the real subscriptions
    assert during["messages"] == len(EXPECTED_LOG)                  # deliveries
    assert during["last_message_age_s"] is not None and during["last_message_age_s"] < 3
    assert during["last_error"] is None
    assert det.bus_status()["connected"] is False                   # after stop


def test_bus_status_follows_a_disconnect_and_a_reconnect(broker):
    det, _ = _make()
    seen: list = []

    async def flap():
        await broker.callbacks["disconnected_cb"]()
        seen.append(det.bus_status()["connected"])
        await broker.callbacks["error_cb"](ConnectionError("server gone"))
        seen.append(det.bus_status()["last_error"])
        await broker.callbacks["reconnected_cb"]()
        seen.append((det.bus_status()["connected"], det.bus_status()["last_error"]))

    _drive(det, broker, [], during=flap)
    assert seen == [False, "ConnectionError: server gone", (True, None)]


def test_bus_status_keeps_the_error_when_the_app_cannot_join(monkeypatch):
    b = _Broker(fail_connect=OSError("no route to nats"))
    monkeypatch.setitem(sys.modules, "nats", SimpleNamespace(connect=b.connect))
    det, _ = _make()
    with pytest.raises(OSError):
        asyncio.run(det._run_nats_loop(once=False))
    status = det.bus_status()
    assert status["connected"] is False and status["last_error"] == "OSError: no route to nats"


def test_a_camera_not_selected_is_delivered_and_seen_but_not_acted_on(broker):
    """For tracks and for domain events alike."""
    det, _ = _make()
    det.camera_picked = lambda camera: camera == "cam1"
    during: dict = {}

    async def look():
        during.update(det.bus_status())

    _drive(det, broker, _mixed_stream(), expect=4, during=look)
    assert during["messages"] == len(EXPECTED_LOG)
    assert det._events_seen == len(EXPECTED_LOG)
    assert det.log == [e for e in EXPECTED_LOG if e[1] == "cam1"]


def test_health_carries_the_bus_status(broker):
    det, _ = _make()
    health = det.health_snapshot()
    assert health["bus"] == det.bus_status()
    assert {"ready", "events_seen", "alerts_fired", "last_event_age_s"} <= set(health)


# ── stop on a quiet bus ────────────────────────────────────────────

def test_stop_ends_the_loop_with_no_message_arriving(broker):
    """It used to be noticed only at the next message: on a quiet bus a
    stopped app kept running."""
    det, _ = _make()

    async def scenario():
        task = asyncio.create_task(det._run_nats_loop(once=False))
        assert await _until(lambda: bool(broker.subs))
        started = time.monotonic()
        det.stop()
        await asyncio.wait_for(task, 1.0)
        return time.monotonic() - started

    assert asyncio.run(scenario()) < 0.5


def test_once_still_handles_one_message_and_returns(broker):
    det, _ = _make()

    async def scenario():
        task = asyncio.create_task(det._run_nats_loop(once=True))
        assert await _until(lambda: bool(broker.subs))
        await broker.publish("opennvr.inference.tier0.cam1.completed", frame("cam1", 2))
        await broker.publish("opennvr.inference.tier0.cam1.completed", frame("cam1", 3))
        await asyncio.wait_for(task, 2.0)

    asyncio.run(scenario())
    assert det.log == [("frame", "cam1", 2)]


# ── beside another server ──────────────────────────────────────────

def _wait(predicate, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def _publish_from_outside(det, broker, subject, payload) -> None:
    """Deliver on the app's own loop, as the bus client would."""
    loop = det.__dict__["_bg_loop"]
    asyncio.run_coroutine_threadsafe(broker.publish(subject, payload), loop).result(3.0)


def test_start_in_thread_runs_the_app_and_stop_in_thread_ends_it(broker):
    det, rec = _make(handlers_in_thread=True)
    thread = det.start_in_thread()
    try:
        assert thread.is_alive() and thread.daemon and thread.name == "gate-and-yard-bus"
        assert _wait(lambda: det.bus_status()["connected"])
        # The caller's thread is free: this is where a web server would run.
        _publish_from_outside(det, broker, "opennvr.inference.tier0.cam1.completed", frame("cam1", 6))
        _publish_from_outside(det, broker, "opennvr.events.plate.recognized.v1.cam1", plate("cam1", "KA01"))
        assert _wait(lambda: len(det.log) == 2)
        assert det.log == [("frame", "cam1", 6), ("plate.recognized.v1", "cam1", "KA01")]
        assert [a.title for a in rec.alerts] == ["crowd"]
        assert det.start_in_thread() is thread          # a second start is the same run
    finally:
        assert det.stop_in_thread(5.0) is True
    assert not thread.is_alive()
    assert det.bus_status()["connected"] is False


def test_stop_in_thread_is_prompt_on_a_quiet_bus(broker):
    det, _ = _make()
    det.start_in_thread()
    assert _wait(lambda: det.bus_status()["connected"])
    started = time.monotonic()
    assert det.stop_in_thread(5.0) is True
    assert time.monotonic() - started < 1.5


def test_a_bus_loop_that_dies_is_reported_and_does_not_take_the_process(monkeypatch):
    b = _Broker(fail_connect=OSError("no route to nats"))
    monkeypatch.setitem(sys.modules, "nats", SimpleNamespace(connect=b.connect))
    det, _ = _make()
    thread = det.start_in_thread()
    thread.join(5.0)
    assert not thread.is_alive()
    assert det.bus_status()["last_error"] == "OSError: no route to nats"
    assert det.stop_in_thread(1.0) is True               # nothing left to stop


def test_stop_in_thread_without_a_start_is_harmless():
    det, _ = _make()
    assert det.stop_in_thread(0.1) is True


# ── the App facade ─────────────────────────────────────────────────

def _facade():
    app = App("yard", name="Yard")
    seen: list = []

    @app.on_detection("person")
    def person(event):
        seen.append(("person", event.camera))

    @app.on_domain_event("plate.recognized.v1")
    def on_plate(event):
        app.store["plates"] = app.store.get("plates", 0) + 1
        seen.append((event.schema, event.camera_id, event.payload["plate_text"]))
        if event.payload["plate_text"] == "BLOCKED1":
            return Alert(title="blocked plate", description="d", camera_id=event.camera_id)

    @app.on_domain_event("access.decided.v1")
    def on_access(event):
        seen.append((event.schema, event.camera_id, event.producer))

    return app, seen


def _facade_detector(app, tmp_path):
    path = tmp_path / "config.yml"
    path.write_text('nats_url: "nats://broker:4222"\n')
    cfg = app.load_config(str(path))
    cfg.contract_port, cfg.contract_bind_host = 0, "127.0.0.1"
    rec = _Recorder()
    return app.detector_class()(cfg, AlertDispatcher([rec])), rec


def test_facade_adds_the_scope_for_each_event_it_handles():
    app, _ = _facade()
    assert app.manifest().requires_scopes == ["events:plate.recognized", "events:access.decided"]


def test_facade_keeps_scopes_the_app_declared_and_does_not_repeat_them():
    app = App("yard", name="Yard", requires_scopes=["events:occupancy.changed", "events:plate.recognized"])

    @app.on_domain_event("plate.recognized.v1")
    def on_plate(event):
        return None

    assert app.manifest().requires_scopes == ["events:occupancy.changed", "events:plate.recognized"]


def test_facade_does_not_invent_a_scope_for_a_full_subject():
    app = App("yard", name="Yard")

    @app.on_domain_event("opennvr.events.plate.recognized.v1.cam1")
    def on_plate(event):
        return None

    assert app.manifest().requires_scopes == []


def test_facade_app_without_event_handlers_declares_no_scopes():
    app = App("plain", name="Plain")
    assert app.manifest().requires_scopes == []


def test_facade_names_the_event_it_wants():
    app = App("yard", name="Yard")
    with pytest.raises(ValueError):
        app.on_domain_event("  ")


def test_facade_subscribes_to_tier0_and_its_events(tmp_path):
    app, _ = _facade()
    det, _ = _facade_detector(app, tmp_path)
    assert det._nats_subjects() == TIER0_NARROWED + [PLATE, ACCESS]


def test_facade_handlers_get_each_event_once_with_store_and_alerts(broker, tmp_path):
    app, seen = _facade()
    det, rec = _facade_detector(app, tmp_path)
    det.log = seen                                   # _drive waits on det.log
    stream = [
        ("opennvr.inference.tier0.cam1.completed", frame("cam1", 1)),
        ("opennvr.events.plate.recognized.v1.cam1", plate("cam1", "KA01")),
        ("opennvr.events.access.decided.v1.cam1",
         envelope("access.decided.v1", "cam1", {"decision": "allow"}, producer="lpr")),
        ("opennvr.events.plate.recognized.v1.cam1", plate("cam1", "BLOCKED1")),
    ]
    _drive(det, broker, stream, expect=4)
    assert seen == [("person", "cam1"),
                    ("plate.recognized.v1", "cam1", "KA01"),
                    ("access.decided.v1", "cam1", "lpr"),
                    ("plate.recognized.v1", "cam1", "BLOCKED1")]
    assert det.store["plates"] == 2
    assert [a.title for a in rec.alerts] == ["blocked plate"]


def test_facade_one_failing_event_handler_does_not_stop_the_others(tmp_path):
    app = App("yard", name="Yard")
    seen = []

    @app.on_domain_event("plate.recognized.v1")
    def first(event):
        raise RuntimeError("bug")

    @app.on_domain_event("plate.recognized.v1")
    def second(event):
        seen.append(event.payload["plate_text"])

    det, _ = _facade_detector(app, tmp_path)
    det._handle_raw(json.dumps(plate("cam1", "KA01")).encode(),
                    subject="opennvr.events.plate.recognized.v1.cam1")
    assert seen == ["KA01"]


def test_facade_a_subject_handler_takes_only_its_subject(tmp_path):
    app = App("yard", name="Yard", requires_scopes=["events:plate.recognized"])
    seen = []

    @app.on_domain_event("opennvr.events.plate.recognized.v1.cam1")
    def gate_camera(event):
        seen.append(event.camera_id)

    det, _ = _facade_detector(app, tmp_path)
    assert det._nats_subjects()[-1] == "opennvr.events.plate.recognized.v1.cam1"
    for cam in ("cam1", "cam2"):
        det._handle_raw(json.dumps(plate(cam, "KA01")).encode(),
                        subject=f"opennvr.events.plate.recognized.v1.{cam}")
    assert seen == ["cam1"]


def test_facade_app_with_only_event_handlers_can_run():
    """It refused to start: 'no handlers registered'."""
    app = App("events-only", name="Events only")

    @app.on_domain_event("plate.recognized.v1")
    def on_plate(event):
        return None

    try:
        app.run(["--config", "/nonexistent/config.yml"])
    except RuntimeError as exc:                      # pragma: no cover - the old behaviour
        pytest.fail(f"refused to run: {exc}")
    except SystemExit:
        pass


# ── a full application's bus side, end to end ──────────────────────

def test_a_full_app_gate_and_watches_beside_its_own_server(broker):
    """What Society does by hand, on the SDK: started from the thread that
    owns the web server, blocking handlers, tracks with gate records
    between them, plate reads, and a status the app's own page can show.

    The crowd rule is the one a gate record used to break: it restarts
    its clock on a frame with too few people."""

    class Society(Detector):
        manifest = MANIFEST
        event_subscriptions = ["plate.recognized.v1", "access.decided.v1"]

        def setup(self):
            self.crowd_frames = 0
            self.incidents: list = []
            self.gate_log: list = []
            self.other_deciders: set = set()

        def on_detections(self, camera_id, detections, event):
            time.sleep(0.002)                        # a row written
            people = sum(1 for d in detections if d["label"] == "person")
            self.crowd_frames = self.crowd_frames + 1 if people >= 5 else 0
            if self.crowd_frames == 4:
                self.incidents.append(("crowd", camera_id))
                return [Alert(title="Crowd", description="d", camera_id=camera_id)]

        def on_domain_event(self, event):
            time.sleep(0.002)
            if event.schema == "plate.recognized.v1":
                self.gate_log.append((event.camera_id, event.payload["plate_text"]))
            elif event.producer != "gate-and-yard":
                self.other_deciders.add(event.camera_id)

    rec = _Recorder()
    det = Society(_cfg(handlers_in_thread=True), AlertDispatcher([rec]))
    det.start_in_thread()
    try:
        assert _wait(lambda: det.bus_status()["connected"])
        for i in range(6):
            _publish_from_outside(det, broker, "opennvr.inference.tier0.cam3.completed", frame("cam3", 6))
            _publish_from_outside(det, broker, "opennvr.inference.tier0.cam3.gate", gate("cam3"))
            if i == 2:
                _publish_from_outside(det, broker, "opennvr.events.plate.recognized.v1.cam1",
                                      plate("cam1", "KA01AB1234"))
                _publish_from_outside(det, broker, "opennvr.events.access.decided.v1.cam1",
                                      envelope("access.decided.v1", "cam1", {"decision": "allow"},
                                               producer="lpr"))
        assert _wait(lambda: det._events_seen == 8)
        status = det.bus_status()
    finally:
        assert det.stop_in_thread(5.0)
    assert det.incidents == [("crowd", "cam3")]              # fired, once
    assert [a.title for a in rec.alerts] == ["Crowd"]
    assert det.gate_log == [("cam1", "KA01AB1234")]
    assert det.other_deciders == {"cam1"}
    assert status["connected"] and status["messages"] == 8   # 6 frames + 2 events, no gate record
    assert status["subjects"] == TIER0_NARROWED + [PLATE, ACCESS]


# ── review findings, each reproduced before it was fixed ───────────

def test_an_app_that_reads_domain_events_in_handle_event_still_gets_them():
    """license-plate-recognition and gate-controller: a Detector on a
    domain-event subject that overrides handle_event and declares no
    event_subscriptions. The event must reach handle_event as it always
    did, not the new (empty) on_domain_event."""
    got = []

    class PlateAlerter(Detector):
        manifest = MANIFEST

        def handle_event(self, event):
            got.append(event.get("schema"))
            return []

    det, _ = _make(PlateAlerter, subject_pattern="opennvr.events.plate.recognized.v1.>")
    assert det._nats_subjects() == ["opennvr.events.plate.recognized.v1.>"]
    det._handle_raw(json.dumps(plate("cam1", "KA01")).encode(),
                    subject="opennvr.events.plate.recognized.v1.cam1")
    assert got == ["plate.recognized.v1"]


def test_the_shipped_plate_and_gate_apps_get_their_events_through_the_raw_handler(monkeypatch):
    """The two example apps themselves, through _handle_raw (bytes in, as
    from NATS). Their own tests call handle_event directly, which is how a
    change to the raw route went unseen."""
    import importlib.util
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[3] / "examples"
    for folder, module_name in (("license-plate-recognition", "license_plate_recognition"),
                                ("gate-controller", "gate_controller")):
        path = root / folder / f"{module_name}.py"
        if not path.is_file():
            pytest.skip("the example apps are not next to the SDK here")
        # Each example imports its own sibling modules by bare name.
        monkeypatch.syspath_prepend(str(path.parent))
        for sibling in path.parent.glob("*.py"):
            monkeypatch.delitem(sys.modules, sibling.stem, raising=False)
        spec = importlib.util.spec_from_file_location(f"_example_{module_name}", path)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        for sibling in path.parent.glob("*.py"):
            monkeypatch.delitem(sys.modules, sibling.stem, raising=False)
        classes = [c for c in vars(module).values()
                   if isinstance(c, type) and issubclass(c, Detector) and c is not Detector
                   and "handle_event" in vars(c)]
        assert classes, f"{folder}: no Detector that overrides handle_event"
        for cls in classes:
            calls = []
            original = cls.handle_event

            def spy(self, event, _o=original, _c=calls):
                _c.append(event)
                return []

            patched = type(cls.__name__, (cls,), {"handle_event": spy, "__init__": lambda self: None})
            det = patched()
            det.consume_tier0 = False
            det._handle_raw(json.dumps(plate("cam1", "KA01")).encode(),
                            subject="opennvr.events.plate.recognized.v1.cam1")
            assert len(calls) == 1, f"{folder}.{cls.__name__}: handle_event was not called"


def test_overlapping_event_subscriptions_deliver_each_event_once(broker):
    class _D(GateAndYard):
        event_subscriptions = ["plate.recognized.v1", "opennvr.events.plate.recognized.v1.cam1"]

    det, _ = _make(_D)
    _drive(det, broker, [("opennvr.events.plate.recognized.v1.cam1", plate("cam1", "KA01"))], expect=1)
    assert det.log == [("plate.recognized.v1", "cam1", "KA01")]


def test_facade_schema_and_subject_handlers_for_one_event_each_run_once(broker, tmp_path):
    app = App("yard", name="Yard")
    calls = []

    @app.on_domain_event("plate.recognized.v1")
    def any_camera(event):
        calls.append(("any", event.camera_id))

    @app.on_domain_event("opennvr.events.plate.recognized.v1.cam1")
    def gate_camera(event):
        calls.append(("gate", event.camera_id))

    det, _ = _facade_detector(app, tmp_path)
    det.log = calls
    _drive(det, broker, [("opennvr.events.plate.recognized.v1.cam1", plate("cam1", "KA01")),
                         ("opennvr.events.plate.recognized.v1.cam2", plate("cam2", "KA02"))], expect=3)
    assert calls == [("any", "cam1"), ("gate", "cam1"), ("any", "cam2")]


def test_an_app_stopped_in_a_thread_can_be_started_again(broker):
    det, _ = _make()
    for round_no in (1, 2, 3):
        det.start_in_thread()
        assert _wait(lambda: det.bus_status()["connected"]), f"round {round_no}: never joined"
        _publish_from_outside(det, broker, "opennvr.inference.tier0.cam1.completed", frame("cam1", round_no))
        assert _wait(lambda: len(det.log) == round_no), f"round {round_no}: nothing handled"
        assert det.stop_in_thread(5.0)
        broker.subs.clear()
    assert [n for _, _, n in det.log] == [1, 2, 3]


def test_handlers_in_thread_all_run_on_one_and_the_same_thread(broker):
    """sqlite3 connections and threading.local state belong to one thread:
    'a worker thread' has to mean the same one every time."""
    idents = []

    class _D(GateAndYard):
        def on_detections(self, camera_id, detections, event):
            idents.append(threading.get_ident())
            time.sleep(0.003)
            return super().on_detections(camera_id, detections, event)

    det, _ = _make(_D, handlers_in_thread=True)

    async def scenario():
        task = asyncio.create_task(det._run_nats_loop(once=False))
        assert await _until(lambda: bool(broker.subs))
        # Keep the default pool busy, so it would hand out other threads.
        blockers = [asyncio.to_thread(time.sleep, 0.05) for _ in range(6)]
        pool = asyncio.gather(*blockers)
        for n in range(1, 31):
            await broker.publish("opennvr.inference.tier0.cam1.completed", frame("cam1", n))
            if n % 5 == 0:
                await asyncio.sleep(0.01)
        assert await _until(lambda: len(det.log) >= 30)
        await pool
        det.stop()
        await asyncio.wait_for(task, 3.0)

    asyncio.run(scenario())
    assert len(set(idents)) == 1, f"handlers ran on {len(set(idents))} threads"
    assert idents[0] != threading.get_ident()


def test_handlers_in_thread_leaves_no_worker_thread_behind(broker):
    before = {t.ident for t in threading.enumerate()}
    det, _ = _make(handlers_in_thread=True)
    det.start_in_thread()
    assert _wait(lambda: det.bus_status()["connected"])
    _publish_from_outside(det, broker, "opennvr.inference.tier0.cam1.completed", frame("cam1", 1))
    assert _wait(lambda: len(det.log) == 1)
    assert det.stop_in_thread(5.0)
    assert _wait(lambda: not [t for t in threading.enumerate() if t.ident not in before], 3.0), (
        [t.name for t in threading.enumerate() if t.ident not in before])


@pytest.mark.parametrize("name", ["plate.recognized", "plate", "Plate.Recognized.v1",
                                  "opennvr.alerts.>", "opennvr.inference.tier0.>", "plate.recognized.v1.>"])
def test_facade_refuses_an_event_name_it_could_never_deliver(name):
    """A name that subscribes but never matches a schema is silence: say so
    when the app is written."""
    app = App("yard", name="Yard")
    with pytest.raises(ValueError):
        app.on_domain_event(name)


@pytest.mark.parametrize("name", ["plate.recognized.v1", "access.decided.v12", "occupancy.changed.v1",
                                  "opennvr.events.plate.recognized.v1.cam1",
                                  "opennvr.events.plate.recognized.v1.>"])
def test_facade_accepts_a_versioned_schema_or_an_event_subject(name):
    App("yard", name="Yard").on_domain_event(name)(lambda event: None)


def test_a_detector_refuses_an_event_subscription_outside_the_event_tree():
    class _D(GateAndYard):
        event_subscriptions = ["opennvr.alerts.>"]

    det, _ = _make(_D)
    with pytest.raises(ValueError):
        det._nats_subjects()


def test_a_cancelled_loop_leaves_nothing_pending(broker, recwarn):
    det, _ = _make()

    async def scenario():
        task = asyncio.create_task(det._run_nats_loop(once=False))
        assert await _until(lambda: bool(broker.subs))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]

    assert asyncio.run(scenario()) == []


def test_the_events_guide_sample_starts_at_the_class_line():
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[1]
    guide = (root / "docs_src/guides/events.md").read_text()
    start, end = map(int, re.search(r'cookbook/20_detections_and_events\.py:(\d+):(\d+)', guide).groups())
    lines = (root / "cookbook/20_detections_and_events.py").read_text().splitlines()
    assert lines[start - 1].startswith("class GateAndYard(Detector):")
    assert lines[end - 1].strip() and not lines[end - 1].startswith("def ")


def test_a_sqlite_connection_opened_in_a_handler_works_for_every_message(broker, tmp_path):
    """The concrete case for 'the same thread every time': sqlite3 refuses
    a connection used from a thread other than the one that opened it."""
    import sqlite3

    class _Db(GateAndYard):
        def setup(self):
            super().setup()
            self.db = None
            self.errors: list = []

        def on_detections(self, camera_id, detections, event):
            try:
                if self.db is None:
                    self.db = sqlite3.connect(str(tmp_path / "app.db"))
                    self.db.execute("create table frames (camera text, n integer)")
                self.db.execute("insert into frames values (?, ?)", (camera_id, len(detections)))
                self.db.commit()
            except sqlite3.Error as exc:
                self.errors.append(str(exc))
            return super().on_detections(camera_id, detections, event)

        def on_domain_event(self, event):
            try:
                self.db.execute("insert into frames values (?, ?)", (event.camera_id, -1))
                self.db.commit()
            except sqlite3.Error as exc:
                self.errors.append(str(exc))
            return super().on_domain_event(event)

    det, _ = _make(_Db, handlers_in_thread=True)

    async def scenario():
        task = asyncio.create_task(det._run_nats_loop(once=False))
        assert await _until(lambda: bool(broker.subs))
        pool = asyncio.gather(*[asyncio.to_thread(time.sleep, 0.05) for _ in range(6)])
        for n in range(1, 21):
            await broker.publish("opennvr.inference.tier0.cam1.completed", frame("cam1", n))
            await broker.publish("opennvr.events.plate.recognized.v1.cam1", plate("cam1", f"KA{n}"))
            if n % 4 == 0:
                await asyncio.sleep(0.01)
        assert await _until(lambda: len(det.log) >= 40)
        await pool
        det.stop()
        await asyncio.wait_for(task, 3.0)

    asyncio.run(scenario())
    assert det.errors == []
    rows = sqlite3.connect(str(tmp_path / "app.db")).execute("select count(*) from frames").fetchone()[0]
    assert rows == 40
