# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""To the person instead of the point: the picture-to-ground projection,
who is where, and a drone that keeps after one of them."""
from __future__ import annotations

import asyncio
import json
import math

import pytest

from dispatch.geo import distance_m
from dispatch.ground import Ground, Spot
from dispatch.mission import ENROUTE, HOLDING, ON_SCENE, RETURNING
from dispatch.sightings import KEEP_S, Sightings, track_key
from drone_dispatch import DroneDispatch, parse_config
from tests.conftest import GUIDED, HOME, POOL, Link, app_arms, feed, report_fence

M = math.radians(1) * 6_371_000.0
W, H = 1280, 720


def world(x, y):
    """(lat, lon) of a place x metres east and y north of the Pool's point."""
    return (POOL.lat + y / M, POOL.lon + x / (M * math.cos(math.radians(POOL.lat))))


def picture(x, y, height=6.0, tilt=math.radians(15), focal=0.9):
    """Where a real pinhole camera sees that place: it stands 20 m south of
    the point, ``height`` up, looking north and ``tilt`` down."""
    d = y + 20.0
    depth = d * math.cos(tilt) + height * math.sin(tilt)
    down = height * math.cos(tilt) - d * math.sin(tilt)
    return (0.5 + focal * x / depth, 0.5 + focal * (W / H) * down / depth)


CORNERS = [(-6, -8), (6, -8), (-15, 25), (15, 25)]


def spots(places=CORNERS):
    return [Spot(*picture(x, y), *world(x, y)) for x, y in places]


# ── the projection ─────────────────────────────────────────────────


def test_a_real_cameras_picture_maps_back_to_the_ground():
    g = Ground(spots())
    for x, y in [(0, 0), (-5, 3), (7, 12), (0, 24)]:
        assert distance_m(g.locate(*picture(x, y)), world(x, y)) < 0.05


def test_the_spots_may_be_given_in_any_order():
    g = Ground(spots(CORNERS[::-1]))
    assert distance_m(g.locate(*picture(3, 5)), world(3, 5)) < 0.05


def test_more_spots_are_averaged_and_the_worst_error_is_kept():
    s = spots([*CORNERS, (0, 5)])
    off = world(1.0, 5)                         # surveyed a metre wrong
    g = Ground([*s[:4], Spot(s[4].u, s[4].v, *off)])
    assert 0.1 < g.error_m < 1.0
    assert distance_m(g.locate(*picture(0, 5)), world(0, 5)) < 1.0


def test_nothing_is_said_about_ground_that_was_not_surveyed():
    g = Ground(spots())
    assert g.locate(0.5, 0.02) is None                      # sky
    assert g.locate(*picture(0, 27)) is None                # just beyond the spots
    assert g.locate(*picture(0, 80)) is None
    assert g.locate(float("nan"), 0.5) is None


@pytest.mark.parametrize("bad, says", [
    (spots()[:3], "at least 4"),
    (spots([(0, -8), (0, 0), (0, 10), (0, 25)]), "one line"),
    (spots([(-8, -8), (0, -8), (8, -8), (0, 25)]), "one line"),
    ([Spot(s.u, s.v, POOL.lat, POOL.lon) for s in spots()], "one place"),
])
def test_spots_that_cannot_give_a_projection_are_refused(bad, says):
    with pytest.raises(ValueError, match=says):
        Ground(bad)


def test_swapped_spots_are_refused():
    s = spots()
    swapped = [Spot(s[1].u, s[1].v, s[0].lat, s[0].lon), Spot(s[0].u, s[0].v, s[1].lat, s[1].lon), *s[2:]]
    with pytest.raises(ValueError, match="do not fit"):
        Ground(swapped)
    five = spots([*CORNERS, (0, 5)])
    five[4] = Spot(five[4].u, five[4].v, *world(12, 20))
    with pytest.raises(ValueError, match="do not fit"):
        Ground(five)


# ── who is where ───────────────────────────────────────────────────


def frame(*people, camera="cam3", **extra):
    """A Tier-0 frame: a 1.7 m tall box standing on each (track, x, y)."""
    tracks = []
    for tid, x, y in people:
        u, v = picture(x, y)
        tracks.append({"id": tid, "label": "person", "score": 0.8, "misses": 0,
                       "box": [u * W - 15, v * H - 80, u * W + 15, v * H], **extra})
    return {"schema": "opennvr.tier0.v1", "camera_id": camera, "frame": {"w": W, "h": H},
            "tracks": tracks}


