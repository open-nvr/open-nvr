# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Per-user permission overrides: the rule and who may set them (#1154).

An override sets one permission for one user over their role: allow, deny,
or (no row) inherit. A deny beats the role's full_access; an allow on
full_access is refused; overrides on a superuser are refused; only a
superuser sets them. /users/me/permissions shows the result expanded and
never shows full_access next to a deny. A token is held to its owner's
overrides.

Run with:
    cd server && pytest tests/test_permission_overrides.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import _as, _mint, env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.users")
    _add_user(env, "wilma", ["full_access"], cameras=())
    _add_user(env, "plain", ["cameras.view"], cameras=())
    return env


def _user(s, ctx, name):
    return s.query(ctx.models.User).filter_by(username=name).one()


def _set(ctx, who, permission, allow, actor="admin"):
    from services.permission_overrides import set_override

    s = ctx.Session()
    try:
        return set_override(s, _user(s, ctx, actor), _user(s, ctx, who), permission, allow)
    finally:
        s.close()


def _holds(ctx, who, permission):
    from core.permissions import user_has_permission

    s = ctx.Session()
    try:
        return user_has_permission(_user(s, ctx, who), permission)
    finally:
        s.close()


def _shown(ctx, who):
    r = ctx.client.get("/api/v1/users/me/permissions", headers=ctx.jwt(who))
    assert r.status_code == 200, r.text
    return set(r.json()["permissions"])


# ── the rule ──────────────────────────────────────────────────────────


def test_inherit_allow_deny(ctx):
    assert not _holds(ctx, "plain", "live.view")             # inherit: the role
    _set(ctx, "plain", "live.view", True)
    assert _holds(ctx, "plain", "live.view")                 # allow over the role
    _set(ctx, "plain", "cameras.view", False)
    assert not _holds(ctx, "plain", "cameras.view")          # deny over the role
    _set(ctx, "plain", "cameras.view", None)
    assert _holds(ctx, "plain", "cameras.view")              # cleared: the role again
    assert _shown(ctx, "plain") == {"cameras.view", "live.view"}


def test_deny_beats_full_access_but_the_user_stays_an_administrator(ctx):
    _set(ctx, "wilma", "recordings.view", False)
    assert not _holds(ctx, "wilma", "recordings.view")
    assert _holds(ctx, "wilma", "live.view")
    assert _holds(ctx, "wilma", "full_access")


def test_me_never_shows_full_access_next_to_a_deny(ctx):
    assert "full_access" in _shown(ctx, "wilma")
    _set(ctx, "wilma", "recordings.view", False)
    shown = _shown(ctx, "wilma")
    assert "full_access" not in shown and "recordings.view" not in shown
    assert "live.view" in shown and "cameras.manage" in shown


def test_a_deny_on_full_access_removes_the_wildcard(ctx):
    _set(ctx, "wilma", "full_access", False)
    assert not _holds(ctx, "wilma", "full_access")
    assert not _holds(ctx, "wilma", "live.view")
    assert _shown(ctx, "wilma") == set()


def test_admin_checks_honour_a_deny(ctx):
    # Administrators keep their wildcard, so each admin-only check also asks
    # for its own permission, which a deny can take away.
    from routers.workflows import _is_admin
    from services.camera_audio import is_audio_admin

    s = ctx.Session()
    try:
        s.add(ctx.models.Permission(name="workflows.approve", description="x"))
        s.commit()
        wilma = _user(s, ctx, "wilma")
        assert _is_admin(wilma) and is_audio_admin(wilma)
    finally:
        s.close()
    _set(ctx, "wilma", "workflows.approve", False)
    _set(ctx, "wilma", "cameras.manage", False)
    s = ctx.Session()
    try:
        wilma = _user(s, ctx, "wilma")
        assert not _is_admin(wilma) and not is_audio_admin(wilma)
        plain = _user(s, ctx, "plain")
        assert not _is_admin(plain) and not is_audio_admin(plain)
    finally:
        s.close()


# ── who may set what ──────────────────────────────────────────────────


