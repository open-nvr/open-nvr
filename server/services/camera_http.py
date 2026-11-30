# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""HTTP (and RTSP DESCRIBE) to cameras, direct or through their provider.

Most cameras are dialled at their address. A provider-owned camera
(core/camera_source.py: ``managed_by`` set, ``control_via_provider`` on) may
sit where core cannot reach it, a remote LAN say, and its provider can: so
every request core's camera code makes to it (ONVIF SOAP, PTZ, vendor
CGI/ISAPI, the capability probe, event PullPoint, an RTSP DESCRIBE) is sent
to the provider, which carries it and returns the answer. Core keeps all the
protocol logic (digest / WS-Security auth, parsing); the provider only moves
bytes, and only to its own cameras.

How a request finds its way: such a camera's control host is a synthetic,
never-resolvable name, ``c<camera>.<provider>.opennvr-provider.invalid``
(``control_host``). ``camera_http_client()`` is httpx with a transport that
sends requests for those names to the provider and everything else
directly, so the camera code needs no other change. Code that still builds
its own client fails to resolve the name: it never reaches the wrong device.

A device the provider found but that is no camera yet is reached the same
way, ``d<a>-<b>-<c>-<d>.<context>.<provider>.opennvr-provider.invalid``, so
core can probe it before it is added. The context is the provider's own
word for where the device is (one of its remote sites, say: the same
address can be a different device at each), passed back to it with the
request; the provider decides whether the device may be reached.

Core does not know a provider camera's real address: the provider does. A
request names the camera (or device), never an address of core's choosing;
the provider sends it to its own address for it. The request itself is
passed on unchanged (a Digest response is computed over its exact URL): an
RTSP request names a probed device by its own address, which core knows,
and a camera by its route name, which cameras accept.

Providers are found by core itself (``set_resolver``: services/pro_features.py),
at fixed addresses from core's own configuration, never at an address a
registration supplies. Calls to a provider carry a short-lived token signed
for that provider (``X-OpenNVR-Call``), never the site key.

