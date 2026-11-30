# Copyright (c) 2026 OpenNVR
# This file is part of OpenNVR.
#
# OpenNVR is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# OpenNVR is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.

"""
ONVIF service using raw SOAP requests over httpx.

Authentication is HTTP Digest first — the most widely honoured scheme
(Hikvision, Dahua, Axis, most OEM firmware) and the one the standard
onvif-zeep library cannot do, since it only speaks WS-Security. Devices
that answer a Digest-authenticated request with an ONVIF ``NotAuthorized``
SOAP fault instead of an HTTP challenge (TP-Link Tapo, some Reolink
firmware) are retried once with a WS-Security UsernameToken
PasswordDigest header; a host that needed the retry is remembered for the
rest of the process so later calls to it (PTZ in particular) go straight
to WS-Security instead of paying the rejected Digest round trip every
time. See ``_onvif_request``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException

from core.logging_config import main_logger
from services import camera_auth_guard
from services.camera_http import camera_http_client


def _xml_text(raw: str) -> str:
    """Unescape XML character entities from regex-extracted element text.

    SOAP responses escape ``&`` as ``&amp;`` (etc.) inside text nodes; a raw
    regex capture keeps the entity, which corrupted RTSP URLs with query
    strings — ``?transmode=unicast&amp;profile=va`` was stored and handed to
    MediaMTX verbatim."""
    return html.unescape(raw)


# ONVIF XML namespaces
SOAP_NS = "http://www.w3.org/2003/05/soap-envelope"
TDS_NS = "http://www.onvif.org/ver10/device/wsdl"
TRT_NS = "http://www.onvif.org/ver10/media/wsdl"
TT_NS = "http://www.onvif.org/ver10/schema"
TPT_NS = "http://www.onvif.org/ver20/ptz/wsdl"
TIMG_NS = "http://www.onvif.org/ver20/imaging/wsdl"


def _soap_envelope(body: str) -> str:
    """Wrap body XML in SOAP envelope with namespaces.

    Extra (unused-by-a-given-request) xmlns declarations are harmless, so all
    ONVIF service prefixes live here — device (tds), media (trt), ptz (tptz),
    imaging (timg), and shared schema types (tt)."""
    return f'''<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="{SOAP_NS}"
               xmlns:tds="{TDS_NS}"
               xmlns:trt="{TRT_NS}"
               xmlns:tt="{TT_NS}"
               xmlns:tptz="{TPT_NS}"
               xmlns:timg="{TIMG_NS}">
  <soap:Body>
    {body}
  </soap:Body>
</soap:Envelope>'''


def _soap_envelope_wsse(
    body: str, username: str, password: str, clock_offset_s: float = 0.0
) -> str:
    """Wrap a request in a WS-Security UsernameToken PasswordDigest header.

    ``clock_offset_s`` is the camera's clock minus ours: the ``Created``
    timestamp is stamped in the camera's time, because a camera checks it
    against its own clock (typically within ±5 min) and answers
    ``NotAuthorized`` otherwise — indistinguishable from a wrong password.
    """
    nonce_raw = secrets.token_bytes(20)
    nonce = base64.b64encode(nonce_raw).decode("ascii")
    created = (datetime.now(UTC) + timedelta(seconds=clock_offset_s)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    password_digest = base64.b64encode(
        hashlib.sha1(
            nonce_raw + created.encode("utf-8") + password.encode("utf-8")
        ).digest()
    ).decode("ascii")

    return f'''<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="{SOAP_NS}"
               xmlns:tds="{TDS_NS}"
               xmlns:trt="{TRT_NS}"
               xmlns:tt="{TT_NS}"
               xmlns:tptz="{TPT_NS}"
               xmlns:timg="{TIMG_NS}"
               xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
               xmlns:wsu="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">
  <soap:Header>
    <wsse:Security soap:mustUnderstand="1">
      <wsse:UsernameToken>
        <wsse:Username>{html.escape(username)}</wsse:Username>
        <wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{password_digest}</wsse:Password>
        <wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{nonce}</wsse:Nonce>
        <wsu:Created>{created}</wsu:Created>
      </wsse:UsernameToken>
    </wsse:Security>
  </soap:Header>
  <soap:Body>
    {body}
  </soap:Body>
</soap:Envelope>'''


#: Hosts (``scheme://netloc``) that rejected HTTP Digest with an auth fault
#: and accepted WS-Security instead. Process-local and never persisted: a
#: wrong entry costs one WS-Security-first request that would have worked
#: anyway, and a camera whose firmware changes its mind is corrected on
#: the next auth fault (see ``_onvif_request``). Keyed by scheme+netloc,
#: not URL, because the device, media and PTZ services of one camera share
#: the same authentication behaviour.
_WSSE_PREFERRED_HOSTS: set[str] = set()


def _auth_key(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


#: One ``httpx.DigestAuth`` per host and credential pair, kept so a request
#: can answer the camera's last Digest challenge up front. A fresh
#: DigestAuth knows no challenge: it sends the request bare, takes the 401
#: and sends it again, so every ONVIF call cost two round trips. PTZ felt
#: that most: a press is a move, a release a stop, and each paid it. A
#: challenge the camera has since retired is answered by a new 401, which
#: DigestAuth meets the same way it always did. Keyed by a hash of the
#: password, never the password, so a changed password starts afresh.
_DIGEST_AUTHS: dict[tuple[str, str, str], httpx.DigestAuth] = {}


def _digest_auth(auth_key: str, username: str, password: str, *, fresh: bool = False) -> httpx.DigestAuth:
    key = (auth_key, username, hashlib.sha256(password.encode()).hexdigest())
    auth = None if fresh else _DIGEST_AUTHS.get(key)
    if auth is None:
        auth = _DIGEST_AUTHS[key] = httpx.DigestAuth(username, password)
    return auth


def _has_challenge(auth: httpx.DigestAuth | None) -> bool:
    return bool(auth is not None and getattr(auth, "_last_challenge", None))


#: Camera clock minus this host's clock, in seconds, per ``_auth_key`` host:
#: learned when a WS-Security login succeeded only once stamped in the
#: camera's time, so later requests to that camera start from it. Process
#: local, like ``_WSSE_PREFERRED_HOSTS``; a stale value costs one retry.
_CLOCK_OFFSETS: dict[str, float] = {}

#: A camera clock within this many seconds of ours is not a reason to
#: retry: every firmware tolerates it, and a retry would only add a round
#: trip to a plain wrong password.
CLOCK_SKEW_TOLERANCE_S = 60.0

_GET_SYSTEM_DATE_AND_TIME = "<tds:GetSystemDateAndTime/>"
_UTC_DATETIME_RE = re.compile(r"UTCDateTime>(.*?)</[^>]*UTCDateTime>", re.S)


def _parse_utc_datetime(text: str) -> datetime | None:
    """The ``UTCDateTime`` of a GetSystemDateAndTime answer, or None. Prefix
    agnostic (``tt:``, ``tds:``, none), tolerant of whitespace."""
    m = _UTC_DATETIME_RE.search(text)
    if not m:
        return None
    block = m.group(1)

    def field(tag: str) -> int | None:
        mm = re.search(rf"<(?:\w+:)?{tag}>\s*(\d+)\s*<", block)
        return int(mm.group(1)) if mm else None

    parts = [field(t) for t in ("Year", "Month", "Day", "Hour", "Minute", "Second")]
    if any(v is None for v in parts):
        return None
    try:
        return datetime(*parts, tzinfo=UTC)  # type: ignore[arg-type]
    except ValueError:
        return None


async def _camera_clock_offset(client, url: str, headers: dict) -> float | None:
    """Camera clock minus ours, in seconds, from an unauthenticated
    GetSystemDateAndTime on the device service of ``url``'s host (the one
    ONVIF call every camera answers without credentials). None when the
    camera does not answer it or the answer has no UTC time."""
    try:
        resp = await client.post(
            f"{_auth_key(url)}/onvif/device_service",
            content=_soap_envelope(_GET_SYSTEM_DATE_AND_TIME),
            headers=headers,
        )
        camera_now = _parse_utc_datetime(resp.text)
    except Exception:  # noqa: BLE001 - a diagnostic probe never turns into an error of its own
        return None
    if camera_now is None:
        return None
    return (camera_now - datetime.now(UTC)).total_seconds()


def _login_refused_detail() -> str:
    """What the operator reads when the camera answered a Digest login with
    HTTP 401, or when that refusal is served from memory."""
    return (
        "The camera refused the ONVIF username or password. Some cameras, "
        "Hikvision among them, keep ONVIF accounts separate from the web "
        "login, or need ONVIF turned on in the camera's integration settings. "
        "Repeated wrong passwords can lock the camera's account for a while."
    )


def _digest_refused(response: httpx.Response) -> bool:
    """HTTP 401 that still carries a Digest challenge: httpx's DigestAuth
    answered the camera's challenge with the credentials, and the camera
    refused them. (A 401 with no Digest challenge means the login was never
    sent, because the camera does not offer Digest.)"""
    return camera_auth_guard.digest_login_refused(
        response.status_code, response.headers.get("www-authenticate")
    )


def _refused(response: httpx.Response) -> bool:
    return response.status_code == 401 or _is_auth_fault(response.text)


def _auth_refused_detail(offset_s: float | None) -> str:
    """What the operator reads when both schemes refused the credentials."""
    text = (
        "The camera rejected the ONVIF username or password (NotAuthorized). "
        "Some cameras keep an ONVIF account separate from the web login, or "
        "need ONVIF turned on in the camera's integration settings."
    )
    if offset_s is None:
        text += (
            " The camera's clock could not be read; a clock more than a few "
            "minutes off also makes a camera refuse a correct password."
        )
    elif abs(offset_s) > CLOCK_SKEW_TOLERANCE_S:
        minutes = abs(offset_s) / 60
        text += (
            f" Its clock is {minutes:.0f} min {'ahead of' if offset_s > 0 else 'behind'} "
            "this server; the login was also tried at the camera's time."
        )
    return text


_SOAP_FAULT_RE = re.compile(r"<(?:[\w.-]+:)?Fault\b", re.IGNORECASE)
#: ``ter:NotAuthorized`` is the ONVIF code; ``wsse:FailedAuthentication`` /
#: ``wsse:InvalidSecurityToken`` are the WS-Security ones devices that
#: implement that profile literally return; "Authority failure" is the
#: Tapo reason text.
_AUTH_FAULT_RE = re.compile(
    r"(?:NotAuthorized|FailedAuthentication|InvalidSecurityToken|Authority\s+failure)",
    re.IGNORECASE,
)


def _is_auth_fault(response_text: str) -> bool:
    """Return whether a SOAP response body is an ONVIF authentication fault.

    Decided on the body alone: SOAP 1.2 says a fault is an HTTP 400/500,
    but some firmware returns faults with HTTP 200, and a ``<Fault>``
    carrying ``NotAuthorized`` is unambiguous whatever the status code.
    """
    return bool(
        _SOAP_FAULT_RE.search(response_text) and _AUTH_FAULT_RE.search(response_text)
    )


async def _onvif_request(
    url: str,
    body_xml: str,
    username: str | None = None,
    password: str | None = None,
    timeout: float = 10.0,
) -> tuple[int, str]:
    """
    Make an ONVIF SOAP request, authenticating with HTTP Digest or WS-Security.

    Digest is tried first. A response that is an ONVIF auth fault
    (``_is_auth_fault``) is retried once with a WS-Security UsernameToken,
    and a host that accepts the retry is remembered in
    ``_WSSE_PREFERRED_HOSTS`` so its later requests start with WS-Security.
    The mirror case is handled too: a remembered host that returns an auth
    fault to WS-Security is retried with Digest and forgotten. Either way
    at most two logins are sent, and a second refusal becomes a 401.

    A plain HTTP 401 to a Digest login (``_digest_refused``, Hikvision's way
    of refusing) is final: no WS-Security retry, because every extra wrong
    login counts toward the camera's account lockout. Any refusal is
    remembered for a minute (``camera_auth_guard``), and a login refused in
    that window raises 401 without contacting the camera.

    Args:
        url: Full URL to the ONVIF service endpoint
        body_xml: The SOAP body XML content (without envelope)
        username: Authentication username
        password: Authentication password
        timeout: Request timeout in seconds

    Returns:
        Tuple of (status_code, response_text)
    """
    headers = {"Content-Type": "application/soap+xml; charset=utf-8"}
    has_credentials = bool(username and password)
    auth_key = _auth_key(url)
    wsse_first = has_credentials and auth_key in _WSSE_PREFERRED_HOSTS

    if has_credentials:
        held = camera_auth_guard.refused_for(
            camera_auth_guard.ONVIF, url, username, password
        )
        if held is not None:
            raise HTTPException(
                status_code=401,
                detail=_login_refused_detail() + camera_auth_guard.held_suffix(held),
            )

    def _refuse(detail: str) -> HTTPException:
        camera_auth_guard.note_refused(camera_auth_guard.ONVIF, url, username, password)
        return HTTPException(status_code=401, detail=detail)

    def _accept(response: httpx.Response) -> tuple[int, str]:
        camera_auth_guard.note_accepted(camera_auth_guard.ONVIF, url, username, password)
        return response.status_code, response.text

    def _digest_request(fresh: bool = False):
        return {
            "content": _soap_envelope(body_xml),
            "headers": headers,
            "auth": _digest_auth(auth_key, username, password, fresh=fresh)
            if has_credentials else None,
        }

    def _wsse_request(clock_offset_s: float | None = None):
        if clock_offset_s is None:
            clock_offset_s = _CLOCK_OFFSETS.get(auth_key, 0.0)
        return {
            "content": _soap_envelope_wsse(body_xml, username, password, clock_offset_s),
            "headers": headers,
        }

    # verify=False: cameras use self-signed certs on the LAN; the whole point of
    # supporting https here is reaching devices whose control API is TLS-only.
    async with camera_http_client(timeout=timeout, verify=False) as client:
        try:
            first = _wsse_request() if wsse_first else _digest_request()
            reused_challenge = _has_challenge(first.get("auth"))
            response = await client.post(url, **first)
            if reused_challenge and (
                response.status_code == 401 or _is_auth_fault(response.text)
            ):
                # The remembered challenge was refused in a way DigestAuth
                # could not recover from on its own. Start over exactly as a
                # first-ever request would, so a camera that dislikes reused
                # challenges behaves as it did before they were reused.
                response = await client.post(url, **_digest_request(fresh=True))
            if not has_credentials:
                return response.status_code, response.text
            if not wsse_first and _digest_refused(response):
                main_logger.warning(
                    "ONVIF Digest login refused by %s (HTTP 401); not retried", auth_key
                )
                raise _refuse(_login_refused_detail())
            if not _refused(response):
                return _accept(response)

            if wsse_first:
                main_logger.info(
                    "ONVIF WS-Security authentication rejected by %s; retrying with HTTP Digest",
                    auth_key,
                )
                _WSSE_PREFERRED_HOSTS.discard(auth_key)
                response = await client.post(url, **_digest_request())
                if _digest_refused(response):
                    raise _refuse(_login_refused_detail())
            else:
                main_logger.info(
                    "ONVIF Digest authentication rejected by %s; retrying with WS-Security",
                    auth_key,
                )
                response = await client.post(url, **_wsse_request())
                if not _refused(response):
                    _WSSE_PREFERRED_HOSTS.add(auth_key)

            if not _refused(response):
                return _accept(response)

            # Both schemes refused the same credentials. A WS-Security
            # PasswordDigest also fails when the camera clock is outside its
            # tolerance window (typically ±5 min), which looks exactly like
            # a wrong password to the operator (an Add Camera dialog showed
            # the raw ``ter:NotAuthorized`` fault, 2026-11-12). So: read the
            # camera's clock, and if it is off, try once more with Created
            # stamped in the camera's time. A camera that still refuses is
            # a wrong password, reported as one — never the SOAP fault.
            offset = await _camera_clock_offset(client, url, headers)
            if offset is not None and abs(offset) > CLOCK_SKEW_TOLERANCE_S:
                main_logger.info(
                    "ONVIF camera %s clock is %+.0f s from ours; retrying WS-Security at its time",
                    auth_key, offset,
                )
                response = await client.post(url, **_wsse_request(offset))
                if not _refused(response):
                    _CLOCK_OFFSETS[auth_key] = offset
                    _WSSE_PREFERRED_HOSTS.add(auth_key)
                    return _accept(response)
            main_logger.warning(
                "ONVIF authentication failed for %s with HTTP Digest and WS-Security "
                "(camera clock offset: %s)",
                auth_key, "unknown" if offset is None else f"{offset:+.0f} s",
            )
            raise _refuse(_auth_refused_detail(offset))
        except HTTPException:
            raise   # the 401 above, not an "ONVIF request failed" 500
        except httpx.TimeoutException as e:
            raise HTTPException(
                status_code=504, detail=f"ONVIF request timeout to {url}"
            ) from e
        except httpx.ConnectError as e:
            raise HTTPException(
                status_code=503, detail=f"Cannot connect to ONVIF device: {e}"
            ) from e
        except Exception as e:
            raise HTTPException(
                status_code=500, detail=f"ONVIF request failed: {e}"
            ) from e


def _extract_xaddr(capabilities_xml: str, service_tag: str) -> str | None:
    """Extract XAddr URL for a service from GetCapabilities response."""
    # Pattern: <tt:ServiceTag>...<tt:XAddr>http://...</tt:XAddr>...</tt:ServiceTag>
    pattern = rf"<tt:{service_tag}>.*?<tt:XAddr>([^<]+)</tt:XAddr>"
    match = re.search(pattern, capabilities_xml, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1)
    return None


def route_xaddr(xaddr: str, ip: str) -> str:
    """An XAddr the camera returned, for use from here.

    A camera names its services by its own address (``http://192.168.1.64/
    onvif/media``). For a camera its provider carries (services/camera_http.py)
    that address means nothing here, and worse, it may be a device on THIS
    server's network: the request must go through the provider like the
    first one did. So for a route name the XAddr's host is replaced by that
    route; its scheme, port and path are kept."""
    from services.camera_http import is_route

    if not is_route(ip):
        return xaddr
    parsed = urlparse(xaddr)
    if not parsed.scheme or not parsed.netloc:
        return xaddr
    netloc = ip + (f":{parsed.port}" if parsed.port else "")
    return parsed._replace(netloc=netloc).geturl()


def _extract_path(url: str) -> str:
    """Extract path from URL."""
    parsed = urlparse(url)
    return parsed.path or "/"


def _device_url(ip: str, port: int, scheme: str = "http") -> str:
    """Build the ONVIF device_service URL for a given scheme (http/https)."""
    return f"{scheme}://{ip}:{port}/onvif/device_service"


async def get_device_info(
    ip: str,
    username: str,
    password: str,
    port: int = 80,
    scheme: str = "http",
) -> dict[str, Any]:
    """
    Get device information from ONVIF device.

    Returns device manufacturer, model, firmware version, etc.
    """
    url = _device_url(ip, port, scheme)
    body = "<tds:GetDeviceInformation/>"

    status, text = await _onvif_request(url, body, username, password)

    if status == 401:
        raise HTTPException(
            status_code=401, detail="Authentication failed - check username/password"
        )
    if status != 200:
        raise HTTPException(
            status_code=status, detail=f"GetDeviceInformation failed: {text[:500]}"
        )

    # Parse device info
    info = {}
    for field in [
        "Manufacturer",
        "Model",
        "FirmwareVersion",
        "SerialNumber",
        "HardwareId",
    ]:
        match = re.search(rf"<tds:{field}>([^<]*)</tds:{field}>", text)
        if match:
            info[field.lower()] = match.group(1)

    return info


async def get_capabilities(
    ip: str,
    username: str,
    password: str,
    port: int = 80,
    scheme: str = "http",
) -> dict[str, str]:
    """
    Get device capabilities and service endpoints.

    Returns dict of service name -> XAddr URL.
    """
    url = _device_url(ip, port, scheme)
    body = "<tds:GetCapabilities><tds:Category>All</tds:Category></tds:GetCapabilities>"

    status, text = await _onvif_request(url, body, username, password)

    if status == 401:
        raise HTTPException(
            status_code=401, detail="Authentication failed - check username/password"
        )
    if status != 200:
        raise HTTPException(
            status_code=status, detail=f"GetCapabilities failed: {text[:500]}"
        )

    # Extract service XAddrs
    services = {}
    for service in ["Device", "Media", "PTZ", "Events", "Imaging", "Analytics"]:
        xaddr = _extract_xaddr(text, service)
        if xaddr:
            services[service.lower()] = route_xaddr(xaddr, ip)

    return services


# GetServices returns the FULL service list (including ver20 media2 and
# analytics) that GetCapabilities (ver10) omits — this is what lets the baseline
# driver discover OSD (media2), analytics rules, recording, etc. on any camera.
_SERVICE_NS_MAP = {
    "http://www.onvif.org/ver10/device/wsdl": "device",
    "http://www.onvif.org/ver10/media/wsdl": "media",
    "http://www.onvif.org/ver20/media/wsdl": "media2",
    "http://www.onvif.org/ver20/imaging/wsdl": "imaging",
    "http://www.onvif.org/ver20/ptz/wsdl": "ptz",
    "http://www.onvif.org/ver10/events/wsdl": "events",
    "http://www.onvif.org/ver20/analytics/wsdl": "analytics",
    "http://www.onvif.org/ver10/recording/wsdl": "recording",
    "http://www.onvif.org/ver10/replay/wsdl": "replay",
    "http://www.onvif.org/ver10/search/wsdl": "search",
}


async def get_services(
    ip: str,
    username: str,
    password: str,
    port: int = 80,
    scheme: str = "http",
) -> dict[str, str]:
    """Return a map of {short_service_name: XAddr} via ONVIF GetServices.

    Falls back to GetCapabilities on any failure, so a camera that only
    implements the older call still yields the services it does advertise.
    """
    url = _device_url(ip, port, scheme)
    body = (
        "<tds:GetServices><tds:IncludeCapability>false"
        "</tds:IncludeCapability></tds:GetServices>"
    )
    try:
        status, text = await _onvif_request(url, body, username, password)
    except Exception:
        status, text = 0, ""

    services: dict[str, str] = {}
    if status == 200 and text:
        # Each <tds:Service> pairs a <tds:Namespace> with a <tds:XAddr>. Be
        # namespace-prefix tolerant (vendors vary tds:/ter:/no-prefix).
        for m in re.finditer(
            r"<(?:\w+:)?Service\b[^>]*>(.*?)</(?:\w+:)?Service>", text, re.DOTALL
        ):
            block = m.group(1)
            ns_m = re.search(r"<(?:\w+:)?Namespace>([^<]+)</(?:\w+:)?Namespace>", block)
            xa_m = re.search(r"<(?:\w+:)?XAddr>([^<]+)</(?:\w+:)?XAddr>", block)
            if ns_m and xa_m:
                key = _SERVICE_NS_MAP.get(ns_m.group(1).strip())
                if key:
                    services[key] = route_xaddr(_xml_text(xa_m.group(1).strip()), ip)

    if not services:
        # Fallback: older GetCapabilities (no media2/analytics granularity).
        try:
            services = await get_capabilities(ip, username, password, port, scheme)
        except Exception:
            services = {}
    return services


async def fetch_profiles_digest(
    ip: str,
    username: str,
    password: str,
    port: int = 80,
    scheme: str = "http",
) -> list[dict[str, Any]]:
    """
    Get media profiles from ONVIF device using HTTP Digest auth.

    Returns list of profiles with token, name, and video configuration.
    """
    # First get the media service URL
    try:
        capabilities = await get_capabilities(ip, username, password, port, scheme)
        media_url = capabilities.get("media")
        if not media_url:
            # Fallback to common Hikvision path
            media_url = f"{scheme}://{ip}:{port}/onvif/media_service"
    except Exception:
        # Fallback to common Hikvision path
        media_url = f"{scheme}://{ip}:{port}/onvif/media_service"

    body = "<trt:GetProfiles/>"
    status, text = await _onvif_request(media_url, body, username, password)

    if status == 401:
        raise HTTPException(
            status_code=401, detail="Authentication failed - check username/password"
        )
    if status == 404:
        # Try alternate path
        alt_url = f"{scheme}://{ip}:{port}/onvif/Media"
        status, text = await _onvif_request(alt_url, body, username, password)
        if status != 200:
            raise HTTPException(status_code=404, detail="Media service not found")
    if status != 200:
        raise HTTPException(
            status_code=status, detail=f"GetProfiles failed: {text[:500]}"
        )

    # Parse profiles. Be tolerant of the two things ONVIF vendors vary:
    #   * the XML namespace PREFIX (trt:/tt: on Hikvision; other vendors differ),
    #   * ATTRIBUTE ORDER — Hikvision emits <Profiles token="..">, but Secureye/
    #     Tiandy emits <Profiles fixed="true" token="..">, so ``token`` is not
    #     always the first attribute. A regex that assumed either produced zero
    #     profiles on the other vendor.
    profiles = []
    for m in re.finditer(
        r"<(?:\w+:)?Profiles\b([^>]*)>(.*?)</(?:\w+:)?Profiles>", text, re.DOTALL
    ):
        attrs, block = m.group(1), m.group(2)
        tok = re.search(r'token="([^"]+)"', attrs)
        if not tok:
            continue
        token = tok.group(1)
        name_m = re.search(r"<(?:\w+:)?Name>([^<]+)</(?:\w+:)?Name>", block)
        profile_info = {
            "token": token,
            "name": _xml_text(name_m.group(1)) if name_m else token,
        }

        # The video source this profile encodes. On an NVR every channel is
        # its own source, so this is what tells channel 3's main and sub
        # streams apart from channel 4's. Captured from the video block only:
        # a profile also carries <AudioSourceConfiguration><SourceToken>.
        vsc = re.search(
            r"<(?:\w+:)?VideoSourceConfiguration\b[^>]*>(.*?)</(?:\w+:)?VideoSourceConfiguration>",
            block,
            re.DOTALL,
        )
        if vsc:
            st = re.search(r"<(?:\w+:)?SourceToken>([^<]+)</(?:\w+:)?SourceToken>", vsc.group(1))
            if st:
                profile_info["video_source_token"] = _xml_text(st.group(1).strip())

        # The stream's size is the ENCODER resolution. The source Bounds (the
        # width="…" height="…" attributes) are the sensor, identical for a
        # channel's main and sub stream, so they are only the fallback.
        enc = re.search(
            r"<(?:\w+:)?VideoEncoderConfiguration\b[^>]*>(.*?)</(?:\w+:)?VideoEncoderConfiguration>",
            block,
            re.DOTALL,
        )
        res = enc and re.search(
            r"<(?:\w+:)?Resolution>\s*<(?:\w+:)?Width>(\d+)</(?:\w+:)?Width>\s*"
            r"<(?:\w+:)?Height>(\d+)</(?:\w+:)?Height>",
            enc.group(1),
            re.DOTALL,
        )
        bounds_match = res or re.search(r'width="(\d+)"\s+height="(\d+)"', block)
        if bounds_match:
            profile_info["width"] = int(bounds_match.group(1))
            profile_info["height"] = int(bounds_match.group(2))

        profiles.append(profile_info)

    return profiles


def _profile_area(p: dict[str, Any]) -> int:
    return (p.get("width") or 0) * (p.get("height") or 0)


def group_channels(profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The device's video channels, one per video source, from its profiles.

    An IP camera has one source and comes out as one channel; a 16-channel
    NVR as 16. Channels are numbered by order of first appearance (vendor
    token patterns are not guessed at: a wrong guess mislabels a channel
    silently). Per channel, ``main`` is the largest encoder resolution among
    the profiles with a stream URI (unknown sizes sort last, ties keep device
    order) and ``sub`` the smallest whose URI differs from main's, or None.
    That is the same rule camera_source_resolver uses for a camera's
    substream, kept inside the channel so a 16-channel recorder never pairs
    channel 1's recording with channel 9's detection stream.

    Profiles without a source token form one channel of their own, so a
    device that omits the token still degrades to today's single camera.
    """
    groups: dict[str | None, list[dict[str, Any]]] = {}
    for p in profiles:
        groups.setdefault(p.get("video_source_token"), []).append(p)

    channels = []
    for index, (token, members) in enumerate(groups.items(), start=1):
        with_uri = [p for p in members if p.get("stream_uri")]
        # Largest first; sort is stable so ties keep device order. Unknown
        # sizes (area 0) must not win main, so they sort last.
        ranked = sorted(with_uri, key=lambda p: -(_profile_area(p) or -1))
        main = ranked[0] if ranked else None
        sub = None
        if main:
            main_uri = html.unescape(main["stream_uri"])
            rest = [
                p for p in with_uri
                if p is not main and html.unescape(p["stream_uri"]) != main_uri
            ]
            if rest:
                # Smallest known size first; unknown sizes last.
                rest.sort(key=lambda p: _profile_area(p) or float("inf"))
                sub = rest[0]
        channels.append(
            {
                "index": index,
                "name": f"Ch {index}",
                "source_token": token,
                "main": main,
                "sub": sub,
                "profiles": members,
            }
        )
    return channels


