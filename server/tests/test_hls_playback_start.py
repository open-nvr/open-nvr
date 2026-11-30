# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Where a byte-range playback session starts, and how big its first pieces
are. The players treat a session's media as starting at the session start;
the playlist used to begin at the head of the file holding it (up to a minute
earlier), and its first piece was a 5 s one, a long first download on a slow
link before any picture."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from services.hls_playback_service import HlsPlaybackService, PlaybackSession
from tests.test_hevc_remux import _fragment, _init_segment

START = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)


def _clip(path, parts: int = 60) -> None:
    # MediaMTX-like: 1 s parts, AAC audio (the HLS path, not the remux).
    path.write_bytes(
        _init_segment(b"avc1", b"mp4a")
        + b"".join(_fragment(i + 1, [b"F%03d" % i], [b"A"]) for i in range(parts))
    )


def _session(tmp_path, monkeypatch, at: datetime, rows=None) -> PlaybackSession:
    if rows is None:
        first, second = tmp_path / "a.mp4", tmp_path / "b.mp4"
        _clip(first)
        _clip(second)
        rows = [(first, START, 60.0), (second, START + timedelta(seconds=60), 60.0)]
    monkeypatch.setattr(
        HlsPlaybackService, "_resolve_recording_rows", classmethod(lambda cls, *a: rows)
    )
    monkeypatch.setattr(HlsPlaybackService, "_stored_codec", classmethod(lambda cls, *a: None))
    session = PlaybackSession(
        session_id="s", user_id=1, username="u", camera_id=7, camera_path="cam-7",
        start_time=at, end_time=at + timedelta(minutes=5), created_at=0, expires_at=0,
    )
    HlsPlaybackService._attach_byte_index(session, 7, object(), 300.0)
    assert session.needs_remux is False
    return session


def _fragments(path):
    return HlsPlaybackService._scan_fmp4(path)[1]


def test_a_session_inside_a_file_starts_at_the_fragment_holding_its_start(tmp_path, monkeypatch):
    session = _session(tmp_path, monkeypatch, START + timedelta(seconds=30.4))
    first = session.files[0]
    frags = _fragments(tmp_path / "a.mp4")
    assert first.byte_segments[0]["offset"] == frags[30][0]
    assert first.duration == 30.0
    assert session.total_duration == 90.0
    # The next file follows on the session timeline straight after.
    assert session.files[1].start_offset == 30.0
    assert session.files[1].byte_segments[0]["offset"] == _fragments(tmp_path / "b.mp4")[0][0]


def test_a_session_opens_with_small_pieces_then_the_usual_ones(tmp_path, monkeypatch):
    session = _session(tmp_path, monkeypatch, START)
    durations = [s["duration"] for s in session.files[0].byte_segments]
    fast = HlsPlaybackService.FAST_START_PIECES
    assert durations[:fast] == [1.0] * fast
    assert set(durations[fast:-1]) == {HlsPlaybackService.SEGMENT_DURATION}
    assert sum(durations) == 60.0
    # Only the session's first file opens small.
    assert {s["duration"] for s in session.files[1].byte_segments} == {HlsPlaybackService.SEGMENT_DURATION}
    manifest = HlsPlaybackService.generate_manifest(session)
    assert manifest.count("#EXTINF:1.000,") == fast


def test_a_file_that_ended_before_the_start_is_left_out(tmp_path, monkeypatch):
    # The index lookup also returns the file that just ended.
    session = _session(tmp_path, monkeypatch, START + timedelta(seconds=60))
    assert [f.path for f in session.files] == [str(tmp_path / "b.mp4")]
    assert session.files[0].byte_segments[0]["offset"] == _fragments(tmp_path / "b.mp4")[0][0]
    assert session.total_duration == 60.0


def test_a_session_at_the_head_of_a_file_keeps_the_whole_file(tmp_path, monkeypatch):
    session = _session(tmp_path, monkeypatch, START)
    assert session.files[0].byte_segments[0]["offset"] == _fragments(tmp_path / "a.mp4")[0][0]
    assert session.total_duration == 120.0