Not carried: long-lived streaming responses (some vendors' event streams).
A request is one response, at most RESPONSE_MAX bytes, within REQUEST_MAX_S.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

ROUTE_SUFFIX = ".opennvr-provider.invalid"
_PROVIDER_RE = r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?"
_CAMERA_RE = re.compile(r"^c(\d+)\.(" + _PROVIDER_RE + r")" + re.escape(ROUTE_SUFFIX) + r"$")
_CONTEXT_RE = r"[a-z0-9]{1,20}"
_DEVICE_RE = re.compile(r"^d(\d{1,3})-(\d{1,3})-(\d{1,3})-(\d{1,3})\.(" + _CONTEXT_RE + r")\.("
                        + _PROVIDER_RE + r")" + re.escape(ROUTE_SUFFIX) + r"$")

REQUEST_BODY_MAX = 1 << 20  # 1 MiB
RESPONSE_MAX = 4 << 20  # 4 MiB
REQUEST_MAX_S = 20.0
#: On top of the camera's own timeout: the provider may first have to hand
#: the request on (a site's agent picks it up on its long poll).
PROVIDER_EXTRA_S = 30.0
RTSP_REQUEST_MAX = 8 << 10


# ── providers ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Provider:
    id: str
    base_url: str  # e.g. http://sites:9400 (core's own configuration)
    #: Fresh auth headers for each call (a short-lived signed token), for a
    #: purpose: "relay" (camera requests) or "events" (provider_events.py).
    headers: Callable[..., dict[str, str]] = field(default=lambda purpose="relay": {}, compare=False)


_providers: dict[str, Provider] = {}
_resolver: Callable[[str], Provider | None] | None = None


def set_resolver(fn: Callable[[str], Provider | None] | None) -> None:
    """How core finds a provider by id (services/pro_features.py)."""
    global _resolver
    _resolver = fn


def register_provider(provider_id: str, base_url: str,
                      headers: Callable[[], dict[str, str]] | None = None) -> None:
    """A fixed provider (tests, and nothing a provider supplies)."""
    if not re.fullmatch(_PROVIDER_RE, provider_id):
        raise ValueError(f"bad provider id {provider_id!r}")
    _providers[provider_id] = Provider(provider_id, base_url.rstrip("/"), headers or (lambda purpose="relay": {}))


def unregister_provider(provider_id: str) -> None:
    _providers.pop(provider_id, None)


def provider(provider_id: str) -> Provider | None:
    if provider_id in _providers:
        return _providers[provider_id]
    return _resolver(provider_id) if _resolver else None


# ── names ────────────────────────────────────────────────────────────────


def control_host(camera: Any) -> str:
    """The host core's camera code should use for this camera: the route
    name for a camera its provider carries, its own address otherwise."""
    from core.camera_source import has_control_route, is_provider_camera, is_publisher

    if is_publisher(camera) and is_provider_camera(camera) and has_control_route(camera):
        pid = str(camera.managed_by).lower()
        if re.fullmatch(_PROVIDER_RE, pid):
            return f"c{camera.id}.{pid}{ROUTE_SUFFIX}"
    return camera.ip_address


def device_host(provider_id: str, ip: str, context: str) -> str:
    """The route to a device a provider found, by its address on the
    provider's side and the provider's context for it."""
    if not re.fullmatch(_CONTEXT_RE, context or ""):
        raise ValueError(f"bad context {context!r}")
    return f"d{ip.replace('.', '-')}.{context}.{provider_id}{ROUTE_SUFFIX}"


def is_route(host: str | None) -> bool:
    return bool(host) and host.lower().endswith(ROUTE_SUFFIX)


@dataclass(frozen=True)
class Route:
    provider_id: str
    camera_id: int | None = None
    device: str | None = None
    context: str | None = None

    def target(self) -> dict[str, Any]:
        if self.camera_id is not None:
            return {"camera_id": self.camera_id}
        return {"device": self.device, "context": self.context}


def parse_route(host: str | None) -> Route | None:
    h = (host or "").lower()
    m = _CAMERA_RE.match(h)
    if m:
        return Route(m.group(2), camera_id=int(m.group(1)))
    m = _DEVICE_RE.match(h)
    if m:
        parts = [int(m.group(i)) for i in range(1, 5)]
        if any(p > 255 for p in parts):
            return None
        return Route(m.group(6), device=".".join(map(str, parts)), context=m.group(5))
    return None


def _camera_belongs(route: Route) -> bool:
    """A camera route leads somewhere only if that camera is (still) owned by
    that provider and carried by it."""
    if route.camera_id is None:
        return True  # a device: the provider checks it found it
    from core.camera_source import has_control_route
    from core.database import SessionLocal
    from models import Camera

    with SessionLocal() as db:
        cam = db.get(Camera, route.camera_id)
        return bool(cam is not None and cam.deleted_at is None
                    and str(cam.managed_by or "").lower() == route.provider_id
                    and has_control_route(cam))


# ── the call to the provider ─────────────────────────────────────────────


async def _call(prov: Provider, path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=timeout + PROVIDER_EXTRA_S) as client:
        r = await client.post(f"{prov.base_url}{path}", json=payload, headers=prov.headers())
    if r.status_code != 200:
        return {"error": f"provider answered {r.status_code}"}
    try:
        out = r.json()
    except ValueError:
        return {"error": "provider answered nonsense"}
    return out if isinstance(out, dict) else {"error": "provider answered nonsense"}


def _timeout_of(request: httpx.Request) -> float:
    t = (request.extensions or {}).get("timeout") or {}
    vals = [v for v in (t.get("read"), t.get("connect")) if isinstance(v, (int, float))]
    return min(max(vals) if vals else REQUEST_MAX_S, REQUEST_MAX_S)


class ProviderAwareTransport(httpx.AsyncBaseTransport):
    """Requests for a route name go to that route's provider; every other
    request goes out directly, as httpx would send it."""

    def __init__(self, verify: Any = True) -> None:
        self._direct = httpx.AsyncHTTPTransport(verify=verify)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not is_route(request.url.host):
            return await self._direct.handle_async_request(request)
        route = parse_route(request.url.host)
        prov = provider(route.provider_id) if route else None
        if route is None or prov is None or not _camera_belongs(route):
            raise httpx.ConnectError("no provider carries this camera", request=request)
        body = await request.aread()
        if len(body) > REQUEST_BODY_MAX:
            raise httpx.RequestError("request too large for the provider relay", request=request)
        headers: dict[str, list[str]] = {}
        for k, v in request.headers.multi_items():
            if k.lower() in ("host", "content-length", "connection", "transfer-encoding"):
                continue
            headers.setdefault(k, []).append(v)
        timeout = _timeout_of(request)
        url = request.url
        try:
            res = await _call(prov, "/_core/relay/http", {
                **route.target(),
                "method": request.method,
                "scheme": url.scheme,
                "port": url.port,
                "path": url.raw_path.decode("ascii", "replace"),
                "headers": headers,
                "body_b64": base64.b64encode(body).decode() if body else "",
                "timeout_s": timeout,
            }, timeout)
        except httpx.TimeoutException as e:
            raise httpx.ReadTimeout("the provider did not answer in time", request=request) from e
        except httpx.HTTPError as e:
            raise httpx.ConnectError(f"cannot reach the provider: {e}", request=request) from e
        if res.get("error"):
            raise httpx.ConnectError(f"via the provider: {res['error']}", request=request)
        content = base64.b64decode(res.get("body_b64") or "")
        if len(content) > RESPONSE_MAX:
            raise httpx.RequestError("response too large for the provider relay", request=request)
        out_headers = [
            (k, v) for k, vs in (res.get("headers") or {}).items()
            if k.lower() not in ("content-length", "transfer-encoding", "content-encoding", "connection")
            for v in (vs if isinstance(vs, list) else [vs])
        ]
        return httpx.Response(int(res.get("status") or 502), headers=out_headers, content=content,
                              request=request)

    async def aclose(self) -> None:
        await self._direct.aclose()


def camera_http_client(**kwargs: Any) -> httpx.AsyncClient:
    """``httpx.AsyncClient`` for talking to a camera: same arguments, plus
    provider cameras reached through their provider."""
    verify = kwargs.pop("verify", True)
    return httpx.AsyncClient(transport=ProviderAwareTransport(verify=verify), **kwargs)


async def rtsp_exchange(host: str, port: int, request: bytes, timeout: float = 6.0) -> bytes | None:
    """Send one RTSP request (DESCRIBE, ...) to a route's camera or device
    through its provider, unchanged; the answer's head (and SDP), or None."""
    route = parse_route(host)
    prov = provider(route.provider_id) if route else None
    if route is None or prov is None or len(request) > RTSP_REQUEST_MAX or not _camera_belongs(route):
        return None
    try:
        res = await _call(prov, "/_core/relay/rtsp", {
            **route.target(),
            "port": int(port),
            "body_b64": base64.b64encode(request).decode(),
            "timeout_s": timeout,
        }, timeout)
    except httpx.HTTPError:
        return None
    if res.get("error"):
        return None
    return base64.b64decode(res.get("body_b64") or "")
