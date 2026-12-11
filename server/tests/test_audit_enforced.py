# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Audit and compliance by permission (RBAC plan P3, audit area).

The audit log and the compliance access log were superuser-only, and the
other compliance reports any signed-in user's. Now ``audit.view`` reads the
audit log and the access log, and ``compliance.view`` the reports and the
CSV export, which covers only the caller's cameras. On upgrade both names
are announced: nothing is granted or taken.

Run with:
    cd server && pytest tests/test_audit_enforced.py -v
"""
from __future__ import annotations

import pytest

from tests.test_api_tokens import env  # noqa: F401 - shared fixture
from tests.test_live_view_enforced import _add_user, _mount


@pytest.fixture
def ctx(env):  # noqa: F811 - the shared fixture
    _mount(env, "routers.audit_logs", "routers.compliance")
    _add_user(env, "auditor", ["audit.view"], cameras=())
    _add_user(env, "reporter", ["compliance.view"], cameras=(3,))
    _add_user(env, "nobody", ["cameras.view"], cameras=(3,))
    return env


REPORTS = ("/api/v1/compliance/summary", "/api/v1/compliance/security-check",
           "/api/v1/compliance/recording-coverage", "/api/v1/compliance/export")


def test_audit_view_reads_the_audit_log_and_the_access_log(ctx):
    for path in ("/api/v1/audit-logs/", "/api/v1/compliance/access-audit"):
        assert ctx.client.get(path, headers=ctx.jwt("auditor")).status_code == 200, path
        assert ctx.client.get(path, headers=ctx.jwt("reporter")).status_code == 403, path
        assert ctx.client.get(path, headers=ctx.jwt("nobody")).status_code == 403, path


@pytest.mark.parametrize("path", REPORTS)
def test_compliance_view_reads_the_reports(ctx, path):
    assert ctx.client.get(path, headers=ctx.jwt("reporter")).status_code == 200, path
    # Some were any signed-in user's before.
    assert ctx.client.get(path, headers=ctx.jwt("nobody")).status_code == 403, path
    assert ctx.client.get(path, headers=ctx.jwt("auditor")).status_code == 403, path


def test_the_export_covers_only_the_callers_cameras(ctx, monkeypatch):
    # The coverage query casts to a date, which SQLite cannot read back, so
    # this checks the scope the export applies rather than its rows.
    import routers.compliance as compliance

    seen = []
    real = compliance.scope_query

    def spy(q, column, scope):
        seen.append(scope)
        return real(q, column, scope)

    monkeypatch.setattr(compliance, "scope_query", spy)
    assert ctx.client.get("/api/v1/compliance/export", headers=ctx.jwt("reporter")).status_code == 200
    assert seen == [{3}]
    seen.clear()
    assert ctx.client.get("/api/v1/compliance/export", headers=ctx.jwt("admin")).status_code == 200
    assert seen == [None]


def test_credentials_in_old_rows_are_masked_for_audit_view(ctx):
    # Some writers recorded settings with their credentials while the log was
    # superuser-only; audit.view must not read them back.
    import json

    from services.audit_service import write_audit_log

    s = ctx.Session()
    try:
        write_audit_log(s, action="settings.update", entity_type="cloud", entity_id="cloud",
                        details={"recording": {"secret_key": "SK", "bucket": "b"},
                                 "streaming": {"auth_token": "T"}})
        write_audit_log(s, action="camera.view", entity_type="camera", entity_id="3",
                        details={"api_key": "K", "note": "ok"})
    finally:
        s.close()
    for path in ("/api/v1/audit-logs/", "/api/v1/compliance/access-audit"):
        text = json.dumps(ctx.client.get(path, headers=ctx.jwt("auditor")).json())
        assert "SK" not in text and '"T"' not in text and '"K"' not in text, path
    logs = ctx.client.get("/api/v1/audit-logs/", headers=ctx.jwt("auditor")).json()["logs"]
    cloud = next(r for r in logs if r["entity_type"] == "cloud")
    assert cloud["details"]["recording"] == {"secret_key": "********", "bucket": "b"}
    # A superuser still reads the row as written.
    raw = ctx.client.get("/api/v1/audit-logs/", headers=ctx.jwt("admin")).json()["logs"]
    assert next(r for r in raw if r["entity_type"] == "cloud")["details"]["recording"]["secret_key"] == "SK"


def test_the_upgrade_announces_both():
    from services.enforcement_migrations import MIGRATIONS

    by_id = {m.id: m for m in MIGRATIONS}
    for mid, perm in (("p3-audit-view", "audit.view"), ("p3-compliance-view", "compliance.view")):
        assert by_id[mid].announce and by_id[mid].permission == perm
        assert not by_id[mid].strip
