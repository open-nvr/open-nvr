# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Vehicles: where cameras that move have been — the read side of
``vehicle.pose.v1`` (a drone or ROV over MAVLink, a robot over ROS 2).

* ``GET /vehicles`` — every vehicle camera and its last pose.
* ``GET /vehicles/{camera_id}/track`` — its poses over a window, and what
  the window adds up to (distance, time, highest, deepest).
* ``GET /vehicles/{camera_id}/findings`` — what that camera detected in
  the window, each with where it was seen: the pose nearest the
  detection, within ``GEOTAG_TOLERANCE_S``. A detection with no pose that
  close says so (``where: null``) rather than borrowing a far one.

Needs ``cameras.view``, and scoped to the caller's visible cameras, like
every other read surface.
"""
from __future__ import annotations

import bisect
import itertools
import math
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from core.database import get_db
from core.permissions import RequirePermission
from models import TimelineEvent, User, VehiclePose
from services.camera_scope import can_view_camera, scope_query, visible_camera_ids

router = APIRouter(tags=["vehicles"])

#: A detection is placed at the nearest pose no further than this in time.
#: At one pose a second a drone at 15 m/s moves 15 m between poses; past a
#: few seconds the nearest pose is somewhere else.
GEOTAG_TOLERANCE_S = 3.0
MAX_POSES = 20_000
MAX_FINDINGS = 2_000


_require_cameras_view = RequirePermission("cameras.view")


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def pose_out(p: VehiclePose) -> dict:
    return {"t": _aware(p.ts).isoformat(), "lat": p.lat, "lon": p.lon, "alt_m": p.alt_m,
            "rel_alt_m": p.rel_alt_m, "depth_m": p.depth_m, "heading_deg": p.heading_deg,
            "ground_speed_mps": p.ground_speed_mps, "fix": p.fix, "armed": p.armed,
            "mode": p.mode, "battery_pct": p.battery_pct}


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


def summarise(poses: list[VehiclePose]) -> dict:
    """What a track adds up to. Distance is over the poses that have a
    position fix; a jump of more than 1 km between consecutive poses is
    treated as a bad fix and left out, not flown."""
    fixed = [(p.lat, p.lon) for p in poses if p.lat is not None and p.lon is not None]
    distance = sum(d for d in (haversine_m(a, b) for a, b in itertools.pairwise(fixed))
                   if d < 1000)
    alts = [p.rel_alt_m for p in poses if p.rel_alt_m is not None]
    depths = [p.depth_m for p in poses if p.depth_m is not None]
    return {
        "poses": len(poses),
        "started_at": _aware(poses[0].ts).isoformat() if poses else None,
        "ended_at": _aware(poses[-1].ts).isoformat() if poses else None,
        "duration_s": (round((_aware(poses[-1].ts) - _aware(poses[0].ts)).total_seconds(), 1)
                       if poses else 0.0),
        "distance_m": round(distance, 1),
        "max_rel_alt_m": max(alts) if alts else None,
        "max_depth_m": max(depths) if depths else None,
        "bounds": ({"south": min(a for a, _ in fixed), "north": max(a for a, _ in fixed),
                    "west": min(o for _, o in fixed), "east": max(o for _, o in fixed)}
                   if fixed else None),
    }


def nearest_pose(poses: list[VehiclePose], times: list[datetime], at: datetime,
                 tolerance_s: float = GEOTAG_TOLERANCE_S) -> VehiclePose | None:
    """The pose nearest ``at`` (``times`` sorted, parallel to ``poses``),
    or None when the nearest is further than ``tolerance_s``."""
    if not poses:
        return None
    i = bisect.bisect_left(times, at)
    best = min((j for j in (i - 1, i) if 0 <= j < len(poses)),
               key=lambda j: abs((times[j] - at).total_seconds()))
    return poses[best] if abs((times[best] - at).total_seconds()) <= tolerance_s else None


def _window(start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
    end = _aware(end) if end else datetime.now(UTC)
    start = _aware(start) if start else end - timedelta(hours=1)
    if start >= end:
        raise HTTPException(status_code=422, detail="start must be before end")
    if end - start > timedelta(days=7):
        raise HTTPException(status_code=422, detail="a window is at most 7 days")
    return start, end


def _camera(db: Session, user: User, camera_id: int) -> None:
    if not can_view_camera(db, user, camera_id):
        raise HTTPException(status_code=404, detail="Camera not found")


def _poses(db: Session, camera_id: int, start: datetime, end: datetime,
           limit: int = MAX_POSES, newest: bool = False) -> list[VehiclePose]:
    """The window's poses, oldest first. When there are more than
    ``limit``, the oldest ``limit`` of them, or the newest with
    ``newest``."""
    q = db.query(VehiclePose).filter(VehiclePose.camera_id == camera_id,
                                     VehiclePose.ts >= start, VehiclePose.ts <= end)
    if newest:
        return q.order_by(VehiclePose.ts.desc()).limit(limit).all()[::-1]
    return q.order_by(VehiclePose.ts).limit(limit).all()


@router.get("/vehicles")
async def list_vehicles(db: Session = Depends(get_db),
                        user: User = Depends(_require_cameras_view)):
    """Every camera that has reported a pose, with its last one."""
    latest = scope_query(
        db.query(VehiclePose.camera_id, func.max(VehiclePose.ts).label("ts")),
        VehiclePose.camera_id, visible_camera_ids(db, user),
    ).group_by(VehiclePose.camera_id).subquery()
    rows = (db.query(VehiclePose)
            .join(latest, (VehiclePose.camera_id == latest.c.camera_id)
                  & (VehiclePose.ts == latest.c.ts))
            .order_by(VehiclePose.camera_id).all())
    seen: set[int] = set()
    out = []
    for p in rows:
        if p.camera_id in seen:
            continue
        seen.add(p.camera_id)
        out.append({"camera_id": p.camera_id, "vehicle": p.vehicle, "kind": p.kind,
                    "last": pose_out(p)})
    return out


@router.get("/vehicles/{camera_id}/track")
async def vehicle_track(camera_id: int, start: datetime | None = None,
                        end: datetime | None = None,
                        limit: int = Query(MAX_POSES, ge=1, le=MAX_POSES),
                        db: Session = Depends(get_db),
                        user: User = Depends(_require_cameras_view)):
    """The camera's poses over the window (default the last hour), oldest
    first, and what they add up to."""
    _camera(db, user, camera_id)
    start, end = _window(start, end)
    poses = _poses(db, camera_id, start, end, limit)
    return {"camera_id": camera_id,
            "vehicle": poses[-1].vehicle if poses else None,
            "kind": poses[-1].kind if poses else None,
            "summary": summarise(poses), "poses": [pose_out(p) for p in poses]}


@router.get("/vehicles/{camera_id}/findings")
async def vehicle_findings(camera_id: int, start: datetime | None = None,
                           end: datetime | None = None, label: str | None = None,
                           db: Session = Depends(get_db),
                           user: User = Depends(_require_cameras_view)):
    """What the camera detected over the window, each with where it was
    seen (``where``), or ``null`` when no pose was within
    ``GEOTAG_TOLERANCE_S`` of it."""
    _camera(db, user, camera_id)
    start, end = _window(start, end)
    return {"camera_id": camera_id, "start": start.isoformat(), "end": end.isoformat(),
            **find(db, camera_id, start, end, label)}


def find(db: Session, camera_id: int, start: datetime, end: datetime,
         label: str | None = None, newest: bool = False) -> dict:
    """The camera's detections over the window, each placed by the nearest
    pose (``where``), and the counts: shared by findings and the report.

    At most ``MAX_FINDINGS``, oldest first: the oldest of the window, or
    the newest with ``newest``. ``truncated`` says the window held more."""
    seen_at = func.coalesce(TimelineEvent.observed_at, TimelineEvent.started_at)
    q = (db.query(TimelineEvent)
         .filter(TimelineEvent.camera_id == camera_id, seen_at >= start, seen_at <= end))
    if label:
        q = q.filter(TimelineEvent.label == label)
    events = q.order_by(seen_at.desc() if newest else seen_at).limit(MAX_FINDINGS + 1).all()
    truncated = len(events) > MAX_FINDINGS
    events = events[:MAX_FINDINGS][::-1] if newest else events[:MAX_FINDINGS]
    pad = timedelta(seconds=GEOTAG_TOLERANCE_S)
    poses = _poses(db, camera_id, start - pad, end + pad)
    times = [_aware(p.ts) for p in poses]
    findings, placed = [], 0
    for e in events:
        at = _aware(e.observed_at or e.started_at)
        pose = nearest_pose(poses, times, at)
        placed += pose is not None
        findings.append({
            "event_id": e.id, "label": e.label, "score": e.score, "type": e.event_type,
            "seen_at": at.isoformat(), "plate_text": e.plate_text,
            "evidence": f"/api/v1/events/{e.id}/evidence" if e.evidence_path else None,
            "where": ({"lat": pose.lat, "lon": pose.lon, "alt_m": pose.alt_m,
                       "rel_alt_m": pose.rel_alt_m, "depth_m": pose.depth_m,
                       "heading_deg": pose.heading_deg,
                       "pose_offset_s": round((_aware(pose.ts) - at).total_seconds(), 2)}
                      if pose is not None else None)})
    labels: dict[str, int] = {}
    for f in findings:
        labels[f["label"] or "unknown"] = labels.get(f["label"] or "unknown", 0) + 1
    return {"count": len(findings), "geotagged": placed, "labels": labels,
            "truncated": truncated, "findings": findings}


#: A report with no window is the vehicle's last flight within this.
FLIGHT_LOOKBACK = timedelta(hours=24)
#: Poses in the report's drawing; a long flight is thinned evenly.
REPORT_TRACK_POINTS = 1000
#: Pictures embedded in an HTML report (and the most bytes each).
REPORT_IMAGES, REPORT_IMAGE_BYTES = 60, 400_000


def last_flight(db: Session, camera_id: int, now: datetime) -> tuple[datetime, datetime] | None:
    """The vehicle's last armed run (a flight, or a dive) within
    ``FLIGHT_LOOKBACK``: from the first armed pose to the first pose after
    it disarmed, or to the latest pose while it is still flying."""
    poses = (db.query(VehiclePose.ts, VehiclePose.armed)
             .filter(VehiclePose.camera_id == camera_id,
                     VehiclePose.ts >= now - FLIGHT_LOOKBACK)
             .order_by(VehiclePose.ts.desc()).limit(MAX_POSES).all())
    i = next((k for k, p in enumerate(poses) if p.armed), None)
    if i is None:
        return None
    end = _aware(poses[i - 1].ts) if i > 0 else _aware(poses[i].ts)
    j = i
    while j + 1 < len(poses) and poses[j + 1].armed:
        j += 1
    return _aware(poses[j].ts), end


def _thin(poses: list[VehiclePose], n: int) -> list[VehiclePose]:
    if len(poses) <= n:
        return poses
    step = (len(poses) - 1) / (n - 1)
    return [poses[round(k * step)] for k in range(n)]


def mission_report(db: Session, user: User, camera_id: int, start: datetime | None,
                   end: datetime | None, now: datetime | None = None) -> dict:
    """The report's data: the window (the last flight when none is given),
    the track's summary, a thinned track, and the geotagged findings."""
    flight = None
    if start is None and end is None:
        flight = last_flight(db, camera_id, now or datetime.now(UTC))
    start, end = flight or _window(start, end)
    poses = _poses(db, camera_id, start, end)
    return {"camera_id": camera_id, "flight": flight is not None,
            "vehicle": poses[-1].vehicle if poses else None,
            "kind": poses[-1].kind if poses else None,
            "start": start.isoformat(), "end": end.isoformat(),
            "summary": summarise(poses),
            "track": [pose_out(p) for p in _thin(poses, REPORT_TRACK_POINTS)],
            "findings": find(db, camera_id, start, end)}