async def get_stream_uri_digest(
    ip: str,
    username: str,
    password: str,
    profile_token: str,
    port: int = 80,
    scheme: str = "http",
) -> str:
    """
    Get RTSP stream URI for a profile using HTTP Digest auth.

    Returns the RTSP URL for the specified profile.
    """
    # Get media service URL
    try:
        capabilities = await get_capabilities(ip, username, password, port, scheme)
        media_url = capabilities.get("media")
        if not media_url:
            media_url = f"{scheme}://{ip}:{port}/onvif/media_service"
    except Exception:
        media_url = f"{scheme}://{ip}:{port}/onvif/media_service"

    body = f"""<trt:GetStreamUri>
      <trt:StreamSetup>
        <tt:Stream>RTP-Unicast</tt:Stream>
        <tt:Transport>
          <tt:Protocol>RTSP</tt:Protocol>
        </tt:Transport>
      </trt:StreamSetup>
      <trt:ProfileToken>{profile_token}</trt:ProfileToken>
    </trt:GetStreamUri>"""

    status, text = await _onvif_request(media_url, body, username, password)

    if status == 401:
        raise HTTPException(status_code=401, detail="Authentication failed")
    if status == 404:
        # Try alternate path
        alt_url = f"{scheme}://{ip}:{port}/onvif/Media"
        status, text = await _onvif_request(alt_url, body, username, password)
    if status != 200:
        raise HTTPException(
            status_code=status, detail=f"GetStreamUri failed: {text[:500]}"
        )

    # Extract URI
    uri_match = re.search(r"<tt:Uri>([^<]+)</tt:Uri>", text)
    if not uri_match:
        raise HTTPException(status_code=500, detail="No stream URI in response")

    return _xml_text(uri_match.group(1))


