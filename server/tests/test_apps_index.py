# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""
Tests for the App Store index — the "discover" half of the App Catalog
(``GET /api/v1/apps/index``).

Run with:

    cd server && pytest tests/test_apps_index.py -v

Coverage:

* ``server/config/apps_index.yml`` loads and every seeded entry
  validates against the ``IndexEntry`` pydantic model (id/name/summary/
  category/version/image/requires_tasks/emits/docs_url/install) — the
  same curated-yaml → lru_cache → validated-pydantic pattern as
  ``ai_models._load_use_case_map``.
* ``GET /apps/index`` returns one ``apps`` entry per index row and the
  response shape matches the frontend contract exactly.
* the installed cross-reference flips ``installed:true`` /
  ``enabled:<bool>`` for an app present in ``installed_apps`` and leaves
  every other entry ``installed:false, enabled:null``.
* ``enabled`` tracks the stored flag (enable then re-read).
* the route requires an authenticated user.
"""

from __future__ import annotations

# Python 3.10 sandbox polyfill — pyproject requires 3.11+ where
# datetime.UTC exists. No-op on 3.11+.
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

# Settings need to be valid for the modules under test to import.
from cryptography.fernet import Fernet  # noqa: E402

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault(
    "CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode()
)

# Stub ``core.logging_config`` — same pattern as test_apps_registry.py.
_lm = _types.ModuleType("core.logging_config")


class _L:
    def __getattr__(self, name):
        return lambda *a, **kw: None


for _name in (
    "main_logger",
    "auth_logger",
    "camera_logger",
    "recording_logger",
    "cloud_logger",
    "ai_logger",
):
    setattr(_lm, _name, _L())
sys.modules["core.logging_config"] = _lm


# ─── App under test: the real router on an in-memory SQLite DB ──────────
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from core.auth import get_current_active_user  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import AuditLog, InstalledApp, Role, User  # noqa: E402
from routers import apps as apps_router  # noqa: E402
from routers.apps import (  # noqa: E402
    IndexEntry,
    _load_apps_index,
    get_register_principal,
)


class _StubUser:
    id = 1
    username = "tester"
    # The index needs apps.view (RBAC P3); a superuser holds it.
    is_superuser = True


def _make_app():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[
            InstalledApp.__table__,
            AuditLog.__table__,
            Role.__table__,
            User.__table__,
        ],
    )
    session_factory = sessionmaker(bind=engine)

    app = FastAPI()
    app.include_router(apps_router.router)

    def _override_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_db
    return app, session_factory, engine


@pytest.fixture
def client():
    app, session_factory, engine = _make_app()
    app.dependency_overrides[get_current_active_user] = lambda: _StubUser()
    app.dependency_overrides[get_register_principal] = lambda: _StubUser()

    with TestClient(app) as test_client:
        # Stash the session factory so tests can seed installed rows.
        test_client.session_factory = session_factory
        yield test_client
    engine.dispose()


@pytest.fixture
def no_auth_client():
    """A client WITHOUT the auth override — exercises the real
    ``get_current_active_user`` dependency so we can prove the route
    is protected."""
    app, _session_factory, engine = _make_app()
    with TestClient(app) as test_client:
        yield test_client
    engine.dispose()


def _seed_installed(client, app_id: str, *, enabled: bool):
    """Insert one installed_apps row directly (bypasses register so the
    test isn't coupled to the SSRF/manifest validation there)."""
    session = client.session_factory()
    session.add(
        InstalledApp(
            id=app_id,
            name=app_id,
            version="1.0.0",
            category="perimeter",
            url="http://x:9200",
            enabled=enabled,
            config_json={},
            manifest_json={"id": app_id},
            status="registered",
        )
    )
    session.commit()
    session.close()


# ─── apps_index.yml loads + validates against IndexEntry ────────────────

# The installable apps — every listed entry MUST have a service block in
# docker-compose.apps.yml (a review found the original ten listed eight
# apps with no service block, so 8/10 install attempts failed with "no
# such service" on every path; all eight were then restored WITH their
# service blocks). scripts/validate_apps_index.py enforces the
# cross-check so this can't drift again. camera-agent is deliberately
# excluded — it's the conversational front door, not a catalog app.
_EXPECTED_IDS = {
    "loitering-detection",
    "occupancy-counting",
    "line-crossing",
    "abandoned-object",
    "intrusion-detection",
    "license-plate-recognition",
    "gate-controller",
    "alert-notifier",
    "smart-doorbell",
    "package-delivery",
    "footage-search",
    "home-assistant-relay",
    "guard-scan-compliance",
    "camera-tamper",
    "gate-watch",
    "garbage-dumping",
    "ppe-check",
    "attendly",
    "stockwise",
    "storewise",
    "sites",
    "camera-push",
    "gold-bar-desk",
    "xray-screening",
    "seabed-survey",
}


def _plugin_ids() -> frozenset[str]:
    from services.pro_features import plugin_app_ids

    return plugin_app_ids()


_PLUGIN_IDS = _plugin_ids()


def test_index_yaml_loads_and_validates():
    """Every seeded entry parses as an IndexEntry (curated yaml →
    lru_cache → validated pydantic, mirroring _load_use_case_map)."""
    entries = _load_apps_index()
    assert all(isinstance(e, IndexEntry) for e in entries)
    assert {e.id for e in entries} == _EXPECTED_IDS


def test_index_yaml_entries_are_well_formed():
    """Each entry carries the store fields the catalog renders, and the
    install block is a real copy-paste (compose + command, both
    non-empty)."""
    for e in _load_apps_index():
        assert e.name and e.summary and e.category and e.version
        # https only — repo-relative paths 404ed in the SPA and were an
        # unconstrained href sink (review M5).
        assert e.docs_url.startswith("https://")
        if e.kind == "external":
            # A link-out listing: distributed by its author, nothing to
            # install, so no image and no compose block by design.
            assert e.external_url.startswith("https://")
            assert e.image is None and e.install is None
            continue
        # First-party installables come from our registry and our docs.
        assert e.image.startswith("ghcr.io/open-nvr/")
        assert e.docs_url.startswith("https://github.com/open-nvr/")
        assert e.install.compose.strip()
        assert e.install.command.strip().startswith("docker compose")


def test_apps_released_from_the_registry_are_pinned():
    """An entry released from its own repository (``updates: registry``)
    names a version tag, so it can be pinned, and must be: the one-click
    installer checks an image's signature only when the entry carries its
    digest (scripts/app-installer/reconciler.py). Unpinned, the first
    install ran an image nobody verified."""
    import re

    released = [e for e in _load_apps_index() if e.updates == "registry"]
    assert {e.id for e in released} >= {"attendly", "guard-scan-compliance", "sites", "camera-push"}
    for e in released:
        assert e.image_digest and re.fullmatch(r"sha256:[0-9a-f]{64}", e.image_digest), e.id
        assert e.image.rsplit(":", 1)[-1] == e.version, f"{e.id}: the pinned tag is not the listed version"


def test_a_registry_release_is_named_alike_everywhere():
    """An app or plugin released from its own repository names its release
    in three places: the catalog entry's image, the install block it shows,
    and the compose default (docker-compose.apps.yml). A fresh install runs
    the compose default. Sites once moved on to 0.1.4 while all three still
    said 0.1.0, so new installs started on a 30-day trial that the first
    update cut to 14 (#1104); this keeps the three in step, so a bump
    cannot miss one."""
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[2] / "docker-compose.apps.yml").read_text(encoding="utf-8")
    for e in [e for e in _load_apps_index() if e.updates == "registry"]:
        key = e.id.upper().replace("-", "_") + "_IMAGE"
        pattern = re.compile(r"\$\{" + key + r":-([^}]+)\}")
        in_block = pattern.findall(e.install.compose)
        in_compose = pattern.findall(compose)
        assert in_block == [e.image], f"{e.id}: the install block names {in_block}, the entry {e.image}"
        assert in_compose == [e.image], f"{e.id}: docker-compose.apps.yml names {in_compose}, the entry {e.image}"


