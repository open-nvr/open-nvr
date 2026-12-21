# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0

"""``OpenNVR`` — the one object an app uses to talk to the platform.

Everything a vision app needs from core and from the AI layer, behind
one client that already knows the app's credential (``credentials.py``)
and therefore the app's camera roster::

    from opennvr_app_sdk import OpenNVR

    nvr = OpenNVR()                        # OPENNVR_URL + the app key
    for cam in nvr.cameras():              # the cameras assigned to this app
        jpeg = nvr.snapshot(cam)           # current frame
        caps = nvr.ai.capabilities()       # which adapters/tasks exist
        det = nvr.ai.infer("yolov8", jpeg, task="object_detection")
    nvr.state.set("last_plate", "KA01AB1234")   # survives restarts
    for seg in nvr.recordings(cam).list(): ...
    stats = nvr.timeline.plate_stats(days=7)
    mine = nvr.alerts.inbox(unacked=True)  # what the operator hasn't acked

Synchronous on purpose: most detectors are a loop, and the one async
archetype (``Detector``) can call these from ``asyncio.to_thread``.
Every method is a thin, typed wrapper over a core route on the app
platform door (``/api/v1/internal/app/*``, ``/internal/camera-agent/*``)
or KAI-C (``/api/v1/infer``, ``/api/v1/ai/capabilities``); nothing here
touches NATS, the database or files. Errors: reads return ``None`` /
``[]`` and log (the platform being briefly unreachable must not take an
app down); writes raise :class:`PlatformError` so a lost state write is
never silent.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Iterable
from urllib.parse import urlencode

import httpx

from .credentials import AppCredentials, kaic_key

logger = logging.getLogger("opennvr.app.client")

DEFAULT_TIMEOUT = 5.0


class PlatformError(RuntimeError):
    """A write (state, actions) the platform refused or could not take."""


def _camera_id(value) -> int:
    """``Camera`` / ``"cam3"`` / ``"cam-3"`` / ``3`` → ``3``."""
    if isinstance(value, Camera):
        return int(value.id)
    if isinstance(value, bool):
        raise ValueError("camera must be an id, a handle or a Camera")
    if isinstance(value, int):
        return value
    text = str(value).strip().lower()
    if text.startswith("cam-"):
        text = text[4:]
    elif text.startswith("cam"):
        text = text[3:]
    if not text.isdigit():
        raise ValueError(f"not a camera id or handle: {value!r}")
    return int(text)


@dataclass(frozen=True)
class Camera:
    """One camera in the app's roster (what core assigned to this app)."""

    id: int
    handle: str            # "cam3" — the bus / app-state key
    name: str
    role: str              # name; location; description — for prompts and UIs
    frame_url: str         # where the platform serves this camera's frames
    assignments: list[dict] = field(default_factory=list)
    raw: dict = field(default_factory=dict, compare=False, repr=False)

    def has_skill(self, skill: str) -> bool:
        return any(isinstance(a, dict) and a.get("skill") == skill for a in self.assignments)


@dataclass(frozen=True)
class Recording:
    start: str
    duration: float
    raw: dict = field(default_factory=dict, compare=False, repr=False)


# ── Response parsers shared with the async client (aio.py) ──────────


def parse_cameras(body: Any) -> list[Camera]:
    """``GET /internal/camera-agent/cameras`` → roster."""
    out: list[Camera] = []
    for row in (body or {}).get("cameras") or []:
        if not isinstance(row, dict):
            continue
        try:
            cid = int(row.get("open_nvr_camera_id") or _camera_id(row.get("camera_id")))
        except (TypeError, ValueError):
            continue
        out.append(Camera(
            id=cid, handle=str(row.get("camera_id") or f"cam{cid}"),
            name=str(row.get("name") or f"Camera {cid}"),
            role=str(row.get("role") or ""),
            frame_url=str(row.get("frame_url") or ""),
            assignments=list(row.get("assignments") or []), raw=row))
    return out


