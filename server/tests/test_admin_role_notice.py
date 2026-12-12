# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one-time notice naming ordinary accounts that hold a full-access role."""
from __future__ import annotations

import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from models import (
    Base,
    Permission,
    Role,
    RolePermission,
    SecuritySetting,
    SystemEvent,
    User,
    UserExtraRole,
)
from services import admin_role_notice as notice


def _db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    full = Permission(name="full_access", description="all")
    view = Permission(name="live.view", description="live")
    admin = Role(name="admin", description="")
    viewer = Role(name="viewer", description="")
    ops = Role(name="ops", description="")
    db.add_all([full, view, admin, viewer, ops])
    db.flush()
    db.add_all([RolePermission(role_id=admin.id, permission_id=full.id),
                RolePermission(role_id=ops.id, permission_id=full.id),
                RolePermission(role_id=viewer.id, permission_id=view.id)])
    db.flush()
    return db, admin, viewer, ops


def _user(db, name, role, **kw):
    u = User(username=name, email=f"{name}@example.com", hashed_password="x",
             is_active=kw.pop("is_active", True), is_superuser=kw.pop("is_superuser", False),
             role_id=role.id, **kw)
    db.add(u)
    db.flush()
    return u


def test_lists_ordinary_accounts_on_a_full_access_role_and_marks_the_likely_accidents():
    db, admin, viewer, ops = _db()
    assert admin.id == 1
    _user(db, "root", admin, is_superuser=True)          # superusers are meant to have it
    _user(db, "sso", admin, oidc_issuer="https://idp", oidc_subject="s1")
    _user(db, "made", admin)                             # the old form default
    _user(db, "gone", admin, is_active=False)
    _user(db, "opsy", ops)
    extra = _user(db, "extra", viewer)
    db.add(UserExtraRole(user_id=extra.id, role_id=ops.id))
    _user(db, "fine", viewer)
    db.commit()

    found = {a.username: a for a in notice.all_access_accounts(db)}
    assert set(found) == {"sso", "made", "opsy", "extra"}
    assert found["sso"].single_sign_on and found["sso"].first_role
    assert found["made"].first_role and not found["made"].single_sign_on
    assert not found["opsy"].first_role and found["opsy"].roles == ("ops",)
    assert found["extra"].roles == ("ops",)


def test_the_notice_is_recorded_once_and_changes_no_account():
    db, admin, _viewer, _ops = _db()
    u = _user(db, "made", admin)
    db.commit()
    row = notice.announce_once(db)
    assert row is not None
    events = db.query(SystemEvent).filter(SystemEvent.event_type == notice.EVENT_TYPE).all()
    assert len(events) == 1 and "made" in events[0].description
    assert len(events[0].description) <= 300
    db.refresh(u)
    assert u.role_id == admin.id
    assert notice.announce_once(db) is None
    assert db.query(SystemEvent).filter(SystemEvent.event_type == notice.EVENT_TYPE).count() == 1


def test_nothing_is_recorded_when_no_account_is_affected_but_the_check_is_spent():
    db, admin, viewer, _ops = _db()
    _user(db, "root", admin, is_superuser=True)
    _user(db, "fine", viewer)
    db.commit()
    assert notice.announce_once(db) is None
    assert db.query(SystemEvent).count() == 0
    row = db.query(SecuritySetting).filter(SecuritySetting.key == notice._SEEN_KEY).one()
    assert json.loads(row.json_value) == []


def test_the_notice_text_fits_a_system_event():
    many = [notice.AllAccessAccount(i, f"user-with-a-long-name-{i}", ("admin",), True, True)
            for i in range(40)]
    assert len(notice.describe(many)) <= 300
