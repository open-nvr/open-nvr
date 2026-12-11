# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Two-person approval for footage export and deletion (RBAC P6-5).

Off by default: nothing changes. On: asking for the action records a
request and refuses; a second person holding recordings.approve (who can
see the camera, and is not the requester) approves; the requester then
does exactly that action once, within the window.

From the shared fixture: admin (superuser), vera (viewer role with
recordings.view; granted camera 3), cameras 1-3.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.test_api_tokens import (
    _as,
    _mint,
    env,  # noqa: F401 - shared fixture
)
from tests.test_live_view_enforced import _add_user, _mount

_T0 = "2026-12-01T10:00:00Z"


@pytest.fixture(autouse=True)
def _feature_on(monkeypatch):
    # Hidden by default (footage_approval.available); these tests are about
    # how it behaves when a site turns it on.
    monkeypatch.setenv("OPENNVR_FOOTAGE_APPROVAL", "1")


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.footage_requests", "routers.recordings", "routers.mediamtx_admin")
    _add_user(env, "ama", ["recordings.view", "recordings.export", "recordings.approve", "cameras.view"],
              cameras=(3,))
    _add_user(env, "amy", ["recordings.approve"], cameras=())
    return env


def _export(ctx, who="vera", start=_T0, duration=10, headers=None):
    return ctx.client.post("/api/v1/recordings/export/ticket",
                           params={"camera_id": 3, "start": start, "duration": duration},
                           headers=headers or ctx.jwt(who))


def _policy(ctx, export=False, delete=False, who="admin"):
    return ctx.client.put("/api/v1/footage-requests/policy",
                          json={"export": export, "delete": delete}, headers=ctx.jwt(who))


def _listing(ctx, who):
    r = ctx.client.get("/api/v1/footage-requests", headers=ctx.jwt(who))
    assert r.status_code == 200, r.text
    return r.json()


def test_off_by_default_nothing_changes(ctx):
    assert _listing(ctx, "vera")["policy"] == {"export": False, "delete": False}
    assert _export(ctx).status_code == 200


def test_an_export_waits_for_a_second_person_and_is_used_once(ctx):
    assert _policy(ctx, export=True).status_code == 200
    r = _export(ctx)
    assert r.status_code == 409, r.text
    rid = int(r.headers["X-Footage-Request"])
    # Asking again reuses the same request.
    again = _export(ctx)
    assert again.status_code == 409 and int(again.headers["X-Footage-Request"]) == rid
    assert [q["id"] for q in _listing(ctx, "ama")["to_decide"]] == [rid]
    assert _listing(ctx, "vera")["mine"][0]["state"] == "pending"
    r = ctx.client.post(f"/api/v1/footage-requests/{rid}/approve", json={"note": "case 41"},
                        headers=ctx.jwt("ama"))
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "approved" and r.json()["use_by"]
    # A different clip is not what was approved.
    assert _export(ctx, duration=20).status_code == 409
    ok = _export(ctx)
    assert ok.status_code == 200, ok.text
    assert "download_url" in ok.json()
    # Single use: the next one asks again.
    assert _export(ctx).status_code == 409
    from models import AuditLog

    s = ctx.Session()
    try:
        actions = {a.action for a in s.query(AuditLog).all()}
    finally:
        s.close()
    assert {"footage_request.create", "footage_request.approve", "footage_request.use",
            "footage_request.policy"} <= actions


def test_nobody_approves_their_own_and_approvers_need_the_camera(ctx):
    _policy(ctx, export=True)
    rid = int(_export(ctx, who="ama").headers["X-Footage-Request"])
    assert ctx.client.post(f"/api/v1/footage-requests/{rid}/approve",
                           headers=ctx.jwt("ama")).status_code == 403
    # amy holds recordings.approve but cannot see camera 3.
    assert _listing(ctx, "amy")["to_decide"] == []
    assert ctx.client.post(f"/api/v1/footage-requests/{rid}/approve",
                           headers=ctx.jwt("amy")).status_code == 403
    # vera lacks recordings.approve.
    assert ctx.client.post(f"/api/v1/footage-requests/{rid}/approve",
                           headers=ctx.jwt("vera")).status_code == 403
    # A superuser is a second person too.
    assert ctx.client.post(f"/api/v1/footage-requests/{rid}/deny",
                           headers=ctx.jwt("admin")).status_code == 200
    assert _export(ctx, who="ama").status_code == 409          # denied: a fresh request


def test_an_approval_not_used_in_time_expires(ctx):
    from models import FootageRequest

    _policy(ctx, export=True)
    rid = int(_export(ctx).headers["X-Footage-Request"])
    ctx.client.post(f"/api/v1/footage-requests/{rid}/approve", headers=ctx.jwt("ama"))
    s = ctx.Session()
    try:
        row = s.get(FootageRequest, rid)
        row.use_by = datetime.now(UTC) - timedelta(minutes=1)
        s.commit()
    finally:
        s.close()
    assert _export(ctx).status_code == 409
    states = {q["id"]: q["state"] for q in _listing(ctx, "vera")["mine"]}
    assert states[rid] == "expired"


def test_only_superusers_set_the_policy_and_tokens_cannot_ask(ctx):
    assert _policy(ctx, export=True, who="ama").status_code == 403
    tok = _mint(ctx)["token"]
    assert _export(ctx, headers=_as(tok)).status_code == 200      # policy still off
    _policy(ctx, export=True)
    r = _export(ctx, headers=_as(tok))
    assert r.status_code == 403 and "API token" in r.text


def test_deleting_a_segment_waits_when_deletion_is_covered(ctx):
    _policy(ctx, export=True)                                     # deletion not covered
    _policy(ctx, delete=True)
    r = ctx.client.delete("/api/v1/mediamtx/admin/recordings/3/seg-1.mp4",
                          headers=ctx.jwt("admin"))
    assert r.status_code == 409, r.text
    assert _listing(ctx, "admin")["mine"][0]["kind"] == "delete_segment"
    assert _export(ctx).status_code == 200                       # export no longer covered



def test_hidden_feature_never_holds_footage(ctx, monkeypatch):
    """Without OPENNVR_FOOTAGE_APPROVAL the stored switches are ignored: with
    the policy on, an export still goes straight through and leaves no
    request behind."""
    assert _policy(ctx, export=True, delete=True).status_code == 200
    monkeypatch.delenv("OPENNVR_FOOTAGE_APPROVAL")
    assert _export(ctx).status_code == 200
    assert _export(ctx, who="ama").status_code == 200
    monkeypatch.setenv("OPENNVR_FOOTAGE_APPROVAL", "1")
    assert _export(ctx).status_code == 409                       # back on: held again
