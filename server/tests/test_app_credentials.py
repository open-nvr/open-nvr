# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Per-app credentials (services/app_keys.py).

Every SDK app used to boot with the deployment's INTERNAL_API_KEY and
could therefore read every camera, every app's config and live state.
Now ``POST /apps/register`` mints the app its own ``oak_…`` key, returned
once; with it the app reads only its own registry rows and only the
cameras the operator assigned to it, and a superuser can rotate or
revoke it without touching the site key.

Run with:
    cd server && pytest tests/test_app_credentials.py -v
"""
from __future__ import annotations

import datetime as _dt

if not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.timezone.utc  # noqa: UP017

import os
import secrets
import sys
import types as _types
from types import SimpleNamespace
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

from cryptography.fernet import Fernet  # noqa: E402

SITE_KEY = secrets.token_urlsafe(48)
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ["INTERNAL_API_KEY"] = SITE_KEY
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

_lm = _types.ModuleType("core.logging_config")


class _L:
    def __getattr__(self, _n):
        return lambda *a, **k: None


_lm.__getattr__ = lambda _n: _L()
_lm.setup_logging = lambda *a, **k: None
sys.modules.setdefault("core.logging_config", _lm)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import core.auth as auth_mod  # noqa: E402
from core.config import settings  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import AppAlert as AppAlertRow  # noqa: E402
from models import Camera, InstalledApp, Role, TimelineEvent, User  # noqa: E402
from routers import apps as apps_router  # noqa: E402
from routers import internal_camera_agent as internal_router  # noqa: E402
from services import app_keys  # noqa: E402


def _manifest(app_id="loitering-detection", provides=("loitering",)):
    return {"id": app_id, "name": app_id.title(), "version": "1.0.0",
            "category": "perimeter", "summary": "", "requires_tasks": [],
            "subscribes": "opennvr.inference.>", "params": [], "emits": [],
            "provides": list(provides)}


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(settings, "internal_api_key", SITE_KEY, raising=False)
    monkeypatch.setattr(settings, "inference_use_mediamtx_tap", False, raising=False)
    monkeypatch.setattr(auth_mod, "auth_logger", _L(), raising=False)

    engine = create_engine("sqlite:///:memory:",
                           connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    s = SessionLocal()
    role = Role(name="admin")
    s.add(role)
    s.flush()
    # App pages and actions need apps.view / apps.actions (RBAC P3); the
    # guard below shares this role.
    from models import Permission, RolePermission
    for name in ("apps.view", "apps.actions"):
        perm = Permission(name=name, description=name)
        s.add(perm)
        s.flush()
        s.add(RolePermission(role_id=role.id, permission_id=perm.id))
    admin = User(username="admin", email="a@x", hashed_password="x",
                 role_id=role.id, is_superuser=True, is_active=True)
    s.add(admin)
    s.flush()
    gate = Camera(name="Gate", ip_address="10.0.0.1", owner_id=admin.id, is_active=True,
                  rtsp_url="rtsp://10.0.0.1/s")
    yard = Camera(name="Yard", ip_address="10.0.0.2", owner_id=admin.id, is_active=True,
                  rtsp_url="rtsp://10.0.0.2/s")
    lobby = Camera(name="Lobby", ip_address="10.0.0.3", owner_id=admin.id, is_active=True,
                   rtsp_url="rtsp://10.0.0.3/s")
    s.add_all([gate, yard, lobby])
    s.flush()
    # Each app is pointed at its camera the way the catalog does it: a
    # pick (an ``app:<id>`` claim), made from the app's own configuration.
    # The lobby is picked by nobody.
    from services.skill_assignments import app_consumer, app_pick_skill, declare

    for app_id, cam in (("loitering-detection", gate),
                        ("license-plate-recognition", yard)):
        declare(s, skill=app_pick_skill(app_id), camera_id=cam.id,
                consumer=app_consumer(app_id))
    from datetime import datetime, timezone
    for cam in (gate, yard):
        s.add(TimelineEvent(camera_id=cam.id, source="tier0", event_type="track",
                            label="person", started_at=datetime.now(timezone.utc)))
    s.commit()
    ids = {"gate": gate.id, "yard": yard.id, "lobby": lobby.id}
    s.close()

    app = FastAPI()
    app.include_router(apps_router.router)
    app.include_router(internal_router.router)

    def _db():
        sess = SessionLocal()
        try:
            yield sess
        finally:
            sess.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[auth_mod.get_current_superuser] = lambda: admin
    # Permission-gated routes (RBAC P3) read the active user.
    app.dependency_overrides[auth_mod.get_current_active_user] = lambda: admin
    with TestClient(app) as tc:
        yield tc, ids, SessionLocal


def _site():
    return {"X-Internal-Api-Key": SITE_KEY}


def _app(key):
    return {"X-Internal-Api-Key": key}


def _register(tc, headers, **kw):
    body = {"url": "http://loitering:9200", "manifest": _manifest(), **kw}
    return tc.post("/apps/register", json=body, headers=headers)


# ── issuing ─────────────────────────────────────────────────────────────


def test_first_registration_mints_a_key_once(env):
    tc, _, SessionLocal = env
    r = _register(tc, _site(), sdk_version="0.2.0")
    assert r.status_code == 200, r.text
    body = r.json()
    key = body["api_key"]
    assert key.startswith("oak_loitering-detection_") and body["has_api_key"] is True
    assert body["registry"]["api_version"] and body["registry"]["min_sdk_version"]
    # Stored hashed, never in the clear.
    s = SessionLocal()
    row = s.get(InstalledApp, "loitering-detection")
    assert row.api_key_hash == app_keys.hash_key(key) and key not in str(row.__dict__)
    s.close()
    # Re-registering with the SITE key and no wants_key: the key stands,
    # and is NOT returned again.
    r = _register(tc, _site())
    assert r.status_code == 200 and "api_key" not in r.json()
    # Re-registering with its OWN key: accepted, nothing minted.
    r = _register(tc, _app(key))
    assert r.status_code == 200 and "api_key" not in r.json()
    assert r.json()["has_api_key"] is True
    s = SessionLocal()
    assert s.get(InstalledApp, "loitering-detection").api_key_hash == app_keys.hash_key(key)
    s.close()


def test_wants_key_reissues_and_invalidates_the_old_one(env):
    tc, *_ = env
    old = _register(tc, _site()).json()["api_key"]
    new = _register(tc, _site(), wants_key=True).json()["api_key"]
    assert new != old
    assert tc.get("/apps/loitering-detection/config", headers=_app(new)).status_code == 200
    assert tc.get("/apps/loitering-detection/config", headers=_app(old)).status_code == 401


def test_an_app_key_cannot_register_or_read_another_app(env):
    tc, *_ = env
    key = _register(tc, _site()).json()["api_key"]
    other = {"url": "http://lpr:9200", "manifest": _manifest("license-plate-recognition")}
    assert tc.post("/apps/register", json=other, headers=_site()).status_code == 200
    r = tc.post("/apps/register", json=other, headers=_app(key))
    assert r.status_code == 403
    assert tc.get("/apps/license-plate-recognition/config", headers=_app(key)).status_code == 403
    assert tc.get("/apps/license-plate-recognition/status", headers=_app(key)).status_code == 403
    # Its own: fine (status probes the app URL; unreachable degrades, not 4xx).
    assert tc.get("/apps/loitering-detection/config", headers=_app(key)).status_code == 200
    assert tc.get("/apps/loitering-detection/status", headers=_app(key)).status_code == 200


def test_garbage_and_revoked_keys_are_401(env):
    tc, *_ = env
    key = _register(tc, _site()).json()["api_key"]
    assert tc.get("/apps/loitering-detection/config",
                  headers=_app("oak_loitering-detection_" + "0" * 32)).status_code == 401
    assert tc.get("/apps/loitering-detection/config",
                  headers=_app("oak_nonsense")).status_code == 401
    assert tc.delete("/apps/loitering-detection/key").json()["has_api_key"] is False
    assert tc.get("/apps/loitering-detection/config", headers=_app(key)).status_code == 401
    # The site key still works for the platform.
    assert tc.get("/apps/loitering-detection/config", headers=_site()).status_code == 200


def test_rotate_returns_a_fresh_key(env):
    tc, *_ = env
    old = _register(tc, _site()).json()["api_key"]
    new = tc.post("/apps/loitering-detection/key/rotate").json()["api_key"]
    assert new != old
    assert tc.get("/apps/loitering-detection/config", headers=_app(old)).status_code == 401
    assert tc.get("/apps/loitering-detection/config", headers=_app(new)).status_code == 200


# ── the internal door, scoped to the app's roster ──────────────────────


def test_internal_cameras_and_events_follow_the_apps_picks(env):
    tc, ids, _ = env
    key = _register(tc, _site()).json()["api_key"]
    # Gate is picked for this app; yard is picked for ANPR, lobby by nobody.
    cams = tc.get("/internal/camera-agent/cameras", headers=_app(key)).json()["cameras"]
    assert [int(c["open_nvr_camera_id"]) for c in cams] == [ids["gate"]]
    # The site key sees the fleet.
    cams = tc.get("/internal/camera-agent/cameras", headers=_site()).json()["cameras"]
    assert sorted(int(c["open_nvr_camera_id"]) for c in cams) == sorted(ids.values())
    # Events likewise.
    ev = tc.get("/internal/camera-agent/events", headers=_app(key)).json()["events"]
    assert {e["camera_id"] for e in ev} == {ids["gate"]}
    ev = tc.get("/internal/camera-agent/events", headers=_site()).json()["events"]
    assert {e["camera_id"] for e in ev} == {ids["gate"], ids["yard"]}


def test_an_app_reads_the_frame_a_plate_was_read_from_on_its_own_cameras(env, monkeypatch, tmp_path):
    """The visit's best photo is of the track, which can cover two cars;
    the plate frame is of the car the plate belongs to. An app showing a
    picture beside a plate needs the second, scoped like the first."""
    from datetime import datetime, timezone

    from models import TimelineEvent

    tc, ids, SessionLocal = env
    monkeypatch.setattr(settings, "recordings_base_path", str(tmp_path), raising=False)
    store = tmp_path / ".evidence" / "ab"
    store.mkdir(parents=True)
    (store / "frame.jpg").write_bytes(b"\xff\xd8frame")
    (store / "plate.jpg").write_bytes(b"\xff\xd8plate")
    s = SessionLocal()
    rows = {}
    for name, cam, paths in (("mine", ids["gate"], ("ab/frame.jpg", "ab/plate.jpg")),
                             ("theirs", ids["yard"], ("ab/frame.jpg", "ab/plate.jpg")),
                             ("bare", ids["gate"], (None, None)),
                             ("gone", ids["gate"], ("ab/missing.jpg", None))):
        e = TimelineEvent(camera_id=cam, source="tier0", event_type="track", label="car", plate_text="K884RS",
                          started_at=datetime.now(timezone.utc), plate_frame_path=paths[0],
                          plate_evidence_path=paths[1])
        s.add(e)
        s.flush()
        rows[name] = e.id
    s.commit()
    s.close()
    key = _register(tc, _site()).json()["api_key"]
    base = "/internal/camera-agent/events"

    r = tc.get(f"{base}/{rows['mine']}/plate-frame", headers=_app(key))
    assert r.status_code == 200 and r.content == b"\xff\xd8frame" and r.headers["content-type"] == "image/jpeg"
    assert tc.get(f"{base}/{rows['mine']}/plate-evidence", headers=_app(key)).content == b"\xff\xd8plate"
    # Another app's camera: 404, the same answer as "no such visit".
    for kind in ("plate-frame", "plate-evidence"):
        assert tc.get(f"{base}/{rows['theirs']}/{kind}", headers=_app(key)).status_code == 404
        assert tc.get(f"{base}/999999/{kind}", headers=_app(key)).status_code == 404
        assert tc.get(f"{base}/{rows['bare']}/{kind}", headers=_app(key)).status_code == 404
    assert tc.get(f"{base}/{rows['gone']}/plate-frame", headers=_app(key)).status_code == 404   # file aged out
    assert tc.get(f"{base}/{rows['theirs']}/plate-frame", headers=_site()).status_code == 200   # the site key sees the fleet
    assert tc.get(f"{base}/{rows['mine']}/plate-frame").status_code in (401, 403)               # no key at all

    # The listing says which visits have them, so an app need not probe.
    listed = {e["id"]: e for e in tc.get(base, headers=_app(key)).json()["events"]}
    assert (listed[rows["mine"]]["has_plate_frame"], listed[rows["mine"]]["has_plate_evidence"]) == (True, True)
    assert (listed[rows["bare"]]["has_plate_frame"], listed[rows["bare"]]["has_plate_evidence"]) == (False, False)
    assert rows["theirs"] not in listed


def test_an_app_with_nothing_picked_sees_nothing(env):
    """Nothing picked for this app → it gets NONE of the cameras.

    A freshly installed app has picked nothing, so it reads nothing and
    computes nothing until an operator picks cameras in its own
    configuration (docs/CAMERA_ASSIGNMENTS.md)."""
    tc, ids, _ = env
    body = {"url": "http://occ:9200", "manifest": _manifest("occupancy-counting", ("occupancy",))}
    key = tc.post("/apps/register", json=body, headers=_site()).json()["api_key"]
    cams = tc.get("/internal/camera-agent/cameras", headers=_app(key)).json()["cameras"]
    assert cams == []
    # And the same for events: no roster, no stream of other people's
    # cameras leaking through the event route.
    ev = tc.get("/internal/camera-agent/events", headers=_app(key)).json()["events"]
    assert ev == []
    # The site key is unaffected — platform components still see the
    # fleet, or the detect-pipeline would stop feeding every camera.
    cams = tc.get("/internal/camera-agent/cameras", headers=_site()).json()["cameras"]
    assert sorted(int(c["open_nvr_camera_id"]) for c in cams) == sorted(ids.values())


def test_a_disabled_app_reads_nothing_and_is_told_why(env):
    """The catalog's switch used to change nothing an app could feel: it
    kept its cameras, kept pulling their streams and kept driving its
    adapters, so the only real off switch was ``docker stop``. Disabled
    now means no roster — enforced here, whether or not the app is
    polite enough to notice the flag on its config poll."""
    tc, ids, _ = env
    key = _register(tc, _site()).json()["api_key"]
    cams = tc.get("/internal/camera-agent/cameras", headers=_app(key)).json()["cameras"]
    assert [int(c["open_nvr_camera_id"]) for c in cams] == [ids["gate"]]

    assert tc.post("/apps/loitering-detection/disable").status_code == 200

    assert tc.get("/internal/camera-agent/cameras", headers=_app(key)).json()["cameras"] == []
    assert tc.get("/internal/camera-agent/events", headers=_app(key)).json()["events"] == []
    # Its own camera, a moment ago — 404 like any camera outside a roster.
    assert tc.get(f"/internal/app/cameras/{ids['gate']}/snapshot",
                  headers=_app(key)).status_code == 404
    assert tc.get(f"/internal/app/cameras/{ids['gate']}/stream",
                  headers=_app(key)).status_code == 404
    # The site key is untouched: the detect-pipeline must keep feeding
    # every camera whatever the catalog says about apps.
    assert tc.get("/internal/camera-agent/cameras", headers=_site()).json()["cameras"]

    assert tc.post("/apps/loitering-detection/enable").status_code == 200
    cams = tc.get("/internal/camera-agent/cameras", headers=_app(key)).json()["cameras"]
    assert [int(c["open_nvr_camera_id"]) for c in cams] == [ids["gate"]]


def test_the_switch_rides_the_config_poll_and_the_selection_survives_it(env):
    tc, ids, _ = env
    key = _register(tc, _site()).json()["api_key"]
    body = tc.get("/apps/loitering-detection/config", headers=_app(key)).json()
    assert body["enabled"] is True and body["cameras"] == [ids["gate"]]

    assert tc.post("/apps/loitering-detection/disable").status_code == 200
    body = tc.get("/apps/loitering-detection/config", headers=_app(key)).json()
    # What it may read, on the poll it already makes: the app stops
    # within one poll instead of running on until someone stops it.
    assert body["enabled"] is False and body["cameras"] == []
    # …while the operator's own view keeps the selection, or disabling an
    # app for an afternoon would lose the cameras it was pointed at.
    operator = tc.get("/apps/loitering-detection/config", headers=_site()).json()
    assert operator["enabled"] is False and operator["cameras"] == [ids["gate"]]


def test_registering_switches_an_app_on_but_never_switches_it_back_on(env):
    """Presence is the intent — an app is here because somebody deployed
    it — but a restart must not undo the operator's Disable."""
    tc, _, _ = env
    assert _register(tc, _site()).json()["enabled"] is True
    assert tc.post("/apps/loitering-detection/disable").status_code == 200
    assert _register(tc, _site()).json()["enabled"] is False


