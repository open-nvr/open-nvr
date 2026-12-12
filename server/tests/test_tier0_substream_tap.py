# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""
Tier-0 substream tap: the internal camera-agent /cameras endpoint serves
the LOW-RES ``{name}-sub`` MediaMTX tap whenever the camera has a sub
source — a STORED substream_url only. A derivable-but-unstored vendor
convention still provisions the agent's on-demand sub path, but never
steers the always-on detector: a wrong guess there would kill detection
for that camera outright. This is the change that makes "configure the
camera's substream" actually reach the detect-pipeline (~5x decode
CPU). Cameras with no stored sub keep the main tap exactly as before.

Run with:

    cd server && pytest tests/test_tier0_substream_tap.py -v
"""
from __future__ import annotations

import datetime as _dt

if not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.timezone.utc  # noqa: UP017 — only runs where UTC is absent

import os
import secrets
import sys
import types as _types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

from cryptography.fernet import Fernet  # noqa: E402

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

_lm = _types.ModuleType("core.logging_config")


class _L:
    def __getattr__(self, _n):
        return lambda *a, **k: None


_lm.__getattr__ = lambda _n: _L()
_lm.setup_logging = lambda *a, **k: None
sys.modules["core.logging_config"] = _lm

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from core.config import settings  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import Camera, CameraMask, Role, User  # noqa: E402
from routers import internal_camera_agent as internal_router  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    """Three cameras behind the internal router with the MediaMTX tap ON:
    one with a stored substream_url, one whose main URL is a derivable
    Hikvision convention, one with neither. JWT minting is stubbed out
    (no keys in tests) — bare tap URLs are the documented fallback."""
    monkeypatch.setattr(settings, "inference_use_mediamtx_tap", True)
    monkeypatch.setattr(internal_router, "_mint_mediamtx_jwt", lambda: None)

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine, tables=[Camera.__table__, CameraMask.__table__, User.__table__,
                        Role.__table__]
    )
    session_factory = sessionmaker(bind=engine)
    session = session_factory()
    session.add(Role(id=1, name="admin"))
    session.add(User(id=1, username="op", email="op@x",
                     hashed_password="x", role_id=1))
    session.add(Camera(                      # stored substream_url wins
        id=1, name="Stored", ip_address="10.0.0.1", owner_id=1, is_active=True,
        rtsp_url="rtsp://u:p@10.0.0.1:554/avstream/channel=1/stream=0.sdp",
        substream_url="rtsp://u:p@10.0.0.1:554/avstream/channel=1/stream=1.sdp",
    ))
    session.add(Camera(                      # derivable vendor convention
        id=2, name="Hik", ip_address="10.0.0.2", owner_id=1, is_active=True,
        rtsp_url="rtsp://u:p@10.0.0.2:554/Streaming/Channels/101",
    ))
    session.add(Camera(                      # no sub source at all
        id=3, name="Plain", ip_address="10.0.0.3", owner_id=1, is_active=True,
        rtsp_url="rtsp://u:p@10.0.0.3:554/opaque/onvif/path",
    ))
    session.add(Camera(                      # stored sub, but the camera is pinned to MAIN
        id=4, name="PinnedMain", ip_address="10.0.0.4", owner_id=1, is_active=True,
        rtsp_url="rtsp://u:p@10.0.0.4:554/main", substream_url="rtsp://u:p@10.0.0.4:554/sub",
        detection_settings={"detect_stream": "main"},
    ))
    session.add(Camera(                      # stored sub, pinned to SUB
        id=5, name="PinnedSub", ip_address="10.0.0.5", owner_id=1, is_active=True,
        rtsp_url="rtsp://u:p@10.0.0.5:554/main", substream_url="rtsp://u:p@10.0.0.5:554/sub",
        detection_settings={"detect_stream": "sub"},
    ))
    session.commit()
    session.close()

    app = FastAPI()
    app.include_router(internal_router.router)

    def _override_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[internal_router._require_internal_key] = lambda: None
    with TestClient(app) as c:
        yield c


def _cams(client) -> dict[str, dict]:
    body = client.get("/internal/camera-agent/cameras").json()
    return {c["camera_id"]: c for c in body["cameras"]}


def test_stored_substream_serves_the_sub_tap(client):
    cam = _cams(client)["cam1"]
    assert cam["frame_url"].endswith("-sub")
    assert cam["source"] == "mediamtx-sub"


def test_the_sub_tap_comes_with_the_main_tap_for_evidence(client):
    """Detecting on the sub is the CPU saving; the evidence — the crop the
    operator is shown, the plate the OCR reads — should still come from the
    main stream. So beside a sub frame_url core offers the main tap as
    evidence_url, and only there: a camera already on the main tap has
    nothing better to offer."""
    cams = _cams(client)
    sub = cams["cam1"]
    assert sub["source"] == "mediamtx-sub"
    assert sub["evidence_url"], sub
    assert sub["evidence_url"].split("?")[0] == sub["frame_url"].split("?")[0][: -len("-sub")]
    assert cams["cam2"]["source"] == "mediamtx" and cams["cam2"]["evidence_url"] is None


def test_derivable_but_unstored_url_keeps_the_main_tap(client):
    """A Hikvision-SHAPED main URL is only a guess about the substream —
    the camera may have its sub stream disabled, and an always-on
    detector pointed at a dead URL is a camera with no detection. Only
    the operator's stored substream_url steers Tier-0."""
    cam = _cams(client)["cam2"]
    assert not cam["frame_url"].endswith("-sub")
    assert cam["source"] == "mediamtx"


