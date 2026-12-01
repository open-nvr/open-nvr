# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A camera's substream is found and verified when the camera is added.

The rule (services.substream_discovery): the device's own ONVIF sub first,
then the vendor-convention guess; each is probed and only one that answers
is stored — except a device-reported one that could not be checked at all,
which the pipeline can survive (it falls back to the main stream). A guess
the camera refuses is never stored.
"""
import os
import secrets
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HERE))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_sub_test.db")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

from services.camera_source_resolver import path_suffix_substream_url  # noqa: E402
from services.substream_discovery import (  # noqa: E402
    DiscoveredSubstream,
    discover_substream,
    parse_ffprobe_outcome,
)

HIK_MAIN = "rtsp://admin:pw@192.168.1.64:554/Streaming/Channels/101"
HIK_SUB = "rtsp://admin:pw@192.168.1.64:554/Streaming/Channels/102"
DAHUA_MAIN = "rtsp://admin:pw@192.168.1.2:554/cam/realmonitor?channel=1&subtype=0"
DAHUA_SUB = "rtsp://admin:pw@192.168.1.2:554/cam/realmonitor?channel=1&subtype=1"


def _prober(answers: dict):
    """A probe that answers per URL and records what it was asked."""
    asked = []

    async def probe(url, timeout):
        asked.append(url)
        return answers.get(url, ("refused", None))
    probe.asked = asked
    return probe


async def _no_onvif(ip, u, p):
    return None


@pytest.mark.asyncio
async def test_the_vendor_guess_is_stored_only_when_the_camera_answers():
    probe = _prober({HIK_SUB: ("ok", (640, 360))})
    found = await discover_substream(HIK_MAIN, "192.168.1.64", "admin", "pw",
                                     prober=probe, onvif=_no_onvif)
    assert found == DiscoveredSubstream(HIK_SUB, "vendor", True, 640, 360)
    assert found.resolution == "640x360"
    assert probe.asked == [HIK_SUB]
    # the same camera with its sub stream disabled: 404 → nothing stored
    probe = _prober({HIK_SUB: ("refused", None)})
    assert await discover_substream(HIK_MAIN, "192.168.1.64", "admin", "pw",
                                    prober=probe, onvif=_no_onvif) is None
    # unreachable right now: a GUESS is never stored unverified
    probe = _prober({HIK_SUB: ("inconclusive", None)})
    assert await discover_substream(HIK_MAIN, "192.168.1.64", "admin", "pw",
                                    prober=probe, onvif=_no_onvif) is None


@pytest.mark.asyncio
async def test_the_device_reported_sub_comes_first_and_survives_an_unverifiable_probe():
    onvif_sub = "rtsp://admin:pw@192.168.1.64:554/Streaming/Channels/103"

    async def onvif(ip, u, p):
        assert (ip, u, p) == ("192.168.1.64", "admin", "pw")
        return onvif_sub
    probe = _prober({onvif_sub: ("ok", (704, 576)), HIK_SUB: ("ok", (640, 360))})
    found = await discover_substream(HIK_MAIN, "192.168.1.64", "admin", "pw",
                                     prober=probe, onvif=onvif)
    assert found.url == onvif_sub and found.source == "onvif" and found.verified
    assert probe.asked == [onvif_sub], "the vendor guess is not even tried"
    # could not be checked: still stored, marked unverified
    probe = _prober({onvif_sub: ("inconclusive", None)})
    found = await discover_substream(HIK_MAIN, "192.168.1.64", "admin", "pw",
                                     prober=probe, onvif=onvif)
    assert found == DiscoveredSubstream(onvif_sub, "onvif", False)
    assert found.resolution == "unverified"
    # refused by the camera: fall through to the vendor guess
    probe = _prober({onvif_sub: ("refused", None), HIK_SUB: ("ok", (640, 360))})
    found = await discover_substream(HIK_MAIN, "192.168.1.64", "admin", "pw",
                                     prober=probe, onvif=onvif)
    assert found.url == HIK_SUB and found.source == "vendor"


@pytest.mark.asyncio
async def test_no_credentials_means_no_onvif_but_the_vendor_rule_still_runs():
    calls = []

    async def onvif(ip, u, p):
        calls.append(ip)
        return "rtsp://x/should-not-be-used"
    probe = _prober({DAHUA_SUB: ("ok", (704, 480))})
    found = await discover_substream(DAHUA_MAIN, "192.168.1.2", None, None,
                                     prober=probe, onvif=onvif)
    assert calls == [] and found.url == DAHUA_SUB and found.source == "vendor"


@pytest.mark.asyncio
async def test_the_relay_path_sibling_is_the_last_guess_and_stored_only_when_it_answers():
    """A camera behind a MediaMTX relay (the Ventuno Q's office camera,
    2026-11-13: ``poe-cam1`` with ``poe-cam1-sub`` served beside it) has no
    ONVIF and matches no vendor rule, so core stored no substream and the
    pipeline decoded 1080p. The ``-sub`` sibling is now tried, after the
    vendor rule, and kept only when it answers."""
    relay = "rtsp://172.28.90.10:8554/poe-cam1"
    probe = _prober({relay + "-sub": ("ok", (704, 576))})
    found = await discover_substream(relay, "172.28.90.10", None, None, prober=probe)
    assert found == DiscoveredSubstream(relay + "-sub", "path-sub", True, 704, 576)
    assert probe.asked == [relay + "-sub"]
    # a query string rides along; a path that is already a sub is not doubled
    assert path_suffix_substream_url("rtsp://h:8554/cam?jwt=x") == "rtsp://h:8554/cam-sub?jwt=x"
    assert path_suffix_substream_url("rtsp://h:8554/cam-sub") is None
    assert path_suffix_substream_url("rtsp://h:8554/") is None
    assert path_suffix_substream_url("http://h/cam") is None
    # the vendor rule still comes first, and the sibling is never stored unverified
    probe = _prober({HIK_SUB: ("refused", None), HIK_MAIN + "-sub": ("inconclusive", None)})
    assert await discover_substream(HIK_MAIN, "192.168.1.64", "admin", "pw",
                                    prober=probe, onvif=_no_onvif) is None
    assert probe.asked == [HIK_SUB, HIK_MAIN + "-sub"]


@pytest.mark.asyncio
async def test_unknown_vendor_and_a_sub_equal_to_main_find_nothing():
    # No vendor rule matches: only the MediaMTX-style sibling is tried, and a
    # refusal stores nothing.
    probe = _prober({})
    assert await discover_substream("rtsp://u:p@10.0.0.9:554/live", "10.0.0.9", "u", "p",
                                    prober=probe, onvif=_no_onvif) is None
    assert probe.asked == ["rtsp://u:p@10.0.0.9:554/live-sub"]

    async def same(ip, u, p):
        return HIK_MAIN
    assert await discover_substream(HIK_MAIN, "192.168.1.64", "u", "p",
                                    prober=_prober({HIK_MAIN: ("ok", (1920, 1080))}),
                                    onvif=same) is None
    assert await discover_substream(None, "10.0.0.9", "u", "p", prober=probe) is None


@pytest.mark.asyncio
async def test_a_probe_or_onvif_that_raises_is_a_miss_not_a_crash():
    async def boom_onvif(ip, u, p):
        raise RuntimeError("onvif down")

    async def boom_probe(url, timeout):
        raise OSError("no ffprobe")
    assert await discover_substream(HIK_MAIN, "192.168.1.64", "u", "p",
                                    prober=boom_probe, onvif=boom_onvif) is None


def test_ffprobe_outcomes_are_classified():
    assert parse_ffprobe_outcome(0, "640,360\n", "") == ("ok", (640, 360))
    assert parse_ffprobe_outcome(0, "", "") == ("refused", None)          # no video
    assert parse_ffprobe_outcome(1, "", "method DESCRIBE failed: 404 Not Found") == ("refused", None)
    assert parse_ffprobe_outcome(1, "", "401 Unauthorized") == ("refused", None)
    assert parse_ffprobe_outcome(1, "", "Connection refused") == ("refused", None)
    assert parse_ffprobe_outcome(1, "", "Connection timed out") == ("inconclusive", None)
    assert parse_ffprobe_outcome(None, "", "") == ("inconclusive", None)


@pytest.mark.asyncio
async def test_camera_create_stores_the_discovered_sub_and_leaves_the_rest_alone(monkeypatch):
    """The route helper: a found sub lands in substream_url; nothing found,
    or discovery blowing up, leaves the model untouched."""
    import routers.cameras as cams
    import services.substream_discovery as sd
    from schemas import CameraCreate

    create = CameraCreate(name="Gate", ip_address="192.168.1.64", rtsp_url=HIK_MAIN,
                          username="admin", password="pw")
    assert create.substream_url is None

    async def found(main, ip, u, p, **kw):
        assert (main, ip, u, p) == (HIK_MAIN, "192.168.1.64", "admin", "pw")
        return DiscoveredSubstream(HIK_SUB, "vendor", True, 640, 360)
    monkeypatch.setattr(sd, "discover_substream", found)
    out = await cams._discover_substream_for_create(create)
    assert out.substream_url == HIK_SUB and out.rtsp_url == HIK_MAIN

    async def nothing(*a, **kw):
        return None
    monkeypatch.setattr(sd, "discover_substream", nothing)
    assert (await cams._discover_substream_for_create(create)).substream_url is None

    async def boom(*a, **kw):
        raise RuntimeError("network")
    monkeypatch.setattr(sd, "discover_substream", boom)
    assert (await cams._discover_substream_for_create(create)).substream_url is None


# ── the update path and the startup sweep ───────────────────────────

class _Cam:
    def __init__(self, id, rtsp_url, substream_url=None, ip="192.168.1.64",
                 username="admin", password="pw"):
        self.id, self.rtsp_url, self.substream_url = id, rtsp_url, substream_url
        self.ip_address, self.username, self.password = ip, username, password


@pytest.mark.asyncio
async def test_update_discovery_is_guarded_on_the_url_host(monkeypatch):
    import routers.cameras as cams
    import services.substream_discovery as sd
    calls = []

    async def found(main, ip, u, p, **kw):
        calls.append(main)
        return DiscoveredSubstream(HIK_SUB, "vendor", True, 640, 360)
    monkeypatch.setattr(sd, "discover_substream", found)
    monkeypatch.setattr(cams, "_host_is_internal", lambda h: h == "192.168.1.64")
    assert await cams._discover_substream_for_update(_Cam(1, HIK_MAIN)) == HIK_SUB
    # an external host is never dialled, whatever the URL says
    external = _Cam(2, "rtsp://u:p@8.8.8.8:554/Streaming/Channels/101", ip="8.8.8.8")
    assert await cams._discover_substream_for_update(external) is None
    assert calls == [HIK_MAIN]


@pytest.mark.asyncio
async def test_startup_sweep_tries_only_cameras_without_a_sub_and_stores_hits():
    from services.substream_sweep import sweep_cameras
    cams = [
        _Cam(1, HIK_MAIN),                                  # found
        _Cam(2, DAHUA_MAIN, ip="192.168.1.2"),              # nothing found
        _Cam(3, HIK_MAIN, substream_url=HIK_SUB),           # already has one
        _Cam(4, None),                                      # no main URL
        _Cam(5, "rtsp://u:p@8.8.8.8/Streaming/Channels/101", ip="8.8.8.8"),  # outside
    ]
    tried, stored = [], []

    async def discover(main, ip, u, p):
        tried.append(ip)
        if main == HIK_MAIN:
            return DiscoveredSubstream(HIK_SUB, "vendor", True, 640, 360)
        return None

    async def store(cam, found):
        stored.append((cam.id, found.url))
    counts = await sweep_cameras(cams, discover=discover, store=store,
                                 host_ok=lambda h: h in ("192.168.1.64", "192.168.1.2"))
    assert sorted(tried) == ["192.168.1.2", "192.168.1.64"]
    assert stored == [(1, HIK_SUB)]
    assert counts == {"tried": 2, "found": 1, "skipped": 3}


@pytest.mark.asyncio
async def test_startup_sweep_survives_a_failing_discovery_and_store():
    from services.substream_sweep import sweep_cameras

    async def discover(main, ip, u, p):
        if ip == "192.168.1.2":
            raise RuntimeError("camera hung up")
        return DiscoveredSubstream(HIK_SUB, "vendor", True, 640, 360)

    async def store(cam, found):
        raise RuntimeError("db down")
    counts = await sweep_cameras([_Cam(1, HIK_MAIN), _Cam(2, DAHUA_MAIN, ip="192.168.1.2")],
                                 discover=discover, store=store, host_ok=lambda h: True)
    assert counts == {"tried": 2, "found": 0, "skipped": 0}


def _sweep_db():
    """An in-memory database, and a session factory that remembers every
    session it made (to check none is in a transaction during a probe)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from core.database import Base

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    made = []

    def factory():
        s = make()
        made.append(s)
        return s
    return factory, made


