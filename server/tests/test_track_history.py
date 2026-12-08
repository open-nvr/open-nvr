# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Detection boxes kept with the recordings, for playback.

Pinned: a frame is filed under its CAPTURE time (not publish time), what
is read back is what the live overlay drew, a torn file loses only its
torn tail, and boxes are pruned with the footage they describe.
"""
import gzip
import os
import sys
from datetime import UTC, datetime, timedelta

from cryptography.fernet import Fernet

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

from services import track_history as th  # noqa: E402

T0 = int(datetime(2026, 12, 3, 10, 59, 59, tzinfo=UTC).timestamp() * 1000)


def _payload(label="person", box=(0.1, 0.2, 0.3, 0.4), **extra):
    t = {"id": 7, "label": label, "score": 0.91, "box": list(box), "stationary": False}
    t.update(extra)
    return {"schema": "opennvr.overlay.tracks.v1", "calibrating": False, "tracks": [t]}


def _writer(tmp_path):
    return th.TrackHistoryWriter(root_fn=lambda: tmp_path)


# ─── when a frame happened ──────────────────────────────────────────────


def test_capture_time_wins_over_publish_time():
    """wall_ts is after inference; the box must sit on the frame it was
    detected in, which capture_wall_ts names."""
    raw = {"capture_wall_ts": 1_764_756_000.25, "wall_ts": 1_764_756_000.9}
    assert th.frame_time_ms(raw) == 1_764_756_000_250


def test_an_older_detector_without_capture_time_falls_back_to_wall_ts():
    assert th.frame_time_ms({"wall_ts": 1_764_756_000.9, "ts": 1234.5}) == 1_764_756_000_900


def test_an_app_envelope_iso_time_is_understood():
    assert th.frame_time_ms({"wall_ts": "2026-12-03T10:00:00Z"}) == int(
        datetime(2026, 12, 3, 10, tzinfo=UTC).timestamp() * 1000)


def test_a_monotonic_reading_is_never_taken_for_a_date():
    assert th.frame_time_ms({"ts": 1234.5}, now_ms=42) == 42


# ─── write → read ───────────────────────────────────────────────────────


def test_frames_read_back_as_the_overlay_drew_them(tmp_path):
    w = _writer(tmp_path)
    w.record(3, "tier0", _payload(), {"wall_ts": T0 / 1000})
    w.record(3, "app:anpr", _payload(label="KA01AB1234", track=7, layer="Plates"),
             {"wall_ts": (T0 + 200) / 1000})
    assert th.TrackHistoryWriter.write(w.take()) == {}

    frames = th.read_frames(3, T0 - 1000, T0 + 1000, root=tmp_path)
    assert [f["source"] for f in frames] == ["tier0", "app:anpr"]
    tier0, app = frames
    assert tier0["t"] == T0
    assert tier0["tracks"] == [{"id": 7, "label": "person", "score": 0.91,
                                "box": [0.1, 0.2, 0.3, 0.4], "stationary": False}]
    assert app["tracks"][0]["track"] == 7
    assert app["tracks"][0]["layer"] == "Plates"


def test_a_window_across_the_hour_reads_both_hour_files(tmp_path):
    w = _writer(tmp_path)
    w.record(1, "tier0", _payload(), {"wall_ts": T0 / 1000})              # 10:59:59
    w.record(1, "tier0", _payload(), {"wall_ts": (T0 + 2000) / 1000})     # 11:00:01
    th.TrackHistoryWriter.write(w.take())
    assert len(list((tmp_path / "cam-1" / "2026-12-03").glob("*.jsonl.gz"))) == 2
    frames = th.read_frames(1, T0 - 10, T0 + 5000, root=tmp_path)
    assert [f["t"] for f in frames] == [T0, T0 + 2000]


def test_the_window_bounds_are_honoured(tmp_path):
    w = _writer(tmp_path)
    for i in range(5):
        w.record(1, "tier0", _payload(), {"wall_ts": (T0 - 4000 + i * 1000) / 1000})
    th.TrackHistoryWriter.write(w.take())
    frames = th.read_frames(1, T0 - 3000, T0 - 1000, root=tmp_path)
    assert [f["t"] for f in frames] == [T0 - 3000, T0 - 2000]


def test_appends_from_several_flushes_all_read_back(tmp_path):
    w = _writer(tmp_path)
    for i in range(3):
        w.record(1, "tier0", _payload(), {"wall_ts": (T0 - 3000 + i * 1000) / 1000})
        th.TrackHistoryWriter.write(w.take())
    assert len(th.read_frames(1, T0 - 5000, T0 + 1, root=tmp_path)) == 3


def test_a_torn_last_append_loses_only_the_torn_part(tmp_path):
    w = _writer(tmp_path)
    w.record(1, "tier0", _payload(), {"wall_ts": (T0 - 1000) / 1000})
    th.TrackHistoryWriter.write(w.take())
    path = th.hour_file(tmp_path, 1, T0 - 1000)
    whole = gzip.compress(b'{"t":1,"s":"tier0","k":[]}\n')
    with open(path, "ab") as f:
        f.write(whole[: len(whole) // 2])   # the writer was mid-append
    frames = th.read_frames(1, T0 - 5000, T0 + 1, root=tmp_path)
    assert [f["t"] for f in frames] == [T0 - 1000]


def test_no_file_is_no_frames(tmp_path):
    assert th.read_frames(9, T0, T0 + 60_000, root=tmp_path) == []


def test_a_disk_that_refuses_keeps_the_lines_for_the_next_pass(tmp_path):
    blocker = tmp_path / "cam-1"
    blocker.write_text("not a directory")    # mkdir under it fails
    w = _writer(tmp_path)
    w.record(1, "tier0", _payload(), {"wall_ts": T0 / 1000})
    failed = th.TrackHistoryWriter.write(w.take())
    assert sum(len(v) for v in failed.values()) == 1
    w.requeue(failed)
    blocker.unlink()
    assert th.TrackHistoryWriter.write(w.take()) == {}
    assert len(th.read_frames(1, T0, T0 + 1, root=tmp_path)) == 1


def test_the_buffer_is_bounded_while_the_disk_refuses(tmp_path, monkeypatch):
    monkeypatch.setattr(th, "MAX_PENDING_LINES", 10)
    w = _writer(tmp_path)
    for i in range(25):
        w.record(1, "tier0", _payload(), {"wall_ts": (T0 + i * 3_600_000) / 1000})
    assert w._count <= 10
    assert w.dropped >= 15


# ─── who keeps boxes ────────────────────────────────────────────────────


def test_the_site_switch_and_a_camera_opt_out_both_stop_keeping(monkeypatch, tmp_path):
    w = _writer(tmp_path)
    monkeypatch.setattr(th, "_writer", w)
    monkeypatch.setattr(th, "history_enabled", lambda: True)
    monkeypatch.setattr(th, "_policy", th._Policy())

    th.set_policy(True, frozenset({2}))
    th.record(1, "tier0", _payload(), {"wall_ts": T0 / 1000})
    th.record(2, "tier0", _payload(), {"wall_ts": T0 / 1000})   # opted out
    assert {p.parts[-3] for p in w.take()} == {"cam-1"}

    th.set_policy(False, frozenset())                            # site off
    th.record(1, "tier0", _payload(), {"wall_ts": T0 / 1000})
    assert w.take() == {}

    th.set_policy(True, frozenset())
    monkeypatch.setattr(th, "history_enabled", lambda: False)    # .env master off
    th.record(1, "tier0", _payload(), {"wall_ts": T0 / 1000})
    assert w.take() == {}


def test_a_saved_change_is_read_at_the_next_pass_not_after_the_ttl(monkeypatch):
    monkeypatch.setattr(th, "_policy", th._Policy())
    assert th.policy_due(), "never loaded: load at once"
    th.set_policy(True, frozenset())
    assert not th.policy_due()
    # A hair past the TTL: (t + 30) - t is 29.99999... for some monotonic
    # readings, so landing exactly on it failed now and then in CI.
    assert th.policy_due(now=th._policy.loaded_at + th.POLICY_TTL_S + 0.001)
    th.invalidate_policy()
    assert th.policy_due()


# ─── retention ──────────────────────────────────────────────────────────


def _hours(tmp_path, cam, *hours):
    w = _writer(tmp_path)
    for h in hours:
        w.record(cam, "tier0", _payload(), {"wall_ts": h.timestamp()})
    th.TrackHistoryWriter.write(w.take())


def _left(tmp_path, cam):
    return sorted(p.relative_to(tmp_path / f"cam-{cam}").as_posix()
                  for p in (tmp_path / f"cam-{cam}").rglob("*.jsonl.gz"))


def test_boxes_older_than_the_oldest_footage_go(tmp_path):
    now = datetime(2026, 12, 3, 12, tzinfo=UTC)
    _hours(tmp_path, 1, now - timedelta(hours=5, minutes=30), now - timedelta(hours=2, minutes=30),
           now - timedelta(minutes=30))
    # Oldest clip starts 02:40 into hour 09 → hour 09 stays, hour 06 goes.
    oldest = {1: datetime(2026, 12, 3, 9, 40, tzinfo=UTC)}
    assert th.prune(oldest_footage=oldest, age_cutoff=None, now=now, root=tmp_path) == 1
    assert _left(tmp_path, 1) == ["2026-12-03/09.jsonl.gz", "2026-12-03/11.jsonl.gz"]


def test_a_camera_with_no_footage_keeps_a_day_then_loses_its_boxes(tmp_path):
    now = datetime(2026, 12, 3, 12, tzinfo=UTC)
    _hours(tmp_path, 2, now - timedelta(days=2), now - timedelta(hours=3))
    th.prune(oldest_footage={}, age_cutoff=None, now=now, root=tmp_path)
    assert _left(tmp_path, 2) == ["2026-12-03/09.jsonl.gz"]


def test_without_the_index_the_age_cutoff_decides_and_empty_dirs_go(tmp_path):
    now = datetime(2026, 12, 3, 12, tzinfo=UTC)
    _hours(tmp_path, 3, now - timedelta(days=40))
    th.prune(oldest_footage=None, age_cutoff=now - timedelta(days=30), now=now, root=tmp_path)
    assert not (tmp_path / "cam-3").exists()


def test_keep_forever_keeps_everything(tmp_path):
    now = datetime(2026, 12, 3, 12, tzinfo=UTC)
    _hours(tmp_path, 4, now - timedelta(days=400))
    assert th.prune(oldest_footage=None, age_cutoff=None, now=now, root=tmp_path) == 0
    assert len(_left(tmp_path, 4)) == 1


# ─── the consumer feeds it ──────────────────────────────────────────────


def test_the_tier0_consumer_queues_what_it_publishes(monkeypatch, tmp_path):
    import asyncio
    import json
    from types import SimpleNamespace

    from services import event_bus_service
    from services import live_state as ls_mod
    from services import tier0_track_consumer as tc

    async def _publish_tracks(**kw):
        return None

    w = _writer(tmp_path)
    monkeypatch.setattr(th, "_writer", w)
    monkeypatch.setattr(th, "history_enabled", lambda: True)
    monkeypatch.setattr(event_bus_service, "publish_tracks", _publish_tracks)
    monkeypatch.setattr(ls_mod, "_instance", ls_mod.LiveState())
    monkeypatch.setattr(ls_mod, "load_zones", lambda cid: None)
    monkeypatch.setattr(tc, "_overlay_enabled", lambda: True)

    async def _no_live_state(*a, **k):
        return None

    monkeypatch.setattr(tc, "_update_live_state", _no_live_state)
    import services.camera_scope as cs
    monkeypatch.setattr(cs, "camera_id_from_handle", lambda h: 5 if h == "cam5" else None)
    raw = {"camera_id": "cam5", "capture_wall_ts": T0 / 1000, "wall_ts": T0 / 1000 + 0.4,
           "frame": {"w": 100, "h": 100},
           "tracks": [{"id": 1, "label": "person", "score": 0.9, "box": [10, 10, 50, 90],
                       "matched": True}]}
    asyncio.run(tc._handle_message(SimpleNamespace(data=json.dumps(raw).encode(),
                                                   subject="opennvr.inference.tier0.cam5.completed")))
    th.TrackHistoryWriter.write(w.take())
    frames = th.read_frames(5, T0 - 1, T0 + 1, root=tmp_path)
    assert len(frames) == 1 and frames[0]["source"] == "tier0"
    assert frames[0]["tracks"][0]["box"] == [0.1, 0.1, 0.4, 0.8]
