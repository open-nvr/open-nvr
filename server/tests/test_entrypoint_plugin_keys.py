# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Core must be able to write plugin bootstrap tokens on a fresh Linux host.

Core writes one token per plugin under ``/app/plugin-keys`` at startup
(services/pro_features.py). On Linux, Docker creates a missing bind-mount
source folder as root:root 755, and core runs as opennvr, so the write
failed and the plugin never registered. The entrypoint, which runs as
root before gosu, must hand the folder to opennvr; and a write that still
fails must be logged, not swallowed.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
_ENTRYPOINT = (REPO_ROOT / "docker-entrypoint.sh").read_text(encoding="utf-8")


def test_the_entrypoint_hands_the_plugin_keys_folder_to_core():
    block = re.search(r'^if \[ -d "/app/plugin-keys" \]; then\n(.*?)^fi\n', _ENTRYPOINT, re.M | re.S)
    assert block, "no ownership fix for /app/plugin-keys in docker-entrypoint.sh"
    assert "chown -R opennvr:opennvr /app/plugin-keys" in block.group(1)
    # Before root hands over to opennvr: after gosu it could not chown.
    assert _ENTRYPOINT.index('"/app/plugin-keys"') < _ENTRYPOINT.index("exec gosu")


def test_the_compose_mount_is_the_folder_the_entrypoint_fixes():
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "./data/plugin-keys:/app/plugin-keys" in compose


def test_a_token_core_cannot_write_is_logged(tmp_path, monkeypatch, caplog):
    from services import pro_features

    def refuse(*_a, **_k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setenv("OPENNVR_PLUGIN_KEYS_DIR", str(tmp_path))
    monkeypatch.setattr("os.makedirs", refuse)
    with caplog.at_level(logging.WARNING):
        pro_features.ensure_bootstrap_tokens()
    assert "cannot write its bootstrap token" in caplog.text
    assert not list(tmp_path.iterdir())
