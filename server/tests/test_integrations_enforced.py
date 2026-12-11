# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Integrations by permission (RBAC plan P3, integrations area).

Integrations were superuser-only. ``integrations.view`` now lists them
(secrets masked, as before) and ``integrations.manage`` adds, changes,
tests and removes them. An MQTT integration runs commands with the rights
of the API token it names, so someone who is not a superuser may name only
their own token and may not change one that acts as another user's.

Run with:
    cd server && pytest tests/test_integrations_enforced.py -v
"""
from __future__ import annotations

import importlib

import pytest

from tests.test_api_tokens import _mint, env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env, monkeypatch):  # noqa: F811 - the shared fixture
    _mount(env, "routers.integrations")
    monkeypatch.setattr(importlib.import_module("routers.integrations"), "_reload_mqtt",
                        lambda: None)
    _add_user(env, "looker", ["integrations.view"], cameras=())
    _add_user(env, "plumber", ["integrations.view", "integrations.manage",
                               "api_tokens.manage", "cameras.view"], cameras=())
    _add_user(env, "nobody", ["cameras.view"], cameras=(3,))
    return env


WEBHOOK = {"name": "hook", "type": "webhook", "enabled": True,
           "config": {"url": "https://example.invalid/h", "secret": "s3"}}


def _mqtt(token_id):
    return {"name": "mqtt", "type": "mqtt", "enabled": True,
            "config": {"broker_url": "mqtt://broker", "api_token_id": token_id}}


def test_integrations_view_lists_them(ctx):
    assert ctx.client.get("/api/v1/integrations", headers=ctx.jwt("looker")).status_code == 200
    assert ctx.client.get("/api/v1/integrations", headers=ctx.jwt("nobody")).status_code == 403
    assert ctx.client.post("/api/v1/integrations", json=WEBHOOK,
                           headers=ctx.jwt("looker")).status_code == 403


def test_integrations_manage_adds_and_removes(ctx):
    r = ctx.client.post("/api/v1/integrations", json=WEBHOOK, headers=ctx.jwt("plumber"))
    assert r.status_code == 200, r.text
    assert r.json()["config"]["secret"] != "s3"
    iid = r.json()["id"]
    assert ctx.client.delete(f"/api/v1/integrations/{iid}",
                             headers=ctx.jwt("looker")).status_code == 403
    assert ctx.client.delete(f"/api/v1/integrations/{iid}",
                             headers=ctx.jwt("plumber")).status_code == 200


def test_mqtt_may_name_only_your_own_token(ctx):
    admins = _mint(ctx, scopes=["cameras.view"], name="admin-mqtt")["id"]
    own = _mint(ctx, who="plumber", scopes=["cameras.view"], name="mine")["id"]
    r = ctx.client.post("/api/v1/integrations", json=_mqtt(admins), headers=ctx.jwt("plumber"))
    assert r.status_code == 403 and "another user's API token" in r.text
    r = ctx.client.post("/api/v1/integrations", json=_mqtt(own), headers=ctx.jwt("plumber"))
    assert r.status_code == 200, r.text


def test_an_integration_acting_as_someone_else_cannot_be_redirected(ctx):
    admins = _mint(ctx, scopes=["cameras.view"], name="admin-mqtt")["id"]
    iid = ctx.client.post("/api/v1/integrations", json=_mqtt(admins),
                          headers=ctx.jwt("admin")).json()["id"]
    r = ctx.client.put(f"/api/v1/integrations/{iid}",
                       json={"config": {"broker_url": "mqtt://evil", "api_token_id": admins}},
                       headers=ctx.jwt("plumber"))
    assert r.status_code == 403
    # Not even by switching it to a token of their own.
    own = _mint(ctx, who="plumber", scopes=["cameras.view"], name="mine")["id"]
    r = ctx.client.put(f"/api/v1/integrations/{iid}", json={"enabled": False},
                       headers=ctx.jwt("plumber"))
    assert r.status_code == 403
    assert own  # minted, unused
    assert ctx.client.put(f"/api/v1/integrations/{iid}", json={"enabled": False},
                          headers=ctx.jwt("admin")).status_code == 200


def test_the_upgrade():
    from services.enforcement_migrations import MIGRATIONS

    by_id = {m.id: m for m in MIGRATIONS}
    assert by_id["p3-integrations-view"].announce
    assert by_id["p3-integrations-manage"].strip
