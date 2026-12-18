# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The system administrator is invisible to everyone else.

docs/design/single-superuser-plan.md, step S3. A superuser appears in no
list, picker or report anyone else reads; where a record names who acted,
it says "System administrator", with no id, username or e-mail. Until sites
keep a single superuser, a second superuser counts as "anyone else" (it
reads the user list here because only superusers may before step S4).

Run with:
    cd server && pytest tests/test_owner_hidden.py -v
"""
from __future__ import annotations

import json

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _mount

SYS = "System administrator"


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.users", "routers.cameras", "routers.access_report",
           "routers.audit_logs", "routers.compliance")
    m = env.models
    s = env.Session()
    try:
        admin = s.query(m.User).filter_by(username="admin").one()
        admin.email = "owner@example.com"
        other = m.User(mfa_enabled=True, username="root2", email="r2@example.com",
                       hashed_password="h", is_active=True, is_superuser=True,
                       role_id=admin.role_id)
        s.add(other)
        s.add(m.CameraPermission(user_id=admin.id, camera_id=1, can_view=True,
                                 can_manage=True))
        s.commit()
        s.add(m.AuditLog(user_id=admin.id, action="camera.view", entity_type="user",
                         entity_id=str(admin.id),
                         details=json.dumps({"username": "admin", "role": "admin",
                                             "email": "owner@example.com",
                                             "target_user_id": admin.id})))
        s.commit()
        env.owner_id = admin.id
    finally:
        s.close()
    return env


def _get(ctx, who, path):
    r = ctx.client.get(path, headers=ctx.jwt(who))
    assert r.status_code == 200, (path, r.status_code, r.text)
    return r.json()


def test_the_user_list_and_pickers_leave_it_out(ctx):
    body = _get(ctx, "root2", "/api/v1/users/")
    names = {u["username"] for u in body["users"]}
    assert "admin" not in names and {"root2", "vera"} <= names
    assert body["total"] == len(body["users"])
    picked = _get(ctx, "root2", "/api/v1/users/assignable")["users"]
    assert "admin" not in {u["username"] for u in picked}
    # The account itself still sees its own row.
    assert "admin" in {u["username"] for u in _get(ctx, "admin", "/api/v1/users/")["users"]}


def test_camera_grants_leave_it_out(ctx):
    rows = _get(ctx, "root2", "/api/v1/cameras/1/permissions")
    assert ctx.owner_id not in [r["user_id"] for r in rows]


def test_the_access_report_keeps_the_row_but_not_the_name(ctx):
    subjects = _get(ctx, "root2", "/api/v1/access-report/subjects")["users"]
    assert "admin" not in {u["username"] for u in subjects}
    people = _get(ctx, "root2", "/api/v1/access-report/cameras/1")["people"]
    assert "admin" not in {p["username"] for p in people}
    masked = [p for p in people if p["username"] == SYS]
    assert masked and all(p["user_id"] is None for p in masked)
    r = ctx.client.get(f"/api/v1/access-report/users/{ctx.owner_id}", headers=ctx.jwt("root2"))
    assert r.status_code == 404


def test_the_audit_log_says_system_administrator(ctx):
    logs = _get(ctx, "root2", "/api/v1/audit-logs/?action=camera.view")["logs"]
    row = next(r for r in logs if r["action"] == "camera.view")
    assert row["user_id"] is None and row["username"] == SYS
    assert row["entity_id"] is None
    assert row["details"]["username"] == SYS and row["details"]["email"] == SYS
    assert row["details"]["role"] == "admin"          # a role name is not a person
    # Asking for its id finds nothing, as an unknown id does.
    found = _get(ctx, "root2", f"/api/v1/audit-logs/?user_id={ctx.owner_id}")
    assert found["total"] == 0
    # The account itself reads its own rows as they are.
    own = _get(ctx, "admin", "/api/v1/audit-logs/?action=camera.view")["logs"]
    assert any(r["username"] == "admin" for r in own)


def test_the_compliance_access_log_says_system_administrator(ctx):
    logs = _get(ctx, "root2", "/api/v1/compliance/access-audit")["logs"]
    row = next(r for r in logs if r["action"] == "camera.view")
    assert row["user_id"] is None and row["username"] == SYS
    assert "owner@example.com" not in (row["details"] or "")
    # Not by id either: the row's subject, nor an id in its details.
    assert row["entity_id"] is None
    assert json.loads(row["details"])["target_user_id"] is None


def test_written_names(ctx):
    from services import owner

    s = ctx.Session()
    try:
        m = ctx.models
        admin = s.get(m.User, ctx.owner_id)
        vera = s.query(m.User).filter_by(username="vera").one()
        assert owner.public_name(admin) == SYS and owner.public_name(vera) == "vera"
        assert owner.actor_label(admin) == f"user:{SYS}"
        # Its API token acts for it and is named the same way.
        from services.api_tokens import TokenPrincipal

        tok = TokenPrincipal(admin, 1, "ci", frozenset({"system.update"}), None)
        assert owner.public_name(tok) == SYS and owner.actor_label(tok) == f"user:{SYS}"
        vtok = TokenPrincipal(vera, 2, "v", frozenset(), None)
        assert owner.public_name(vtok) == "vera"
    finally:
        s.close()


def test_apps_are_told_no_name(ctx, monkeypatch):
    from services import app_user_context

    s = ctx.Session()
    try:
        admin = s.get(ctx.models.User, ctx.owner_id)
        captured = {}

        def _encode(claims, *a, **k):
            captured.update(claims)
            return "jwt"

        monkeypatch.setattr(app_user_context.jwt, "encode", _encode, raising=False)
        row = type("Row", (), {"id": "attendly", "api_key_hash": "k"})()
        app_user_context.mint_user_context(s, row, admin, purpose="ui")
        assert captured.get("username") == SYS
    finally:
        s.close()


def test_cameras_do_not_say_it_added_them(ctx):
    from services.owner import PUBLIC_ID

    s = ctx.Session()
    try:
        for cid in (1, 2):
            s.get(ctx.models.Camera, cid).owner_id = ctx.owner_id
        s.commit()
    finally:
        s.close()
    assert _get(ctx, "root2", "/api/v1/cameras/1")["owner_id"] == PUBLIC_ID
    listed = _get(ctx, "root2", "/api/v1/cameras/")["cameras"]
    assert listed and ctx.owner_id not in {c["owner_id"] for c in listed}
    # The account itself sees its own id.
    assert _get(ctx, "admin", "/api/v1/cameras/1")["owner_id"] == ctx.owner_id
    from datetime import UTC, datetime

    s = ctx.Session()
    try:
        s.get(ctx.models.Camera, 2).deleted_at = datetime.now(UTC)
        s.commit()
    finally:
        s.close()
    binned = _get(ctx, "root2", "/api/v1/cameras/deleted")["cameras"]
    assert [c["owner_id"] for c in binned] == [PUBLIC_ID]


def test_apps_are_given_no_id_of_its_own(ctx, monkeypatch):
    from services import app_user_context, owner

    s = ctx.Session()
    try:
        m = ctx.models
        admin = s.get(m.User, ctx.owner_id)
        vera = s.query(m.User).filter_by(username="vera").one()
        captured = []

        def _encode(claims, *a, **k):
            captured.append(dict(claims))
            return "jwt"

        monkeypatch.setattr(app_user_context.jwt, "encode", _encode, raising=False)
        row = type("Row", (), {"id": "attendly", "api_key_hash": "k"})()
        app_user_context.mint_user_context(s, row, admin, purpose="ui")
        app_user_context.mint_user_grant(row, admin)
        app_user_context.mint_user_context(s, row, vera, purpose="ui")
        assert [c["sub"] for c in captured] == ["0", "0", str(vera.id)]
        # Core finds the account again from what the app hands back, and
        # only under that name.
        assert owner.user_for_subject(s, "0").id == ctx.owner_id
        assert owner.user_for_subject(s, str(ctx.owner_id)) is None
        assert owner.user_for_subject(s, str(vera.id)).id == vera.id
        assert owner.user_for_subject(s, "x") is None
    finally:
        s.close()


def test_a_taken_username_is_answered_as_a_reserved_one(ctx):
    from fastapi import HTTPException

    from schemas import UserCreate
    from services.user_service import UserService

    s = ctx.Session()
    try:
        role_id = s.query(ctx.models.User).filter_by(username="vera").one().role_id
        answers = {}
        for name in ("admin", "root", "vera"):      # hidden, reserved, visible
            with pytest.raises(HTTPException) as e:
                UserService.create_user(s, UserCreate(
                    username=name, email=f"{name}@new.example", password="Aa1!aaaaaaaa",
                    is_active=True, role_id=role_id))
            answers[name] = e.value.detail
        assert len(set(answers.values())) == 1
        with pytest.raises(HTTPException) as e:
            UserService.create_user(s, UserCreate(
                username="newbie", email="owner@example.com", password="Aa1!aaaaaaaa",
                is_active=True, role_id=role_id))
        assert "already" not in e.value.detail
    finally:
        s.close()


def test_a_role_it_holds_is_anyone_elses_to_delete(ctx):
    from services import delegation
    from services.user_roles import release_superusers, users_holding

    s = ctx.Session()
    try:
        m = ctx.models
        night = m.Role(name="night")
        s.add(night)
        s.flush()
        root2 = s.query(m.User).filter_by(username="root2").one()
        root2.role_id = night.id
        s.add(m.UserExtraRole(user_id=ctx.owner_id, role_id=night.id))
        s.commit()
        assert users_holding(s, night.id) == 0
        # Nobody is named as holding it.
        holders = [u for u in delegation.role_holders(s, night) if not u.is_superuser]
        assert holders == []
        release_superusers(s, night.id)
        s.commit()
        assert s.query(m.UserExtraRole).filter_by(role_id=night.id).count() == 0
        admin_role = s.get(m.User, ctx.owner_id).role_id
        assert s.get(m.User, root2.id).role_id == admin_role
    finally:
        s.close()
