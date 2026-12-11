# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Keep Postgres maintained on a box that loses power (#1218).

An unclean shutdown (power cut, hard reset) makes Postgres run crash
recovery, and crash recovery RESETS the cumulative statistics. No row is
lost, but autovacuum decides when to run from those statistics:

* the insert trigger compares inserts *since the reset* with
  ``threshold + scale_factor * reltuples``. For a 758k-row ``events``
  table that is ~150k new rows, which a quiet site takes weeks to write;
* so the visibility map stays unset, every ``count(*)`` reads the heap
  instead of the index alone, and the first search after idle took 18 s
  on a live site (``Heap Fetches: 241853``). One ``VACUUM (ANALYZE)``
  took 0.7 s and brought ``count(*)`` from 962 ms to 68 ms.

Three things fix it, all here:

1. :func:`apply_autovacuum_tuning`: per-table autovacuum settings on the
   tables that grow fastest, so autovacuum fires after ~10k inserts
   instead of 20% of the table. Done at startup rather than in a
   migration: it is idempotent, has no schema effect, and covers tables
   that ``create_all`` made.
2. :func:`repair_after_stats_reset`: at startup, vacuum every big table
   that Postgres has no record of ever vacuuming, which is exactly what
   a statistics reset looks like.
3. :func:`nightly_maintenance`: once a day, vacuum the big tables anyway.
   This covers quiet sites that never reach even the tuned thresholds.

Everything here is best-effort: it runs off the event loop, never on the
request path, and a failure only logs. On a non-Postgres database (the
SQLite test suites) every function is a no-op.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

logger = logging.getLogger(__name__)

#: Tables below this many rows are never worth a manual vacuum: a
#: sequential read of them is cheap whatever the visibility map says.
MIN_ROWS = 10_000

#: Tables whose growth is continuous (one row per detection, sample,
#: segment, alert...). Each gets :data:`AUTOVACUUM_TUNING` when it exists.
APPEND_HEAVY_TABLES: tuple[str, ...] = (
    "events",
    "event_text",
    "event_embeddings",
    "visit_descriptors",
    "occupancy_samples",
    "vehicle_poses",
    "recordings",
    "app_alerts",
    "system_events",
    "audit_logs",
    "ai_detection_results",
)

#: Postgres' defaults wait for 20% of the table (inserts) or 10% (analyze)
#: before acting. A fixed threshold plus a small fraction keeps autovacuum
#: running on a big table, and after a statistics reset it resumes within
#: ~10k inserts. The ``*_insert_*`` options exist from Postgres 13.
AUTOVACUUM_TUNING: dict[str, str] = {
    "autovacuum_vacuum_insert_threshold": "10000",
    "autovacuum_vacuum_insert_scale_factor": "0.01",
    "autovacuum_vacuum_scale_factor": "0.05",
    "autovacuum_analyze_scale_factor": "0.02",
}
_INSERT_OPTIONS_MIN_VERSION = 130000

#: A manual VACUUM runs unthrottled by default; throttle it like
#: autovacuum so a first vacuum of a large table does not starve recording
#: of disk bandwidth.
_VACUUM_COST_DELAY = "2ms"

#: ALTER TABLE ... SET waits for a SHARE UPDATE EXCLUSIVE lock, which a
#: running autovacuum holds. Give up quickly instead of queueing behind it.
_LOCK_TIMEOUT = "5s"


@dataclass(frozen=True)
class TableStats:
    name: str
    reltuples: float
    n_live_tup: int
    last_vacuum_seen: bool
    reloptions: tuple[str, ...]


def is_postgres(engine: Engine) -> bool:
    return engine.dialect.name == "postgresql"


def needs_repair(t: TableStats) -> bool:
    """Whether ``t`` looks like a big table whose statistics were reset.

    ``reltuples`` lives in ``pg_class`` and survives crash recovery;
    ``last_(auto)vacuum`` and ``n_live_tup`` are cumulative statistics and
    do not. So a big table with no vacuum on record, or one whose live-row
    count is far below its real size, has lost its statistics. A vacuum it
    did not need costs little: VACUUM skips pages already marked visible.
    """
    if t.reltuples < MIN_ROWS:
        return False
    if not t.last_vacuum_seen:
        return True
    return t.n_live_tup < t.reltuples / 2


def missing_tuning(reloptions: tuple[str, ...], server_version: int) -> dict[str, str]:
    """The settings from :data:`AUTOVACUUM_TUNING` not yet on the table.

    Compared by name only: an owner who set a different value on purpose
    keeps it.
    """
    have = {opt.split("=", 1)[0] for opt in reloptions}
    want = {
        k: v for k, v in AUTOVACUUM_TUNING.items()
        if "_insert_" not in k or server_version >= _INSERT_OPTIONS_MIN_VERSION
    }
    return {k: v for k, v in want.items() if k not in have}


