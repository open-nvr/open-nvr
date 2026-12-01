# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0
"""What a paid app plugs in: a store, a verifier and a gate.

    from opennvr_app_sdk.licensing import FileTrialStore, Gate, make_verifier

    store = FileTrialStore("/data/licence.json")      # a lasting volume
    gate = Gate(store)
    verify = make_verifier("my-app", keys=MY_KEYS, store=store, gate=gate,
                           trial_terms={"days": 14, "limits": {"cameras": 4}})

    class MyApp(ContractApp):
        def verify_license(self, key, *, previous=None, server_id=None):
            return verify(key, previous=previous, server_id=server_id)

        def on_entitlement_update(self, entitlement):
            gate.update(entitlement)

        def on_frame(...):
            if not gate.allowed():
                return            # no licence: do no work

Core holds the licence key; the app never sees it outside ``verify``.
The gate follows core's verdict (every config poll) and the app's own
verify answers, and keeps the last one in the store, so a restart knows
it before the first poll and a trial stops at its end time, not at core's
next daily re-check.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ._core import CLOCK_SLACK, TrialStore, _parse_time, caps_problem, check

#: The gate writes the latest time it saw at most this often (it may be
#: asked on every frame).
_SEEN_WRITE_EVERY = timedelta(minutes=1)


class FileTrialStore:
    """A :class:`TrialStore` in one JSON file, written atomically. Put it on
    the app's lasting data volume: losing it is like a reinstall (core's
    record still stops a second trial)."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = os.fspath(path)
        self._lock = threading.Lock()
        self._data: dict[str, str] = {}
        try:
            with open(self.path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                self._data = {str(k): str(v) for k, v in loaded.items() if isinstance(v, str)}
        except (OSError, ValueError):
            self._data = {}

    def get(self, name: str) -> str | None:
        with self._lock:
            return self._data.get(name)

    def set(self, name: str, value: str) -> None:
        with self._lock:
            self._data[name] = value
            directory = os.path.dirname(self.path) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".licence-", dir=directory)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(self._data, fh, sort_keys=True)
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise


def _normalise(view: Mapping[str, Any]) -> dict[str, Any]:
    """Core's entitlement view (``status``) or a verify verdict (``valid``),
    as one shape."""
    valid = bool(view["valid"]) if "valid" in view else view.get("status") == "valid"
    limits = view.get("limits")
    return {
        "valid": valid,
        "plan": view.get("plan") or None,
        "expires_at": view.get("expires_at") or None,
        "message": str(view.get("message") or ""),
        "limits": dict(limits) if isinstance(limits, Mapping) else {},
    }


class Gate:
    """May the app work now? Fed with core's verdict
    (``on_entitlement_update``) and the app's own verify answers.

    No verdict yet means no: a new install waits for core's first answer,
    a few seconds after it starts. A verdict past its ``expires_at`` is no,
    by this machine's clock; a clock set back past the latest time seen is
    no too."""

    _KEY = "gate_verdict"

    def __init__(self, store: TrialStore, *, clock: Callable[[], datetime] | None = None) -> None:
        self._store = store
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        raw = store.get(self._KEY)
        try:
            self._verdict: dict[str, Any] | None = _normalise(json.loads(raw)) if raw else None
        except (ValueError, TypeError):
            self._verdict = None
        self._seen = _parse_time(store.get("latest_seen"))
        self._seen_written = self._seen

    def update(self, view: Mapping[str, Any] | None) -> None:
        """Take core's newest view of the licence, or a verify verdict."""
        if not isinstance(view, Mapping):
            return
        v = _normalise(view)
        with self._lock:
            if v == self._verdict:
                return
            self._verdict = v
        self._store.set(self._KEY, json.dumps(v, sort_keys=True))

    def _clock_ok(self, now: datetime) -> bool:
        with self._lock:
            if self._seen is not None and now < self._seen - CLOCK_SLACK:
                return False
            if self._seen is None or now > self._seen:
                self._seen = now
            due = self._seen_written is None or self._seen - self._seen_written >= _SEEN_WRITE_EVERY
            seen = self._seen
        if due:
            self._store.set("latest_seen", seen.isoformat())
            self._seen_written = seen
        return True

    def allowed(self, now: datetime | None = None) -> bool:
        now = now or self._clock()
        v = self._verdict
        if not v or not v["valid"]:
            return False
        if not self._clock_ok(now):
            return False
        until = _parse_time(v["expires_at"])
        return until is None or until > now

    def limit(self, name: str) -> int | None:
        """The licence's limit on ``name`` (e.g. "cameras"), or None when the
        licence sets none. Meaningful only while :meth:`allowed`."""
        v = self._verdict or {}
        n = (v.get("limits") or {}).get(name)
        return n if isinstance(n, int) and n >= 0 else None

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        """For the app's own pages: may it work, on what plan, until when,
        and how many days a trial has left."""
        now = now or self._clock()
        v = self._verdict or {}
        until = _parse_time(v.get("expires_at"))
        days_left = None
        if until is not None and v.get("plan") == "trial":
            days_left = max(0, -(-int((until - now).total_seconds()) // 86400))
        return {
            "allowed": self.allowed(now),
            "plan": v.get("plan"),
            "expires_at": v.get("expires_at"),
            "days_left": days_left,
            "message": v.get("message") or "",
            "limits": dict(v.get("limits") or {}),
        }


def make_verifier(feature: str, *, keys: Mapping[str, Ed25519PublicKey], store: TrialStore,
                  trial_terms: dict[str, Any] | None = None,
                  trial_keys: Mapping[str, Ed25519PublicKey] | None = None,
                  trial_caps: dict[str, Any] | None = None,
                  revoked: frozenset[str] = frozenset(),
                  gate: Gate | None = None,
                  clock: Callable[[], datetime] | None = None) -> Callable[..., dict[str, Any]]:
    """The function to answer ``verify_license`` with.

    ``feature`` is the name licences must list (your app id). ``keys`` are
    your public keys (OpenNVR's apps pass ``OPENNVR_KEYS``).
    ``trial_terms`` is the built-in trial (``{"days", "limits"}``), or None
    for none. ``trial_keys`` sign extended trials only, bounded by
    ``trial_caps``: both a length and limits, or this refuses to start."""
    if trial_keys:
        why = caps_problem(trial_caps)
        if why:
            raise ValueError(f"make_verifier: trial_keys given but {why}")
    if trial_terms is not None and int((trial_terms or {}).get("days") or 0) <= 0:
        raise ValueError("make_verifier: trial_terms needs days > 0 (or pass None for no trial)")
    keys = dict(keys)
    trial_keys = dict(trial_keys or {})
    now_fn = clock or (lambda: datetime.now(UTC))

    def verify(license_key: str, *, previous: dict[str, Any] | None = None,
               server_id: str | None = None) -> dict[str, Any]:
        v = check(license_key, feature=feature, keys=keys, store=store, trial_terms=trial_terms,
                  previous=previous, revoked=revoked, server_id=server_id, trial_keys=trial_keys,
                  trial_caps=trial_caps, now=now_fn())
        if gate is not None:
            gate.update(v)
        return v

    return verify
