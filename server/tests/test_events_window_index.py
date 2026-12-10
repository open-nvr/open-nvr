# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Time-window queries over events use an index (#1223).

The overlap rule used to be a two-armed OR over ended_at and started_at.
No index could serve it, so every window query scanned the table: on a
live site "person in the last 10 minutes" read 758k visits to find none.
It is now one expression, coalesce(ended_at, started_at) >= from, with an
index on exactly that expression.
"""
# The fixtures come from test_search by name; pytest resolves them, ruff
# reads each use as a redefinition.
# ruff: noqa: F811

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

from sqlalchemy import text

from tests.test_search import (  # noqa: F401 — fixtures used by name
    WALL,
    _camera,
    _parser_at_wall,
    _visit,
    db,
)

SERVER = Path(__file__).resolve().parents[1]
MIGRATION = SERVER / "migrations" / "versions" / "07492bcfa890_events_window_end_index.py"


def _ids(db, **filters):
    from services.timeline_service import _events_query
    return sorted(r.id for r in _events_query(db, scope=None, **filters).all())


def test_the_overlap_rule_is_unchanged(db):
    """Same rows as the old OR: an ended visit counts if it ENDS at/after
    `from`; one with no end counts if it STARTS at/after `from`."""
    from models import TimelineEvent

    _camera(db, 1, "Gate")
    frm = WALL - timedelta(minutes=10)

    def visit(start_min_ago, end_min_ago):
        row = TimelineEvent(
            camera_id=1, source="tier0", event_type="track", label="person",
            started_at=WALL - timedelta(minutes=start_min_ago),
            ended_at=None if end_min_ago is None else WALL - timedelta(minutes=end_min_ago))
        db.add(row)
        db.commit()
        return row.id

    ended_inside = visit(8, 7)
    spans_from = visit(30, 5)          # started before, ended inside
    ended_before = visit(30, 20)
    open_after = visit(5, None)        # no end, started inside
    open_before = visit(30, None)      # no end, started before `from`
    starts_after_to = visit(-5, -6)

    got = _ids(db, from_=frm, to=WALL)
    assert got == sorted([ended_inside, spans_from, open_after])
    assert ended_before not in got and open_before not in got and starts_after_to not in got


def test_the_filter_is_the_indexed_expression(db):
    from services.timeline_service import _events_query
    sql = str(_events_query(db, scope=None, from_=WALL).statement.compile(
        compile_kwargs={"literal_binds": True})).lower()
    assert "coalesce(events.ended_at, events.started_at) >=" in sql
    assert " or " not in sql, "the two-armed OR is back; no index can serve it"


def test_sqlite_plans_it_through_the_index(db):
    # The model declares the index, so the test store has it too, and the
    # SQLite planner shows the same seek Postgres makes.
    _camera(db, 1, "Gate")
    _visit(db, camera_id=1, label="person", minutes_ago=3)
    plan = " ".join(str(r) for r in db.execute(text(
        "EXPLAIN QUERY PLAN SELECT count(*) FROM events "
        "WHERE coalesce(ended_at, started_at) >= '2026-01-01'")).all())
    assert "ix_events_end" in plan, plan


def test_model_migration_and_query_agree_on_the_expression():
    from models import TimelineEvent
    from services.timeline_service import ENDS_AT

    idx = next(i for i in TimelineEvent.__table__.indexes if i.name == "ix_events_end")
    model_expr = str(next(iter(idx.expressions))).lower()
    query_expr = str(ENDS_AT.compile(compile_kwargs={"literal_binds": True})).lower()
    query_expr = query_expr.replace("events.", "")
    migration = MIGRATION.read_text(encoding="utf-8")
    mig_expr = re.search(r'ENDS_AT = "([^"]+)"', migration).group(1).lower()
    assert model_expr == query_expr == mig_expr == "coalesce(ended_at, started_at)"


def test_the_migration_is_idempotent_and_follows_main():
    src = MIGRATION.read_text(encoding="utf-8")
    assert "CREATE INDEX IF NOT EXISTS ix_events_end" in src
    assert "DROP INDEX IF EXISTS ix_events_end" in src
