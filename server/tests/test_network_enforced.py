# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Network by permission (RBAC plan P3, network area).

The camera LAN, firewall rules and the device firewall were superuser-only;
the intrusion-detection (Suricata) logs were any signed-in user's. Now
``network.view`` reads all of them and ``network.manage`` changes the first
three. On upgrade ``network.view`` is announced and ``network.manage`` (which
gated nothing before) is taken from every role but admin.

Run with:
    cd server && pytest tests/test_network_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    import importlib

    from fastapi import Depends

    from core.permissions import RequirePermission

    # routers/__init__ re-exports the APIRouter under the module's name.
    suricata_logs = importlib.import_module("routers.suricata_logs")

    _mount(env, "routers.network", "routers.security", "routers.device_firewall")
    # As main.py mounts it: the whole router behind network.view.
    env.client.app.include_router(suricata_logs.router, prefix="/api/v1",
                                  dependencies=[Depends(RequirePermission("network.view"))])
    _add_user(env, "reader", ["network.view"], cameras=())
    _add_user(env, "changer", ["network.view", "network.manage"], cameras=())
    _add_user(env, "nobody", ["cameras.view"], cameras=())
    return env


READS = ("/api/v1/network/camera-lan", "/api/v1/security/firewall/rules",
         "/api/v1/device-firewall/devices", "/api/v1/suricata/stats")


@pytest.mark.parametrize("path", READS)
def test_network_view_reads_them(ctx, path):
    assert ctx.client.get(path, headers=ctx.jwt("reader")).status_code == 200
    assert ctx.client.get(path, headers=ctx.jwt("nobody")).status_code == 403


def test_intrusion_logs_are_no_longer_for_every_signed_in_user(ctx):
    for path in ("/api/v1/suricata/logs", "/api/v1/suricata/logs/eve", "/api/v1/suricata/logs/fast"):
        assert ctx.client.get(path, headers=ctx.jwt("nobody")).status_code == 403


def test_network_manage_changes_firewall_rules(ctx):
    rule = {"name": "rtsp", "protocol": "tcp", "port_from": 554, "port_to": 554}
    assert ctx.client.post("/api/v1/security/firewall/rules", json=rule,
                           headers=ctx.jwt("reader")).status_code == 403
    r = ctx.client.post("/api/v1/security/firewall/rules", json=rule, headers=ctx.jwt("changer"))
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    assert ctx.client.delete(f"/api/v1/security/firewall/rules/{rid}",
                             headers=ctx.jwt("reader")).status_code == 403
    assert ctx.client.delete(f"/api/v1/security/firewall/rules/{rid}",
                             headers=ctx.jwt("changer")).status_code == 204


@pytest.mark.parametrize("method,path", [
    ("put", "/api/v1/network/camera-lan"),
    ("post", "/api/v1/network/camera-lan/isolate"),
    ("put", "/api/v1/device-firewall/enforcement"),
    ("post", "/api/v1/device-firewall/devices/1/approve"),
    ("post", "/api/v1/device-firewall/devices/1/block"),
    ("delete", "/api/v1/device-firewall/devices/1"),
])
def test_every_change_needs_network_manage(ctx, method, path):
    kwargs = {"json": {}} if method in ("put", "post") else {}
    r = getattr(ctx.client, method)(path, headers=ctx.jwt("reader"), **kwargs)
    assert r.status_code == 403, (path, r.status_code)


def test_the_upgrade_takes_network_manage_from_idle_roles():
    from services.enforcement_migrations import MIGRATIONS

    by_id = {m.id: m for m in MIGRATIONS}
    assert by_id["p3-network-manage"].strip and by_id["p3-network-manage"].permission == "network.manage"
    assert by_id["p3-network-view"].announce
