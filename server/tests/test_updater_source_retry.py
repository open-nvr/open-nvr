# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Release downloads are tried again when GitHub's CDN stalls a handshake."""

from __future__ import annotations

import httpx
import pytest

from updater import revocations, source
from updater.manifest import ManifestError


class _Resp:
    def __init__(self, status: int, content: bytes = b"x"):
        self.status_code = status
        self.content = content


def _script(monkeypatch, outcomes):
    """httpx.get plays *outcomes* in order: an exception is raised, an int
    becomes a response with that status."""
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        o = outcomes.pop(0)
        if isinstance(o, Exception):
            raise o
        return _Resp(o)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(source.time, "sleep", lambda s: None)
    return calls


def _stall():
    return httpx.ConnectTimeout("_ssl.c:1001: The handshake operation timed out")


def test_a_stalled_handshake_is_tried_again(monkeypatch):
    calls = _script(monkeypatch, [_stall(), _stall(), 200])
    assert source.get("https://example/x").status_code == 200
    assert len(calls) == 3


def test_a_5xx_is_tried_again(monkeypatch):
    calls = _script(monkeypatch, [502, 200])
    assert source.get("https://example/x").status_code == 200
    assert len(calls) == 2


def test_a_404_is_not_retried(monkeypatch):
    calls = _script(monkeypatch, [404])
    assert source.get("https://example/x").status_code == 404
    assert len(calls) == 1


def test_gives_up_after_three_stalls(monkeypatch):
    calls = _script(monkeypatch, [_stall(), _stall(), _stall()])
    with pytest.raises(httpx.ConnectTimeout):
        source.get("https://example/x")
    assert len(calls) == 3


def test_manifest_fetch_survives_one_stall_per_file(monkeypatch):
    _script(monkeypatch, [_stall(), 200, _stall(), 200])
    raw, sig = source.fetch(None)
    assert raw == sig == b"x"


def test_manifest_fetch_reports_the_tries(monkeypatch):
    _script(monkeypatch, [_stall()] * 3)
    with pytest.raises(ManifestError, match="after 3 tries"):
        source.fetch(None)


def test_revocation_fetch_retries(monkeypatch):
    _script(monkeypatch, [_stall(), 404])
    assert revocations.fetch() == {}
