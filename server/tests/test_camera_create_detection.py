# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""A camera can be added with object detection off (issue #1437).

The Add Camera dialog asks; the real create service must store the answer,
and a client that does not say keeps the old behaviour: detection on.
(test_camera_io.py covers the import and bulk-add paths with a stubbed
create; this runs the real CameraService.create_camera.)

Run with:
    cd server && pytest tests/test_camera_create_detection.py -v
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_camera_owner_grants import ctx  # noqa: F401 - shared fixture


def _create(ctx, monkeypatch, **extra):  # noqa: F811 - the fixture, passed on
    import services.camera_identity as ci
    from schemas import CameraCreate
    from services.camera_service import CameraService
    from services.mediamtx_admin_service import MediaMtxAdminService

    async def _no_push(**_kw):
        raise RuntimeError("no media server in this test")

    monkeypatch.setattr(MediaMtxAdminService, "push_rtsp_stream", staticmethod(_no_push))
    monkeypatch.setattr(ci, "protect_camera_dir", lambda *a, **k: None)
    s = ctx.Session()
    try:
        owner = s.query(ctx.models.User).filter_by(username="otto").one().id
        cam = asyncio.run(CameraService.create_camera(
            s, CameraCreate(name="new", ip_address="192.0.2.60", port=554,
                            rtsp_url="rtsp://192.0.2.60/s", **extra), owner))
        cid = cam.id
    finally:
        s.close()
    s = ctx.Session()
    try:
        return s.get(ctx.models.Camera, cid).detection_enabled
    finally:
        s.close()


@pytest.mark.parametrize("extra, stored", [
    ({"detection_enabled": False}, False),
    ({"detection_enabled": True}, True),
    ({}, True),  # a client from before the field: on, as it always was
])
def test_a_new_camera_stores_the_detection_answer(ctx, monkeypatch, extra, stored):  # noqa: F811
    assert _create(ctx, monkeypatch, **extra) is stored
