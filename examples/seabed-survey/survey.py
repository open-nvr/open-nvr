# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The arithmetic of a seabed survey: what a label is, where a dive
starts and ends, which finds belong to it, and the table that comes out.

Nothing here talks to OpenNVR. It takes the poses and findings core
returned and works on them, so every rule in it can be tested with a
list of dicts.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Iterable

# ── what a label is ───────────────────────────────────────────────────

#: The kinds a find can be. Only ``litter`` is counted as litter; the
#: others are listed so a survey can also say what lives there, and so
#: the vehicle's own tether is never reported as a cable on the seabed.
KINDS = ("litter", "animal", "plant", "vehicle", "unknown")

#: The last word of a litter label names what it is made of
#: (``bottle_plastic``, ``can_metal``). These are the materials the
#: SeaClear label set uses.
MATERIALS = ("plastic", "metal", "glass", "rubber", "fiber", "wood",
             "paper", "ceramic", "clay", "cement")

#: Labels that end in a material but are not litter.
NATURAL = {"branch_wood"}

#: What the ``seabed`` detection model names (the SeaClear label set),
#: less the vehicle's own parts, which a survey has no use for. The app
#: asks the detector to track these on the cameras selected for it.
SEABED_LABELS = (
    "can_metal", "tarp_plastic", "container_plastic", "bottle_plastic", "tube_cement",
    "plant", "container_middle_size_metal", "animal_etc", "animal_sponge", "bottle_glass",
    "wreckage_metal", "unknown_instance", "pipe_plastic", "net_plastic", "animal_shells",
    "rope_fiber", "animal_urchin", "cup_plastic", "brick_clay", "bag_plastic",
    "sanitaries_plastic", "clothing_fiber", "cup_ceramic", "boot_rubber", "tire_rubber",
    "jar_glass", "branch_wood", "furniture_wood", "snack_wrapper_plastic", "lid_plastic",
    "cardboard_paper", "rope_plastic", "cable_metal", "animal_fish", "snack_wrapper_paper",
    "animal_starfish",
)


@dataclass(frozen=True)
class LabelInfo:
    label: str
    kind: str          # one of KINDS
    material: str      # "" unless kind == "litter"
    item: str          # the label without its material, for reading


def classify(label: str | None) -> LabelInfo:
    """What a detector label means to a litter survey.

    Written for the SeaClear names (``bottle_plastic``, ``animal_fish``,
    ``rov_cable``, ``plant``), and safe on any other label set: a label
    that fits no rule is litter of unknown material, because a detector
    somebody pointed at the seabed and trained to find things is
    reporting a thing, and dropping it would hide it.
    """
    name = (label or "").strip().lower()
    if not name or name.startswith("unknown"):
        return LabelInfo(name or "unknown", "unknown", "", "unknown")
    if name.startswith("rov_"):
        return LabelInfo(name, "vehicle", "", name[4:].replace("_", " "))
    if name.startswith("animal"):
        item = name[len("animal"):].strip("_").replace("_", " ")
        return LabelInfo(name, "animal", "", item if item and item != "etc" else "animal")
    if name == "plant" or name.startswith("plant_") or name in NATURAL:
        return LabelInfo(name, "plant", "", name.replace("_", " "))
    head, _, tail = name.rpartition("_")
    if head and tail in MATERIALS:
        return LabelInfo(name, "litter", tail, head.replace("_", " "))
    return LabelInfo(name, "litter", "unknown", name.replace("_", " "))


# ── time ──────────────────────────────────────────────────────────────


def parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def stamp(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


# ── dives ─────────────────────────────────────────────────────────────


@dataclass
class Find:
    event_id: int
    label: str
    info: LabelInfo
    score: float | None
    seen_at: datetime
    depth_m: float | None
    lat: float | None
    lon: float | None
    heading_deg: float | None
    has_evidence: bool


@dataclass
class Dive:
    camera_id: int
    camera_name: str
    started_at: datetime
    ended_at: datetime
    #: False when the camera sent no telemetry: the "dive" is then a run
    #: of finds close together in time, with no depth or position.
    telemetry: bool = True
    max_depth_m: float | None = None
    finds: list[Find] = field(default_factory=list)

    @property
    def id(self) -> str:
        """Stable across refreshes: the camera and the second it began."""
        return f"cam{self.camera_id}-{self.started_at.astimezone(UTC):%Y%m%dT%H%M%S}"

    @property
    def duration_s(self) -> float:
        return (self.ended_at - self.started_at).total_seconds()

    def of_kind(self, kind: str) -> list[Find]:
        return [f for f in self.finds if f.info.kind == kind]

    def counts(self, kind: str = "litter") -> dict[str, int]:
        """Finds of one kind per label, most frequent first."""
        out: dict[str, int] = {}
        for f in self.of_kind(kind):
            out[f.label] = out.get(f.label, 0) + 1
        return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))

    def by_material(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for f in self.of_kind("litter"):
            out[f.info.material] = out.get(f.info.material, 0) + 1
        return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))


def in_water(pose: dict, min_depth_m: float) -> bool:
    """Is the vehicle diving at this pose?

    Depth decides when the vehicle reports one. A vehicle with no depth
    sensor in its telemetry is diving while it is armed, which is the
    best a pose can say.
    """
    depth = pose.get("depth_m")
    if isinstance(depth, (int, float)):
        return depth >= min_depth_m
    return bool(pose.get("armed"))


