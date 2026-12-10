# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Cloud by permission (RBAC plan P3, cloud area).

Cloud settings, cloud streaming targets and cloud uploads were
superuser-only; cloud AI providers and cloud inference were any signed-in
user's. ``cloud.view`` now reads the first three and ``cloud.manage``
changes them and uses providers and inference (owners may still delete
their own provider rows). Cloud credentials show only to a superuser, and
never in the audit log.

Run with:
    cd server && pytest tests/test_cloud_enforced.py -v
"""
from __future__ import annotations

import json

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.cloud", "routers.cloud_streaming", "routers.cloud_providers",
           "routers.cloud_inference")
    _add_user(env, "looker", ["cloud.view"], cameras=())
    _add_user(env, "setter", ["cloud.view", "cloud.manage"], cameras=())
    _add_user(env, "nobody", ["cameras.view"], cameras=(3,))
    return env


SETTINGS = {"streaming": {"enabled": True, "server_url": "rtmp://x", "auth_token": "tok"},
            "recording": {"enabled": True, "server_url": "https://s3", "bucket": "b",
                          "access_key": "AK", "secret_key": "SK"}}


@pytest.mark.parametrize("path", ("/api/v1/cloud/settings", "/api/v1/cloud-streaming/targets",
                                  "/api/v1/cloud-streaming/presets"))
def test_cloud_view_reads_them(ctx, path):
    assert ctx.client.get(path, headers=ctx.jwt("looker")).status_code == 200, path
    assert ctx.client.get(path, headers=ctx.jwt("nobody")).status_code == 403, path


@pytest.mark.parametrize("method,path", [
    ("put", "/api/v1/cloud/settings"), ("post", "/api/v1/cloud/test"),
    ("post", "/api/v1/cloud-streaming/targets"),
    ("post", "/api/v1/cloud-providers/credentials"), ("get", "/api/v1/cloud-providers/credentials"),
    ("get", "/api/v1/cloud-providers/models"), ("get", "/api/v1/cloud-inference/jobs"),
    ("get", "/api/v1/cloud-inference/results"),
])
def test_changes_and_ai_providers_need_cloud_manage(ctx, method, path):
    kwargs = {"json": {}} if method in ("put", "post") else {}
    r = getattr(ctx.client, method)(path, headers=ctx.jwt("looker"), **kwargs)
    assert r.status_code == 403, (path, r.status_code)


def test_credentials_are_masked_and_kept(ctx):
    put = ctx.client.put("/api/v1/cloud/settings", json=SETTINGS, headers=ctx.jwt("setter"))
    assert put.status_code == 200, put.text
    assert put.json()["recording"]["secret_key"] == "********"
    seen = ctx.client.get("/api/v1/cloud/settings", headers=ctx.jwt("looker")).json()
    assert seen["recording"]["access_key"] == "********"
    assert seen["streaming"]["auth_token"] == "********"
    # Sending the mask back keeps the stored value.
    seen["recording"]["bucket"] = "b2"
    assert ctx.client.put("/api/v1/cloud/settings", json=seen,
                          headers=ctx.jwt("setter")).status_code == 200
    real = ctx.client.get("/api/v1/cloud/settings", headers=ctx.jwt("admin")).json()
    assert real["recording"]["secret_key"] == "SK" and real["recording"]["bucket"] == "b2"
    # The audit log never holds them.
    s = ctx.Session()
    try:
        rows = s.query(ctx.models.AuditLog).filter_by(entity_type="cloud").all()
        assert rows and all("SK" not in json.dumps(r.details) and "AK" not in json.dumps(r.details)
                            for r in rows)
    finally:
        s.close()


def test_the_upgrade():
    from services.enforcement_migrations import MIGRATIONS

    by_id = {m.id: m for m in MIGRATIONS}
    assert by_id["p3-cloud-view"].announce and by_id["p3-cloud-view"].permission == "cloud.view"
    assert by_id["p3-cloud-manage"].strip and by_id["p3-cloud-manage"].permission == "cloud.manage"
