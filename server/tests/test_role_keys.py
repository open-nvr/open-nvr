# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Built-in roles have a stable key, and nobody may change them."""
from __future__ import annotations

import pytest

from core import roles as core_roles
from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.roles")
    s = env.Session()
    try:
        core_roles.assign_builtin_keys(s)
    finally:
        s.close()
    return env


def _role(ctx, **kw):
    s = ctx.Session()
    try:
        return s.query(ctx.models.Role).filter_by(**kw).first()
    finally:
        s.close()


def test_the_built_in_roles_get_their_keys_once(ctx):
    assert _role(ctx, name="viewer").key == "viewer"
    assert _role(ctx, name="admin").key == "admin"
    s = ctx.Session()
    try:
        assert core_roles.assign_builtin_keys(s) == []
    finally:
        s.close()


def test_a_renamed_built_in_role_is_still_found_by_key(ctx):
    """Sites renamed built-in roles before they were locked."""
    s = ctx.Session()
    try:
        viewer = s.query(ctx.models.Role).filter_by(name="viewer").one()
        viewer.name = "Guards"
        s.commit()
        assert core_roles.by_key(s, core_roles.VIEWER).id == viewer.id
        # A custom role later given the old name does not take its place.
        s.add(ctx.models.Role(name="viewer"))
        s.commit()
        assert core_roles.by_key(s, core_roles.VIEWER).id == viewer.id
    finally:
        s.close()


def test_built_in_roles_cannot_be_renamed_described_or_given_permissions(ctx):
    _mount(ctx, "routers.permissions")
    h = ctx.jwt("admin")
    viewer = _role(ctx, name="viewer")
    for body in ({"name": "Guards"}, {"description": "Guards at the gate"}):
        r = ctx.client.put(f"/api/v1/roles/{viewer.id}", json=body, headers=h)
        assert r.status_code == 403 and "Built-in roles cannot be changed" in r.text
    r = ctx.client.put(f"/api/v1/permissions/roles/{viewer.id}", json={"permission_ids": []},
                       headers=h)
    assert r.status_code == 403 and "Built-in roles cannot be changed" in r.text
    after = _role(ctx, id=viewer.id)
    assert (after.name, after.description) == (viewer.name, viewer.description)
    s = ctx.Session()
    try:
        held = s.query(ctx.models.RolePermission).filter_by(role_id=viewer.id).count()
    finally:
        s.close()
    assert held > 0
    # A custom role is still the site's to change.
    made = ctx.client.post("/api/v1/roles/", json={"name": "Patrol"}, headers=h).json()
    assert ctx.client.put(f"/api/v1/roles/{made['id']}", json={"name": "Patrol B"},
                          headers=h).status_code == 200
    assert ctx.client.put(f"/api/v1/permissions/roles/{made['id']}",
                          json={"permission_ids": []}, headers=h).status_code == 204


def test_a_new_role_can_start_as_a_copy_of_another(ctx):
    h = ctx.jwt("admin")
    viewer = _role(ctx, name="viewer")
    r = ctx.client.post("/api/v1/roles/", json={"name": "Viewer plus", "copy_from": viewer.id},
                        headers=h)
    assert r.status_code == 201 and r.json()["key"] is None
    s = ctx.Session()
    try:
        RP = ctx.models.RolePermission

        def held(rid):
            return {rp.permission_id for rp in s.query(RP).filter_by(role_id=rid).all()}

        assert held(r.json()["id"]) == held(viewer.id) != set()
    finally:
        s.close()
    assert ctx.client.post("/api/v1/roles/", json={"name": "Ghost", "copy_from": 9999},
                           headers=h).status_code == 404
    assert _role(ctx, name="Ghost") is None


def test_built_in_roles_cannot_be_deleted_custom_ones_can(ctx):
    h = ctx.jwt("admin")
    viewer = _role(ctx, name="viewer")
    r = ctx.client.delete(f"/api/v1/roles/{viewer.id}", headers=h)
    assert r.status_code == 400 and "Built-in" in r.text
    made = ctx.client.post("/api/v1/roles/", json={"name": "Night shift"}, headers=h).json()
    assert made["key"] is None
    assert ctx.client.delete(f"/api/v1/roles/{made['id']}", headers=h).status_code == 204


def test_role_changes_are_audited(ctx, monkeypatch):
    import routers.roles as roles_router

    seen = []
    monkeypatch.setattr(roles_router, "audit_request", lambda db, req, **kw: seen.append(kw["action"]))
    h = ctx.jwt("admin")
    made = ctx.client.post("/api/v1/roles/", json={"name": "Patrol"}, headers=h).json()
    ctx.client.put(f"/api/v1/roles/{made['id']}", json={"name": "Patrol B"}, headers=h)
    ctx.client.delete(f"/api/v1/roles/{made['id']}", headers=h)
    assert seen == ["role.create", "role.rename", "role.delete"]


def test_sso_role_map_finds_roles_by_id_key_or_name(ctx):
    from services.oidc import _mapped_role

    s = ctx.Session()
    try:
        m = ctx.models
        viewer = s.query(m.Role).filter_by(key="viewer").one()
        viewer.name = "Guards"
        s.add(m.Role(name="Night shift"))
        s.commit()
        assert _mapped_role(s, m.Role, "viewer").id == viewer.id
        assert _mapped_role(s, m.Role, str(viewer.id)).id == viewer.id
        assert _mapped_role(s, m.Role, "Guards").id == viewer.id
        assert _mapped_role(s, m.Role, "Night shift").name == "Night shift"
        assert _mapped_role(s, m.Role, "nobody") is None
    finally:
        s.close()


def _migration():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "c9d2e4f6a8b1_role_keys.py"
    spec = importlib.util.spec_from_file_location("m_c9d2e4f6a8b1", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_migration_adds_and_fills_the_key_once():
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    eng = sa.create_engine("sqlite://")
    with eng.begin() as conn:
        conn.execute(sa.text("CREATE TABLE roles (id INTEGER PRIMARY KEY, name VARCHAR(50) UNIQUE, description TEXT)"))
        conn.execute(sa.text("INSERT INTO roles (id, name) VALUES (1, 'admin'), (2, 'operator'), "
                             "(3, 'Guards'), (4, 'viewer')"))
    mod = _migration()
    for _ in range(2):                      # idempotent
        with eng.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            mod.upgrade()
    with eng.connect() as conn:
        rows = dict(conn.execute(sa.text("SELECT name, key FROM roles")).all())
    assert rows == {"admin": "admin", "operator": "operator", "Guards": None, "viewer": "viewer"}