async def get_snapshot_uri_digest(
    ip: str,
    username: str,
    password: str,
    profile_token: str,
    port: int = 80,
    scheme: str = "http",
) -> str | None:
    """The JPEG snapshot URI of a profile (ONVIF GetSnapshotUri), or None."""
    try:
        capabilities = await get_capabilities(ip, username, password, port, scheme)
        media_url = capabilities.get("media") or f"{scheme}://{ip}:{port}/onvif/media_service"
    except Exception:
        media_url = f"{scheme}://{ip}:{port}/onvif/media_service"
    body = f"""<trt:GetSnapshotUri>
      <trt:ProfileToken>{profile_token}</trt:ProfileToken>
    </trt:GetSnapshotUri>"""
    status, text = await _onvif_request(media_url, body, username, password)
    if status != 200:
        return None
    m = re.search(r"<tt:Uri>([^<]+)</tt:Uri>", text)
    return _xml_text(m.group(1)) if m else None


# Common ONVIF control ports across vendors (kept in sync with the discovery
# scan in onvif_service._ONVIF_CANDIDATE_PORTS). 443/8443 are included so a
# camera that serves ONVIF over TLS only is still resolved (each port is probed
# http-then-https, so plain-HTTP cameras still hit on the first try).
ONVIF_CANDIDATE_PORTS = (80, 8000, 8080, 8088, 2020, 8899, 443, 8443)


