# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Low-res agent substream: derive the sub URL, provision a source-on-demand
`-sub` MediaMTX path, and offer it to the camera-agent via /streams/{id}/info
as `urls.webrtc_sub` (main UI keeps the full-res `webrtc`). No DB — handlers
and services are exercised directly with mocked collaborators."""
from __future__ import annotations

import asyncio
import os
import secrets
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
try:
    from cryptography.fernet import Fernet

    os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())
except Exception:
    pass
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")

# A sibling test module may have installed a minimal STUB of
# core.logging_config (via sys.modules) lacking some loggers our imports
# need (e.g. mediamtx_logger). Backfill defensively so importing the
# services/routers under test works whichever module's stub won — the same
# guard test_camera_snapshot uses.
import core.logging_config as _lc  # noqa: E402


class _L:  # permissive no-op logger
    def __getattr__(self, _n):
        return lambda *a, **kw: None


for _name in (
    "main_logger", "auth_logger", "camera_logger", "recording_logger",
    "rtsp_logger", "api_logger", "mediamtx_logger", "config_logger",
    "storage_logger", "stream_logger", "ai_logger", "system_logger",
    "security_logger",
):
    _obj = getattr(_lc, _name, None)
    if _obj is None:
        setattr(_lc, _name, _L())
        continue
    for _m in ("info", "warning", "error", "debug", "exception",
               "critical", "log", "log_action"):
        if not hasattr(_obj, _m):
            try:
                setattr(_obj, _m, lambda *a, **kw: None)
            except (AttributeError, TypeError):
                pass

from services.camera_source_resolver import derive_substream_url  # noqa: E402
from services.stream_service import substream_name  # noqa: E402
# Import the modules under test HERE (with the backfill active) so they're
# cached in sys.modules — a sibling that re-stubs core.logging_config after
# this point can't break a fresh import at test-run time.
from services import mediamtx_admin_service as mmadmin  # noqa: E402
from routers import streams as streams_mod  # noqa: E402


# ── derivation ─────────────────────────────────────────────────────────


def test_derive_substream_url_vendor_conventions():
    assert derive_substream_url(
        "rtsp://u:p@1.2.3.4:554/cam/realmonitor?channel=1&subtype=0"
    ) == "rtsp://u:p@1.2.3.4:554/cam/realmonitor?channel=1&subtype=1"
    assert derive_substream_url(
        "rtsp://1.2.3.4:554/Streaming/Channels/101"
    ) == "rtsp://1.2.3.4:554/Streaming/Channels/102"
    assert derive_substream_url(
        "rtsp://1.2.3.4/Streaming/Channels/201"
    ) == "rtsp://1.2.3.4/Streaming/Channels/202"
    # Unknown convention → None (caller must not guess; falls back to main).
    assert derive_substream_url("rtsp://1.2.3.4:554/live/main") is None
    assert derive_substream_url(None) is None


def test_substream_name():
    assert substream_name("cam-1") == "cam-1-sub"


# ── provisioning: a source-on-demand `-sub` path is added ──────────────


def test_provision_substream_adds_on_demand_path(monkeypatch):
    mod = mmadmin
    MediaMtxAdminService = mmadmin.MediaMtxAdminService

    posts: list[tuple[str, dict]] = []

    class _Resp:
        status_code = 200
        is_success = True
        text = "{}"

    class _Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, headers=None):
            posts.append((url, json)); return _Resp()

    monkeypatch.setattr(mod.httpx, "AsyncClient", lambda *a, **k: _Client())
    monkeypatch.setattr(MediaMtxAdminService, "_base", staticmethod(lambda: "http://mtx/v3"))
    monkeypatch.setattr(MediaMtxAdminService, "_headers", staticmethod(lambda: {}))
    monkeypatch.setattr(mod.settings, "mediamtx_stream_prefix", "cam-")
    monkeypatch.setattr(mod.settings, "mediamtx_path_mode", "id", raising=False)

    cfg = {"source_url": "rtsp://1.2.3.4:554/Streaming/Channels/101",
           "rtsp_transport": "tcp"}
    asyncio.run(MediaMtxAdminService._provision_substream(1, "1.2.3.4", cfg))

    assert len(posts) == 1
    url, body = posts[0]
    assert url.endswith("/config/paths/add/cam-1-sub")
    assert body["source"] == "rtsp://1.2.3.4:554/Streaming/Channels/102"
    assert body["sourceOnDemand"] is True
    # pathDefaults records every path; the sub must opt out or each camera
    # is recorded twice (once more for every reader of its sub).
    assert body["record"] is False


def test_provision_substream_prefers_stored_url(monkeypatch):
    # An operator-stored substream_url wins over the vendor-derived default —
    # covers cameras whose sub path isn't a Hikvision/Dahua convention.
    mod = mmadmin
    MediaMtxAdminService = mmadmin.MediaMtxAdminService
    posts: list[tuple[str, dict]] = []

    class _Resp:
        status_code = 200
        is_success = True
        text = "{}"

    class _Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, headers=None):
            posts.append((url, json)); return _Resp()

    monkeypatch.setattr(mod.httpx, "AsyncClient", lambda *a, **k: _Client())
    monkeypatch.setattr(MediaMtxAdminService, "_base", staticmethod(lambda: "http://mtx/v3"))
    monkeypatch.setattr(MediaMtxAdminService, "_headers", staticmethod(lambda: {}))
    monkeypatch.setattr(mod.settings, "mediamtx_stream_prefix", "cam-")
    monkeypatch.setattr(mod.settings, "mediamtx_path_mode", "id", raising=False)

    cfg = {"source_url": "rtsp://1.2.3.4/live/main",       # not derivable
           "substream_url": "rtsp://1.2.3.4:554/vendor/lowres"}
    asyncio.run(MediaMtxAdminService._provision_substream(1, "1.2.3.4", cfg))

    assert len(posts) == 1
    assert posts[0][1]["source"] == "rtsp://1.2.3.4:554/vendor/lowres"


def test_provision_substream_replaces_on_conflict(monkeypatch):
    # A sub that already exists is refreshed in place via /replace so a
    # changed substream URL/transport actually takes effect — mirrors the
    # atomic replace flow of the main path (no delete window).
    mod = mmadmin
    MediaMtxAdminService = mmadmin.MediaMtxAdminService
    posts: list[tuple[str, dict]] = []

    class _ConflictResp:
        status_code = 400
        is_success = False
        text = '{"error": "path already exists"}'

    class _OkResp:
        status_code = 200
        is_success = True
        text = "{}"

    class _Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, headers=None):
            posts.append((url, json))
            return _ConflictResp() if "/add/" in url else _OkResp()

    monkeypatch.setattr(mod.httpx, "AsyncClient", lambda *a, **k: _Client())
    monkeypatch.setattr(MediaMtxAdminService, "_base", staticmethod(lambda: "http://mtx/v3"))
    monkeypatch.setattr(MediaMtxAdminService, "_headers", staticmethod(lambda: {}))
    monkeypatch.setattr(mod.settings, "mediamtx_stream_prefix", "cam-")
    monkeypatch.setattr(mod.settings, "mediamtx_path_mode", "id", raising=False)

    cfg = {"source_url": "rtsp://1.2.3.4:554/Streaming/Channels/101",
           "rtsp_transport": "tcp"}
    asyncio.run(MediaMtxAdminService._provision_substream(1, "1.2.3.4", cfg))

    assert len(posts) == 2
    assert posts[0][0].endswith("/config/paths/add/cam-1-sub")
    assert posts[1][0].endswith("/config/paths/replace/cam-1-sub")
    assert posts[1][1]["source"] == "rtsp://1.2.3.4:554/Streaming/Channels/102"
    # The replace is what fixes a sub provisioned by an older release.
    assert posts[1][1]["record"] is False


def _sub_client(posts, gets, current):
    """A MediaMTX stand-in: add says "already exists", get returns ``current``."""

    class _Resp:
        def __init__(self, status, body):
            self.status_code = status
            self.is_success = status < 400
            self.text = body if isinstance(body, str) else "{}"
            self._body = body

        def json(self):
            return self._body

    class _Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, headers=None):
            posts.append((url, json))
            if "/add/" in url:
                return _Resp(400, '{"error": "path already exists"}')
            return _Resp(200, {})
        async def get(self, url, headers=None):
            gets.append(url)
            return _Resp(200, current)

    return _Client()


def _patch_mtx(monkeypatch, client):
    monkeypatch.setattr(mmadmin.httpx, "AsyncClient", lambda *a, **k: client)
    monkeypatch.setattr(mmadmin.MediaMtxAdminService, "_base", staticmethod(lambda: "http://mtx/v3"))
    monkeypatch.setattr(mmadmin.MediaMtxAdminService, "_headers", staticmethod(lambda: {}))
    monkeypatch.setattr(mmadmin.settings, "mediamtx_stream_prefix", "cam-")
    monkeypatch.setattr(mmadmin.settings, "mediamtx_path_mode", "id", raising=False)


_HIK_CFG = {"source_url": "rtsp://1.2.3.4:554/Streaming/Channels/101", "rtsp_transport": "tcp"}


def test_an_unchanged_substream_is_left_alone(monkeypatch):
    # Every core start re-provisions every camera; rewriting an unchanged sub
    # cost a full MediaMTX config reload per camera (#1367).
    posts, gets = [], []
    running = {"name": "cam-1-sub", "source": "rtsp://1.2.3.4:554/Streaming/Channels/102",
               "rtspTransport": "tcp", "sourceOnDemand": True, "record": False,
               "sourceOnDemandStartTimeout": "10s", "readTimeout": "10s"}
    _patch_mtx(monkeypatch, _sub_client(posts, gets, running))
    asyncio.run(mmadmin.MediaMtxAdminService._provision_substream(1, "1.2.3.4", _HIK_CFG))
    assert [u for u, _ in posts] == ["http://mtx/v3/config/paths/add/cam-1-sub"]
    assert gets == ["http://mtx/v3/config/paths/get/cam-1-sub"]


def test_a_changed_substream_is_still_replaced(monkeypatch):
    posts, gets = [], []
    running = {"source": "rtsp://1.2.3.4:554/old-sub", "rtspTransport": "tcp",
               "sourceOnDemand": True, "record": False}
    _patch_mtx(monkeypatch, _sub_client(posts, gets, running))
    asyncio.run(mmadmin.MediaMtxAdminService._provision_substream(1, "1.2.3.4", _HIK_CFG))
    assert posts[-1][0] == "http://mtx/v3/config/paths/replace/cam-1-sub"
    assert posts[-1][1]["source"] == "rtsp://1.2.3.4:554/Streaming/Channels/102"


def test_path_configs_compare_durations_by_value():
    match = mmadmin._path_conf_matches
    # MediaMTX hands "60s" back as "1m0s": the same value, not a change.
    assert match({"recordSegmentDuration": "1m0s", "record": True},
                 {"recordSegmentDuration": "60s", "record": True})
    assert match({"sourceOnDemandCloseAfter": "10s"}, {"sourceOnDemandCloseAfter": "10000ms"})
    assert not match({"recordSegmentDuration": "2m0s"}, {"recordSegmentDuration": "60s"})
    assert not match({"source": "rtsp://a/1"}, {"source": "rtsp://a/2"})
    # A key MediaMTX does not hold is a change.
    assert not match({}, {"record": False})
    assert not match(None, {"record": False})


def test_provision_substream_skips_when_not_derivable(monkeypatch):
    mod = mmadmin
    MediaMtxAdminService = mmadmin.MediaMtxAdminService

    posts = []

    class _Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, headers=None):
            posts.append(url)

    monkeypatch.setattr(mod.httpx, "AsyncClient", lambda *a, **k: _Client())
    monkeypatch.setattr(MediaMtxAdminService, "_base", staticmethod(lambda: "http://mtx/v3"))
    monkeypatch.setattr(MediaMtxAdminService, "_headers", staticmethod(lambda: {}))
    monkeypatch.setattr(mod.settings, "mediamtx_stream_prefix", "cam-")
    monkeypatch.setattr(mod.settings, "mediamtx_path_mode", "id", raising=False)

    # Unknown RTSP convention → no sub path is added (agent uses the main).
    asyncio.run(MediaMtxAdminService._provision_substream(
        1, "1.2.3.4", {"source_url": "rtsp://1.2.3.4/live/main"}))
    assert posts == []


# ── /streams/{id}/info offers webrtc_sub + a token covering both ───────


def _fake_camera(rtsp_url=None, substream_url=None):
    class _Cam:
        id = 1
        ip_address = "1.2.3.4"
        name = "Dock"
        status = "online"
    cam = _Cam()
    cam.rtsp_url = rtsp_url
    cam.substream_url = substream_url
    return cam


def _call_info(monkeypatch, *, enabled: bool, camera=None, **kw):
    mod = streams_mod

    monkeypatch.setattr(mod.settings, "agent_live_use_substream", enabled)
    monkeypatch.setattr(mod.settings, "mediamtx_stream_prefix", "cam-")
    monkeypatch.setattr(mod.settings, "mediamtx_path_mode", "id", raising=False)
    cam = camera or _fake_camera()
    monkeypatch.setattr(mod, "_check_camera_permission",
                        lambda db, cid, user: cam)
    captured = {}

    def _tok(**kw):
        captured["camera_path"] = kw.get("camera_path")
        return "TOK"

    monkeypatch.setattr(mod.MediaMtxJwtService, "create_stream_token", staticmethod(_tok))

    class _User:
        id = 5
        username = "op"
    result = asyncio.run(mod.get_stream_info(1, db=None, current_user=_User(), **kw))
    return result, captured


def test_info_offers_substream_and_widened_token_when_enabled(monkeypatch):
    result, captured = _call_info(monkeypatch, enabled=True)
    urls = result["urls"]
    assert urls["webrtc"].endswith("/cam-1/whep")           # main unchanged
    assert urls["webrtc_sub"].endswith("/cam-1-sub/whep")   # agent’s low-res
    assert urls["hls"].endswith("/cam-1/index.m3u8")
    assert urls["hls_sub"].endswith("/cam-1-sub/index.m3u8")  # HLS fallback of a sub tile
    # token scope is a regex covering BOTH the main path and its -sub sibling
    import re
    assert captured["camera_path"] == f"~^{re.escape('cam-1')}(-sub)?$"


def test_info_omits_substream_when_disabled(monkeypatch):
    result, captured = _call_info(monkeypatch, enabled=False)
    assert "webrtc_sub" not in result["urls"]
    assert "hls_sub" not in result["urls"]
    assert captured["camera_path"] == "cam-1"               # exact-match, main only


def test_include_sub_offers_substream_with_the_setting_off(monkeypatch):
    """The Live View tour asks for the substream explicitly; the agent
    setting stays off, and the token covers the main path and its -sub."""
    import re
    for cam in (_fake_camera(rtsp_url="rtsp://1.2.3.4/Streaming/Channels/101"),
                _fake_camera(rtsp_url="rtsp://1.2.3.4/cam/realmonitor?channel=1&subtype=0"),
                _fake_camera(rtsp_url="rtsp://1.2.3.4/live", substream_url="rtsp://1.2.3.4/live2")):
        result, captured = _call_info(monkeypatch, enabled=False, camera=cam, include_sub=True)
        assert result["urls"]["webrtc_sub"].endswith("/cam-1-sub/whep")
        assert captured["camera_path"] == f"~^{re.escape('cam-1')}(-sub)?$"


def test_include_sub_is_not_offered_for_a_camera_without_a_substream(monkeypatch):
    """No stored or derivable substream means provisioning never made the
    -sub path; MediaMTX would answer 400 "not configured", which the player
    takes for an expired token, so the tile would never fall back."""
    result, captured = _call_info(monkeypatch, enabled=False, include_sub=True,
                                  camera=_fake_camera(rtsp_url="rtsp://1.2.3.4/live/main"))
    assert "webrtc_sub" not in result["urls"]
    assert captured["camera_path"] == "cam-1"


def test_info_without_include_sub_is_unchanged(monkeypatch):
    """Every existing caller omits the parameter and must get today's shape."""
    result, captured = _call_info(monkeypatch, enabled=False)
    assert set(result["urls"]) == {"webrtc", "hls", "rtsps", "rtsp",
                                   "rtsp_disabled_reason", "playback"}
    assert captured["camera_path"] == "cam-1"


def test_substream_token_regex_cannot_escalate_to_sibling_camera():
    """Auth-scope guard for the widened MediaMTX token pattern
    (routers/streams.py ~L276): the `(-sub)?$` anchor must authorize a
    camera's own main + `-sub` path and NOTHING else. A greedy/unanchored
    variant would let "cam-1"'s token also match "cam-10" (a different
    camera). Derive the pattern the same way the source does so this test
    tracks the source, then strip MediaMTX's leading `~` regex marker."""
    import re

    stream_name = "cam-1"
    token_path = f"~^{re.escape(stream_name)}(-sub)?$"   # mirrors streams.py
    pattern = token_path.lstrip("~")                     # MediaMTX regex marker

    # Own paths: authorized.
    assert re.match(pattern, "cam-1")
    assert re.match(pattern, "cam-1-sub")

    # Sibling / lookalike paths: rejected (no auth-scope escalation).
    assert re.match(pattern, "cam-10") is None           # different camera
    assert re.match(pattern, "cam-1-subextra") is None   # trailing junk
    assert re.match(pattern, "cam-1x") is None            # suffix past anchor