def _runs(times: Iterable[datetime], gap_s: float) -> list[tuple[datetime, datetime]]:
    """Sorted instants → (first, last) of each run with no gap over ``gap_s``."""
    runs: list[list[datetime]] = []
    for t in times:
        if runs and (t - runs[-1][1]).total_seconds() <= gap_s:
            runs[-1][1] = t
        else:
            runs.append([t, t])
    return [(a, b) for a, b in runs]


def find_dives(camera_id: int, camera_name: str, poses: list[dict], *,
               min_depth_m: float = 0.3, gap_s: float = 300.0,
               min_duration_s: float = 30.0) -> list[Dive]:
    """Cut a track into dives.

    A dive is a run of in-water poses. Coming up for less than ``gap_s``
    does not end it (a vehicle that surfaces to check its position is on
    the same dive), and a run shorter than ``min_duration_s`` is a dunk
    at the quay, not a dive.
    """
    wet = sorted((t, p) for p in poses
                 if (t := parse_time(p.get("t"))) is not None and in_water(p, min_depth_m))
    dives = []
    for start, end in _runs((t for t, _ in wet), gap_s):
        if (end - start).total_seconds() < min_duration_s:
            continue
        depths = [p["depth_m"] for t, p in wet
                  if start <= t <= end and isinstance(p.get("depth_m"), (int, float))]
        dives.append(Dive(camera_id, camera_name, start, end,
                          max_depth_m=max(depths) if depths else None))
    return dives


def to_find(row: dict) -> Find | None:
    seen = parse_time(row.get("seen_at"))
    if seen is None or row.get("event_id") is None:
        return None
    where = row.get("where") or {}
    score = row.get("score")
    return Find(event_id=int(row["event_id"]), label=str(row.get("label") or "unknown"),
                info=classify(row.get("label")),
                score=float(score) if isinstance(score, (int, float)) else None,
                seen_at=seen, depth_m=where.get("depth_m"), lat=where.get("lat"),
                lon=where.get("lon"), heading_deg=where.get("heading_deg"),
                has_evidence=bool(row.get("has_evidence")))


def assign(dives: list[Dive], finds: list[Find], *, slack_s: float = 3.0) -> int:
    """Put each find in the dive it was seen on. Returns how many were
    seen on no dive (on deck, at the quay, before the vehicle went in):
    those are not part of a survey, and the count says they were left
    out, not lost."""
    slack = timedelta(seconds=slack_s)
    outside = 0
    for f in sorted(finds, key=lambda f: f.seen_at):
        home = next((d for d in dives
                     if d.started_at - slack <= f.seen_at <= d.ended_at + slack), None)
        if home is None:
            outside += 1
        else:
            home.finds.append(f)
    return outside


def dives_without_telemetry(camera_id: int, camera_name: str, finds: list[Find], *,
                            gap_s: float = 300.0) -> list[Dive]:
    """For a camera that sent no poses at all: a run of finds is the
    nearest thing to a dive there is. Without it the app would show
    nothing for a vehicle whose telemetry bridge is not running, which
    reads as "nothing found"."""
    finds = sorted(finds, key=lambda f: f.seen_at)
    dives = [Dive(camera_id, camera_name, a, b, telemetry=False)
             for a, b in _runs((f.seen_at for f in finds), gap_s)]
    assign(dives, finds, slack_s=0)
    return dives


# ── the report ────────────────────────────────────────────────────────

CSV_COLUMNS = ("dive", "camera", "time_utc", "event_id", "class", "kind", "material",
               "score", "depth_m", "lat", "lon", "heading_deg", "has_picture")


def find_row(dive: Dive, f: Find) -> dict[str, Any]:
    return {"dive": dive.id, "camera": dive.camera_name, "time_utc": stamp(f.seen_at),
            "event_id": f.event_id, "class": f.label, "kind": f.info.kind,
            "material": f.info.material,
            "score": None if f.score is None else round(f.score, 2),
            "depth_m": None if f.depth_m is None else round(f.depth_m, 1),
            "lat": f.lat, "lon": f.lon,
            "heading_deg": None if f.heading_deg is None else round(f.heading_deg),
            "has_picture": f.has_evidence}


def report_rows(dive: Dive, kinds: Iterable[str] = ("litter",)) -> list[dict[str, Any]]:
    wanted = set(kinds)
    return [find_row(dive, f) for f in dive.finds if f.info.kind in wanted]


def to_csv(rows: list[dict[str, Any]]) -> str:
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=CSV_COLUMNS, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in CSV_COLUMNS})
    return out.getvalue()


def dive_summary(d: Dive) -> dict[str, Any]:
    litter = d.counts("litter")
    return {"dive": d.id, "camera": d.camera_name, "started": stamp(d.started_at),
            "minutes": round(d.duration_s / 60, 1),
            "max_depth_m": None if d.max_depth_m is None else round(d.max_depth_m, 1),
            "litter": sum(litter.values()), "animals": len(d.of_kind("animal")),
            "plants": len(d.of_kind("plant")),
            "most_found": next(iter(litter), ""),
            "telemetry": "yes" if d.telemetry else "none"}
