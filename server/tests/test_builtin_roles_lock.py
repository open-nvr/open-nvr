# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Locking the built-in roles once (services.builtin_roles_lock): a site that
had changed one keeps what it made as a role of its own, with its people,
and nobody gains or loses anything.

Run with:
    cd server && pytest tests/test_builtin_roles_lock.py -v
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core import roles as builtin
from models import (
    Base,
    CameraGroupAccess,
    Permission,
    Role,
    RoleCameraAccess,
    RolePermission,
    SecuritySetting,
    SystemEvent,
    User,
    UserExtraRole,
)
from services import builtin_roles_lock as lock

EXTRA = ("full_access", "settings.manage", "users.manage")


@pytest.fixture
def db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    names = sorted({*EXTRA, *(n for v in builtin.PERMISSIONS.values() if v for n in v)})
    s.add_all(Permission(name=n, description=n) for n in names)
    s.flush()
    perms = {p.name: p.id for p in s.query(Permission).all()}
    for key in builtin.BUILTIN_KEYS:
        role = Role(name=key, key=key, description=builtin.DESCRIPTIONS[key])
        s.add(role)
        s.flush()
        for n in builtin.default_permissions(key, perms):
            s.add(RolePermission(role_id=role.id, permission_id=perms[n]))
    s.commit()
    s.perms = perms
    yield s
    s.close()


def _role(db, **kw) -> Role:
    return db.query(Role).filter_by(**kw).one()


def _held(db, role_id) -> set[str]:
    return {rp.permission.name for rp in db.query(RolePermission).filter_by(role_id=role_id).all()}


def _give(db, role, *names):
    for n in names:
        db.add(RolePermission(role_id=role.id, permission_id=db.perms[n]))
    db.commit()


def _user(db, name, role, *extra):
    u = User(username=name, email=f"{name}@example.com", hashed_password="h", is_active=True,
             password_set=True, mfa_enabled=True, role_id=role.id)
    db.add(u)
    db.flush()
    for r in extra:
        db.add(UserExtraRole(user_id=u.id, role_id=r.id))
    db.commit()
    return u


def _access(db) -> dict[str, set[str]]:
    """What each person may do: the union of their roles' permissions."""
    out = {}
    for u in db.query(User).all():
        rids = {u.role_id, *(r.role_id for r in db.query(UserExtraRole).filter_by(user_id=u.id))}
        out[u.username] = set().union(*(_held(db, rid) for rid in rids))
    return out


def _setting(db, key):
    row = db.query(SecuritySetting).filter_by(key=key).first()
    return json.loads(row.json_value) if row else None


def test_a_site_with_untouched_roles_changes_nothing_and_runs_once(db):
    before = {r.id: (r.name, _held(db, r.id)) for r in db.query(Role).all()}
    assert lock.lock_once(db) == []
    assert {r.id: (r.name, _held(db, r.id)) for r in db.query(Role).all()} == before
    assert _setting(db, lock.STORE_KEY)["roles"] == []
    assert db.query(SystemEvent).count() == 0
    # Once: a later change is not picked up by a second run.
    _give(db, _role(db, key="viewer"), "settings.manage")
    assert lock.lock_once(db) == []
    assert "settings.manage" in _held(db, _role(db, key="viewer").id)