@pytest.mark.asyncio
async def test_startup_sweep_holds_no_transaction_while_probing(monkeypatch):
    """#1081: probes can take minutes and core's connections end a
    transaction left idle for 60 s, so no session may be in one while a
    camera is probed; hits are stored and provisioned after the probe."""
    from core.config import settings
    from models import Camera
    from services.mediamtx_startup_service import MediaMtxStartupService
    from services.substream_sweep import run_startup_sweep

    factory, made = _sweep_db()
    with factory() as db:
        db.add_all([
            Camera(name="Gate", ip_address="192.168.1.64", port=554, rtsp_url=HIK_MAIN,
                   owner_id=1, is_active=True, username="admin", password="pw"),
            Camera(name="Yard", ip_address="192.168.1.2", port=554, rtsp_url=DAHUA_MAIN,
                   owner_id=1, is_active=True),
        ])
        db.commit()
    monkeypatch.setattr(settings, "mediamtx_admin_api", "http://mediamtx.test/v3")
    monkeypatch.setattr(settings, "mediamtx_auto_provision", True)
    monkeypatch.setattr(MediaMtxStartupService, "build_provision_config",
                        staticmethod(lambda cam, cfg, db: {"source": cam.rtsp_url}))
    probed, provisioned = [], []

    async def discover(main, ip, user, pw):
        assert not any(s.in_transaction() for s in made), "a session is open during the probe"
        probed.append((ip, user, pw))
        return DiscoveredSubstream(HIK_SUB, "vendor", True, 640, 360) if main == HIK_MAIN else None

    async def provision(cam_id, ip, config, *, transport_security=None):
        assert not any(s.in_transaction() for s in made), "a session is open while MediaMTX is asked"
        provisioned.append((cam_id, ip, config))

    counts = await run_startup_sweep(session_factory=factory, discover=discover, provision=provision)
    assert counts == {"tried": 2, "found": 1, "skipped": 0}
    assert sorted(probed) == [("192.168.1.2", None, None), ("192.168.1.64", "admin", "pw")]
    with factory() as db:
        subs = {c.name: c.substream_url for c in db.query(Camera)}
    assert subs == {"Gate": HIK_SUB, "Yard": None}
    assert provisioned == [(1, "192.168.1.64", {"source": HIK_MAIN})]


@pytest.mark.asyncio
async def test_startup_sweep_leaves_a_camera_changed_while_it_was_probed(monkeypatch):
    """A camera deleted, or given a substream by hand, during its probe
    keeps what it has now."""
    from core.config import settings
    from models import Camera
    from services.substream_sweep import run_startup_sweep

    factory, _ = _sweep_db()
    with factory() as db:
        db.add(Camera(name="Gate", ip_address="192.168.1.64", port=554, rtsp_url=HIK_MAIN,
                      owner_id=1, is_active=True))
        db.commit()
    monkeypatch.setattr(settings, "mediamtx_auto_provision", False)

    async def discover(main, ip, user, pw):
        with factory() as db:  # an operator types a substream meanwhile
            db.query(Camera).one().substream_url = "rtsp://typed/by/hand"
            db.commit()
        return DiscoveredSubstream(HIK_SUB, "vendor", True, 640, 360)

    await run_startup_sweep(session_factory=factory, discover=discover,
                            provision=lambda *a, **k: None)
    with factory() as db:
        assert db.query(Camera).one().substream_url == "rtsp://typed/by/hand"