def test_pipeline_write_routes_refuse_app_keys(env):
    tc, ids, _ = env
    key = _register(tc, _site()).json()["api_key"]
    r = tc.post("/internal/camera-agent/events", headers=_app(key), json={
        "camera_id": ids["gate"], "label": "person",
        "started_at": "2026-09-05T10:00:00+00:00"})
    assert r.status_code == 403
    assert tc.get("/internal/camera-agent/detect-config", headers=_app(key)).status_code == 403


def test_detect_config_carries_the_chosen_detector_profile(env):
    """What the detect-pipeline polls: null until an administrator chooses
    a profile on the AI page, and never a value the pipeline does not know."""
    from models import SecuritySetting
    from routers.internal_camera_agent import DETECT_PROFILE_KEY

    tc, _, Session = env
    path = "/internal/camera-agent/detect-config"
    assert tc.get(path, headers=_site()).json() == {
        "gate_mode": None, "profile": None, "step_down": None}
    for stored, want in (("fast", "fast"), ("Manual", "manual"), ("turbo", None), ("", None)):
        with Session() as db:
            row = db.query(SecuritySetting).filter(SecuritySetting.key == DETECT_PROFILE_KEY).first()
            if row is None:
                row = SecuritySetting(key=DETECT_PROFILE_KEY, json_value="")
                db.add(row)
            row.json_value = stored
            db.commit()
        assert tc.get(path, headers=_site()).json()["profile"] == want, stored


