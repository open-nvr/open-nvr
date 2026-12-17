# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The alarm policy by permission.

Ring modes, call/SMS/webhook actions and test alarms were superuser-only,
so ``alerts.manage`` ("Alarm actions and alarm settings") gave a person
nothing; only API tokens used it, to acknowledge. These routes now need
it (superusers pass), and the upgrade announces who now reaches them.

Run with:
    cd server && pytest tests/test_alerts_manage_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

POLICY = [
    ("post", "/api/v1/alerts-inbox/test", {"severity": "low"}),
    ("get", "/api/v1/alerts-inbox/actions", None),
    ("put", "/api/v1/alerts-inbox/actions", {}),
    ("post", "/api/v1/alerts-inbox/actions/test", {}),
    ("put", "/api/v1/alerts-inbox/ring-config", {"ring": {"low": "ping"}}),
]


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.alerts_inbox")
    _add_user(env, "looker", ["alerts.view"], cameras=())
    _add_user(env, "setter", ["alerts.view", "alerts.manage"], cameras=())
    return env


def _call(ctx, who, method, path, body):
    kwargs = {"json": body} if body is not None else {}
    return getattr(ctx.client, method)(path, headers=ctx.jwt(who), **kwargs)


@pytest.mark.parametrize("method,path,body", POLICY)
def test_the_alarm_policy_needs_alerts_manage(ctx, method, path, body):
    assert _call(ctx, "looker", method, path, body).status_code == 403, path


def test_alerts_manage_reads_and_changes_the_policy(ctx):
    for who in ("setter", "admin"):
        assert _call(ctx, who, "get", "/api/v1/alerts-inbox/actions", None).status_code == 200
        assert _call(ctx, who, "put", "/api/v1/alerts-inbox/actions", {}).status_code == 200
        r = _call(ctx, who, "put", "/api/v1/alerts-inbox/ring-config", {"ring": {"low": "ping"}})
        assert r.status_code == 200, r.text
    # Everyone with alerts.view still reads how the site rings.
    assert _call(ctx, "looker", "get", "/api/v1/alerts-inbox/ring-config", None).status_code == 200


def test_the_upgrade():
    from services.enforcement_migrations import MIGRATIONS

    m = {m.id: m for m in MIGRATIONS}["alerts-manage-policy"]
    assert m.announce and m.permission == "alerts.manage" and not m.strip
