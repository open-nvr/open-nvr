# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0

"""
The Detector base — the InferenceSubscriber archetype (App SDK spec §02).

A Detector SUBSCRIBES to KAI-C's NATS broadcast surface
(``opennvr.inference.*``) and consumes inference results some other
app is already driving — adapter GPU is paid once, N subscribers fan
out from one inference stream. Contrast with :class:`~.frame_app.FrameApp`,
which DRIVES inference by polling frames into KAI-C itself.

What the base owns (ported verbatim from the loitering-detection
example, the reference migration):

* the NATS connect / subscribe / decode loop with graceful drain;
* per-message JSON decoding + exception isolation (one bad event never
  takes down a long-lived process) — factored into :meth:`Detector._handle_raw`
  so tests can exercise the full path without a broker;
* the §12 ``InferenceCompletedEvent`` payload walk: ``camera_id`` +
  ``result.detections`` extraction with defensive shape checks, and
  ``completed_at`` timestamp parsing with a clock fallback
  (:meth:`Detector.parse_event_ts`);
* alert dispatch: whatever :meth:`Detector.on_detections` returns or
  yields goes through the app's :class:`~.alerts.AlertDispatcher`;
* the CLI / logging / SIGINT+SIGTERM lifecycle behind
  ``app(MyDetector).run()``.

What the app writes: a ``manifest``, an optional ``setup()``, and
``on_detections(camera_id, detections, event)`` — the rule.

``event`` is the raw decoded JSON dict (correlation_id, adapter,
model_fingerprint, completed_at, …). The spec sketches a typed
``InferenceEvent`` view; that is deferred so migrated apps that already
treat the event as a dict keep working unchanged.

The base also carries the app contract surface (spec §03) via
:class:`~.contract.ContractMixin`: when the config has a
``contract_port``, ``run()`` serves ``GET /health`` / ``/manifest`` /
``/state`` on a stdlib HTTP server, and when it has an
``opennvr_url``, boot POSTs ``/api/v1/apps/register`` (best-effort).
Both are off by default — a config without those keys behaves exactly
as before.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import inspect
import json
import logging
import signal
import sys
from typing import TYPE_CHECKING, Any, Callable, Iterable

from .alerts import (
    DEFAULT_ALERT_SUBJECT_PREFIX,
    Alert,
    AlertDispatcher,
    build_dispatcher,
    reset_default_source,
    scoped_default_source,
)
from .contract import ContractMixin
from .manifest import AppManifest
from .nats_loop import NatsSubscriberMixin
from .state import KeyedState
from .state import keyed_state as _keyed_state
from .tier0 import (
    TIER0_FRAMES_SUBJECT, TIER0_GATE_SCHEMA, TIER0_LONG_SUBJECT, TIER0_SUBJECT,
    is_tier0_event,
    is_tier0_frame, tier0_camera_subjects, tier0_to_detections,
)

if TYPE_CHECKING:
    from .domain_subscriber import DomainEvent

logger = logging.getLogger(__name__)

#: Subjects under this prefix carry contracted domain events
#: (EVENT_CONTRACTS.md), not inference results.
_DOMAIN_SUBJECT_PREFIX = "opennvr.events."


def _whole_or_none(value: Any) -> int | None:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


class Detector(ContractMixin, NatsSubscriberMixin):
    """Base class for NATS-subscribing detection apps.

    Subclasses set a class-level ``manifest`` (:class:`AppManifest`),
    optionally override :meth:`setup` to allocate state, and implement
    :meth:`on_detections`. ``cfg`` is the app-parsed config object; the
    NATS loop reads ``cfg.nats_url``, ``cfg.nats_token`` (optional) and
    ``cfg.subject_pattern`` from it.

    ``clock`` is a callable returning a UTC datetime; per-event
    timestamps from the NATS payload are preferred, but timestamp
    parsing needs a "now" fallback for missing / malformed values.
    Tests pass a controlled clock for determinism.
    """

    manifest: AppManifest | None = None

    #: Contracted domain events this app also consumes, beside its
    #: detections: schemas (``"plate.recognized.v1"``, every camera) or
    #: full subjects. Each arrives in :meth:`on_domain_event`, on the same
    #: bus connection and in arrival order with the detections. The
    #: manifest must ask for the matching scope
    #: (``requires_scopes=["events:plate.recognized"]``): the apps bus
    #: refuses an event family the manifest does not name.
    event_subscriptions: list[str] = []

    def __init__(
        self,
        config: Any,
        dispatcher: AlertDispatcher,
        *,
        clock: Callable[[], _dt.datetime] | None = None,
    ) -> None:
        self.cfg = config
        # Compat alias — pre-SDK detectors (and their tests) used
        # ``self._config``.
        self._config = config
        self._dispatcher = dispatcher
        self._clock = clock or (lambda: _dt.datetime.now(_dt.timezone.utc))
        # Opt-in Tier-0 consumption (see docs/tier0-consumption.md): when
        # True, tier0 events are bridged into contract-shaped detections and
        # flow through on_detections like any adapter event. Off by default:
        # an app also subscribed to a heavy adapter would otherwise process
        # the same object twice (double alerts).
        self.consume_tier0: bool = bool(getattr(config, "consume_tier0", False))
        # Tier-0 tracks the detector has lost are left out of on_detections
        # at this many misses in a row (see tier0.seen_now). None: every
        # track is delivered, as before 0.18.
        self.lost_after_misses: int | None = _whole_or_none(
            getattr(config, "lost_after_misses", None))
        self._stop_event = asyncio.Event()
        self._nc: Any = None
        # This detector emits alerts AS this app. The identity is scoped
        # around each handler call (not set process-wide) so several
        # detectors can share one process — the camera agent's
        # create_monitor case — without clobbering each other's source.
        self._source_block: dict[str, str] | None = (
            {"kind": "app", "name": self.manifest.id, "version": self.manifest.version}
            if self.manifest is not None
            else None
        )
        self._contract_init()
        self.setup()

    # ── App surface ────────────────────────────────────────────────

    def setup(self) -> None:
        """Optional hook — allocate per-app state (``keyed_state`` et
        al.). Runs once at construction, after ``cfg`` is set."""

    def on_detections(
        self,
        camera_id: str,
        detections: list[dict[str, Any]],
        event: dict[str, Any],
    ) -> Iterable[Alert] | None:
        """The rule. Called once per decoded inference event that has a
        ``camera_id`` and a ``result.detections`` list. Return or yield
        the :class:`Alert` objects to fire (or ``None`` / empty)."""
        raise NotImplementedError

    def on_domain_event(self, event: "DomainEvent") -> Iterable[Alert] | None:
        """Called once per contracted domain event named in
        :attr:`event_subscriptions`, for a camera selected for the app.
        Return or yield the :class:`Alert` objects to fire, like
        :meth:`on_detections`. The default does nothing.

        This is how one app holds detections and another app's results in
        one place: a gate app that watches tracks for tailgating and acts
        on ``plate.recognized.v1``, without a second process or a bus
        connection of its own."""
        return None

    def keyed_state(self, ttl: float, **kwargs: Any) -> KeyedState:
        """Convenience for ``setup()`` — see :func:`~.state.keyed_state`."""
        return _keyed_state(ttl, **kwargs)

    # ``stop()`` comes from :class:`~.nats_loop.NatsSubscriberMixin`.

    # ── Per-message handling (testable without NATS) ───────────────

    def _handle_raw(self, data: bytes, *, subject: str = "") -> list[Alert]:
        """Decode one raw NATS message and run it through the handler.

        Isolation contract (ported from the pre-SDK loop): non-JSON
        payloads are logged + skipped; a raising ``on_detections`` is
        logged + swallowed. A long-lived subscriber never dies to one
        bad message. Returns the alerts fired for this message."""
        if subject.startswith(_DOMAIN_SUBJECT_PREFIX) and self._is_subscribed_event(subject):
            return self._handle_domain_raw(data, subject=subject)
        try:
            payload = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            # UnicodeDecodeError too: ``json.loads(bytes)`` BOM-sniffs
            # the encoding and can fail before JSON parsing starts.
            logger.warning("skipping non-JSON message on %r: %s", subject, exc)
            return []
        try:
            return self.handle_event(payload)
        except Exception:
            logger.exception("handle_event failed for subject=%s", subject)
            return []

    def _nats_subjects(self) -> list[str]:
        """The subjects to subscribe to. A config that names all of Tier-0
        (``opennvr.inference.tier0.>``) is subscribed as two narrower
        subjects, so that the gate's decision records on ``<camera>.gate``
        are not delivered.

        * ``opennvr.inference.tier0.*.completed``: the detection frames.
        * ``opennvr.inference.tier0.*.*.>``: every longer Tier-0 subject.
          A camera id with a dot in it (a detect-pipeline run outside
          core) publishes there, and so would a longer subject shape a
          later pipeline adds. Those arrive as before, and an unknown
          schema among them still gets its one warning.

        What is left out, exactly: any subject of one or two tokens after
        ``tier0`` other than ``<camera>.completed``. Today that is
        ``<camera>.gate`` and nothing else. A later pipeline that adds a
        record on, say, ``<camera>.audit`` would not reach a stock Detector,
        and would not be warned about; adding one means updating the two
        subjects here (detect-pipeline's bus.py says so next to its own).

        The two never overlap, so nothing arrives twice. The gate record is
        published once per processed frame with tracks, and
        :meth:`handle_event` drops it, so receiving it only cost a delivery
        and a JSON decode: about half of an app's Tier-0 traffic. Done
        here, in one place, so every app gains it with the config and
        manifest it already has. ``cfg.subject_pattern`` and the manifest's
        ``subscribes`` keep the wide subject: they say what the app asked
        for. The NATS loop's "started: subject=" line names what is
        subscribed.

        Not narrowed when the app replaces :meth:`handle_event`,
        :meth:`_handle_raw` or :meth:`_note_skipped_tier0`, on the class or
        on the instance: it reads events itself and may want the gate
        records. Any other subject is left exactly as configured.

        **One camera at a time.** Once core has said which cameras are
        selected for the app, the two subjects are subscribed per selected
        camera (``...tier0.cam3.completed``, ``...tier0.cam3.*.>``) and not
        for every camera: the frames of the others are not delivered at
        all. Before, they were delivered, decoded and dropped by
        :meth:`camera_picked`. See :meth:`_tier0_cameras` for when. One
        camera's frames stay in order; the order between two cameras is
        the arrival order only while the app keeps up.

        The bus loop asks again about once a second and subscribes or
        unsubscribes the difference, so a camera selected in the catalog is
        followed, and one taken away released, without a restart."""
        return self._inference_subjects() + self._event_subjects()

    def _inference_subjects(self) -> list[str]:
        subjects = super()._nats_subjects()
        if subjects != [TIER0_SUBJECT]:
            return subjects
        for name, stock in _STOCK_HANDLERS.items():
            # Looked up statically (no descriptors, no __getattr__): what is
            # stored for the name must BE the shipped function. Reading
            # ``.__func__`` off the bound method would be fooled by a proxy
            # wrapper that forwards attributes to the function it wraps.
            if inspect.getattr_static(self, name, None) is not stock:
                return subjects
        cameras = self._tier0_cameras()
        if cameras is None:
            return [TIER0_FRAMES_SUBJECT, TIER0_LONG_SUBJECT]
        return [s for camera in cameras for s in tier0_camera_subjects(camera)]

    def _tier0_cameras(self) -> list[int] | None:
        """The cameras to subscribe Tier-0 for, or ``None`` for "every
        camera" (the wildcard subjects).

        A list only where :meth:`camera_picked` would answer from core's
        selection, so that what is subscribed is exactly what it would let
        through. ``None``, and so no change from the wildcard:

        * ``per_camera_subscriptions: false`` in the app's config;
        * the app replaced :meth:`camera_picked`: it decides for itself,
          and the SDK cannot know which cameras it will say yes to;
        * the manifest says ``camera_picker=False``: the app works on no
          cameras of its own, every camera is its business;
        * no config poll is running (a standalone run, no core to ask).

        Otherwise the selected cameras, in order. Empty when the app is
        switched off in the catalog, when nothing is selected, and until
        core has answered the first time: nothing is delivered, where
        before everything was delivered and dropped."""
        if getattr(self.cfg, "per_camera_subscriptions", True) is False:
            return None
        if inspect.getattr_static(self, "camera_picked", None) is not _STOCK_CAMERA_PICKED:
            return None
        if getattr(self.manifest, "camera_picker", True) is False:
            return None
        if self._config_poll_thread is None:
            return None
        if self.app_enabled is False or self.picked_cameras is None:
            return []
        return sorted(self.picked_cameras)

    def _event_subjects(self) -> list[str]:
        """The domain-event subjects for :attr:`event_subscriptions`, in
        order. A subject another one in the list already covers is left
        out: two overlapping subscriptions would deliver each event twice.
        A name outside the event tree is refused: it would be subscribed
        and then read as something it is not."""
        from .domain_subscriber import DOMAIN_SUBJECT_PREFIX, subject_covers, subscription_subject

        subjects: list[str] = []
        for name in self.event_subscriptions or ():
            subject = subscription_subject(str(name).strip())
            if not subject.startswith(DOMAIN_SUBJECT_PREFIX):
                raise ValueError(
                    f"{type(self).__name__}.event_subscriptions: {name!r} is not a domain "
                    f"event. Name a schema ('plate.recognized.v1') or a subject under "
                    f"'{DOMAIN_SUBJECT_PREFIX}'; inference subjects go in subject_pattern")
            if subject not in subjects:
                subjects.append(subject)
        return [s for s in subjects
                if not any(o != s and subject_covers(o, s) for o in subjects)]

    def _is_subscribed_event(self, subject: str) -> bool:
        """Is this message one of the app's ``event_subscriptions``? Only
        those take the domain-event route. A Detector whose own
        ``subject_pattern`` is a domain-event subject, read in an
        overridden ``handle_event`` (license-plate-recognition,
        gate-controller), declared none and is untouched."""
        subjects = self.__dict__.get("_event_subject_cache")
        if subjects is None:
            subjects = self.__dict__["_event_subject_cache"] = self._event_subjects()
        if not subjects:
            return False
        from .domain_subscriber import subject_matches

        return any(subject_matches(pattern, subject) for pattern in subjects)

    def _handle_domain_raw(self, data: bytes, *, subject: str) -> list[Alert]:
        """One message from the domain-event tree: decode, check the
        envelope, keep to the app's cameras, hand to
        :meth:`on_domain_event`, fire what it returns. The same isolation
        as detections: an off-contract message or a raising handler is
        logged and skipped."""
        from .domain_subscriber import parse_domain_event

        event = parse_domain_event(data, subject=subject)
        if event is None:
            logger.warning("skipping off-contract message on %r", subject)
            return []
        # Counted before the camera check, as a detection is: "seen" says
        # the pipe is delivering, not that the app acted.
        self._contract_note_event()
        if not self.camera_picked(event.camera_id):
            return []
        token = scoped_default_source(self._source_block) if self._source_block else None
        try:
            fired: list[Alert] = []
            for alert in self.on_domain_event(event) or ():
                self._dispatcher.fire(alert)
                fired.append(alert)
            if fired:
                self._contract_note_alerts(len(fired))
            return fired
        except Exception:
            logger.exception("on_domain_event failed for %s on %s", event.schema, subject)
            return []
        finally:
            if token is not None:
                reset_default_source(token)

    def _note_skipped_tier0(self, schema: Any) -> None:
        """Log, once per schema, a Tier-0 record skipped for not being a
        detection frame. The gate record is expected and stays quiet; any
        other schema is worth one line, so a pipeline that starts sending
        something this SDK cannot read does not fail silently."""
        if schema == TIER0_GATE_SCHEMA:
            return
        seen = self.__dict__.setdefault("_skipped_tier0_schemas", set())
        key = repr(schema)
        if key in seen or len(seen) >= 16:
            return
        seen.add(key)
        logger.warning(
            "skipping Tier-0 records with schema %s: not a known detection "
            "schema and no tracks list (logged once)", key,
        )

    def handle_event(self, event: Any) -> list[Alert]:
        """Process one decoded ``InferenceCompletedEvent`` dict:
        extract ``camera_id`` + ``result.detections`` (defensively —
        malformed shapes return ``[]``), delegate to
        :meth:`on_detections`, and dispatch every returned alert.
        Returns the list of alerts fired."""
        # Contract counters (spec §03): every decoded event counts as
        # "seen" — /health's last_event_age_s is stall detection for
        # the pipe, not a per-shape metric.
        # By adapter OR by schema family: a Tier-0 record that lacks one of
        # the two fields must not take the adapter path and count as seen.
        is_tier0 = is_tier0_event(event)
        if is_tier0 and not self.consume_tier0:
            # Not counted as "seen": tier0 publishes per-frame, and letting it
            # refresh last_event_age_s would mask a stalled adapter for apps
            # that don't consume tier0 at all.
            return []
        if is_tier0 and not is_tier0_frame(event):
            # Tier-0 publishes more than detections on the same subject
            # tree: the gate's decision record (opennvr.tier0.gate.v1, on
            # <camera>.gate) carries no tracks. Bridged, it would reach
            # on_detections as an empty frame, and every app that reads a
            # frame as "what is there now" (occupancy counts) would drop to
            # zero between real frames. Not counted as "seen" either: gate
            # records that keep arriving would hide detection frames that
            # have stopped.
            self._note_skipped_tier0(event.get("schema"))
            return []
        self._contract_note_event()
        if not isinstance(event, dict):
            return []
        camera_id = event.get("camera_id")
        if not camera_id:
            return []
        if not self.camera_picked(camera_id):
            # Not one of this app's cameras. The bus carries every
            # camera's detections; acting only on picked ones is what
            # "nothing picked = the app does nothing" means for a
            # subscriber.
            return []
        if is_tier0:
            detections: Any = tier0_to_detections(
                event, lost_after_misses=self.lost_after_misses)
        else:
            result = event.get("result") or {}
            detections = (
                result.get("detections") if isinstance(result, dict) else None
            )
        if not isinstance(detections, list):
            return []

        token = scoped_default_source(self._source_block) if self._source_block else None
        try:
            produced = self.on_detections(camera_id, detections, event)
            fired: list[Alert] = []
            if produced is None:
                return fired
            for alert in produced:
                self._dispatcher.fire(alert)
                fired.append(alert)
            self._contract_note_alerts(len(fired))
            return fired
        finally:
            if token is not None:
                reset_default_source(token)

    def parse_event_ts(self, raw: Any) -> float:
        """Extract a POSIX timestamp from the NATS event bus
        ``completed_at`` ISO string. Falls back to the clock for
        missing / malformed values so a misbehaving publisher doesn't
        break app state machines."""
        if isinstance(raw, str):
            try:
                # Pydantic emits ISO with a trailing 'Z' or offset.
                ts = _dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=_dt.timezone.utc)
                return ts.timestamp()
            except ValueError:
                pass
        return self._clock().timestamp()

    # ── NATS loop ──────────────────────────────────────────────────

    async def run(self, *, once: bool = False) -> None:
        """Connect to NATS, subscribe, drive the handler on every
        received event. Returns when ``stop()`` is called or when
        ``once=True`` and one message has been processed.

        Also owns the app-contract lifecycle (spec §03): starts the
        ``/health`` / ``/manifest`` / ``/state`` server when
        ``cfg.contract_port`` is set and self-registers with the
        OpenNVR app registry when ``cfg.opennvr_url`` is set — both
        best-effort no-ops otherwise.

        The connect / subscribe / drain machinery itself lives on
        :class:`~.nats_loop.NatsSubscriberMixin`, shared with the
        AlertSubscriber archetype."""
        self.start_contract_server()
        self.register_with_opennvr()
        self.start_config_poll()
        try:
            await self._run_nats_loop(once=once)
        finally:
            self.stop_config_poll()
            self.stop_contract_server()


# ── CLI runner ──────────────────────────────────────────────────────


#: Detector's own handlers as shipped, captured at import. ``_nats_subjects``
#: narrows the Tier-0 subject only for an app still running all three: a
#: comparison against ``Detector`` at call time would miss a handler patched
#: onto the base class itself (a tracing wrapper, a test spy). The lookup
#: there is static, so a proxy that imitates the function does not pass.
_STOCK_HANDLERS = {
    name: Detector.__dict__[name]
    for name in ("handle_event", "_handle_raw", "_note_skipped_tier0")
}


#: ``camera_picked`` as shipped. Tier-0 is subscribed per selected camera only
#: for an app still running it: one that answers the question itself is given
#: every camera's frames to answer it on.
_STOCK_CAMERA_PICKED = ContractMixin.__dict__["camera_picked"]


class AppRunner:
    """The ``app(MyDetector)`` return value — owns argparse, logging
    setup, dispatcher construction, and the signal-driven lifecycle.
    Behavior ported from the loitering-detection example's ``main()``."""

    def __init__(
        self,
        detector_cls: type[Detector],
        *,
        load_config: Callable[[str], Any] | None = None,
    ) -> None:
        loader = load_config or getattr(detector_cls, "load_config", None)
        if loader is None:
            raise TypeError(
                f"app({detector_cls.__name__}): pass load_config= or define "
                f"a load_config classmethod on the detector class"
            )
        self._detector_cls = detector_cls
        self._load_config = loader

    def run(self, argv: list[str] | None = None) -> int:
        manifest = self._detector_cls.manifest
        parser = argparse.ArgumentParser(
            prog=manifest.id if manifest else self._detector_cls.__name__,
            description=(manifest.summary or manifest.name) if manifest else None,
        )
        parser.add_argument("--config", required=True, help="Path to config.yml")
        parser.add_argument(
            "--once",
            action="store_true",
            help="Process one event then exit (smoke testing).",
        )
        parser.add_argument(
            "--log-level",
            default="INFO",
            choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        )
        args = parser.parse_args(argv)

        logging.basicConfig(
            level=args.log_level,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        try:
            config = self._load_config(args.config)
        except (ValueError, OSError) as exc:
            print(f"config error: {exc}", file=sys.stderr)
            return 2

        dispatcher = build_dispatcher(
            webhook_url=getattr(config, "webhook_url", None),
            nats_alerts_url=getattr(config, "nats_alerts_url", None),
            nats_alerts_token=getattr(config, "nats_alerts_token", None),
            nats_alerts_subject_prefix=getattr(
                config, "nats_alerts_subject_prefix", DEFAULT_ALERT_SUBJECT_PREFIX,
            ),
        )
        detector = self._detector_cls(config, dispatcher)

        loop = asyncio.new_event_loop()

        def _handle_signal(_signum: int, _frame: Any) -> None:
            logger.info("signal received, stopping…")
            loop.call_soon_threadsafe(detector.stop)

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
        try:
            loop.run_until_complete(detector.run(once=args.once))
        finally:
            # Drain in-flight NATS alert publishes BEFORE we close the
            # asyncio loop — the dispatcher runs its NATS client on its
            # own daemon thread, but ``close`` blocks until drain
            # completes, which is what we want at shutdown.
            dispatcher.close()
            loop.close()
        return 0


def app(
    detector_cls: type[Detector],
    *,
    load_config: Callable[[str], Any] | None = None,
) -> AppRunner:
    """Wrap a Detector subclass in a CLI runner::

        if __name__ == "__main__":
            raise SystemExit(app(Loitering, load_config=load_config).run())
    """
    return AppRunner(detector_cls, load_config=load_config)


__all__ = ["Detector", "AppRunner", "app"]
