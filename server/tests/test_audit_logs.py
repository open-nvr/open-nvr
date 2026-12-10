# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Audit log list filtering tests (action and entity_type search)."""

from __future__ import annotations

import os
import secrets
import sys
import types as _types
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

_HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HERE))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_audit_logs_test.db")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

_lm = _types.ModuleType("core.logging_config")


class _L:
    def __getattr__(self, _n):
        return lambda *a, **k: None


_lm.__getattr__ = lambda _n: _L()
_lm.setup_logging = lambda *a, **k: None
sys.modules.setdefault("core.logging_config", _lm)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import models  # noqa: E402
from core import auth as auth_mod  # noqa: E402
from core.database import get_db  # noqa: E402
from routers import audit_logs  # noqa: E402
from services.audit_service import write_audit_log  # noqa: E402


@pytest.fixture()
def audit_client():
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    models.Base.metadata.create_all(eng)
    session_factory = sessionmaker(bind=eng)

    db = session_factory()
    try:
        write_audit_log(db, action="login", entity_type="user")
        write_audit_log(db, action="sso.login", entity_type="user")
        write_audit_log(db, action="camera.update", entity_type="camera")
        write_audit_log(db, action="camera_config.update", entity_type="camera_config")
    finally:
        db.close()

    app = FastAPI()
    app.include_router(audit_logs.router, prefix="/api/v1")

    def _db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _db
    # audit.view gates the log (RBAC P3): a superuser holds it.
    app.dependency_overrides[auth_mod.get_current_active_user] = lambda: SimpleNamespace(is_superuser=True)
    return TestClient(app)


@pytest.mark.parametrize(
    ("query", "expected_actions"),
    [
        ("login", {"login", "sso.login"}),
        ("Login", {"login", "sso.login"}),
        ("  LOGIN  ", {"login", "sso.login"}),
        ("camera", {"camera.update", "camera_config.update"}),
        ("camera_config", {"camera_config.update"}),
    ],
)
def test_action_filter_matches_case_insensitively_and_by_substring(
    audit_client, query, expected_actions
):
    res = audit_client.get("/api/v1/audit-logs/", params={"action": query})
    assert res.status_code == 200
    body = res.json()
    assert {row["action"] for row in body["logs"]} == expected_actions
    assert body["total"] == len(expected_actions)


def test_entity_type_filter_matches_case_insensitively_and_by_substring(audit_client):
    res = audit_client.get("/api/v1/audit-logs/", params={"entity_type": "  Camera "})
    assert res.status_code == 200
    body = res.json()
    assert {row["entity_type"] for row in body["logs"]} == {"camera", "camera_config"}
    assert body["total"] == 2


def test_like_wildcards_are_escaped_in_action_search(audit_client):
    res_pct = audit_client.get("/api/v1/audit-logs/", params={"action": "%"})
    assert res_pct.status_code == 200
    assert res_pct.json()["total"] == 0

    res_under = audit_client.get("/api/v1/audit-logs/", params={"action": "_"})
    assert res_under.status_code == 200
    assert {row["action"] for row in res_under.json()["logs"]} == {"camera_config.update"}


def test_whitespace_only_filters_do_not_hide_entries(audit_client):
    res = audit_client.get("/api/v1/audit-logs/", params={"action": "   ", "entity_type": "  "})
    assert res.status_code == 200
    assert res.json()["total"] == 4