def test_no_sub_source_keeps_the_main_tap(client):
    cam = _cams(client)["cam3"]
    assert not cam["frame_url"].endswith("-sub")
    assert cam["source"] == "mediamtx"


# ── Tap policy: auto | sub | main ──────────────────────────────────


def test_auto_prefers_main_when_hardware_decode_is_configured(client, monkeypatch):
    """A GPU/hwaccel box can afford full-res decode (and gets full-res
    evidence crops) — 'auto' picks the MAIN stream there."""
    monkeypatch.setattr(settings, "detect_hwaccel", "vaapi")
    cams = _cams(client)
    assert cams["cam1"]["source"] == "mediamtx"
    assert not cams["cam1"]["frame_url"].endswith("-sub")


def test_forced_main_ignores_the_substream(client, monkeypatch):
    monkeypatch.setattr(settings, "inference_tap_stream", "main")
    assert _cams(client)["cam1"]["source"] == "mediamtx"


def test_forced_sub_uses_it_even_with_hardware_decode(client, monkeypatch):
    monkeypatch.setattr(settings, "inference_tap_stream", "sub")
    monkeypatch.setattr(settings, "detect_hwaccel", "vaapi")
    cams = _cams(client)
    assert cams["cam1"]["source"] == "mediamtx-sub"
    # ...but cameras without a STORED sub still use main — forcing 'sub'
    # never turns a derivation guess into the detector's source either.
    assert cams["cam2"]["source"] == "mediamtx"
    assert cams["cam3"]["source"] == "mediamtx"


# ── Capability handshake: the reader's ACTUAL decode ability wins ───
#
# Handing out the main stream is a bet that the reader has a GPU. That bet
# used to be placed on a setting BOTH services read independently, so a
# deployment with DETECT_HWACCEL=vaapi but no /dev/dri passed through got the
# main stream AND software decode — several times the intended cost, silently.
# The reader now reports what it RESOLVED and we believe it over the setting.


def _cams_hw(client, hwaccel: str | None) -> dict[str, dict]:
    headers = {} if hwaccel is None else {"X-Detect-Hwaccel": hwaccel}
    body = client.get("/internal/camera-agent/cameras", headers=headers).json()
    return {c["camera_id"]: c for c in body["cameras"]}


def test_reported_cpu_keeps_the_substream_despite_the_setting(client, monkeypatch):
    """THE trap this closes: configured for vaapi, but the container cannot
    see the render node, so the pipeline reports cpu — it must not be handed
    full-resolution video it can only decode in software."""
    monkeypatch.setattr(settings, "detect_hwaccel", "vaapi")
    cams = _cams_hw(client, "cpu")
    assert cams["cam1"]["source"] == "mediamtx-sub"
    assert cams["cam1"]["frame_url"].endswith("-sub")


