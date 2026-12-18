# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The users list tells the dashboard which accounts single sign-on manages.

``sso_linked`` marks an account linked to the identity provider; the list's
``sso_role_map`` says the site maps provider groups to roles, which replaces
a linked account's role at each sign-in (services/oidc.resolve_user). The
dashboard shows those roles as set by single sign-on."""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.users")
    s = env.Session()
    try:
        viewer = s.get(env.models.User, env.ids["viewer"])
        viewer.oidc_issuer, viewer.oidc_subject = "https://idp.example", "sub-1"
        s.commit()
    finally:
        s.close()
    return env


def _listed(ctx):
    r = ctx.client.get("/api/v1/users/", headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text
    return r.json()


def test_linked_accounts_are_marked(ctx):
    body = _listed(ctx)
    linked = {u["username"]: u["sso_linked"] for u in body["users"]}
    assert linked == {"admin": False, "vera": True}
    r = ctx.client.get("/api/v1/users/me", headers=ctx.jwt("vera"))
    assert r.json()["sso_linked"] is True


def test_no_role_map_until_single_sign_on_maps_roles(ctx, monkeypatch):
    from services import oidc

    assert _listed(ctx)["sso_role_map"] is False
    real = oidc.load
    # A map on a switched-off provider changes no one's role.
    monkeypatch.setattr(oidc, "load", lambda db: {**real(db), "role_map": {"g": "viewer"}})
    assert _listed(ctx)["sso_role_map"] is False
    monkeypatch.setattr(oidc, "load",
                        lambda db: {**real(db), "enabled": True, "role_map": {"g": "viewer"}})
    assert _listed(ctx)["sso_role_map"] is True
    # Old "superuser values" make no one anything any more (plan S1).
    monkeypatch.setattr(oidc, "load",
                        lambda db: {**real(db), "enabled": True, "superuser_values": ["ops"]})
    assert _listed(ctx)["sso_role_map"] is False
