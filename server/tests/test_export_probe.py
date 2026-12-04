# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Clip export probes the upstream status BEFORE committing a response.

Regression cover: export_clip used to check the MediaMTX status inside the
StreamingResponse generator, after a 200 + Content-Disposition had already
been sent — so an upstream failure produced a silent, zero-byte 'clip.mp4'
download. It must instead surface 404 (no clip / bad range) or 502 (upstream
error) and only stream on a real 200.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import sys
import time
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.responses import StreamingResponse

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

# A sibling test (test_segment_end_time) registers a stub 'core.logging_config'
# in sys.modules via setdefault; drop it so the REAL module loads before we
# import server code that does `from core.logging_config import recording_logger`.
sys.modules.pop("core.logging_config", None)


import routers.recordings as rr  # noqa: E402


class FakeResp:
    def __init__(self, status):
        self.status_code = status
        self.closed = False

    async def aclose(self):
        self.closed = True

    async def aiter_bytes(self, chunk_size=0):
        yield b"video-bytes"


class FakeClient:
    def __init__(self, status):
        self._status = status
        self.last_resp = None

    def build_request(self, *a, **k):
        return object()

    async def send(self, req, stream=False):
        self.last_resp = FakeResp(self._status)
        return self.last_resp


def _mint_ticket() -> str:
    t = secrets.token_hex(8)
    rr._export_tickets[t] = {
        "expires": time.time() + 300,
        "path": "cam-1",
        "start": "2026-08-14T13:00:00Z",
        "duration": 60.0,
        "filename": "clip.mp4",
    }
    return t


def _run(status):
    fake = FakeClient(status)
    rr.mediamtx_client.get_client = lambda: fake
    ticket = _mint_ticket()
    return fake, asyncio.get_event_loop().run_until_complete, ticket


def test_upstream_404_raises_404_not_silent_download():
    fake = FakeClient(404)
    rr.mediamtx_client.get_client = lambda: fake
    ticket = _mint_ticket()
    with pytest.raises(HTTPException) as ei:
        asyncio.new_event_loop().run_until_complete(rr.export_clip(ticket))
    assert ei.value.status_code == 404
    assert fake.last_resp.closed is True  # stream closed on the failure path


def test_upstream_500_raises_502():
    fake = FakeClient(500)
    rr.mediamtx_client.get_client = lambda: fake
    ticket = _mint_ticket()
    with pytest.raises(HTTPException) as ei:
        asyncio.new_event_loop().run_until_complete(rr.export_clip(ticket))
    assert ei.value.status_code == 502


def test_upstream_200_returns_streaming_response():
    fake = FakeClient(200)
    rr.mediamtx_client.get_client = lambda: fake
    ticket = _mint_ticket()
    result = asyncio.new_event_loop().run_until_complete(rr.export_clip(ticket))
    assert isinstance(result, StreamingResponse)
    assert result.status_code == 200
    assert result.headers["content-disposition"] == 'attachment; filename="clip.mp4"'


def test_bad_ticket_is_403():
    with pytest.raises(HTTPException) as ei:
        asyncio.new_event_loop().run_until_complete(rr.export_clip("nope"))
    assert ei.value.status_code == 403


# ── start before the first sample (#130) ───────────────────────────────
class SeqClient(FakeClient):
    """Answer the given statuses in order; remember the params of each call."""

    def __init__(self, statuses):
        super().__init__(statuses[0])
        self._statuses = list(statuses)
        self.params: list[dict] = []

    def build_request(self, method, url, params=None, timeout=None):
        self.params.append(dict(params or {}))
        return object()

    async def send(self, req, stream=False):
        self.last_resp = FakeResp(self._statuses.pop(0) if self._statuses else 404)
        return self.last_resp


def _segments(*rows):
    async def list_segments(path, start=None, end=None, *, timeout=3.0, use_cache=True):
        return [{"start": s, "duration": d} for s, d in rows]
    return list_segments


def test_start_before_the_first_sample_is_moved_forward_and_retried(monkeypatch):
    fake = SeqClient([404, 200])
    rr.mediamtx_client.get_client = lambda: fake
    monkeypatch.setattr(rr.mediamtx_client, "list_segments",
                        _segments(("2026-08-14T13:00:00.420Z", 181.9)))
    ticket = _mint_ticket()                     # asks from 13:00:00Z for 60 s
    result = asyncio.new_event_loop().run_until_complete(rr.export_clip(ticket))
    assert isinstance(result, StreamingResponse) and result.status_code == 200
    assert len(fake.params) == 2
    assert fake.params[0]["start"] == "2026-08-14T13:00:00Z"
    assert fake.params[1]["start"] == "2026-08-14T13:00:00.470Z"      # first sample + 50 ms
    assert abs(float(fake.params[1]["duration"]) - 59.53) < 0.01


