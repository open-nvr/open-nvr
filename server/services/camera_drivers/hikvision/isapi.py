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
ISAPI HTTP primitive — Hikvision's REST-ish device API over HTTP Digest.

Mirrors ``onvif_digest_service._onvif_request``: a thin, dependency-light
``httpx`` call that returns ``(status_code, text)`` and never raises on HTTP
status (callers decide what a non-200 means). Used by HikvisionIsapiDriver for
the settings ONVIF can't reach.
"""

from __future__ import annotations

import httpx
from fastapi import HTTPException

from services import camera_auth_guard
from services.camera_http import camera_http_client


async def isapi_request(
    ip: str,
    path: str,
    username: str | None = None,
    password: str | None = None,
    *,
    method: str = "GET",
    port: int = 80,
    scheme: str = "http",
    body: str | None = None,
    timeout: float = 15.0,
) -> tuple[int, str]:
    """Make an ISAPI request. ``path`` starts with ``/ISAPI/...``.

    Returns ``(status_code, response_text)``. Raises HTTPException only on
    transport failure (timeout / connection refused), matching the ONVIF
    primitive's contract so drivers handle both the same way. ``verify=False``
    for self-signed camera certs on the LAN.
    """
    url = f"{scheme}://{ip}:{port}{path}"
    auth = httpx.DigestAuth(username, password) if username else None
    headers = {"Content-Type": "application/xml"} if body else {}
    # A login the device refused a moment ago is not sent again: each wrong
    # try counts toward the device's account lockout, and a settings page
    # makes a dozen ISAPI calls. The caller sees the same 401 it would get.
    if username and camera_auth_guard.refused_for(
        camera_auth_guard.WEB, ip, username, password
    ) is not None:
        return 401, ""
    async with camera_http_client(timeout=timeout, verify=False) as client:
        try:
            resp = await client.request(
                method, url, content=body, headers=headers, auth=auth
            )
            if username:
                if camera_auth_guard.digest_login_refused(
                    resp.status_code, resp.headers.get("www-authenticate")
                ):
                    camera_auth_guard.note_refused(
                        camera_auth_guard.WEB, ip, username, password
                    )
                elif resp.status_code != 401:
                    camera_auth_guard.note_accepted(
                        camera_auth_guard.WEB, ip, username, password
                    )
            return resp.status_code, resp.text
        except httpx.TimeoutException:
            raise HTTPException(status_code=504, detail=f"ISAPI timeout to {url}")
        except httpx.ConnectError as e:
            raise HTTPException(
                status_code=503, detail=f"Cannot connect to camera ISAPI: {e}"
            )
