# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""One superuser per deployment (single-superuser plan, S1; #1325).

The upgrade keeps the first active superuser and moves the others to the
admin role, maps single sign-on's old superuser values onto that role, and
tells administrators once without naming the account that stayed. A
partial unique index then refuses a second superuser; first-time setup
claims only the superuser, and the seed never promotes another account.

Run with:
    cd server && pytest tests/test_one_superuser.py -v
"""
from __future__ import annotations

import importlib.util
import json
import os
import secrets
import sys
import types as _types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HERE))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_one_superuser_test.db")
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
sys.modules.setdefault("core.logging_config", _lm)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from core.auth import get_password_hash  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import Permission, Role, SecuritySetting, SystemEvent, User  # noqa: E402
from services import one_superuser  # noqa: E402

MIGRATION = _HERE / "migrations" / "versions" / "c3e5a7b9d1f2_one_superuser.py"
T0 = datetime(2025, 1, 1, tzinfo=UTC)


@pytest.fixture(scope="module")
def mig():
    spec = importlib.util.spec_from_file_location("_one_superuser_mig", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def site():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng)
    db = factory()
    admin = Role(name="admin", key="admin", description="")
    viewer = Role(name="viewer", key="viewer", description="")
    db.add_all([admin, viewer])
    db.flush()
    yield _types.SimpleNamespace(engine=eng, factory=factory, db=db, admin=admin, viewer=viewer)
    db.close()


def _user(site, name, *, superuser=False, active=True, minutes=0, role=None, password_set=True):
    u = User(username=name, email=f"{name}@example.com",
             hashed_password=get_password_hash("Str0ng!passw0rd"), is_active=active,
             is_superuser=superuser, password_set=password_set, mfa_enabled=True,
             role_id=(role or site.viewer).id, created_at=T0 + timedelta(minutes=minutes))
    site.db.add(u)
    site.db.commit()
    return u


def _setting(site, key):
    site.db.expire_all()
    row = site.db.query(SecuritySetting).filter_by(key=key).first()
    return json.loads(row.json_value) if row else None


def _consolidate(site, mig):
    with site.engine.begin() as conn:
        return mig.consolidate(conn)


# ── the upgrade ─────────────────────────────────────────────────────────


def test_the_first_active_superuser_stays_and_the_others_become_administrators(site, mig):
    _user(site, "gone", superuser=True, active=False, minutes=0)    # oldest, but inactive
    _user(site, "first", superuser=True, minutes=1, role=site.admin)
    _user(site, "second", superuser=True, minutes=2)
    _user(site, "plain", minutes=3)

    record = _consolidate(site, mig)
    site.db.expire_all()
    supers = [u.username for u in site.db.query(User).filter(User.is_superuser.is_(True))]
    assert supers == ["first"]
    for name in ("gone", "second"):
        assert site.db.query(User).filter_by(username=name).one().role_id == site.admin.id
    assert site.db.query(User).filter_by(username="plain").one().role_id == site.viewer.id
    moved = {m["username"]: m for m in record["moved"]}
    assert set(moved) == {"gone", "second"}
    assert moved["second"]["role_id_before"] == site.viewer.id
    assert record["announced"] is False
    assert _setting(site, one_superuser.RECORD_KEY)["moved"] == record["moved"]


def test_with_no_superuser_active_the_oldest_stays(site, mig):
    _user(site, "b", superuser=True, active=False, minutes=2)
    _user(site, "a", superuser=True, active=False, minutes=1)
    _consolidate(site, mig)
    site.db.expire_all()
    assert [u.username for u in site.db.query(User).filter(User.is_superuser.is_(True))] == ["a"]


def test_a_site_with_one_superuser_has_nothing_to_announce(site, mig):
    _user(site, "root", superuser=True)
    record = _consolidate(site, mig)
    assert record["moved"] == [] and record["sso_values_mapped"] == []
    assert record["announced"] is True
    assert one_superuser.announce_once(site.db) is None
    assert site.db.query(SystemEvent).count() == 0


def test_single_sign_on_superuser_values_become_the_admin_role(site, mig):
    _user(site, "root", superuser=True)
    site.db.add(SecuritySetting(key="auth.oidc", json_value=json.dumps({
        "enabled": True, "role_map": {"ops": "viewer"},
        "superuser_values": ["nvr-root", "ops", " "]})))
    site.db.commit()
    record = _consolidate(site, mig)
    cfg = _setting(site, "auth.oidc")
    assert "superuser_values" not in cfg
    # An existing mapping wins; a blank value is dropped.
    assert cfg["role_map"] == {"ops": "viewer", "nvr-root": "admin"}
    assert cfg["enabled"] is True
    assert record["sso_values_mapped"] == ["nvr-root"] and record["announced"] is False


def test_the_notice_is_recorded_once_and_never_names_who_stayed(site, mig):
    _user(site, "keeper", superuser=True, minutes=0)
    _user(site, "mover", superuser=True, minutes=1)
    _consolidate(site, mig)

    event = one_superuser.announce_once(site.db)
    assert event is not None
    rows = site.db.query(SystemEvent).filter_by(event_type=one_superuser.EVENT_TYPE).all()
    assert len(rows) == 1
    assert "mover" in rows[0].description and "keeper" not in rows[0].description
    assert "keeper" not in json.dumps(rows[0].data)
    assert _setting(site, one_superuser.RECORD_KEY)["announced"] is True
    assert one_superuser.announce_once(site.db) is None
    assert site.db.query(SystemEvent).count() == 1


def test_the_notice_fits_a_system_event():
    record = {"moved": [{"id": i, "username": f"user-{i:03d}"} for i in range(60)],
              "sso_values_mapped": ["a"]}
    text = one_superuser.describe(record)
    assert len(text) <= 300 and text.endswith("...")


# ── the index ───────────────────────────────────────────────────────────


def test_the_database_refuses_a_second_superuser(site, mig):
    _user(site, "root", superuser=True)
    _consolidate(site, mig)
    assert one_superuser.ensure_index(site.engine) is True
    assert one_superuser.ensure_index(site.engine) is True    # idempotent
    _user(site, "plain")                                       # others are fine
    with pytest.raises(IntegrityError):
        _user(site, "two", superuser=True)
    site.db.rollback()


def test_startup_consolidates_a_database_that_skipped_the_migration(site):
    """create_all builds a database stamped at head: the migration never
    ran there, so startup keeps one superuser the same way."""
    _user(site, "a", superuser=True, minutes=0)
    _user(site, "b", superuser=True, minutes=1)
    assert one_superuser.ensure_index(site.engine) is True
    site.db.expire_all()
    assert [u.username for u in site.db.query(User).filter(User.is_superuser.is_(True))] == ["a"]
    assert site.db.query(User).filter_by(username="b").one().role_id == site.admin.id
    assert [m["username"] for m in _setting(site, one_superuser.RECORD_KEY)["moved"]] == ["b"]


def test_an_account_that_finished_setup_beats_an_older_unclaimed_one(site, mig):
    _user(site, "reseeded", superuser=True, minutes=0, password_set=False)
    _user(site, "real", superuser=True, minutes=1)
    _consolidate(site, mig)
    site.db.expire_all()
    assert [u.username for u in site.db.query(User).filter(User.is_superuser.is_(True))] == ["real"]


def test_a_renamed_admin_role_is_found_by_full_access(site, mig):
    site.admin.key, site.admin.name = None, "Administrators"
    site.admin.permissions.append(Permission(name="full_access", description="all"))
    site.db.commit()
    _user(site, "keep", superuser=True, minutes=0)
    _user(site, "move", superuser=True, minutes=1)
    record = _consolidate(site, mig)
    site.db.expire_all()
    assert site.db.query(User).filter_by(username="move").one().role_id == site.admin.id
    assert record["moved"][0]["admin"] is True


def test_with_no_full_access_role_the_notice_says_who_kept_their_role(site, mig):
    site.admin.key, site.admin.name = None, "Renamed"
    site.db.commit()
    _user(site, "keep", superuser=True, minutes=0)
    _user(site, "move", superuser=True, minutes=1)
    record = _consolidate(site, mig)
    text = one_superuser.describe(record)
    assert "keep their earlier role: move" in text and "admin role" not in text


def test_a_second_run_keeps_the_first_record(site, mig):
    _user(site, "keep", superuser=True, minutes=0)
    _user(site, "move", superuser=True, minutes=1)
    _consolidate(site, mig)
    one_superuser.announce_once(site.db)
    record = _consolidate(site, mig)             # downgrade, then upgrade
    assert [m["username"] for m in record["moved"]] == ["move"]
    assert record["announced"] is True


def test_the_migration_and_the_service_build_the_same_index(mig):
    assert mig.INDEX_SQL == one_superuser.INDEX_SQL
    assert mig.RECORD_KEY == one_superuser.RECORD_KEY


# ── first-time setup and the seed ───────────────────────────────────────


def test_first_time_setup_claims_only_the_superuser(site, monkeypatch):
    from routers import auth as auth_router
    from services import first_time_setup_service as setup_svc

    monkeypatch.setattr(auth_router, "auth_logger", _L(), raising=False)
    monkeypatch.setattr(setup_svc, "auth_logger", _L(), raising=False)
    _user(site, "sparky", superuser=True, role=site.admin, password_set=False)
    _user(site, "imported", password_set=False)
    setup_svc.clear()
    token = setup_svc.maybe_arm(site.db)
    assert token
    app = FastAPI()
    app.include_router(auth_router.router, prefix="/api/v1")

    def _get_db():
        s = site.factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _get_db
    try:
        r = TestClient(app).post("/api/v1/auth/first-time-setup", json={
            "username": "imported", "password": "Str0ng!passw0rd", "setup_token": token})
        assert r.status_code != 200, r.text
        site.db.expire_all()
        assert site.db.query(User).filter_by(username="imported").one().password_set is False
    finally:
        setup_svc.clear()


def test_the_seed_never_promotes_the_configured_admin_next_to_the_superuser(site, monkeypatch):
    """A site's configured admin account the upgrade moved off superuser
    stays an administrator when the seed runs again."""
    from core.config import settings
    from scripts import init_db as seed

    _user(site, "owner", superuser=True, role=site.admin)
    _user(site, "configured", role=site.admin)
    monkeypatch.setattr(settings, "default_admin_username", "configured")
    monkeypatch.setattr(seed, "SessionLocal", site.factory)
    seed.create_initial_data()
    site.db.expire_all()
    assert site.db.query(User).filter_by(username="configured").one().is_superuser is False
    assert [u.username for u in site.db.query(User).filter(User.is_superuser.is_(True))] == ["owner"]