def test_nothing_recorded_in_the_range_is_still_a_404(monkeypatch):
    fake = SeqClient([404, 404])
    rr.mediamtx_client.get_client = lambda: fake
    monkeypatch.setattr(rr.mediamtx_client, "list_segments",
                        _segments(("2026-08-14T12:00:00Z", 60.0)))      # an hour earlier
    ticket = _mint_ticket()
    with pytest.raises(HTTPException) as ei:
        asyncio.new_event_loop().run_until_complete(rr.export_clip(ticket))
    assert ei.value.status_code == 404
    assert len(fake.params) == 1                 # no second try without a candidate


def test_a_range_inside_a_recording_is_not_clamped(monkeypatch):
    fake = SeqClient([404])
    rr.mediamtx_client.get_client = lambda: fake
    monkeypatch.setattr(rr.mediamtx_client, "list_segments",
                        _segments(("2026-08-14T12:59:00Z", 600.0)))      # covers the asked start
    ticket = _mint_ticket()
    with pytest.raises(HTTPException) as ei:
        asyncio.new_event_loop().run_until_complete(rr.export_clip(ticket))
    assert ei.value.status_code == 404 and len(fake.params) == 1


# ── a downloaded clip is an ordinary MP4 ──────────────────────────────
# MediaMTX answers /get with a fragmented MP4 whose header says it lasts
# 0 s. Windows' players then showed a screening's download as cut short
# although every frame was there. Short clips are rewritten first.

import shutil  # noqa: E402
import struct  # noqa: E402
import subprocess  # noqa: E402

HAS_FFMPEG = shutil.which("ffmpeg") is not None


class BytesResp(FakeResp):
    def __init__(self, data):
        super().__init__(200)
        self._data = data

    async def aiter_bytes(self, chunk_size=0):
        for i in range(0, len(self._data), 4096):
            yield self._data[i:i + 4096]


class BytesClient(FakeClient):
    def __init__(self, data):
        super().__init__(200)
        self._data = data

    async def send(self, req, stream=False):
        self.last_resp = BytesResp(self._data)
        return self.last_resp


async def _drain(resp):
    return b"".join([c async for c in resp.body_iterator])


def _fragmented_mp4(tmp_path) -> bytes:
    out = tmp_path / "frag.mp4"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
         "-i", "testsrc=size=160x120:rate=10:duration=4", "-c:v", "mpeg4",
         "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-g", "10",
         str(out)], check=True)
    return out.read_bytes()


def _mvhd_seconds(data: bytes) -> float:
    i = data.index(b"mvhd")
    version = data[i + 4]
    if version == 0:
        timescale, duration = struct.unpack(">II", data[i + 16:i + 24])
    else:
        timescale, duration = struct.unpack(">IQ", data[i + 24:i + 36])
    return duration / timescale


@pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg")
def test_a_short_clip_is_sent_as_a_plain_mp4_with_its_length(tmp_path):
    frag = _fragmented_mp4(tmp_path)
    assert _mvhd_seconds(frag) == 0          # what MediaMTX-style output says
    rr.mediamtx_client.get_client = lambda: BytesClient(frag)
    loop = asyncio.new_event_loop()
    result = loop.run_until_complete(rr.export_clip(_mint_ticket()))
    body = loop.run_until_complete(_drain(result))
    assert b"moof" not in body                     # one ordinary movie
    assert _mvhd_seconds(body) == pytest.approx(4.0, abs=0.2)
    assert result.headers["content-length"] == str(len(body))


def test_when_the_rewrite_fails_the_clip_is_sent_as_received(tmp_path, monkeypatch):
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    rr.mediamtx_client.get_client = lambda: BytesClient(b"not really a video")
    loop = asyncio.new_event_loop()
    result = loop.run_until_complete(rr.export_clip(_mint_ticket()))
    assert loop.run_until_complete(_drain(result)) == b"not really a video"
    assert not list(tmp_path.glob("clip-export-*"))      # spool removed after sending


def test_a_long_clip_still_streams_straight_through(monkeypatch):
    monkeypatch.setattr(rr, "CLIP_REMUX_MAX_S", 30.0)    # the ticket asks for 60 s
    rr.mediamtx_client.get_client = lambda: BytesClient(b"fragmented bytes")
    loop = asyncio.new_event_loop()
    result = loop.run_until_complete(rr.export_clip(_mint_ticket()))
    assert "content-length" not in result.headers
    assert loop.run_until_complete(_drain(result)) == b"fragmented bytes"
