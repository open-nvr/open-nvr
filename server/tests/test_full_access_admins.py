# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Administrators: full_access holders do what only superusers could.

docs/design/single-superuser-plan.md, step S4. Anyone whose roles give
``full_access`` passes every superuser-only route but the mail settings,
and administers every other account whether delegated administration is
on or not. They manage each other (D2), never themselves nor the system
administrator. Their cameras stay the ones they are granted (D5). API
tokens are never administrators.

Run with:
    cd server && pytest tests/test_full_access_admins.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import _as, _mint, env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.users", "routers.auth_settings", "routers.password_policy",
           "routers.camera_groups", "routers.security", "routers.mediamtx_admin")
    env.ada_role = _add_user(env, "ada", ["full_access"], cameras=())
    _add_user(env, "abe", ["full_access"], cameras=())
    m = env.models
    s = env.Session()
    try:
        env.uid = {u.username: u.id for u in s.query(m.User).all()}
        # ada manages camera 1 only; cameras 2 and 3 are not hers (D5).
        s.add(m.CameraPermission(user_id=env.uid["ada"], camera_id=1, can_view=True,
                                 can_manage=True))
        s.commit()
    finally:
        s.close()
    return env


def _r(ctx, who, method, path, body=None, headers=None):
    kwargs = {"json": body} if body is not None else {}
    return getattr(ctx.client, method)(path, headers=headers or ctx.jwt(who), **kwargs)


def test_a_full_access_holder_reaches_superuser_only_routes(ctx):
    assert _r(ctx, "ada", "get", "/api/v1/system/monitoring-settings").status_code == 200
    assert _r(ctx, "ada", "get", "/api/v1/password-policy/").status_code == 200
    assert _r(ctx, "ada", "get", "/api/v1/auth-settings/oidc").status_code == 200
    # Someone without full_access still does not.
    assert _r(ctx, "vera", "get", "/api/v1/system/monitoring-settings").status_code == 403


def test_mail_settings_stay_the_system_administrators(ctx):
    assert _r(ctx, "ada", "get", "/api/v1/auth-settings/mail").status_code == 403
    assert _r(ctx, "ada", "put", "/api/v1/auth-settings/mail", {"host": "evil"}).status_code == 403
    assert _r(ctx, "admin", "get", "/api/v1/auth-settings/mail").status_code == 200


def test_single_sign_on_cannot_be_made_to_mint_superusers(ctx):
    r = _r(ctx, "ada", "put", "/api/v1/auth-settings/oidc", {"superuser_values": ["root"]})
    assert r.status_code == 403
    # The rest of the single sign-on settings are an administrator's.
    assert _r(ctx, "ada", "put", "/api/v1/auth-settings/oidc",
              {"button_label": "Company sign-in"}).status_code == 200
    assert _r(ctx, "admin", "put", "/api/v1/auth-settings/oidc",
              {"superuser_values": ["root"]}).status_code == 200


def test_administrators_manage_each_other_whatever_the_switch(ctx):
    # Delegated administration is off (the default): ada still lists users
    # and edits abe, another administrator.
    names = {u["username"] for u in _r(ctx, "ada", "get", "/api/v1/users/").json()["users"]}
    assert {"ada", "abe", "vera"} <= names and "admin" not in names
    r = _r(ctx, "ada", "put", f"/api/v1/users/{ctx.uid['abe']}", {"first_name": "Abe"})
    assert r.status_code == 200, r.text
    # Never themselves, never the system administrator.
    r = _r(ctx, "ada", "put", f"/api/v1/users/{ctx.uid['ada']}", {"role_id": 1})
    assert r.status_code == 403
    r = _r(ctx, "ada", "put", f"/api/v1/users/{ctx.uid['ada']}/permission-overrides",
           {"live.view": "deny"})
    assert r.status_code == 403
    r = _r(ctx, "ada", "put", f"/api/v1/users/{ctx.uid['admin']}", {"first_name": "x"})
    assert r.status_code == 404


def test_only_the_system_administrator_makes_superusers(ctx):
    r = _r(ctx, "ada", "put", f"/api/v1/users/{ctx.uid['abe']}", {"is_superuser": True})
    assert r.status_code == 403
    r = _r(ctx, "ada", "post", "/api/v1/users/",
           {"username": "sam", "email": "sam@example.com", "password": "Str0ng!Passw0rd#",
            "role_id": 1, "is_superuser": True})
    assert r.status_code == 403


def test_no_camera_group_for_yourself(ctx):
    groups = _r(ctx, "ada", "get", "/api/v1/camera-groups/").json()["groups"]
    gid = groups[0]["id"]
    r = _r(ctx, "ada", "put", f"/api/v1/camera-groups/access/users/{ctx.uid['ada']}",
           {"groups": [{"group_id": gid, "view": True}]})
    assert r.status_code == 403
    r = _r(ctx, "ada", "put", f"/api/v1/camera-groups/{gid}/users/{ctx.uid['ada']}",
           {"view": True})
    assert r.status_code == 403


def test_a_deny_on_full_access_is_no_administrator(ctx):
    from services import owner

    m = ctx.models
    s = ctx.Session()
    try:
        ada = s.get(m.User, ctx.uid["ada"])
        assert owner.is_admin(ada)
        perm = s.query(m.Permission).filter_by(name="full_access").one()
        s.add(m.UserPermissionOverride(user_id=ada.id, permission_id=perm.id, allow=False))
        s.commit()
        s.expire_all()
        assert not owner.is_admin(s.get(m.User, ctx.uid["ada"]))
    finally:
        s.close()


def test_an_api_token_is_never_an_administrator(ctx):
    tok = _mint(ctx, "admin")["token"]
    r = ctx.client.get("/api/v1/system/monitoring-settings", headers=_as(tok))
    assert r.status_code in (401, 403)


