# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An app's own key on KAI-C's inference routes.

Apps used to call KAI-C with the deployment's ``INTERNAL_API_KEY``, which
also opens adapter registration and permission grants. An app now presents
its own key (``oak_<app-id>_…``, minted by core at registration) and KAI-C
asks core whose it is (``POST /api/v1/apps/keys/introspect``, which only
the site key may call). Answers are cached briefly: a revoked or rotated
key stops working within ``ok_ttl`` seconds.

An app key reaches inference and the capabilities view only. Adapter
management keeps requiring the site key.
"""
from __future__ import annotations

import hashlib
import logging
import os
import time
from collections.abc import Callable

import httpx

logger = logging.getLogger("kai_c.app_keys")

APP_KEY_PREFIX = "oak_"
DEFAULT_CORE_URL = "http://127.0.0.1:8000"
_MAX_ENTRIES = 1024


def looks_like_app_key(value: str | None) -> bool:
    return bool(value) and value.startswith(APP_KEY_PREFIX) and len(value) <= 256


class AppKeyVerifier:
    """Ask core whose an app key is, and remember the answer for a while."""

    def __init__(
        self,
        core_url: str,
        site_key: str,
        *,
        ok_ttl: float = 60.0,
        bad_ttl: float = 10.0,
        timeout: float = 3.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = core_url.rstrip("/") + "/api/v1/apps/keys/introspect"
        self._site_key = site_key
        self._ok_ttl = ok_ttl
        self._bad_ttl = bad_ttl
        self._timeout = timeout
        self._transport = transport
        self._clock = clock
        self._cache: dict[str, tuple[float, str | None]] = {}

    @classmethod
    def from_env(cls, site_key: str) -> "AppKeyVerifier":
        return cls(os.getenv("OPENNVR_CORE_URL") or DEFAULT_CORE_URL, site_key)

    async def app_id_for(self, key: str | None) -> str | None:
        """The app id a live, enabled app key belongs to, else ``None``.

        A failure to reach core refuses the call and is not remembered."""
        if not looks_like_app_key(key) or not self._site_key:
            return None
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        now = self._clock()
        hit = self._cache.get(digest)
        if hit is not None and hit[0] > now:
            return hit[1]
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=self._timeout,
                                         trust_env=False) as client:
                r = await client.post(self._url, json={"key": key},
                                      headers={"X-Internal-Api-Key": self._site_key})
        except httpx.HTTPError as exc:
            logger.warning("app key check: core unreachable (%s)", exc)
            return None
        if r.status_code != 200:
            logger.warning("app key check: core answered HTTP %d", r.status_code)
            return None
        try:
            body = r.json()
        except ValueError:
            return None
        app_id = None
        if isinstance(body, dict) and body.get("active") and body.get("enabled", True):
            app_id = str(body.get("app_id") or "") or None
        if len(self._cache) >= _MAX_ENTRIES:
            self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
            if len(self._cache) >= _MAX_ENTRIES:
                self._cache.clear()
        self._cache[digest] = (now + (self._ok_ttl if app_id else self._bad_ttl), app_id)
        return app_id
