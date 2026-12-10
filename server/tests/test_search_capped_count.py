# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Search counts that do not grow with the site (#1220).

An exact count reads every matching row. On a live site with 758k visits
a count of "person" took 240 ms warm and an empty search ran up to six of
them, so search got slower every day the box recorded. Counting now stops
at COUNT_CAP: exact below it, and past it the planner's estimate where
that can be trusted or "more than the cap" where it cannot. The operator
can still ask for the real figure (exact_count=true), bounded by a
timeout, one at a time, and cached briefly.
"""
# The fixtures come from test_search by name; pytest resolves them, ruff
# reads each use as a redefinition.
# ruff: noqa: F811

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from tests.test_search import (  # noqa: F401 — fixtures used by name
    _camera,
    _parser_at_wall,
    _visit,
    client,
    db,
)

# Imported at collection, not first inside a test: conftest drops the
# core.* modules a test module imported when that module ends, and a
# router imported first here would keep pointing at the dropped core.auth,
# so the next module's auth override would miss it ("Not authenticated").
import routers.search  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _fresh_exact_state():
    from services import search_exact_count
    search_exact_count._reset_for_tests()
    yield
    search_exact_count._reset_for_tests()


@pytest.fixture()
def small_cap(monkeypatch):
    """A cap of 3, so five visits are 'past it' without inserting 100k."""
    import services.search_service as ss
    monkeypatch.setattr(ss, "COUNT_CAP", 3)
    return 3


def _five(db, label="car"):
    _camera(db, 1, "Gate")
    for i in range(5):
        _visit(db, camera_id=1, label=label, minutes_ago=2 + i)


@pytest.fixture()
def exact_runs_here(db, monkeypatch):
    """The exact count opens its own session (it runs in a worker thread
    off the request); point it at the test store instead."""
    from services import search_exact_count
    from services.search_service import count_search_events

    calls = []

    def run(kwargs):
        calls.append(kwargs)
        return count_search_events(db, **kwargs)

    monkeypatch.setattr(search_exact_count, "_run", run)
    return calls


# ── the service ──────────────────────────────────────────────────────

def test_under_the_cap_the_count_is_exact(db):
    from services.search_service import count_search_events_capped
    _five(db)
    got = count_search_events_capped(db, labels=["car"], scope=None, cap=10)
    assert (got.value, got.kind) == (5, "exact")


def test_exactly_at_the_cap_is_still_exact(db):
    from services.search_service import count_search_events_capped
    _five(db)
    got = count_search_events_capped(db, labels=["car"], scope=None, cap=5)
    assert (got.value, got.kind) == (5, "exact")


def test_past_the_cap_without_an_estimate_is_a_lower_bound(db):
    # SQLite has no planner estimate to offer: "more than the cap".
    from services.search_service import count_search_events_capped
    _five(db)
    got = count_search_events_capped(db, labels=["car"], scope=None, cap=3)
    assert (got.value, got.kind) == (3, "lower_bound")


def test_the_cap_respects_scope(db):
    from services.search_service import count_search_events_capped
    _five(db)
    got = count_search_events_capped(db, labels=["car"], scope={2}, cap=3)
    assert (got.value, got.kind) == (0, "exact")


def test_which_filters_get_an_estimate():
    from services.search_service import _estimable
    assert _estimable(text="", attrs=None, filters={"from_": datetime.now(UTC), "scope": {1}})
    assert not _estimable(text="red", attrs=None, filters={})
    assert not _estimable(text="", attrs=[("colour", "red")], filters={})
    for f in ("plate", "zone_id", "min_people", "has_plate"):
        assert not _estimable(text="", attrs=None, filters={f: 1}), f


# ── the route ────────────────────────────────────────────────────────

def test_an_ordinary_search_says_its_total_is_exact(client, db):
    _five(db)
    body = client.get("/api/v1/search", params={"q": "car"}).json()
    assert body["total"] == 5
    assert body["total_kind"] == "exact"
    assert body["count_cap"] >= 100_000
    assert "exact_count" not in body


def test_past_the_cap_the_route_says_so(client, db, small_cap):
    _five(db)
    body = client.get("/api/v1/search", params={"q": "car", "limit": 2}).json()
    assert (body["total"], body["total_kind"]) == (3, "lower_bound")
    assert len(body["results"]) == 2  # the page itself is unaffected


def test_the_all_time_note_carries_the_kind(client, db, small_cap):
    _camera(db, 1, "Gate")
    for i in range(5):
        _visit(db, camera_id=1, label="car", minutes_ago=2 + i * 60 * 24)
    body = client.get("/api/v1/search", params={"q": "car"}).json()
    assert body["scope"]["total_kind"] == "lower_bound"


def test_the_why_empty_hints_carry_the_kind(client, db, small_cap):
    _five(db)
    body = client.get("/api/v1/search",
                      params={"q": "car today", "text": "nope"}).json()
    hints = {h["drop"]: h for h in body["relax"]}
    assert hints["text"]["would_match"] == 3
    assert hints["text"]["would_match_kind"] == "lower_bound"


def test_asking_for_the_exact_count_gets_it(client, db, small_cap, exact_runs_here):
    _five(db)
    body = client.get("/api/v1/search",
                      params={"q": "car", "exact_count": "true"}).json()
    assert (body["total"], body["total_kind"]) == (5, "exact")
    assert "exact_count" not in body
    assert len(exact_runs_here) == 1
    # The same camera scope as the search: the exact count cannot see more.
    assert "scope" in exact_runs_here[0]


def test_the_exact_count_is_cached_briefly(client, db, small_cap, exact_runs_here):
    _five(db)
    for _ in range(3):
        body = client.get("/api/v1/search",
                          params={"q": "car", "exact_count": "true"}).json()
        assert body["total"] == 5
    assert len(exact_runs_here) == 1


def test_a_different_scope_is_never_served_from_the_cache():
    from services.search_exact_count import cache_key
    assert cache_key({"labels": ["car"], "scope": {1}}) != cache_key(
        {"labels": ["car"], "scope": {1, 2}})
    assert cache_key({"labels": ["car"], "scope": None}) != cache_key(
        {"labels": ["car"], "scope": set()})


def test_a_second_count_while_one_runs_is_busy(client, db, small_cap, exact_runs_here):
    from services import search_exact_count
    _five(db)
    search_exact_count._running_users.add(1)  # this user is already counting
    body = client.get("/api/v1/search",
                      params={"q": "car", "exact_count": "true"}).json()
    assert body["exact_count"] == {"status": "busy"}
    assert (body["total"], body["total_kind"]) == (3, "lower_bound")
    assert exact_runs_here == []


def test_the_box_wide_limit(client, db, small_cap, exact_runs_here):
    from services import search_exact_count
    _five(db)
    search_exact_count._running_users.update({101, 102})
    body = client.get("/api/v1/search",
                      params={"q": "car", "exact_count": "true"}).json()
    assert body["exact_count"] == {"status": "busy"}


def test_a_count_that_times_out_keeps_the_estimate(client, db, small_cap, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from services import search_exact_count

    class _CancelledError(Exception):
        pgcode = "57014"

    def run(_kwargs):
        raise OperationalError("SELECT count(*)", {}, _CancelledError())

    monkeypatch.setattr(search_exact_count, "_run", run)
    _five(db)
    body = client.get("/api/v1/search",
                      params={"q": "car", "exact_count": "true"}).json()
    assert body["exact_count"] == {"status": "timeout"}
    assert body["total_kind"] == "lower_bound"
    # And the user is free to ask again.
    assert search_exact_count._running_users == set()


def test_any_other_failure_is_not_a_500(client, db, small_cap, monkeypatch):
    from services import search_exact_count

    def run(_kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(search_exact_count, "_run", run)
    _five(db)
    resp = client.get("/api/v1/search", params={"q": "car", "exact_count": "true"})
    assert resp.status_code == 200
    assert resp.json()["exact_count"] == {"status": "error"}


# ── against a real Postgres ──────────────────────────────────────────

PG_URL = os.environ.get("POSTGRES_TEST_URL")


@pytest.fixture()
def pg():
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    from core.database import Base
    from models import Camera, Role, User

    schema = f"srch_{uuid.uuid4().hex[:8]}"
    root = create_engine(PG_URL)
    with root.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_engine(PG_URL, connect_args={"options": f"-csearch_path={schema}"})
    # The real schema, so the queries under test are the ones core runs.
    Base.metadata.create_all(engine)
    seed = sessionmaker(bind=engine)()
    seed.add(Role(id=1, name="admin", description="test"))
    seed.commit()
    seed.add(User(id=1, username="owner", email="o@x.test", hashed_password="x",
                  is_active=True, role_id=1))
    seed.commit()
    seed.add(Camera(id=1, name="Gate", ip_address="10.0.0.1", rtsp_url="rtsp://x/1",
                    owner_id=1))
    seed.commit()
    seed.close()
    with engine.begin() as c:
        c.execute(text(
            "INSERT INTO events (camera_id, source, event_type, label, started_at, ended_at) "
            "SELECT 1, 'tier0', 'track', CASE WHEN g % 4 = 0 THEN 'car' ELSE 'person' END, "
            "now() - g * interval '1 second', now() - g * interval '1 second' "
            "FROM generate_series(1, 20000) g"))
        c.execute(text("ANALYZE events"))
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
        with root.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        root.dispose()


@pytest.mark.skipif(not PG_URL, reason="set POSTGRES_TEST_URL to run against Postgres")
def test_past_the_cap_postgres_estimates_structured_filters(pg):
    from services.search_service import count_search_events, count_search_events_capped

    exact = count_search_events(pg, labels=["person"], scope=None)
    got = count_search_events_capped(pg, labels=["person"], scope=None, cap=1000)
    assert got.kind == "estimate"
    assert got.value > 1000
    assert abs(got.value - exact) / exact < 0.10, (got.value, exact)

    window = count_search_events_capped(
        pg, labels=["person"], scope={1}, cap=1000,
        from_=datetime.now(UTC) - timedelta(hours=2), to=datetime.now(UTC))
    assert window.kind == "estimate"


@pytest.mark.skipif(not PG_URL, reason="set POSTGRES_TEST_URL to run against Postgres")
def test_past_the_cap_postgres_words_are_a_lower_bound(pg):
    from sqlalchemy import text

    from services.search_service import count_search_events_capped

    pg.execute(text("INSERT INTO event_text (event_id, caption) "
                    "SELECT id, 'a person walking' FROM events"))
    pg.commit()
    got = count_search_events_capped(pg, labels=["person"], text="walking", scope=None,
                                     cap=1000)
    assert (got.value, got.kind) == (1000, "lower_bound")


@pytest.mark.skipif(not PG_URL, reason="set POSTGRES_TEST_URL to run against Postgres")
def test_the_exact_count_gives_up_at_its_timeout(pg):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from services.search_service import count_search_events_exact

    pg.execute(text("SELECT 1"))
    with pytest.raises(DBAPIError) as err:
        # A 1 ms timeout on a 20k-row count is reliably too short.
        count_search_events_exact(pg, timeout_s=0.001, labels=None, scope=None)
    assert getattr(err.value.orig, "pgcode", None) == "57014"
    pg.rollback()
    # SET LOCAL: the next transaction on the same connection is unbounded.
    assert count_search_events_exact(pg, labels=["car"], scope=None) == 5000
