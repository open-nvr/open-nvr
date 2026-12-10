# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""An administrator's password or two-factor reset suspends the user's API
tokens (RBAC plan D17).

A reset says the account may be in the wrong hands, and an API token keeps
working without the password. So the reset suspends every live token of
that user: they stop working at once, stay listed with the reason, and
their owner, signed in with the new credentials, resumes the ones they
still want. Home Assistant breaks until then, which the token screen says.

Run with:
    cd server && pytest tests/test_api_token_suspension.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import _as, _mint, env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _mount


@pytest.fixture
def ctx(env, monkeypatch):  # noqa: F811 - the shared fixture
    _mount(env, "routers.users")
    import routers.users as users_router
    from services import mfa_service

    # The caller's own TOTP and the target's factors are other tests' business.
    monkeypatch.setattr(users_router, "_require_mfa_code", lambda *a, **k: None)
    monkeypatch.setattr(mfa_service, "reset_mfa", lambda db, target: {"factors": 0})
    return env


def _uid(ctx, name):
    s = ctx.Session()
    try:
        return s.query(ctx.models.User).filter_by(username=name).one().id
    finally:
        s.close()


def _signed_in(ctx, name):
    """A fresh sign-in: the reset bumped token_version, so the fixture's
    version-less JWT no longer counts (as it should)."""
    from core.auth import create_access_token

    s = ctx.Session()
    try:
        ver = s.query(ctx.models.User).filter_by(username=name).one().token_version or 0
    finally:
        s.close()
    return {"Authorization": f"Bearer {create_access_token({'sub': name, 'ver': ver})}"}


def _works(ctx, token) -> bool:
    return ctx.client.get("/api/v1/cameras/3", headers=_as(token)).status_code == 200


def _listed(ctx, who):
    return {t["name"]: t for t in ctx.client.get(
        "/api/v1/api-tokens", headers=_signed_in(ctx, who)).json()["tokens"]}


def test_an_admin_password_reset_suspends_the_users_tokens(ctx):
    tok = _mint(ctx, "vera", name="ha", scopes=["cameras.view"])["token"]
    keep = _mint(ctx, "admin", name="admins-own", scopes=["cameras.view"])["token"]
    assert _works(ctx, tok)
    r = ctx.client.put(f"/api/v1/users/{_uid(ctx, 'vera')}", json={"password": "N3w-passw0rd!x"},
                       headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text
    assert not _works(ctx, tok)
    assert _works(ctx, keep)                 # someone else's tokens are untouched
    row = _listed(ctx, "vera")["ha"]
    assert row["suspended_at"] and row["suspended_reason"] == "password_reset"
    assert row["revoked_at"] is None


def test_an_admin_mfa_reset_suspends_them_too(ctx):
    tok = _mint(ctx, "vera", name="ha", scopes=["cameras.view"])["token"]
    r = ctx.client.post(f"/api/v1/users/{_uid(ctx, 'vera')}/mfa/reset", headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text
    assert not _works(ctx, tok)
    assert _listed(ctx, "vera")["ha"]["suspended_reason"] == "mfa_reset"


def test_the_owner_resumes_a_token_and_it_works_again(ctx):
    out = _mint(ctx, "vera", name="ha", scopes=["cameras.view"])
    ctx.client.put(f"/api/v1/users/{_uid(ctx, 'vera')}", json={"password": "N3w-passw0rd!x"},
                   headers=ctx.jwt("admin"))
    # Not the administrator who reset it: only the owner, signed in again.
    assert ctx.client.post(f"/api/v1/api-tokens/{out['id']}/resume",
                           headers=ctx.jwt("admin")).status_code == 404
    r = ctx.client.post(f"/api/v1/api-tokens/{out['id']}/resume", headers=_signed_in(ctx, "vera"))
    assert r.status_code == 200, r.text
    assert r.json()["suspended_at"] is None
    assert _works(ctx, out["token"])
    s = ctx.Session()
    try:
        assert s.query(ctx.models.AuditLog).filter_by(action="api_token.resume").count() == 1
        assert s.query(ctx.models.AuditLog).filter_by(action="api_token.suspend").count() == 1
    finally:
        s.close()


def test_a_token_cannot_resume_itself(ctx):
    out = _mint(ctx, "vera", name="ha", scopes=["cameras.view"])
    ctx.client.put(f"/api/v1/users/{_uid(ctx, 'vera')}", json={"password": "N3w-passw0rd!x"},
                   headers=ctx.jwt("admin"))
    r = ctx.client.post(f"/api/v1/api-tokens/{out['id']}/resume", headers=_as(out["token"]))
    assert r.status_code == 401


def test_revoked_tokens_are_not_resumed(ctx):
    out = _mint(ctx, "vera", name="ha", scopes=["cameras.view"])
    ctx.client.delete(f"/api/v1/api-tokens/{out['id']}", headers=ctx.jwt("vera"))
    ctx.client.put(f"/api/v1/users/{_uid(ctx, 'vera')}", json={"password": "N3w-passw0rd!x"},
                   headers=ctx.jwt("admin"))
    assert _listed(ctx, "vera")["ha"]["suspended_at"] is None
    r = ctx.client.post(f"/api/v1/api-tokens/{out['id']}/resume", headers=_signed_in(ctx, "vera"))
    assert r.status_code == 409


def test_changing_other_fields_suspends_nothing(ctx):
    tok = _mint(ctx, "vera", name="ha", scopes=["cameras.view"])["token"]
    r = ctx.client.put(f"/api/v1/users/{_uid(ctx, 'vera')}", json={"first_name": "Vera"},
                       headers=ctx.jwt("admin"))
    assert r.status_code == 200, r.text
    assert _works(ctx, tok)
