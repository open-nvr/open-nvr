# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0

"""Lost tracks, id jumps and the recorded frame of a moment (0.18)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from opennvr_app_sdk import (
    Detector, MomentFrames, Point, Tripwire, seen_now, tier0_to_detections,
)
from opennvr_app_sdk.alerts import AlertDispatcher, StdoutChannel
from opennvr_app_sdk.config import BaseAppConfig, load_app_config


def _frame(*tracks):
    return {"schema": "opennvr.tier0.v1", "adapter": "tier0", "camera_id": "cam1",
            "frame": {"w": 100, "h": 100}, "tracks": list(tracks)}


def _track(tid, **extra):
    return {"id": tid, "label": "person", "score": 0.9, "box": [10, 10, 20, 20], **extra}


# ── lost tracks ─────────────────────────────────────────────────────

def test_the_bridge_passes_on_what_the_pipeline_says_about_a_track():
    det, = tier0_to_detections(_frame(_track(1, matched=False, misses=3, since_match_s=1.5)))
    assert (det["matched"], det["misses"], det["since_match_s"]) == (False, 3, 1.5)


def test_an_older_pipeline_without_the_fields_adds_none():
    det, = tier0_to_detections(_frame(_track(1)))
    assert "misses" not in det and "matched" not in det


def test_by_default_every_track_is_bridged():
    assert len(tier0_to_detections(_frame(_track(1, misses=9)))) == 1


def test_a_track_the_detector_has_lost_is_left_out():
    dets = tier0_to_detections(
        _frame(_track(1, misses=0), _track(2, misses=1), _track(3, misses=2), _track(4, misses=7)),
        lost_after_misses=2)
    assert [d["track_id"] for d in dets] == [1, 2]


def test_a_track_not_looked_at_this_frame_is_not_lost():
    dets = tier0_to_detections(_frame(_track(1, matched=False, misses=0)), lost_after_misses=2)
    assert len(dets) == 1


@pytest.mark.parametrize("misses", [None, "3", True, {}])
def test_a_missing_or_junk_miss_count_keeps_the_track(misses):
    assert len(tier0_to_detections(_frame(_track(1, misses=misses)), lost_after_misses=2)) == 1


@pytest.mark.parametrize("limit", [None, 0, -1])
def test_no_limit_keeps_every_track(limit):
    assert len(tier0_to_detections(_frame(_track(1, misses=9)), lost_after_misses=limit)) == 1


def test_seen_now_on_detections_in_hand():
    dets = [{"track_id": 1, "misses": 0}, {"track_id": 2, "misses": 2}, {"track_id": 3}]
    assert [d["track_id"] for d in seen_now(dets)] == [1, 3]
    assert [d["track_id"] for d in seen_now(dets, lost_after_misses=3)] == [1, 2, 3]


class _Seen(Detector):
    def setup(self):
        self.seen = []

    def on_detections(self, camera_id, detections, event):
        self.seen.append([d["track_id"] for d in detections])
        return None


def _detector(**cfg):
    config = BaseAppConfig(nats_url="nats://x", subject_pattern="opennvr.inference.tier0.>",
                           consume_tier0=True, **cfg)
    return _Seen(config, AlertDispatcher([StdoutChannel()]))


def test_a_detector_delivers_every_track_unless_the_config_says_otherwise():
    app = _detector()
    app.handle_event(_frame(_track(1, misses=0), _track(2, misses=5)))
    assert app.seen == [[1, 2]]


def test_a_detector_with_the_setting_never_sees_a_lost_track():
    app = _detector(lost_after_misses=2)
    app.handle_event(_frame(_track(1, misses=0), _track(2, misses=5)))
    assert app.seen == [[1]]


def test_a_frame_of_lost_tracks_only_still_reaches_the_app_as_an_empty_room():
    app = _detector(lost_after_misses=2)
    app.handle_event(_frame(_track(2, misses=5)))
    assert app.seen == [[]]


def test_the_setting_is_read_from_the_config_file(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("nats_url: nats://x\nsubject_pattern: opennvr.inference.tier0.>\nlost_after_misses: 2\n")
    assert load_app_config(str(path), BaseAppConfig).lost_after_misses == 2
    path.write_text("nats_url: nats://x\nsubject_pattern: opennvr.inference.tier0.>\nlost_after_misses: two\n")
    with pytest.raises(ValueError, match="lost_after_misses"):
        load_app_config(str(path), BaseAppConfig)


# ── an id that jumps ────────────────────────────────────────────────

def test_a_step_across_the_wire_is_a_crossing_with_or_without_a_limit():
    wire = Tripwire.from_config("door", [0.5, 0.0], [0.5, 1.0], max_step=0.3)
    assert wire.crossing(Point(0.45, 0.5), Point(0.55, 0.5)) == "a_to_b"


def test_an_id_that_jumps_across_the_picture_is_not_a_crossing():
    wire = Tripwire.from_config("door", [0.5, 0.0], [0.5, 1.0], max_step=0.3)
    assert wire.crossing(Point(0.1, 0.5), Point(0.9, 0.5)) is None


def test_without_a_limit_a_long_move_still_counts_as_before():
    wire = Tripwire.from_config("door", [0.5, 0.0], [0.5, 1.0])
    assert wire.crossing(Point(0.1, 0.5), Point(0.9, 0.5)) == "a_to_b"


def test_a_move_of_exactly_the_limit_counts():
    wire = Tripwire.from_config("door", [500, 0], [500, 1000], max_step=200)
    assert wire.crossing(Point(400, 500), Point(600, 500)) == "a_to_b"


@pytest.mark.parametrize("bad", [0, -1])
def test_a_limit_that_refuses_every_move_is_an_error(bad):
    with pytest.raises(ValueError, match="max_step"):
        Tripwire.from_config("door", [0, 0], [1, 1], max_step=bad)


# ── the recorded frame of a moment ──────────────────────────────────

class _Recordings:
    def __init__(self, nvr, camera):
        self.nvr, self.camera = nvr, camera

    def frame_at(self, at):
        self.nvr.asked.append((self.camera, at))
        answer = self.nvr.answers.pop(0) if self.nvr.answers else None
        if isinstance(answer, Exception):
            raise answer
        return answer


class _Nvr:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def recordings(self, camera):
        return _Recordings(self, camera)


def test_a_moment_is_not_asked_for_before_it_is_due():
    nvr = _Nvr(b"jpeg")
    frames = MomentFrames(nvr, retry_after=(30, 60))
    assert frames.want(7, 1000.0, ref="a") is True
    assert frames.collect(now=1029.0) == [] and nvr.asked == []
    assert frames.collect(now=1030.0) == [("a", b"jpeg")]
    assert nvr.asked == [(7, datetime.fromtimestamp(1000.0, timezone.utc))]
    assert len(frames) == 0


def test_a_frame_not_readable_yet_is_asked_for_again_then_given_up():
    nvr = _Nvr(None, None)
    frames = MomentFrames(nvr, retry_after=(30, 60))
    frames.want(7, 1000.0, ref="a")
    assert frames.collect(now=1030.0) == [] and len(frames) == 1
    assert frames.collect(now=1059.0) == [] and len(nvr.asked) == 1
    assert frames.collect(now=1060.0) == [] and len(nvr.asked) == 2
    assert len(frames) == 0
    assert frames.collect(now=5000.0) == [] and len(nvr.asked) == 2


def test_the_second_asking_can_succeed():
    nvr = _Nvr(None, b"late")
    frames = MomentFrames(nvr, retry_after=(30, 60))
    frames.want(7, 1000.0, ref="a")
    frames.collect(now=1030.0)
    assert frames.collect(now=1060.0) == [("a", b"late")]


def test_a_failed_call_counts_as_not_readable_yet():
    nvr = _Nvr(RuntimeError("core is down"), b"ok")
    frames = MomentFrames(nvr, retry_after=(30, 60))
    frames.want(7, 1000.0, ref="a")
    assert frames.collect(now=1030.0) == []
    assert frames.collect(now=1060.0) == [("a", b"ok")]


def test_no_retry_times_asks_for_nothing():
    nvr = _Nvr(b"jpeg")
    frames = MomentFrames(nvr, retry_after=())
    assert frames.want(7, 1000.0) is False
    assert frames.collect(now=9999.0) == [] and nvr.asked == []


def test_the_waiting_list_is_bounded_and_drops_the_oldest():
    nvr = _Nvr(b"1", b"2")
    frames = MomentFrames(nvr, retry_after=(30,), max_waiting=2)
    for n in range(3):
        frames.want(7, 1000.0 + n, ref=n)
    assert len(frames) == 2
    assert [ref for ref, _ in frames.collect(now=2000.0)] == [1, 2]


def test_the_clock_is_used_when_no_time_is_given():
    nvr = _Nvr(b"jpeg")
    now = [1000.0]
    frames = MomentFrames(nvr, retry_after=(30,), clock=lambda: now[0])
    frames.want(7, 1000.0, ref="a")
    assert frames.collect() == []
    now[0] = 1031.0
    assert frames.collect() == [("a", b"jpeg")]


def test_due_counts_without_asking():
    nvr = _Nvr(b"jpeg")
    frames = MomentFrames(nvr, retry_after=(30,))
    frames.want(7, 1000.0, ref="a")
    frames.want(7, 1010.0, ref="b")
    assert (frames.due(now=1029.0), frames.due(now=1030.0), frames.due(now=1040.0)) == (0, 1, 2)
    assert nvr.asked == [] and len(frames) == 2
