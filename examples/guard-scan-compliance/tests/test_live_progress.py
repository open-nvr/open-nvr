# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The live view: what is being screened, while it is being screened.

Two halves. The engine says which screenings are under way, what is
done and which surface the wand is on now; the app decides when that is
worth a bus message. Neither may get in the way of the rule itself.
"""
from __future__ import annotations

import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_scan_rules import FULL, Engine  # noqa: E402


def test_a_screening_under_way_says_what_is_done_and_what_is_next():
    e = Engine()
    now = e.run([(20, "left_arm", True, True), (3, "right_arm", True, True)])
    live = e.engine.live_progress(now)
    assert len(live) == 1
    row = live[0]
    assert row["done"][0] == "Left arm"
    assert row["current"] == "Right arm"
    assert "Back" in row["missing"] and "Left arm" not in row["missing"]
    assert row["elapsed_s"] > 20
    assert row["started_at"]


def test_a_passer_by_is_not_shown():
    """Below the shortest real screening most sessions are people the
    wand swung past; a row that blinks in and out for each is noise."""
    e = Engine()
    now = e.run([(1, "left_arm", True, True)])
    assert e.engine.live_progress(now) == []


def test_a_finished_screening_leaves_the_live_view():
    e = Engine()
    now = e.run(FULL)
    assert e.screenings                      # it was ruled on
    assert e.engine.live_progress(now) == []


# ── the app: when to say it ──────────────────────────────────────────

APP_SRC = (Path(__file__).resolve().parents[1]
           / "guard_scan_compliance.py").read_text(encoding="utf-8")


def _publish_progress():
    start = APP_SRC.index("    def publish_progress(")
    end = APP_SRC.index("    def on_session_log(", start)
    ns = {"log": SimpleNamespace(debug=lambda *a, **k: None),
          "PROGRESS_EVENT": "screening.progress.v1", "PROGRESS_BEAT_S": 2.0}
    exec(compile(textwrap.dedent(APP_SRC[start:end]), "<app>", "exec"), ns)  # noqa: S102
    return ns["publish_progress"]


class _Bus:
    def __init__(self):
        self.sent = []

    def publish(self, schema, *, camera_id, payload):
        self.sent.append((schema, camera_id, payload))


def _row(done=(), current=None):
    return {"session": "s1", "done": list(done), "current": current, "flagged": False}


def test_progress_is_sent_on_change_and_as_a_heartbeat_not_every_frame():
    publish = _publish_progress()
    app = SimpleNamespace(_progress_last={}, events=_Bus())
    live = [[]]
    engine = SimpleNamespace(live_progress=lambda now: live[0])

    publish(app, "cam4", engine, 0.0)
    assert app.events.sent == []             # nothing open: say nothing

    live[0] = [_row(current="Left arm")]
    for t in (1.0, 1.1, 1.2, 1.3):           # ten frames a second, no change
        publish(app, "cam4", engine, t)
    assert len(app.events.sent) == 1

    live[0] = [_row(done=["Left arm"], current="Right arm")]
    publish(app, "cam4", engine, 1.4)        # a change goes at once
    assert len(app.events.sent) == 2

    publish(app, "cam4", engine, 3.5)        # still open: the heartbeat
    assert len(app.events.sent) == 3

    live[0] = []
    publish(app, "cam4", engine, 3.6)        # closed: one empty message
    publish(app, "cam4", engine, 9.0)        # and then silence
    assert len(app.events.sent) == 4
    schema, cam, payload = app.events.sent[-1]
    assert schema == "screening.progress.v1" and cam == "cam4"
    assert payload["screenings"] == []


def test_a_broken_progress_never_stops_the_rule():
    publish = _publish_progress()
    app = SimpleNamespace(_progress_last={}, events=_Bus())

    def boom(now):
        raise RuntimeError("bad")

    publish(app, "cam4", SimpleNamespace(live_progress=boom), 1.0)
    assert app.events.sent == []
