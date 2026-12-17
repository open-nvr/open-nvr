# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""One superuser per deployment (docs/design/single-superuser-plan.md, S1).

The superuser is the system administrator: the account first-time setup
made. Nothing in the product makes another one any more; the database
refuses a second (:data:`INDEX_SQL`).

Sites from before that rule may hold several. The upgrade (alembic
migration ``c3e5a7b9d1f2``, and :func:`ensure_index` at startup for a
database that skipped it) keeps one: active first, then one that finished
first-time setup, then the first created. The others move to the
built-in admin role. Since S4 that
role's full_access makes them administrators, so they keep every page and
every user they could administer; what they lose is every camera without a
grant (cameras follow grants, D5) and being hidden. Who moved is recorded
under :data:`RECORD_KEY`, and :func:`announce_once` tells administrators
once, without naming the account that stayed.

Single sign-on could make superusers from claim values
(``superuser_values``). Those values become role-map entries for the
admin role, so the people they named keep administering.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

from sqlalchemy import text

#: The partial unique index that allows one superuser. ``IF NOT EXISTS``
#: so the migration and the startup backstop (:func:`ensure_index`) can
#: both run it: a database first built by ``create_all`` skips migrations.
INDEX_NAME = "uq_users_one_superuser"
INDEX_SQL = (f"CREATE UNIQUE INDEX IF NOT EXISTS {INDEX_NAME} "
             "ON users (is_superuser) WHERE is_superuser")

#: security_settings key: what the upgrade did, and whether it was told.
RECORD_KEY = "one_superuser_upgrade"
EVENT_TYPE = "superusers_consolidated"


MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "versions" / \
    "c3e5a7b9d1f2_one_superuser.py"


def _migration():
    """The upgrade's own module: startup consolidates with the very code
    the migration ran, not a copy that could drift from it."""
    spec = importlib.util.spec_from_file_location("_one_superuser_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ensure_index(engine) -> bool:
    """Keep one superuser and create the index refusing a second. A
    database first built by ``create_all`` was stamped at head and never
    ran the migration: a site that grew several superusers before this
    rule is consolidated here, the way the migration does it. Returns
    False (and logs) when the index cannot be made."""
    from core.logging_config import main_logger

    try:
        with engine.begin() as conn:
            count = conn.execute(text("SELECT COUNT(*) FROM users WHERE is_superuser")).scalar()
            if count and count > 1:
                main_logger.warning("%s superusers found: keeping one, as the upgrade does", count)
                _migration().consolidate(conn)
            conn.execute(text(INDEX_SQL))
        return True
    except Exception:
        main_logger.error("Could not enforce a single superuser", exc_info=True)
        return False


def describe(record: dict[str, Any]) -> str:
    """The notice text (system events keep 300 characters). It never names
    the account that stayed a superuser."""
    parts = []
    moved = record.get("moved") or []
    admins = [m["username"] for m in moved if m.get("admin", True)]
    kept = [m["username"] for m in moved if not m.get("admin", True)]
    if moved:
        parts.append(f"A site keeps one superuser now; {len(moved)} other superuser account(s) "
                     "are no longer superusers.")
    if admins:
        parts.append(f"Moved to the admin role, as administrators: {', '.join(admins)}.")
    if kept:
        parts.append("No role gives full access, so these keep their earlier role: "
                     f"{', '.join(kept)}.")
    mapped = record.get("sso_values_mapped") or []
    if mapped:
        parts.append("Single sign-on no longer makes superusers; these sign-on values now give "
                     f"the admin role: {', '.join(mapped)}.")
    text_ = " ".join(parts)
    return text_ if len(text_) <= 300 else text_[:297] + "..."


def announce_once(db) -> dict | None:
    """Record the upgrade's system event once. Best-effort: a failure is
    logged, never raised."""
    from core.logging_config import main_logger
    from models import SecuritySetting
    from services.system_events import record_system_event

    try:
        row = db.query(SecuritySetting).filter(SecuritySetting.key == RECORD_KEY).first()
        if row is None:
            return None
        record = json.loads(row.json_value or "{}")
        if record.get("announced"):
            return None
        event = record_system_event(
            db, event_type=EVENT_TYPE, state="moved", severity="warning",
            description=describe(record),
            data={"moved": [{"id": m["id"], "username": m["username"]}
                            for m in record.get("moved") or []],
                  "sso_values_mapped": record.get("sso_values_mapped") or []})
        record["announced"] = True
        row.json_value = json.dumps(record)
        db.commit()
        return event
    except Exception:
        main_logger.warning("One-superuser notice failed", exc_info=True)
        db.rollback()
        return None
