# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Where a camera's video comes from.

Most cameras are IP cameras: MediaMTX *pulls* their ``rtsp_url``. A webcam
(a browser's camera over WHIP, or a USB webcam pushed by the host agent)
works the other way round: something *publishes* into the camera's MediaMTX
path. Everything downstream — live view, recording, snapshots,
detection — reads the path, so the only things that differ are how the path
is provisioned and which IP-camera chores (ONVIF, probes, substreams, the
duplicate check) are skipped.

``Camera.source_type`` is NULL on every camera from before the column, which
means ``rtsp``.

A publisher camera has no address, but ``cameras.ip_address`` is NOT NULL and
read in many places, so it stores ``PUBLISHER_IP_SENTINEL``. Nothing should
show or dial it: check ``is_publisher`` first.
"""

from __future__ import annotations

from typing import Any

SOURCE_RTSP = "rtsp"
SOURCE_PUBLISHER = "publisher"
SOURCE_TYPES = (SOURCE_RTSP, SOURCE_PUBLISHER)

PUBLISHER_IP_SENTINEL = "0.0.0.0"


def is_publisher(camera: Any) -> bool:
    """True for a camera whose MediaMTX path is fed by a publisher."""
    return getattr(camera, "source_type", None) == SOURCE_PUBLISHER


def is_provider_camera(camera: Any) -> bool:
    """A camera owned by a provider: an installed app or plugin created it
    and feeds it (``managed_by``), not an admin adding an IP camera."""
    return bool(getattr(camera, "managed_by", None))


def has_control_route(camera: Any) -> bool:
    """Can ONVIF, PTZ and settings requests reach this camera? An IP camera
    is dialled at its address; a publisher camera only when its provider
    carries those requests (``control_via_provider``)."""
    if not is_publisher(camera):
        return True
    return bool(getattr(camera, "control_via_provider", None)) and is_provider_camera(camera)


def publishes_substream(camera: Any) -> bool:
    """Does this publisher camera's publisher also feed ``<path>-sub``?"""
    return is_publisher(camera) and bool(getattr(camera, "publisher_substream", None))


#: A USB webcam served by MediaMTX itself (Linux, the device passed into
#: its container): ``source_device`` is its stable ``/dev/v4l/by-id`` name.
#: The host agent's device ids (dshow, avfoundation, v4l2 names) never
#: start with this. Kept here, not in services, so model-level checks need
#: no service import.
LOCAL_WEBCAM_PREFIX = "/dev/v4l/by-id/"


def is_local_webcam(camera: Any) -> bool:
    """A USB webcam on the OpenNVR machine that MediaMTX serves through
    ``runOnInit`` (services/local_webcams.py). No agent is involved."""
    dev = getattr(camera, "source_device", None)
    return is_publisher(camera) and bool(dev) and str(dev).startswith(LOCAL_WEBCAM_PREFIX)


def is_host_webcam(camera: Any) -> bool:
    """A webcam fed by the host agent: a USB webcam on the OpenNVR machine
    where a container cannot see USB (Docker Desktop).

    The other kinds of webcam: ``source_device`` NULL is published from a
    browser tab; a ``/dev/v4l/by-id`` device is served by MediaMTX itself.
    """
    return (is_publisher(camera) and bool(getattr(camera, "source_device", None))
            and not is_local_webcam(camera))


#: Lifetime of a MediaMTX publish token for a webcam. MediaMTX checks the
#: token only when a publisher connects, so a long session outlives it; a
#: short one limits what a leaked token (browser memory, a process list)
#: is good for.
PUBLISH_TOKEN_MINUTES = 5
