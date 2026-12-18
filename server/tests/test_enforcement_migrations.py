# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Enforcement migrations (services.enforcement_migrations, plan 3.4).

When OpenNVR starts enforcing a permission, the roles and users who used
what it now guards keep it; a name that becomes real power is taken from
roles that only held the name; everything is recorded once, listed, and
can be undone one change at a time or all at once.

Run with:
    cd server && pytest tests/test_enforcement_migrations.py -v
"""
from __future__ import annotations

import os
import secrets
import sys
import types as _types
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HERE))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_enforcement_migrations_test.db")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from core.auth import create_access_token, get_password_hash  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import (  # noqa: E402
    Permission,
    Role,
    RolePermission,
    SystemEvent,
    User,
    UserPermissionOverride,
)
from routers import permissions as permissions_router  # noqa: E402
from services import enforcement_migrations as em  # noqa: E402
from services.enforcement_migrations import EnforcementMigration  # noqa: E402

PASSWORD = "Str0ng!passw0rd"


@pytest.fixture
def env():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng)
    db = factory()
    perms = {n: Permission(name=n, description=n)
             for n in ("full_access", "cameras.view", "live.view", "search.view", "users.manage")}
    admin = Role(name="admin", key="admin", description="")
    operator = Role(name="operator", key="operator", description="")
    guards = Role(name="Guards", description="custom, holds live.view")
    clerks = Role(name="Clerks", description="custom, holds users.manage by name only")
    bare = Role(name="Bare", description="nothing")
    db.add_all([*perms.values(), admin, operator, guards, clerks, bare])
    db.flush()
    for role, names in ((admin, ("full_access", "users.manage")), (operator, ("cameras.view",)),
                        (guards, ("live.view",)), (clerks, ("users.manage",))):
        for n in names:
            db.add(RolePermission(role_id=role.id, permission_id=perms[n].id))
    hashed = get_password_hash(PASSWORD)

    def _user(name, role, **kw):
        u = User(username=name, email=f"{name}@example.com", hashed_password=hashed,
                 is_active=True, password_set=True, mfa_enabled=True, role_id=role.id,
                 is_superuser=kw.pop("is_superuser", False))
        db.add(u)
        return u

    root = _user("root", admin, is_superuser=True)
    allowed = _user("allowed", bare)      # allow override on a source
    denied = _user("denied", bare)        # deny override on a source
    decided = _user("decided", bare)      # allow on a source, but a deny already on the target
    listed = _user("listed", bare)        # named by the migration's own user list
    db.flush()
    db.add_all([
        UserPermissionOverride(user_id=allowed.id, permission_id=perms["live.view"].id, allow=True),
        UserPermissionOverride(user_id=denied.id, permission_id=perms["live.view"].id, allow=False),
        UserPermissionOverride(user_id=decided.id, permission_id=perms["live.view"].id, allow=True),
        UserPermissionOverride(user_id=decided.id, permission_id=perms["search.view"].id, allow=False),
    ])
    db.commit()

    app = FastAPI()
    app.include_router(permissions_router.router, prefix="/api/v1")

    def _get_db():
        s = factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _get_db
    try:
        yield _types.SimpleNamespace(db=db, perms=perms, client=TestClient(app), root=root,
                                     roles={r.name: r for r in (admin, operator, guards, clerks, bare)},
                                     users={u.username: u for u in (allowed, denied, decided, listed)})
    finally:
        db.close()


SEARCH = EnforcementMigration(id="test-search-view", permission="search.view",
                              what="search footage", sources=("cameras.view", "live.view"))


def _role_has(env, role, name) -> bool:
    env.db.expire_all()
    return (env.db.query(RolePermission)
            .filter(RolePermission.role_id == env.roles[role].id,
                    RolePermission.permission_id == env.perms[name].id).first()) is not None


def _override(env, user, name):
    env.db.expire_all()
    row = (env.db.query(UserPermissionOverride)
           .filter(UserPermissionOverride.user_id == env.users[user].id,
                   UserPermissionOverride.permission_id == env.perms[name].id).first())
    return None if row is None else row.allow


def _auth():
    return {"Authorization": f"Bearer {create_access_token({'sub': 'root'})}"}


def test_roles_and_users_who_used_a_source_keep_it(env):
    assert em.run_pending(env.db, [SEARCH]) == ["test-search-view"]
    # Any of the sources: both roles holding one gain the target.
    assert _role_has(env, "operator", "search.view") and _role_has(env, "Guards", "search.view")
    assert not _role_has(env, "Bare", "search.view")
    # An allow on a source becomes an allow on the target; a deny gives
    # nothing; an override already on the target is left as it is.
    assert _override(env, "allowed", "search.view") is True
    assert _override(env, "denied", "search.view") is None
    assert _override(env, "decided", "search.view") is False
    event = env.db.query(SystemEvent).filter(SystemEvent.event_type == em.EVENT_TYPE).one()
    assert "search.view is now needed to search footage" in event.description
    assert "Guards" in event.description and "1 user(s)" in event.description


def test_it_runs_once(env):
    em.run_pending(env.db, [SEARCH])
    # An administrator takes it back from a role; a restart must not undo that.
    env.db.query(RolePermission).filter(
        RolePermission.role_id == env.roles["Guards"].id,
        RolePermission.permission_id == env.perms["search.view"].id).delete()
    env.db.commit()
    assert em.run_pending(env.db, [SEARCH]) == []
    assert not _role_has(env, "Guards", "search.view")


def test_listing_explains_runs_recorded_before_what_was_stored(env):
    shipped = em.MIGRATIONS[0]
    em._save(env.db, {shipped.id: {"permission": shipped.permission, "ran_at": "2026-12-01T00:00:00Z",
                                   "changes": []}})
    env.db.commit()
    [entry] = em.listing(env.db)
    assert entry["what"] == shipped.what


def test_a_migration_waits_for_its_permission(env):
    later = EnforcementMigration(id="test-missing", permission="not.yet", what="x")
    after = EnforcementMigration(id="test-after", permission="search.view", what="x",
                                 sources=("live.view",))
    assert em.run_pending(env.db, [later, after]) == []
    assert em.listing(env.db) == []


def test_a_per_user_list_gets_allow_overrides(env):
    m = EnforcementMigration(id="test-users", permission="search.view", what="x",
                             users=lambda db: [env.users["listed"].id, env.root.id])
    em.run_pending(env.db, [m])
    assert _override(env, "listed", "search.view") is True
    # A superuser needs nothing.
    env.db.expire_all()
    assert env.db.query(UserPermissionOverride).filter_by(user_id=env.root.id).count() == 0


def test_strip_keeps_the_admin_role_only(env):
    m = EnforcementMigration(id="test-strip", permission="users.manage", what="manage users",
                             strip=True)
    em.run_pending(env.db, [m])
    assert _role_has(env, "admin", "users.manage")
    assert not _role_has(env, "Clerks", "users.manage")
    [entry] = em.listing(env.db)
    assert [c["kind"] for c in entry["changes"]] == [em.ROLE_STRIP]
    # The screen says what the permission now guards.
    assert entry["what"] == "manage users"
    # Undo puts it back.
    em.revert(env.db, "test-strip")
    assert _role_has(env, "Clerks", "users.manage")


def test_undo_one_change_then_the_rest(env):
    em.run_pending(env.db, [SEARCH])
    [entry] = em.listing(env.db)
    guards = next(c for c in entry["changes"] if c.get("role") == "Guards")
    undone = em.revert(env.db, "test-search-view", guards["n"], actor_id=env.root.id)
    assert [c["n"] for c in undone] == [guards["n"]]
    assert not _role_has(env, "Guards", "search.view")
    assert _role_has(env, "operator", "search.view")
    # The rest; the one already undone is not undone twice, and the
    # built-in operator role is left as it is: nobody changes a built-in role.
    undone = em.revert(env.db, "test-search-view")
    assert guards["n"] not in [c["n"] for c in undone]
    assert "operator" not in [c.get("role") for c in undone]
    assert _role_has(env, "operator", "search.view")
    assert _override(env, "allowed", "search.view") is None
    assert em.revert(env.db, "test-search-view") == []


def test_changes_to_built_in_roles_are_listed_as_such_and_not_undone(env):
    em.run_pending(env.db, [SEARCH])
    [entry] = em.listing(env.db)
    by_role = {c.get("role"): c for c in entry["changes"] if c.get("role")}
    assert by_role["operator"].get("built_in") is True
    assert "built_in" not in by_role["Guards"]
    with pytest.raises(em.BuiltInRole):
        em.revert(env.db, "test-search-view", by_role["operator"]["n"])
    assert _role_has(env, "operator", "search.view")


def test_undo_leaves_what_an_administrator_changed_since(env):
    em.run_pending(env.db, [SEARCH])
    # The administrator turned the migration's allow into a deny.
    row = (env.db.query(UserPermissionOverride)
           .filter_by(user_id=env.users["allowed"].id, permission_id=env.perms["search.view"].id).one())
    row.allow = False
    env.db.commit()
    undone = em.revert(env.db, "test-search-view")
    skipped = [c for c in undone if c.get("user") == "allowed"]
    assert skipped and skipped[0]["revert_skipped"] == "changed since"
    assert _override(env, "allowed", "search.view") is False


def test_routes_list_and_revert_for_a_superuser(env, monkeypatch):
    em.run_pending(env.db, [SEARCH])
    r = env.client.get("/api/v1/permissions/enforcement-migrations", headers=_auth())
    assert r.status_code == 200
    [entry] = r.json()["migrations"]
    assert entry["id"] == "test-search-view" and entry["changes"]
    builtin = next(c["n"] for c in entry["changes"] if c.get("built_in"))
    r = env.client.post(
        f"/api/v1/permissions/enforcement-migrations/test-search-view/revert?change={builtin}",
        headers=_auth())
    assert r.status_code == 403 and "Built-in roles" in r.text
    n = next(c["n"] for c in entry["changes"] if not c.get("built_in"))
    r = env.client.post(f"/api/v1/permissions/enforcement-migrations/test-search-view/revert?change={n}",
                        headers=_auth())
    assert r.status_code == 200 and [c["n"] for c in r.json()["undone"]] == [n]
    assert env.client.post("/api/v1/permissions/enforcement-migrations/nope/revert",
                           headers=_auth()).status_code == 404
    assert env.client.post("/api/v1/permissions/enforcement-migrations/test-search-view/revert?change=99",
                           headers=_auth()).status_code == 404


def test_announce_records_who_now_reaches_more_and_undo_takes_it_away(env):
    """A name that already meant something and now gates more: nothing is
    changed, every holder but admin is recorded, and undoing one record
    takes the permission from that role or user."""
    env.db.add(UserPermissionOverride(user_id=env.users["listed"].id,
                                      permission_id=env.perms["users.manage"].id, allow=True))
    env.db.commit()
    m = EnforcementMigration(id="test-announce", permission="users.manage",
                             what="manage users", announce=True)
    em.run_pending(env.db, [m])
    assert _role_has(env, "Clerks", "users.manage") and _role_has(env, "admin", "users.manage")
    [entry] = em.listing(env.db)
    kinds = {(c["kind"], c.get("role") or c.get("user")) for c in entry["changes"]}
    assert kinds == {(em.ROLE_HOLDS, "Clerks"), (em.USER_HOLDS, "listed")}
    event = env.db.query(SystemEvent).filter(SystemEvent.event_type == em.EVENT_TYPE).one()
    assert "Clerks" in event.description and "1 user(s) allowed it directly" in event.description
    em.revert(env.db, "test-announce")
    assert not _role_has(env, "Clerks", "users.manage")
    assert _override(env, "listed", "users.manage") is None
    assert _role_has(env, "admin", "users.manage")


def test_shipped_migrations_have_unique_ids_and_known_permissions():
    from core.permission_catalogue import NAMES

    ids = [m.id for m in em.MIGRATIONS]
    assert len(ids) == len(set(ids))
    assert all(m.permission in NAMES for m in em.MIGRATIONS)


# ── a fresh install starts current ─────────────────────────────────────


def _fresh_install(monkeypatch):
    """create_initial_data on an empty database, as a new site's first start
    does (admin pre-created so the bootstrap-token path is not exercised)."""
    import core.database as cdb
    import models
    from core.config import settings
    from scripts import init_db

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    models.Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    monkeypatch.setattr(init_db, "SessionLocal", factory)
    s = factory()
    admin_role = Role(name="admin", description="Administrator")
    s.add(admin_role)
    s.commit()
    s.add(User(username=settings.default_admin_username, email="admin@example.invalid",
               hashed_password="x", is_active=True, is_superuser=True, role_id=admin_role.id))
    s.commit()
    s.close()
    init_db.create_initial_data()
    return factory()


def test_a_fresh_install_lists_no_upgrade_changes(monkeypatch):
    """A new site has no yesterday: its first start (seed, then the startup
    permission work) records every migration with nothing changed, so the
    Permissions screen shows no "changes from the upgrade"."""
    from services.permission_upgrade import run as upgrade_permissions

    db = _fresh_install(monkeypatch)
    try:
        upgrade_permissions(db)
        rows = em.listing(db)
        assert {r["id"] for r in rows} == {m.id for m in em.MIGRATIONS}
        assert [r["id"] for r in rows if r["changes"]] == []
        # A later start runs nothing again.
        assert em.run_pending(db) == []
    finally:
        db.close()


def test_without_the_baseline_a_fresh_install_announced_its_own_defaults(monkeypatch):
    """What mark_current prevents: the announce steps listed the operator
    role's seeded permissions (settings.view, network.view, ...) as changes."""
    monkeypatch.setattr(em, "mark_current", lambda db: [])
    db = _fresh_install(monkeypatch)
    try:
        em.run_pending(db)
        held = {(c["kind"], c.get("role"), r["permission"])
                for r in em.listing(db) for c in r["changes"]}
        assert (em.ROLE_HOLDS, "operator", "settings.view") in held
    finally:
        db.close()


def test_mark_current_keeps_what_already_ran(env):
    em.run_pending(env.db, [SEARCH])
    before = em._load(env.db)
    added = em.mark_current(env.db)
    after = em._load(env.db)
    assert SEARCH.id not in added
    assert after[SEARCH.id] == before[SEARCH.id]
    assert set(added) == {m.id for m in em.MIGRATIONS}
    assert all(after[m.id]["changes"] == [] for m in em.MIGRATIONS)