def test_the_admins_mfa_policy_covers_full_access_holders(ctx):
    from unittest import mock

    from services import mfa_policy

    m = ctx.models
    s = ctx.Session()
    try:
        with mock.patch.object(mfa_policy, "get_policy", return_value="admins"):
            assert mfa_policy.mfa_required_for(s, s.get(m.User, ctx.uid["ada"])) is True
            assert mfa_policy.mfa_required_for(s, s.get(m.User, ctx.uid["vera"])) is False
    finally:
        s.close()

def test_the_generic_settings_route_is_no_way_around(ctx):
    """Mail and single sign-on are stored as security settings too."""
    for key in ("mail.smtp", "auth.oidc"):
        path = f"/api/v1/security/settings/{key}"
        assert _r(ctx, "ada", "get", path).status_code == 403, key
        r = _r(ctx, "ada", "put", path, {"key": key, "value": {"host": "evil"}})
        assert r.status_code == 403, key
    # Other keys stay an administrator's.
    assert _r(ctx, "ada", "get", "/api/v1/security/settings/some.key").status_code == 200


# ── full access adds no cameras (D5), whatever the route ───────────────


def _all_group(ctx):
    groups = _r(ctx, "admin", "get", "/api/v1/camera-groups/").json()["groups"]
    return next(g["id"] for g in groups if g.get("key") == "all" or g["name"] == "All cameras")


def test_an_administrator_groups_and_gives_only_cameras_it_manages(ctx):
    body = _r(ctx, "ada", "get", "/api/v1/camera-groups/").json()
    assert [c["id"] for c in body["cameras"]] == [1]
    assert _r(ctx, "ada", "post", "/api/v1/camera-groups/",
              {"name": "Wide", "camera_ids": [1, 2]}).status_code == 403
    assert _r(ctx, "ada", "post", "/api/v1/camera-groups/",
              {"name": "Mine", "camera_ids": [1]}).status_code == 201
    # Not through a role it holds, nor by giving everyone the All group.
    everything = _all_group(ctx)
    tiers = {"view": True, "manage": True, "hear": False}
    r = _r(ctx, "ada", "put", f"/api/v1/camera-groups/{everything}/roles/{ctx.ada_role}", tiers)
    assert r.status_code == 403
    r = _r(ctx, "ada", "put", f"/api/v1/camera-groups/access/roles/{ctx.ada_role}",
           {"groups": [{"group_id": everything, **tiers}], "cameras": []})
    assert r.status_code == 403
    r = _r(ctx, "ada", "put", f"/api/v1/camera-groups/access/roles/{ctx.ada_role}",
           {"groups": [], "cameras": [{"camera_id": 2, **tiers}]})
    assert r.status_code == 403
    r = _r(ctx, "ada", "put", f"/api/v1/camera-groups/{everything}/users/{ctx.uid['abe']}", tiers)
    assert r.status_code == 403
    # The system administrator reaches every camera.
    r = _r(ctx, "admin", "put", f"/api/v1/camera-groups/{everything}/users/{ctx.uid['abe']}", tiers)
    assert r.status_code == 200, r.text


def test_an_administrator_keeps_cameras_it_cannot_see_in_a_group(ctx):
    gid = _r(ctx, "admin", "post", "/api/v1/camera-groups/",
             {"name": "Shared", "camera_ids": [1, 2]}).json()["id"]
    # Its editor shows camera 1 only: saving [1] leaves camera 2 in.
    r = _r(ctx, "ada", "put", f"/api/v1/camera-groups/{gid}", {"camera_ids": [1]})
    assert r.status_code == 200, r.text
    groups = _r(ctx, "admin", "get", "/api/v1/camera-groups/").json()["groups"]
    shared = next(g for g in groups if g["id"] == gid)
    ids = shared.get("camera_ids") or [c["id"] for c in shared.get("cameras", [])]
    assert sorted(ids) == [1, 2]
    assert _r(ctx, "ada", "post", f"/api/v1/camera-groups/{gid}/cameras",
              {"camera_ids": [3]}).status_code == 403
    assert _r(ctx, "ada", "delete", f"/api/v1/camera-groups/{gid}").status_code == 403


def test_an_administrator_acts_on_media_only_for_cameras_it_manages(ctx):
    for path in ("/api/v1/mediamtx/admin/recordings/2/seg.mp4",
                 "/api/v1/mediamtx/admin/paths/2",
                 "/api/v1/mediamtx/admin/recordings/list"):
        assert _r(ctx, "ada", "get", path).status_code == 403, path
    r = _r(ctx, "ada", "post", "/api/v1/mediamtx/admin/recordings/disable/2")
    assert r.status_code == 403


def test_while_sign_on_makes_superusers_its_provider_is_the_system_administrators(ctx):
    assert _r(ctx, "admin", "put", "/api/v1/auth-settings/oidc",
              {"superuser_values": ["nvr-root"]}).status_code == 200
    for body in ({"issuer": "https://idp.attacker.example"}, {"client_id": "x"},
                 {"client_secret": "y"}, {"role_claim": "roles"},
                 {"auto_create": not _r(ctx, "admin", "get", "/api/v1/auth-settings/oidc").json()
                  .get("auto_create", False)}):
        r = _r(ctx, "ada", "put", "/api/v1/auth-settings/oidc", body)
        assert r.status_code == 403, (body, r.text)
    # The rest stays an administrator's, and the secret read back is "keep".
    assert _r(ctx, "ada", "put", "/api/v1/auth-settings/oidc",
              {"button_label": "Company", "client_secret": ""}).status_code == 200
    assert _r(ctx, "admin", "put", "/api/v1/auth-settings/oidc",
              {"issuer": "https://idp.example"}).status_code == 200

