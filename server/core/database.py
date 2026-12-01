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
Database configuration and session management.
Handles SQLAlchemy engine, session creation, and database initialization.
"""

from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

from core.config import settings
from core.logging_config import main_logger

def connect_args_for(database_url: str) -> dict:
    """Driver-specific connect args for this URL. Pure, so it is testable
    without standing up a database.

    Postgres only: sqlite's connect() takes no `options`, and every test
    suite imports this module with DATABASE_URL=sqlite:///... — an
    unguarded connect_args would TypeError at IMPORT and take out every
    suite that touches the database, not just its own.
    """
    if not database_url.startswith(("postgresql", "postgres")):
        return {}
    return {
        # The backstop for the failure this pool actually hit: a connection
        # left `idle in transaction` pins a Postgres backend AND a pool slot
        # with nothing running on it. Thirty of those is the whole pool, and
        # nothing reclaims them — connections were measured stuck for 20
        # minutes after the browser tab that opened them had gone, so the API
        # stayed wedged until core was recreated.
        #
        # This is a NET, not the fix: the fix is core.database.release() and
        # the read/OCR/write split in plate_enrichment, both of which mean no
        # code path should ever sit here for 60s. If this ever fires, it is
        # telling you a new leak was introduced.
        "options": "-c idle_in_transaction_session_timeout=60000",
        # So pg_stat_activity names the culprit next time.
        "application_name": "opennvr-core",
    }


_CONNECT_ARGS = connect_args_for(settings.database_url)
# Deliberately NOT statement_timeout: run_alembic_migrations() and
# _backfill_additive_columns() run on THIS engine and swallow exceptions with
# a log line, so a killed ALTER TABLE would leave a silently half-migrated
# schema. If it is ever wanted, scope it per-session with SET LOCAL, or give
# the DDL paths their own engine.

# Create SQLAlchemy engine
engine = create_engine(
    settings.database_url,
    echo=False,  # Disable SQL echo in terminal
    pool_pre_ping=True,  # Verify connections before use — also what makes a
    # server-terminated (idle-timeout) connection get discarded at checkout
    # instead of blowing up the request that borrows it next.
    pool_recycle=300,  # Recycle connections every 5 minutes
    pool_size=20,  # Maximum number of connections to keep persistently
    max_overflow=10,  # Maximum number of connections to create beyond pool_size (total 30)
    pool_timeout=30,  # Seconds to wait for a connection before giving up
    connect_args=_CONNECT_ARGS,
)

# Create session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


#: Whether this process has initialised the database schema (init_db() ran
#: to the end at startup). /health is 503 until then (#1091): a core whose
#: schema setup failed has no admin, and must not pass as healthy.
_schema_ready = False


def mark_schema_ready() -> None:
    global _schema_ready
    _schema_ready = True


def schema_ready() -> bool:
    return _schema_ready


def wait_for_database(timeout_s: float, *, interval_s: float = 2.0, max_interval_s: float = 10.0,
                      _engine=None, _sleep=None, _now=None) -> bool:
    """Wait until the database accepts a connection, for up to ``timeout_s``.

    Core used to try its schema setup once: a database that was not reachable
    at that instant (not started yet, or, as seen with Docker Compose 2.24 on
    an arm64 board, core attached to the database's network 21 s after it
    started) left core serving indefinitely with no schema, no admin and no
    setup token (#1090). Only a connection failure (``OperationalError``) is
    retried; a database that answers is init_db()'s business, unchanged.

    True once a ``SELECT 1`` succeeds; False when ``timeout_s`` runs out.
    """
    import time

    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    eng = _engine if _engine is not None else engine
    sleep = _sleep or time.sleep
    now = _now or time.monotonic
    deadline = now() + timeout_s
    attempt = 0
    while True:
        attempt += 1
        try:
            with eng.connect() as conn:
                conn.execute(text("SELECT 1"))
            if attempt > 1:
                main_logger.info("Database reachable after %d attempts", attempt)
            return True
        except OperationalError as e:
            reason = str(getattr(e, "orig", e)).strip().splitlines()[0] if str(e).strip() else type(e).__name__
            if now() >= deadline:
                main_logger.error("Database still unreachable after %.0f s (%d attempts): %s",
                                  timeout_s, attempt, reason)
                return False
            main_logger.warning("Database not reachable yet (attempt %d): %s; retrying in %.0f s",
                                attempt, reason, interval_s)
            sleep(interval_s)
            interval_s = min(interval_s * 1.5, max_interval_s)

# Create base class for models
Base = declarative_base()


def get_db():
    """Dependency to get database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def release(db) -> None:
    """Return this request's connection to the pool NOW, before the body ships.

    FastAPI tears a yield-dependency down on the REQUEST exit stack, which runs
    only AFTER the response body has been streamed and after any BackgroundTask
    has finished. Behind nginx with ``proxy_buffering off`` a FileResponse is
    therefore paced by the client while one pooled connection stays checked out
    — and, because a SQLAlchemy session holds its read transaction open until
    close(), it sits in Postgres as ``idle in transaction``.

    Measured before this existed: the Vehicles page mounts one image per row
    (up to 200), so a single page view could pin the entire pool of 30; two
    connections were still stuck 20 MINUTES after the tab that opened them had
    gone, because nothing reclaims a response whose client walked away.

    Call it the moment the last query is done. ``Session.close()`` is idempotent
    and leaves the session usable, so get_db's own close() stays correct and a
    caller that owns the session can keep using it afterwards.

    CAUTION: close() also EXPUNGES every loaded instance. Read whatever you
    still need off your ORM objects (ids included — a commit expires them)
    BEFORE calling this, or the next attribute access re-queries a detached
    instance.
    """
    db.close()


def run_alembic_migrations():
    """Run Alembic migrations automatically with fast check."""
    try:
        import time

        # Get the alembic.ini path (should be in server directory)
        from pathlib import Path

        from alembic import command
        from alembic.config import Config
        from alembic.runtime.migration import MigrationContext
        from alembic.script import ScriptDirectory

        # Get the server directory (parent of this file's parent, since we're in core/)
        server_dir = Path(__file__).parent.parent
        alembic_ini_path = server_dir / "alembic.ini"

        if not alembic_ini_path.exists():
            main_logger.warning(
                f"Alembic config not found at {alembic_ini_path}, skipping automatic migrations"
            )
            return

        # Create Alembic config. alembic.ini's script_location is relative
        # ("migrations"); the backend does NOT run from the server dir, so pin it
        # to an absolute path or stamp/upgrade fail with "Path doesn't exist".
        alembic_cfg = Config(str(alembic_ini_path))
        alembic_cfg.set_main_option(
            "script_location", str(server_dir / "migrations")
        )
        # Core's logging is already set up: env.py must not reconfigure it (#1096).
        alembic_cfg.attributes["configure_logger"] = False

        # Fast check: See if migrations are needed before running
        # This prevents hanging on command.upgrade() when DB is already up-to-date
        try:
            # Quick connection to check current version (with timeout protection)
            connection = engine.connect()
            try:
                context = MigrationContext.configure(connection)
                current_rev = context.get_current_revision()

                # Get target revision (head)
                script = ScriptDirectory.from_config(alembic_cfg)
                head_rev = script.get_current_head()

                # If already at head, skip upgrade entirely (fast path - no blocking)
                if current_rev == head_rev:
                    main_logger.debug(
                        f"Database already at head revision {head_rev}, skipping migrations"
                    )
                    return

                # Migration needed - log and proceed
                main_logger.info(
                    f"Database migration needed: {current_rev} -> {head_rev}"
                )
            finally:
                connection.close()
        except Exception as check_error:
            # If we can't check (e.g., fresh DB, connection timeout, or connection issue)
            # Log warning but don't proceed with upgrade to avoid hanging
            main_logger.warning(
                f"Could not check migration status: {check_error}. Skipping automatic migrations. Run 'alembic upgrade head' manually if needed."
            )
            return  # Don't proceed with upgrade if check fails - prevents hanging

        # Only run migrations if check succeeded and migration is needed
        main_logger.info("Running automatic database migrations...")
        start_time = time.time()
        command.upgrade(alembic_cfg, "head")
        elapsed = time.time() - start_time

        if elapsed > 1.0:
            main_logger.info(f"Database migrations completed in {elapsed:.2f}s")
        else:
            main_logger.debug("Database migrations check completed (no changes needed)")

    except Exception as e:
        main_logger.error(f"Failed to run automatic migrations: {e}", exc_info=True)
        # Don't raise - allow server to start even if migrations fail
        # This is important for development environments


def _make_alembic_config():
    """Return the Alembic Config with an ABSOLUTE migrations path, or None if
    alembic.ini isn't present.

    Pinning script_location is essential: alembic.ini ships a relative
    ``script_location = migrations``, and the backend process does not run from
    the server directory — so ``command.stamp``/``upgrade`` fail with
    "Path doesn't exist: migrations" unless we resolve it to an absolute path.
    """
    from pathlib import Path

    from alembic.config import Config

    server_dir = Path(__file__).parent.parent
    ini = server_dir / "alembic.ini"
    if not ini.exists():
        main_logger.warning(
            "alembic.ini not found at %s; schema managed by create_all only", ini
        )
        return None
    cfg = Config(str(ini))
    cfg.set_main_option("script_location", str(server_dir / "migrations"))
    # Core's logging is already set up: env.py must not reconfigure it (#1096).
    cfg.attributes["configure_logger"] = False
    return cfg


def _alembic_is_initialized() -> bool:
    """True if the DB has an ``alembic_version`` table (is Alembic-managed)."""
    from sqlalchemy import inspect

    try:
        return inspect(engine).has_table("alembic_version")
    except Exception as e:
        main_logger.warning("Could not inspect DB for alembic_version: %s", e)
        return False


def _backfill_additive_columns() -> None:
    """Add columns the models declare but existing tables are missing.

    ``create_all`` only creates missing *tables*, never adds *columns* to tables
    that already exist — so a DB first built by ``create_all`` at an older code
    version never gains new columns on an image upgrade (which is exactly how a
    stock deployment ends up missing e.g. ``cameras.control_scheme``). This
    reconciles that for additive columns that are nullable or have a server
    default — the only kind that can be added safely to a populated table, and
    the kind OpenNVR's migrations add. It only ever ADDs columns; it never drops
    or alters. A column declared ``index=True`` also gets its single-column
    index. Anything that needs more (NOT NULL without default, renames, data
    backfills, composite indexes) is left for a real migration once the DB is
    baselined.
    """
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            if not (col.nullable or col.server_default is not None):
                main_logger.warning(
                    "Column %s.%s is missing and NOT NULL without a default; "
                    "it needs a real migration to add safely.",
                    table.name,
                    col.name,
                )
                continue
            try:
                coltype = col.type.compile(dialect=engine.dialect)
                with engine.begin() as conn:
                    conn.execute(
                        text(
                            f'ALTER TABLE "{table.name}" '
                            f'ADD COLUMN "{col.name}" {coltype}'
                        )
                    )
                main_logger.info(
                    "Backfilled missing column %s.%s (%s)", table.name, col.name, coltype
                )
                if col.index:
                    # A column declared index=True gets the index create_all
                    # would have built, under SQLAlchemy's own name, so this
                    # path and a real migration converge. Without it, a filter
                    # on the column (e.g. audit_logs.correlation_id) is a
                    # sequential scan on every create_all-bootstrapped install.
                    index_name = f"ix_{table.name}_{col.name}"
                    with engine.begin() as conn:
                        conn.execute(text(
                            f'CREATE INDEX IF NOT EXISTS "{index_name}" '
                            f'ON "{table.name}" ("{col.name}")'
                        ))
                    main_logger.info("Backfilled index %s", index_name)
            except Exception as e:
                main_logger.error(
                    "Could not backfill column %s.%s: %s", table.name, col.name, e
                )


def init_db():
    """Ensure the schema is current AND Alembic-managed — self-healing across
    both create_all-bootstrapped and Alembic-managed databases.

    * Alembic-managed DB  -> apply pending migrations (then create_all as a net).
    * create_all/fresh DB -> create tables, backfill any additive columns
      create_all can't add, then *stamp head* so every FUTURE image upgrade
      auto-applies its migrations (the missing piece that made upgrades silently
      skip schema changes).
    """
    cfg = _make_alembic_config()

    # Path 1: already Alembic-managed — migrations first (they may create tables/
    # columns), then create_all only as a safety net for brand-new tables.
    if cfg is not None and _alembic_is_initialized():
        run_alembic_migrations()
        Base.metadata.create_all(bind=engine)
        return

    # Path 2: not Alembic-managed (stock create_all deployment, or a fresh DB).
    Base.metadata.create_all(bind=engine)  # fresh DB gets the full current schema
    if cfg is None:
        return
    try:
        _backfill_additive_columns()  # add columns older tables are missing
        from alembic import command

        command.stamp(cfg, "head")  # hand the DB to Alembic for the future
        main_logger.info(
            "Baselined Alembic at head — future image upgrades will auto-migrate."
        )
    except Exception as e:
        main_logger.error("Alembic baseline/backfill failed: %s", e, exc_info=True)
        # Never block startup on schema tooling.
