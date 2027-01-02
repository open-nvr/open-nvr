# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Apps live on opennvr_apps and nowhere else (docs/APP_NETWORK.md).

opennvr_internal has a route to the LAN and the internet that does not
pass the egress proxy, and services on it that take no credential. An app
put there "to publish a port" gets all of that without anyone deciding
it; a page on a host port goes through the app's ``<id>-edge`` forwarder
instead.
"""
from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]

#: App services that are on opennvr_internal, each for a reason written
#: in the compose file and in docs/APP_NETWORK.md ("Exceptions").
ON_INTERNAL = {"sites"}


def _load(name: str):
    return yaml.safe_load((REPO_ROOT / name).read_text(encoding="utf-8"))


def _networks(service: dict) -> set[str]:
    nets = service.get("networks") or []
    return set(nets if isinstance(nets, list) else nets.keys())


def _catalog() -> list[dict]:
    return _load("server/config/apps_index.yml")


def test_no_catalog_app_is_on_the_platform_network():
    services = _load("docker-compose.apps.yml")["services"]
    on_internal = {
        e["id"] for e in _catalog()
        if e["id"] in services and "opennvr_internal" in _networks(services[e["id"]])
    }
    assert on_internal == ON_INTERNAL


def test_no_catalog_app_publishes_a_port_itself():
    """Docker publishes nothing from an internal network: an app with
    ``ports:`` only works if it also joined a network with a route out."""
    services = _load("docker-compose.apps.yml")["services"]
    assert [e["id"] for e in _catalog() if services.get(e["id"], {}).get("ports")] == []


def test_every_page_has_a_forwarder_on_the_edge_network_only():
    services = _load("docker-compose.apps.yml")["services"]
    edged = [e["id"] for e in _catalog() if e.get("edge") is True]
    assert sorted(edged) == ["attendly", "camera-push", "guard-scan-compliance", "stockwise", "storewise"]
    for app in edged:
        edge = services[f"{app}-edge"]
        assert _networks(edge) == {"opennvr_apps_edge", "opennvr_apps"}, app
        assert edge["ports"], app
        assert app in edge["depends_on"], app
        # The forwarder's profiles are its app's, so `--profile <app>` and
        # `--profile apps` both bring it.
        assert set(edge["profiles"]) == set(services[app]["profiles"]), app
    # Nothing else joins the edge network.
    on_edge = {n for n, s in services.items() if "opennvr_apps_edge" in _networks(s)}
    assert on_edge == {f"{a}-edge" for a in edged}


def test_the_edge_network_is_a_normal_bridge_and_the_apps_network_is_not():
    overlay = _load("docker-compose.apps.yml")["networks"]
    assert "internal" not in overlay["opennvr_apps_edge"]
    base = _load("docker-compose.yml")["networks"]
    assert str(base["opennvr_apps"]["internal"]).startswith("${APPS_EGRESS_ENFORCED:-true}")