def _quote(conn: Connection, name: str) -> str:
    return conn.dialect.identifier_preparer.quote(name)


def _server_version(conn: Connection) -> int:
    return int(conn.execute(text("SHOW server_version_num")).scalar() or 0)


def _table_stats(conn: Connection) -> list[TableStats]:
    rows = conn.execute(text(
        """
        SELECT c.relname,
               c.reltuples,
               coalesce(s.n_live_tup, 0),
               (s.last_vacuum IS NOT NULL OR s.last_autovacuum IS NOT NULL),
               coalesce(c.reloptions, '{}')
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
          LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
         WHERE c.relkind IN ('r', 'm')
           AND n.nspname = current_schema()
        """
    )).all()
    return [
        TableStats(name=r[0], reltuples=float(r[1] or 0), n_live_tup=int(r[2] or 0),
                   last_vacuum_seen=bool(r[3]), reloptions=tuple(r[4] or ()))
        for r in rows
    ]


def _autocommit(engine: Engine) -> Connection:
    # VACUUM cannot run inside a transaction block.
    return engine.connect().execution_options(isolation_level="AUTOCOMMIT")


def _vacuum(conn: Connection, tables: list[str], reason: str) -> list[str]:
    done: list[str] = []
    conn.execute(text(f"SET vacuum_cost_delay = '{_VACUUM_COST_DELAY}'"))
    for name in tables:
        started = time.monotonic()
        try:
            # SKIP_LOCKED: if autovacuum is already on the table, leave it.
            conn.execute(text(f"VACUUM (ANALYZE, SKIP_LOCKED) {_quote(conn, name)}"))
        except Exception:
            logger.warning("db maintenance (%s): vacuum of %s failed", reason, name,
                           exc_info=True)
            continue
        done.append(name)
        logger.info("db maintenance (%s): vacuumed %s in %.1f s", reason, name,
                    time.monotonic() - started)
    return done


def apply_autovacuum_tuning(engine: Engine) -> list[str]:
    """Set :data:`AUTOVACUUM_TUNING` on the append-heavy tables that exist.
    Returns the tables changed."""
    if not is_postgres(engine):
        return []
    changed: list[str] = []
    with _autocommit(engine) as conn:
        version = _server_version(conn)
        stats = {t.name: t for t in _table_stats(conn)}
        conn.execute(text(f"SET lock_timeout = '{_LOCK_TIMEOUT}'"))
        for name in APPEND_HEAVY_TABLES:
            t = stats.get(name)
            if t is None:
                continue
            todo = missing_tuning(t.reloptions, version)
            if not todo:
                continue
            opts = ", ".join(f"{k} = {v}" for k, v in todo.items())
            try:
                conn.execute(text(f"ALTER TABLE {_quote(conn, name)} SET ({opts})"))
            except Exception:
                logger.warning("db maintenance: autovacuum tuning of %s failed", name,
                               exc_info=True)
                continue
            changed.append(name)
    if changed:
        logger.info("db maintenance: autovacuum tuned on %s", ", ".join(changed))
    return changed


def repair_after_stats_reset(engine: Engine) -> list[str]:
    """Vacuum the big tables whose statistics look reset. Returns them."""
    if not is_postgres(engine):
        return []
    with _autocommit(engine) as conn:
        stale = sorted(
            (t for t in _table_stats(conn) if needs_repair(t)),
            key=lambda t: t.reltuples, reverse=True,
        )
        if not stale:
            return []
        logger.warning(
            "db maintenance: statistics look reset (unclean shutdown?) on %s; vacuuming",
            ", ".join(f"{t.name} ({int(t.reltuples)} rows, stats say {t.n_live_tup})"
                      for t in stale),
        )
        return _vacuum(conn, [t.name for t in stale], "after stats reset")


def nightly_maintenance(engine: Engine) -> list[str]:
    """Vacuum every table with at least :data:`MIN_ROWS` rows."""
    if not is_postgres(engine):
        return []
    with _autocommit(engine) as conn:
        big = sorted(
            (t for t in _table_stats(conn) if t.reltuples >= MIN_ROWS),
            key=lambda t: t.reltuples, reverse=True,
        )
        return _vacuum(conn, [t.name for t in big], "nightly")


def run_startup(engine: Engine) -> None:
    """Startup entry point: tuning first, so the repair vacuum and every
    later autovacuum use it. Each step is independent and never raises."""
    for step in (apply_autovacuum_tuning, repair_after_stats_reset):
        try:
            step(engine)
        except Exception:
            logger.warning("db maintenance: %s failed", step.__name__, exc_info=True)
