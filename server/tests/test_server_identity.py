# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""This server's ID: stable for one SECRET_KEY, different for another,
readable, and nothing of the key in it."""

import os
import re
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cryptography.fernet import Fernet

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

from core.config import settings
from services.server_identity import server_id


def test_the_id_is_stable_readable_and_per_server(monkeypatch):
    first = server_id()
    assert re.fullmatch(r"[A-Z2-7]{4}(-[A-Z2-7]{4}){3}", first)
    assert server_id() == first
    monkeypatch.setattr(settings, "secret_key", settings.secret_key + "-another-server")
    assert server_id() != first
    assert settings.secret_key[:8].upper() not in server_id()
