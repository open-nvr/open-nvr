# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0

"""``AsyncOpenNVR`` — the platform client for apps that live on an
event loop.

The sync :class:`~opennvr_app_sdk.OpenNVR` is right for a detector
loop. An app with a ``/ui`` page, a FastAPI/Starlette service, or a
voice/agent loop that must never block would have to push every
platform call through ``asyncio.to_thread`` — the OpenNVR Agent ended
up writing its own async clients instead. This module is the same
surface, ``await``-ed::

    from opennvr_app_sdk.aio import AsyncOpenNVR

    async with AsyncOpenNVR() as nvr:
        for cam in await nvr.cameras():
            jpeg = await nvr.snapshot(cam)
            det = await nvr.ai.infer("yolov8", jpeg, task="object_detection")
        await nvr.state.set("last_seen", {"cam1": 12.5})
        recent = await nvr.timeline.search(camera="cam1", limit=5)

Method names, arguments, return types and error behaviour are those
of the sync client — reads degrade to ``None`` / ``[]`` and log,
writes raise :class:`PlatformError` — and both share the same route
paths, request builders and response parsers (``client.py``,
``frame_app.build_infer_request``), so they cannot drift. The one
difference: ``ai.stream()`` (a blocking WebSocket session) has no
async form yet; use ``ai.infer()`` per frame from async code.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any, Callable, Iterable

import httpx

from .client import (
    DEFAULT_TIMEOUT, Camera, FrameStreamUnavailable, PlatformError, Recording,
    _camera_id, _iso, parse_cameras, parse_recordings, parse_state_items,
    query_string,
)
from .credentials import AppCredentials, kaic_key
from .frame_app import KaiCError, build_infer_request

logger = logging.getLogger("opennvr.app.client.aio")

__all__ = ["AsyncOpenNVR", "Camera", "Recording", "PlatformError"]


class _AsyncHttp:
    def __init__(self, base: str, creds: AppCredentials, timeout: float,
                 client: httpx.AsyncClient | None = None) -> None:
        self.base = base.rstrip("/")
        self.creds = creds
        self.timeout = timeout
        self._owns = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout, trust_env=False)

    def headers(self) -> dict[str, str]:
        return self.creds.headers()

    async def get(self, path: str, **params) -> httpx.Response:
        return await self._client.get(f"{self.base}{path}{query_string(params)}",
                                      headers=self.headers())

    async def get_json(self, path: str, **params) -> Any | None:
        try:
            r = await self.get(path, **params)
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

    async def get_bytes(self, path: str, **params) -> bytes | None:
        try:
            r = await self.get(path, **params)
        except Exception as exc:  # noqa: BLE001
            logger.warning("OpenNVR GET %s failed: %s", path, exc)
            return None
        return r.content if r.status_code == 200 else None

    async def put_json(self, path: str, body: Any, **params) -> Any:
        url = f"{self.base}{path}{query_string(params)}"
        try:
            r = await self._client.put(url, json=body, headers=self.headers())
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
    async def post_json(self, path: str, body: Any, **params) -> Any:
        url = f"{self.base}{path}{query_string(params)}"
        try:
            r = await self._client.post(url, json=body, headers=self.headers())
        except Exception as exc:  # noqa: BLE001
            raise PlatformError(f"POST {path} failed: {exc}") from exc
        if r.status_code >= 400:
            raise PlatformError(f"POST {path} → HTTP {r.status_code}: {r.text[:200]}")
        return r.json()


    async def post_bytes(self, path: str, body: bytes, content_type: str,
                         **params) -> Any:
        url = f"{self.base}{path}{query_string(params)}"
        headers = {**self.headers(), "Content-Type": content_type}
        try:
            r = await self._client.post(url, content=body, headers=headers)
        except Exception as exc:  # noqa: BLE001
            raise PlatformError(f"POST {path} failed: {exc}") from exc
        if r.status_code >= 400:
            raise PlatformError(f"POST {path} → HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    async def delete(self, path: str, **params) -> Any:
        url = f"{self.base}{path}{query_string(params)}"
        try:
            r = await self._client.delete(url, headers=self.headers())
        except Exception as exc:  # noqa: BLE001
            raise PlatformError(f"DELETE {path} failed: {exc}") from exc
        if r.status_code >= 400:
            raise PlatformError(f"DELETE {path} → HTTP {r.status_code}")
        return r.json()

    async def aclose(self) -> None:
        if self._owns:
            await self._client.aclose()


# ── Sub-APIs ────────────────────────────────────────────────────────


class AsyncRecordingsAPI:
    def __init__(self, http: _AsyncHttp, camera_id: int) -> None:
        self._http = http
        self._cam = camera_id

    async def list(self, start: datetime | str | None = None,
                   end: datetime | str | None = None) -> list[Recording]:
        return parse_recordings(await self._http.get_json(
            f"/api/v1/internal/app/recordings/{self._cam}",
            start=_iso(start), end=_iso(end)))

    async def url(self, start: datetime | str, duration: float) -> str | None:
        body = await self._http.get_json(
            f"/api/v1/internal/app/recordings/{self._cam}/url",
            start=_iso(start), duration=duration)
        return (body or {}).get("url")

    async def frame_at(self, at: datetime | str) -> bytes | None:
        return await self._http.get_bytes(
            "/api/v1/internal/camera-agent/recordings/frame",
            camera_id=self._cam, at=_iso(at))


class AsyncTimelineAPI:
    def __init__(self, http: _AsyncHttp) -> None:
        self._http = http

    async def search(self, *, camera=None, label: str | None = None,
                     plate: str | None = None, start=None, end=None,
                     limit: int = 50,
                     attrs: list[str] | None = None) -> list[dict] | None:
        # Kept in step with the sync EventsClient.search on purpose — an
        # app that switches clients must not silently lose a filter.
        # Bare values ("blue"), not "kind:value": the colour kind is
        # spelled `colour`, and an exact `color:blue` finds nothing while
        # looking exactly like "there were no blue cars".
        body = await self._http.get_json(
            "/api/v1/internal/camera-agent/events",
            camera_id=None if camera is None else _camera_id(camera),
            label=label, plate=plate, limit=limit,
            attr=[a.strip() for a in (attrs or []) if str(a).strip()],
            **{"from": _iso(start), "to": _iso(end)})
        return None if body is None else list(body.get("events") or [])

    async def evidence(self, event_id: int, *, scene: bool = False) -> bytes | None:
        suffix = "scene-evidence" if scene else "evidence"
        return await self._http.get_bytes(
            f"/api/v1/internal/camera-agent/events/{int(event_id)}/{suffix}")

    async def plate_frame(self, event_id: int) -> bytes | None:
        """Async twin of ``TimelineAPI.plate_frame``."""
        return await self._http.get_bytes(
            f"/api/v1/internal/camera-agent/events/{int(event_id)}/plate-frame")

    async def plate_crop(self, event_id: int) -> bytes | None:
        """The plate rectangle cut out of ``plate_frame()``, or ``None``."""
        return await self._http.get_bytes(
            f"/api/v1/internal/camera-agent/events/{int(event_id)}/plate-evidence")

    async def find(self, text: str = "", *, label=None, camera=None,
                   plate: str | None = None, attrs=None, start=None, end=None,
                   limit: int = 25, skip: int = 0) -> dict | None:
        """Search the canonical store by WORDS, scoped to this app.

        ``None`` means the store could not be reached, which is NOT the
        same as an empty result — see the sync twin for why that
        distinction is load-bearing.
        """
        return await self._http.get_json(
            "/api/v1/internal/app/search",
            text=text or "",
            label=[s for s in (label or []) if s] or None,
            camera_id=[_camera_id(c) for c in (camera or []) if c is not None] or None,
            plate=plate, attr=list(attrs or []) or None,
            limit=limit, skip=skip,
            **{"from": _iso(start), "to": _iso(end)})

    async def plate_stats(self, days: int = 7) -> dict | None:
        return await self._http.get_json("/api/v1/internal/app/plates/stats", days=days)

    async def plate_summary(self, plate: str) -> dict | None:
        return await self._http.get_json("/api/v1/internal/app/plates/summary", plate=plate)

    async def plate_sessions(self, plate: str, *, in_cameras: Iterable = (),
                             out_cameras: Iterable = (), limit: int = 50) -> dict | None:
        return await self._http.get_json(
            "/api/v1/internal/app/plates/sessions", plate=plate, limit=limit,
            in_cameras=",".join(str(_camera_id(c)) for c in in_cameras),
            out_cameras=",".join(str(_camera_id(c)) for c in out_cameras))

    async def plates_inside(self, *, in_cameras: Iterable = (),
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
        return await self._http.get_json(
            "/api/v1/internal/app/plates/inside", hours=hours,
            in_cameras=",".join(str(_camera_id(c)) for c in in_cameras),
            out_cameras=",".join(str(_camera_id(c)) for c in out_cameras))


    async def visit_at(self, camera, at, *, label: str | None = None,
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
        return await self._http.get_json(
            "/api/v1/internal/app/visits/at", camera=_camera_id(camera),
            at=_iso(at), label=label, tolerance_s=tolerance_s)

    async def add_claims(self, event_id: int, claims, *, binding: str = "direct",
                         ran_tasks=()) -> dict:
        """Attach what this app worked out to a visit.

        ``binding`` says how the subject was determined — pass back
        what :meth:`visit_at` returned, or ``"direct"`` if the
        ``event_id`` came with the event. It is recorded per claim, so
        a reader can exclude anything bound by a timestamp.

        Scoped: an app may only write to a camera it was given.
        """
        return await self._http.post_json(
            "/api/v1/internal/app/visits/claims",
            {"event_id": int(event_id), "binding": binding,
             "claims": [dict(c) for c in claims],
             "ran_tasks": list(ran_tasks)})

class AsyncAlertsAPI:
    def __init__(self, http: _AsyncHttp) -> None:
        self._http = http

    async def inbox(self, *, unacked: bool = False, limit: int = 50,
                    after_id: int | None = None) -> list[dict]:
        body = await self._http.get_json("/api/v1/internal/app/alerts",
                                         unacked="true" if unacked else None,
                                         limit=limit, after_id=after_id)
        return list((body or {}).get("alerts") or [])


class AsyncStateAPI:
    def __init__(self, http: _AsyncHttp) -> None:
        self._http = http

    async def get(self, key: str, default: Any = None) -> Any:
        body = await self._http.get_json(f"/api/v1/internal/app/state/{key}")
        return default if body is None else body.get("value", default)

    async def set(self, key: str, value: Any) -> None:
        await self._http.put_json(f"/api/v1/internal/app/state/{key}", value)

    async def delete(self, key: str) -> bool:
        body = await self._http.delete(f"/api/v1/internal/app/state/{key}")
        return bool(body.get("deleted"))

    async def items(self, prefix: str = "") -> dict[str, Any]:
        return parse_state_items(await self._http.get_json(
            "/api/v1/internal/app/state", prefix=prefix or None))


class AsyncAIAPI:
    """KAI-C: adapters that exist, and running one on a frame."""

    def __init__(self, kaic_url: str | None, api_key: str | Callable[[], str | None] | None,
                 timeout: float, client: httpx.AsyncClient | None = None,
                 client_id: str = "opennvr-app") -> None:
        self._base = (kaic_url or "").rstrip("/")
        # A string, or a function asked on every call (see AIAPI).
        self._key_source = api_key
        self._timeout = timeout
        self._client_id = client_id
        self._owns = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout, trust_env=False)

    @property
    def _key(self) -> str | None:
        src = self._key_source
        return src() if callable(src) else src

    async def capabilities(self) -> dict | None:
        if not self._base:
            return None
        headers = {"X-Internal-Api-Key": self._key} if self._key else {}
        try:
            r = await self._client.get(f"{self._base}/api/v1/ai/capabilities",
                                       headers=headers)
        except Exception as exc:  # noqa: BLE001
            logger.warning("KAI-C capabilities failed: %s", exc)
            return None
        return r.json() if r.status_code == 200 else None

    async def infer(self, adapter: str, jpeg: bytes, *, task: str,
                    camera_id: str | None = None, params: dict | None = None,
                    correlation_id: str | None = None) -> dict:
        """One inference call; raises :class:`KaiCError` on transport
        failure or a non-200, exactly like the sync client."""
        if not self._base:
            raise PlatformError("KAI-C is not configured (KAIC_URL)")
        url, headers, body = build_infer_request(
            self._base, adapter, jpeg, task=task, api_key=self._key,
            camera_id=None if camera_id is None else str(camera_id),
            params=params, correlation_id=correlation_id)
        try:
            r = await self._client.post(url, json=body, headers=headers)
        except Exception as exc:  # noqa: BLE001
            raise KaiCError(f"KAI-C unreachable at {url}: {exc}") from exc
        if r.status_code != 200:
            raise KaiCError(f"KAI-C returned HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    def stream(self, adapter: str, *, camera_id: str, timeout: float | None = None):
        """A persistent WebSocket session for a camera, awaited:
        ``async with nvr.ai.stream("yolov8", camera_id="cam1") as s:
        result = await s.infer(jpeg)``."""
        from .infer_stream import AsyncInferStream

        if not self._base:
            raise PlatformError("KAI-C is not configured (KAIC_URL)")
        return AsyncInferStream(self._base, self._key, adapter=adapter,
                                camera_id=camera_id, client_id=self._client_id,
                                timeout=timeout or self._timeout)

    async def aclose(self) -> None:
        if self._owns:
            await self._client.aclose()


# ── The client ──────────────────────────────────────────────────────


class AsyncVehiclesAPI:
    """A drone's or ROV's camera: where it went and what it saw where.

    Both reads return ``None`` when core could not be asked, which is
    not the same answer as a track with no poses or a window with no
    finds. Keep what you have on ``None``.
    """

    def __init__(self, http: _AsyncHttp) -> None:
        self._http = http

    async def track(self, camera, *, start: datetime | str | None = None,
              end: datetime | str | None = None,
              limit: int | None = None, newest: bool = False) -> dict | None:
        """The camera's poses over the window (default the last hour, at
        most 7 days), oldest first, under ``poses``, and what they add
        up to under ``summary``.

        ``truncated`` is true when the window held more poses than
        ``limit`` (at most 20,000): the answer is then the oldest of
        them, or the newest with ``newest=True``. Ask again for the part
        of the window not returned to read the rest."""
        return await self._http.get_json(
            f"/api/v1/internal/app/vehicles/{_camera_id(camera)}/track",
            start=_iso(start), end=_iso(end), limit=limit,
            newest="true" if newest else None)

    async def findings(self, camera, *, start: datetime | str | None = None,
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
        return await self._http.get_json(
            f"/api/v1/internal/app/vehicles/{_camera_id(camera)}/findings",
            start=_iso(start), end=_iso(end), label=label,
            newest="true" if newest else None)


class AsyncOpenNVR:
    """The async twin of :class:`opennvr_app_sdk.OpenNVR`; same
    arguments and environment fallbacks. Pass ``http_client`` to share
    one ``httpx.AsyncClient`` (a FastAPI app's lifespan pool, a test
    transport); the client then does not close it."""

    def __init__(self, url: str | None = None, *, token: str | None = None,
                 kaic_url: str | None = None, kaic_api_key: str | None = None,
                 timeout: float = DEFAULT_TIMEOUT,
                 http_client: httpx.AsyncClient | None = None,
                 client_id: str = "opennvr-app") -> None:
        base = url or os.environ.get("OPENNVR_URL") or ""
        if not base:
            raise ValueError("AsyncOpenNVR(url=...) or OPENNVR_URL is required")
        self.credentials = AppCredentials(token)
        self._http = _AsyncHttp(base, self.credentials, timeout, http_client)
        kaic = kaic_url or os.environ.get("KAIC_URL") or os.environ.get("OPENNVR_KAIC_URL")
        explicit_kaic = kaic_api_key or os.environ.get("KAIC_API_KEY")
        creds = self.credentials
        self.ai = AsyncAIAPI(kaic, lambda: kaic_key(creds, explicit_kaic),
                             timeout, http_client, client_id)
        self.timeline = AsyncTimelineAPI(self._http)
        self.alerts = AsyncAlertsAPI(self._http)
        self.state = AsyncStateAPI(self._http)
        self.vehicles = AsyncVehiclesAPI(self._http)

    @property
    def url(self) -> str:
        return self._http.base

    async def roster(self) -> list[Camera] | None:
        """Picked cameras; ``[]`` = nothing picked, ``None`` = core could
        not be asked. See :meth:`opennvr_app_sdk.client.OpenNVR.roster`."""
        body = await self._http.get_json("/api/v1/internal/camera-agent/cameras")
        if not isinstance(body, dict):
            return None
        return parse_cameras(body)

    async def cameras(self) -> list[Camera]:
        return (await self.roster()) or []

    async def camera(self, camera) -> Camera | None:
        want = _camera_id(camera)
        return next((c for c in await self.cameras() if c.id == want), None)

    async def snapshot(self, camera) -> bytes | None:
        return await self._http.get_bytes(
            f"/api/v1/internal/app/cameras/{_camera_id(camera)}/snapshot")

    async def track_frame(self, camera, track=None) -> bytes | None:
        """The detector's picture of one tracked object on the camera
        (``track``, as the Tier-0 tracks name it), else the camera's newest
        decoded frame, as JPEG; ``None`` when there is neither. The picture
        to keep as evidence of what the detector saw."""
        params = {} if track is None else {"track": str(track)}
        return await self._http.get_bytes(
            f"/api/v1/internal/app/cameras/{_camera_id(camera)}/track-frame", **params)

    async def description(self, camera, *, max_age_s: float = 30.0,
                          prefer_store: bool = False) -> dict | None:
        """What is on this camera now, in words, from the platform's one
        shared look (see :meth:`OpenNVR.description`)."""
        return await self._http.get_json(
            f"/api/v1/internal/app/cameras/{_camera_id(camera)}/description",
            max_age_s=float(max_age_s), prefer_store="true" if prefer_store else "false")

    async def stay_active(self, camera, until: datetime | None) -> dict:
        """Keep this camera's detector at full decode until ``until``;
        ``None`` releases it (see :meth:`OpenNVR.stay_active`)."""
        return await self._http.put_json(
            f"/api/v1/internal/app/cameras/{_camera_id(camera)}/stay-active",
            {"until": until.isoformat() if until is not None else None})

    async def save_evidence(self, jpeg: bytes) -> str | None:
        """Store a JPEG for an alert to cite; returns its path.

        Photos go here, not into the alert: an alert is a NATS message
        with a 1 MB ceiling, and past it the broker drops the publish —
        the alarm is never seen at all. ``None`` when the upload fails,
        because an app must still be able to raise its alert.
        """
        if not jpeg:
            return None
        try:
            body = await self._http.post_bytes(
                "/api/v1/internal/app/evidence", jpeg, "image/jpeg")
        except PlatformError as exc:
            logger.warning("evidence upload failed: %s", exc)
            return None
        path = (body or {}).get("path")
        return str(path) if path else None

    async def read_evidence(self, path: str) -> bytes | None:
        """The JPEG behind a path ``save_evidence`` returned.

        ``None`` when it is gone: retention sweeps evidence, and an app
        that stored a crop last month should be told the picture has
        aged out rather than crash. Only the content-addressed paths
        ``save_evidence`` produces are readable — the path is a hash of
        the bytes, which is what makes it a capability rather than a way
        to browse the site's cameras.
        """
        if not path:
            return None
        return await self._http.get_bytes(
            f"/api/v1/internal/app/evidence/{str(path).lstrip('/')}")

    async def stream_grant(self, camera) -> dict | None:
        """Core's permission to read this camera's video, plus the URL.

        Scoped to this one camera's path and short-lived, so apps on a
        shared network cannot read each other's cameras.
        """
        return await self._http.get_json(
            f"/api/v1/internal/app/cameras/{_camera_id(camera)}/stream")

    def stream(self, camera, *, width: int = 640, fps: float = 10.0):
        """A live frame stream for one camera, started and self-renewing.

        Deliberately NOT a coroutine: the decoder is a background thread
        feeding a newest-frame slot, so there is nothing to await. Awaiting
        frames would only add the queue this design exists to avoid.
        """
        from .rtsp import RtspFrameStream

        cam_id = _camera_id(camera)
        base_headers = self._http.headers
        base_url = self._http.base

        def url_factory() -> str:
            # Sync fetch on the decoder thread: this runs at reconnect
            # time, not per frame, and the stream thread is not the
            # event loop.
            import httpx

            r = httpx.get(
                f"{base_url}/api/v1/internal/app/cameras/{cam_id}/stream",
                headers=base_headers(), timeout=10.0)
            if r.status_code >= 400:
                raise FrameStreamUnavailable(
                    f"core granted no stream for camera {cam_id} "
                    f"(HTTP {r.status_code})")
            url = (r.json() or {}).get("url")
            if not url:
                raise FrameStreamUnavailable(
                    f"core granted no stream for camera {cam_id}")
            return str(url)

        return RtspFrameStream(url_factory=url_factory, width=width, fps=fps,
                               name=f"cam{cam_id}").start()

    def recordings(self, camera) -> AsyncRecordingsAPI:
        return AsyncRecordingsAPI(self._http, _camera_id(camera))

    async def site_mode(self) -> dict | None:
        """The site's arming state, or ``None`` when core cannot be asked.
        Read-only; see :meth:`opennvr_app_sdk.client.OpenNVR.site_mode`."""
        body = await self._http.get_json("/api/v1/internal/app/site-mode")
        return body if isinstance(body, dict) else None

    async def aclose(self) -> None:
        await self._http.aclose()
        await self.ai.aclose()

    async def __aenter__(self) -> "AsyncOpenNVR":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()
