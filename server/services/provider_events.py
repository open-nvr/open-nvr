# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""What core tells a provider about its cameras.

A provider (services/pro_features.py: a plugin that owns cameras) learns of
changes it did not make itself, such as an administrator deleting one of its
cameras on the Cameras page: ``POST <provider>/_core/events`` with a call
token for ``purpose: events``. It is best-effort and never holds up the
admin's request: the provider also reconciles against GET
/internal/provider/cameras, so a notice it missed (it was stopped) changes
nothing for long.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

#: Events core sends. A provider ignores ones it does not know.
EVENTS = ("camera.deleted",)
TIMEOUT_S = 5.0

_pending: set[asyncio.Task] = set()


async def send(provider_id: str, event: str, data: dict[str, Any]) -> bool:
    """Tell ``provider_id`` about ``event``. True when it took it (2xx)."""
    from services.camera_http import provider

    if event not in EVENTS:
        raise ValueError(f"unknown provider event {event!r}")
    prov = provider(provider_id)
    if prov is None:
        return False  # not installed, disabled or without its key
    headers = prov.headers(purpose="events")
    if not headers:
        return False
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False) as client:
            r = await client.post(f"{prov.base_url}/_core/events", headers=headers,
                                  json={"event": event, "data": data})
    except httpx.HTTPError as e:
        logger.info("provider %s did not take %s: %s", provider_id, event, e)
        return False
    if not r.is_success:
        logger.info("provider %s answered %s to %s", provider_id, r.status_code, event)
    return r.is_success


def send_soon(provider_id: str, event: str, data: dict[str, Any]) -> None:
    """``send`` in the background, from a request handler."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(send(provider_id, event, data))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