async def resolve_control_endpoint(
    ip: str,
    port_hint: int | None = None,
    scheme_hint: str | None = None,
) -> tuple[str, int]:
    """Return ``(scheme, port)`` that actually answers ONVIF, any port, http or https.

    Probes an unauthenticated GetSystemDateAndTime (which ONVIF devices serve
    without credentials) across the unified candidate ports, trying HTTP first
    for speed and HTTPS as a fallback (some cameras serve ONVIF over TLS only).
    A ``(scheme_hint, port_hint)`` that verifies is returned immediately so a
    once-resolved endpoint is trusted without a full re-scan.

    Falls back to the hints (or http/80) if nothing answers, so the caller
    always gets a deterministic value.
    """
    # 1) trust a verified hint first (cheapest path for a known camera).
    if port_hint:
        for s in ([scheme_hint] if scheme_hint else []) + ["http", "https"]:
            if not s:
                continue
            try:
                await get_system_datetime(ip, port_hint, scheme=s, timeout=4.0)
                return s, port_hint
            except Exception:
                continue

    # 2) scan candidate ports; http then https per port so the common (http)
    #    camera resolves on the first hit and only TLS-only devices pay for a
    #    handshake.
    ports = list(ONVIF_CANDIDATE_PORTS)
    if port_hint and port_hint not in ports:
        ports.insert(0, port_hint)
    schemes = ["https", "http"] if scheme_hint == "https" else ["http", "https"]
    for p in ports:
        for s in schemes:
            try:
                await get_system_datetime(ip, p, scheme=s, timeout=4.0)
                return s, p
            except Exception:
                continue
    return (scheme_hint or "http"), (port_hint or 80)


