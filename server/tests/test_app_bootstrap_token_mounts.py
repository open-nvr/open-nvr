# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Each catalog app registers with its own bootstrap token, not the site key.

Core writes one token per catalog app under ./data/plugin-keys/<id>
(services/pro_features.py). The app's compose service mounts that folder,
and only that one, read-only at /run/opennvr-plugin, where the SDK looks
for it (opennvr_app_sdk/credentials.py). A service that misses the mount
still registers, with the site key, so nothing would show the gap.
"""
from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TARGET = "/run/opennvr-plugin"


def _services() -> dict:
    return yaml.safe_load((REPO_ROOT / "docker-compose.apps.yml").read_text(encoding="utf-8"))["services"]


def _catalog_ids() -> list[str]:
    raw = yaml.safe_load((REPO_ROOT / "server" / "config" / "apps_index.yml").read_text(encoding="utf-8"))
    return [str(e["id"]) for e in raw]


def _token_mounts(service: dict) -> list[str]:
    return [str(v) for v in service.get("volumes") or [] if TARGET in str(v) or "plugin-keys" in str(v)]


def test_every_catalog_app_mounts_its_own_token_read_only():
    services = _services()
    missing = [i for i in _catalog_ids()
               if _token_mounts(services[i]) != [f"./data/plugin-keys/{i}:{TARGET}:ro"]]
    assert not missing, f"these catalog apps do not mount their own bootstrap token: {missing}"


def test_no_service_mounts_another_apps_token_or_the_whole_folder():
    for name, service in _services().items():
        for mount in _token_mounts(service):
            assert mount == f"./data/plugin-keys/{name}:{TARGET}:ro", (name, mount)
