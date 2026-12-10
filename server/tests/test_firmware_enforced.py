# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Firmware (host OS updates) by permission (RBAC plan P3, firmware area).

Every firmware route was superuser-only. ``firmware.view`` now reads the
host system, pending updates and the auto-update policy, and checks for
updates (which changes nothing); ``firmware.manage`` applies updates and
sets the policy.

Run with:
    cd server && pytest tests/test_firmware_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env, monkeypatch):  # noqa: F811 - the shared fixture
    import routers.firmware as firmware

    # Never touch the test machine's package manager.
    monkeypatch.setattr(firmware, "_check_updates", lambda: {"available": 0, "packages": []})
    monkeypatch.setattr(firmware.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("no package manager in tests")))
    _mount(env, "routers.firmware")
    _add_user(env, "looker", ["firmware.view"], cameras=())
    _add_user(env, "nobody", ["cameras.view", "settings.view"], cameras=(3,))
    return env


@pytest.mark.parametrize("path", ("/api/v1/firmware/system-info",
                                  "/api/v1/firmware/update-status",
                                  "/api/v1/firmware/auto-update"))
def test_firmware_view_reads_them(ctx, path):
    assert ctx.client.get(path, headers=ctx.jwt("looker")).status_code == 200, path
    assert ctx.client.get(path, headers=ctx.jwt("nobody")).status_code == 403, path


def test_checking_needs_view_and_applying_needs_manage(ctx):
    assert ctx.client.post("/api/v1/firmware/check-updates",
                           headers=ctx.jwt("looker")).status_code == 200
    assert ctx.client.post("/api/v1/firmware/apply-updates",
                           headers=ctx.jwt("looker")).status_code == 403
    assert ctx.client.put("/api/v1/firmware/auto-update", json={"enabled": True},
                          headers=ctx.jwt("looker")).status_code == 403


def test_the_upgrade():
    from services.enforcement_migrations import MIGRATIONS

    by_id = {m.id: m for m in MIGRATIONS}
    assert by_id["p3-firmware-view"].announce
    assert by_id["p3-firmware-manage"].strip
