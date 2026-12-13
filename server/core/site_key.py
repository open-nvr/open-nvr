# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The deployment's site key (``INTERNAL_API_KEY``) is for the stack itself.

Platform components (the detection pipeline, KAI-C, the camera agent, the
egress proxy) call core directly on the Docker network at
``http://opennvr-core:8000``. Nothing legitimate presents the site key
through the public edge, so core refuses it there: nginx marks every request
it forwards with :data:`EDGE_HEADER`, and a site key on a marked request
counts as no key at all. A caller on the Docker network that adds the header
itself only refuses its own key.

This module does not refuse app keys (``oak_…``) or user credentials
through the edge. Apps run in the stack and call core on the Docker network
too; the edge serves no ``/api/v1/internal/`` route at all (nginx answers
404), so an app's internal routes are reachable only from inside the stack.
"""
from __future__ import annotations

import os
import secrets

from core.logging_config import main_logger

#: Set by nginx on every request it proxies to core (nginx/opennvr.conf).
EDGE_HEADER = "X-OpenNVR-Edge"


def expected() -> str:
    """The configured site key, read lazily so late environment changes in
    tests and dev setups are seen."""
    try:
        from core.config import settings

        return settings.internal_api_key or ""
    except Exception:
        return os.environ.get("INTERNAL_API_KEY", "")


def via_edge(request) -> bool:
    """Did this request come in through the public edge (nginx)?"""
    headers = getattr(request, "headers", None)
    return headers is not None and headers.get(EDGE_HEADER) is not None


def is_site_key(supplied: str | None, request=None) -> bool:
    """``supplied`` is the site key and the request did not come through the
    edge. Constant-time; an unset site key matches nothing."""
    key = expected()
    if not key or not supplied:
        return False
    if not secrets.compare_digest(str(supplied).encode("utf-8"), key.encode("utf-8")):
        return False
    if via_edge(request):
        main_logger.warning(
            "Refused the site key on a request through the public edge: %s %s",
            getattr(request, "method", "?"), getattr(getattr(request, "url", None), "path", "?"))
        return False
    return True
