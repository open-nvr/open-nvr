# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Customer Keys (BYOK) by permission.

The Customer Keys page shows for ``byok.manage``, but the server never
checked it: the page's reads took settings.view, its saves settings.manage,
the private key and the PEM upload a superuser. ``byok.manage`` now sets the
TLS certificate, private key and CA bundle and uploads them; settings.manage
keeps the certificate and CA bundle it could already set; the media
server's tokens stay a superuser's. The private key reads back masked to
all but a superuser. The name gated nothing, so the upgrade strips it from
every role but admin.

Run with:
    cd server && pytest tests/test_byok_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

MASK = "********"
URL = "/api/v1/media-source/settings"
KEY = "-----BEGIN PRIVATE KEY-----k"
CERT = "-----BEGIN CERTIFICATE-----c"


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.media_source")
    _add_user(env, "keeper", ["byok.manage"], cameras=())
    _add_user(env, "changer", ["settings.view", "settings.manage"], cameras=())
    _add_user(env, "nobody", ["cameras.view"], cameras=())
    r = env.client.put(URL, headers=env.jwt("admin"),
                       json={"mediamtx_token": "tok-secret", "tls_key_pem": KEY})
    assert r.status_code == 200, r.text
    return env


def _put(ctx, who, body):
    return ctx.client.put(URL, json=body, headers=ctx.jwt(who))


def test_byok_manage_reads_the_keys_only_masked(ctx):
    seen = ctx.client.get(URL, headers=ctx.jwt("keeper"))
    assert seen.status_code == 200, seen.text
    assert set(seen.json()) == {"tls_cert_pem", "tls_key_pem", "tls_ca_bundle_pem"}
    assert seen.json()["tls_key_pem"] == MASK
    assert ctx.client.get(URL, headers=ctx.jwt("nobody")).status_code == 403


def test_byok_manage_sets_the_certificate_and_private_key(ctx):
    r = _put(ctx, "keeper", {"tls_cert_pem": CERT, "tls_key_pem": KEY + "2"})
    assert r.status_code == 200, r.text
    assert r.json()["tls_key_pem"] == MASK and "mediamtx_token" not in r.json()
    full = ctx.client.get(URL, headers=ctx.jwt("admin")).json()
    assert full["tls_cert_pem"] == CERT and full["tls_key_pem"] == KEY + "2"
    # The masked key sent back is no change.
    assert _put(ctx, "keeper", {"tls_key_pem": MASK}).status_code == 200
    assert ctx.client.get(URL, headers=ctx.jwt("admin")).json()["tls_key_pem"] == KEY + "2"


def test_byok_manage_changes_nothing_else(ctx):
    assert _put(ctx, "keeper", {"hls_enabled": False}).status_code == 403
    assert _put(ctx, "keeper", {"mediamtx_token": "mine"}).status_code == 403
    assert _put(ctx, "nobody", {"tls_cert_pem": CERT}).status_code == 403


def test_settings_manage_keeps_the_certificate_but_not_the_key(ctx):
    assert _put(ctx, "changer", {"tls_cert_pem": CERT}).status_code == 200
    r = _put(ctx, "changer", {"tls_key_pem": KEY + "3"})
    assert r.status_code == 403 and "byok.manage" in r.json()["detail"]


def test_byok_manage_uploads_and_the_key_comes_back_masked(ctx):
    r = ctx.client.post(URL + "/upload", headers=ctx.jwt("keeper"),
                        files={"key_file": ("k.pem", (KEY + "4").encode())})
    assert r.status_code == 200, r.text
    assert r.json()["tls_key_pem"] == MASK
    assert ctx.client.get(URL, headers=ctx.jwt("admin")).json()["tls_key_pem"] == KEY + "4"
    r = ctx.client.post(URL + "/upload", headers=ctx.jwt("changer"),
                        files={"key_file": ("k.pem", b"x")})
    assert r.status_code == 403


def test_the_upgrade():
    from services.enforcement_migrations import MIGRATIONS

    m = {m.id: m for m in MIGRATIONS}["byok-manage-keys"]
    assert m.strip and m.permission == "byok.manage" and not m.announce