async def resolve_onvif_port(ip: str, port_hint: int = 80) -> int:
    """Back-compat shim: resolve only the port (scheme via the newer helper)."""
    _, port = await resolve_control_endpoint(ip, port_hint)
    return port


async def connect_and_get_profiles(
    ip: str,
    username: str,
    password: str,
    port: int = 80,
    scheme: str | None = None,
) -> dict[str, Any]:
    """
    Connect to ONVIF device and get all profiles with stream URIs.

    This is a convenience function that:
    1. Validates credentials
    2. Gets device info
    3. Gets all profiles
    4. Gets stream URI for each profile

    Returns complete device info with profiles and their stream URIs
    (including the resolved ``scheme``).
    """
    # Resolve the real ONVIF control endpoint. Cameras serve ONVIF on a range of
    # ports (Hikvision 80, Secureye/Tiandy 8088, …) and either scheme (http or,
    # for TLS-only devices, https); the caller often only has the default 80, so
    # probe candidates and use whichever answers ONVIF. This makes both
    # discovered and manually-entered cameras connect regardless of port/scheme.
    scheme, port = await resolve_control_endpoint(ip, port, scheme)
    main_logger.info(f"Connecting to ONVIF device at {scheme}://{ip}:{port}")

    # Get device info to validate credentials
    try:
        device_info = await get_device_info(ip, username, password, port, scheme)
    except HTTPException as e:
        if e.status_code == 401:
            raise
        # Some devices may not support GetDeviceInformation
        device_info = {"manufacturer": "Unknown", "model": "Unknown"}

    # Get profiles
    profiles = await fetch_profiles_digest(ip, username, password, port, scheme)

    # Get stream URI for each profile. A few at a time: a 16-channel NVR has
    # 32 profiles, and one request after another took the better part of a
    # minute to connect. Bounded, because embedded stacks drop requests when
    # hammered (see the discovery probe's history). Order is kept.
    sem = asyncio.Semaphore(4)

    async def _uri(profile: dict[str, Any]) -> None:
        async with sem:
            try:
                profile["stream_uri"] = await get_stream_uri_digest(
                    ip, username, password, profile["token"], port, scheme
                )
            except Exception as e:
                main_logger.warning(
                    f"Failed to get stream URI for profile {profile['token']}: {e}"
                )
                profile["stream_uri"] = None

    await asyncio.gather(*(_uri(p) for p in profiles))
    profiles_with_uri = profiles

    return {
        "ip": ip,
        "port": port,
        "scheme": scheme,
        "device_info": device_info,
        "profiles": profiles_with_uri,
        # The same profiles grouped per video source: one entry for a camera,
        # one per channel for an NVR. What the Add Camera dialog's channel
        # list and the bulk add are built from.
        "channels": group_channels(profiles_with_uri),
    }