def test_a_persons_feet_say_where_they_are():
    s = Sightings({"cam3": Ground(spots())})
    s.update(frame((7, 4, 10)), 1.0)
    assert distance_m(s.last("cam3", "7", 1.0).at, world(4, 10)) < 0.05
    assert s.last("cam3", "7", 2.0 + KEEP_S) is None


def test_what_is_not_a_person_on_the_ground_now_is_left_out():
    s = Sightings({"cam3": Ground(spots())})
    s.update(frame((1, 0, 0), label="car"), 1.0)
    s.update(frame((2, 0, 0), misses=3), 1.0)                       # coasting on an old box
    s.update(frame((3, 0, 0), box=[600, 300, 640, H]), 1.0)         # the feet are out of frame
    s.update(frame((4, 0, 0), camera="cam9"), 1.0)                  # no ground for that camera
    assert s.in_view("cam3", 1.0) == []


@pytest.mark.parametrize("junk", [
    {}, {"camera_id": "cam3"}, {"camera_id": "cam3", "frame": 3, "tracks": []},
    {"camera_id": "cam3", "frame": {"w": 0, "h": 0}, "tracks": [{"id": 1, "label": "person", "box": [1, 2, 3, 4]}]},
    {"camera_id": "cam3", "frame": {"w": W, "h": H}, "tracks": ["x", None, {"label": "person"},
                                                                {"id": 1, "label": "person", "box": "abcd"},
                                                                {"id": 1, "label": "person",
                                                                 "box": [float("nan")] * 4}]},
])
def test_junk_on_the_bus_is_skipped(junk):
    s = Sightings({"cam3": Ground(spots())})
    s.update(junk, 1.0)
    assert s.in_view("cam3", 1.0) == []


def test_an_alert_without_a_track_names_nobody():
    assert track_key(12) == track_key("12") == "12"
    for none in (None, "", "{track_id}", "label:person"):
        assert track_key(none) is None


# ── the config ─────────────────────────────────────────────────────


def config(**point):
    ground = [{"image": [s.u, s.v], "lat": s.lat, "lon": s.lon} for s in spots()]
    return {"vehicle": {"name": "patrol-1", "connection": "tcp:sitl:5762"},
            "nats_url": "nats://bus:4222",
            "points": [{"camera": 3, "name": "Pool", "lat": POOL.lat, "lon": POOL.lon,
                        "ground": ground, "follow": True, **point}]}


@pytest.mark.parametrize("change, says", [
    ({"ground": None}, "needs that point's 'ground'"),
    ({"ground": "yes"}, "is a list"),
    ({"ground": [{"image": [0.5], "lat": 1, "lon": 1}]}, "image"),
    ({"ground": [{"image": [640, 360], "lat": 1, "lon": 1}]}, "between 0 and 1"),
    ({"ground": [{"image": [0.5, 0.5], "lat": 1, "lon": 1}]}, "more than 1000 m"),
    ({"follow": "sometimes"}, "true or false"),
])
def test_a_ground_that_cannot_work_is_refused_at_start(change, says):
    with pytest.raises(ValueError, match=says):
        parse_config(config(**change))


def test_a_ground_needs_the_bus():
    with pytest.raises(ValueError, match="nats_url"):
        parse_config({**config(), "nats_url": None})


def test_following_is_off_unless_asked_for():
    c = config()
    del c["points"][0]["follow"]
    assert parse_config(c).follow == frozenset()


# ── the drone ──────────────────────────────────────────────────────


class Rig:
    def __init__(self, vehicle, **point):
        self.t, self.vehicle, self.link = 0.0, vehicle, Link()
        self.app = DroneDispatch(parse_config(config(**point)), link=self.link, clock=lambda: self.t)
        self.app._bus_state()["connected"] = True
        feed(self.app.tel, vehicle, 0.0, armed=False, mode=0)
        report_fence(self.app.tel, vehicle)

    def see(self, *people):
        self.app._handle_raw(json.dumps(frame(*people)).encode())

    def fly(self, seconds, at, *people):
        """The drone is at ``at`` and the camera sees ``people``, ``seconds`` on."""
        self.t += seconds
        feed(self.app.tel, self.vehicle, self.t, armed=True, mode=GUIDED, at=at, rel=30)
        if people:
            self.see(*people)
        self.app.tick(self.link)

    def take_off(self, *people, **params):
        out = self.app.on_action("dispatch", {"camera": "3", "_actor": "asha", **params})
        assert out["ok"], out
        app_arms(self.app.mission, self.app.tel, self.vehicle, self.t + 1)
        self.t += 1
        self.fly(1, HOME, *people)              # armed: climbing
        self.fly(1, HOME, *people)              # at its height: on the way
        assert self.app.mission.phase == ENROUTE
        return out

    @property
    def goal(self):
        lat, lon, _ = self.link.gotos()[-1]
        return lat, lon

    @property
    def notes(self):
        return [n for _, _, n in self.app.mission.events]


