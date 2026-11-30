# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Probing devices a provider found, before they are cameras.

A provider (an installed plugin, services/pro_features.py) can reach
devices core cannot, a remote LAN say. It asks core to probe some of them
with the user and password an admin typed once; core does it with its own
ONVIF and RTSP code, every request going through the provider
(services/camera_http.py device routes), so no camera protocol code lives
in the provider. For each device:

1. ONVIF (services/onvif_digest_service.py: Digest, or WS-Security): the
   device's name and model, its channels (one for a camera, one per channel
   for an NVR), each channel's main and sub stream, and a snapshot to show.
2. Without ONVIF: the usual vendor RTSP paths (Hikvision/Uniview, Dahua/CP
   Plus), each tried with a DESCRIBE until one answers 200.

The provider decides which devices may be reached (it only carries
requests to devices it found itself), and only the asked ones get the
password. Every probe is audited with the number of devices the password
was sent to.

The result for each device is one of ``ok`` (with its channels),
``wrong_password``, ``no_stream_found`` or ``unreachable``; nothing is saved
until the cameras are added.
"""

from __future__ import annotations

import asyncio
import base64
import html
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from fastapi import HTTPException

from services import camera_http, onvif_digest_service as ods

#: Devices probed at once, and the time one may take.
PROBE_PARALLEL = 8
PROBE_DEVICE_S = 25.0
#: A preview larger than this is not shown.
SNAPSHOT_MAX = 400_000


def strip_credentials(url: str | None) -> str | None:
    """A stream URL without user:password (they go in the camera's fields)."""
    if not url:
        return None
    u = urlsplit(html.unescape(url))
    host = u.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = host + (f":{u.port}" if u.port else "")
    return urlunsplit((u.scheme, netloc, u.path, u.query, u.fragment))


def _on_lan(url: str | None, lan_ip: str) -> str | None:
    """A stream URL with the device's own address (never a route name)."""
    url = strip_credentials(url)
    if not url:
        return None
    u = urlsplit(url)
    if camera_http.is_route(u.hostname):
        netloc = lan_ip + (f":{u.port}" if u.port else "")
        url = urlunsplit((u.scheme, netloc, u.path, u.query, u.fragment))
    return url


async def _snapshot(host: str, username: str, password: str, port: int, scheme: str,
                    profile_token: str) -> str | None:
    """A JPEG from the device (ONVIF GetSnapshotUri), base64, or None."""
    import httpx

    try:
        uri = await ods.get_snapshot_uri_digest(host, username, password, profile_token, port, scheme)
    except Exception:  # a camera without snapshots shows no preview
        return None
    if not uri:
        return None
    uri = ods.route_xaddr(html.unescape(uri), host)
    try:
        async with camera_http.camera_http_client(timeout=10.0, verify=False) as client:
            r = await client.get(uri, auth=httpx.DigestAuth(username, password))
            if r.status_code == 401:
                return None
    except Exception:
        return None
    ctype = r.headers.get("content-type", "")
    if r.status_code != 200 or not ctype.startswith("image/") or len(r.content) > SNAPSHOT_MAX:
        return None
    return base64.b64encode(r.content).decode()


async def _probe_onvif(provider_id: str, context: str, ip: str, username: str,
                      password: str) -> dict[str, Any] | None:
    host = camera_http.device_host(provider_id, ip, context)
    try:
        info = await ods.connect_and_get_profiles(host, username, password)
    except HTTPException as e:
        if e.status_code == 401:
            return {"status": "wrong_password", "detail": "The camera refused this user and password."}
        return None
    except Exception:
        return None
    dev = info.get("device_info") or {}
    channels = []
    for ch in info.get("channels") or []:
        main, sub = ch.get("main"), ch.get("sub")
        if not main or not main.get("stream_uri"):
            continue
        snap = None
        if len(channels) < 4:  # previews for the first few channels of an NVR
            snap = await _snapshot(host, username, password, info.get("port", 80),
                                   info.get("scheme", "http"), main["token"])
        channels.append({
            "index": ch.get("index"),
            "name": ch.get("name"),
            "main_url": _on_lan(main.get("stream_uri"), ip),
            "sub_url": _on_lan(sub.get("stream_uri"), ip) if sub else None,
            "width": main.get("width"),
            "height": main.get("height"),
            "snapshot_b64": snap,
        })
    if not channels:
        return {"status": "no_stream_found", "detail": "The camera answered ONVIF but offered no stream.",
                "manufacturer": dev.get("manufacturer"), "model": dev.get("model")}
    return {"status": "ok", "via": "onvif", "manufacturer": dev.get("manufacturer"),
            "model": dev.get("model"), "channels": channels}


async def _probe_rtsp(provider_id: str, context: str, ip: str, username: str, password: str) -> dict[str, Any]:
    from services.camera_source_resolver import (
        _FALLBACK_PATHS,
        _build_rtsp_auth,
        _describe,
        derive_substream_url,
    )

    host = camera_http.device_host(provider_id, ip, context)
    answered = False
    refused = False
    for port in (554, 8554):
        for path in _FALLBACK_PATHS:
            # Named by the device's own address (the provider passes the
            # request on unchanged, so a Digest response stays valid).
            uri = f"rtsp://{ip}:{port}{path}"
            code, headers = await _describe(host, port, uri, None, 4.0)
            if code is None:
                break  # nothing on this port
            answered = True
            if code == 401 and username:
                # Digest first. Through a provider each request may be its
                # own connection, and some cameras (gortsplib-based ones,
                # for one) only accept a Digest nonce on the connection that
                # issued it: then Basic, when the camera offered it too.
                # Only ticked devices ever get the password this way.
                challenges = (headers.get("www-authenticate-all") or headers.get("www-authenticate") or "").split("\n")
                for www in challenges:
                    auth = _build_rtsp_auth("DESCRIBE", uri, username, password or "", www)
                    if not auth:
                        continue
                    code, _ = await _describe(host, port, uri, auth, 4.0)
                    if code != 401:
                        break
                if code == 401:
                    refused = True
                    continue
            if code == 200:
                return {"status": "ok", "via": "rtsp", "manufacturer": None, "model": None, "channels": [{
                    "index": 1, "name": "Ch 1", "main_url": uri, "sub_url": derive_substream_url(uri),
                    "width": None, "height": None, "snapshot_b64": None,
                }]}
    if refused:
        return {"status": "wrong_password", "detail": "The camera refused this user and password."}
    if answered:
        return {"status": "no_stream_found",
                "detail": "No ONVIF and none of the usual stream paths: add it with its stream URL."}
    return {"status": "unreachable", "detail": "It could not be reached."}


async def probe_device(provider_id: str, context: str, ip: str, username: str, password: str) -> dict[str, Any]:
    async def run() -> dict[str, Any]:
        got = await _probe_onvif(provider_id, context, ip, username, password)
        if got is not None and got["status"] != "no_stream_found":
            return got
        rtsp = await _probe_rtsp(provider_id, context, ip, username, password)
        if got is not None and rtsp["status"] != "ok":
            return got
        return rtsp

    try:
        res = await asyncio.wait_for(run(), PROBE_DEVICE_S)
    except TimeoutError:
        res = {"status": "unreachable", "detail": "No answer in time."}
    return {"ip": ip, **res}


async def probe_devices(provider_id: str, context: str, ips: list[str], username: str,
                        password: str) -> list[dict[str, Any]]:
    """Probe the given devices, a few at a time; results in the order asked."""
    sem = asyncio.Semaphore(PROBE_PARALLEL)

    async def one(ip: str) -> dict[str, Any]:
        async with sem:
            return await probe_device(provider_id, context, ip, username, password)

    return list(await asyncio.gather(*(one(ip) for ip in ips)))