def test_allow_on_full_access_is_refused(ctx):
    from services.permission_overrides import OverrideRefusedError

    with pytest.raises(OverrideRefusedError, match="administrator role"):
        _set(ctx, "plain", "full_access", True)
    assert not _holds(ctx, "plain", "live.view")


def test_overrides_on_a_superuser_are_refused(ctx):
    """The system administrator's own permissions are locked, to itself too
    (services.owner); the refusal does not say "superuser"."""
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as e:
        _set(ctx, "admin", "live.view", False)
    assert e.value.status_code == 403 and "system administrator" in e.value.detail


def test_administrators_set_overrides_but_never_on_themselves(ctx):
    """full_access makes an administrator (single-superuser plan, S4)."""
    from services.permission_overrides import OverrideRefusedError

    _set(ctx, "plain", "live.view", True, actor="wilma")       # full_access: allowed
    with pytest.raises(OverrideRefusedError) as e:
        _set(ctx, "wilma", "live.view", False, actor="wilma")  # never on yourself
    assert e.value.status_code == 403
    with pytest.raises(OverrideRefusedError):
        _set(ctx, "plain", "live.view", True, actor="plain")   # nor anyone else


def test_unknown_permission_is_refused(ctx):
    from services.permission_overrides import OverrideRefusedError

    with pytest.raises(OverrideRefusedError) as e:
        _set(ctx, "plain", "no.such", True)
    assert e.value.status_code == 404


def test_changes_are_audited_with_before_and_after(ctx, monkeypatch):
    from services import audit_service

    rows = []
    monkeypatch.setattr(audit_service, "audit_request",
                        lambda db, request, **kw: rows.append(kw))
    _set(ctx, "plain", "live.view", True)
    _set(ctx, "plain", "live.view", False)
    _set(ctx, "plain", "live.view", None)
    _set(ctx, "plain", "live.view", None)                 # no change: no row
    assert [(r["action"], r["details"]["before"], r["details"]["after"]) for r in rows] == [
        ("user.permission_override.set", "inherit", "allow"),
        ("user.permission_override.set", "allow", "deny"),
        ("user.permission_override.clear", "deny", "inherit"),
    ]


def test_deleting_the_user_drops_their_overrides(ctx):
    _set(ctx, "plain", "live.view", True)
    s = ctx.Session()
    try:
        s.delete(_user(s, ctx, "plain"))
        s.commit()
        assert s.query(ctx.models.UserPermissionOverride).count() == 0
    finally:
        s.close()


# ── tokens ────────────────────────────────────────────────────────────


def test_a_deny_narrows_the_owners_token(ctx):
    tok = _mint(ctx, who="vera", scopes=["settings.view"])["token"]
    assert ctx.client.get("/api/v1/system/info", headers=_as(tok)).status_code == 200
    _set(ctx, "vera", "settings.view", False)
    assert ctx.client.get("/api/v1/system/info", headers=_as(tok)).status_code == 403
    _set(ctx, "vera", "settings.view", None)
    assert ctx.client.get("/api/v1/system/info", headers=_as(tok)).status_code == 200


def test_me_permissions_names_the_cameras_the_user_manages(ctx):
    """The dashboard shows per-camera actions (delete a detection result)
    by the server's per-camera manage rule, not by superuser."""
    def _managed(who):
        r = ctx.client.get("/api/v1/users/me/permissions", headers=ctx.jwt(who))
        assert r.status_code == 200, r.text
        return r.json()["manageable_camera_ids"]

    assert _managed("admin") is None          # a superuser: every camera
    assert _managed("plain") == []
    s = ctx.Session()
    try:
        plain = _user(s, ctx, "plain")
        s.add(ctx.models.CameraPermission(user_id=plain.id, camera_id=3, can_view=True, can_manage=True))
        s.add(ctx.models.CameraPermission(user_id=plain.id, camera_id=2, can_view=True, can_manage=False))
        s.commit()
    finally:
        s.close()
    assert _managed("plain") == [3]