def test_app_roster_resolution_unit():
    """The skill names an app answers to: `provides` + its id both ways."""
    row = _types.SimpleNamespace(id="license-plate-recognition",
                                 manifest_json={"provides": ["license_plate_recognition"]})
    assert app_keys.app_skills(row) == {"license_plate_recognition",
                                        "license-plate-recognition"}
    plain, digest = app_keys.mint_key("x-app")
    assert plain.startswith("oak_x-app_") and digest == app_keys.hash_key(plain)
    assert app_keys.looks_like_app_key(plain) and not app_keys.looks_like_app_key(SITE_KEY)


# ── user identity forwarded to the app (X-OpenNVR-User) ────────────────


def test_ui_and_action_proxies_forward_a_signed_user_context(env, monkeypatch):
    """Core signs the caller's identity + camera scope with the app's
    key hash; the SDK verifies with sha256(app key). Both halves here."""
    import sys

    tc, ids, SessionLocal = env
    key = _register(tc, _site()).json()["api_key"]
    s = SessionLocal()
    row = s.get(InstalledApp, "loitering-detection")
    row.manifest_json = {**row.manifest_json, "has_ui": True,
                         "actions": [{"name": "reset", "label": "Reset", "params": []}]}
    row.enabled = True
    s.commit()
    s.close()

    seen: dict[str, dict] = {}

    class _Resp:
        status_code = 200
        content = b"<p>ok</p>"

        def json(self):
            return {"ok": True}

    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None, **kw):
            seen["ui"] = dict(headers or {})
            return _Resp()

        async def post(self, url, json=None, headers=None, **kw):
            seen["action"] = dict(headers or {})
            return _Resp()

    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _Client)
    # A plain (non-superuser) operator granted the gate camera only.
    s = SessionLocal()
    from models import CameraPermission
    guard = User(username="guard", email="g@x", hashed_password="x",
                 role_id=s.query(Role).first().id, is_active=True)
    s.add(guard)
    s.flush()
    s.add(CameraPermission(user_id=guard.id, camera_id=ids["gate"], can_view=True))
    s.commit()
    s.refresh(guard)
    # The user context reads the user's permissions (alarm_sound needs
    # alerts.sound): load them before the user leaves the session.
    _ = guard.role.permissions, guard.permission_overrides
    s.expunge(guard)
    s.close()
    tc.app.dependency_overrides[auth_mod.get_current_active_user] = lambda: guard

    assert tc.get("/apps/loitering-detection/ui").status_code == 200
    assert tc.post("/apps/loitering-detection/actions/reset", json={}).status_code == 200

    # Verify exactly as the SDK does (stdlib HS256 over sha256(app key)).
    sdk_path = str(REPO_ROOT / "sdk" / "opennvr-app-sdk")
    if sdk_path not in sys.path:
        sys.path.insert(0, sdk_path)
    from opennvr_app_sdk.usercontext import signing_secret, verify_user_context

    ui = verify_user_context(seen["ui"]["X-OpenNVR-User"], signing_secret(key),
                             audience="loitering-detection")
    assert ui is not None and ui.username == "guard" and ui.purpose == "ui"
    assert ui.cameras == frozenset({ids["gate"]}) and ui.manage == frozenset()
    act = verify_user_context(seen["action"]["X-OpenNVR-User"], signing_secret(key),
                              audience="loitering-detection")
    assert act is not None and act.purpose == "action" and act.user_id == guard.id
    # Signed for THIS app: another app's secret does not verify it.
    assert verify_user_context(seen["ui"]["X-OpenNVR-User"],
                               signing_secret("oak_other_" + "0" * 32)) is None


def test_no_app_key_means_no_user_context(env, monkeypatch):
    tc, ids, SessionLocal = env
    _register(tc, _site())
    s = SessionLocal()
    row = s.get(InstalledApp, "loitering-detection")
    row.manifest_json = {**row.manifest_json, "has_ui": True}
    app_keys.revoke_key(row)
    s.commit()
    s.close()
    seen = {}

    class _Resp:
        status_code = 200
        content = b"<p>ok</p>"

    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None, **kw):
            seen["ui"] = dict(headers or {})
            return _Resp()

    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _Client)
    admin = SessionLocal().query(User).filter_by(username="admin").one()
    tc.app.dependency_overrides[auth_mod.get_current_active_user] = lambda: admin
    assert tc.get("/apps/loitering-detection/ui").status_code == 200
    assert "X-OpenNVR-User" not in seen["ui"]


# ── the app platform door (routers/app_platform.py) ────────────────────


@pytest.fixture
def platform(env, monkeypatch):
    """The credentials env plus the platform router and fakes for the
    two services it fronts (KAI-C capture, MediaMTX segment index)."""
    from routers import app_platform as plat_router

    tc, ids, SessionLocal = env
    tc.app.include_router(plat_router.router)

    class _Kai:
        async def capture_frame_bytes(self, rtsp_url, camera_id):
            return b"\xff\xd8snap" if camera_id == ids["gate"] else None

    import services.kai_c_service as kcs
    monkeypatch.setattr(kcs, "get_kai_c_service", lambda: _Kai())

    async def _segments(path, start=None, end=None, timeout=10.0):
        return [{"start": "2026-09-05T10:00:00Z", "duration": 60.0, "path": path}]

    from services import mediamtx_client
    monkeypatch.setattr(mediamtx_client, "list_segments", _segments)
    monkeypatch.setattr(settings, "mediamtx_playback_url", "http://mediamtx:9996", raising=False)
    key = _register(tc, _site()).json()["api_key"]
    return tc, ids, SessionLocal, key


def test_track_frame_reads_the_detector_for_the_apps_own_cameras(platform, monkeypatch):
    """The detector's picture of a track, read for the app: apps are not on
    the network the detect-pipeline serves (it takes no credential and
    serves every camera)."""
    import httpx

    tc, ids, _, key = platform
    asked = []

    def _pipeline(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, dict(request.url.params)))
        if request.url.path == "/best_frame" and request.url.params.get("track") == "7":
            return httpx.Response(200, content=b"\xff\xd8best")
        if request.url.path == "/latest_frame":
            return httpx.Response(200, content=b"\xff\xd8latest")
        return httpx.Response(404)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(_pipeline), **{k: v for k, v in kw.items() if k != "transport"}))
    monkeypatch.setattr(settings, "detect_pipeline_metrics_url", "http://detect-pipeline:9109", raising=False)
    gate = ids["gate"]
    r = tc.get(f"/internal/app/cameras/{gate}/track-frame", params={"track": "7"}, headers=_app(key))
    assert r.status_code == 200 and r.content == b"\xff\xd8best"
    assert asked[0] == ("/best_frame", {"camera": f"cam{gate}", "track": "7"})
    # An unknown track: the camera's newest frame instead.
    r = tc.get(f"/internal/app/cameras/{gate}/track-frame", params={"track": "8"}, headers=_app(key))
    assert r.content == b"\xff\xd8latest"
    # A camera outside the roster is never read.
    before = len(asked)
    assert tc.get(f"/internal/app/cameras/{ids['yard']}/track-frame", headers=_app(key)).status_code == 404
    assert len(asked) == before


