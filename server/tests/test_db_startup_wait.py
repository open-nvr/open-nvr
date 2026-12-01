# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Core waits for its database at startup instead of trying once. (#1090)

A fresh install on an arm64 board: Docker Compose attached core to the
database's network 21 s after core started. Core's single schema setup ran
in that gap, failed on ``could not translate host name "db"``, and nothing
tried again: core served for good against a database with no tables, no
admin and no setup token.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from core.database import wait_for_database

REPO_ROOT = Path(__file__).resolve().parents[2]


class _Clock:
    def __init__(self):
        self.t = 0.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


class _Engine:
    """Refuses the first ``fails`` connections like psycopg2 does when the
    host name does not resolve, then answers."""

    def __init__(self, fails: int, error: Exception | None = None):
        self.fails = fails
        self.calls = 0
        self.error = error

    def connect(self):
        self.calls += 1
        if self.calls <= self.fails:
            raise self.error or OperationalError(
                "SELECT 1", {}, Exception('could not translate host name "db" to address'))
        engine = self

        class _Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, _stmt):
                engine.executed = True

        return _Conn()


def test_it_retries_until_the_database_answers():
    clock, eng = _Clock(), _Engine(fails=3)
    assert wait_for_database(60, _engine=eng, _sleep=clock.sleep, _now=clock.now) is True
    assert eng.calls == 4 and eng.executed
    # Backs off, capped, so a slow board is not hammered and a short gap
    # (21 s in the report) is covered quickly.
    assert clock.slept == [2.0, 3.0, 4.5]


def test_it_gives_up_after_the_timeout():
    clock, eng = _Clock(), _Engine(fails=10_000)
    assert wait_for_database(30, _engine=eng, _sleep=clock.sleep, _now=clock.now) is False
    assert clock.t >= 30
    assert max(clock.slept) <= 10.0


def test_a_database_that_answers_is_not_waited_for():
    clock, eng = _Clock(), _Engine(fails=0)
    assert wait_for_database(60, _engine=eng, _sleep=clock.sleep, _now=clock.now) is True
    assert clock.slept == []


def test_only_connection_failures_are_retried():
    """Anything but a connection failure is init_db()'s to report, as before:
    waiting would only hide it."""
    clock, eng = _Clock(), _Engine(fails=1, error=ValueError("not a connection problem"))
    with pytest.raises(ValueError):
        wait_for_database(60, _engine=eng, _sleep=clock.sleep, _now=clock.now)
    assert eng.calls == 1


def test_startup_waits_before_it_touches_the_database_and_exits_if_it_never_comes():
    src = (REPO_ROOT / "server" / "main.py").read_text(encoding="utf-8")
    lifespan = src[src.index("async def lifespan"):]
    wait = lifespan.index("wait_for_database(settings.db_startup_wait_seconds)")
    assert wait < lifespan.index("init_db()"), "the wait must come before the schema setup"
    # Not reachable in time: startup fails, uvicorn exits, supervisord
    # (autorestart=true) starts core again; it never serves without a schema.
    assert re.search(r"if not wait_for_database\(.*?\):\s*\n\s*raise ", lifespan[wait - 20:], re.S)
    sup = (REPO_ROOT / "supervisord.conf").read_text(encoding="utf-8")
    backend = sup[sup.index("[program:opennvr-backend]"):]
    backend = backend[: backend.index("\n[", 1)] if "\n[" in backend[1:] else backend
    assert "autorestart=true" in backend
