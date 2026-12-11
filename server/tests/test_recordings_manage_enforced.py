# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Recording settings by permission (RBAC plan P3, recordings area).

The recording schedule, storage and retention, and orphaned footage, were
superuser-only. ``recordings.manage`` now reads and changes them and lists,
rescans and attaches orphaned footage; purging orphaned footage stays
superuser-only (D10). On upgrade ``recordings.manage``, which gated nothing
before, is taken from every role but admin.

Run with:
    cd server && pytest tests/test_recordings_manage_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env, tmp_path, monkeypatch):  # noqa: F811 - the shared fixture
    from core.config import settings

    monkeypatch.setattr(settings, "recordings_base_path", str(tmp_path / "rec"), raising=False)
    _mount(env, "routers.recordings", "routers.orphaned_recordings")
    _add_user(env, "keeper", ["recordings.manage"], cameras=())
    _add_user(env, "watcher", ["recordings.view", "settings.view"], cameras=(3,))
    return env


@pytest.mark.parametrize("path", ("/api/v1/recordings/schedule",
                                  "/api/v1/recordings/retention",
                                  "/api/v1/recordings/orphans"))
def test_recordings_manage_reads_them(ctx, path):
    assert ctx.client.get(path, headers=ctx.jwt("keeper")).status_code == 200, path
    assert ctx.client.get(path, headers=ctx.jwt("watcher")).status_code == 403, path


def test_recordings_manage_changes_the_schedule(ctx):
    body = ctx.client.get("/api/v1/recordings/schedule", headers=ctx.jwt("keeper")).json()
    assert ctx.client.put("/api/v1/recordings/schedule", json=body,
                          headers=ctx.jwt("watcher")).status_code == 403
    assert ctx.client.put("/api/v1/recordings/schedule", json=body,
                          headers=ctx.jwt("keeper")).status_code == 200


@pytest.mark.parametrize("method,path", [
    ("get", "/api/v1/recordings/storage"),
    ("put", "/api/v1/recordings/storage"),
    ("put", "/api/v1/recordings/retention"),
    ("post", "/api/v1/recordings/orphans/rescan"),
    ("post", "/api/v1/recordings/orphans/x/attach"),
])
def test_every_change_needs_recordings_manage(ctx, method, path):
    kwargs = {"json": {}} if method in ("put", "post") else {}
    r = getattr(ctx.client, method)(path, headers=ctx.jwt("watcher"), **kwargs)
    assert r.status_code == 403, (path, r.status_code)


def test_purging_orphaned_footage_stays_superuser_only(ctx):
    r = ctx.client.delete("/api/v1/recordings/orphans/x", headers=ctx.jwt("keeper"))
    assert r.status_code == 403


def test_the_upgrade_takes_recordings_manage_from_idle_roles():
    from services.enforcement_migrations import MIGRATIONS

    m = {m.id: m for m in MIGRATIONS}["p3-recordings-manage"]
    assert m.strip and m.permission == "recordings.manage"