def _evidence_images(db: Session, user: User, report: dict) -> dict[int, bytes]:
    """The findings' pictures, for a caller who may see recordings."""
    from core.permissions import user_has_permission
    from services.evidence_store import resolve_evidence

    if not user_has_permission(user, "recordings.view"):
        return {}
    ids = [f["event_id"] for f in report["findings"]["findings"] if f["evidence"]]
    out: dict[int, bytes] = {}
    for e in db.query(TimelineEvent).filter(TimelineEvent.id.in_(ids[:REPORT_IMAGES])).all():
        path = resolve_evidence(e.evidence_path) if e.evidence_path else None
        try:
            if path is not None and path.stat().st_size <= REPORT_IMAGE_BYTES:
                out[e.id] = path.read_bytes()
        except OSError:
            continue
    return out


@router.get("/vehicles/{camera_id}/report")
async def vehicle_report(camera_id: int, start: datetime | None = None,
                         end: datetime | None = None,
                         format: str = Query("json", pattern="^(json|html)$"),
                         db: Session = Depends(get_db),
                         user: User = Depends(_require_cameras_view)):
    """A mission report: the vehicle's last flight (or the window given),
    with its numbers, its track and what its camera found where.
    ``format=html`` is one self-contained page: the drawing is inline SVG
    with no map tiles, and pictures are embedded for a caller who may see
    recordings, so it opens offline and can be saved or mailed."""
    from fastapi.responses import HTMLResponse

    from services.mission_report import render_html

    _camera(db, user, camera_id)
    report = mission_report(db, user, camera_id, start, end)
    if format == "html":
        return HTMLResponse(render_html(report, _evidence_images(db, user, report)),
                            headers={"Content-Security-Policy":
                                     "default-src 'none'; img-src data:; style-src 'unsafe-inline'"})
    return report