# PTZ operations using HTTP Digest


#: PTZ service XAddr per control endpoint, learned from GetCapabilities.
#: Looked up before every move and stop until this existed, which was a
#: GetCapabilities round trip in front of each one. A camera that answered
#: with no PTZ service is cached as None for a while only, in case its
#: firmware or settings change.
_PTZ_URLS: dict[tuple[str, str, int], tuple[str | None, float]] = {}
NO_PTZ_RECHECK_S = 600.0

#: Raised by every PTZ call to a camera that advertises no PTZ service. 409,
#: not 404: the camera exists, it just cannot do this, and the UI hides its
#: PTZ controls when it sees it.
NO_PTZ_DETAIL = "This camera has no PTZ"


def _no_ptz() -> HTTPException:
    return HTTPException(status_code=409, detail=NO_PTZ_DETAIL)


def forget_ptz_service_url(ip: str, port: int, scheme: str = "http") -> None:
    _PTZ_URLS.pop((scheme, ip, port), None)


async def get_ptz_service_url(
    ip: str,
    username: str,
    password: str,
    port: int = 80,
    scheme: str = "http",
) -> str | None:
    """Get PTZ service URL from device capabilities (cached per endpoint)."""
    key = (scheme, ip, port)
    hit = _PTZ_URLS.get(key)
    if hit is not None:
        url, at = hit
        if url is not None or time.monotonic() - at < NO_PTZ_RECHECK_S:
            return url
    try:
        capabilities = await get_capabilities(ip, username, password, port, scheme)
    except Exception:
        # Fallback to common paths; not cached, so the next call asks again.
        return f"{scheme}://{ip}:{port}/onvif/ptz_service"
    url = capabilities.get("ptz")
    _PTZ_URLS[key] = (url, time.monotonic())
    return url


