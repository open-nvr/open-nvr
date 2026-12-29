# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Alarm-action webhook: metadata denied, allowlist honoured.

Reported by Ugur Celik (ucsurf), coordinated disclosure, 2026: the
alarm-action webhook skipped the target guard the integration webhooks
use, so a user holding alerts.manage could aim the server at cloud
metadata or at a host outside webhook_allowed_hosts and read the HTTP
status back through the action test.
"""
import os
import sys

import pytest
from cryptography.fernet import Fernet

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

from core.config import settings  # noqa: E402
from services import alarm_actions as aa  # noqa: E402


class _Resp:
    status_code = 200


@pytest.fixture
def sent(monkeypatch):
    """Requests that reached the HTTP client."""
    import httpx

    calls: list[str] = []

    def _record(url, *args, **kwargs):
        calls.append(url)
        return _Resp()

    monkeypatch.setattr(httpx, "get", _record)
    monkeypatch.setattr(httpx, "post", _record)
    monkeypatch.setattr(settings, "webhook_allowed_hosts", "", raising=False)
    from services import integration_service as isvc

    # No DNS in the suite: one name is pointed at metadata, the rest are
    # taken as they are written.
    monkeypatch.setattr(
        isvc, "_resolved_addresses",
        lambda host: ["169.254.169.254"] if host == "metadata.test" else [host])
    return calls


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data/",
    "http://169.254.170.2/v2/credentials",
    "http://2852039166/latest/meta-data/",
    "http://[::ffff:169.254.169.254]/",
    "http://metadata.test/computeMetadata/v1/",
    "file:///etc/passwd",
])
def test_dispatch_refuses_metadata_and_non_http(url, method, sent):
    res = aa._dispatch_webhook({"enabled": True, "url": url, "method": method}, {})
    assert res["ok"] is False
    assert sent == []


def test_dispatch_enforces_allowlist(sent, monkeypatch):
    monkeypatch.setattr(settings, "webhook_allowed_hosts", "hooks.slack.com",
                        raising=False)
    res = aa._dispatch_webhook(
        {"enabled": True, "url": "https://untrusted.example/hook",
         "method": "POST"}, {})
    assert res["ok"] is False
    assert "webhook_allowed_hosts" in res["detail"]
    assert sent == []


def test_dispatch_still_sends_to_ordinary_targets(sent):
    """The default posture must not break a working relay, on-prem included."""
    res = aa._dispatch_webhook(
        {"enabled": True, "url": "http://192.168.1.50:8123/api/webhook/abc",
         "method": "POST"}, {})
    assert res == {"action": "webhook", "ok": True, "detail": "HTTP 200"}
    assert sent == ["http://192.168.1.50:8123/api/webhook/abc"]
