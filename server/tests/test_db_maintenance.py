# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Postgres upkeep after an unclean shutdown (#1218)."""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import db_maintenance_service as dbm
from services.db_maintenance_service import TableStats


def _t(reltuples=758_474, n_live_tup=20, vacuumed=False, reloptions=()):
    return TableStats(name="events", reltuples=reltuples, n_live_tup=n_live_tup,
                      last_vacuum_seen=vacuumed, reloptions=tuple(reloptions))


# --- the decision ---------------------------------------------------------

def test_the_field_case_is_repaired():
    # Seen live: 758k rows, stats said 20, no vacuum on record.
    assert dbm.needs_repair(_t())


def test_a_big_table_with_no_vacuum_on_record_is_repaired():
    assert dbm.needs_repair(_t(n_live_tup=758_000, vacuumed=False))


def test_a_big_table_whose_live_count_collapsed_is_repaired():
    assert dbm.needs_repair(_t(n_live_tup=1_000, vacuumed=True))


def test_a_healthy_big_table_is_left_alone():
    assert not dbm.needs_repair(_t(n_live_tup=757_900, vacuumed=True))


def test_small_tables_are_never_worth_it():
    assert not dbm.needs_repair(_t(reltuples=dbm.MIN_ROWS - 1, n_live_tup=0))


def test_a_never_analyzed_table_is_left_to_autovacuum():
    # reltuples is -1 until the first ANALYZE (Postgres 14+).
    assert not dbm.needs_repair(_t(reltuples=-1, n_live_tup=0))


# --- the tuning -----------------------------------------------------------

def test_all_tuning_is_wanted_on_a_plain_table():
    assert dbm.missing_tuning((), 150000) == dbm.AUTOVACUUM_TUNING


def test_tuning_already_present_is_not_reapplied():
    have = tuple(f"{k}={v}" for k, v in dbm.AUTOVACUUM_TUNING.items())
    assert dbm.missing_tuning(have, 150000) == {}


def test_an_owner_value_is_kept():
    have = ("autovacuum_vacuum_insert_threshold=500",)
    todo = dbm.missing_tuning(have, 150000)
    assert "autovacuum_vacuum_insert_threshold" not in todo
    assert "autovacuum_vacuum_insert_scale_factor" in todo


def test_insert_options_are_skipped_before_postgres_13():
    todo = dbm.missing_tuning((), 120000)
    assert todo and not any("_insert_" in k for k in todo)


def test_the_detections_table_is_tuned():
    assert "events" in dbm.APPEND_HEAVY_TABLES


# --- off Postgres everything is a no-op -----------------------------------

def test_sqlite_is_a_no_op(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'x.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE events (id INTEGER PRIMARY KEY)"))
    assert dbm.apply_autovacuum_tuning(engine) == []
    assert dbm.repair_after_stats_reset(engine) == []
    assert dbm.nightly_maintenance(engine) == []
    dbm.run_startup(engine)  # must not raise


def test_run_startup_never_raises(monkeypatch):
    def boom(_engine):
        raise RuntimeError("database gone")

    monkeypatch.setattr(dbm, "apply_autovacuum_tuning", boom)
    monkeypatch.setattr(dbm, "repair_after_stats_reset", boom)
    dbm.run_startup(object())


def test_core_schedules_it():
    src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert 'spawn_background(background_db_maintenance(), name="db-maintenance")' in src
    assert "dbm.run_startup" in src and "dbm.nightly_maintenance" in src


# --- against a real Postgres ----------------------------------------------

PG_URL = os.environ.get("POSTGRES_TEST_URL")


@pytest.mark.skipif(not PG_URL, reason="set POSTGRES_TEST_URL to run against Postgres")
def test_repair_and_tuning_on_postgres():
    """The field failure end to end: a big table, statistics reset, no
    vacuum on record → the startup step vacuums it and tunes it, and an
    index-only count stops reading the heap."""
    engine = create_engine(PG_URL)
    schema = f"dbm_{uuid.uuid4().hex[:8]}"
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    scoped = create_engine(PG_URL, connect_args={"options": f"-csearch_path={schema}"})
    try:
        with scoped.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(
                "CREATE TABLE events (id bigserial PRIMARY KEY, label text) "
                "WITH (autovacuum_enabled = false)"))
            conn.execute(text("CREATE INDEX ix_events_label ON events (label)"))
            conn.execute(text(
                "INSERT INTO events (label) SELECT 'person' FROM generate_series(1, 50000)"))
            conn.execute(text("ANALYZE events"))  # reltuples survives a reset
            conn.execute(text("SELECT pg_stat_reset()"))
            conn.execute(text("SELECT pg_stat_clear_snapshot()"))

        stats = {t.name: t for t in dbm._table_stats(scoped.connect())}
        assert dbm.needs_repair(stats["events"])

        tuned = dbm.apply_autovacuum_tuning(scoped)
        assert tuned == ["events"]
        assert dbm.apply_autovacuum_tuning(scoped) == []  # idempotent

        assert dbm.repair_after_stats_reset(scoped) == ["events"]

        with scoped.connect() as conn:
            conn.execute(text("SET enable_seqscan = off"))
            conn.execute(text("SET max_parallel_workers_per_gather = 0"))
            plan = "\n".join(r[0] for r in conn.execute(text(
                "EXPLAIN (ANALYZE) SELECT count(*) FROM events WHERE label = 'person'")))
            opts = conn.execute(text(
                "SELECT reloptions FROM pg_class WHERE oid = 'events'::regclass")).scalar()
        assert "Heap Fetches: 0" in plan, plan
        assert any(o.startswith("autovacuum_vacuum_insert_threshold=") for o in opts)
        # And it is no longer considered reset.
        assert dbm.repair_after_stats_reset(scoped) == []
        assert dbm.nightly_maintenance(scoped) == ["events"]
    finally:
        scoped.dispose()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        engine.dispose()
