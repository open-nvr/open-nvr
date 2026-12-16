# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Signed webhook deliveries: what is sent verifies, byte for byte, and
nothing else does."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import types as _types
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet

_HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_HERE))
os.environ.setdefault("DATABASE_URL", "sqlite:///./_webhook_sign_test.db")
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

from core.sealed_json import is_secret_key  # noqa: E402
from models import Integration  # noqa: E402
from services.integration_service import (  # noqa: E402
    DELIVERY_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    IntegrationService,
    sign_webhook,
    verify_webhook,
)

SECRET = "whsec_test_0123456789abcdef"
PAYLOAD = {"subject": "Intrusion on Yard", "message": "Person at 02:14", "camera": "yard",
           "score": 0.93, "nested": {"ünïcode": "✓"}}


def deliver(config: dict, payload=PAYLOAD, kind="webhook", status=200):
    seen = []

    def endpoint(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status)
    integ = Integration(name="soc", type=kind, enabled=True, config=config)
    out = asyncio.run(IntegrationService._send_webhook(
        integ, payload, transport=httpx.MockTransport(endpoint)))
    return out, seen


def test_a_signed_delivery_verifies_byte_for_byte():
    out, (req,) = deliver({"url": "https://soc.example/hook", "webhook_secret": SECRET})
    assert out["success"] is True
    body = req.content
    assert json.loads(body) == PAYLOAD                          # the body is the payload
    assert req.headers["content-type"] == "application/json"
    ts, sig = req.headers[TIMESTAMP_HEADER], req.headers[SIGNATURE_HEADER]
    assert abs(int(ts) - time.time()) < 5
    assert sig.startswith("v1=") and len(sig) == 3 + 64
    # What a receiver computes, independently of our helper:
    expected = hmac.new(SECRET.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    assert sig == "v1=" + expected
    assert verify_webhook(SECRET, body, ts, sig) is True


@pytest.mark.parametrize("tamper", ["body", "secret", "timestamp", "old", "missing"])
def test_anything_changed_fails_verification(tamper):
    _, (req,) = deliver({"url": "https://soc.example/hook", "webhook_secret": SECRET})
    body, ts, sig = req.content, req.headers[TIMESTAMP_HEADER], req.headers[SIGNATURE_HEADER]
    if tamper == "body":
        body = body.replace(b"02:14", b"03:14")
    elif tamper == "secret":
        assert not verify_webhook("another-secret", body, ts, sig)
        return
    elif tamper == "timestamp":
        ts = str(int(ts) + 1)
    elif tamper == "old":
        assert not verify_webhook(SECRET, body, ts, sig, now=int(ts) + 301)
        assert verify_webhook(SECRET, body, ts, sig, now=int(ts) + 299)
        return
    elif tamper == "missing":
        assert not verify_webhook(SECRET, body, None, sig)
        assert not verify_webhook(SECRET, body, ts, None)
        assert not verify_webhook(SECRET, body, "soon", sig)
        return
    assert verify_webhook(SECRET, body, ts, sig) is False


def test_without_a_secret_nothing_is_signed_and_the_token_still_works():
    _, (req,) = deliver({"url": "https://soc.example/hook", "secret": "shared-token"})
    assert SIGNATURE_HEADER not in req.headers and TIMESTAMP_HEADER not in req.headers
    assert req.headers["x-auth-token"] == "shared-token"           # unchanged behaviour


def test_every_delivery_has_its_own_id():
    _, (a,) = deliver({"url": "https://soc.example/hook"})
    _, (b,) = deliver({"url": "https://soc.example/hook"})
    assert len(a.headers[DELIVERY_HEADER]) == 32
    assert a.headers[DELIVERY_HEADER] != b.headers[DELIVERY_HEADER]


def test_slack_and_teams_are_not_signed():
    _, (req,) = deliver({"webhook_url": "https://hooks.slack.example/T/B/x",
                         "webhook_secret": SECRET}, payload={"text": "hi"}, kind="slack")
    assert SIGNATURE_HEADER not in req.headers
    assert json.loads(req.content) == {"text": "hi"}


def test_a_refused_delivery_says_so():
    out, _ = deliver({"url": "https://soc.example/hook", "webhook_secret": SECRET}, status=401)
    assert out == {"success": False, "message": "Webhook endpoint returned error: 401"}


def test_the_signing_secret_is_sealed_and_masked_like_the_others():
    assert is_secret_key("webhook_secret")


def test_the_scheme_is_stable():
    """A receiver in another language computes the same signature."""
    assert sign_webhook("k", b'{"a":1}', 1700000000) == (
        "v1=" + hmac.new(b"k", b'1700000000.{"a":1}', hashlib.sha256).hexdigest())