def test_index_yaml_has_no_secrets():
    """No literal secret ever ships in the index — the compose snippets
    reference ${INTERNAL_API_KEY} from the operator's .env, never a
    baked value. A feature's plugin (services/pro_features.py) never gets
    the site key at all: it registers with its own one-time token."""
    from services.pro_features import FEATURES

    plugins = {f.app_id for f in FEATURES.values()}
    for e in _load_apps_index():
        if e.install is None:          # external listing — nothing to install
            continue
        if e.id in plugins:
            assert "INTERNAL_API_KEY" not in e.install.compose
        else:
            assert "${INTERNAL_API_KEY}" in e.install.compose
        # The effective test-env secret must not have leaked into the file.
        assert os.environ["INTERNAL_API_KEY"] not in e.install.compose


# ─── GET /apps/index ────────────────────────────────────────────────────


def test_index_returns_all_entries(client):
    resp = client.get("/apps/index")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"apps"}
    assert {a["id"] for a in body["apps"]} == _EXPECTED_IDS - _PLUGIN_IDS


def test_plugins_are_not_in_the_catalog(client):
    """A plugin (core's feature table) is part of OpenNVR, not an app: the
    App Catalog never lists it, installed or not. Its index entry stays,
    for the installer and the update runner (test_apps_install), and the
    installed-apps list leaves it out too (test_apps_registry)."""
    assert "sites" in _PLUGIN_IDS and "sites" in {e.id for e in _load_apps_index()}
    _seed_installed(client, "sites", enabled=True)
    listed = {a["id"] for a in client.get("/apps/index").json()["apps"]}
    assert listed and not listed & _PLUGIN_IDS


