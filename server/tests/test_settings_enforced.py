# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Settings by permission (RBAC plan P3, settings area).

WebRTC, media source and uplink settings were superuser-only; the Live View
window layout was any signed-in user's to change, for everyone. Now
``settings.view`` reads the first three and ``settings.manage`` changes them
and the layout. The media server's credentials and the TLS private key stay
superuser-only: masked for everyone else, refused if changed, and the PEM
upload stays superuser-only.

Run with:
    cd server && pytest tests/test_settings_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount

MASK = "********"


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.webrtc", "routers.media_source", "routers.network",
           "routers.window_settings")
    _add_user(env, "reader", ["settings.view"], cameras=())
    _add_user(env, "changer", ["settings.view", "settings.manage"], cameras=())
    _add_user(env, "nobody", ["cameras.view"], cameras=())
    r = env.client.put("/api/v1/media-source/settings", headers=env.jwt("admin"),
                       json={"mediamtx_token": "tok-secret", "mediamtx_admin_token": "adm-secret",
                             "tls_key_pem": "-----BEGIN PRIVATE KEY-----x"})
    assert r.status_code == 200, r.text
    return env


READS = ("/api/v1/webrtc/settings", "/api/v1/webrtc/advertised",
         "/api/v1/media-source/settings", "/api/v1/network/uplink")


@pytest.mark.parametrize("path", READS)
def test_settings_view_reads_them(ctx, path):
    assert ctx.client.get(path, headers=ctx.jwt("reader")).status_code == 200
    assert ctx.client.get(path, headers=ctx.jwt("nobody")).status_code == 403


def test_secrets_are_masked_for_all_but_a_superuser(ctx):
    seen = ctx.client.get("/api/v1/media-source/settings", headers=ctx.jwt("reader")).json()
    assert seen["mediamtx_token"] == MASK and seen["mediamtx_admin_token"] == MASK
    assert seen["tls_key_pem"] == MASK
    full = ctx.client.get("/api/v1/media-source/settings", headers=ctx.jwt("admin")).json()
    assert full["mediamtx_token"] == "tok-secret"


def test_settings_manage_changes_them_but_not_the_secrets(ctx):
    put = lambda who, body: ctx.client.put("/api/v1/media-source/settings",  # noqa: E731
                                           json=body, headers=ctx.jwt(who))
    assert put("reader", {"hls_enabled": False}).status_code == 403
    # The form sends back what it read, masks included: that is no change.
    shown = ctx.client.get("/api/v1/media-source/settings", headers=ctx.jwt("changer")).json()
    r = put("changer", {**shown, "hls_enabled": False})
    assert r.status_code == 200, r.text
    assert r.json()["mediamtx_token"] == MASK
    full = ctx.client.get("/api/v1/media-source/settings", headers=ctx.jwt("admin")).json()
    assert full["hls_enabled"] is False and full["mediamtx_token"] == "tok-secret"
    assert full["tls_key_pem"].startswith("-----BEGIN PRIVATE KEY")
    # A new credential is a superuser's to set, the private key byok.manage's
    # (tests/test_byok_enforced.py).
    assert put("changer", {"mediamtx_token": "mine"}).status_code == 403
    assert put("changer", {"tls_key_pem": "-----BEGIN PRIVATE KEY-----y"}).status_code == 403
    r = ctx.client.post("/api/v1/media-source/settings/upload", headers=ctx.jwt("changer"),
                        files={"key_file": ("k.pem", b"-----BEGIN PRIVATE KEY-----z")})
    assert r.status_code == 403


def test_webrtc_and_uplink_changes_need_settings_manage(ctx):
    current = ctx.client.get("/api/v1/webrtc/settings", headers=ctx.jwt("admin")).json()
    assert ctx.client.put("/api/v1/webrtc/settings", json=current,
                          headers=ctx.jwt("reader")).status_code == 403
    assert ctx.client.put("/api/v1/webrtc/settings", json=current,
                          headers=ctx.jwt("changer")).status_code == 200
    uplink = ctx.client.get("/api/v1/network/uplink", headers=ctx.jwt("admin")).json()["settings"]
    assert ctx.client.put("/api/v1/network/uplink", json=uplink,
                          headers=ctx.jwt("reader")).status_code == 403


def test_the_live_view_layout_is_a_setting_now(ctx):
    layout = ctx.client.get("/api/v1/general/window-settings", headers=ctx.jwt("nobody"))
    assert layout.status_code == 200          # everyone still reads it
    body = layout.json()
    assert ctx.client.put("/api/v1/general/window-settings", json=body,
                          headers=ctx.jwt("nobody")).status_code == 403
    assert ctx.client.put("/api/v1/general/window-settings", json=body,
                          headers=ctx.jwt("changer")).status_code == 200
