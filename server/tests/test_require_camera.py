# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""require_camera: the one per-camera check, per tier (RBAC plan P1-2)."""
from __future__ import annotations

import itertools
from datetime import UTC, datetime

import pytest
from fastapi import Depends, HTTPException

from core.permissions import RequireCamera
from services import camera_scope
from tests.test_api_tokens import env  # noqa: F401 - shared fixture


def _session(ctx):
    return ctx.Session()


def _setup(ctx):
    """User 'pat' (non-superuser) and one camera per combination of
    owner / can_view / can_manage / can_hear grants. Owning gives nothing
    by itself (P1-3): the combinations prove it."""
    m = ctx.models
    s = ctx.Session()
    role = s.query(m.Role).filter_by(name="viewer").one()
    pat = m.User(mfa_enabled=True, username="pat", email="pat@x", hashed_password="h",
                 is_active=True, is_superuser=False, role_id=role.id)
    s.add(pat)
    s.flush()
    combos = list(itertools.product((False, True), (None, False, True), (False, True),
                                    (None, False, True)))
    cams = {}
    for i, (own, view, manage, hear) in enumerate(combos):
        cid = 100 + i
        s.add(m.Camera(id=cid, name=f"c{cid}", ip_address=f"10.9.{i // 200}.{i % 200}",
                       rtsp_url=f"rtsp://x/{cid}", owner_id=pat.id if own else ctx.ids["admin"],
                       is_active=True))
        if view is not None:
            s.add(m.CameraPermission(user_id=pat.id, camera_id=cid, can_view=view,
                                     can_manage=manage, can_hear=hear))
        cams[cid] = (own, view, manage, hear)
    s.commit()
    return s, pat, cams


def test_view_and_manage_agree_with_the_scope_sets(env):  # noqa: F811
    s, pat, cams = _setup(env)
    try:
        for cid in cams:
            cam = s.get(env.models.Camera, cid)
            assert camera_scope.explain_camera(s, pat, cam, "view").allowed is \
                camera_scope.can_view_camera(s, pat, cid), cid
            assert camera_scope.explain_camera(s, pat, cam, "manage").allowed is \
                camera_scope.can_manage_camera(s, pat, cid), cid
    finally:
        s.close()


def test_hear_needs_view_and_no_audio_refusal(env):  # noqa: F811
    s, pat, cams = _setup(env)
    try:
        for cid, (_own, view, _manage, hear) in cams.items():
            cam = s.get(env.models.Camera, cid)
            # Owning gives nothing by itself (P1-3): only the grant counts.
            want = bool(view) and hear is not False
            assert camera_scope.explain_camera(s, pat, cam, "hear").allowed is want, cams[cid]
    finally:
        s.close()


def test_sources(env):  # noqa: F811
    s, pat, cams = _setup(env)
    try:
        admin = s.get(env.models.User, env.ids["admin"])
        owned = next(c for c, v in cams.items() if v[0] and v[1] is None)
        granted = next(c for c, v in cams.items() if not v[0] and v[1] and v[3] is False)
        cam = lambda c: s.get(env.models.Camera, c)  # noqa: E731
        assert camera_scope.explain_camera(s, admin, cam(owned)).source == "superuser"
        assert camera_scope.explain_camera(s, pat, cam(owned))[:2] == (False, "none")
        assert camera_scope.explain_camera(s, pat, cam(granted)).source == "grant"
        assert camera_scope.explain_camera(s, pat, cam(granted), "hear").source == "audio_off_for_user"
        with pytest.raises(ValueError):
            camera_scope.explain_camera(s, pat, cam(owned), "delete")
    finally:
        s.close()


def test_require_camera_404s_unknown_and_binned_unless_asked(env):  # noqa: F811
    s, pat, cams = _setup(env)
    try:
        seen = next(c for c, v in cams.items() if v[1])
        with pytest.raises(HTTPException) as e:
            camera_scope.require_camera(s, pat, 99999)
        assert e.value.status_code == 404
        s.get(env.models.Camera, seen).deleted_at = datetime.now(UTC)
        s.commit()
        with pytest.raises(HTTPException) as e:
            camera_scope.require_camera(s, pat, seen)
        assert e.value.status_code == 404
        assert camera_scope.require_camera(s, pat, seen, include_binned=True).id == seen
        # Owned but never granted: refused like any other camera.
        nothing = next(c for c, v in cams.items() if v[0] and v[1] is None)
        with pytest.raises(HTTPException) as e:
            camera_scope.require_camera(s, pat, nothing)
        assert e.value.status_code == 403
    finally:
        s.close()


def test_an_api_token_is_limited_to_its_allow_list(env):  # noqa: F811
    from types import SimpleNamespace

    s, pat, cams = _setup(env)
    try:
        seen = sorted(c for c, v in cams.items() if v[1])
        token = SimpleNamespace(user=pat, camera_ids=[seen[0]], token_id=1,
                                is_superuser=False)
        from services import api_tokens
        orig = api_tokens.is_token_principal
        api_tokens.is_token_principal = lambda p: p is token or orig(p)
        try:
            yes = camera_scope.explain_camera(s, token, s.get(env.models.Camera, seen[0]))
            no = camera_scope.explain_camera(s, token, s.get(env.models.Camera, seen[1]))
        finally:
            api_tokens.is_token_principal = orig
        assert yes.allowed and not no.allowed and no.source == "token_allow_list"
    finally:
        s.close()


def test_the_dependency_reads_the_path_parameter(env):  # noqa: F811
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.database import get_db

    s, _pat, cams = _setup(env)
    s.close()
    app = FastAPI()

    @app.get("/cam/{camera_id}")
    def read(camera=Depends(RequireCamera("manage"))):
        return {"id": camera.id}

    app.dependency_overrides.update(env.client.app.dependency_overrides)

    def _db():
        db = env.Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _db
    client = TestClient(app)
    managed = next(c for c, v in cams.items() if not v[0] and v[1] and v[2])
    viewed = next(c for c, v in cams.items() if not v[0] and v[1] and not v[2])
    assert client.get(f"/cam/{managed}", headers=env.jwt("pat")).json() == {"id": managed}
    assert client.get(f"/cam/{viewed}", headers=env.jwt("pat")).status_code == 403
    with pytest.raises(ValueError):
        RequireCamera("own")
