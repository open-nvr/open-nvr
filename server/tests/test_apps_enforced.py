# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Apps by permission (RBAC plan P3, apps area).

App pages, the bus, the catalog index, install status and the camera picker
were any signed-in user's; ``apps.view`` now gates them. App actions need
``apps.actions`` (a camera action still needs the camera's manage right).
Enabling, disabling, licences, network egress, the overlay and an app's
site-wide settings were superuser-only and need the new ``apps.manage``.
On upgrade ``apps.actions`` goes to the roles that hold ``cameras.manage``.

Run with:
    cd server && pytest tests/test_apps_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_apps_camera_scope import MANIFEST
from tests.test_live_view_enforced import _add_user, _mount

APP = "occupancy-counting"


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.apps")
    m = env.models
    s = env.Session()
    try:
        s.add(m.InstalledApp(id=APP, name="Occupancy Counting", version="1.0.0",
                             url="http://occupancy:9200", manifest_json=MANIFEST,
                             enabled=True, config_json={"max_occupancy": 25}))
        s.commit()
    finally:
        s.close()
    _add_user(env, "browser", ["apps.view"], cameras=(3,))
    _add_user(env, "runner", ["apps.view", "apps.actions"], cameras=(3,))
    _add_user(env, "keeper", ["apps.view", "apps.manage"], cameras=(3,))
    _add_user(env, "nobody", ["cameras.view", "live.view"], cameras=(3,))
    return env


@pytest.mark.parametrize("path", ("/api/v1/apps/bus", f"/api/v1/apps/{APP}/cameras",
                                  "/api/v1/apps/index", f"/api/v1/apps/{APP}/ui",
                                  f"/api/v1/apps/index/{APP}/install-status"))
def test_app_reads_need_apps_view(ctx, path):
    assert ctx.client.get(path, headers=ctx.jwt("nobody")).status_code == 403, path
    assert ctx.client.get(path, headers=ctx.jwt("browser")).status_code != 403, path


def test_actions_need_apps_actions(ctx):
    path = f"/api/v1/apps/{APP}/actions/export"
    assert ctx.client.post(path, json={}, headers=ctx.jwt("browser")).status_code == 403
    # Past the gate (the app itself is unreachable in tests).
    assert ctx.client.post(path, json={}, headers=ctx.jwt("runner")).status_code != 403


@pytest.mark.parametrize("method,path,body", [
    ("post", f"/api/v1/apps/{APP}/disable", None),
    ("post", f"/api/v1/apps/{APP}/enable", None),
    ("put", f"/api/v1/apps/{APP}/overlay", {"enabled": True}),
    ("put", f"/api/v1/apps/{APP}/egress", {"allow": []}),
    ("put", f"/api/v1/apps/{APP}/license", {"license_key": "k"}),
    ("delete", f"/api/v1/apps/{APP}/license", None),
])
def test_site_decisions_need_apps_manage(ctx, method, path, body):
    kwargs = {"json": body} if body is not None else {}
    r = getattr(ctx.client, method)(path, headers=ctx.jwt("runner"), **kwargs)
    assert r.status_code == 403, (path, r.status_code)


def test_apps_manage_disables_and_enables(ctx):
    r = ctx.client.post(f"/api/v1/apps/{APP}/disable", headers=ctx.jwt("keeper"))
    assert r.status_code == 200 and r.json()["enabled"] is False
    r = ctx.client.post(f"/api/v1/apps/{APP}/enable", headers=ctx.jwt("keeper"))
    assert r.status_code == 200 and r.json()["enabled"] is True


def test_site_wide_config_needs_apps_manage(ctx):
    path = f"/api/v1/apps/{APP}/config"
    r = ctx.client.put(path, json={"max_occupancy": 30}, headers=ctx.jwt("runner"))
    assert r.status_code == 403 and "apps.manage" in r.json()["detail"]
    r = ctx.client.put(path, json={"max_occupancy": 30}, headers=ctx.jwt("keeper"))
    assert r.status_code == 200, r.text


def test_app_keys_stay_superuser_only(ctx):
    assert ctx.client.post(f"/api/v1/apps/{APP}/key/rotate",
                           headers=ctx.jwt("keeper")).status_code == 403


def test_the_upgrade_gives_apps_actions_to_camera_managers():
    from services.enforcement_migrations import MIGRATIONS
    from services.permission_catalog import UPGRADE_PATH_PERMISSIONS

    m = {m.id: m for m in MIGRATIONS}["p3-apps-actions"]
    assert m.permission == "apps.actions" and m.sources == ("cameras.manage",)
    new = {p.name: p for p in UPGRADE_PATH_PERMISSIONS}["apps.manage"]
    assert new.backfill_from is None  # a new ability: admins only
