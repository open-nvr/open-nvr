# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Provider-owned cameras: an installed app or plugin creates and feeds them.

The columns say who owns the camera and how it is reached; the helpers in
core/camera_source.py are the only place the rules live."""

from __future__ import annotations

from types import SimpleNamespace

from core.camera_source import has_control_route, is_provider_camera, publishes_substream
from schemas import CameraCreate, CameraResponse, CameraUpdate


def _cam(**kw):
    base = dict(source_type="publisher", source_device=None, managed_by=None,
                control_via_provider=None, publisher_substream=None)
    return SimpleNamespace(**{**base, **kw})


def test_an_ip_camera_is_reached_at_its_address():
    cam = _cam(source_type="rtsp")
    assert has_control_route(cam) and not is_provider_camera(cam) and not publishes_substream(cam)


def test_a_browser_webcam_has_no_control_route_and_no_sub_stream():
    cam = _cam()
    assert not has_control_route(cam) and not publishes_substream(cam)


def test_a_provider_camera_is_controlled_only_when_its_provider_carries_it():
    assert is_provider_camera(_cam(managed_by="sites"))
    assert not has_control_route(_cam(managed_by="sites"))
    assert has_control_route(_cam(managed_by="sites", control_via_provider=True))
    # The flag alone, without an owner to carry the requests, is not a route.
    assert not has_control_route(_cam(control_via_provider=True))


def test_a_provider_camera_can_say_it_publishes_a_sub_stream():
    assert publishes_substream(_cam(managed_by="sites", publisher_substream=True))
    assert not publishes_substream(_cam(source_type="rtsp", publisher_substream=True))


def test_provisioning_adds_the_sub_path_for_such_a_camera():
    from services.local_webcams import provisioning_for

    assert provisioning_for(_cam(managed_by="sites", publisher_substream=True)) == {"substream": True}
    assert provisioning_for(_cam(managed_by="sites")) == {}
    assert provisioning_for(_cam()) == {}


def test_only_the_provider_api_sets_ownership():
    # A camera create or edit cannot claim a camera for a provider: the
    # fields are not part of either request, only of the response.
    for model in (CameraCreate, CameraUpdate):
        fields = set(model.model_fields)
        assert not fields & {"managed_by", "external_ref", "external_label",
                             "control_via_provider", "publisher_substream"}, model
    assert {"managed_by", "external_label"} <= set(CameraResponse.model_fields)
