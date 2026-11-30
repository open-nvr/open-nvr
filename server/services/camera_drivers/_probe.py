# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Shared HTTP fingerprint helper used by vendor package probe() functions.

A probe answers one question cheaply: "does this device speak <vendor>'s native
control API?" It is used to route OEM rebadges (a CP Plus or Secureye unit whose
manufacturer string lies) to the right native driver, and to confirm a string
match before committing to a native driver. Probes must be strict — a Digest
challenge or a vendor-shaped body, never mere TCP connectivity — so one vendor's
camera never fingerprints as another's.
"""

from __future__ import annotations

import httpx

from services import camera_auth_guard
from services.camera_http import camera_http_client

# Kept short: a probe runs at most once per camera (result is persisted), but a
# few of them may run in sequence during first-contact detection.
_PROBE_TIMEOUT = 4.0


async def fingerprint_get(
    ip: str,
    port: int,
    path: str,
    username: str | None,
    password: str | None,
    *,
    scheme: str = "http",
    timeout: float = _PROBE_TIMEOUT,
) -> tuple[int | None, str]:
    """GET a vendor-signature URL over HTTP(S) Digest.

    Returns ``(status_code, body)``; ``(None, "")`` on any transport failure
    (unreachable host, timeout, TLS error). Never raises — detection must
    degrade to "not this vendor", not crash the selection flow. ``verify=False``
    because cameras present self-signed certs on the LAN.
    """
    url = f"{scheme}://{ip}:{port}{path}"
    # A login this device refused a moment ago answers as the device did,
    # without another wrong try toward its account lockout.
    if username and camera_auth_guard.refused_for(
        camera_auth_guard.WEB, ip, username, password
    ) is not None:
        return 401, ""
    auth = httpx.DigestAuth(username or "", password or "")
    try:
        async with camera_http_client(timeout=timeout, verify=False) as client:
            resp = await client.get(url, auth=auth)
    except Exception:
        return None, ""
    if username:
        if camera_auth_guard.digest_login_refused(
            resp.status_code, resp.headers.get("www-authenticate")
        ):
            camera_auth_guard.note_refused(camera_auth_guard.WEB, ip, username, password)
        elif resp.status_code == 200:
            camera_auth_guard.note_accepted(camera_auth_guard.WEB, ip, username, password)
    return resp.status_code, resp.text