def test_reported_hwaccel_earns_the_main_stream(client, monkeypatch):
    """The converse: the reader really can hardware-decode, so full-res is
    affordable even though the server-side setting was never updated."""
    monkeypatch.setattr(settings, "detect_hwaccel", "cpu")
    cams = _cams_hw(client, "vaapi")
    assert cams["cam1"]["source"] == "mediamtx"
    assert not cams["cam1"]["frame_url"].endswith("-sub")


def test_absent_header_preserves_the_pre_handshake_behaviour(client, monkeypatch):
    """The endpoint is shared with the camera-agent, which does not report a
    capability — those callers must keep reading the setting."""
    monkeypatch.setattr(settings, "detect_hwaccel", "vaapi")
    assert _cams_hw(client, None)["cam1"]["source"] == "mediamtx"
    monkeypatch.setattr(settings, "detect_hwaccel", "cpu")
    assert _cams_hw(client, None)["cam1"]["source"] == "mediamtx-sub"


def test_qualcomm_keeps_every_caller_on_the_substream(client, monkeypatch):
    """DETECT_HWACCEL=qualcomm puts two streams on the board's decoder and
    the rest in software. Core reads the same setting, and this endpoint
    also serves the camera agent and the apps, which send no header: they
    were handed the MAIN stream of every camera to decode themselves."""
    monkeypatch.setattr(settings, "detect_hwaccel", "qualcomm")
    assert _cams_hw(client, None)["cam1"]["source"] == "mediamtx-sub"        # the agent, an app
    assert _cams_hw(client, "qualcomm")["cam1"]["source"] == "mediamtx-sub"  # a reader that says so itself
    assert _cams_hw(client, " Qualcomm ")["cam1"]["source"] == "mediamtx-sub"
    assert _cams_hw(client, "cpu")["cam1"]["source"] == "mediamtx-sub"       # what detect-pipeline reports
    # a camera with no stored sub stream still gets its main stream
    assert _cams_hw(client, None)["cam2"]["source"] == "mediamtx"
    # and a real GPU backend still earns the main stream
    assert _cams_hw(client, "vaapi")["cam1"]["source"] == "mediamtx"


def test_forced_tap_modes_still_override_the_report(client, monkeypatch):
    """An explicit operator choice outranks the negotiation entirely."""
    monkeypatch.setattr(settings, "inference_tap_stream", "sub")
    assert _cams_hw(client, "vaapi")["cam1"]["source"] == "mediamtx-sub"
    monkeypatch.setattr(settings, "inference_tap_stream", "main")
    assert _cams_hw(client, "cpu")["cam1"]["source"] == "mediamtx"


def test_reported_capability_is_case_and_space_tolerant(client, monkeypatch):
    monkeypatch.setattr(settings, "detect_hwaccel", "vaapi")
    assert _cams_hw(client, " CPU ")["cam1"]["source"] == "mediamtx-sub"


# ── Per-camera policy (detection settings → detect_stream) ─────────


def test_a_camera_pinned_to_main_gets_the_main_tap_whatever_the_service_policy(client, monkeypatch):
    monkeypatch.setattr(settings, "inference_tap_stream", "sub")
    cams = _cams(client)
    assert cams["cam1"]["source"] == "mediamtx-sub"
    assert cams["cam4"]["source"] == "mediamtx" and not cams["cam4"]["frame_url"].endswith("-sub")
    assert cams["cam4"]["detection"] == {"detect_stream": "main"}, "the policy also rides to the pipeline"


def test_a_camera_pinned_to_sub_keeps_it_even_with_hardware_decode(client, monkeypatch):
    monkeypatch.setattr(settings, "detect_hwaccel", "vaapi")      # 'auto' picks main here...
    cams = _cams(client)
    assert cams["cam1"]["source"] == "mediamtx"                     # ...for the auto camera
    assert cams["cam5"]["source"] == "mediamtx-sub"                 # ...not for the pinned one
    assert cams["cam5"]["detection"] == {"detect_stream": "sub"}


# ── Playback URL beside the main tap (detect-pipeline playback.py) ──


