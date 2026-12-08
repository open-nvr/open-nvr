# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0

"""
The shared NATS subscribe loop — connect / subscribe / decode / drain.

Both NATS-riding archetypes (:class:`~.detector.Detector` on
``opennvr.inference.*``, :class:`~.alert_subscriber.AlertSubscriber` on
``opennvr.alerts.*``) run byte-identical loop machinery: connect with
infinite reconnects, subscribe to ``cfg.subject_pattern``, hand every
raw message to ``_handle_raw`` (per-message isolation lives there, in
the archetype), honor ``--once`` and ``stop()``, and drain gracefully
on the way out. The loop was born in the loitering-detection example's
``main()`` and lived on ``Detector`` until the AlertSubscriber
archetype landed; it is factored here so the two bases can't drift.

Host requirements (duck-typed, set by the archetype ``__init__``):

* ``cfg`` with ``nats_url`` / ``subject_pattern`` (+ optional
  ``nats_token``);
* ``_stop_event`` — an ``asyncio.Event``;
* ``_handle_raw(data, *, subject)`` — the per-message entry point;
* ``manifest`` — optional, used only for the startup log line.

Three things every archetype gets from here:

* :meth:`NatsSubscriberMixin.bus_status` — is the app on the bus, what did
  it subscribe to, how many messages, the last error. Also in ``/health``.
* ``cfg.handlers_in_thread`` — handlers run in one worker thread of the
  app's own, in order, so one that blocks does not stall the bus connection.
* :meth:`NatsSubscriberMixin.start_in_thread` — run the app beside another
  server (a FastAPI process that owns the main thread).
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

logger = logging.getLogger(__name__)

#: How often the loop asks the app what it should be subscribed to, and
#: subscribes or unsubscribes the difference (seconds). The answer changes
#: when the cameras selected for the app do.
SUBSCRIPTION_CHECK_S = 1.0


class NatsSubscriberMixin:
    """The connect / subscribe / dispatch / drain loop shared by the
    NATS-subscribing archetype bases. See module docstring for the
    attributes the host class must provide."""

    cfg: Any
    manifest: Any
    _stop_event: asyncio.Event
    _nc: Any

    def stop(self) -> None:
        self._stop_event.set()

    # ── Bus status ─────────────────────────────────────────────────

    def _bus_state(self) -> dict[str, Any]:
        """The loop's own bookkeeping, made on first use so no archetype's
        ``__init__`` has to know about it."""
        state = self.__dict__.get("_bus")
        if state is None:
            state = self.__dict__["_bus"] = {
                "connected": False, "subjects": [], "messages": 0,
                "last_message_at": None, "last_error": None,
            }
        return state

    def bus_status(self) -> dict[str, Any]:
        """Where the app stands on the bus, for a status page or a check.

        * ``connected`` — joined, and not in a reconnect.
        * ``subjects`` — what it is subscribed to (the real subscriptions,
          which for Tier-0 are narrower than ``cfg.subject_pattern``).
        * ``messages`` — delivered since start, of any kind.
        * ``last_message_age_s`` — seconds since the last one, or ``None``.
        * ``last_error`` — the last connection error, or ``None`` once
          reconnected.

        ``messages`` counts every delivery, readable or not; ``/health``'s
        ``events_seen`` counts the ones that decoded into an event."""
        state = self._bus_state()
        at = state["last_message_at"]
        return {
            "connected": bool(state["connected"]),
            "subjects": list(state["subjects"]),
            "messages": int(state["messages"]),
            "last_message_age_s": None if at is None else round(time.monotonic() - at, 3),
            "last_error": state["last_error"],
        }

    # ── Beside another server ──────────────────────────────────────

    def start_in_thread(self, *, name: str | None = None) -> threading.Thread:
        """Run the app (``run()``: bus loop, contract server, registration,
        config poll) on its own event loop in a daemon thread, and return.

        For an app whose main thread belongs to something else, a web
        server for instance. Stop it with :meth:`stop_in_thread`. A crash
        of the loop is logged and shows in :meth:`bus_status`
        (``last_error``); it does not take the process down."""
        existing = self.__dict__.get("_bg_thread")
        if existing is not None and existing.is_alive():
            return existing
        # A fresh stop flag: after stop_in_thread() the old one is still
        # set (and tied to the loop that is gone), and a run started on it
        # would join the bus and leave at once.
        self._stop_event = asyncio.Event()
        ready = threading.Event()

        def _main() -> None:
            loop = asyncio.new_event_loop()
            self.__dict__["_bg_loop"] = loop
            ready.set()
            try:
                loop.run_until_complete(self.run())  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001
                self._bus_state().update(connected=False, last_error=f"{type(exc).__name__}: {exc}")
                logger.exception("%s: the bus loop stopped", type(self).__name__)
            finally:
                self._bus_state()["connected"] = False
                self.__dict__["_bg_loop"] = None
                try:
                    loop.run_until_complete(loop.shutdown_asyncgens())
                    loop.run_until_complete(loop.shutdown_default_executor())
                except Exception:  # noqa: BLE001
                    pass
                loop.close()

        label = name or f"{getattr(getattr(self, 'manifest', None), 'id', None) or type(self).__name__}-bus"
        thread = threading.Thread(target=_main, name=label, daemon=True)
        self.__dict__["_bg_thread"] = thread
        thread.start()
        ready.wait(5.0)
        return thread

    def stop_in_thread(self, timeout: float = 10.0) -> bool:
        """Stop an app started with :meth:`start_in_thread` and wait for
        it. True when the thread has ended."""
        thread = self.__dict__.get("_bg_thread")
        loop = self.__dict__.get("_bg_loop")
        if thread is None:
            return True
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self.stop)
            except RuntimeError:        # closed between the check and the call
                pass
        thread.join(timeout)
        return not thread.is_alive()

    def _nats_subjects(self) -> list[str]:
        """The subjects to subscribe to. Archetypes with one pattern use
        ``cfg.subject_pattern``; a host may override to return several
        (DomainEventSubscriber subscribes to each contracted schema)."""
        return [self.cfg.subject_pattern]

    def _handle_raw(self, data: bytes, *, subject: str = "") -> Any:
        """Per-message entry point — implemented by the archetype
        (decode + isolate + dispatch)."""
        raise NotImplementedError  # pragma: no cover — archetype hook

    def _nats_callbacks(self) -> dict[str, Any]:
        """nats-py's callbacks, quietened. Its default error callback logs
        every connect failure as an ERROR with a traceback, and the first
        connect of a freshly registered app usually fails once: core mints
        the app's bus user a moment after answering the registration, and
        the apps-bus hostname may not resolve yet on a cold stack. nats-py
        retries on its own, so each distinct cause is one WARNING, and the
        recovery is one INFO."""
        seen: set[str] = set()
        bus = self._bus_state()

        async def error_cb(exc: Exception) -> None:
            cause = f"{type(exc).__name__}: {exc}"
            bus["last_error"] = cause
            if cause in seen:
                return
            seen.add(cause)
            logger.warning("NATS: %s — retrying (an app's bus user is minted just "
                           "after it registers; a cold stack may still be resolving names)", exc)

        async def reconnected_cb() -> None:
            bus.update(connected=True, last_error=None)
            if seen:
                logger.info("NATS: connected after retry")
            seen.clear()

        async def disconnected_cb() -> None:
            bus["connected"] = False
            logger.warning("NATS: disconnected — reconnecting")

        return {"error_cb": error_cb, "reconnected_cb": reconnected_cb,
                "disconnected_cb": disconnected_cb}

    async def _sync_subscriptions(self, subs: dict[str, Any], wanted: list[str], queue: asyncio.Queue) -> None:
        """Make the connection's subscriptions ``wanted``. Those no longer
        wanted go first: where an old subject covers a new one (every
        camera, then one camera) both at once would deliver each message
        twice. A subject on both sides is not touched, so a camera that
        stays selected misses nothing while another is added.

        Each subscription delivers through its own ticket, and only the
        ticket on record for a subject is let into the queue. A subscribe
        call that raises after the client has already registered the
        subscription leaves one behind that nobody holds a handle to; the
        next try makes a second for the same subject, and without the
        ticket every message on it would be handled twice."""
        live: dict[str, object] = self.__dict__.setdefault("_live_subscriptions", {})
        for subject in [s for s in subs if s not in wanted]:
            sub = subs.pop(subject)
            live.pop(subject, None)
            try:
                await sub.unsubscribe()
            except Exception:  # noqa: BLE001 — gone with a dropped connection
                pass
        for subject in wanted:
            if subject in subs:
                continue
            ticket = object()

            async def deliver(msg: Any, subject: str = subject, ticket: object = ticket) -> None:
                if live.get(subject) is ticket:
                    await queue.put(msg)

            # On record before the call: a message can arrive before it returns.
            live[subject] = ticket
            try:
                subs[subject] = await self._nc.subscribe(subject, cb=deliver)
            except BaseException:
                if live.get(subject) is ticket:
                    del live[subject]
                raise
        self._bus_state()["subjects"] = list(wanted)

    async def _follow_subjects(self, subs: dict[str, Any], queue: asyncio.Queue) -> None:
        """Ask the app again what it should be subscribed to, and follow a
        change. Never ends the loop: an answer that cannot be had, or a
        subscribe that fails, is tried again at the next check."""
        try:
            wanted = self._nats_subjects()
            if wanted == self._bus_state()["subjects"] and len(subs) == len(set(wanted)):
                return
            before = set(subs)
            await self._sync_subscriptions(subs, wanted, queue)
            logger.info("subscriptions changed: added %s, dropped %s",
                        sorted(set(subs) - before) or "none", sorted(before - set(subs)) or "none")
        except Exception as exc:  # noqa: BLE001
            logger.warning("could not update the subscriptions (%s); trying again", exc)

    async def _run_nats_loop(self, *, once: bool) -> None:
        import nats

        from .credentials import bus_connection

        connect_kwargs: dict[str, Any] = {
            "connect_timeout": 5.0,
            "reconnect_time_wait": 1.0,
            "max_reconnect_attempts": -1,
            **self._nats_callbacks(),
        }
        # The apps bus as this app (user = app id, password = app key)
        # when core told us where it is; the configured URL + site token
        # otherwise (older core / bare dev).
        connect_kwargs.update(bus_connection(
            getattr(self, "credentials", None),
            getattr(self.cfg, "nats_url", None),
            getattr(self.cfg, "nats_token", None)))
        logger.info("joining NATS at %s as %s",
                    connect_kwargs.get("servers"),
                    connect_kwargs.get("user") or ("site token" if connect_kwargs.get("token") else "anonymous"))
        bus = self._bus_state()
        try:
            self._nc = await nats.connect(**connect_kwargs)
        except Exception as exc:
            bus.update(connected=False, last_error=f"{type(exc).__name__}: {exc}")
            raise
        subjects = self._nats_subjects()
        bus.update(connected=True, last_error=None, subjects=list(subjects))
        # A handler that blocks (a database write, an HTTP call) run on
        # this loop stalls the connection's own traffic with the server.
        # In a thread, awaited one at a time: same order, loop left free.
        # ONE thread of the app's own, the same for every message: the
        # shared pool would hand out a different one each time, and a
        # sqlite3 connection or thread-local state belongs to one thread.
        in_thread = bool(getattr(self.cfg, "handlers_in_thread", False)) and not (
            inspect.iscoroutinefunction(self._handle_raw))
        worker: ThreadPoolExecutor | None = None
        if in_thread:
            app_name = getattr(getattr(self, "manifest", None), "id", None) or type(self).__name__
            worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"{app_name}-handler")
        getter: asyncio.Future | None = None
        logger.info(
            "%s started: subject=%r",
            self.manifest.id if self.manifest else type(self).__name__,
            subjects[0] if len(subjects) == 1 else subjects,
        )
        subs: dict[str, Any] = {}
        self.__dict__["_live_subscriptions"] = {}
        try:
            # One queue, N subscriptions: every subject's messages are
            # funnelled through the same handler. In arrival order within
            # a subscription. Between two subscriptions the client hands
            # over whatever is waiting on one before it turns to the next,
            # so when several messages are waiting (the app is behind)
            # one subject's can come ahead of another's earlier ones.
            queue: asyncio.Queue = asyncio.Queue()
            await self._sync_subscriptions(subs, subjects, queue)
            next_check = time.monotonic() + SUBSCRIPTION_CHECK_S
            # stop() must end the loop on a quiet bus too, not at the
            # next message: wait for whichever comes first.
            stopped = asyncio.ensure_future(self._stop_event.wait())
            while True:
                if getter is None:
                    getter = asyncio.ensure_future(queue.get())
                await asyncio.wait({getter, stopped}, return_when=asyncio.FIRST_COMPLETED,
                                   timeout=max(0.0, next_check - time.monotonic()))
                if time.monotonic() >= next_check:
                    # What the app should be subscribed to can change while
                    # it runs (the cameras selected for it). Asked on a
                    # clock, not per message: on a busy bus and a quiet one.
                    next_check = time.monotonic() + SUBSCRIPTION_CHECK_S
                    await self._follow_subjects(subs, queue)
                if not getter.done():
                    if not stopped.done():
                        continue
                    getter.cancel()
                    break
                msg, getter = getter.result(), None
                bus["messages"] += 1
                bus["last_message_at"] = time.monotonic()
                # ``_handle_raw`` is sync on the stock archetypes, but
                # apps with async sinks (the home-assistant-relay's
                # publishers are awaitable) may override it as a
                # coroutine — await it so per-message ordering and
                # backpressure are preserved either way.
                if worker is not None:
                    result = await asyncio.get_running_loop().run_in_executor(
                        worker, lambda m=msg: self._handle_raw(m.data, subject=m.subject))
                else:
                    result = self._handle_raw(msg.data, subject=msg.subject)
                if inspect.isawaitable(result):
                    await result
                if once:
                    self.stop()
                if self._stop_event.is_set():
                    break
        finally:
            bus["connected"] = False
            # Nothing left pending when the loop is cancelled from outside.
            for pending in (locals().get("stopped"), getter):
                if pending is not None and not pending.done():
                    pending.cancel()
            if worker is not None:
                # wait=False: a handler still running must not hold up the
                # close of the bus connection; the thread ends with it.
                worker.shutdown(wait=False)
            for sub in list(subs.values()):
                try:
                    await sub.unsubscribe()
                except Exception:  # noqa: BLE001
                    pass
            try:
                await self._nc.drain()
            except Exception:
                try:
                    await self._nc.close()
                except Exception:
                    pass


__all__ = ["NatsSubscriberMixin"]
