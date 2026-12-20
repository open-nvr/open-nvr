# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The survey's rules, and the two places it meets core.

The rules (what a label is, where a dive ends, which finds are in it)
are tested on plain lists. The app is tested against a client whose
methods are bound to the real SDK signatures, so a rename in the SDK
fails here instead of passing against a fake that accepts anything.
"""
from __future__ import annotations

import csv
import inspect
import io
from datetime import UTC, datetime, timedelta

import pytest
from opennvr_app_sdk.client import Camera, TimelineAPI, VehiclesAPI

import seabed_survey as app_mod
import survey as sv
from seabed_survey import (AppConfig, SeabedSurvey, StoreUnreachable, parse_include,
                           read_survey, settings_from)

T0 = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
NOW = T0 + timedelta(hours=2)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def pose(seconds, depth=5.0, **kw):
    return {"t": at(seconds).isoformat(), "depth_m": depth, "armed": True,
            "lat": None, "lon": None, **kw}


def finding(event_id, seconds, label="bottle_plastic", score=0.8, depth=4.0,
            evidence=True, **where):
    return {"event_id": event_id, "label": label, "score": score,
            "seen_at": at(seconds).isoformat(), "has_evidence": evidence,
            "where": None if depth is None else {"depth_m": depth, "lat": None,
                                                 "lon": None, "heading_deg": 90.0,
                                                 **where}}


# ── what a label is ───────────────────────────────────────────────────


@pytest.mark.parametrize("label,kind,material", [
    ("bottle_plastic", "litter", "plastic"),
    ("container_middle_size_metal", "litter", "metal"),
    ("rope_fiber", "litter", "fiber"),
    ("tube_cement", "litter", "cement"),
    ("animal_fish", "animal", ""),
    ("animal_etc", "animal", ""),
    ("plant", "plant", ""),
    ("branch_wood", "plant", ""),          # wood, but it grew there
    ("furniture_wood", "litter", "wood"),
    ("rov_cable", "vehicle", ""),          # the vehicle's own tether
    ("unknown_instance", "unknown", ""),
    (None, "unknown", ""),
    ("tyre", "litter", "unknown"),         # another model's label is still a find
])
def test_what_a_label_means(label, kind, material):
    info = sv.classify(label)
    assert (info.kind, info.material) == (kind, material)


def test_every_seaclear_label_has_a_place():
    labels = """can_metal tarp_plastic container_plastic bottle_plastic tube_cement plant
        container_middle_size_metal animal_etc animal_sponge bottle_glass wreckage_metal
        unknown_instance pipe_plastic net_plastic animal_shells rope_fiber animal_urchin
        cup_plastic brick_clay bag_plastic sanitaries_plastic clothing_fiber cup_ceramic
        boot_rubber tire_rubber jar_glass rov_cable rov_tortuga branch_wood furniture_wood
        snack_wrapper_plastic lid_plastic cardboard_paper rope_plastic cable_metal
        animal_fish snack_wrapper_paper rov_vehicle_leg rov_bluerov animal_starfish""".split()
    assert len(labels) == 40
    # The app asks the detector to track every one but the vehicle's own parts.
    assert set(sv.SEABED_LABELS) == {n for n in labels if not n.startswith("rov_")}
    assert SeabedSurvey.manifest.tier0_labels == list(sv.SEABED_LABELS)
    kinds = [sv.classify(name) for name in labels]
    assert sum(k.kind == "litter" for k in kinds) == 27
    assert all(k.material in sv.MATERIALS for k in kinds if k.kind == "litter")
    assert sum(k.kind == "animal" for k in kinds) == 6
    assert sum(k.kind == "vehicle" for k in kinds) == 4


# ── dives ─────────────────────────────────────────────────────────────


def test_a_track_is_cut_into_dives():
    poses = ([pose(i, depth=0.0) for i in range(0, 60)]                 # on deck
             + [pose(i, depth=6.0 + i / 100) for i in range(60, 660)]   # dive one
             + [pose(i, depth=0.1) for i in range(660, 720)]            # up for a minute
             + [pose(i, depth=3.0) for i in range(720, 900)]            # same dive
             + [pose(i, depth=0.0) for i in range(900, 2000, 10)]       # out for 18 min
             + [pose(i, depth=9.0) for i in range(2000, 2400)]          # dive two
             + [pose(3000, depth=2.0)])                                 # a dunk
    dives = sv.find_dives(7, "ROV", poses)
    assert [(d.started_at, d.ended_at) for d in dives] == [
        (at(60), at(899)), (at(2000), at(2399))]
    assert dives[0].max_depth_m == pytest.approx(12.59)
    assert dives[0].id == "cam7-20261220T100100"


def test_a_vehicle_with_no_depth_is_diving_while_armed():
    poses = ([pose(i, depth=None, armed=False) for i in range(0, 50)]
             + [pose(i, depth=None, armed=True) for i in range(50, 200)])
    (dive,) = sv.find_dives(1, "ROV", poses)
    assert (dive.started_at, dive.max_depth_m) == (at(50), None)


def test_two_dives_in_one_minute_have_different_ids():
    poses = [pose(i) for i in range(0, 20)] + [pose(i) for i in range(35, 55)]
    a, b = sv.find_dives(1, "ROV", poses, gap_s=10, min_duration_s=10)
    assert a.id != b.id


def test_finds_go_to_their_dive_and_the_rest_are_counted():
    dives = sv.find_dives(1, "ROV", [pose(i) for i in range(100, 400)])
    finds = [sv.to_find(finding(1, 150)), sv.to_find(finding(2, 401.5)),   # within slack
             sv.to_find(finding(3, 20)),                                   # still on deck
             sv.to_find(finding(4, 200, label="animal_fish")),
             sv.to_find(finding(5, 210, label="can_metal")),
             sv.to_find(finding(6, 220))]
    assert sv.assign(dives, finds) == 1
    d = dives[0]
    assert [f.event_id for f in d.finds] == [1, 4, 5, 6, 2]
    assert d.counts() == {"bottle_plastic": 3, "can_metal": 1}
    assert d.by_material() == {"plastic": 3, "metal": 1}
    assert sv.dive_summary(d)["animals"] == 1
    assert sv.dive_summary(d)["most_found"] == "bottle_plastic"


def test_the_csv_has_one_row_per_find_and_blank_for_unknown():
    dives = sv.find_dives(1, "ROV", [pose(i) for i in range(100, 400)])
    sv.assign(dives, [sv.to_find(finding(1, 150, lat=59.9, lon=10.7)),
                      sv.to_find(finding(2, 160, depth=None, score=None))])
    rows = list(csv.DictReader(io.StringIO(sv.to_csv(sv.report_rows(dives[0])))))
    assert [r["event_id"] for r in rows] == ["1", "2"]
    assert (rows[0]["depth_m"], rows[0]["lat"], rows[0]["material"]) == ("4.0", "59.9", "plastic")
    assert (rows[1]["depth_m"], rows[1]["score"], rows[1]["lat"]) == ("", "", "")
    assert rows[0]["time_utc"] == "2026-12-20 10:02:30"


# ── the app against core ──────────────────────────────────────────────


def _bound(real, record, answer):
    sig = inspect.signature(real)

    def call(*a, **kw):
        args = sig.bind(None, *a, **kw)
        args.apply_defaults()
        record.append(dict(list(args.arguments.items())[1:]))
        return answer(args.arguments)
    return call


class _Client:
    """``OpenNVR`` reduced to what this app asks of it. ``poses`` and
    ``findings`` are per camera id; ``down`` makes every read fail."""

    def __init__(self, cameras=(1,), poses=None, findings=None, finding_cap=2000):
        self.cams = [Camera(id=c, handle=f"cam{c}", name=f"ROV {c}", role="",
                            frame_url="") for c in cameras]
        self.poses, self.findings = poses or {}, findings or {}
        self.down = False
        self.calls: list[dict] = []
        self.pictures: list[int] = []
        self.finding_cap = finding_cap
        outer = self

        def answer(name, rows, key, a, limit):
            """What core does: the window's rows oldest first, cut to
            ``limit`` (the newest with ``newest``) and saying so."""
            if outer.down:
                return None
            lo, hi = sv.parse_time(a["start"]), sv.parse_time(a["end"])
            got = sorted((r for r in rows if lo <= sv.parse_time(r[key]) <= hi),
                         key=lambda r: sv.parse_time(r[key]))
            cut = len(got) > limit
            if cut:
                got = got[-limit:] if a["newest"] else got[:limit]
            return {name: got, "truncated": cut}

        class _Vehicles:
            track = staticmethod(_bound(VehiclesAPI.track, self.calls, lambda a: answer(
                "poses", outer.poses.get(a["camera"].id, []), "t", a, a["limit"])))
            findings = staticmethod(_bound(VehiclesAPI.findings, self.calls, lambda a: answer(
                "findings", outer.findings.get(a["camera"].id, []), "seen_at", a,
                outer.finding_cap)))

        class _Timeline:
            @staticmethod
            def evidence(event_id, *, scene=False):
                inspect.signature(TimelineAPI.evidence).bind(None, event_id, scene=scene)
                outer.pictures.append(event_id)
                return None if outer.down else _JPEG

        self.vehicles, self.timeline = _Vehicles(), _Timeline()

    def roster(self):
        return None if self.down else list(self.cams)


def _jpeg() -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (640, 360), (10, 60, 90)).save(out, "JPEG")
    return out.getvalue()


_JPEG = _jpeg()


def _cfg(**kw):
    return AppConfig(opennvr_url="http://core", **kw)


def _dive_client(**kw):
    return _Client(poses={1: [pose(i, depth=4.0 + i / 1000) for i in range(100, 700)]},
                   findings={1: [finding(1, 150), finding(2, 300, label="can_metal"),
                                 finding(3, 310, label="animal_fish"),
                                 finding(4, 320, score=0.3),
                                 finding(5, 20),
                                 finding(6, 500, evidence=False)]}, **kw)


def test_a_survey_is_read_from_core():
    s = read_survey(_dive_client(), _cfg(), now=NOW)
    (d,) = s.dives
    assert (s.cameras, s.outside, s.below_score, s.truncated) == (1, 1, 1, False)
    assert [f.event_id for f in d.finds] == [1, 2, 3, 6]
    assert d.camera_name == "ROV 1" and d.telemetry is True


def test_long_tracks_and_many_finds_are_read_in_parts(monkeypatch):
    """Core caps each answer. A dive longer than one answer must not
    lose either end, and the row at each boundary must not be counted
    twice."""
    monkeypatch.setattr(app_mod, "POSE_PAGE", 250)
    client = _dive_client(finding_cap=2)
    s = read_survey(client, _cfg(), now=NOW)
    (d,) = s.dives
    assert (d.started_at, d.ended_at, s.truncated) == (at(100), at(699), False)
    assert [f.event_id for f in d.finds] == [1, 2, 3, 6]
    assert sum("limit" in c for c in client.calls) >= 3      # the track took parts
    assert all(c["newest"] is True for c in client.calls)


def test_past_the_cap_the_oldest_part_is_left_out_and_said(monkeypatch):
    """Two dives, and room to read only the later one. The newest dive
    is the one being looked at, so it is the one that is kept."""
    monkeypatch.setattr(app_mod, "POSE_PAGE", 150)
    monkeypatch.setattr(app_mod, "MAX_PAGES", 2)
    client = _Client(poses={1: [pose(i) for i in range(100, 400)]
                            + [pose(i) for i in range(3000, 3250)]},
                     findings={1: [finding(1, 150), finding(2, 3100)]})
    s = read_survey(client, _cfg(), now=NOW)
    assert s.truncated is True
    assert s.dives[0].started_at == at(3000) and s.dives[0].ended_at == at(3249)
    assert [f.event_id for f in s.dives[0].finds] == [2]
    app = SeabedSurvey(_cfg(), client=client)
    monkeypatch.setattr(app_mod, "read_survey", lambda c, cfg: read_survey(c, cfg, now=NOW))
    (status,) = app.state_snapshot()["status"]
    assert "oldest part of the look-back is left out" in status["message"]
    assert status["level"] == "warning"


def test_core_not_answering_is_not_an_empty_seabed():
    client = _dive_client()
    client.down = True
    with pytest.raises(StoreUnreachable):
        read_survey(client, _cfg(), now=NOW)


def test_a_camera_with_no_telemetry_still_shows_its_finds():
    client = _Client(findings={1: [finding(1, 100, depth=None), finding(2, 130, depth=None),
                                   finding(3, 2000, depth=None)]})
    s = read_survey(client, _cfg(), now=NOW)
    assert [(d.telemetry, len(d.finds)) for d in s.dives] == [(False, 1), (False, 2)]
    assert s.outside == 0


def test_state_shows_the_latest_dive(monkeypatch):
    monkeypatch.setattr(app_mod, "read_survey",
                        lambda client, cfg: read_survey(client, cfg, now=NOW))
    client = _dive_client()
    app = SeabedSurvey(_cfg(), client=client)
    state = app.state_snapshot()
    assert state["dive_count"] == 1
    assert state["latest"]["litter"] == 3
    assert state["latest"]["classes"] == [
        {"class": "bottle_plastic", "material": "plastic", "count": 2},
        {"class": "can_metal", "material": "metal", "count": 1}]
    assert [r["event_id"] for r in state["latest"]["finds"]] == [6, 2, 1]   # newest first
    pictures = state["latest"]["pictures"]
    assert [p["label"] for p in pictures] == ["can_metal at 4.0 m", "bottle_plastic at 4.0 m"]
    assert all(p["image"].startswith("data:image/jpeg;base64,") for p in pictures)
    (status,) = state["status"]
    assert "1 dive(s)" in status["message"] and status["level"] == "info"
    assert "1 find(s) seen while not diving" in status["message"]
    assert app.not_ready_reason() is None

    # A second look inside refresh_s asks core for nothing, pictures included.
    calls, pictures_read = len(client.calls), list(client.pictures)
    app.state_snapshot()
    assert (len(client.calls), client.pictures) == (calls, pictures_read)


def test_when_core_stops_answering_the_last_survey_stays_and_says_so(monkeypatch):
    monkeypatch.setattr(app_mod, "read_survey",
                        lambda client, cfg: read_survey(client, cfg, now=NOW))
    client = _dive_client()
    app = SeabedSurvey(_cfg(refresh_s=5.0), client=client)
    app.state_snapshot()
    client.down = True
    app._read_at = 0.0                      # the survey has gone stale
    state = app.state_snapshot()
    assert state["dive_count"] == 1 and state["latest"]["litter"] == 3
    assert "not answering" in state["status"][0]["message"]
    assert state["status"][0]["level"] == "warning"
    assert app.not_ready_reason() is not None
    # A report is never built from the stale copy, and the operator is
    # told why (a ValueError's words are what the contract server passes on).
    with pytest.raises(ValueError, match="OpenNVR did not answer"):
        app.on_action("dive_report", {})


def test_nothing_selected_and_nothing_found_read_differently(monkeypatch):
    monkeypatch.setattr(app_mod, "read_survey",
                        lambda client, cfg: read_survey(client, cfg, now=NOW))
    none_picked = SeabedSurvey(_cfg(), client=_Client(cameras=())).state_snapshot()
    assert "no camera selected" in none_picked["status"][0]["message"]
    quiet = SeabedSurvey(_cfg(), client=_Client()).state_snapshot()
    assert "no dives in the last 24 h" in quiet["status"][0]["message"]
    assert quiet["latest"]["litter"] is None and quiet["dive_count"] == 0


def test_the_report_and_the_csv(monkeypatch):
    monkeypatch.setattr(app_mod, "read_survey",
                        lambda client, cfg: read_survey(client, cfg, now=NOW))
    app = SeabedSurvey(_cfg(), client=_dive_client())
    report = app.on_action("dive_report", {})
    assert [r["event_id"] for r in report["results"]] == [1, 2, 6]
    assert report["by_material"] == {"plastic": 2, "metal": 1}
    assert report["dive"]["max_depth_m"] == 4.7
    everything = app.on_action("dive_report", {"include": "all", "dive": report["dive"]["dive"]})
    assert [r["kind"] for r in everything["results"]] == ["litter", "litter", "animal", "litter"]
    out = app.on_action("export_csv", {"include": "litter, animals"})
    assert out["filename"] == "seabed-survey-cam1-20261220T100140.csv" and out["rows"] == 4
    assert out["csv"].splitlines()[0].startswith("dive,camera,time_utc,event_id,class")
    with pytest.raises(ValueError):
        app.on_action("dive_report", {"dive": "cam9-20200101T000000"})
    with pytest.raises(ValueError):
        app.on_action("dive_report", {"include": "fish"})
    with pytest.raises(KeyError):
        app.on_action("delete_everything", {})


def test_settings_are_checked_and_applied_live(monkeypatch):
    monkeypatch.setattr(app_mod, "read_survey",
                        lambda client, cfg: read_survey(client, cfg, now=NOW))
    assert parse_include("all") == list(sv.KINDS)
    with pytest.raises(ValueError):
        settings_from({"lookback_hours": 500})
    with pytest.raises(ValueError):
        settings_from({"min_score": "high"})
    app = SeabedSurvey(_cfg(), client=_dive_client())
    assert app.state_snapshot()["latest"]["litter"] == 3
    app.on_config_update({"min_score": 0.2})
    assert app.state_snapshot()["latest"]["litter"] == 4        # the 0.3 find now counts
    app.on_config_update({"min_score": 7})                      # refused, kept
    assert app.cfg.min_score == 0.2


def test_the_manifest_is_valid_and_points_at_real_state():
    m = SeabedSurvey.manifest.to_dict()
    assert m["id"] == "seabed-survey" and m["subscribes"] is None
    state = SeabedSurvey(_cfg(), client=_Client(cameras=())).state_snapshot()
    for view in m["state_schema"]:
        node = state
        for part in view["path"].split("."):
            assert part in node, f"state has no '{view['path']}' for view {view['name']}"
            node = node[part]