def test_a_changed_role_is_copied_with_its_people_and_reset(db):
    viewer = _role(db, key="viewer")
    _give(db, viewer, "settings.manage")
    db.query(RolePermission).filter_by(role_id=viewer.id,
                                       permission_id=db.perms["ptz.control"]).delete()
    viewer.description = "Guards at the gate"
    db.add(RoleCameraAccess(role_id=viewer.id, camera_id=7, can_view=True, can_hear=True))
    db.add(CameraGroupAccess(role_id=viewer.id, group_id=3, can_view=True))
    db.commit()
    custom = Role(name="Desk")
    db.add(custom)
    db.commit()
    vera = _user(db, "vera", viewer)
    otto = _user(db, "otto", _role(db, key="operator"), viewer)
    dana = _user(db, "dana", custom)
    vera.sso_role_ids = [viewer.id]
    db.add(SecuritySetting(key="auth.oidc", json_value=json.dumps({
        "role_map": {"guards": "viewer", "gate": str(viewer.id), "desk": "Desk"},
        "default_role_id": viewer.id})))
    db.add(SecuritySetting(key="single_session",
                           json_value=json.dumps({"mode": "block", "role_ids": [viewer.id]})))
    db.commit()
    before = _access(db)

    [done] = lock.lock_once(db)

    copy = _role(db, name="viewer (custom)")
    assert done["copy_id"] == copy.id and done["people"] == 2
    assert done["added"] == ["ptz.control"] and done["removed"] == ["settings.manage"]
    assert _access(db) == before                              # nobody gains or loses
    assert db.get(User, vera.id).role_id == copy.id
    assert db.get(User, otto.id).role_id == _role(db, key="operator").id
    assert {r.role_id for r in db.query(UserExtraRole).filter_by(user_id=otto.id)} == {copy.id}
    assert db.get(User, dana.id).role_id == custom.id
    assert db.get(User, vera.id).sso_role_ids == [copy.id]
    # The copy keeps what the role saw and was called.
    assert copy.key is None and copy.description == "Guards at the gate"
    cams = db.query(RoleCameraAccess).filter_by(role_id=copy.id).one()
    assert (cams.camera_id, cams.can_view, cams.can_hear) == (7, True, True)
    assert db.query(CameraGroupAccess).filter_by(role_id=copy.id).one().group_id == 3
    # The built-in role is its definition again.
    viewer = _role(db, key="viewer")
    assert viewer.name == "viewer" and viewer.description == builtin.DESCRIPTIONS["viewer"]
    assert _held(db, viewer.id) == builtin.default_permissions("viewer", db.perms)
    # Everything that pointed at it points at the copy.
    oidc = _setting(db, "auth.oidc")
    assert oidc["role_map"] == {"guards": str(copy.id), "gate": str(copy.id), "desk": "Desk"}
    assert oidc["default_role_id"] == copy.id
    assert _setting(db, "single_session")["role_ids"] == sorted([viewer.id, copy.id])
    event = db.query(SystemEvent).filter_by(event_type=lock.EVENT_TYPE).one()
    assert 'viewer -> "viewer (custom)" (2 people)' in event.description


def test_a_renamed_and_changed_role_keeps_its_name_on_the_copy(db):
    viewer = _role(db, key="viewer")
    viewer.name = "Guards"
    db.commit()
    _give(db, viewer, "settings.manage")
    _user(db, "vera", viewer)
    db.add(SecuritySetting(key="auth.oidc", json_value=json.dumps({"role_map": {"g": "Guards"}})))
    db.commit()
    before = _access(db)
    [done] = lock.lock_once(db)
    copy = _role(db, name="Guards")
    assert copy.key is None and done["copy_name"] == "Guards"
    assert _role(db, key="viewer").name == "viewer"
    assert _access(db) == before
    assert _setting(db, "auth.oidc")["role_map"] == {"g": str(copy.id)}


def test_a_role_only_renamed_takes_its_key_back_as_its_name(db):
    operator = _role(db, key="operator")
    operator.name = "Ops"
    db.add(SecuritySetting(key="auth.oidc", json_value=json.dumps({"role_map": {"o": "Ops"}})))
    db.commit()
    _user(db, "otto", operator)
    before = _access(db)
    [done] = lock.lock_once(db)
    assert "copy_name" not in done and done["now"] == "operator"
    assert db.query(Role).count() == 3
    assert _role(db, key="operator").name == "operator"
    assert _setting(db, "auth.oidc")["role_map"] == {"o": "operator"}
    assert _access(db) == before


def test_the_name_back_is_free_even_if_a_custom_role_took_it(db):
    viewer = _role(db, key="viewer")
    viewer.name = "Guards"
    db.add(Role(name="viewer"))
    db.commit()
    lock.lock_once(db)
    assert _role(db, key="viewer").name == "viewer (2)"
    assert _role(db, name="viewer").key is None


def test_the_admin_role_is_never_copied(db):
    admin = _role(db, key="admin")
    db.query(RolePermission).filter_by(role_id=admin.id,
                                       permission_id=db.perms["users.manage"]).delete()
    admin.description = "Boss"
    db.commit()
    _user(db, "ada", admin)
    assert lock.lock_once(db) == []
    assert db.query(Role).count() == 3
    admin = _role(db, key="admin")
    assert "users.manage" in _held(db, admin.id)
    assert admin.description == builtin.DESCRIPTIONS["admin"]


def test_the_copy_name_is_unique(db):
    db.add(Role(name="viewer (custom)"))
    db.commit()
    _give(db, _role(db, key="viewer"), "settings.manage")
    [done] = lock.lock_once(db)
    assert done["copy_name"] == "viewer (custom) (2)"


def test_the_defaults_name_real_permissions():
    from core.permission_catalogue import NAMES

    for key, names in builtin.PERMISSIONS.items():
        assert names is None or set(names) <= set(NAMES), key