def test_the_drone_goes_to_the_alerts_person_among_several(vehicle):
    r = Rig(vehicle)
    r.see((7, -5, 3), (8, 6, 12))
    out = r.take_off(track_id="8")
    assert out["to"] == "the person at Pool" and "seen 0 s ago" in out["aim"]
    assert distance_m(r.goal, world(6, 12)) < 0.1


def test_the_one_person_in_view_needs_no_track(vehicle):
    r = Rig(vehicle)
    r.see((7, -5, 3))
    r.take_off(track_id="{track_id}")                       # as a workflow leaves it
    assert distance_m(r.goal, world(-5, 3)) < 0.1


@pytest.mark.parametrize("people, params, says", [
    ([], {}, "nobody is in view"),
    ([(7, -5, 3), (8, 6, 12)], {}, "2 people are in view"),
    ([(7, -5, 3)], {"track_id": "99"}, "alert's person was not seen"),
])
def test_never_a_guess_the_surveyed_point_instead(vehicle, people, params, says):
    r = Rig(vehicle)
    r.see(*people)
    out = r.take_off(*people, **params)
    assert out["to"] == "Pool" and says in out["aim"]
    assert any(says in n for n in r.notes)
    assert r.goal == pytest.approx(POOL.at)
    r.fly(5, HOME, (7, 5, 20))                              # and nobody is followed
    assert r.goal == pytest.approx(POOL.at)


def test_a_silent_bus_is_named_as_the_reason(vehicle):
    r = Rig(vehicle)
    r.app._bus_state()["connected"] = False
    assert "detections are not arriving" in r.take_off()["aim"]


def test_a_person_outside_the_drones_fence_is_not_flown_to(vehicle):
    r = Rig(vehicle)
    r.app.tel.update(vehicle.param("FENCE_RADIUS", 110), 0.0)       # the point is 100 m out
    r.see((7, 0, 20))
    out = r.take_off(track_id="7")
    assert out["to"] == "Pool" and "geofence" in out["aim"]


def test_a_person_far_from_the_point_is_not_flown_to(vehicle):
    r = Rig(vehicle)
    r.app.cfg.limits.follow_radius_m = 10.0
    r.see((7, 0, 20))
    out = r.take_off(track_id="7")
    assert out["to"] == "Pool" and "20 m from it, the limit is 10 m" in out["aim"]


def test_a_person_who_walks_out_of_the_fence_is_not_followed_there(vehicle):
    r = Rig(vehicle)
    r.app.tel.update(vehicle.param("FENCE_RADIUS", 110), 0.0)
    r.see((7, 0, 0))
    r.take_off((7, 0, 0), track_id="7")
    r.fly(4, HOME, (7, 0, 20))
    assert distance_m(r.goal, world(0, 0)) < 0.1
    assert sum("not following further" in n for n in r.notes) == 1


def test_the_drone_follows_on_the_way_and_on_scene(vehicle):
    r = Rig(vehicle)
    r.see((7, 0, 0))
    r.take_off((7, 0, 0), track_id="7")
    r.fly(4, HOME, (7, 4, 6))
    assert distance_m(r.goal, world(4, 6)) < 0.1
    r.fly(4, world(4, 6), (7, 4, 6))
    assert r.app.mission.phase == ON_SCENE
    r.fly(4, world(4, 6), (7, 8, 14))
    assert r.app.mission.phase == ON_SCENE and distance_m(r.goal, world(8, 14)) < 0.1
    assert r.app.state_snapshot()["dispatch"]["following"] == {"track": "7", "in_sight": True}
    # One line however often the person moves: each note is an alert to somebody.
    assert sum("following" in n for n in r.notes) == 1
    # The time on scene is still counted from the arrival.
    r.fly(301, world(8, 14), (7, 0, 20))
    assert r.app.mission.phase == RETURNING


def test_a_step_aside_does_not_move_the_drone(vehicle):
    r = Rig(vehicle)
    r.see((7, 0, 0))
    r.take_off((7, 0, 0), track_id="7")
    r.fly(4, HOME, (7, 1, 1))
    assert distance_m(r.goal, world(0, 0)) < 0.1


