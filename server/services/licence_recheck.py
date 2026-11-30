# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Ask each licensed app about its stored key again, once a day.

Without this, core records an app's verdict only when an administrator
enters a key or presses Re-check. A verdict's end date applies by itself,
but anything else the app would now say did not: a licence it has since
withdrawn (a revocation list shipped with an update), or new terms. Once
a day is enough for that, and costs one small local request per licensed
app.

An app that does not answer keeps its last verdict (``verify_with_app``):
a stopped or restarting app is not a lost licence.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

#: How old a verdict may get before it is asked for again.
RECHECK_AFTER = timedelta(hours=24)
#: How often the loop looks for verdicts that are due.
LOOP_INTERVAL_S = 3600.0
#: Lets licensed apps start before the first look after core starts.
STARTUP_DELAY_S = 300.0


def due_app_ids(db, now: datetime) -> list[str]:
    """Licensed apps with a stored key whose verdict is older than RECHECK_AFTER."""
    from models import InstalledApp
    from services.app_entitlements import requires_license

    out = []
    for row in db.query(InstalledApp).all():
        if not requires_license(row) or not row.license_key_encrypted:
            continue
        checked = row.entitlement_checked_at
        if checked is not None and checked.tzinfo is None:
            checked = checked.replace(tzinfo=UTC)
        if checked is None or now - checked >= RECHECK_AFTER:
            out.append(row.id)
    return out


async def recheck_once(session_factory: Callable[[], Any], now: datetime | None = None) -> dict[str, str]:
    """Re-verify every app that is due, one at a time; ``{app_id: status}``.
    One app's failure never stops the others."""
    from models import InstalledApp
    from services.app_entitlements import verify_with_app

    now = now or datetime.now(UTC)
    with session_factory() as db:
        ids = due_app_ids(db, now)
    done: dict[str, str] = {}
    for app_id in ids:
        try:
            with session_factory() as db:
                row = db.get(InstalledApp, app_id)
                if row is None:
                    continue
                before = row.entitlement_status
                view = await verify_with_app(row)
                db.commit()
            done[app_id] = view["status"]
            if view["status"] != before:
                logger.warning("app %s: licence re-checked, %s -> %s (%s)", app_id, before, view["status"],
                               view.get("message") or "")
        except Exception:
            logger.warning("app %s: daily licence re-check failed", app_id, exc_info=True)
            done[app_id] = "error"
    return done


async def run_forever() -> None:
    """The background loop main.py starts."""
    from core.database import SessionLocal

    await asyncio.sleep(STARTUP_DELAY_S)
    while True:
        try:
            await recheck_once(SessionLocal)
        except Exception:  # never take core down over a licence check
            logger.warning("daily licence re-check pass failed", exc_info=True)
        await asyncio.sleep(LOOP_INTERVAL_S)