def test_index_response_shape_matches_contract(client):
    """The per-app shape is exactly the frontend contract:
    {id, name, summary, category, version, kind, image, external_url,
     pricing, price_note, entitlement, author, popularity, screenshots[],
     requires_tasks[], hardware{cores,ram_gb,gpu,tasks,verdict,reasons}|null,
     emits[], docs_url, install{compose,command},
     installed, enabled}.
    build_context is index-only and must NOT leak into the response."""
    app = next(
        a
        for a in client.get("/apps/index").json()["apps"]
        if a["id"] == "loitering-detection"
    )
    assert set(app) == {
        "id",
        "name",
        "summary",
        "category",
        "kind",
        "external_url",
        "pricing",
        "price_note",
        "entitlement",
        "author",
        "verified",
        "popularity",
        "screenshots",
        "featured",
        "source",
        "license",
        "contact",
        "network_egress",
        "signed_by",
        "version",
        "image",
        "requires_tasks", "hardware",
        "emits",
        "docs_url",
        "install",
        "installed",
        "enabled",
        "updates",
        "update",
    }
    assert set(app["install"]) == {"compose", "command"}
    assert isinstance(app["requires_tasks"], list)
    assert isinstance(app["emits"], list)
    assert app["requires_tasks"] == ["object_detection", "multi_object_tracking"]
    assert app["emits"] == ["loitering", "loitering-escalated", "gathering"]
    assert app["signed_by"] == "OpenNVR CI"          # ghcr.io/open-nvr image: org CI signs it


def test_index_uninstalled_apps_are_available(client):
    """With an empty registry every entry is available-to-install:
    installed=false, enabled=null."""
    for a in client.get("/apps/index").json()["apps"]:
        assert a["installed"] is False
        assert a["enabled"] is None


def test_index_flips_installed_for_registered_app(client):
    """An installed_apps row flips exactly its matching entry to
    installed=true; every other entry stays available."""
    _seed_installed(client, "loitering-detection", enabled=False)

    apps = {a["id"]: a for a in client.get("/apps/index").json()["apps"]}

    installed_entry = apps["loitering-detection"]
    assert installed_entry["installed"] is True
    assert installed_entry["enabled"] is False  # installed but not enabled

    # Every other entry is untouched.
    for app_id, a in apps.items():
        if app_id == "loitering-detection":
            continue
        assert a["installed"] is False
        assert a["enabled"] is None


def test_index_says_which_apps_release_on_their_own_and_what_the_host_found(client, tmp_path, monkeypatch):
    """docs/design/app-updates-from-registry.md: Attendly releases from the
    registry; its card shows the release this site runs and the newest the
    host found, from the host's last check (updater/apps.py's apps.json)."""
    import json

    from services import update_status

    monkeypatch.setattr(update_status, "STATE_DIR", tmp_path)
    apps = {a["id"]: a for a in client.get("/apps/index").json()["apps"]}
    assert apps["attendly"]["updates"] == "registry"
    assert apps["attendly"]["update"] is None  # not checked yet
    digest = "sha256:" + "c" * 64
    (tmp_path / "apps.json").write_text(json.dumps({"apps": [{
        "id": "attendly", "state": "available", "installed_version": "1.2.0",
        "offers": [{"version": "1.3.0", "kind": "minor", "digest": digest, "rollback": "safe"}]}]}))
    apps = {a["id"]: a for a in client.get("/apps/index").json()["apps"]}
    update = apps["attendly"]["update"]
    assert update["installed_version"] == "1.2.0"
    assert update["available"]["version"] == "1.3.0" and update["available"]["signature"] == "unchecked"
    assert "sites" not in apps  # a plugin: its updates show under Settings → Plugins
    assert apps["guard-scan-compliance"]["updates"] == "registry"
    assert all(a["update"] is None and a["updates"] is None for i, a in apps.items()
               if i not in ("attendly", "guard-scan-compliance"))


def test_index_enabled_tracks_stored_flag(client):
    """enabled reflects the installed_apps row's flag — an enabled app
    reads enabled=true."""
    _seed_installed(client, "occupancy-counting", enabled=True)

    entry = next(
        a
        for a in client.get("/apps/index").json()["apps"]
        if a["id"] == "occupancy-counting"
    )
    assert entry["installed"] is True
    assert entry["enabled"] is True


def test_index_requires_auth(no_auth_client):
    """No credential ⇒ the dependency rejects the call (401/403), never
    an anonymous listing."""
    resp = no_auth_client.get("/apps/index")
    assert resp.status_code in (401, 403)