def test_snapshot_and_recordings_follow_the_roster(platform):
    tc, ids, _, key = platform
    r = tc.get(f"/internal/app/cameras/{ids['gate']}/snapshot", headers=_app(key))
    assert r.status_code == 200 and r.content == b"\xff\xd8snap"
    # Not in this app's roster → 404 (never 403); site key → allowed but offline → 503.
    assert tc.get(f"/internal/app/cameras/{ids['yard']}/snapshot", headers=_app(key)).status_code == 404
    assert tc.get(f"/internal/app/cameras/{ids['yard']}/snapshot", headers=_site()).status_code == 503
    body = tc.get(f"/internal/app/recordings/{ids['gate']}", headers=_app(key)).json()
    assert body["count"] == 1 and body["recordings"][0]["duration"] == 60.0
    assert tc.get(f"/internal/app/recordings/{ids['lobby']}", headers=_app(key)).status_code == 404
    url = tc.get(f"/internal/app/recordings/{ids['gate']}/url", headers=_app(key),
                 params={"start": "2026-09-05T10:00:00Z", "duration": 60}).json()["url"]
    assert url.startswith("http://mediamtx:9996/get?") and "duration=60" in url


def test_the_snapshot_gives_its_connection_back_before_the_capture_waits(platform, monkeypatch):
    """A capture waits out a 30 s stream timeout on a slow camera. The
    route used to hold the roster query's transaction through that wait,
    so one app polling one flaky camera every few seconds filled the
    pool (20 + 10) and hung /health on a live site. The connection must
    be released before the capture starts, for the description route too.
    """
    from routers import app_platform as plat_router

    tc, ids, _, key = platform
    order: list[str] = []
    real_release = plat_router.release
    monkeypatch.setattr(plat_router, "release",
                        lambda db: (order.append("release"), real_release(db)))

    class _Kai:
        async def capture_frame_bytes(self, rtsp_url, camera_id):
            order.append("capture")
            return b"\xff\xd8snap"

    import services.kai_c_service as kcs
    monkeypatch.setattr(kcs, "get_kai_c_service", lambda: _Kai())
    r = tc.get(f"/internal/app/cameras/{ids['gate']}/snapshot", headers=_app(key))
    assert r.status_code == 200
    assert order == ["release", "capture"]

    order.clear()

    async def _describe(camera_id, max_age_s, prefer_store=False):
        order.append("describe")
        return {"camera_id": camera_id}

    import services.camera_description as cd
    monkeypatch.setattr(cd, "describe", _describe)
    r = tc.get(f"/internal/app/cameras/{ids['gate']}/description", headers=_app(key))
    assert r.status_code == 200 and r.json() == {"camera_id": ids["gate"]}
    assert order == ["release", "describe"]


def test_a_disabled_camera_is_not_captured(platform, monkeypatch):
    """Disabling a camera is how an operator stops a bad one; the app
    snapshot route ignored the flag and kept paying the capture timeout."""
    tc, ids, SessionLocal, key = platform
    with SessionLocal() as s:
        s.get(Camera, ids["gate"]).is_active = False
        s.commit()

    class _Kai:
        async def capture_frame_bytes(self, rtsp_url, camera_id):
            raise AssertionError("captured a disabled camera")

    import services.kai_c_service as kcs
    monkeypatch.setattr(kcs, "get_kai_c_service", lambda: _Kai())
    r = tc.get(f"/internal/app/cameras/{ids['gate']}/snapshot", headers=_app(key))
    assert r.status_code == 503 and r.json()["detail"] == "Camera is disabled"


def test_a_webcam_is_captured_from_its_path(platform, monkeypatch):
    """A webcam (browser tab, host agent, local USB) publishes into its
    MediaMTX path and has no rtsp_url. The app snapshot route answered
    every such camera "no stream URL configured", so a classroom on a
    webcam was never looked at while live view and recording worked."""
    from core.camera_source import PUBLISHER_IP_SENTINEL, SOURCE_PUBLISHER

    tc, ids, SessionLocal, key = platform
    with SessionLocal() as s:
        cam = s.get(Camera, ids["gate"])
        cam.rtsp_url, cam.source_type, cam.ip_address = None, SOURCE_PUBLISHER, PUBLISHER_IP_SENTINEL
        s.commit()
    calls: list = []

    class _Kai:
        async def capture_frame_bytes(self, rtsp_url, camera_id):
            calls.append((rtsp_url, camera_id))
            return b"\xff\xd8web"

    import services.kai_c_service as kcs
    monkeypatch.setattr(kcs, "get_kai_c_service", lambda: _Kai())
    r = tc.get(f"/internal/app/cameras/{ids['gate']}/snapshot", headers=_app(key))
    assert r.status_code == 200 and r.content == b"\xff\xd8web"
    assert calls == [("", ids["gate"])]

    # An IP camera with no URL is still refused without a capture.
    with SessionLocal() as s:
        cam = s.get(Camera, ids["gate"])
        cam.source_type = None
        s.commit()
    r = tc.get(f"/internal/app/cameras/{ids['gate']}/snapshot", headers=_app(key))
    assert r.status_code == 503 and r.json()["detail"] == "Camera has no stream URL configured"
    assert len(calls) == 1


def test_the_playback_url_carries_a_credential_for_that_one_path(platform):
    """The roster check decides which camera an app may ASK about; the
    URL it is handed decides which camera it can actually FETCH. Those
    used to disagree: the URL carried no credential at all, so an app
    could take this answer, edit `path=` to a camera it was never
    assigned, and the playback server — which was excluded from auth
    entirely — would serve it. The token is scoped to this path.
    """
    from urllib.parse import parse_qs, urlparse

    # python-jose, which is what this codebase signs with
    # (services/mediamtx_jwt_service.py: `from jose import jwt`). PyJWT
    # is not a dependency here.
    from jose import jwt as _jwt

    tc, ids, _, key = platform
    body = tc.get(f"/internal/app/recordings/{ids['gate']}/url", headers=_app(key),
                  params={"start": "2026-09-05T10:00:00Z", "duration": 60}).json()
    query = parse_qs(urlparse(body["url"]).query)

    assert "jwt" in query, "the playback URL was handed out with no credential"
    claims = _jwt.get_unverified_claims(query["jwt"][0])
    perms = claims["mediamtx_permissions"]
    assert [p["action"] for p in perms] == ["playback"], (
        f"an app was given more than playback: {perms}")
    paths = {p.get("path") for p in perms}
    assert paths and "~.*" not in paths, (
        f"the token is not scoped to one path: {perms}")
    assert body["expires_in"] > 0


def test_plates_and_alerts_are_scoped_to_the_app(platform):
    tc, ids, SessionLocal, key = platform
    s = SessionLocal()
    from datetime import datetime, timezone
    for cam, plate in ((ids["gate"], "GATE111"), (ids["yard"], "YARD222")):
        s.add(TimelineEvent(camera_id=cam, source="tier0", event_type="track",
                            label="car", plate_text=plate,
                            started_at=datetime.now(timezone.utc)))
    s.add_all([
        AppAlertRow(alert_id="a-mine", fired_at=datetime.now(timezone.utc), severity="high",
                    title="mine", source_kind="app", source_name="loitering-detection"),
        AppAlertRow(alert_id="a-theirs", fired_at=datetime.now(timezone.utc), severity="high",
                    title="theirs", source_kind="app", source_name="other-app"),
    ])
    s.commit()
    s.close()
    stats = tc.get("/internal/app/plates/stats", headers=_app(key)).json()
    assert stats["total_reads"] == 1          # the gate's read only
    assert tc.get("/internal/app/plates/stats", headers=_site()).json()["total_reads"] == 2
    assert tc.get("/internal/app/plates/summary", headers=_app(key),
                  params={"plate": "YARD222"}).json()["total_reads"] == 0
    mine = tc.get("/internal/app/alerts", headers=_app(key)).json()["alerts"]
    assert [a["title"] for a in mine] == ["mine"]
    both = tc.get("/internal/app/alerts", headers=_site()).json()["alerts"]
    assert {a["title"] for a in both} == {"mine", "theirs"}


