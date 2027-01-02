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
MediaMTX Admin Service

This module acts as an adapter to the MediaMTX Admin API v3 (see openapi.yaml).
Base must include /v3 (e.g., http://localhost:9997/v3).

Endpoints used:
- GET    /config/global                   Get global config
- PATCH  /config/global                   Update global config
- GET    /config/pathdefaults             Get path defaults
- PATCH  /config/pathdefaults             Update path defaults
- POST   /config/paths/add/{name}         Add path config, body: PathConf
- GET    /config/paths/get/{name}         Get path config
- PATCH  /config/paths/edit/{name}        Edit path config
- DELETE /config/paths/delete/{name}      Delete path config
- GET    /paths/list                      List active paths/streams
- GET    /paths/get/{name}                Get active path info
- GET    /recordings/list                 List recordings
- GET    /recordings/get/{name}/{segment} Get recording segment info
- DELETE /recordings/delete/{name}/{segment} Delete recording segment

This service maps our CameraConfig into PathConf fields and handles RTSP stream pushing.

NOTE: All public methods are async — callers must await them.
"""

import asyncio
import re
from collections.abc import Callable
from typing import Any

import httpx

from core.config import settings
from core.logging_config import mediamtx_logger
from core.short_lived_token import ShortLivedTokenCache
from services.storage_service import get_effective_recordings_base_path
from services.stream_service import _build_stream_name
from utils.path_mapper import get_mediamtx_recording_path
from utils.url_redaction import redact_url_credentials

# Shared timeout for all MediaMTX Admin API calls (seconds)
_TIMEOUT = httpx.Timeout(10.0)

#: unprovision_path: how often the delete is tried, and the pause before
#: the second try. One retry, because whatever it leaves behind is the
#: operator's to see in the audit, not something to loop on in a request.
_TEARDOWN_ATTEMPTS = 2
_TEARDOWN_RETRY_PAUSE_S = 0.5
# /v3/paths/list paging: 1000 paths (500 cameras) per request, and a ceiling
# so a misbehaving server can't keep the loop going forever.
_PATHS_PAGE_SIZE = 1000
_PATHS_MAX_PAGES = 50

_DURATION_DAY_PREFIX = re.compile(r"^(-?[0-9]+)d")
_DURATION_PART = re.compile(r"([0-9]+(?:\.[0-9]*)?|\.[0-9]+)(ns|us|\u00b5s|ms|s|m|h)")
_DURATION_UNITS_NS = {
    "ns": 1,
    "us": 1_000,
    "\u00b5s": 1_000,
    "ms": 1_000_000,
    "s": 1_000_000_000,
    "m": 60_000_000_000,
    "h": 3_600_000_000_000,
}
_MAX_DURATION_NS = (1 << 63) - 1
_MIN_DURATION_NS = -(1 << 63)
# Keep fractional parsing bounded consistently with the browser validator and
# below Python's default integer-string conversion limit.
_MAX_DURATION_FRACTION_DIGITS = 1_000
_DURATION_FIELDS = (
    "recordSegmentDuration",
    "recordPartDuration",
    "sourceOnDemandStartTimeout",
    "sourceOnDemandCloseAfter",
)


def _parse_mediamtx_duration_ns(value: Any) -> int:
    """Parse MediaMTX v1.15.4 duration syntax to signed 64-bit nanoseconds.

    MediaMTX adds an optional integer-day prefix to Go's time.ParseDuration
    syntax. Empty strings and zero are valid zero durations; negative values
    are also accepted by the parser. Day prefixes whose nanosecond value is
    outside int64 are rejected deliberately: MediaMTX v1.15.4's day arithmetic
    can overflow because it ignores ParseInt errors and multiplies unchecked.
    This keeps the accepted API range safe and identical in the UI and backend.
    """
    if value is None:
        return 0
    if not isinstance(value, str):
        raise ValueError("must be a duration string")
    if value == "" or value in {"0", "+0", "-0"}:
        return 0

    negative_days = False
    days_ns = 0
    day_match = _DURATION_DAY_PREFIX.match(value)
    if day_match:
        try:
            days = int(day_match.group(1))
        except ValueError as exc:
            raise ValueError("contains an invalid day value") from exc
        negative_days = days < 0
        days_ns = abs(days) * 86_400_000_000_000
        if days_ns > _MAX_DURATION_NS:
            raise ValueError("exceeds the supported duration range")
        value = value[day_match.end():]

    if not value:
        parsed_ns = 0
    else:
        sign = 1
        if value.startswith(("+", "-")):
            if value[0] == "-":
                sign = -1
            value = value[1:]
        if not value:
            raise ValueError("has invalid duration syntax or units")
        if value == "0":
            parsed_ns = 0
        else:
            parsed_ns = 0
            position = 0
            while position < len(value):
                match = _DURATION_PART.match(value, position)
                if match is None:
                    raise ValueError("has invalid duration syntax or units")
                whole, _, fraction = match.group(1).partition(".")
                if len(fraction) > _MAX_DURATION_FRACTION_DIGITS:
                    raise ValueError(
                        f"fraction exceeds {_MAX_DURATION_FRACTION_DIGITS} digits"
                    )
                try:
                    amount = int(whole or "0") * _DURATION_UNITS_NS[match.group(2)]
                    if fraction:
                        amount += int(fraction) * _DURATION_UNITS_NS[match.group(2)] // (10 ** len(fraction))
                except ValueError as exc:
                    raise ValueError("exceeds the supported duration range") from exc
                parsed_ns += amount
                if parsed_ns > _MAX_DURATION_NS + (1 if sign < 0 else 0):
                    raise ValueError("exceeds the supported duration range")
                position = match.end()
            parsed_ns *= sign

    if negative_days:
        parsed_ns = -(days_ns + parsed_ns)
    else:
        parsed_ns += days_ns
    if parsed_ns > _MAX_DURATION_NS or parsed_ns < _MIN_DURATION_NS:
        raise ValueError("exceeds the supported duration range")
    return int(parsed_ns)


def _path_conf_matches(current: Any, payload: dict[str, Any]) -> bool:
    """Whether MediaMTX's running path config already holds every value in
    ``payload``, so writing it would change nothing.

    Compared by value, not by spelling: MediaMTX hands durations back in Go's
    form ("60s" comes back as "1m0s"), and comparing the strings made every
    path look changed, so every core start rewrote every path, a full config
    reload each (#1367).
    """
    if not isinstance(current, dict):
        return False
    for key, wanted in payload.items():
        have = current.get(key)
        if have == wanted:
            continue
        if key in _DURATION_FIELDS:
            try:
                if _parse_mediamtx_duration_ns(have) == _parse_mediamtx_duration_ns(wanted):
                    continue
            except ValueError:
                pass
        return False
    return True


def _validate_pathdefaults_durations(payload: dict[str, Any]) -> None:
    """Validate submitted duration fields using MediaMTX v1.15.4 semantics."""
    for field in _DURATION_FIELDS:
        if field not in payload:
            continue
        try:
            duration_ns = _parse_mediamtx_duration_ns(payload[field])
        except ValueError as exc:
            raise ValueError(f"Invalid {field}: {exc}.") from exc
        # MediaMTX v1.15.4's Path.Validate only bounds segment duration above.
        if field == "recordSegmentDuration" and duration_ns > 86_400_000_000_000:
            raise ValueError(
                "Invalid recordSegmentDuration: maximum segment duration is 1 day."
            )


def _pathdefaults_patch_failure(result: dict[str, Any]) -> tuple[int, str] | None:
    """Map a MediaMTX path-defaults result to an HTTP error, if it failed."""
    if result.get("status") == "ok":
        return None
    details = result.get("details")
    message = result.get("message")
    if isinstance(details, dict):
        message = details.get("error") or details.get("message") or message
    if not message:
        message = "MediaMTX rejected the path defaults update"
    status_code = 503 if result.get("status") == "no_admin_api" else 502
    return status_code, str(message)

# Fields containing sensitive data (hooks with hardcoded secrets) - COMPLETELY HIDDEN from UI
SENSITIVE_HOOK_FIELDS = [
    "runOnInit",
    "runOnInitRestart",
    "runOnDemand",
    "runOnDemandRestart",
    "runOnDemandStartTimeout",
    "runOnDemandCloseAfter",
    "runOnUnDemand",
    "runOnConnect",
    "runOnConnectRestart",
    "runOnDisconnect",
    "runOnReady",
    "runOnReadyRestart",
    "runOnNotReady",
    "runOnRead",
    "runOnReadRestart",
    "runOnUnread",
    "runOnRecordSegmentCreate",
    "runOnRecordSegmentComplete",
]

# Infrastructure fields that should be READ-ONLY (not editable by users)
READ_ONLY_INFRASTRUCTURE_FIELDS = [
    # Authentication - managed by backend
    "authMethod",
    "authInternalUsers",
    "authHTTPAddress",
    "authHTTPExclude",
    "authJWTJWKS",
    "authJWTJWKSFingerprint",
    "authJWTClaimKey",
    "authJWTExclude",
    "authJWTInHTTPQuery",
    # Admin API - infrastructure only
    "api",
    "apiAddress",
    "apiEncryption",
    "apiServerKey",
    "apiServerCert",
    "apiAllowOrigins",
    "apiTrustedProxies",
    # Metrics - infrastructure only
    "metrics",
    "metricsAddress",
    "metricsEncryption",
    "metricsServerKey",
    "metricsServerCert",
    "metricsAllowOrigins",
    "metricsTrustedProxies",
    # PPROF - infrastructure only
    "pprof",
    "pprofAddress",
    "pprofEncryption",
    "pprofServerKey",
    "pprofServerCert",
    "pprofAllowOrigins",
    "pprofTrustedProxies",
    # Playback API - infrastructure only
    "playback",
    "playbackAddress",
    "playbackEncryption",
    "playbackServerKey",
    "playbackServerCert",
    "playbackAllowOrigins",
    "playbackTrustedProxies",
    # Network bindings - infrastructure only
    "rtspAddress",
    "rtspsAddress",
    "rtpAddress",
    "rtcpAddress",
    "srtpAddress",
    "srtcpAddress",
    "multicastIPRange",
    "multicastRTPPort",
    "multicastRTCPPort",
    "multicastSRTPPort",
    "multicastSRTCPPort",
    "rtspServerKey",
    "rtspServerCert",
    "rtmpAddress",
    "rtmpsAddress",
    "rtmpServerKey",
    "rtmpServerCert",
    "hlsAddress",
    "hlsServerKey",
    "hlsServerCert",
    "webrtcAddress",
    "webrtcServerKey",
    "webrtcServerCert",
    "webrtcLocalUDPAddress",
    "webrtcLocalTCPAddress",
    "webrtcIPsFromInterfaces",
    "webrtcIPsFromInterfacesList",
    "webrtcAdditionalHosts",
    "webrtcICEServers2",
    "srtAddress",
    # Logging - infrastructure only
    "logLevel",
    "logDestinations",
    "logFile",
    "sysLogPrefix",
]


def _filter_sensitive_config(config: dict[str, Any]) -> dict[str, Any]:
    """
    Remove sensitive hook fields from configuration before sending to frontend.
    These fields contain hardcoded secrets and should never be exposed to the UI.

    Args:
        config: Raw configuration from MediaMTX API

    Returns:
        Filtered configuration with sensitive fields removed
    """
    if not isinstance(config, dict):
        return config

    filtered = config.copy()

    # Remove all sensitive hook fields completely
    for field in SENSITIVE_HOOK_FIELDS:
        if field in filtered:
            del filtered[field]

    # Also remove read-only infrastructure fields to reduce clutter
    for field in READ_ONLY_INFRASTRUCTURE_FIELDS:
        if field in filtered:
            del filtered[field]

    return filtered


def _validate_patch_payload(payload: dict[str, Any]) -> None:
    """
    Validate that PATCH request doesn't try to modify protected fields.
    Raises HTTPException if forbidden fields are present.

    Args:
        payload: User-submitted configuration changes

    Raises:
        ValueError: If payload contains forbidden fields
    """
    if not isinstance(payload, dict):
        return

    # Check for sensitive hook fields
    forbidden_hooks = set(payload.keys()) & set(SENSITIVE_HOOK_FIELDS)
    if forbidden_hooks:
        raise ValueError(
            f"Cannot modify protected hook fields: {', '.join(sorted(forbidden_hooks))}. "
            f"These are managed internally by the system."
        )

    # Check for read-only infrastructure fields
    forbidden_infra = set(payload.keys()) & set(READ_ONLY_INFRASTRUCTURE_FIELDS)
    if forbidden_infra:
        raise ValueError(
            f"Cannot modify read-only infrastructure fields: {', '.join(sorted(forbidden_infra))}. "
            f"These are managed by system configuration."
        )


class MediaMtxAdminService:
    """Async HTTP client wrapper for MediaMTX admin API v3."""

    #: Cached admin JWT. create_admin_token() mints a 5-minute token and
    #: signing is RSA, so minting one per call would put a signature on
    #: every path read. Refreshed a minute early, because a token that
    #: expires in flight is a 401 on a real operation; and re-minted at
    #: once when the wall clock jumps (issue #1023).
    _token_cache = ShortLivedTokenCache(reuse_s=240.0)

    @classmethod
    def _admin_token(cls) -> str | None:
        """A JWT that authorises the Control API, or None if we cannot
        mint one (no keys yet — core is still starting)."""
        if settings.mediamtx_admin_token:
            # An operator pointing at an EXTERNAL MediaMTX with its own
            # static credential still wins: their token is not ours to
            # replace.
            return settings.mediamtx_admin_token
        from services.mediamtx_jwt_service import MediaMtxJwtService

        try:
            return cls._token_cache.get(
                lambda: MediaMtxJwtService.create_admin_token(expiry_minutes=5))
        except Exception as exc:  # noqa: BLE001
            # Do not fail the call here — let MediaMTX answer 401 and
            # the caller's own error path report it. The one time
            # this legitimately happens is the first seconds after
            # boot, before core has written its signing key.
            mediamtx_logger.warning(
                "could not mint a MediaMTX admin token: %s", exc)
            return None

    @classmethod
    def _headers(cls) -> dict[str, str]:
        """Authorise every Control API call.

        This used to send a bearer token only when
        ``settings.mediamtx_admin_token`` was set, and nothing in the
        deployment ever set it — so core talked to an API that was
        simply unauthenticated, protected by "only we can reach it".
        That stopped being true when mediamtx joined the apps network:
        `/v3/config/pathdefaults/get` returns the hook commands, which
        carry MEDIAMTX_SECRET, and `/v3/config/paths/add` accepts
        runOnInit — arbitrary commands inside a container holding the
        recordings volume. Every call site in this module goes through
        here, so authorising it here authorises all of them.
        """
        headers = {"Content-Type": "application/json"}
        token = cls._admin_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    @staticmethod
    def is_configured() -> bool:
        return bool(settings.mediamtx_admin_api)

    @staticmethod
    def _base() -> str:
        return settings.mediamtx_admin_api.rstrip("/")

    @staticmethod
    def _normalize_record_path(path_value: str | None) -> str:
        """Ensure recordPath contains %path and a time placeholder.
        - Must contain %path (stream name)
        - Must contain either %s OR all of %Y %m %d %H %M %S and %f
        If missing, append required segments safely.
        """
        val = (path_value or "").strip()

        def _canonical() -> str:
            # Layout: cam-<id>/YYYY-MM-DD/HH/MM-SS-ffffff.mp4, local-time-
            # named (see services.recording_paths.NEW_LAYOUT_RECORD_PATH).
            host_path = get_effective_recordings_base_path()
            container_path = get_mediamtx_recording_path(host_path)
            return f"{container_path}/%path/%Y-%m-%d/%H/%M-%S-%f"

        if not val:
            return _canonical()

        has_time = "%s" in val or all(
            tok in val for tok in ("%Y", "%m", "%d", "%H", "%M", "%S")
        )

        # Missing %path. If the value ALREADY ends in a time template, blindly
        # appending %path would put the camera name AFTER the timestamp —
        # every clip nested in its own directory with a filename the timeline
        # parser can't read (the exact bug that shipped once). Refuse to
        # guess: rebuild the canonical layout instead.
        if "%path" not in val:
            if has_time:
                mediamtx_logger.warning(
                    "recordPath %r has a time template but no %%path — "
                    "rebuilding as the canonical layout instead of appending",
                    path_value,
                )
                return _canonical()
            if not val.endswith("/"):
                val += "/"
            val += "%path"

        # ensure time placeholder
        if "%s" in val:
            return val
        required = ["%Y", "%m", "%d", "%H", "%M", "%S"]
        if all(tok in val for tok in required):
            # Check if %f is present, if not add it
            if "%f" not in val:
                val += "-%f"
            return val
        # append time suffix with %f (current date/hour layout)
        if not val.endswith("/"):
            val += "/"
        val += "%Y-%m-%d/%H/%M-%S-%f"
        return val

    @staticmethod
    def _map_conf(config: dict[str, Any]) -> dict[str, Any]:
        """Map our CameraConfig dict to MediaMTX PathConf schema (flat fields)."""
        conf: dict[str, Any] = {}
        if config.get("source_type") == "publisher":
            # A webcam publishes INTO the path (browser WHIP, host helper):
            # MediaMTX pulls nothing, so no source URL and no RTSP transport.
            # Said explicitly rather than left to pathDefaults, so a replace
            # of a path that once had a URL source really drops it.
            conf["source"] = "publisher"
            # A USB webcam MediaMTX serves itself (services/local_webcams):
            # it runs the capture and restarts it when the camera is
            # unplugged and plugged back.
            if config.get("run_on_init"):
                conf["runOnInit"] = str(config["run_on_init"])
                conf["runOnInitRestart"] = True
        else:
            source_url = config.get("source_url") or config.get("source")
            if source_url:
                conf["source"] = source_url
            rtsp_transport = config.get("rtsp_transport") or config.get("rtspTransport")
            if rtsp_transport:
                conf["rtspTransport"] = rtsp_transport
        # Recording
        recording_enabled = None
        record_path_value = None
        segment_seconds_value = None
        if "recording" in config and isinstance(config.get("recording"), dict):
            rec = config["recording"]
            recording_enabled = rec.get("enabled")
            record_path_value = rec.get("path")
            segment_seconds_value = rec.get("segment_seconds")
        else:
            record_path_value = config.get("recording_path")
            segment_seconds_value = config.get("recording_segment_seconds")
            recording_enabled = config.get("recording_enabled")
        if recording_enabled is not None:
            conf["record"] = bool(recording_enabled)
        if record_path_value is not None:
            conf["recordPath"] = MediaMtxAdminService._normalize_record_path(
                record_path_value
            )
        if segment_seconds_value:
            conf["recordSegmentDuration"] = f"{int(segment_seconds_value)}s"
        return conf

    # ------------------------------------------------------------------
    # Internal helper: convert an httpx.Response into our standard result
    # ------------------------------------------------------------------
    @staticmethod
    def _to_result(path: str, resp: httpx.Response) -> dict[str, Any]:
        try:
            data = resp.json()
        except Exception:
            data = {"text": resp.text}
        return {
            "path": path,
            "status": "ok" if resp.is_success else "error",
            "http_status": resp.status_code,
            "details": data,
        }

    # === GLOBAL CONFIGURATION ===

    @staticmethod
    async def global_get() -> dict[str, Any]:
        """Get global MediaMTX configuration (filtered to hide sensitive hooks and read-only fields)."""
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "message": "mediamtx_admin_api not configured",
            }

        url = MediaMtxAdminService._base() + "/config/global/get"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(url, headers=MediaMtxAdminService._headers())
            result = MediaMtxAdminService._to_result("global", resp)

            # Filter sensitive and read-only fields before returning to frontend
            if result.get("status") == "ok" and "details" in result:
                result["details"] = _filter_sensitive_config(result["details"])

            return result
        except Exception as e:
            return {"status": "error", "message": f"Request failed: {e!s}"}

    @staticmethod
    async def global_patch(payload: dict[str, Any]) -> dict[str, Any]:
        """Update global MediaMTX configuration (validates that protected fields are not modified)."""
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "message": "mediamtx_admin_api not configured",
            }

        # Validate that user isn't trying to modify protected fields
        try:
            _validate_patch_payload(payload)
        except ValueError as e:
            return {"status": "error", "message": str(e)}

        url = MediaMtxAdminService._base() + "/config/global/patch"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.patch(
                    url, json=payload, headers=MediaMtxAdminService._headers()
                )
            return MediaMtxAdminService._to_result("global", resp)
        except Exception as e:
            return {"status": "error", "message": f"Request failed: {e!s}"}

    @staticmethod
    async def set_webrtc_ice_servers(ice_servers: list[dict[str, Any]]) -> dict[str, Any]:
        """Set MediaMTX's WebRTC ICE servers (``webrtcICEServers2``).

        This field is in READ_ONLY_INFRASTRUCTURE_FIELDS on purpose — the generic
        admin PATCH must not expose it — but OpenNVR itself owns it via the
        WebRTC settings page, so this dedicated method patches it directly,
        skipping the user-facing read-only guard. NOTE the key is
        ``webrtcICEServers2`` (the current MediaMTX key), not ``webrtcICEServers``.
        """
        if not MediaMtxAdminService.is_configured():
            return {"status": "no_admin_api"}
        url = MediaMtxAdminService._base() + "/config/global/patch"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.patch(
                    url,
                    json={"webrtcICEServers2": ice_servers},
                    headers=MediaMtxAdminService._headers(),
                )
            return MediaMtxAdminService._to_result("global", resp)
        except Exception as e:
            return {"status": "error", "message": f"Request failed: {e!s}"}

    @staticmethod
    async def set_webrtc_additional_hosts(hosts: list[str]) -> dict[str, Any]:
        """Set the ICE host addresses MediaMTX advertises (``webrtcAdditionalHosts``).

        Same shape and rationale as ``set_webrtc_ice_servers`` above: the field
        is in READ_ONLY_INFRASTRUCTURE_FIELDS so the generic admin PATCH cannot
        reach it, but OpenNVR owns it, so this dedicated method patches it
        directly. PATCH (not set) so env-supplied global config survives.

        Called from the MediaMTX startup hook on every MediaMTX start, which is
        what makes the value survive a container recreate — see
        services/webrtc_ice_host_service.py.
        """
        if not MediaMtxAdminService.is_configured():
            return {"status": "no_admin_api"}
        url = MediaMtxAdminService._base() + "/config/global/patch"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.patch(
                    url,
                    json={"webrtcAdditionalHosts": hosts},
                    headers=MediaMtxAdminService._headers(),
                )
            return MediaMtxAdminService._to_result("global", resp)
        except Exception as e:
            return {"status": "error", "message": f"Request failed: {e!s}"}

    @staticmethod
    async def kick_path_sessions(path_names: list[str]) -> dict[str, Any]:
        """End every RTSP and RTSPS session, publishing or reading, on these
        paths.

        A publish JWT is checked only when a session starts, so taking a
        publisher's access away (a provider revoked, or its licence ended)
        needs its running sessions closed as well, or the stream carries on
        until the link drops. Both RTSP and RTSPS sessions are swept.

        Returns ``{"status": "ok" | "partial" | "no_admin_api", "kicked":
        [...], "errors": [...]}``; a list that fails is reported, and the
        other kind is still swept."""
        if not MediaMtxAdminService.is_configured():
            return {"status": "no_admin_api", "kicked": [], "errors": []}
        wanted = {p for p in path_names if p}
        kicked: list[str] = []
        errors: list[str] = []
        if not wanted:
            return {"status": "ok", "kicked": kicked, "errors": errors}
        base = MediaMtxAdminService._base()
        headers = MediaMtxAdminService._headers()
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                for kind in ("rtspsessions", "rtspssessions"):
                    page = 0
                    while True:
                        resp = await client.get(
                            f"{base}/{kind}/list",
                            params={"page": page, "itemsPerPage": 200},
                            headers=headers,
                        )
                        if resp.status_code != 200:
                            errors.append(f"{kind}/list: HTTP {resp.status_code}")
                            break
                        data = resp.json() or {}
                        for item in data.get("items") or []:
                            if item.get("path") not in wanted or not item.get("id"):
                                continue
                            kick = await client.post(
                                f"{base}/{kind}/kick/{item['id']}", headers=headers
                            )
                            label = f"{kind}:{item['id']}:{item.get('path')}"
                            if kick.status_code == 200:
                                kicked.append(label)
                            else:
                                errors.append(f"{label}: HTTP {kick.status_code}")
                        page += 1
                        if page >= int(data.get("pageCount") or 0):
                            break
        except Exception as e:  # noqa: BLE001 - reported to the caller
            errors.append(f"request failed: {e!s}")
        if kicked:
            mediamtx_logger.info("Kicked MediaMTX sessions: %s", kicked)
        return {"status": "ok" if not errors else "partial", "kicked": kicked, "errors": errors}

    # === PATH DEFAULTS ===

    @staticmethod
    async def pathdefaults_get() -> dict[str, Any]:
        """Get path defaults configuration (filtered to hide sensitive hooks and read-only fields)."""
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "message": "mediamtx_admin_api not configured",
            }

        url = MediaMtxAdminService._base() + "/config/pathdefaults/get"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(url, headers=MediaMtxAdminService._headers())
            result = MediaMtxAdminService._to_result("pathdefaults", resp)

            # Filter sensitive and read-only fields before returning to frontend
            if result.get("status") == "ok" and "details" in result:
                result["details"] = _filter_sensitive_config(result["details"])

            return result
        except Exception as e:
            return {"status": "error", "message": f"Request failed: {e!s}"}

    @staticmethod
    async def pathdefaults_patch(payload: dict[str, Any]) -> dict[str, Any]:
        """Update path defaults configuration (validates that protected fields are not modified)."""
        _validate_pathdefaults_durations(payload)
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "message": "mediamtx_admin_api not configured",
            }

        # Preserve the result-dict contract used by non-router callers.
        try:
            _validate_patch_payload(payload)
        except ValueError as exc:
            return {"status": "error", "message": str(exc), "validation_error": True}

        url = MediaMtxAdminService._base() + "/config/pathdefaults/patch"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.patch(
                    url, json=payload, headers=MediaMtxAdminService._headers()
                )
            return MediaMtxAdminService._to_result("pathdefaults", resp)
        except Exception as e:
            return {"status": "error", "message": f"Request failed: {e!s}"}

    # === PATH MANAGEMENT ===

    @staticmethod
    async def patch_path(
        camera_id: int,
        camera_ip: str,
        payload: dict[str, Any],
        *,
        transport_security: str | None = None,
    ) -> dict[str, Any]:
        """Update specific path configuration (protected fields are not modified).

        Re-runs the transport policy gate when the payload mutates ``source``,
        so a PATCH can't re-introduce plaintext rtsp:// on an rtsps_required
        camera. See V-003.
        """
        # Only gate when the source URL changes; record/hook-only patches
        # are policy-neutral and pass through.
        if transport_security is not None and isinstance(payload, dict):
            new_source = payload.get("source")
            if new_source:
                from services.transport_probe_service import (
                    enforce_transport_policy,
                )

                enforce_transport_policy(
                    transport_security, new_source, camera_id=camera_id
                )

        name = _build_stream_name(settings.mediamtx_stream_prefix, camera_id, camera_ip)
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "path": name,
                "message": "mediamtx_admin_api not configured",
            }

        # Validate that user isn't trying to modify protected fields
        try:
            _validate_patch_payload(payload)
        except ValueError as e:
            return {"status": "error", "path": name, "message": str(e)}

        url = MediaMtxAdminService._base() + f"/config/paths/patch/{name}"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.patch(
                    url, json=payload, headers=MediaMtxAdminService._headers()
                )
            return MediaMtxAdminService._to_result(name, resp)
        except Exception as e:
            return {
                "status": "error",
                "path": name,
                "message": f"Request failed: {e!s}",
            }

    @staticmethod
    async def patch_path_by_name(
        path_name: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Update specific path configuration by path name directly."""
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "path": path_name,
                "message": "mediamtx_admin_api not configured",
            }

        url = MediaMtxAdminService._base() + f"/config/paths/patch/{path_name}"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.patch(
                    url, json=payload, headers=MediaMtxAdminService._headers()
                )
            return MediaMtxAdminService._to_result(path_name, resp)
        except Exception as e:
            return {
                "status": "error",
                "path": path_name,
                "message": f"Request failed: {e!s}",
            }

    # === ACTIVE STREAMS ===

    @staticmethod
    async def list_active_paths() -> dict[str, Any]:
        """List all active paths/streams."""
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "message": "mediamtx_admin_api not configured",
            }

        # MediaMTX pages this list (100 items by default) and every camera
        # holds two paths, main and -sub: reading one page saw ~50 cameras
        # and the status reconciler marked the rest offline (#671). Walk
        # every page and hand back one list, as if it were never paged.
        url = MediaMtxAdminService._base() + "/paths/list"
        items: list[Any] = []
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                for page in range(_PATHS_MAX_PAGES):
                    resp = await client.get(
                        url,
                        headers=MediaMtxAdminService._headers(),
                        params={"itemsPerPage": _PATHS_PAGE_SIZE, "page": page},
                    )
                    result = MediaMtxAdminService._to_result("paths", resp)
                    if result["status"] != "ok":
                        # A partial list would read as cameras gone offline;
                        # fail the whole call so callers skip this pass.
                        return result
                    details = result["details"] if isinstance(result["details"], dict) else {}
                    items.extend(details.get("items") or [])
                    if page + 1 >= int(details.get("pageCount") or 1):
                        break
                else:
                    return {
                        "status": "error",
                        "message": f"paths/list still paging after {_PATHS_MAX_PAGES} pages",
                    }
            result["details"] = {**details, "items": items,
                                 "itemCount": len(items), "pageCount": 1}
            return result
        except Exception as e:
            return {"status": "error", "message": f"Request failed: {e!s}"}

    @staticmethod
    async def get_active_path(camera_id: int, camera_ip: str) -> dict[str, Any]:
        """Get active path/stream information."""
        name = _build_stream_name(settings.mediamtx_stream_prefix, camera_id, camera_ip)
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "path": name,
                "message": "mediamtx_admin_api not configured",
            }

        url = MediaMtxAdminService._base() + f"/paths/get/{name}"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(url, headers=MediaMtxAdminService._headers())
            return MediaMtxAdminService._to_result(name, resp)
        except Exception as e:
            return {
                "status": "error",
                "path": name,
                "message": f"Request failed: {e!s}",
            }

    @staticmethod
    async def get_active_path_info(path_name: str) -> dict[str, Any]:
        """Get active path/stream information by path name."""
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "path": path_name,
                "message": "mediamtx_admin_api not configured; no-op",
            }
        url = MediaMtxAdminService._base() + f"/paths/get/{path_name}"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(url, headers=MediaMtxAdminService._headers())
            return MediaMtxAdminService._to_result(path_name, resp)
        except Exception as e:
            return {
                "status": "error",
                "path": path_name,
                "message": f"Request failed: {e!s}",
            }

    # === RECORDING MANAGEMENT ===

    @staticmethod
    async def list_recordings(
        camera_id: int = None, camera_ip: str = None
    ) -> dict[str, Any]:
        """List all recordings or for a specific camera."""
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "message": "mediamtx_admin_api not configured",
            }

        url = MediaMtxAdminService._base() + "/recordings/list"
        if camera_id and camera_ip:
            path_name = _build_stream_name(
                settings.mediamtx_stream_prefix, camera_id, camera_ip
            )
            url += f"?path={path_name}"

        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(url, headers=MediaMtxAdminService._headers())
            return MediaMtxAdminService._to_result("recordings", resp)
        except Exception as e:
            return {"status": "error", "message": f"Request failed: {e!s}"}

    @staticmethod
    async def get_recording_segment(
        camera_id: int, camera_ip: str, segment: str
    ) -> dict[str, Any]:
        """Get information about a specific recording segment."""
        name = _build_stream_name(settings.mediamtx_stream_prefix, camera_id, camera_ip)
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "path": name,
                "segment": segment,
                "message": "mediamtx_admin_api not configured",
            }

        url = MediaMtxAdminService._base() + f"/recordings/get/{name}"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(url, headers=MediaMtxAdminService._headers())
            return MediaMtxAdminService._to_result(f"{name}/{segment}", resp)
        except Exception as e:
            return {
                "status": "error",
                "path": name,
                "segment": segment,
                "message": f"Request failed: {e!s}",
            }

    @staticmethod
    async def delete_recording_segment(
        camera_id: int, camera_ip: str, segment: str
    ) -> dict[str, Any]:
        """Delete a specific recording segment."""
        name = _build_stream_name(settings.mediamtx_stream_prefix, camera_id, camera_ip)
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "path": name,
                "segment": segment,
                "message": "mediamtx_admin_api not configured",
            }

        # MediaMTX uses query parameters for deletesegment endpoint
        url = (
            MediaMtxAdminService._base()
            + f"/recordings/deletesegment?path={name}&start={segment}"
        )
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.delete(url, headers=MediaMtxAdminService._headers())
            return MediaMtxAdminService._to_result(f"{name}/{segment}", resp)
        except Exception as e:
            return {
                "status": "error",
                "path": name,
                "segment": segment,
                "message": f"Request failed: {e!s}",
            }

    # === RTSP STREAM PUSHING ===

    @staticmethod
    async def upsert_path(
        camera_id: int,
        camera_ip: str,
        config: dict[str, Any],
        *,
        transport_security: str | None = None,
    ) -> dict[str, Any]:
        """Add the camera's path, or replace it in place if it already exists.

        The idempotent entry point every provisioner should use. ``add`` alone
        is not enough: for a camera that is already streaming, MediaMTX answers
        "path already exists" and the new configuration is silently dropped —
        which is why editing a camera used to leave the media server on the old
        source URL forever.

        The conflict is resolved with ``POST /config/paths/replace``, a single
        config transaction, NOT unprovision + re-provision: the latter is two
        reloads with a window where the path doesn't exist at all, and a re-add
        that loses the race with MediaMTX's listener reload leaves the camera
        with no path (issue #218). ``replace_path`` also short-circuits to a
        true no-op when the running config already matches, so a re-provision
        with unchanged settings costs one GET and causes no stream blip.

        ``TransportPolicyViolation`` is raised by the gate inside
        ``provision_path``/``replace_path`` before any HTTP, and deliberately
        propagates: callers decide whether that refuses the whole operation.
        """
        result = await MediaMtxAdminService.provision_path(
            camera_id, camera_ip, config, transport_security=transport_security
        )

        # Substring match, lowercased — same leniency as the startup service's
        # check, so a MediaMTX rewording of the error only has to be tracked in
        # one place.
        error_text = str(result.get("details", {}).get("error", "")).lower()
        if result.get("status") == "error" and "already exists" in error_text:
            result = await MediaMtxAdminService.replace_path(
                camera_id,
                camera_ip,
                config,
                transport_security=transport_security,
            )
            if result.get("status") == "ok":
                result["action"] = (
                    "rtsp_stream_unchanged" if result.get("unchanged")
                    else "rtsp_stream_replaced"
                )
            else:
                result["action"] = "replace_failed"

        return result

    @staticmethod
    async def push_rtsp_stream(
        camera_id: int,
        camera_ip: str,
        rtsp_url: str,
        enable_recording: bool = False,
        rtsp_transport: str = "tcp",
        recording_segment_seconds: int = settings.recording_segment_seconds,
        recording_path: str | None = None,
        transport_security: str | None = None,
    ) -> dict[str, Any]:
        """Push RTSP stream to MediaMTX and optionally enable recording.

        ``transport_security`` is threaded through to ``provision_path``, where
        the enforcement gate lives (this is one of its four callers). See V-003.

        NVR policy note: recording is mandatory, but that is enforced at the
        HTTP entry points (the provisioning routers) rather than here — this
        service stays policy-neutral so unit tests can exercise it without a DB,
        and so ``enable_recording`` keeps meaning what it says. Callers that
        provision a real camera (routers, CameraService) pass True.
        """
        # First provision the path with RTSP source
        config = {
            "source_url": rtsp_url,
            "rtsp_transport": rtsp_transport,
            "recording": MediaMtxAdminService._recording_block(
                enable_recording, recording_path, recording_segment_seconds
            ),
        }

        result = await MediaMtxAdminService.upsert_path(
            camera_id, camera_ip, config, transport_security=transport_security
        )

        if result.get("status") == "ok":
            if "action" not in result:
                result["action"] = "rtsp_stream_pushed"
            result["rtsp_url"] = rtsp_url
            result["recording_enabled"] = enable_recording
            result["rtsp_transport"] = rtsp_transport
            result["recording_segment_seconds"] = recording_segment_seconds

        return result

    @staticmethod
    def _recording_block(
        enable_recording: bool,
        recording_path: str | None,
        recording_segment_seconds: int,
    ) -> dict[str, Any]:
        """The ``recording`` part of a path config, shared by both sources."""
        if not enable_recording:
            return {"enabled": False}
        if recording_path:
            final_recording_path = recording_path
        else:
            # User-configured recordings root, as MediaMTX sees it.
            host_path = get_effective_recordings_base_path()
            container_path = get_mediamtx_recording_path(host_path)
            final_recording_path = f"{container_path}/%path/%Y-%m-%d/%H/%M-%S-%f"
        return {
            "enabled": True,
            "path": final_recording_path,
            "segment_seconds": recording_segment_seconds,
            "format": "fmp4",
        }

    @staticmethod
    async def push_publisher_path(
        camera_id: int,
        camera_ip: str,
        enable_recording: bool = False,
        recording_segment_seconds: int = settings.recording_segment_seconds,
        recording_path: str | None = None,
        run_on_init: str | None = None,
        substream: bool = False,
    ) -> dict[str, Any]:
        """Provision a webcam camera's path: ``source: publisher``.

        ``run_on_init`` is the capture command for a webcam MediaMTX serves
        itself; ``substream`` also provisions ``<path>-sub`` as a publisher
        path (the same ffmpeg feeds both: MediaMTX's own, or the host
        agent's), with no recording. Both come from
        ``local_webcams.provisioning_for``.

        The path waits for a browser (WHIP) or the host agent (RTSP) to
        publish into it; recording, hooks and readers work as for any camera.
        No transport policy (there is no source URL to check).
        """
        config: dict[str, Any] = {
            "source_type": "publisher",
            "recording": MediaMtxAdminService._recording_block(
                enable_recording, recording_path, recording_segment_seconds
            ),
        }
        if run_on_init:
            config["run_on_init"] = run_on_init
        if substream:
            # provision_path / replace_path create the sub through
            # _provision_substream, as they do for every other caller.
            config["substream"] = True
        result = await MediaMtxAdminService.upsert_path(camera_id, camera_ip, config)
        if result.get("status") == "ok":
            result.setdefault("action", "publisher_path_pushed")
            result["recording_enabled"] = enable_recording
            result["recording_segment_seconds"] = recording_segment_seconds
        return result

    @staticmethod
    async def _push_publisher_substream(camera_id: int, camera_ip: str) -> None:
        """``<path>-sub`` for a webcam whose ffmpeg also publishes a sub
        (MediaMTX's own for a Linux USB webcam, the host agent's on Docker
        Desktop): a publisher path, no recording (a view-and-detect tap, like
        an IP camera's sub). Add, or replace in place."""
        from services.stream_service import substream_name
        name = _build_stream_name(settings.mediamtx_stream_prefix, camera_id, camera_ip)
        sub = substream_name(name)
        payload = {"source": "publisher", "record": False}
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(
                MediaMtxAdminService._base() + f"/config/paths/add/{sub}",
                json=payload, headers=MediaMtxAdminService._headers())
            if not resp.is_success and "already exists" in resp.text:
                resp = await client.post(
                    MediaMtxAdminService._base() + f"/config/paths/replace/{sub}",
                    json=payload, headers=MediaMtxAdminService._headers())
        mediamtx_logger.log_action(
            "mediamtx.substream_provisioned", camera_id=camera_id,
            message=f"Provisioned webcam substream path {sub}",
            extra_data={"path": sub, "http_status": resp.status_code, "source": "publisher"})

    # === ORIGINAL METHODS ===

    @staticmethod
    async def provision_path(
        camera_id: int,
        camera_ip: str,
        config: dict[str, Any],
        *,
        transport_security: str | None = None,
    ) -> dict[str, Any]:
        """Provision a MediaMTX path for a camera.

        The single choke point for camera-fed paths, so the transport-policy
        gate runs here and covers every caller. ``transport_security=None``
        skips the check (initial camera-create, before the probe). See V-003.
        """
        # Enforcement gate, before any MediaMTX HTTP so a refusal costs no
        # network and leaves MediaMTX untouched.
        if transport_security is not None:
            from services.transport_probe_service import enforce_transport_policy

            enforce_transport_policy(
                transport_security,
                config.get("source_url") if isinstance(config, dict) else None,
                camera_id=camera_id,
            )

        name = _build_stream_name(settings.mediamtx_stream_prefix, camera_id, camera_ip)

        mediamtx_logger.log_action(
            "mediamtx.provision_path_start",
            camera_id=camera_id,
            message=f"Provisioning MediaMTX path for camera {camera_id}",
            extra_data={
                "camera_id": camera_id,
                "camera_ip": camera_ip,
                "path_name": name,
                "config": config,
                "transport_security": transport_security,
            },
        )

        if not MediaMtxAdminService.is_configured():
            mediamtx_logger.log_action(
                "mediamtx.provision_path_no_config",
                camera_id=camera_id,
                message=f"MediaMTX admin API not configured for path: {name}",
                extra_data={"path": name},
            )
            return {
                "status": "no_admin_api",
                "path": name,
                "details": {
                    "message": "mediamtx_admin_api not configured; no-op",
                    "hint": "Set MEDIAMTX_ADMIN_API (e.g., http://localhost:9997/v3) to enable provisioning",
                },
            }

        # A source whose RTSP login the camera refuses is never handed to
        # MediaMTX: it would retry it every few seconds and lock the camera's
        # account (services/rtsp_login_hold.py).
        from services import rtsp_login_hold

        held = await rtsp_login_hold.gate(camera_id, name, config)
        if held is not None:
            return held

        url = MediaMtxAdminService._base() + f"/config/paths/add/{name}"
        payload = MediaMtxAdminService._map_conf(config)

        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.post(
                    url, json=payload, headers=MediaMtxAdminService._headers()
                )
            result = MediaMtxAdminService._to_result(name, resp)

            if result.get("http_status") in [200, 201]:
                mediamtx_logger.log_action(
                    "mediamtx.provision_path_success",
                    camera_id=camera_id,
                    message=f"MediaMTX path provisioned successfully: {name}",
                    extra_data={
                        "path": name,
                        "http_status": result.get("http_status"),
                        "result": result,
                    },
                )
            elif "already exists" in str(
                result.get("details", {}).get("error", "")
            ).lower():
                # Not a failure: `add` is the first leg of upsert_path, and for
                # any camera that is already streaming the path is expected to
                # exist — the caller resolves it with a replace. Logging this at
                # ERROR put one line per camera in the log on every boot, which
                # is how real provisioning errors get tuned out.
                mediamtx_logger.log_action(
                    "mediamtx.provision_path_exists",
                    camera_id=camera_id,
                    message=f"MediaMTX path already exists, replacing in place: {name}",
                    extra_data={"path": name, "http_status": result.get("http_status")},
                )
            else:
                mediamtx_logger.error(
                    f"MediaMTX path provisioning failed: {name}",
                    extra={
                        "camera_id": camera_id,
                        "path": name,
                        "http_status": result.get("http_status"),
                        "result": result,
                        "action": "mediamtx.provision_path_failed",
                    },
                )

            # Best-effort low-res substream path. Provisioned WHENEVER a sub
            # source exists (stored substream_url or a derivable vendor
            # convention) — not only for the agent live view: Tier-0's
            # detect-pipeline taps this path to decode the cheap stream
            # instead of the full main stream (the ~5x CPU difference its
            # README documents). The path is sourceOnDemand, so it costs
            # nothing until something actually pulls it, and
            # settings.agent_live_use_substream stays what it always was:
            # the AGENT's choice of which path to WATCH, not a gate on the
            # path existing. A sub failure must NEVER affect the main
            # path's result — consumers fall back to the main stream.
            if result.get("http_status") in (200, 201):
                try:
                    await MediaMtxAdminService._provision_substream(
                        camera_id, camera_ip, config
                    )
                except Exception:  # pragma: no cover - defensive
                    mediamtx_logger.warning(
                        f"substream provisioning raised for {name}; main path unaffected",
                        extra={"camera_id": camera_id, "path": name,
                               "action": "mediamtx.substream_provision_error"},
                    )

            return result

        except httpx.ConnectError as e:
            # Handle connection errors (MediaMTX not running) more gracefully
            error_msg = f"MediaMTX connection failed: {e!s}"
            if "WinError 10061" in str(e) or "Connection refused" in str(e):
                error_msg = "MediaMTX service is not running or not accessible"

            mediamtx_logger.warning(
                f"MediaMTX connection error: {name}",
                extra={
                    "camera_id": camera_id,
                    "camera_ip": camera_ip,
                    "path": name,
                    "url": url,
                    "error_type": "ConnectError",
                    "action": "mediamtx.provision_path_connection_error",
                },
            )
            return {
                "status": "connection_error",
                "path": name,
                "message": error_msg,
                "details": {
                    "error_type": "ConnectError",
                    "hint": "Ensure MediaMTX is running and accessible at the configured URL",
                    "url": url,
                },
            }
        except httpx.TimeoutException as e:
            mediamtx_logger.warning(
                f"MediaMTX timeout error: {name}",
                extra={
                    "camera_id": camera_id,
                    "camera_ip": camera_ip,
                    "path": name,
                    "url": url,
                    "error_type": "Timeout",
                    "action": "mediamtx.provision_path_timeout",
                },
            )
            return {
                "status": "timeout",
                "path": name,
                "message": f"MediaMTX request timed out: {e!s}",
                "details": {
                    "error_type": "Timeout",
                    "hint": "MediaMTX may be overloaded or slow to respond",
                },
            }
        except Exception as e:
            mediamtx_logger.error(
                f"MediaMTX path provisioning error: {name}",
                extra={
                    "camera_id": camera_id,
                    "camera_ip": camera_ip,
                    "path": name,
                    "url": url,
                    # Redact user:pass@ in the source/sub URLs before logging;
                    # the live payload sent to MediaMTX keeps its credentials.
                    "payload": {
                        **payload,
                        **{
                            k: redact_url_credentials(payload[k])
                            for k in ("source_url", "substream_url")
                            if k in payload
                        },
                    },
                    "error_type": type(e).__name__,
                    "action": "mediamtx.provision_path_exception",
                },
                exc_info=True,
            )
            return {
                "status": "error",
                "path": name,
                "details": {"error": str(e), "error_type": type(e).__name__},
            }

    @staticmethod
    async def replace_path(
        camera_id: int,
        camera_ip: str,
        config: dict[str, Any],
        *,
        transport_security: str | None = None,
    ) -> dict[str, Any]:
        """Atomically replace a path's whole configuration.

        POST /config/paths/replace/{name} is a single config transaction in
        MediaMTX, so unlike unprovision + provision there is no window where
        the path is absent — a failure leaves the previous configuration
        running instead of leaving the camera with no path at all. Falls back
        to a plain add if the path vanished in the meantime (concurrent
        unprovision).
        """
        # Same enforcement gate as provision_path: refuse before any HTTP.
        if transport_security is not None:
            from services.transport_probe_service import enforce_transport_policy

            enforce_transport_policy(
                transport_security,
                config.get("source_url") if isinstance(config, dict) else None,
                camera_id=camera_id,
            )

        name = _build_stream_name(settings.mediamtx_stream_prefix, camera_id, camera_ip)

        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "path": name,
                "details": {"message": "mediamtx_admin_api not configured; no-op"},
            }

        # Same RTSP-login gate as provision_path. On a refusal the running
        # path is left as it is: it belongs to the camera's current settings,
        # and the edit that brought the refused login is the thing refused.
        from services import rtsp_login_hold

        held = await rtsp_login_hold.gate(camera_id, name, config)
        if held is not None:
            return held

        url = MediaMtxAdminService._base() + f"/config/paths/replace/{name}"
        payload = MediaMtxAdminService._map_conf(config)

        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                # Idempotence guard: a replace triggers a config reload and
                # restarts the path's source — a visible stream/recording blip.
                # If the running config already matches everything we'd set,
                # skip the replace entirely: identical re-provisions (repeat
                # clicks, reconciles with unchanged URLs) become true no-ops.
                # Best-effort — any failure here just falls through to the
                # replace, which is always correct.
                try:
                    cur = await client.get(
                        MediaMtxAdminService._base() + f"/config/paths/get/{name}",
                        headers=MediaMtxAdminService._headers(),
                    )
                    if cur.is_success:
                        current = cur.json()
                        if _path_conf_matches(current, payload):
                            mediamtx_logger.log_action(
                                "mediamtx.replace_path_skipped_unchanged",
                                camera_id=camera_id,
                                message=f"MediaMTX path config unchanged; replace skipped: {name}",
                                extra_data={"path": name},
                            )
                            # The MAIN path is unchanged; the SUB may not be.
                            # An operator storing a substream URL on a camera
                            # whose main URL stayed the same landed here, and
                            # the sub path was never created — while the
                            # Tier-0 tap listing already handed `{name}-sub`
                            # to the detect-pipeline, which then found "path
                            # not configured" every tick until the next core
                            # restart. Same best-effort refresh as the
                            # replace branch below (add, or replace in place).
                            try:
                                await MediaMtxAdminService._provision_substream(
                                    camera_id, camera_ip, config
                                )
                            except Exception:  # pragma: no cover - defensive
                                mediamtx_logger.warning(
                                    f"substream refresh raised for {name}; main path unaffected",
                                    extra={"camera_id": camera_id, "path": name,
                                           "action": "mediamtx.substream_provision_error"},
                                )
                            return {
                                "status": "ok",
                                "path": name,
                                "http_status": 200,
                                "unchanged": True,
                                "details": {"message": "config unchanged; no reload, no stream interruption"},
                            }
                except Exception:  # pragma: no cover - optimization only
                    pass
                resp = await client.post(
                    url, json=payload, headers=MediaMtxAdminService._headers()
                )
            result = MediaMtxAdminService._to_result(name, resp)

            # Path was deleted between the add-conflict and this replace —
            # add it instead of failing.
            # NB: substring match on MediaMTX's error text (same style as the
            # "already exists" checks). If a MediaMTX upgrade rewords it, the
            # fallback quietly stops matching — which degrades SAFELY (the
            # error is surfaced and the old path keeps running), but check
            # these strings when bumping the MediaMTX image.
            error_text = str(result.get("details", {}).get("error", "")).lower()
            if result.get("status") == "error" and "not found" in error_text:
                return await MediaMtxAdminService.provision_path(
                    camera_id,
                    camera_ip,
                    config,
                    transport_security=transport_security,
                )

            if result.get("status") == "ok":
                mediamtx_logger.log_action(
                    "mediamtx.replace_path_success",
                    camera_id=camera_id,
                    message=f"MediaMTX path replaced in place: {name}",
                    extra_data={
                        "path": name,
                        "http_status": result.get("http_status"),
                    },
                )
                # Keep the substream path in sync with the (possibly new)
                # source URL. Best-effort, same contract as provision_path —
                # and same rule: the path exists whenever a sub source does,
                # regardless of the agent live-view setting.
                try:
                    await MediaMtxAdminService._provision_substream(
                        camera_id, camera_ip, config
                    )
                except Exception:  # pragma: no cover - defensive
                    mediamtx_logger.warning(
                        f"substream refresh raised for {name}; main path unaffected",
                        extra={"camera_id": camera_id, "path": name,
                               "action": "mediamtx.substream_provision_error"},
                    )
            else:
                mediamtx_logger.error(
                    f"MediaMTX path replace failed: {name}",
                    extra={
                        "camera_id": camera_id,
                        "path": name,
                        "http_status": result.get("http_status"),
                        "result": result,
                        "action": "mediamtx.replace_path_failed",
                    },
                )

            return result

        except Exception as e:
            mediamtx_logger.error(
                f"MediaMTX path replace error: {name}",
                extra={
                    "camera_id": camera_id,
                    "path": name,
                    "url": url,
                    "error_type": type(e).__name__,
                    "action": "mediamtx.replace_path_exception",
                },
                exc_info=True,
            )
            return {
                "status": "error",
                "path": name,
                "details": {"error": str(e), "error_type": type(e).__name__},
            }

    @staticmethod
    async def _provision_substream(
        camera_id: int, camera_ip: str, config: dict[str, Any]
    ) -> None:
        """Add the low-res substream path ({main}-sub) for the agent live view.
        Source-on-demand: MediaMTX only pulls the sub from the camera while
        someone (the agent's WHEP) is actually watching it, so an idle camera
        adds zero extra load. No recording on the sub — it's a view-only tap.

        A webcam (``source_type: publisher``) has no source to pull a sub
        from: its sub is a second publisher path that the webcam's own
        ffmpeg feeds, created when the config asks for it (``substream``,
        from ``local_webcams.provisioning_for``). Handled here, the one place
        every provisioner reaches — create, edit, the provision route, the
        startup reconcile and core's boot loop — so none of them can leave
        the sub out (#900). Never derived from ``substream_url``: a webcam's
        row holds a marker naming its own sub path, and pulling from it
        would point the sub at itself."""
        from services.camera_source_resolver import derive_substream_url
        from services.stream_service import substream_name

        if isinstance(config, dict) and config.get("source_type") == "publisher":
            if config.get("substream"):
                await MediaMtxAdminService._push_publisher_substream(camera_id, camera_ip)
            return

        main_source = (
            (config.get("source_url") or config.get("source"))
            if isinstance(config, dict) else None
        )
        # An operator-stored substream URL wins (covers cameras whose sub path
        # isn't a known Hikvision/Dahua convention); otherwise derive it.
        stored_sub = config.get("substream_url") if isinstance(config, dict) else None
        sub_source = stored_sub or derive_substream_url(main_source)
        name = _build_stream_name(settings.mediamtx_stream_prefix, camera_id, camera_ip)
        sub = substream_name(name)
        if not sub_source:
            mediamtx_logger.log_action(
                "mediamtx.substream_skip",
                camera_id=camera_id,
                message=(f"No substream URL derivable for {name}; "
                         "agent live view uses the main stream"),
                extra_data={"path": sub},
            )
            return
        payload = MediaMtxAdminService._map_conf({
            "source_url": sub_source,
            "rtsp_transport": (config.get("rtsp_transport")
                               if isinstance(config, dict) else None),
        })
        payload["sourceOnDemand"] = True   # only pull while the agent watches
        # Never record the sub. pathDefaults has record: yes, so a path that
        # does not say otherwise records whenever anything reads it — and
        # Tier-0 reads every sub path all day. That recorded each camera
        # twice, into cam-N-sub/ folders no camera owns: the segment hook
        # gets camera_id null, so retention never ages them out, and
        # pausing recording (which only touches main paths) did not stop it.
        payload["record"] = False
        url = MediaMtxAdminService._base() + f"/config/paths/add/{sub}"
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(
                url, json=payload, headers=MediaMtxAdminService._headers()
            )
            # Sub already provisioned by an earlier add — refresh it in place
            # so a changed substream URL/transport actually takes effect.
            if not resp.is_success and "already exists" in resp.text:
                # Unchanged: leave it. A replace is a full config reload, and
                # every core start reaches here for every camera (#1367).
                # Best-effort, like the main path's check: if the read fails,
                # the replace below is still correct.
                try:
                    cur = await client.get(
                        MediaMtxAdminService._base() + f"/config/paths/get/{sub}",
                        headers=MediaMtxAdminService._headers(),
                    )
                    unchanged = cur.is_success and _path_conf_matches(cur.json(), payload)
                except Exception:
                    unchanged = False
                if unchanged:
                    mediamtx_logger.log_action(
                        "mediamtx.substream_unchanged",
                        camera_id=camera_id,
                        message=f"Substream path config unchanged; replace skipped: {sub}",
                        extra_data={"path": sub},
                    )
                    return
                resp = await client.post(
                    MediaMtxAdminService._base() + f"/config/paths/replace/{sub}",
                    json=payload,
                    headers=MediaMtxAdminService._headers(),
                )
        mediamtx_logger.log_action(
            "mediamtx.substream_provisioned",
            camera_id=camera_id,
            message=f"Provisioned agent substream path {sub}",
            extra_data={"path": sub, "http_status": resp.status_code},
        )

    @staticmethod
    async def unprovision_path(camera_id: int, camera_ip: str) -> dict[str, Any]:
        name = _build_stream_name(settings.mediamtx_stream_prefix, camera_id, camera_ip)
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "path": name,
                "details": {"message": "mediamtx_admin_api not configured; no-op"},
            }
        url = MediaMtxAdminService._base() + f"/config/paths/delete/{name}"
        check_url = MediaMtxAdminService._base() + f"/config/paths/get/{name}"
        headers = MediaMtxAdminService._headers()
        # Delete, then ask MediaMTX whether the path is still configured;
        # if it is (or the delete never got an answer), wait a moment and
        # try once more (#926). A retry in the same instant meets the same
        # reload that failed the first try, hence the pause.
        resp: httpx.Response | None = None
        failure: Exception | None = None
        still_configured: bool | None = None
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            for attempt in range(_TEARDOWN_ATTEMPTS):
                if attempt:
                    await asyncio.sleep(_TEARDOWN_RETRY_PAUSE_S)
                try:
                    resp, failure = await client.delete(url, headers=headers), None
                except httpx.HTTPError as e:
                    # A timeout or a dropped connection (MediaMTX reloading).
                    resp, failure = None, e
                still_configured = await MediaMtxAdminService._path_still_configured(
                    client, check_url, headers
                )
                if still_configured is False:
                    break
                if resp is not None and resp.status_code == 404:
                    # A 404 that the check does not confirm as "gone" is not
                    # MediaMTX's API at all (wrong base URL, another
                    # version). Asking again changes nothing.
                    break
                if still_configured is None and resp is not None and resp.is_success:
                    # The delete succeeded and the check gave no answer:
                    # take the delete's word, as before the check existed.
                    break
            # Tear down the agent substream path too (best-effort; harmless if
            # it was never provisioned). UNCONDITIONAL: provision_path and
            # replace_path create the sub whenever a sub source exists,
            # regardless of agent_live_use_substream (that setting is the
            # AGENT's choice of which path to WATCH, not a gate on the path
            # existing). Gating only the teardown on it left an orphaned -sub
            # pulling from the camera forever after every delete or re-path.
            from services.stream_service import substream_name

            sub_http_status = None
            try:
                sub_resp = await client.delete(
                    MediaMtxAdminService._base()
                    + f"/config/paths/delete/{substream_name(name)}",
                    headers=MediaMtxAdminService._headers(),
                )
                sub_http_status = sub_resp.status_code
            except Exception:  # pragma: no cover - best effort
                pass
        if resp is None:
            # No attempt got an answer. If MediaMTX nevertheless says the
            # path is gone, the goal is met; otherwise the caller hears the
            # failure, as it did when the one delete raised.
            if still_configured is False:
                return {"path": name, "status": "ok", "http_status": None,
                        "details": {"message": f"delete got no answer ({failure}); "
                                               "the path is no longer configured"},
                        "sub_http_status": sub_http_status}
            assert failure is not None
            raise failure
        result = MediaMtxAdminService._to_result(name, resp)
        # MediaMTX saying the path is not configured is the goal met (#926),
        # whatever the delete itself answered. That covers the path already
        # gone, where the delete answers 404: MediaMTX 1.15 words that
        # "path not found" on the delete and "path configuration not found"
        # on the check, so the check is asked, not the delete's text. A 404
        # the check does not confirm (wrong base URL, another MediaMTX
        # version) stays an error. The sub delete is best-effort and does
        # not change the main status; its HTTP status is kept for the audit.
        if still_configured is False:
            result["status"] = "ok"
        elif resp.status_code == 404 and "path configuration not found" in resp.text.lower():
            result["status"] = "ok"
        elif still_configured:
            # The delete's own answer is not the outcome: MediaMTX still has
            # the path after every attempt, so the stream is still running.
            result["status"] = "error"
            result["details"] = {
                "message": f"path is still configured after {_TEARDOWN_ATTEMPTS} delete attempts",
                "last_delete": result.get("details"),
            }
        result["sub_http_status"] = sub_http_status
        return result

    @staticmethod
    async def _path_still_configured(
        client: httpx.AsyncClient, check_url: str, headers: dict[str, str]
    ) -> bool | None:
        """Does MediaMTX still hold this path's config? True (200), False
        (its own 404 ``path configuration not found``), or None when the
        question got no usable answer."""
        try:
            check = await client.get(check_url, headers=headers)
        except httpx.HTTPError:
            return None
        if check.status_code == 200:
            return True
        if check.status_code == 404 and "path configuration not found" in check.text.lower():
            return False
        return None

    @staticmethod
    async def _list_path_confs(client: httpx.AsyncClient) -> list[dict[str, Any]]:
        """Return every path configuration from MediaMTX across all pages."""
        base = MediaMtxAdminService._base()
        confs: list[dict[str, Any]] = []
        for page in range(_PATHS_MAX_PAGES):
            resp = await client.get(
                base + "/config/paths/list",
                headers=MediaMtxAdminService._headers(),
                params={"itemsPerPage": _PATHS_PAGE_SIZE, "page": page},
            )
            resp.raise_for_status()
            body = resp.json() or {}
            confs.extend(i for i in body.get("items") or [] if isinstance(i, dict))
            if page + 1 >= int(body.get("pageCount") or 1):
                break
        else:
            mediamtx_logger.warning(
                "MediaMTX /config/paths/list reached %d-page ceiling; later paths were skipped",
                _PATHS_MAX_PAGES,
            )
        return confs

    @staticmethod
    async def delete_orphan_camera_paths(
        keep_names: set[str],
        *,
        confirm_keep_names: Callable[[], set[str]] | None = None,
    ) -> dict[str, list[str]]:
        """Remove configured camera paths that no active camera owns (#926).

        Only paths matching ``mediamtx_stream_prefix`` are considered, so
        operator-defined paths outside the camera prefix are left untouched.
        When ``confirm_keep_names`` is provided, it is consulted right after
        listing paths so a camera added during the list request is spared.
        """
        done: dict[str, list[str]] = {"deleted": [], "failed": []}
        prefix = settings.mediamtx_stream_prefix
        if not MediaMtxAdminService.is_configured() or not prefix:
            return done
        base = MediaMtxAdminService._base()
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            confs = await MediaMtxAdminService._list_path_confs(client)
            targets = [
                name
                for conf in confs
                if (name := str(conf.get("name") or "")).startswith(prefix)
                and name not in keep_names
            ]
            if targets and confirm_keep_names is not None:
                fresh_keep = confirm_keep_names()
                targets = [name for name in targets if name not in fresh_keep]
            for name in targets:
                try:
                    resp = await client.delete(
                        base + f"/config/paths/delete/{name}",
                        headers=MediaMtxAdminService._headers(),
                    )
                    if resp.status_code == 404:
                        continue
                    if resp.is_success:
                        done["deleted"].append(name)
                    else:
                        done["failed"].append(name)
                        mediamtx_logger.warning(
                            "orphan sweep: could not delete path %s: HTTP %s %s",
                            name,
                            resp.status_code,
                            resp.text[:200],
                        )
                except httpx.HTTPError as exc:
                    done["failed"].append(name)
                    mediamtx_logger.warning(
                        "orphan sweep: could not delete path %s: %s", name, exc
                    )
        if done["deleted"] or done["failed"]:
            mediamtx_logger.info(
                "Orphan camera path sweep finished: %d deleted, %d failed",
                len(done["deleted"]),
                len(done["failed"]),
                extra={"action": "mediamtx.startup.orphan_sweep", **done},
            )
        return done

    @staticmethod
    async def restart_recording_paths(
        *, pause_s: float = 1.0, add_attempts: int = 3
    ) -> dict[str, list[str]]:
        """Reconnect every recording camera path, keeping its exact config.

        After the wall clock jumps, MediaMTX keeps dating a stream's
        segments from the clock as it was when the source connected: its
        NTP estimator compares "now" on Go's monotonic clock, so a step of
        the wall clock never resets it (issue #1023). Only a new source
        does. Replacing a path with identical config is a no-op in
        MediaMTX, so this deletes the path and adds its own config back:
        a 1-3 s gap in that camera's live view and recording, and segments
        dated by the corrected clock from then on.

        The live config is re-added as is, not rebuilt from the database,
        so whatever is running (a paused recording, a hand override)
        survives. Camera paths only (``mediamtx_stream_prefix``), and only
        those recording: a live-only path's timestamps are not kept.
        Sequential with a pause, so a large site does not see a burst of
        config reloads.
        """
        done: dict[str, list[str]] = {"restarted": [], "failed": []}
        if not MediaMtxAdminService.is_configured():
            return done

        prefix = settings.mediamtx_stream_prefix
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            confs = await MediaMtxAdminService._list_path_confs(client)

            targets = [
                c for c in confs
                if str(c.get("name") or "").startswith(prefix) and c.get("record")
            ]
            for i, conf in enumerate(targets):
                if i:
                    await asyncio.sleep(pause_s)
                name = str(conf["name"])
                outcome = await MediaMtxAdminService._restart_path(
                    client, conf, add_attempts=add_attempts)
                if outcome != "skipped":
                    done[outcome].append(name)
        return done

    @staticmethod
    async def restart_recording_path(name: str, *, add_attempts: int = 3) -> str:
        """Reconnect one recording path, keeping its exact live config.

        Returns ``restarted``, ``failed`` (it may be missing now), or
        ``skipped`` when the path is gone or is not recording."""
        if not MediaMtxAdminService.is_configured():
            return "skipped"
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.get(
                MediaMtxAdminService._base() + f"/config/paths/get/{name}",
                headers=MediaMtxAdminService._headers(),
            )
            if resp.status_code == 404:
                return "skipped"
            resp.raise_for_status()
            conf = resp.json()
            if not conf.get("record"):
                return "skipped"
            return await MediaMtxAdminService._restart_path(
                client, {**conf, "name": name}, add_attempts=add_attempts)

    @staticmethod
    async def _restart_path(
        client: httpx.AsyncClient, conf: dict[str, Any], *, add_attempts: int
    ) -> str:
        """Delete a path and add its own config back: the only way to make
        MediaMTX open a new source session."""
        base = MediaMtxAdminService._base()
        name = str(conf["name"])
        try:
            resp = await client.delete(
                base + f"/config/paths/delete/{name}",
                headers=MediaMtxAdminService._headers(),
            )
            if resp.status_code == 404:
                return "skipped"  # removed meanwhile (camera deleted/paused)
            resp.raise_for_status()
        except Exception as exc:
            mediamtx_logger.warning(
                "path restart: could not remove path %s: %s", name, exc)
            return "failed"

        err = "not attempted"
        for attempt in range(add_attempts):
            try:
                resp = await client.post(
                    base + f"/config/paths/add/{name}",
                    headers=MediaMtxAdminService._headers(),
                    json=conf,
                )
                # "path already exists": a concurrent provision put it back
                # first, which is just as good.
                if resp.is_success or (
                    resp.status_code == 400 and "already exists" in resp.text
                ):
                    return "restarted"
                err = f"HTTP {resp.status_code}: {resp.text[:200]}"
            except Exception as exc:
                err = str(exc)
            await asyncio.sleep(attempt + 1)
        # The camera is now without a path until the next provision (camera
        # save or core restart). Say so loudly.
        mediamtx_logger.error(
            "path restart: path %s removed but could not be re-added: %s", name, err)
        return "failed"

    @staticmethod
    async def path_status(camera_id: int, camera_ip: str) -> dict[str, Any]:
        name = _build_stream_name(settings.mediamtx_stream_prefix, camera_id, camera_ip)
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "no_admin_api",
                "path": name,
                "details": {"message": "mediamtx_admin_api not configured; no-op"},
            }
        url = MediaMtxAdminService._base() + f"/config/paths/get/{name}"
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.get(url, headers=MediaMtxAdminService._headers())
        return MediaMtxAdminService._to_result(name, resp)

    @staticmethod
    async def enable_recording(
        camera_id: int,
        duration: str | None = None,
        part_duration: str = "1s",
    ) -> dict[str, Any]:
        # `duration` is the segment length (recordSegmentDuration) — default to the
        # configured RECORDING_SEGMENT_SECONDS (resolved at call time) instead of a
        # hardcoded value. `part_duration` is the fMP4 part length
        # (recordPartDuration) — flush/seek granularity inside each file; `1s`
        # matches the mediamtx*.yml configs and favours low-latency playback.
        if duration is None:
            duration = f"{settings.recording_segment_seconds}s"
        """Enable recording for a camera stream."""
        from core.database import SessionLocal
        from models import Camera

        with SessionLocal() as db:
            cam = db.query(Camera).filter(Camera.id == camera_id).first()
            if not cam:
                return {"status": "error", "detail": "Camera not found"}

            # Get user-configured recording path and convert to container path
            host_path = get_effective_recordings_base_path()
            container_path = get_mediamtx_recording_path(host_path)

            # Create recording configuration payload
            recording_config = {
                "record": True,
                "recordPath": f"{container_path}/%path/%Y-%m-%d/%H/%M-%S-%f",
                "recordFormat": "fmp4",
                "recordPartDuration": part_duration,
                "recordSegmentDuration": duration,
                "recordDeleteAfter": "0s",  # backend owns retention (retention_service)
            }

            return await MediaMtxAdminService.patch_path(
                camera_id, cam.ip_address, recording_config
            )

    @staticmethod
    async def disable_recording(camera_id: int) -> dict[str, Any]:
        """Disable recording for a camera stream."""
        from core.database import SessionLocal
        from models import Camera

        with SessionLocal() as db:
            cam = db.query(Camera).filter(Camera.id == camera_id).first()
            if not cam:
                return {"status": "error", "detail": "Camera not found"}

            # Disable recording
            recording_config = {"record": False}

            return await MediaMtxAdminService.patch_path(
                camera_id, cam.ip_address, recording_config
            )

    @staticmethod
    async def get_recording_status(camera_id: int, db) -> dict[str, Any]:
        """Get current recording status for a camera."""
        from models import Camera

        cam = db.query(Camera).filter(Camera.id == camera_id).first()
        if not cam:
            return {"recording_enabled": False, "message": "Camera not found"}

        # The recording keys below live on the CONFIG object. get_active_path
        # returns the RUNTIME one (/v3/paths/get: ready, readyTime, tracks,
        # bytesReceived, ...), which has no `record` at all — so this read
        # silently returned False for every camera, and the Dashboard's REC
        # badge never appeared for anyone.
        path_info = await MediaMtxAdminService.path_status(camera_id, cam.ip_address)

        # Extract recording status from path configuration
        if path_info and path_info.get("status") == "ok" and "details" in path_info:
            conf = path_info["details"]
            return {
                "camera_id": camera_id,
                "recording_enabled": conf.get("record", False),
                "record_path": conf.get("recordPath"),
                "record_format": conf.get("recordFormat", "mp4"),
                "part_duration": conf.get("recordPartDuration", "1s"),
                "segment_duration": conf.get(
                    "recordSegmentDuration", f"{settings.recording_segment_seconds}s"
                ),
                "delete_after": conf.get("recordDeleteAfter", "168h"),
            }

        return {
            "camera_id": camera_id,
            "recording_enabled": False,
            "message": "Stream not active or configuration not available",
        }