def parse_recordings(body: Any) -> list[Recording]:
    rows = (body or {}).get("recordings") or []
    return [Recording(start=str(r.get("start", "")),
                      duration=float(r.get("duration", 0) or 0), raw=r)
            for r in rows if isinstance(r, dict)]


def parse_state_items(body: Any) -> dict[str, Any]:
    return {r["key"]: r["value"] for r in (body or {}).get("items") or []}


def query_string(params: dict[str, Any]) -> str:
    """Query string, with a list value emitted as a REPEATED parameter.

    ``doseq=True`` is the whole point. Without it ``urlencode`` falls
    back to ``str()`` on a list and sends ``camera_id=%5B7%2C+8%5D`` —
    the Python repr, URL-encoded — which FastAPI rejects with a 422 that
    ``get_json`` then turns into ``None``, indistinguishable from the
    store being unreachable. Every repeatable parameter on the search
    route (``label``, ``camera_id``, ``attr``) goes through here, so
    getting this wrong silently disables filtering rather than failing.

    Strings are left alone: ``doseq`` special-cases ``str`` and
    ``bytes``, so the comma-joined parameters elsewhere in this client
    are unaffected.
    """
    clean = {k: v for k, v in params.items() if v is not None}
    return f"?{urlencode(clean, doseq=True)}" if clean else ""