def test_app_state_is_per_app_and_bounded(platform):
    tc, ids, _, key = platform
    other = {"url": "http://lpr:9200", "manifest": _manifest("license-plate-recognition")}
    other_key = tc.post("/apps/register", json=other, headers=_site()).json()["api_key"]

    assert tc.get("/internal/app/state/cooldown", headers=_app(key)).status_code == 404
    r = tc.put("/internal/app/state/cooldown", headers=_app(key), json={"cam1": 12.5})
    assert r.status_code == 200 and r.json()["value"] == {"cam1": 12.5}
    assert tc.get("/internal/app/state/cooldown", headers=_app(key)).json()["value"] == {"cam1": 12.5}
    # Another app's key does not see it; the site key must name the app.
    assert tc.get("/internal/app/state/cooldown", headers=_app(other_key)).status_code == 404
    assert tc.get("/internal/app/state/cooldown", headers=_site()).status_code == 400
    assert tc.get("/internal/app/state/cooldown", headers=_site(),
                  params={"app_id": "loitering-detection"}).json()["value"] == {"cam1": 12.5}
    items = tc.get("/internal/app/state", headers=_app(key), params={"prefix": "cool"}).json()
    assert [i["key"] for i in items["items"]] == ["cooldown"]
    # Bounds: key shape, value size.
    assert tc.put("/internal/app/state/bad/key", headers=_app(key), json=1).status_code == 404
    assert tc.put("/internal/app/state/" + "k" * 201, headers=_app(key), json=1).status_code == 400
    assert tc.put("/internal/app/state/big", headers=_app(key),
                  json="x" * (256 * 1024 + 1)).status_code == 413
    assert tc.delete("/internal/app/state/cooldown", headers=_app(key)).json()["deleted"] is True
    assert tc.delete("/internal/app/state/cooldown", headers=_app(key)).json()["deleted"] is False


# ── licensed apps (services/app_entitlements.py) ───────────────────────


def _licensed_manifest():
    m = _manifest("paid-app", provides=("paid",))
    m.update({"pricing": "subscription", "price_note": "$29 / camera / year",
              "entitlement": "license_key"})
    return m


@pytest.fixture
def licensed(env, monkeypatch):
    """A registered licensed app whose /entitlement/verify is a fake:
    GOOD-KEY → valid (plan pro, expires 2099), anything else → invalid,
    and the app can be made unreachable."""
    tc, ids, SessionLocal = env
    tc.post("/apps/register", headers=_site(),
            json={"url": "http://paid:9200", "manifest": _licensed_manifest()})
    calls: list[dict] = []
    state = {"reachable": True}

    class _Resp:
        def __init__(self, body, code=200):
            self._b, self.status_code, self.text = body, code, ""

        def json(self):
            return self._b

    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None, **kw):
            if not state["reachable"]:
                raise ConnectionError("down")
            calls.append({"url": url, "json": json, "headers": headers})
            key = (json or {}).get("license_key")
            if key == "GOOD-KEY":
                return _Resp({"valid": True, "plan": "pro", "expires_at": "2099-01-01T00:00:00Z",
                              "message": "", "limits": {"cameras": 8}})
            return _Resp({"valid": False, "message": "unknown key"})

        async def get(self, url, **kw):
            return _Resp({"status": "ok", "ready": True})

    import services.app_entitlements as ent
    monkeypatch.setattr(ent.httpx, "AsyncClient", _Client)
    return tc, SessionLocal, calls, state


def test_licensed_app_cannot_be_enabled_without_an_accepted_key(licensed):
    tc, SessionLocal, calls, state = licensed
    r = tc.post("/apps/paid-app/enable")
    assert r.status_code == 402 and "licence key" in r.json()["detail"]
    view = tc.get("/apps", headers=_site()).json()
    rows = view["apps"] if isinstance(view, dict) else view
    row = next(a for a in rows if a["id"] == "paid-app")
    assert row["entitlement"]["mode"] == "license_key"
    assert row["entitlement"]["status"] == "none" and not row["entitlement"]["has_license_key"]

    # A rejected key: stored, verdict invalid, still cannot enable.
    r = tc.put("/apps/paid-app/license", json={"license_key": "BAD"})
    assert r.status_code == 200 and r.json()["entitlement"]["status"] == "invalid"
    assert r.json()["entitlement"]["message"] == "unknown key"
    assert tc.post("/apps/paid-app/enable").status_code == 402
    # The key went to the app over the site-key-gated verify route, and
    # is never readable back.
    assert calls[-1]["url"] == "http://paid:9200/entitlement/verify"
    # What core sends fits the plugin contract (docs/api/pro-features.yaml).
    from tests._contract import conforms

    conforms(calls[-1]["json"], "VerifyIn")
    assert calls[-1]["json"]["license_key"] == "BAD"
    # With what core recorded before (nothing verified yet): an app that lost its own
    # state still learns, e.g., that a trial was already used.
    assert calls[-1]["json"]["previous"] == {"status": "unverified", "plan": None, "expires_at": None,
                                             "trial_until": None}
    # And this server's ID, for a licence sold for one server; the admin
    # sees the same ID beside the licence box.
    from services.server_identity import server_id

    assert calls[-1]["json"]["server_id"] == server_id() == r.json()["entitlement"]["server_id"]
    assert "X-Internal-Api-Key" in calls[-1]["headers"]
    assert "BAD" not in tc.get("/apps", headers=_site()).text

    # The right key: valid, and enabling works.
    r = tc.put("/apps/paid-app/license", json={"license_key": "GOOD-KEY"})
    ent = r.json()["entitlement"]
    assert ent["status"] == "valid" and ent["plan"] == "pro"
    assert ent["limits"] == {"cameras": 8} and ent["expires_at"].startswith("2099")
    assert tc.post("/apps/paid-app/enable").json()["enabled"] is True
    tc.post("/apps/paid-app/license/verify")
    prev = calls[-1]["json"]["previous"]
    assert prev["status"] == "valid" and prev["plan"] == "pro" and prev["expires_at"].startswith("2099")
    # Stored encrypted, not in the clear.
    s = SessionLocal()
    row = s.get(InstalledApp, "paid-app")
    assert row.license_key_encrypted and "GOOD-KEY" not in row.license_key_encrypted
    s.close()


def test_licences_are_re_checked_once_a_day(licensed):
    """A verdict older than a day is asked for again (services/licence_recheck.py):
    what the app says now replaces it, a fresh one is left alone, and an app
    that does not answer keeps its verdict."""
    import asyncio
    from datetime import UTC, datetime, timedelta

    from services import licence_recheck

    tc, SessionLocal, calls, state = licensed
    tc.put("/apps/paid-app/license", json={"license_key": "GOOD-KEY"})
    n = len(calls)
    now = datetime.now(UTC)
    assert asyncio.run(licence_recheck.recheck_once(SessionLocal, now)) == {}
    assert len(calls) == n

    later = now + timedelta(hours=25)
    assert asyncio.run(licence_recheck.recheck_once(SessionLocal, later)) == {"paid-app": "valid"}
    assert len(calls) == n + 1 and calls[-1]["json"]["license_key"] == "GOOD-KEY"

    # The app has since withdrawn this key: the next daily check records that.
    s = SessionLocal()
    from services.app_entitlements import store_license_key

    row = s.get(InstalledApp, "paid-app")
    store_license_key(row, "WITHDRAWN")
    row.entitlement_status, row.entitlement_checked_at = "valid", now
    s.commit()
    s.close()
    assert asyncio.run(licence_recheck.recheck_once(SessionLocal, later)) == {"paid-app": "invalid"}

    # Unreachable: the last verdict stands.
    state["reachable"] = False
    assert asyncio.run(licence_recheck.recheck_once(SessionLocal, later + timedelta(days=2))) ==         {"paid-app": "invalid"}
    s = SessionLocal()
    assert s.get(InstalledApp, "paid-app").entitlement_status == "invalid"
    s.close()


def test_unreachable_app_keeps_its_last_verdict(licensed):
    tc, SessionLocal, calls, state = licensed
    tc.put("/apps/paid-app/license", json={"license_key": "GOOD-KEY"})
    state["reachable"] = False
    r = tc.post("/apps/paid-app/license/verify")
    ent = r.json()["entitlement"]
    assert ent["status"] == "valid" and "could not be checked" in ent["message"]
    assert tc.post("/apps/paid-app/enable").status_code == 200
    # Clearing the key resets everything.
    assert tc.delete("/apps/paid-app/license").json()["entitlement"]["status"] == "none"


def test_free_apps_are_never_asked(licensed):
    tc, SessionLocal, calls, state = licensed
    key = _register(tc, _site()).json()["api_key"]          # loitering (free)
    assert tc.post("/apps/loitering-detection/enable").status_code == 200
    assert calls == []
    # The verdict rides the app's config poll.
    body = tc.get("/apps/loitering-detection/config", headers=_app(key)).json()
    assert body["entitlement"]["mode"] == "none" and body["entitlement"]["status"] == "none"


