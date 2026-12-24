# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Per-camera detection settings: a camera's overrides of the pipeline's
global knobs.

* the record is validated and stored compactly (only the fields that are
  set); an empty body clears every override; junk in the column reads as
  "no overrides";
* seeing needs the camera, changing needs cameras.manage and the camera;
  everything is audited; a token may only read;
* the camera-agent sources listing carries the record as ``detection``.
"""

from __future__ import annotations

import pytest

from services import detection_settings as ds
from tests.test_api_tokens import _as, _mint, env  # noqa: F401 - shared fixture

URL = "/api/v1/cameras/{cam}/detection-settings"


def _put(env, cam=1, who="admin", **body):  # noqa: F811
    return env.client.put(URL.format(cam=cam), headers=env.jwt(who), json=body)


# ── the record ───────────────────────────────────────────────────────


def test_only_set_fields_are_stored_and_an_empty_body_clears(env):  # noqa: F811
    A = env.jwt("admin")
    assert env.client.get(URL.format(cam=1), headers=A).json() == {"camera_id": 1, "detection": {}}
    r = _put(env, fps=5, motion_threshold=40, min_spawn_score=0.6,
             object_filters={"Person": {"min_area": 0.002, "min_score": None},
                             "car": {}})                     # an empty filter is dropped
    assert r.status_code == 200, r.text
    assert r.json()["detection"] == {
        "fps": 5, "motion_threshold": 40, "min_spawn_score": 0.6,
        "object_filters": {"person": {"min_area": 0.002}},
    }
    s = env.Session()
    stored = s.get(env.models.Camera, 1).detection_settings
    s.close()
    assert stored == r.json()["detection"], "compact on disk, no nulls"
    # The whole record is replaced, not merged.
    assert _put(env, stationary_interval=0).json()["detection"] == {"stationary_interval": 0}
    assert _put(env).json()["detection"] == {}
    s = env.Session()
    assert s.get(env.models.Camera, 1).detection_settings is None
    actions = [a for (a,) in s.query(env.models.AuditLog.action)
               .filter(env.models.AuditLog.action == "camera.detection_settings").all()]
    s.close()
    assert len(actions) == 3


@pytest.mark.parametrize("body", [
    {"fps": 0}, {"fps": 31}, {"motion_threshold": 256}, {"min_spawn_score": 1.5},
    {"stationary_interval": -1}, {"unknown": 1},
    {"object_filters": {"<b>": {"min_area": 0.1}}},
    {"object_filters": {"car": {"min_area": 0.5, "max_area": 0.1}}},
    {"object_filters": {"car": {"min_ratio": 3, "max_ratio": 1}}},
    {"object_filters": {"car": {"bogus": 1}}},
])
def test_bad_bodies_are_422(env, body):  # noqa: F811
    assert _put(env, **body).status_code == 422


def test_junk_in_the_column_reads_as_no_overrides():
    assert ds.normalize(None) == {} and ds.normalize("x") == {} and ds.normalize({}) == {}
    assert ds.normalize({"fps": 99}) == {}
    assert ds.normalize({"fps": 4, "object_filters": {"dog": {"max_area": 0.3}}}) == {
        "fps": 4, "object_filters": {"dog": {"max_area": 0.3}}}


# ── who ──────────────────────────────────────────────────────────────


def test_who_may_see_and_change(env):  # noqa: F811
    V = env.jwt("vera")  # sees camera 3 only, has no cameras.manage
    assert env.client.get(URL.format(cam=1), headers=V).status_code == 404
    assert env.client.get(URL.format(cam=3), headers=V).status_code == 200
    assert _put(env, cam=3, who="vera", fps=3).status_code == 403


def test_a_token_reads_on_its_cameras_and_never_writes(env):  # noqa: F811
    tok = _mint(env, scopes=["cameras.view", "cameras.manage"], camera_ids=[1])["token"]
    assert env.client.get(URL.format(cam=1), headers=_as(tok)).status_code == 200
    assert env.client.get(URL.format(cam=2), headers=_as(tok)).status_code == 403
    assert env.client.put(URL.format(cam=1), headers=_as(tok), json={"fps": 3}).status_code == 403


# ── the sources listing ──────────────────────────────────────────────


def test_sources_listing_carries_the_record(env, monkeypatch):  # noqa: F811
    from routers import internal_camera_agent as ica

    monkeypatch.setattr(ica, "_mint_mediamtx_jwt", lambda *a, **k: None)
    _put(env, fps=3, motion_enabled=False, keep_boxes=False,
         object_filters={"person": {"min_area": 0.001, "max_ratio": 1.5}})
    s = env.Session()
    try:
        body = ica.list_camera_agent_sources(principal=None, db=s, x_detect_hwaccel=None)
    finally:
        s.close()
    cams = {c["open_nvr_camera_id"]: c for c in body["cameras"]}
    assert cams["1"]["detection"] == {
        "fps": 3, "motion_enabled": False,
        "object_filters": {"person": {"min_area": 0.001, "max_ratio": 1.5}},
    }
    assert cams["2"]["detection"] == {}
    # keep_boxes is core's own: the pipeline never sees it, so switching it
    # is not a spec change that would restart the camera's worker.
    assert "keep_boxes" not in cams["1"]["detection"]


def test_keeping_boxes_is_a_per_camera_opt_out_that_refreshes_the_writer(env, monkeypatch):  # noqa: F811
    from services import track_history

    calls = []
    monkeypatch.setattr(track_history, "invalidate_policy", lambda: calls.append(1))
    r = _put(env, keep_boxes=False)
    assert r.status_code == 200 and r.json()["detection"] == {"keep_boxes": False}
    assert calls == [1], "the writer re-reads the policy at once"
    _put(env, keep_boxes=False, fps=4)   # keep_boxes unchanged: no refresh needed
    assert calls == [1]
    assert _put(env).json()["detection"] == {}
    assert calls == [1, 1]
    # What the writer reads back: the site switch from Settings → Recording
    # (default on) and the cameras that opted out.
    _put(env, cam=2, keep_boxes=False)
    s = env.Session()
    try:
        assert track_history.load_policy(s) == (True, frozenset({2}))
        A = env.jwt("admin")
        body = env.client.get("/api/v1/recordings/retention", headers=A).json()
        assert body["keep_detection_boxes"] is True and body["detection_boxes_allowed"] is True
        body["keep_detection_boxes"] = False
        body.pop("effective_min_free_space_gb", None)
        body.pop("detection_boxes_allowed", None)
        r = env.client.put("/api/v1/recordings/retention", headers=A, json=body)
        assert r.status_code == 200 and r.json()["keep_detection_boxes"] is False
        s.expire_all()
        assert track_history.load_policy(s) == (False, frozenset({2}))
    finally:
        s.close()


def test_a_camera_may_choose_its_own_detection_model(env):  # noqa: F811
    """Stored like any other override and handed to the pipeline; ``auto``
    is for the whole fleet and is not a per-camera choice."""
    from services import detection_settings as ds

    r = _put(env, profile="fast", fps=5)
    assert r.status_code == 200 and r.json()["detection"] == {"fps": 5, "profile": "fast"}
    assert ds.for_pipeline({"profile": "fast", "keep_boxes": False}) == {"profile": "fast"}
    for bad in ("auto", "manual", "turbo", ""):
        assert _put(env, profile=bad).status_code == 422, bad
    assert _put(env, profile=None).json()["detection"] == {}
    # A value this version does not know, left in the column by another one,
    # reads as no overrides and never reaches the pipeline.
    assert ds.for_pipeline({"profile": "turbo"}) == {}


def test_a_camera_that_looks_down_may_choose_the_aerial_model(env):  # noqa: F811
    """``aerial`` is a camera's own choice only (a drone among fixed cameras),
    passed to the pipeline like the others."""
    from services import detection_settings as ds

    r = _put(env, profile="aerial")
    assert r.status_code == 200 and r.json()["detection"] == {"profile": "aerial"}
    assert ds.for_pipeline({"profile": "aerial"}) == {"profile": "aerial"}
    r = _put(env, profile="aerial-yolox")
    assert r.status_code == 200 and r.json()["detection"] == {"profile": "aerial-yolox"}
    # ... and an underwater vehicle's camera the seabed model.
    r = _put(env, profile="seabed")
    assert r.status_code == 200 and r.json()["detection"] == {"profile": "seabed"}
    assert ds.for_pipeline({"profile": "seabed"}) == {"profile": "seabed"}
    # ... and a camera over a swimming pool the pool model.
    r = _put(env, profile="pool")
    assert r.status_code == 200 and r.json()["detection"] == {"profile": "pool"}
    assert ds.for_pipeline({"profile": "pool"}) == {"profile": "pool"}
    # ... and a camera under the water of a pool the model that names what a person there is doing.
    r = _put(env, profile="pool-underwater")
    assert r.status_code == 200 and r.json()["detection"] == {"profile": "pool-underwater"}
    assert ds.for_pipeline({"profile": "pool-underwater"}) == {"profile": "pool-underwater"}
    # ... and any pool camera the model that names a person swimming or in distress.
    r = _put(env, profile="pool-distress")
    assert r.status_code == 200 and r.json()["detection"] == {"profile": "pool-distress"}
    assert ds.for_pipeline({"profile": "pool-distress"}) == {"profile": "pool-distress"}
