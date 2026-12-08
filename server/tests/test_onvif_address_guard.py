# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ONVIF tools never point core at itself, and never echo what answered.

Loopback and cloud-metadata addresses are always refused; core's own Docker
networks are refused unless the operator lists one as a Camera LAN subnet;
a failed device call says what kind of failure it was, not the library's
message."""
from __future__ import annotations

import ipaddress

import pytest
from fastapi import HTTPException

from routers import onvif


@pytest.fixture
def subnets(monkeypatch):
    configured: list[str] = []
    monkeypatch.setattr(onvif, "get_camera_lan_subnets", lambda db: list(configured))
    monkeypatch.setattr(onvif, "_own_container_networks",
                        lambda: (ipaddress.ip_network("172.20.0.0/16"),))
    return configured


def _refused(ip) -> bool:
    try:
        onvif._assert_ip_in_camera_lan(ip, None)
    except HTTPException as e:
        assert e.status_code in (400, 403)
        return True
    return False


@pytest.mark.parametrize("ip", ["127.0.0.1", "127.8.9.1", "::1", "0.0.0.0",
                                "169.254.169.254", "fd00:ec2::254"])
def test_loopback_and_metadata_are_always_refused(subnets, ip):
    assert _refused(ip)
    subnets.extend(["127.0.0.0/8", "169.254.0.0/16", "0.0.0.0/0"])
    assert _refused(ip)


def test_cores_own_docker_network_is_refused_unless_listed(subnets):
    assert _refused("172.20.0.5")
    assert not _refused("192.168.1.20")
    subnets.append("172.20.0.0/24")          # simulated cameras on a Docker network
    assert not _refused("172.20.0.5")
    assert _refused("172.20.1.5")            # outside the listed subnet


def test_the_refusal_says_the_address_is_opennvr_itself(subnets):
    with pytest.raises(HTTPException) as e:
        onvif._assert_ip_in_camera_lan("172.20.0.5", None)
    assert "OpenNVR itself" in e.value.detail


def test_outside_a_container_no_network_is_treated_as_docker(monkeypatch):
    onvif._own_container_networks.cache_clear()
    monkeypatch.setattr("os.path.exists", lambda p: False)
    assert onvif._own_container_networks() == ()
    onvif._own_container_networks.cache_clear()


@pytest.mark.parametrize("exc, words", [
    (TimeoutError(), "did not answer in time"),
    (ConnectionRefusedError("[Errno 111] secret banner"), "refused"),
    (OSError("No route to host"), "could not be reached"),
    (ValueError("<html>redis says hello: +PONG</html>"), "did not answer as an ONVIF camera"),
])
def test_device_errors_name_the_kind_not_the_message(exc, words):
    err = onvif._device_error("10.0.0.7", exc)
    assert err.status_code == 502
    assert words in err.detail
    assert str(exc) not in err.detail or not str(exc)