def test_index_external_listing_is_not_installable(monkeypatch, env):
    tc, *_ = env
    entry = apps_router.IndexEntry(
        id="acme-lpr", name="Acme LPR", summary="s", category="vehicles", version="2.0",
        kind="external", external_url="https://acme.example/opennvr", docs_url="https://d",
        pricing="paid", price_note="$99", entitlement="license_key", author="Acme")
    monkeypatch.setattr(apps_router, "_load_apps_index", lambda: [entry])
    monkeypatch.setattr(apps_router, "_require_install_enabled", lambda: None)
    admin = SimpleNamespace(id=1, username="admin", is_superuser=True)
    tc.app.dependency_overrides[apps_router.require_apps_install] = lambda: admin
    tc.app.dependency_overrides[auth_mod.get_current_active_user] = lambda: admin
    listing = tc.get("/apps/index", headers=_site()).json()["apps"][0]
    assert listing["kind"] == "external" and listing["install"] is None
    assert listing["verified"] is False and listing["featured"] is False   # defaults
    assert listing["pricing"] == "paid" and listing["external_url"].startswith("https://acme")
    r = tc.post("/apps/index/acme-lpr/install")
    assert r.status_code == 400 and "external listing" in r.json()["detail"]
    with pytest.raises(ValueError):
        apps_router.IndexEntry(id="x", name="x", summary="s", category="c", version="1",
                               kind="external", external_url="http://insecure", docs_url="d")
    with pytest.raises(ValueError):
        apps_router.IndexEntry(id="x", name="x", summary="s", category="c", version="1",
                               docs_url="d")          # installable without image/install



# ── the site key stops travelling to apps (X-OpenNVR-Call) ───────────────


def _proxy_capture(monkeypatch):
    seen: dict[str, dict] = {}

    class _Resp:
        status_code = 200
        content = b"ok"

        def json(self):
            return {"ok": True, "valid": True, "plan": "pro", "expires_at": None,
                    "message": "", "limits": {}}

    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None, **kw):
            seen["ui"] = dict(headers or {})
            return _Resp()

        async def post(self, url, json=None, headers=None, **kw):
            seen[url.rsplit("/", 1)[-1]] = dict(headers or {})
            return _Resp()

    monkeypatch.setattr(apps_router.httpx, "AsyncClient", _Client)
    from services import app_entitlements
    monkeypatch.setattr(app_entitlements.httpx, "AsyncClient", _Client)
    return seen


def _enable_actions(SessionLocal, app_id="loitering-detection", **manifest_extra):
    s = SessionLocal()
    row = s.get(InstalledApp, app_id)
    row.manifest_json = {**row.manifest_json,
                         "actions": [{"name": "reset", "label": "Reset", "params": []}],
                         **manifest_extra}
    row.enabled = True
    s.commit()
    s.close()


def test_new_sdk_apps_get_a_call_token_and_never_the_site_key(env, monkeypatch):
    """An app registered with SDK ≥ 0.6 verifies X-OpenNVR-Call itself,
    so core no longer forwards INTERNAL_API_KEY on actions or licence
    verification — the app holds nothing that opens another app."""
    import sys

    tc, ids, SessionLocal = env
    key = _register(tc, _site(), sdk_version="0.6.0").json()["api_key"]
    _enable_actions(SessionLocal, entitlement="license_key")
    seen = _proxy_capture(monkeypatch)
    tc.app.dependency_overrides[auth_mod.get_current_active_user] = \
        tc.app.dependency_overrides[auth_mod.get_current_superuser]

    assert tc.post("/apps/loitering-detection/actions/reset", json={}).status_code == 200
    assert "X-Internal-Api-Key" not in seen["reset"]
    assert tc.put("/apps/loitering-detection/license", json={"license_key": "k"}).status_code == 200
    assert "X-Internal-Api-Key" not in seen["verify"]

    sdk_path = str(REPO_ROOT / "sdk" / "opennvr-app-sdk")
    if sdk_path not in sys.path:
        sys.path.insert(0, sdk_path)
    from opennvr_app_sdk.usercontext import signing_secret, verify_call_token

    act = verify_call_token(seen["reset"]["X-OpenNVR-Call"], signing_secret(key),
                            audience="loitering-detection", purpose="action")
    assert act is not None and act["purpose"] == "action"
    ent = verify_call_token(seen["verify"]["X-OpenNVR-Call"], signing_secret(key),
                            audience="loitering-detection", purpose="entitlement")
    assert ent is not None
    # Purpose-bound and app-bound: an action token does not open the
    # licence hook, and another app's secret does not verify it.
    assert verify_call_token(seen["reset"]["X-OpenNVR-Call"], signing_secret(key),
                             audience="loitering-detection", purpose="entitlement") is None
    assert verify_call_token(seen["reset"]["X-OpenNVR-Call"],
                             signing_secret("oak_other_" + "0" * 32),
                             audience="loitering-detection", purpose="action") is None


def test_old_sdk_apps_still_receive_the_site_key(env, monkeypatch):
    """Compatibility: an app on SDK < 0.6 gates actions on the site key,
    so core keeps sending it (alongside the call token) until it upgrades."""
    tc, ids, SessionLocal = env
    _register(tc, _site(), sdk_version="0.4.0")
    _enable_actions(SessionLocal)
    seen = _proxy_capture(monkeypatch)
    tc.app.dependency_overrides[auth_mod.get_current_active_user] = \
        tc.app.dependency_overrides[auth_mod.get_current_superuser]
    assert tc.post("/apps/loitering-detection/actions/reset", json={}).status_code == 200
    assert seen["reset"].get("X-Internal-Api-Key") == SITE_KEY
    assert "X-OpenNVR-Call" in seen["reset"]
    # No sdk_version at all (pre-0.2 SDK): also legacy.
    from services.app_user_context import needs_legacy_site_key
    s = SessionLocal()
    row = s.get(InstalledApp, "loitering-detection")
    row.sdk_version = None
    assert needs_legacy_site_key(row) is True
    row.sdk_version = "0.6.0"
    assert needs_legacy_site_key(row) is False
    s.rollback()
    s.close()


# ── the apps bus: one NATS user per app, permissions from the manifest ──


def test_bus_users_file_renders_every_keyed_app_with_scoped_permissions(env, monkeypatch, tmp_path):
    import bcrypt

    from services import nats_users

    tc, _, SessionLocal = env
    target = tmp_path / "nats" / "users.conf"
    monkeypatch.setattr(settings, "nats_users_conf", str(target), raising=False)
    monkeypatch.setattr(settings, "nats_apps_url", "nats://nats-apps:4222", raising=False)

    # Register advertises where to join the bus with the app's own key.
    r = _register(tc, _site(), sdk_version="0.7.0")
    key = r.json()["api_key"]
    assert r.json()["registry"]["bus"] == {"url": "nats://nats-apps:4222", "auth": "app_key"}
    # A second app that consumes plate events and provides a skill.
    lpr = {"url": "http://lpr:9200", "manifest": {
        **_manifest("license-plate-recognition", provides=("license_plate_recognition",)),
        "requires_scopes": ["events:plate.recognized", "bogus", "events:../evil"]}}
    assert tc.post("/apps/register", json=lpr, headers=_site()).status_code == 200

    text = target.read_text()
    assert "authorization {" in text and 'user: "loitering-detection"' in text
    assert 'user: "license-plate-recognition"' in text
    # Password = bcrypt of the app key, never the key.
    s = SessionLocal()
    row = s.get(InstalledApp, "loitering-detection")
    assert key not in text
    assert bcrypt.checkpw(key.encode(), row.nats_password_bcrypt.encode())
    s.close()

    # Permissions from the manifest: everyone reads the platform
    # broadcasts; a domain-event family only via requires_scopes; an app
    # publishes only its OWN alert subjects (+ events when it provides).
    loit = nats_users.app_permissions("loitering-detection", _manifest())
    assert "opennvr.inference.>" in loit["subscribe"] and "opennvr.tier0.>" in loit["subscribe"]
    assert not any(s.startswith("opennvr.events.") for s in loit["subscribe"])
    assert loit["publish"] == ["_INBOX.>", "opennvr.alerts.app.loitering-detection.>",
                               "opennvr.events.occupancy.footfall.>"]      # provides=["loitering"]
    lpr_perms = nats_users.app_permissions("license-plate-recognition", lpr["manifest"])
    assert "opennvr.events.plate.recognized.>" in lpr_perms["subscribe"]
    assert not any("evil" in s or s == "bogus" for s in lpr_perms["subscribe"])
    consumer = nats_users.app_permissions("relay", {"subscribes": "opennvr.alerts.>"})
    assert consumer["publish"] == ["_INBOX.>", "opennvr.alerts.app.relay.>"]   # no provides → no events
    widen = nats_users.app_permissions("sneaky", {"subscribes": "opennvr.events.>"})
    assert "opennvr.events.>" not in widen["subscribe"]                     # cannot widen itself

    # Revoke drops the user from the file; rotate replaces the hash.
    tc.app.dependency_overrides[auth_mod.get_current_active_user] = \
        tc.app.dependency_overrides[auth_mod.get_current_superuser]
    assert tc.delete("/apps/loitering-detection/key").status_code == 200
    assert 'user: "loitering-detection"' not in target.read_text()
    new_key = tc.post("/apps/license-plate-recognition/key/rotate").json()["api_key"]
    s = SessionLocal()
    row = s.get(InstalledApp, "license-plate-recognition")
    assert bcrypt.checkpw(new_key.encode(), row.nats_password_bcrypt.encode())
    s.close()


