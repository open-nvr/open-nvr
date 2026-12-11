# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""cameras.view for people (RBAC plan P3).

Listing and reading cameras (still only the ones a person is granted) took
no permission: ``cameras.view`` gated a single recordings route. People now
need it to list cameras and read their details, configuration, zones,
masks, detection settings and device settings. The upgrade gives it to
every role holding ``live.view``, ``recordings.view`` or ``alerts.view``.
API tokens keep the scopes TOKEN_ROUTES names.

Run with:
    cd server && pytest tests/test_cameras_view_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import _as, _mint, env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.cameras", "routers.camera_config", "routers.zones", "routers.masks",
           "routers.detection_settings", "routers.evidence_escalation")
    _add_user(env, "seer", ["cameras.view", "live.view"], cameras=(3,))
    _add_user(env, "blind", ["live.view"], cameras=(3,))
    return env


READS = ("/api/v1/cameras/", "/api/v1/cameras/3", "/api/v1/cameras/locations",
         "/api/v1/camera-config/3", "/api/v1/cameras/3/zones", "/api/v1/cameras/3/masks",
         "/api/v1/cameras/3/detection-settings", "/api/v1/cameras/3/escalation")


@pytest.mark.parametrize("path", READS)
def test_people_need_cameras_view(ctx, path):
    assert ctx.client.get(path, headers=ctx.jwt("blind")).status_code == 403, path
    assert ctx.client.get(path, headers=ctx.jwt("seer")).status_code != 403, path


def test_grants_still_decide_which_cameras(ctx):
    ids = [c["id"] for c in ctx.client.get("/api/v1/cameras/", headers=ctx.jwt("seer")).json()["cameras"]]
    assert ids == [3]
    assert ctx.client.get("/api/v1/cameras/1", headers=ctx.jwt("seer")).status_code in (403, 404)


def test_tokens_keep_their_own_scopes(ctx):
    tok = _mint(ctx, scopes=["cameras.view"])["token"]
    assert ctx.client.get("/api/v1/cameras/", headers=_as(tok)).status_code == 200


def test_the_upgrade_keeps_cameras_for_watchers_players_alarm_desks_and_managers():
    from services.enforcement_migrations import MIGRATIONS

    m = {m.id: m for m in MIGRATIONS}["p3-cameras-view"]
    assert m.permission == "cameras.view"
    assert set(m.sources) == {"live.view", "recordings.view", "alerts.view", "cameras.manage"}
    assert not m.strip and not m.announce