async def ptz_continuous_move_digest(
    ip: str,
    username: str,
    password: str,
    profile_token: str,
    x: float,
    y: float,
    z: float,
    port: int = 80,
    scheme: str = "http",
) -> dict[str, Any]:
    """PTZ continuous move using HTTP Digest auth."""
    ptz_url = await get_ptz_service_url(ip, username, password, port, scheme)
    if not ptz_url:
        raise _no_ptz()

    body = f'''<tptz:ContinuousMove>
      <tptz:ProfileToken>{profile_token}</tptz:ProfileToken>
      <tptz:Velocity>
        <tt:PanTilt x="{x}" y="{y}"/>
        <tt:Zoom x="{z}"/>
      </tptz:Velocity>
    </tptz:ContinuousMove>'''

    status, text = await _onvif_request(ptz_url, body, username, password)

    if status != 200:
        raise HTTPException(status_code=status, detail=f"PTZ move failed: {text[:500]}")

    return {"status": "moving"}


async def ptz_stop_digest(
    ip: str,
    username: str,
    password: str,
    profile_token: str,
    port: int = 80,
    scheme: str = "http",
) -> dict[str, Any]:
    """PTZ stop using HTTP Digest auth."""
    ptz_url = await get_ptz_service_url(ip, username, password, port, scheme)
    if not ptz_url:
        raise _no_ptz()

    body = f"""<tptz:Stop>
      <tptz:ProfileToken>{profile_token}</tptz:ProfileToken>
      <tptz:PanTilt>true</tptz:PanTilt>
      <tptz:Zoom>true</tptz:Zoom>
    </tptz:Stop>"""

    status, text = await _onvif_request(ptz_url, body, username, password)

    if status != 200:
        raise HTTPException(status_code=status, detail=f"PTZ stop failed: {text[:500]}")

    return {"status": "stopped"}


# Preset tokens are camera-issued identifiers ("1", "Preset_3", "p-0001"...).
# They are interpolated into SOAP, so anything outside this shape is refused
# before it reaches the camera; names are XML-escaped instead (free text).
PRESET_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def _checked_preset_token(token: str) -> str:
    if not PRESET_TOKEN_RE.fullmatch(token or ""):
        raise HTTPException(status_code=422, detail="Invalid preset token")
    return token


def _parse_presets(text: str) -> list[dict[str, str]]:
    """``[{"token", "name"}]`` from a GetPresetsResponse.

    Tolerant of the namespace prefix and of attribute order, the two things
    vendors vary (see fetch_profiles_digest). A preset with no name gets its
    token as the name.
    """
    presets = []
    for m in re.finditer(
        r"<(?:\w+:)?Preset\b([^>]*?)(?:/>|>(.*?)</(?:\w+:)?Preset>)", text, re.DOTALL
    ):
        tok = re.search(r'token="([^"]+)"', m.group(1))
        if not tok:
            continue
        name_m = re.search(r"<(?:\w+:)?Name>([^<]*)</(?:\w+:)?Name>", m.group(2) or "")
        token = _xml_text(tok.group(1))
        name = _xml_text(name_m.group(1)).strip() if name_m else ""
        presets.append({"token": token, "name": name or token})
    return presets