def test_a_manifest_that_gains_a_scope_reaches_the_bus_once_approved(env, monkeypatch, tmp_path):
    """An app upgrade that asks for another event family registers with
    the key it already holds, so no key is issued. The wider ask waits
    for a superuser's approval; once approved, the users file is rewritten
    at once (the bus enforces what is in it) with no core restart."""
    from services import nats_users

    tc, _, _ = env
    target = tmp_path / "nats" / "users.conf"
    monkeypatch.setattr(settings, "nats_users_conf", str(target), raising=False)

    key = _register(tc, _site(), sdk_version="0.7.0").json()["api_key"]
    assert "opennvr.events.access.decided.>" not in target.read_text()

    written = []
    real = nats_users.write_users_conf
    monkeypatch.setattr(nats_users, "write_users_conf", lambda db, *a, **k: written.append(1) or real(db, *a, **k))

    # The same manifest again, with the app's own key: nothing changed, nothing written.
    assert _register(tc, _app(key), sdk_version="0.7.0").status_code == 200
    assert written == []

    wider = {**_manifest(), "requires_scopes": ["events:access.decided"]}
    r = tc.post("/apps/register", json={"url": "http://loitering:9200", "manifest": wider}, headers=_app(key))
    assert r.status_code == 200 and "api_key" not in r.json()
    assert r.json()["scopes"]["pending"]["scopes"] == ["events:access.decided"]
    assert "opennvr.events.access.decided.>" not in target.read_text()

    # A superuser approves it: on the bus at once.
    a = tc.post("/apps/loitering-detection/scopes/approve")
    assert a.status_code == 200, a.text
    assert a.json()["scopes"]["pending"] == {"scopes": [], "families": []}
    assert written == [1]
    assert "opennvr.events.access.decided.>" in target.read_text()

    # Dropping the scope takes it off the bus again.
    assert _register(tc, _app(key), sdk_version="0.7.0").status_code == 200
    assert "opennvr.events.access.decided.>" not in target.read_text()


def test_a_manifest_that_starts_publishing_a_family_waits_for_approval(env, monkeypatch, tmp_path):
    """Publishing is the sharper edge: a gate relay acts on access.decided.
    An app whose upgrade starts to provide ``vehicles`` publishes nothing
    new until a superuser approves; the pending ask is audited once."""
    from models import AuditLog

    tc, _, SessionLocal = env
    target = tmp_path / "nats" / "users.conf"
    monkeypatch.setattr(settings, "nats_users_conf", str(target), raising=False)
    key = _register(tc, _site()).json()["api_key"]
    wider = {**_manifest(), "provides": ["vehicles"]}
    for _ in range(2):
        r = tc.post("/apps/register", json={"url": "http://loitering:9200", "manifest": wider}, headers=_app(key))
        assert r.status_code == 200
    assert r.json()["scopes"]["pending"]["families"] == ["access.decided"]
    assert "opennvr.events.access.decided.>" not in target.read_text()
    with SessionLocal() as s:
        pending = s.query(AuditLog).filter(AuditLog.action == "app.scope_pending").all()
        assert len(pending) == 1
    assert tc.post("/apps/loitering-detection/scopes/approve").status_code == 200
    assert "opennvr.events.access.decided.>" in target.read_text()
    with SessionLocal() as s:
        assert s.query(AuditLog).filter(AuditLog.action == "app.scope_approved").count() == 1


def test_an_app_from_before_approvals_keeps_what_it_had(env, monkeypatch, tmp_path):
    """Rows from before the column are NULL: their manifest's asks stand,
    the next registration records them as approved, and only what that
    registration adds is held back."""
    tc, _, SessionLocal = env
    target = tmp_path / "nats" / "users.conf"
    monkeypatch.setattr(settings, "nats_users_conf", str(target), raising=False)
    old = {**_manifest(), "requires_scopes": ["events:plate.recognized"]}
    key = tc.post("/apps/register", json={"url": "http://loitering:9200", "manifest": old},
                  headers=_site()).json()["api_key"]
    with SessionLocal() as s:
        s.get(InstalledApp, "loitering-detection").approved_scopes = None
        s.commit()
    wider = {**old, "requires_scopes": ["events:plate.recognized", "events:access.decided"]}
    r = tc.post("/apps/register", json={"url": "http://loitering:9200", "manifest": wider}, headers=_app(key))
    assert r.json()["scopes"]["approved"]["scopes"] == ["events:plate.recognized"]
    assert r.json()["scopes"]["pending"]["scopes"] == ["events:access.decided"]
    text = target.read_text()
    assert "opennvr.events.plate.recognized.>" in text
    assert "opennvr.events.access.decided.>" not in text


def test_narrowing_needs_no_approval_and_approving_needs_a_superuser(env, monkeypatch):
    from fastapi import HTTPException

    tc, _, _ = env
    key = _register(tc, _site()).json()["api_key"]
    r = tc.post("/apps/register", json={"url": "http://loitering:9200",
                                        "manifest": {**_manifest(), "requires_scopes": []}}, headers=_app(key))
    assert r.json()["scopes"]["pending"] == {"scopes": [], "families": []}

    def _no():
        raise HTTPException(status_code=403, detail="Not enough permissions")

    tc.app.dependency_overrides[auth_mod.get_current_superuser] = _no
    assert tc.post("/apps/loitering-detection/scopes/approve").status_code == 403


def test_bus_users_file_is_valid_with_no_apps_and_off_when_unset(monkeypatch, tmp_path):
    from services import nats_users

    text = nats_users.render_users_conf([])
    assert "_no_apps_yet" in text and 'deny: [">"]' in text
    monkeypatch.setattr(settings, "nats_users_conf", "", raising=False)

    class _DB:
        def query(self, *a):
            raise AssertionError("must not touch the DB when the feature is off")

    assert nats_users.write_users_conf(_DB()) is False


def test_bus_alert_publish_permission_matches_the_sdk_subject():
    """The permission is only useful if it is the subject the SDK will
    actually publish on — same sanitiser, same edge cases."""
    import sys

    from services import nats_users

    sdk_path = str(REPO_ROOT / "sdk" / "opennvr-app-sdk")
    if sdk_path not in sys.path:
        sys.path.insert(0, sdk_path)
    from opennvr_app_sdk.alerts import _sanitize_subject_token

    for app_id in ("plate-vip", "my.app", "_odd_", "weird id!", "___"):
        allowed = nats_users.app_permissions(app_id, {})["publish"]
        assert f"opennvr.alerts.app.{_sanitize_subject_token(app_id)}.>" in allowed, app_id


def test_naming_an_app_on_the_camera_page_no_longer_grants_it_the_camera(env):
    """The old way to point an app at a camera was an assignment row
    naming it. That row no longer means anything to the app — only a pick
    does — so a stale projection entry can't quietly widen a roster."""
    tc, ids, SessionLocal = env
    key = _register(tc, _site()).json()["api_key"]
    s = SessionLocal()
    lobby = s.get(Camera, ids["lobby"])
    lobby.assignments = [{"skill": "loitering"}, {"skill": "loitering_detection"}]
    s.commit()
    s.close()
    cams = tc.get("/internal/camera-agent/cameras", headers=_app(key)).json()["cameras"]
    assert [int(c["open_nvr_camera_id"]) for c in cams] == [ids["gate"]]


