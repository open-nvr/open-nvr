# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The feature gateway: core's own API paths for a feature a plugin provides.

A feature in core's table (services/pro_features.py) is shown by core's UI
and its API paths live here, in core: the browser and the feature's own
clients (a site agent, say) keep talking to this server only. When the
providing plugin is installed, enabled and licensed, a request is passed to
it; otherwise users get ``402`` with what it would take
(``{"pro_required": {...}}``, the UI's Pro panel) and public clients a
plain ``404``.

What is checked here, before anything reaches a plugin:

* the path: decoded once, and refused with ``..``, a backslash, an encoded
  slash or dot, or an empty segment, so ``/api/v1/site-agent/..%2Fsites``
  never becomes a user path without a login;
* a user path: a signed-in user with the prefix's permission. The user's
  own core token is NOT passed on: the plugin gets a short-lived signed
  user context instead (``X-OpenNVR-User``);
* headers: anything a client sent under ``X-OpenNVR-*``, ``X-Real-IP``,
  ``X-Forwarded-*`` or ``X-Internal-Api-Key`` is dropped and core's own are
  set;
* the body size, per path;
* how many forwarded requests may wait at once (agents' long polls).

The plugin is called at its address from core's table, with a call token
(``X-OpenNVR-Call``), never the site key. No database session is held
while a request is forwarded.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import unquote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from core.auth import get_current_active_user
from models import User

#: Forwarded requests waiting at once: public clients (most are agents'
#: ~25 s long polls) and signed-in users have budgets of their own, so a
#: flood on the public paths never locks the admins out.
MAX_PUBLIC_IN_FLIGHT = 2000
MAX_USER_IN_FLIGHT = 200
#: ...and per client address on the public paths (one site's agent holds a
#: long poll and a few short calls).
MAX_PUBLIC_PER_IP = 32
#: A request body that stops arriving for this long is cut off.
BODY_IDLE_S = 30.0
TIMEOUT = httpx.Timeout(connect=5.0, read=95.0, write=30.0, pool=5.0)
_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
        "transfer-encoding", "upgrade", "host", "content-length"}
_CLIENT_SPOOFABLE = re.compile(r"^(x-opennvr-|x-real-ip$|x-forwarded-|x-internal-api-key$|x-device-token$)", re.I)
#: Encoded characters a path must not carry: they could change the path or
#: its query once decoded again (/ . \ NUL # ? %).
_BAD_RAW = re.compile(r"%2[35ef]|%3f|%5c|%00", re.I)
#: What a plugin's answer may set, and nothing else: no cookies, no
#: script-capable content on core's origin.
_RESPONSE_HEADERS = {"content-type", "content-disposition", "cache-control", "etag", "last-modified",
                     "retry-after", "content-language"}
_SAFE_TYPES = ("application/json", "application/octet-stream", "text/plain", "image/")

_public_slots = asyncio.Semaphore(MAX_PUBLIC_IN_FLIGHT)
_user_slots = asyncio.Semaphore(MAX_USER_IN_FLIGHT)
_per_ip: dict[str, int] = {}
_client: httpx.AsyncClient | None = None

router = APIRouter(tags=["features"])


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        # The pool must hold every request the budgets allow (httpx's own
        # default is 100: past that, requests waited and failed).
        _client = httpx.AsyncClient(
            timeout=TIMEOUT, follow_redirects=False,
            limits=httpx.Limits(max_connections=MAX_PUBLIC_IN_FLIGHT + MAX_USER_IN_FLIGHT,
                                max_keepalive_connections=100))
    return _client


def clean_path(request: Request) -> str:
    """The request path, decoded once, or 400 for anything that could mean
    another path once someone decodes or normalises it again."""
    raw = request.scope.get("raw_path") or request.url.path.encode()
    raw_s = raw.decode("latin-1", "replace")
    path = unquote(raw_s)
    if _BAD_RAW.search(raw_s) or "\\" in path or "\x00" in path:
        raise HTTPException(status_code=400, detail="bad path")
    segments = path.split("/")[1:]
    if any(seg in ("", ".", "..") for seg in segments[:-1]) or segments[-1] in (".", ".."):
        raise HTTPException(status_code=400, detail="bad path")
    return path


def _forward_headers(request: Request, prefix) -> dict[str, str]:
    from core.client_ip import get_client_ip

    out: dict[str, str] = {}
    for k, v in request.headers.items():
        lk = k.lower()
        if lk in _HOP or _CLIENT_SPOOFABLE.match(lk) or lk == "cookie":
            continue
        if lk == "authorization":
            # Never the user's own core token: only the plugin's own
            # clients' credential, on a public path, by its prefix.
            bearer = v[7:].strip() if v.lower().startswith("bearer ") else ""
            if not (prefix.public and prefix.client_token_prefix and bearer.startswith(prefix.client_token_prefix)):
                continue
        out[k] = v
    ip = get_client_ip(request)
    out["X-Real-IP"] = ip
    out["X-Forwarded-For"] = ip
    out["X-Forwarded-Proto"] = request.url.scheme
    if request.headers.get("host"):
        out["X-Forwarded-Host"] = request.headers["host"]
    return out


class _TooLargeError(Exception):
    pass


async def _limited(request: Request, limit: int):
    """The request body as it arrives, cut off past ``limit`` bytes, or when
    it stops arriving for BODY_IDLE_S."""
    seen = 0
    stream = request.stream().__aiter__()
    while True:
        try:
            chunk = await asyncio.wait_for(stream.__anext__(), BODY_IDLE_S)
        except StopAsyncIteration:
            return
        seen += len(chunk)
        if seen > limit:
            raise _TooLargeError()
        if chunk:
            yield chunk


def _safe_response_headers(resp: httpx.Response) -> dict[str, str]:
    out = {k: v for k, v in resp.headers.items() if k.lower() in _RESPONSE_HEADERS}
    ctype = resp.headers.get("content-type", "").lower()
    if ctype and not ctype.startswith(_SAFE_TYPES):
        out["content-type"] = "application/octet-stream"
    out["X-Content-Type-Options"] = "nosniff"
    out["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return out


def _pro_required(view: dict[str, Any]) -> JSONResponse:
    return JSONResponse(status_code=402, content={"pro_required": view})


async def _forward(request: Request, feature, prefix, path: str, user: User | None) -> Any:
    from core.database import SessionLocal
    from services.app_user_context import (
        USER_CONTEXT_HEADER,
        USER_GRANT_HEADER,
        mint_call_token,
        mint_user_context,
        mint_user_grant,
    )
    from services.pro_features import feature_state, feature_view

    limit = feature.body_limit(path)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(status_code=413, detail="request too large")
    headers = _forward_headers(request, prefix)
    with SessionLocal() as db:
        state, row = feature_state(db, feature)
        if state != "ready":
            if prefix.public:
                raise HTTPException(status_code=404, detail="Not Found")
            return _pro_required(feature_view(db, feature))
        token = mint_call_token(row, purpose="gateway")
        if not token:
            raise HTTPException(status_code=404, detail="Not Found")
        headers["X-OpenNVR-Call"] = token
        if user is not None:
            ctx = mint_user_context(db, row, user, purpose="gateway")
            if not ctx:
                raise HTTPException(status_code=404, detail="Not Found")
            headers[USER_CONTEXT_HEADER] = ctx
            # What the plugin hands back to act for this user: signed with a
            # key only core has, so the plugin cannot make one up.
            headers[USER_GRANT_HEADER] = mint_user_grant(row, user)
    # Session closed: nothing of core's pool is held while the plugin answers.

    from core.client_ip import get_client_ip

    slots = _public_slots if prefix.public else _user_slots
    ip = get_client_ip(request) if prefix.public else ""
    if slots.locked() or (ip and _per_ip.get(ip, 0) >= MAX_PUBLIC_PER_IP):
        raise HTTPException(status_code=503, detail="busy, try again")
    await slots.acquire()
    if ip:
        _per_ip[ip] = _per_ip.get(ip, 0) + 1
    try:
        # Streamed as it arrives, not read whole first: the plugin sees the
        # client's own pace (an agent's uplink test is timed there), and a
        # large body is never held in core. Counted on the way: over the
        # limit, the request is cut off.
        has_body = request.method in ("POST", "PUT", "PATCH")
        upstream = _http().build_request(request.method, feature.base_url + path,
                                         params=request.query_params, headers=headers,
                                         content=_limited(request, limit) if has_body else None)
        resp = await _http().send(upstream, stream=True)
    except _TooLargeError as e:
        raise HTTPException(status_code=413, detail="request too large") from e
    except httpx.HTTPError as e:
        if isinstance(e.__cause__, _TooLargeError) or isinstance(e.__context__, _TooLargeError):
            raise HTTPException(status_code=413, detail="request too large") from e
        if prefix.public:
            raise HTTPException(status_code=502, detail="unavailable") from e
        raise HTTPException(status_code=502, detail=f"{feature.title or feature.id} is not answering") from e
    finally:
        # Whatever happened (an answer, an error, the client gone, a
        # cancellation): the wait is over. The answer's body is small and
        # streams on without holding a slot.
        slots.release()
        if ip:
            left = _per_ip.get(ip, 1) - 1
            if left > 0:
                _per_ip[ip] = left
            else:
                _per_ip.pop(ip, None)

    async def body_iter():
        # Decoded bytes: Content-Encoding is not passed on (a raw gzip body
        # without its header would reach the client as garbage).
        try:
            async for chunk in resp.aiter_bytes():
                yield chunk
        finally:
            await resp.aclose()

    # Closed again after the response, in case the body was never read (a
    # client gone before it started): aclose is idempotent.
    return StreamingResponse(body_iter(), status_code=resp.status_code, headers=_safe_response_headers(resp),
                             background=BackgroundTask(resp.aclose))


def _check_permission(user: User, prefix) -> None:
    from core.permissions import user_has_permission

    if user.is_superuser or not prefix.permission or user_has_permission(user, prefix.permission):
        return
    raise HTTPException(status_code=403, detail="Not allowed")


def _make_routes() -> None:
    from services.pro_features import FEATURES

    for feature in FEATURES.values():
        for prefix in feature.prefixes:
            if prefix.public:
                async def public_handler(request: Request, rest: str = "", _f=feature, _p=prefix):
                    path = clean_path(request)
                    return await _forward(request, _f, _p, path, None)

                handler = public_handler
            else:
                async def user_handler(request: Request, rest: str = "",
                                       user: User = Depends(get_current_active_user), _f=feature, _p=prefix):
                    path = clean_path(request)
                    _check_permission(user, _p)
                    return await _forward(request, _f, _p, path, user)

                handler = user_handler
            for route in (prefix.path, prefix.path + "/{rest:path}"):
                router.add_api_route(route, handler, methods=_METHODS, include_in_schema=False)


@router.get("/api/v1/features")
async def list_features(user: User = Depends(get_current_active_user)):
    """Every feature in core's table and whether it can run here: for the
    UI's Pro panel (what to install, licence state, trial) and the Cameras
    page (``running``: whether an installed plugin answers now)."""
    import asyncio

    from core.database import SessionLocal
    from services.pro_features import FEATURES, feature_view, is_running

    features = list(FEATURES.values())
    with SessionLocal() as db:
        views = [feature_view(db, f) for f in features]
    # No database session held while the plugins answer.
    checks = [is_running(f, _http()) if v["state"] != "not_installed" else None
              for f, v in zip(features, views, strict=True)]
    found = await asyncio.gather(*(c for c in checks if c is not None))
    it = iter(found)
    for v, c in zip(views, checks, strict=True):
        v["running"] = next(it) if c is not None else None
    return views


_make_routes()
