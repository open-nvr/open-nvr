# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The exact search count an operator asked for (#1220).

Search normally counts up to ``COUNT_CAP`` and estimates past it
(services.search_service.count_search_events_capped). Clicking the
estimated number asks for the real figure, which on a big site can read
millions of rows. Three guards keep that from hurting the box:

* a statement timeout (``EXACT_COUNT_TIMEOUT_S``): past it the count
  gives up and the caller keeps the estimate;
* concurrency: one exact count per user and ``MAX_CONCURRENT`` on the
  whole box; past that the request is told "busy" instead of queueing;
* a short cache keyed by the camera scope and the filters, so asking
  again for the same search does not count again.

The count runs in a worker thread on its own session: the search route
is async, and a count that takes seconds must not hold the event loop
(every other request on core waits on it) or a borrowed request session.
"""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime
from typing import Any

from sqlalchemy.exc import DBAPIError

#: Box-wide limit on exact counts running at once.
MAX_CONCURRENT = 2
#: How long an exact figure is reused for the same scope and filters.
CACHE_TTL_S = 120.0
_CACHE_MAX = 256

#: Postgres SQLSTATE for "canceling statement due to statement timeout".
_QUERY_CANCELED = "57014"

_lock = threading.Lock()
_running_users: set[int] = set()
_cache: dict[tuple, tuple[float, int]] = {}


class ExactCountUnavailableError(Exception):
    """The exact count was not produced. ``reason`` is ``busy`` (another
    count is running) or ``timeout`` (it took too long)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _freeze(value: Any) -> Any:
    if isinstance(value, (set, frozenset)):
        return ("set", tuple(sorted(value)))
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _freeze(v)) for k, v in value.items()))
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def cache_key(kwargs: dict[str, Any]) -> tuple:
    """The cache key: every filter, the camera scope included, so a
    figure counted for one user's cameras is never shown to a user who
    sees different ones."""
    return _freeze(kwargs)


def _cached(key: tuple, now: float) -> int | None:
    hit = _cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    if hit:
        _cache.pop(key, None)
    return None


def _store(key: tuple, value: int, now: float) -> None:
    if len(_cache) >= _CACHE_MAX:
        for k in [k for k, (exp, _) in _cache.items() if exp <= now] or list(_cache)[:32]:
            _cache.pop(k, None)
    _cache[key] = (now + CACHE_TTL_S, value)


def _run(kwargs: dict[str, Any]) -> int:
    from core.database import SessionLocal
    from services.search_service import count_search_events_exact

    db = SessionLocal()
    try:
        return count_search_events_exact(db, **kwargs)
    finally:
        db.rollback()
        db.close()


async def exact_count(user_id: int, **kwargs: Any) -> int:
    """The exact number of visits ``kwargs`` match (the same keywords
    :func:`services.search_service.count_search_events` takes, scope
    included). Raises :class:`ExactCountUnavailableError`."""
    key = cache_key(kwargs)
    with _lock:
        cached = _cached(key, time.monotonic())
        if cached is not None:
            return cached
        if user_id in _running_users or len(_running_users) >= MAX_CONCURRENT:
            raise ExactCountUnavailableError("busy")
        _running_users.add(user_id)
    try:
        try:
            value = await asyncio.to_thread(_run, kwargs)
        except DBAPIError as e:
            if getattr(getattr(e, "orig", None), "pgcode", None) == _QUERY_CANCELED:
                raise ExactCountUnavailableError("timeout") from e
            raise
        with _lock:
            _store(key, int(value), time.monotonic())
        return int(value)
    finally:
        with _lock:
            _running_users.discard(user_id)


def _reset_for_tests() -> None:
    with _lock:
        _running_users.clear()
        _cache.clear()