def test_a_pick_on_a_deleted_camera_drops_out_of_the_roster(env):
    from datetime import datetime, timezone

    tc, ids, SessionLocal = env
    key = _register(tc, _site()).json()["api_key"]
    s = SessionLocal()
    s.get(Camera, ids["gate"]).deleted_at = datetime.now(timezone.utc)
    s.commit()
    s.close()
    assert tc.get("/internal/camera-agent/cameras", headers=_app(key)).json()["cameras"] == []


def test_an_app_never_gets_the_cameras_raw_rtsp_url(env):
    """With the MediaMTX tap off, the platform falls back to the camera's
    own RTSP URL — which carries the camera's credentials. The site key
    may have it; an app gets an empty frame_url and uses the scoped
    snapshot route instead."""
    tc, ids, _ = env
    key = _register(tc, _site()).json()["api_key"]
    app_cams = tc.get("/internal/camera-agent/cameras", headers=_app(key)).json()["cameras"]
    assert [c["frame_url"] for c in app_cams] == [""]
    site_cams = tc.get("/internal/camera-agent/cameras", headers=_site()).json()["cameras"]
    assert all(c["frame_url"].startswith("rtsp://") for c in site_cams)


def test_an_app_gets_a_token_for_its_own_camera_path_not_the_wildcard(env, monkeypatch):
    tc, ids, _ = env
    minted = []

    def _mint(camera_path="~.*", username="camera-agent-internal"):
        minted.append((camera_path, username))
        return f"tok-{camera_path}"

    monkeypatch.setattr(settings, "inference_use_mediamtx_tap", True, raising=False)
    monkeypatch.setattr(internal_router, "_mint_mediamtx_jwt", _mint)
    key = _register(tc, _site()).json()["api_key"]

    cams = tc.get("/internal/camera-agent/cameras", headers=_app(key)).json()["cameras"]
    assert len(cams) == 1
    assert all(path != "~.*" for path, _ in minted)
    assert minted and minted[0][1] == "app:loitering-detection"
    assert cams[0]["frame_url"].endswith(f"?jwt=tok-{minted[0][0]}")

    minted.clear()
    tc.get("/internal/camera-agent/cameras", headers=_site())
    assert minted == [("~.*", "camera-agent-internal")]


def test_the_app_gets_zones_only_for_its_picked_cameras(env):
    """Per-camera settings stay stored for every camera (unpick and re-pick
    keeps the zone), but the app itself is handed geometry only for the
    cameras picked for it."""
    tc, ids, SessionLocal = env
    manifest = {**_manifest(), "params": [
        {"name": "zones", "type": "geometry.polygon", "per_camera": True}]}
    key = _register(tc, _site(), manifest=manifest).json()["api_key"]
    zone = [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5]]
    s = SessionLocal()
    row = s.get(InstalledApp, "loitering-detection")
    row.config_json = {"zones": {str(ids["gate"]): zone, str(ids["yard"]): zone}}
    s.commit()
    s.close()
    body = tc.get("/apps/loitering-detection/config", headers=_app(key)).json()
    assert body["config"]["zones"] == {str(ids["gate"]): zone}
    assert body["cameras"] == [ids["gate"]]


def test_the_shared_description_follows_the_roster(platform, monkeypatch):
    """An app asks core what is on a camera instead of calling a caption
    model (RFC-0004 step 3). The route is roster-scoped: an app can
    neither read nor make the model run on a camera nobody selected for
    it."""
    tc, ids, _, key = platform
    asked: list[tuple] = []

    async def _describe(camera_id, max_age_s=30.0, *, prefer_store=False):
        asked.append((camera_id, max_age_s, prefer_store))
        return {"camera_id": camera_id, "text": "a white van at the gate",
                "source": "fresh", "age_s": 2.0, "model_called": False}

    import services.camera_description as cd
    monkeypatch.setattr(cd, "describe", _describe)

    r = tc.get(f"/internal/app/cameras/{ids['gate']}/description",
               params={"max_age_s": 5, "prefer_store": "true"}, headers=_app(key))
    assert r.status_code == 200 and r.json()["text"] == "a white van at the gate"
    assert asked == [(ids["gate"], 5.0, True)]
    # Outside the roster: 404, and the model path is never reached.
    assert tc.get(f"/internal/app/cameras/{ids['yard']}/description",
                  headers=_app(key)).status_code == 404
    assert len(asked) == 1
    # max_age_s is clamped, not trusted.
    tc.get(f"/internal/app/cameras/{ids['gate']}/description",
           params={"max_age_s": 10**9}, headers=_app(key))
    assert asked[-1][1] == 3600.0
    # No key at all is refused.
    assert tc.get(f"/internal/app/cameras/{ids['gate']}/description").status_code == 401


def test_stay_active_lease_reaches_the_pipeline_listing_and_lapses(platform):
    """An app keeps a camera it was given at full decode for a while
    (a class running); the detect-pipeline's listing says so until the
    lease is cleared or runs out."""
    from datetime import UTC, datetime, timedelta

    tc, ids, SessionLocal, key = platform

    def _flags():
        cams = tc.get("/internal/camera-agent/cameras", headers=_site()).json()["cameras"]
        return {int(c["open_nvr_camera_id"]): c["stay_active"] for c in cams}

    assert _flags()[ids["gate"]] is False
    until = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    r = tc.put(f"/internal/app/cameras/{ids['gate']}/stay-active",
               headers=_app(key), json={"until": until})
    assert r.status_code == 200 and r.json()["until"]
    flags = _flags()
    assert flags[ids["gate"]] is True and flags[ids["yard"]] is False

    # A camera outside the app's roster is not confirmed; one in the
    # roster the app holds no claim on cannot be kept awake.
    assert tc.put(f"/internal/app/cameras/{ids['yard']}/stay-active",
                  headers=_app(key), json={"until": until}).status_code == 404
    assert tc.put(f"/internal/app/cameras/{ids['lobby']}/stay-active", headers=_site(),
                  params={"app_id": "loitering-detection"},
                  json={"until": until}).status_code == 409
    # The site key must name the app.
    assert tc.put(f"/internal/app/cameras/{ids['gate']}/stay-active", headers=_site(),
                  json={"until": until}).status_code == 400

    # Re-declaring the claim (an admin saving the app's cameras) keeps it.
    from services.skill_assignments import app_consumer, app_pick_skill, declare
    s = SessionLocal()
    declare(s, skill=app_pick_skill("loitering-detection"), camera_id=ids["gate"],
            consumer=app_consumer("loitering-detection"))
    s.commit()
    s.close()
    assert _flags()[ids["gate"]] is True

    # Cleared: null, or a time already past.
    r = tc.put(f"/internal/app/cameras/{ids['gate']}/stay-active",
               headers=_app(key), json={"until": None})
    assert r.status_code == 200 and r.json()["until"] is None
    assert _flags()[ids["gate"]] is False

    # A lease lapses on its own, and is capped at 12 hours.
    from services import skill_assignments as sa
    s = SessionLocal()
    sa.set_stay_active(s, camera_id=ids["gate"], consumer=app_consumer("loitering-detection"),
                       until=datetime.now(UTC) - timedelta(seconds=1))
    s.commit()
    s.close()
    assert _flags()[ids["gate"]] is False
    far = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    got = tc.put(f"/internal/app/cameras/{ids['gate']}/stay-active",
                 headers=_app(key), json={"until": far}).json()["until"]
    assert datetime.fromisoformat(got) <= datetime.now(UTC) + timedelta(hours=12, seconds=5)


def test_the_pipeline_records_a_step_down_and_reads_it_back(env):
    """Profile auto stepping down after sustained overload: stored by the
    platform key only, dated by core, and handed back in detect-config."""
    tc, _, _ = env
    post, conf = "/internal/camera-agent/detect-step-down", "/internal/camera-agent/detect-config"
    body = {"from": "yolox-m-qcs8275-w8a8", "to": "yolox-s-qcs8275-w8a8",
            "missed_pct": 41, "shed_pct": 12, "cameras": 14}
    key = _register(tc, _site()).json()["api_key"]
    assert tc.post(post, headers=_app(key), json=body).status_code == 403
    assert tc.post(post, headers=_site(), json={**body, "to": "../etc"}).status_code == 422
    assert tc.get(conf, headers=_site()).json()["step_down"] is None
    r = tc.post(post, headers=_site(), json=body)
    assert r.status_code == 201, r.text
    step = tc.get(conf, headers=_site()).json()["step_down"]
    assert {k: step[k] for k in body} == body and step["at"]
