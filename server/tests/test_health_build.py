# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""/health names the build: the updater tells two builds of one version apart by it.

And it is 503 until core has set up its database schema (#1091): a core
whose schema setup failed has no admin, and passed as healthy, so nginx,
the installer and the updater all went ahead in front of it.
"""

from __future__ import annotations

import asyncio
import json

import pytest


@pytest.fixture
def ready(monkeypatch):
    from core import database

    monkeypatch.setattr(database, "_schema_ready", True)


def test_health_reports_the_build_commit(monkeypatch, ready):
    import main

    monkeypatch.setenv("OPENNVR_BUILD_COMMIT", "0123abcd" * 5)
    body = asyncio.run(main.health_check())
    assert body["version"] == main.__version__
    assert body["commit"] == "0123abcd" * 5


def test_a_local_build_reports_no_commit(monkeypatch, ready):
    import main

    monkeypatch.setenv("OPENNVR_BUILD_COMMIT", "")
    assert asyncio.run(main.health_check())["commit"] is None
    monkeypatch.delenv("OPENNVR_BUILD_COMMIT")
    assert asyncio.run(main.health_check())["commit"] is None


def test_health_is_503_until_the_schema_is_set_up(monkeypatch):
    import main
    from core import database

    monkeypatch.setattr(database, "_schema_ready", False)
    monkeypatch.setenv("OPENNVR_BUILD_COMMIT", "0123abcd" * 5)
    resp = asyncio.run(main.health_check())
    assert resp.status_code == 503
    body = json.loads(resp.body)
    assert body["status"] == "starting" and body["database"] == "not initialised"
    # Still names the build, so the updater can say which one did not come up.
    assert body["commit"] == "0123abcd" * 5 and body["version"] == main.__version__

    database.mark_schema_ready()
    assert asyncio.run(main.health_check())["status"] == "healthy"


def test_startup_marks_the_schema_ready_only_after_init_db():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "server" / "main.py").read_text(encoding="utf-8")
    lifespan = src[src.index("async def lifespan"):]
    init = lifespan.index("init_db()")
    mark = lifespan.index("mark_schema_ready()")
    failed = lifespan.index("Database initialization failed")
    # Inside the try, after init_db() returned: a failure skips it.
    assert init < mark < failed