class _Http:
    """The client's one HTTP session: base URL + the app's headers,
    re-read per request so a key issued after start-up is honoured."""

    def __init__(self, base: str, creds: AppCredentials, timeout: float) -> None:
        self.base = base.rstrip("/")
        self.creds = creds
        self.timeout = timeout
        self._client = httpx.Client(timeout=timeout, trust_env=False)

    def headers(self) -> dict[str, str]:
        return self.creds.headers()

    def get(self, path: str, **params) -> httpx.Response:
        return self._client.get(f"{self.base}{path}{query_string(params)}",
                                headers=self.headers())

    def get_json(self, path: str, **params) -> Any | None:
        try:
            r = self.get(path, **params)
        except Exception as exc:  # noqa: BLE001
            logger.warning("OpenNVR GET %s failed: %s", path, exc)
            return None
        if r.status_code >= 400:
            logger.warning("OpenNVR GET %s → HTTP %d", path, r.status_code)
            return None
        try:
            return r.json()
        except ValueError:
            return None

    def get_bytes(self, path: str, **params) -> bytes | None:
        try:
            r = self.get(path, **params)
        except Exception as exc:  # noqa: BLE001
            logger.warning("OpenNVR GET %s failed: %s", path, exc)
            return None
        return r.content if r.status_code == 200 else None

    def put_json(self, path: str, body: Any, **params) -> Any:
        url = f"{self.base}{path}{query_string(params)}"
        try:
            r = self._client.put(url, json=body, headers=self.headers())
        except Exception as exc:  # noqa: BLE001
            raise PlatformError(f"PUT {path} failed: {exc}") from exc
        if r.status_code >= 400:
            raise PlatformError(f"PUT {path} → HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    # Unlike ``get_json``, a failed write RAISES. A read that cannot be
    # served returns None and the caller decides; a write that did not
    # happen has no such reading — "the claim was not recorded" is not
    # a quieter version of "there was nothing to record", and an app
    # that swallowed it would believe it had written a name it had not.
    def post_json(self, path: str, body: Any, **params) -> Any:
        url = f"{self.base}{path}{query_string(params)}"
        try:
            r = self._client.post(url, json=body, headers=self.headers())
        except Exception as exc:  # noqa: BLE001
            raise PlatformError(f"POST {path} failed: {exc}") from exc
        if r.status_code >= 400:
            raise PlatformError(f"POST {path} → HTTP {r.status_code}: {r.text[:200]}")
        return r.json()


    def post_bytes(self, path: str, body: bytes, content_type: str,
                   **params) -> Any:
        url = f"{self.base}{path}{query_string(params)}"
        headers = {**self.headers(), "Content-Type": content_type}
        try:
            r = self._client.post(url, content=body, headers=headers)
        except Exception as exc:  # noqa: BLE001
            raise PlatformError(f"POST {path} failed: {exc}") from exc
        if r.status_code >= 400:
            raise PlatformError(f"POST {path} → HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    def delete(self, path: str, **params) -> Any:
        url = f"{self.base}{path}{query_string(params)}"
        try:
            r = self._client.delete(url, headers=self.headers())
        except Exception as exc:  # noqa: BLE001
            raise PlatformError(f"DELETE {path} failed: {exc}") from exc
        if r.status_code >= 400:
            raise PlatformError(f"DELETE {path} → HTTP {r.status_code}")
        return r.json()

    def close(self) -> None:
        self._client.close()


# ── Sub-APIs ────────────────────────────────────────────────────────


class RecordingsAPI:
    def __init__(self, http: _Http, camera_id: int) -> None:
        self._http = http
        self._cam = camera_id

    def list(self, start: datetime | str | None = None,
             end: datetime | str | None = None) -> list[Recording]:
        body = self._http.get_json(
            f"/api/v1/internal/app/recordings/{self._cam}",
            start=_iso(start), end=_iso(end))
        return parse_recordings(body)

    def url(self, start: datetime | str, duration: float) -> str | None:
        body = self._http.get_json(
            f"/api/v1/internal/app/recordings/{self._cam}/url",
            start=_iso(start), duration=duration)
        return (body or {}).get("url")

    def frame_at(self, at: datetime | str) -> bytes | None:
        """One JPEG out of the recording at a past instant."""
        return self._http.get_bytes(
            "/api/v1/internal/camera-agent/recordings/frame",
            camera_id=self._cam, at=_iso(at))


class TimelineAPI:
    """The events store: visits, plates, evidence photos."""

    def __init__(self, http: _Http) -> None:
        self._http = http

    def search(self, *, camera=None, label: str | None = None,
               plate: str | None = None, start=None, end=None,
               limit: int = 50,
               attrs: list[str] | None = None) -> list[dict] | None:
        """Visits overlapping [start, end), newest first. ``None`` when the
        store could not be reached (distinct from an empty window).

        ``attrs`` filters on what a skill SAID about the visit — "blue",
        "van", "hi-vis" — as opposed to what the detector classified it
        as. Repeatable and ANDed server-side.

        Bare values, not "kind:value". The colour kind is spelled
        ``colour``, so an exact ``color:blue`` matches nothing and looks
        precisely like "there were no blue cars" — which is the answer
        nobody wants to be wrong about.
        """
        body = self._http.get_json(
            "/api/v1/internal/camera-agent/events",
            camera_id=None if camera is None else _camera_id(camera),
            label=label, plate=plate, limit=limit,
            attr=[a.strip() for a in (attrs or []) if str(a).strip()],
            **{"from": _iso(start), "to": _iso(end)})
        return None if body is None else list(body.get("events") or [])

    def evidence(self, event_id: int, *, scene: bool = False) -> bytes | None:
        suffix = "scene-evidence" if scene else "evidence"
        return self._http.get_bytes(
            f"/api/v1/internal/camera-agent/events/{int(event_id)}/{suffix}")

    def plate_frame(self, event_id: int) -> bytes | None:
        """The frame this visit's plate was read from, or ``None``.

        The picture to show beside a plate. ``evidence()`` is the best
        view of the TRACK; when two vehicles follow each other closely
        one track can cover both, and its best view is then a different
        car from the one whose plate was read. This is the vehicle the
        number belongs to, at the moment it was read.

        ``None`` when the visit has no such frame (an older read, or one
        taken off the evidence frame itself) and when core could not be
        asked; fall back to ``evidence()``. A visit lists
        ``has_plate_frame`` in ``search()``.
        """
        return self._http.get_bytes(
            f"/api/v1/internal/camera-agent/events/{int(event_id)}/plate-frame")

    def plate_crop(self, event_id: int) -> bytes | None:
        """The plate rectangle cut out of ``plate_frame()``, or ``None``."""
        return self._http.get_bytes(
            f"/api/v1/internal/camera-agent/events/{int(event_id)}/plate-evidence")

    def find(self, text: str = "", *, label=None, camera=None,
             plate: str | None = None, attrs=None, start=None, end=None,
             limit: int = 25, skip: int = 0) -> dict | None:
        """Search the canonical store by WORDS, scoped to this app.

        ``search()`` above filters by label and time. This matches the
        caption and attribute text an enricher wrote — "red van" finds a
        visit nobody labelled "van" if a captioner said so — and returns
        what each skill claimed alongside each hit, plus a counted
        ``answer`` summarising the page.

        ``None`` means the store could not be reached, which is NOT the
        same as an empty result and must not be reported as "nothing
        matched". An app that conflates them tells an operator no red van
        came past when the truth is that nobody looked.
        """
        return self._http.get_json(
            "/api/v1/internal/app/search",
            text=text or "",
            label=[s for s in (label or []) if s] or None,
            camera_id=[_camera_id(c) for c in (camera or []) if c is not None] or None,
            plate=plate, attr=list(attrs or []) or None,
            limit=limit, skip=skip,
            **{"from": _iso(start), "to": _iso(end)})

    def plate_stats(self, days: int = 7) -> dict | None:
        return self._http.get_json("/api/v1/internal/app/plates/stats", days=days)

    def plate_summary(self, plate: str) -> dict | None:
        return self._http.get_json("/api/v1/internal/app/plates/summary", plate=plate)

    def plate_sessions(self, plate: str, *, in_cameras: Iterable = (),
                       out_cameras: Iterable = (), limit: int = 50) -> dict | None:
        return self._http.get_json(
            "/api/v1/internal/app/plates/sessions", plate=plate, limit=limit,
            in_cameras=",".join(str(_camera_id(c)) for c in in_cameras),
            out_cameras=",".join(str(_camera_id(c)) for c in out_cameras))

    def plates_inside(self, *, in_cameras: Iterable = (),
                      out_cameras: Iterable = (), hours: int = 24) -> dict | None:
        """Which vehicles are inside right now, and since when.

        ``{"inside": n, "plates": [...], "entries": [{plate, entered_at,
        camera_id}]}``. ``entries`` is what makes an overstay check
        possible without keeping a ledger: it carries the entry time,
        so "inside longer than N hours" is a subtraction rather than a
        record an app has to maintain across its own restarts.

        ``hours`` windows the answer so a missed exit read ages out
        instead of leaving a vehicle inside forever.

        ``None`` means core could not be reached — NOT "nobody is
        inside". An app that conflates them stops alerting on overstays
        during exactly the outage it should be noisiest about.
        """
        return self._http.get_json(
            "/api/v1/internal/app/plates/inside", hours=hours,
            in_cameras=",".join(str(_camera_id(c)) for c in in_cameras),
            out_cameras=",".join(str(_camera_id(c)) for c in out_cameras))


    def visit_at(self, camera, at, *, label: str | None = None,
                 tolerance_s: float = 5.0) -> dict | None:
        """Which visit was happening on this camera at this instant.

        ``{"event_id": int|None, "binding": "window"|"nearest"|None,
        "reason": str}``.

        This is how a frame-polling app attaches what it learns to a
        visit. It has a camera, some bytes and a moment; it has no
        ``event_id``, and before this there was nowhere for its
        conclusion to go — which is why smart-doorbell kept a parallel
        visit log and why ``face_id`` had no producer.

        ``binding`` is the honest part. ``window`` means a visit's own
        span contained the instant: a lookup made by the component that
        owns the span, not a guess. ``nearest`` means nothing contained
        it and the closest within tolerance was used, which IS a guess —
        an app that must not act on one checks this field. ``event_id``
        of ``None`` with reason ``ambiguous`` means two visits covered
        the instant and neither was chosen; write nothing.

        ``None`` for the whole call means core could not be reached,
        which is not the same as "no visit".
        """
        return self._http.get_json(
            "/api/v1/internal/app/visits/at", camera=_camera_id(camera),
            at=_iso(at), label=label, tolerance_s=tolerance_s)

    def add_claims(self, event_id: int, claims, *, binding: str = "direct",
                   ran_tasks=()) -> dict:
        """Attach what this app worked out to a visit.

        ``binding`` says how the subject was determined — pass back
        what :meth:`visit_at` returned, or ``"direct"`` if the
        ``event_id`` came with the event. It is recorded per claim, so
        a reader can exclude anything bound by a timestamp.

        Scoped: an app may only write to a camera it was given.
        """
        return self._http.post_json(
            "/api/v1/internal/app/visits/claims",
            {"event_id": int(event_id), "binding": binding,
             "claims": [dict(c) for c in claims],
             "ran_tasks": list(ran_tasks)})

class AlertsAPI:
    def __init__(self, http: _Http) -> None:
        self._http = http

    def inbox(self, *, unacked: bool = False, limit: int = 50,
              after_id: int | None = None) -> list[dict]:
        """The operator-inbox rows THIS app raised, newest first, with
        their acknowledgement state."""
        body = self._http.get_json("/api/v1/internal/app/alerts",
                                   unacked="true" if unacked else None,
                                   limit=limit, after_id=after_id)
        return list((body or {}).get("alerts") or [])


class StateAPI:
    """Durable per-app key/value in core — survives restarts and
    redeploys, unlike ``KeyedState``."""

    def __init__(self, http: _Http) -> None:
        self._http = http

    def get(self, key: str, default: Any = None) -> Any:
        body = self._http.get_json(f"/api/v1/internal/app/state/{key}")
        return default if body is None else body.get("value", default)

    def set(self, key: str, value: Any) -> None:
        self._http.put_json(f"/api/v1/internal/app/state/{key}", value)

    def delete(self, key: str) -> bool:
        return bool(self._http.delete(f"/api/v1/internal/app/state/{key}").get("deleted"))

    def items(self, prefix: str = "") -> dict[str, Any]:
        body = self._http.get_json("/api/v1/internal/app/state", prefix=prefix or None)
        return parse_state_items(body)


class AIAPI:
    """KAI-C: what adapters exist and running one on a frame."""

    def __init__(self, kaic_url: str | None, api_key: str | Callable[[], str | None] | None,
                 timeout: float, client_id: str) -> None:
        self._base = (kaic_url or "").rstrip("/")
        # A string, or a function asked on every call: the app's own key
        # replaces the site key once registration says KAI-C takes it.
        self._key_source = api_key
        self._timeout = timeout
        self._client_id = client_id
        self._kaic: dict[str, tuple[str | None, Any]] = {}

    @property
    def _key(self) -> str | None:
        src = self._key_source
        return src() if callable(src) else src

    def _client_for(self, adapter: str):
        if not self._base:
            raise PlatformError("KAI-C is not configured (KAIC_URL)")
        key = self._key
        cached = self._kaic.get(adapter)
        if cached is None or cached[0] != key:
            from .frame_app import KaiCClient

            client = KaiCClient(self._base, adapter, api_key=key,
                                timeout_seconds=self._timeout)
            self._kaic[adapter] = (key, client)
            return client
        return cached[1]

    def capabilities(self) -> dict | None:
        """KAI-C's ``/api/v1/ai/capabilities``: adapters, their tasks and
        health — so an app can check ``requires_tasks`` are really there."""
        if not self._base:
            return None
        headers = {"X-Internal-Api-Key": self._key} if self._key else {}
        try:
            r = httpx.get(f"{self._base}/api/v1/ai/capabilities", headers=headers,
                          timeout=self._timeout, trust_env=False)
        except Exception as exc:  # noqa: BLE001
            logger.warning("KAI-C capabilities failed: %s", exc)
            return None
        return r.json() if r.status_code == 200 else None

    def infer(self, adapter: str, jpeg: bytes, *, task: str,
              camera_id: str | None = None, params: dict | None = None,
              correlation_id: str | None = None) -> dict:
        """One HTTP inference call (§5.1 ``InferResponse``); raises
        ``KaiCError`` on transport failure or a non-200. Pass
        ``camera_id`` (a ``camN`` handle) whenever the frame belongs to
        a camera — it drives KAI-C's audit, budgets and bus subject."""
        return self._client_for(adapter).infer(
            jpeg, task=task,
            camera_id=None if camera_id is None else str(camera_id),
            params=params, correlation_id=correlation_id)

    def stream(self, adapter: str, *, camera_id: str, timeout: float | None = None):
        """A persistent WebSocket session for a camera (§6.1 handshake,
        per-frame ``send``): ``with nvr.ai.stream("yolov8", camera_id="cam1") as s:
        result = s.infer(jpeg)``. Needs the ``websockets`` package."""
        from .infer_stream import InferStream

        return InferStream(self._base, self._key, adapter=adapter,
                           camera_id=camera_id, client_id=self._client_id,
                           timeout=timeout or self._timeout)


# ── The client ──────────────────────────────────────────────────────


class FrameStreamUnavailable(PlatformError):
    """Core would not grant a stream for this camera."""


class VehiclesAPI:
    """A drone's or ROV's camera: where it went and what it saw where.

    Both reads return ``None`` when core could not be asked, which is
    not the same answer as a track with no poses or a window with no
    finds. Keep what you have on ``None``.
    """

    def __init__(self, http: _Http) -> None:
        self._http = http

    def track(self, camera, *, start: datetime | str | None = None,
              end: datetime | str | None = None,
              limit: int | None = None, newest: bool = False) -> dict | None:
        """The camera's poses over the window (default the last hour, at
        most 7 days), oldest first, under ``poses``, and what they add
        up to under ``summary``.

        ``truncated`` is true when the window held more poses than
        ``limit`` (at most 20,000): the answer is then the oldest of
        them, or the newest with ``newest=True``. Ask again for the part
        of the window not returned to read the rest."""
        return self._http.get_json(
            f"/api/v1/internal/app/vehicles/{_camera_id(camera)}/track",
            start=_iso(start), end=_iso(end), limit=limit,
            newest="true" if newest else None)

    def findings(self, camera, *, start: datetime | str | None = None,
                 end: datetime | str | None = None,
                 label: str | None = None, newest: bool = False) -> dict | None:
        """What the camera detected over the window, oldest first. Each
        finding has ``where`` (position, depth, heading from the nearest
        pose, or ``None`` when no pose was near enough in time) and
        ``has_evidence``; read the picture with
        ``timeline.evidence(event_id)``.

        ``truncated`` is true when the window held more finds than one
        answer holds: the answer is then the oldest of them, or the
        newest with ``newest=True``."""
        return self._http.get_json(
            f"/api/v1/internal/app/vehicles/{_camera_id(camera)}/findings",
            start=_iso(start), end=_iso(end), label=label,
            newest="true" if newest else None)


class OpenNVR:
    """See the module docstring. All arguments fall back to the
    environment the app overlays already set: ``OPENNVR_URL``,
    ``KAIC_URL`` / ``OPENNVR_KAIC_URL``, ``OPENNVR_INTERNAL_API_KEY``
    (bootstrap) and the app key from ``credentials.py``."""

    def __init__(self, url: str | None = None, *, token: str | None = None,
                 kaic_url: str | None = None, kaic_api_key: str | None = None,
                 timeout: float = DEFAULT_TIMEOUT, client_id: str = "opennvr-app") -> None:
        base = url or os.environ.get("OPENNVR_URL") or ""
        if not base:
            raise ValueError("OpenNVR(url=...) or OPENNVR_URL is required")
        self.credentials = AppCredentials(token)
        self._http = _Http(base, self.credentials, timeout)
        kaic = kaic_url or os.environ.get("KAIC_URL") or os.environ.get("OPENNVR_KAIC_URL")
        explicit_kaic = kaic_api_key or os.environ.get("KAIC_API_KEY")
        creds = self.credentials
        self.ai = AIAPI(kaic, lambda: kaic_key(creds, explicit_kaic), timeout, client_id)
        self.timeline = TimelineAPI(self._http)
        self.alerts = AlertsAPI(self._http)
        self.state = StateAPI(self._http)
        self.vehicles = VehiclesAPI(self._http)

    @property
    def url(self) -> str:
        return self._http.base

    # ── cameras ────────────────────────────────────────────────────

    def roster(self) -> list[Camera] | None:
        """The cameras picked for this app in its configuration.

        ``[]`` means core answered and nothing is picked: the app should
        do nothing. ``None`` means core could not be asked (unreachable,
        an error, a key it refused) — NOT the same answer. An app that
        treats ``None`` as "nothing picked" tears its work down on every
        core restart; one that treats ``[]`` as "keep going" never stops
        when an operator unpicks the last camera. Keep what you have on
        ``None``, stop on ``[]``.
        """
        body = self._http.get_json("/api/v1/internal/camera-agent/cameras")
        if not isinstance(body, dict):
            return None
        return parse_cameras(body)

    def cameras(self) -> list[Camera]:
        """The cameras picked for this app, or ``[]`` — which here means
        EITHER nothing is picked OR core could not be reached. Use
        :meth:`roster` wherever that difference changes what you do."""
        return self.roster() or []

    def camera(self, camera) -> Camera | None:
        want = _camera_id(camera)
        return next((c for c in self.cameras() if c.id == want), None)

    def snapshot(self, camera) -> bytes | None:
        """The camera's current frame as JPEG, or ``None``."""
        return self._http.get_bytes(
            f"/api/v1/internal/app/cameras/{_camera_id(camera)}/snapshot")

    def track_frame(self, camera, track=None) -> bytes | None:
        """The detector's picture of one tracked object on the camera
        (``track``, as the Tier-0 tracks name it), else the camera's newest
        decoded frame, as JPEG; ``None`` when there is neither. The picture
        to keep as evidence of what the detector saw."""
        params = {} if track is None else {"track": str(track)}
        return self._http.get_bytes(
            f"/api/v1/internal/app/cameras/{_camera_id(camera)}/track-frame", **params)

    def description(self, camera, *, max_age_s: float = 30.0,
                    prefer_store: bool = False) -> dict | None:
        """What is on this camera now, in words — the platform's one
        shared look, not a model call of the app's own.

        Returns core's answer: ``text``, ``source`` (``visit`` — the
        newest described visit; ``fresh`` — a look made within
        ``max_age_s``; or a new look), ``age_s``, ``observed_at``,
        ``attributes`` and ``model_called`` (whether this call cost an
        inference). ``None`` when core could not be asked, which is not
        "nothing there".

        A description younger than ``max_age_s`` is returned as it is;
        otherwise one look is made and shared by every asker that
        arrives while it runs, so several apps asking about one camera
        cost one inference. ``prefer_store=True`` lets the newest
        visit's caption answer first ("what was just seen") — that is
        one object's crop, not the whole frame. Ask on a trigger (a
        track appeared, a person asked), never on a timer: a quiet
        camera should cost nothing.
        """
        return self._http.get_json(
            f"/api/v1/internal/app/cameras/{_camera_id(camera)}/description",
            max_age_s=float(max_age_s), prefer_store="true" if prefer_store else "false")

    def stay_active(self, camera, until: datetime | None) -> dict:
        """Keep this camera's detector at full decode until ``until``.

        The detect-pipeline idles a quiet camera and wakes it on motion,
        which misses people who sit still (a classroom). Take a lease
        while the camera matters, renew it while it still does (core
        caps one at 12 hours), and pass ``None`` to release it early.
        Returns core's answer: ``camera_id`` and the ``until`` it kept.

        Raises :class:`PlatformError` when the lease was not taken —
        409 when this app holds no claim (pick or skill) on the camera.
        """
        return self._http.put_json(
            f"/api/v1/internal/app/cameras/{_camera_id(camera)}/stay-active",
            {"until": until.isoformat() if until is not None else None})

    def save_evidence(self, jpeg: bytes) -> str | None:
        """Store a JPEG for an alert to cite; returns its path.

        Put photos HERE, then pass the paths as ``Alert(images=...)``.
        An alert is a NATS message with a 1 MB ceiling, so a base64 crop
        inside the alert is not merely wasteful — past the ceiling the
        broker drops the publish and the alert never reaches anyone.

        ``None`` when the upload fails: an app must still be able to
        raise its alert without the picture.
        """
        if not jpeg:
            return None
        try:
            body = self._http.post_bytes("/api/v1/internal/app/evidence",
                                         jpeg, "image/jpeg")
        except PlatformError as exc:
            logger.warning("evidence upload failed: %s", exc)
            return None
        path = (body or {}).get("path")
        return str(path) if path else None

    def read_evidence(self, path: str) -> bytes | None:
        """The JPEG behind a path ``save_evidence`` returned.

        The other half of the pair: a photo an app stored used to be
        write-only to it, so a doorbell could upload a face crop and
        never show it again after a restart, and a relay could not
        attach the picture its own alert cited.

        ``None`` when it is gone — retention sweeps evidence, and an app
        that stored a crop last month should be told the picture has
        aged out rather than crash. Only the content-addressed paths
        ``save_evidence`` produces are readable: the path is a hash of
        the bytes, which is what makes it a capability rather than a way
        to browse the site's cameras.
        """
        if not path:
            return None
        return self._http.get_bytes(
            f"/api/v1/internal/app/evidence/{str(path).lstrip('/')}")

    def stream_grant(self, camera) -> dict | None:
        """Core's permission to read this camera's video, plus the URL.

        The token in it is scoped to this one camera's path and expires,
        so apps sharing a network cannot read each other's cameras.
        ``None`` when core will not or cannot grant it.
        """
        return self._http.get_json(
            f"/api/v1/internal/app/cameras/{_camera_id(camera)}/stream")

    def stream(self, camera, *, width: int = 640, fps: float = 10.0):
        """A live frame stream for one camera, started and self-renewing.

        For rules about a shape in TIME — a scan sweep, a fall, a queue
        forming — where a snapshot every few seconds has already missed
        it. Newest frame wins; a camera reboot reconnects on its own.

            with nvr.stream(cam) as video:
                for frame in video.frames():
                    ...

        The grant is re-fetched on every reconnect, so an expiring token
        renews itself rather than failing mid-session.
        """
        from .rtsp import RtspFrameStream

        def url_factory() -> str:
            grant = self.stream_grant(camera)
            if not grant or not grant.get("url"):
                raise FrameStreamUnavailable(
                    f"core granted no stream for camera {_camera_id(camera)}")
            return str(grant["url"])

        return RtspFrameStream(url_factory=url_factory, width=width, fps=fps,
                               name=f"cam{_camera_id(camera)}").start()

    def recordings(self, camera) -> RecordingsAPI:
        return RecordingsAPI(self._http, _camera_id(camera))

    # ── site ───────────────────────────────────────────────────────

    def site_mode(self) -> dict | None:
        """The site's arming state: ``{"mode", "changed_at", "changed_by",
        "modes"}``, or ``None`` when core cannot be asked.

        ``mode`` is ``"disarmed"``, ``"armed_home"`` or ``"armed_away"``
        (the full list rides along as ``modes``). Deployment-wide, not
        per camera: a doorbell that should stay quiet while the family
        is home, or a package watcher that only escalates when nobody
        is in, reads this rather than growing its own schedule knob.
        Read-only — arming is the operator's (and Home Assistant's) verb,
        never an app's. Treat ``None`` as "unknown", not "disarmed".
        """
        body = self._http.get_json("/api/v1/internal/app/site-mode")
        return body if isinstance(body, dict) else None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "OpenNVR":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)