async def ptz_get_presets_digest(
    ip: str,
    username: str,
    password: str,
    profile_token: str,
    port: int = 80,
    scheme: str = "http",
) -> list[dict[str, str]]:
    """The camera's stored PTZ presets for a media profile."""
    ptz_url = await get_ptz_service_url(ip, username, password, port, scheme)
    if not ptz_url:
        raise _no_ptz()
    body = f"""<tptz:GetPresets>
      <tptz:ProfileToken>{html.escape(profile_token)}</tptz:ProfileToken>
    </tptz:GetPresets>"""
    status, text = await _onvif_request(ptz_url, body, username, password)
    if status != 200:
        raise HTTPException(status_code=status, detail=f"PTZ presets failed: {text[:500]}")
    return _parse_presets(text)


async def ptz_goto_preset_digest(
    ip: str,
    username: str,
    password: str,
    profile_token: str,
    preset_token: str,
    port: int = 80,
    scheme: str = "http",
) -> dict[str, Any]:
    """Move the camera to a stored preset."""
    preset_token = _checked_preset_token(preset_token)
    ptz_url = await get_ptz_service_url(ip, username, password, port, scheme)
    if not ptz_url:
        raise _no_ptz()
    body = f"""<tptz:GotoPreset>
      <tptz:ProfileToken>{html.escape(profile_token)}</tptz:ProfileToken>
      <tptz:PresetToken>{preset_token}</tptz:PresetToken>
    </tptz:GotoPreset>"""
    status, text = await _onvif_request(ptz_url, body, username, password)
    if status != 200:
        raise HTTPException(status_code=status, detail=f"PTZ goto preset failed: {text[:500]}")
    return {"status": "moving", "preset": preset_token}


async def ptz_set_preset_digest(
    ip: str,
    username: str,
    password: str,
    profile_token: str,
    name: str,
    preset_token: str | None = None,
    port: int = 80,
    scheme: str = "http",
) -> dict[str, Any]:
    """Store the current position as a preset. With ``preset_token`` it
    overwrites that preset; without, the camera allocates a new one."""
    token_xml = ""
    if preset_token is not None:
        token_xml = f"<tptz:PresetToken>{_checked_preset_token(preset_token)}</tptz:PresetToken>"
    ptz_url = await get_ptz_service_url(ip, username, password, port, scheme)
    if not ptz_url:
        raise _no_ptz()
    body = f"""<tptz:SetPreset>
      <tptz:ProfileToken>{html.escape(profile_token)}</tptz:ProfileToken>
      <tptz:PresetName>{html.escape(name)}</tptz:PresetName>
      {token_xml}
    </tptz:SetPreset>"""
    status, text = await _onvif_request(ptz_url, body, username, password)
    if status != 200:
        raise HTTPException(status_code=status, detail=f"PTZ set preset failed: {text[:500]}")
    m = re.search(r"<(?:\w+:)?PresetToken>([^<]+)</(?:\w+:)?PresetToken>", text)
    return {"token": _xml_text(m.group(1)) if m else preset_token, "name": name}


async def get_system_datetime(
    ip: str,
    port: int = 80,
    scheme: str = "http",
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Read the camera clock via GetSystemDateAndTime (no auth needed).

    Returns a dict with utc_datetime (ISO string) and camera_timezone if present.
    Also the ONVIF-presence probe used by ``resolve_control_endpoint`` — a short
    ``timeout`` keeps scheme/port scanning responsive.
    """
    url = _device_url(ip, port, scheme)
    body = "<tds:GetSystemDateAndTime/>"
    status, text = await _onvif_request(
        url, body, username=None, password=None, timeout=timeout
    )

    if status not in (200, 401):
        raise HTTPException(
            status_code=status,
            detail=f"GetSystemDateAndTime failed: {text[:500]}",
        )

    result: dict[str, Any] = {}

    # Parse UTC date/time fields from SOAP response
    fields = {
        "year": r"<tt:Year>(\d+)</tt:Year>",
        "month": r"<tt:Month>(\d+)</tt:Month>",
        "day": r"<tt:Day>(\d+)</tt:Day>",
        "hour": r"<tt:Hour>(\d+)</tt:Hour>",
        "minute": r"<tt:Minute>(\d+)</tt:Minute>",
        "second": r"<tt:Second>(\d+)</tt:Second>",
    }
    parsed = {}
    for key, pattern in fields.items():
        m = re.search(pattern, text)
        if m:
            parsed[key] = int(m.group(1))

    if len(parsed) == 6:
        try:
            dt = datetime(
                parsed["year"],
                parsed["month"],
                parsed["day"],
                parsed["hour"],
                parsed["minute"],
                parsed["second"],
                tzinfo=UTC,
            )
            result["utc_datetime"] = dt.isoformat()
        except ValueError:
            pass

    tz_match = re.search(r"<tt:TimeZone><tt:TZ>([^<]+)</tt:TZ>", text)
    if tz_match:
        result["camera_timezone"] = tz_match.group(1)

    return result


async def set_system_datetime(
    ip: str,
    username: str,
    password: str,
    port: int = 80,
    scheme: str = "http",
) -> dict[str, Any]:
    """Push the NVR's current UTC clock to the camera via SetSystemDateAndTime.

    Uses Manual DateTimeType with the NVR's UTC time. Requires auth.
    """
    url = _device_url(ip, port, scheme)
    now = datetime.now(UTC)

    body = f"""<tds:SetSystemDateAndTime>
      <tds:DateTimeType>Manual</tds:DateTimeType>
      <tds:DaylightSavings>false</tds:DaylightSavings>
      <tds:UTCDateTime>
        <tt:Time>
          <tt:Hour>{now.hour}</tt:Hour>
          <tt:Minute>{now.minute}</tt:Minute>
          <tt:Second>{now.second}</tt:Second>
        </tt:Time>
        <tt:Date>
          <tt:Year>{now.year}</tt:Year>
          <tt:Month>{now.month}</tt:Month>
          <tt:Day>{now.day}</tt:Day>
        </tt:Date>
      </tds:UTCDateTime>
    </tds:SetSystemDateAndTime>"""

    status, text = await _onvif_request(url, body, username, password)

    if status == 401:
        raise HTTPException(status_code=401, detail="Authentication failed")
    if status != 200:
        raise HTTPException(
            status_code=status,
            detail=f"SetSystemDateAndTime failed: {text[:500]}",
        )

    return {"synced_utc": now.isoformat()}