def test_sub_tap_cameras_get_a_playback_url_for_the_main_stream(client, monkeypatch):
    monkeypatch.setattr(internal_router, "_playback_token_once", lambda: "tok")
    monkeypatch.setattr(settings, "mediamtx_playback_url", "http://mediamtx:9996")
    cams = _cams(client)
    assert cams["cam1"]["playback_url"].startswith("http://mediamtx:9996/get?path=")
    assert "jwt=tok" in cams["cam1"]["playback_url"]
    assert cams["cam1"]["playback_url"].split("path=")[1].split("&")[0] == cams["cam1"]["evidence_url"].split("/")[-1].split("?")[0]
    assert cams["cam3"]["playback_url"] is None, "no sub tap, detection already sees the main stream"


def test_an_app_is_never_handed_the_listing_playback_token(client, monkeypatch):
    """The listing's playback token covers every camera's recordings. The
    platform's own pipeline holds it; an app holding it would have every
    camera's footage, whatever its roster says."""
    monkeypatch.setattr(internal_router, "_playback_token_once", lambda: "ADMIN")
    monkeypatch.setattr(internal_router, "_mint_mediamtx_jwt", lambda **_k: "scoped")
    monkeypatch.setattr(settings, "mediamtx_playback_url", "http://mediamtx:9996")
    monkeypatch.setattr(internal_router, "_app_roster", lambda _db, _p: {1, 3})
    cams = _cams(client)
    assert set(cams) == {"cam1", "cam3"}
    assert cams["cam1"]["source"] == "mediamtx-sub", "the branch that used to add the token"
    assert cams["cam1"]["playback_url"] is None
    assert "ADMIN" not in str(cams), "the admin token reached an app in some other field"
    # The platform's pipeline still gets it.
    monkeypatch.setattr(internal_router, "_app_roster", lambda _db, _p: None)
    monkeypatch.setattr(internal_router, "_mint_mediamtx_jwt", lambda: None)
    assert "jwt=ADMIN" in _cams(client)["cam1"]["playback_url"]


def test_no_playback_token_means_no_playback_url(client, monkeypatch):
    monkeypatch.setattr(internal_router, "_playback_token_once", lambda: None)
    assert _cams(client)["cam1"]["playback_url"] is None


def test_the_listing_playback_token_is_playback_only(monkeypatch):
    """Whoever holds the listing's credential gets recorded footage from
    this token and nothing more: no live read, no publish, no control API.
    Checked on the token itself, whatever key asked for the listing."""
    from services.mediamtx_jwt_service import MediaMtxJwtService

    minted: list[dict] = []

    def _stream(**kw):
        minted.append(kw)
        return "playback-only"

    def _admin(**_kw):
        raise AssertionError("the listing must not mint an admin token")

    monkeypatch.setattr(MediaMtxJwtService, "create_stream_token", staticmethod(_stream))
    monkeypatch.setattr(MediaMtxJwtService, "create_admin_token", staticmethod(_admin))
    monkeypatch.setattr(internal_router, "_listing_token_cache",
                        internal_router.ShortLivedTokenCache(reuse_s=60.0))

    assert internal_router._playback_token_once() == "playback-only"
    assert len(minted) == 1
    assert minted[0]["actions"] == ["playback"]


def test_the_listing_playback_token_claims(monkeypatch, tmp_path):
    """The same, on a really signed token: its MediaMTX permissions hold
    the playback action only."""
    from jose import jwt as jose_jwt

    from services.mediamtx_jwt_service import MediaMtxJwtService

    try:
        MediaMtxJwtService._load_keys()
    except Exception as exc:  # no key material in this environment
        pytest.skip(f"MediaMTX signing keys unavailable: {exc}")
    monkeypatch.setattr(internal_router, "_listing_token_cache",
                        internal_router.ShortLivedTokenCache(reuse_s=60.0))
    token = internal_router._playback_token_once()
    assert token
    claims = jose_jwt.get_unverified_claims(token)
    actions = {p["action"] for p in claims["mediamtx_permissions"]}
    assert actions == {"playback"}


def test_no_router_hands_out_an_admin_mediamtx_token():
    """An admin MediaMTX token (every path, every action, the control API)
    is minted only by the services that call MediaMTX themselves. A router
    that mints one would be handing it to its caller."""
    routers = Path(__file__).resolve().parents[1] / "routers"
    offenders = [p.name for p in routers.glob("*.py")
                 if "create_admin_token" in p.read_text(encoding="utf-8")]
    assert offenders == []