def test_without_follow_it_stays_with_the_place_it_was_sent_to(vehicle):
    r = Rig(vehicle, follow=False)
    r.see((7, 0, 0))
    r.take_off((7, 0, 0), track_id="7")
    r.fly(4, HOME, (7, 8, 14))
    assert distance_m(r.goal, world(0, 0)) < 0.1
    assert r.app.state_snapshot()["dispatch"]["following"] is None
    # A new yes takes it to where the person is now.
    assert r.app.on_action("dispatch", {"camera": "3", "track_id": "7"})["result"] == "retargeted"
    r.fly(1, HOME)
    assert distance_m(r.goal, world(8, 14)) < 0.1


def test_nobody_else_is_followed_when_the_person_is_lost(vehicle):
    r = Rig(vehicle)
    r.see((7, 0, 0))
    r.take_off((7, 0, 0), track_id="7")
    r.fly(6, HOME, (8, 8, 14))
    r.fly(6, HOME, (8, 8, 20))
    assert distance_m(r.goal, world(0, 0)) < 0.1
    assert r.app.state_snapshot()["dispatch"]["following"]["in_sight"] is False
    assert sum("lost sight" in n for n in r.notes) == 1
    r.fly(1, HOME, (7, 5, 10))                              # the same person again
    r.fly(3, HOME, (7, 5, 10))
    assert distance_m(r.goal, world(5, 10)) < 0.1


def test_a_track_that_jumps_to_somebody_else_is_not_followed(vehicle):
    r = Rig(vehicle)
    r.see((7, 0, 0))
    r.take_off((7, 0, 0), track_id="7")
    r.fly(0.5, HOME, (7, 5, 20))                            # 20 m in half a second
    r.fly(4, HOME, (7, 6, 21))
    assert distance_m(r.goal, world(0, 0)) < 0.1
    assert r.app.state_snapshot()["dispatch"]["following"] is None
    assert sum("passed to somebody else" in n for n in r.notes) == 1


def test_the_person_is_followed_so_far_and_no_further(vehicle):
    r = Rig(vehicle)
    r.app.cfg.limits.follow_radius_m = 10.0
    r.see((7, 0, 0))
    r.take_off((7, 0, 0), track_id="7")
    r.fly(4, HOME, (7, 0, 8))
    r.fly(4, HOME, (7, 0, 20))
    r.fly(4, HOME, (7, 0, 24))
    assert distance_m(r.goal, world(0, 8)) < 0.1
    assert sum("further than 10 m" in n for n in r.notes) == 1


@pytest.mark.parametrize("stop, phase", [("hold", HOLDING), ("recall", RETURNING)])
def test_a_persons_word_ends_the_following(vehicle, stop, phase):
    r = Rig(vehicle)
    r.see((7, 0, 0))
    r.take_off((7, 0, 0), track_id="7")
    assert r.app.on_action(stop, {})["ok"]
    r.fly(1, HOME, (7, 8, 14))
    r.fly(4, HOME, (7, 8, 14))
    assert r.app.mission.phase == phase
    assert r.app._following is None
    # The mission itself says no too, whoever asks.
    before = r.app.mission.target
    assert r.app.mission.move_target(r.app.tel, POOL) is False
    assert r.app.mission.target is before
    assert all(distance_m(g[:2], world(8, 14)) > 5 for g in r.link.gotos())


def test_a_low_height_surveyed_for_the_point_is_not_used_over_the_person(vehicle):
    r = Rig(vehicle, alt_m=10)
    r.see((7, 0, 20))
    r.take_off((7, 0, 20), track_id="7")
    r.fly(4, world(0, 20), (7, 0, 20))
    r.fly(4, world(0, 20), (7, 5, 24))
    assert {g[2] for g in r.link.gotos()} == {30.0}


def test_only_the_surveyed_cameras_are_listened_to(vehicle):
    assert Rig(vehicle).app._nats_subjects() == ["opennvr.inference.tier0.cam3.completed"]


def test_a_bus_that_is_away_does_not_end_the_app(vehicle, monkeypatch):
    app = Rig(vehicle).app
    tries = []

    async def fails(*, once):
        tries.append(once)
        raise OSError("no bus")

    async def nap(_):
        if len(tries) == 3:
            app._stop_event.set()

    monkeypatch.setattr(app, "_run_nats_loop", fails)
    monkeypatch.setattr("drone_dispatch.asyncio.sleep", nap)
    asyncio.run(app._watch_people())
    assert len(tries) == 3
