# Copyright (c) 2026 OpenNVR
# This file is part of OpenNVR.
#
# OpenNVR is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# OpenNVR is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.

"""
Timeline query API — the read side of the canonical event & evidence store.

"Who came between 3 and 4pm?" is `GET /events?label=person&from=&to=` — a
range scan over visits, each row linking its best-frame evidence JPEG. This
is the API the agent's search tools, the UI timeline, and every app query
instead of keeping private stores (RFC-0001 Challenge 1).

Distinct from routers/events.py, which is the LIVE WebSocket feed; this is
history. Same nouns, different tense.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from core.permissions import RequirePermission
from core.pagination import resolve_total
from core.database import get_db, release
from models import TimelineEvent, User
from services.camera_scope import visible_camera_ids
from services.owner import actor_label as _actor_label

router = APIRouter(tags=["timeline"])
#: Visits, plate reads and their photos are recorded history: the role's
#: recordings.view as well as the camera (#1155), as API tokens already
#: needed for GET /events.
_require_recordings_view = RequirePermission("recordings.view")


def _serialize(e: TimelineEvent) -> dict:
    return {
        "id": e.id,
        "camera_id": e.camera_id,
        "source": e.source,
        "event_type": e.event_type,
        "label": e.label,
        "score": e.score,
        "track_id": e.track_id,
        "started_at": e.started_at.isoformat() if e.started_at else None,
        # When the plate on this row was SEEN — the capture time of the
        # look the read won on. Null on rows with no plate, on reads made
        # before this existed, and on reads taken from the visit's
        # evidence frame (which is not a dated look); clients fall back
        # to started_at, which is the visit's start and NOT the same
        # moment — on a merged track it can even be a different vehicle.
        "observed_at": e.observed_at.isoformat() if e.observed_at else None,
        "ended_at": e.ended_at.isoformat() if e.ended_at else None,
        "recording_ref": e.recording_ref,
        "plate_text": e.plate_text,
        "has_evidence": bool(e.evidence_path),
        "evidence_url": f"/api/v1/events/{e.id}/evidence" if e.evidence_path else None,
        # The crop the plate was READ from (#382), when it differs from the
        # vehicle-best frame above. Additive and often null — clients fall
        # back to evidence_url. Deliberately false when the two paths are
        # EQUAL: the fallback sweep OCRs the evidence frame itself, and
        # content-addressing then makes them one file, so there is no
        # second image to offer and the caller should just use evidence_url.
        "has_plate_evidence": bool(
            e.plate_evidence_path
            and e.plate_evidence_path != e.evidence_path
        ),
        "plate_evidence_url": (
            f"/api/v1/events/{e.id}/plate-evidence"
            if e.plate_evidence_path else None
        ),
        # The whole frame behind the best crop. Same flag-plus-url shape,
        # and the same distinctness guard: a box that filled the frame crops
        # to the frame itself, and content-addressing then collapses both to
        # one file — showing that twice, once labelled "scene" and once
        # "vehicle", is worse than showing it once.
        "has_scene_evidence": bool(
            e.scene_evidence_path
            and e.scene_evidence_path != e.evidence_path
        ),
        "scene_evidence_url": (
            f"/api/v1/events/{e.id}/scene-evidence"
            if e.scene_evidence_path else None
        ),
        # The frame the plate crop was cut from — the one image on the
        # row guaranteed to show the car the number belongs to, because
        # a merged track can leave evidence_path and scene_evidence_path
        # showing a different vehicle entirely. NO distinctness guard
        # here, unlike the two flags above: when the winning look is the
        # very crop Tier-0 picked as the visit's best frame, the two
        # content-address to ONE file — and that file is still the read
        # frame. The old guard made such rows look like they had no read
        # frame at all, and the UI (which no longer shows the vehicle
        # frame as a stand-in) then hid a perfectly good picture.
        "has_plate_frame": bool(e.plate_frame_path),
        "plate_frame_url": (
            f"/api/v1/events/{e.id}/plate-frame"
            if e.plate_frame_path else None
        ),
        "payload": e.payload,
        # Zones this visit passed through (HA-109); null = not computed.
        "zone_ids": e.zone_ids,
    }


@router.get("/events")
async def list_events(
    camera_id: int | None = None,
    label: str | None = None,
    source: str | None = None,
    plate: str | None = None,
    has_plate: bool = False,
    from_: datetime | None = Query(default=None, alias="from"),
    to: datetime | None = None,
    skip: int = Query(0, ge=0, le=100_000),
    limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(_require_recordings_view),
    db: Session = Depends(get_db),
):
    """Query visits/alarms/alerts, newest first.

    Time filters use the OVERLAP rule — an event counts if any part of it
    intersects [from, to) — because "who was here 3-4pm" must include the
    visit that started 14:58 and left 15:03.

    Paging is ``skip``/``limit`` (the house shape — audit-logs, cameras,
    users). ``limit`` is now VALIDATED at the 500 the service always
    clamped to: silently trimming a larger request was harmless while
    nothing paged, but a client that believes it asked for 1000 and then
    asks for skip=1000 would step clean over rows 500-999. A 422 is the
    honest answer.

    ``skip`` is capped because page numbers invite a "last page" jump,
    and the last page of a large scoped set is the single most expensive
    query this endpoint can be asked for.

    Two counts, deliberately different:
      count  — rows in THIS page (unchanged; every existing client
               ignores it, which is why it stays rather than moving).
      total  — rows matching these filters and this caller's scope, for
               the pager's "1-25 of 312".
    """
    from services.timeline_service import count_events, query_events

    # ONE filter dict for the page and the total. That shared dict is the
    # structural guarantee they cannot drift apart — a total built from a
    # separately-written query is how a row count for a camera the caller
    # cannot see leaks out.
    filters = dict(
        camera_id=camera_id, label=label, source=source, plate=plate,
        has_plate=has_plate, from_=from_, to=to,
        # Camera data is scoped to the caller's cameras (owned + can_view
        # grants) everywhere in OpenNVR; history and evidence photos are
        # the MOST sensitive camera data, so the same rule applies here.
        # Superusers see the fleet.
        scope=visible_camera_ids(db, current_user),
    )
    rows = query_events(db, limit=limit, skip=skip, **filters)
    total = resolve_total(len(rows), skip, limit,
                          lambda: count_events(db, **filters))
    return {
        "events": [_serialize(e) for e in rows],
        "count": len(rows),
        "total": total,
    }


# -- manual events (HA-107) ---------------------------------------------------

#: How far back a manual event may be dated ("mark the last 10 minutes").
MANUAL_MAX_BACKDATE = timedelta(hours=24)
#: Longest manual event created with a fixed duration.
MANUAL_MAX_DURATION_S = 4 * 3600
_LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9 _.-]{0,59}$")


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


class ManualEventIn(BaseModel):
    camera_id: int
    label: str = Field("manual", min_length=1, max_length=60)
    note: str | None = Field(None, max_length=500)
    #: When it happened; default now. At most 24 h ago, never in the future.
    started_at: datetime | None = None
    #: Seconds. Given: the event is closed at once. Omitted: it stays open
    #: until PUT /events/{id}/end.
    duration_s: float | None = Field(None, gt=0, le=MANUAL_MAX_DURATION_S)

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        v = v.strip().lower()
        if not _LABEL_RE.fullmatch(v):
            raise ValueError("label: lowercase letters, digits, space, _ . - only")
        return v


class ProtectIn(BaseModel):
    #: Seconds of footage kept before the event starts and after it ends.
    pre_s: int = Field(10, ge=0, le=600)
    post_s: int = Field(10, ge=0, le=600)


def _event_or_404(db: Session, event_id: int, user) -> TimelineEvent:
    from services.timeline_service import can_access_event

    e = db.query(TimelineEvent).filter(TimelineEvent.id == event_id).first()
    # 404 either way: don't confirm the event exists on someone else's camera.
    if e is None or not can_access_event(db, e, user=user):
        raise HTTPException(status_code=404, detail="Event not found")
    return e


@router.post("/events", status_code=201)
async def create_manual_event(
    payload: ManualEventIn,
    request: Request,
    current_user: User = Depends(RequirePermission("events.create")),
    db: Session = Depends(get_db),
):
    """Create a manual event on a camera's timeline, e.g. from a Home
    Assistant automation ("doorbell pressed"). It shows in ``GET /events``
    with ``source="manual"``; protect its footage with
    ``POST /events/{id}/protect``."""
    from core.request_context import current as current_ctx
    from services import api_tokens
    from services.audit_service import audit_request
    from services.camera_scope import can_view_camera
    from services.timeline_service import record_manual_event

    # The camera is in the BODY, which the token camera gate cannot see.
    api_tokens.check_token_camera(current_user, payload.camera_id)
    from models import Camera

    exists = (db.query(Camera.id)
              .filter(Camera.id == payload.camera_id, Camera.deleted_at.is_(None))
              .first())
    # A superuser "can view" any id, so existence is checked on its own.
    if exists is None or not can_view_camera(db, current_user, payload.camera_id):
        raise HTTPException(status_code=404, detail="Camera not found")

    now = datetime.now(UTC)
    started = _aware(payload.started_at) if payload.started_at else now
    if started > now + timedelta(seconds=5):
        raise HTTPException(status_code=422, detail="started_at is in the future")
    if started < now - MANUAL_MAX_BACKDATE:
        raise HTTPException(status_code=422, detail="started_at is more than 24 h ago")
    ended = started + timedelta(seconds=payload.duration_s) if payload.duration_s else None

    ctx = current_ctx()
    actor = (ctx.actor if ctx is not None and ctx.actor else None) or _actor_label(current_user)
    row = record_manual_event(
        db, camera_id=payload.camera_id, label=payload.label, started_at=started,
        ended_at=ended, note=payload.note, actor=actor,
    )
    audit_request(
        db, request, action="event.create", user_id=current_user.id,
        entity_type="timeline_event", entity_id=row.id,
        details={"camera_id": row.camera_id, "label": row.label, "open": ended is None},
    )
    return _serialize(row)


@router.put("/events/{event_id}/end")
async def end_manual_event(
    event_id: int,
    request: Request,
    current_user: User = Depends(RequirePermission("events.create")),
    db: Session = Depends(get_db),
):
    """Close an open manual event now. Only manual events can be ended."""
    from services.audit_service import audit_request
    from services.timeline_service import MANUAL
    from services.timeline_service import end_manual_event as _end

    e = _event_or_404(db, event_id, current_user)
    if e.source != MANUAL:
        raise HTTPException(status_code=409, detail="Only manual events can be ended")
    if e.ended_at is not None:
        raise HTTPException(status_code=409, detail="Event already ended")
    row = _end(db, e, max(datetime.now(UTC), _aware(e.started_at)))
    audit_request(
        db, request, action="event.end", user_id=current_user.id,
        entity_type="timeline_event", entity_id=row.id,
        details={"camera_id": row.camera_id},
    )
    return _serialize(row)


@router.post("/events/{event_id}/protect")
async def protect_event_footage(
    event_id: int,
    request: Request,
    payload: ProtectIn | None = None,
    current_user: User = Depends(RequirePermission("recordings.view")),
    db: Session = Depends(get_db),
):
    """Keep the footage of an event from being aged out by retention.

    Flags every clip overlapping [start - pre_s, end + post_s]; an open
    event counts up to now. Same rule as ``PUT /recordings/flag``: seeing
    the camera is enough, plus ``recordings.view``. Protect again after an
    open event ends to cover the rest of it.
    """
    from services.audit_service import audit_request
    from services.recording_protection import set_range_protection

    body = payload or ProtectIn()
    e = _event_or_404(db, event_id, current_user)
    start = _aware(e.started_at) - timedelta(seconds=body.pre_s)
    end = _aware(e.ended_at or datetime.now(UTC)) + timedelta(seconds=body.post_s)
    updated = set_range_protection(db, e.camera_id, start, end, True)
    audit_request(
        db, request, action="recording.protect", user_id=current_user.id,
        entity_type="timeline_event", entity_id=e.id,
        details={"camera_id": e.camera_id, "start": start.isoformat(),
                 "end": end.isoformat(), "updated_clips": updated},
    )
    return {"event_id": e.id, "camera_id": e.camera_id, "start": start.isoformat(),
            "end": end.isoformat(), "updated_clips": updated}


@router.get("/events/{event_id}/evidence")
async def get_event_evidence(
    event_id: int,
    current_user: User = Depends(_require_recordings_view),
    db: Session = Depends(get_db),
):
    """The visit's best-frame JPEG — the sharpest look Tier-0 had at it."""
    e = db.query(TimelineEvent).filter(TimelineEvent.id == event_id).first()
    if e is None or not e.evidence_path:
        raise HTTPException(status_code=404, detail="no evidence for this event")
    from services.timeline_service import can_access_event

    if not can_access_event(db, e, user=current_user):
        # 404, not 403: don't confirm the event exists on someone else's camera.
        raise HTTPException(status_code=404, detail="no evidence for this event")
    from services.evidence_store import resolve_evidence

    path = resolve_evidence(e.evidence_path)
    if path is None:
        raise HTTPException(status_code=404, detail="evidence file missing")
    # Everything the DB is needed for is done. Do NOT hold a pooled
    # connection for the length of a client-paced JPEG transfer: FastAPI
    # closes the session only after the body ships, and nginx runs this
    # path with proxy_buffering off. See core.database.release.
    release(db)
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "max-age=86400"})


@router.get("/events/{event_id}/plate-evidence")
async def get_event_plate_evidence(
    event_id: int,
    current_user: User = Depends(_require_recordings_view),
    db: Session = Depends(get_db),
):
    """The crop this row's PLATE was read from (#382).

    Distinct from the best-frame evidence above: multi-frame OCR reads
    plate-candidate crops, and the vehicle-best frame is — by
    construction — usually the one where the plate has left the crop.
    404 when the read came from the evidence frame itself or predates
    the column; callers fall back to ``/evidence``.
    """
    e = db.query(TimelineEvent).filter(TimelineEvent.id == event_id).first()
    if e is None or not e.plate_evidence_path:
        raise HTTPException(status_code=404,
                            detail="no plate evidence for this event")
    from services.timeline_service import can_access_event

    if not can_access_event(db, e, user=current_user):
        # 404, not 403: don't confirm the event exists on someone else's camera.
        raise HTTPException(status_code=404,
                            detail="no plate evidence for this event")
    from services.evidence_store import resolve_evidence

    path = resolve_evidence(e.plate_evidence_path)
    if path is None:
        raise HTTPException(status_code=404, detail="evidence file missing")
    # Everything the DB is needed for is done. Do NOT hold a pooled
    # connection for the length of a client-paced JPEG transfer: FastAPI
    # closes the session only after the body ships, and nginx runs this
    # path with proxy_buffering off. See core.database.release.
    release(db)
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "max-age=86400"})


@router.get("/events/{event_id}/scene-evidence")
async def get_event_scene_evidence(
    event_id: int,
    current_user: User = Depends(_require_recordings_view),
    db: Session = Depends(get_db),
):
    """The whole frame the best crop was taken from.

    ``/evidence`` is framed for the subject and cannot show the lane, the
    gate, or the car parked next to it; this is the same moment, uncropped.
    404 when the pipeline sent no scene frame or the row predates the
    column — callers fall back to ``/evidence``.
    """
    e = db.query(TimelineEvent).filter(TimelineEvent.id == event_id).first()
    if e is None or not e.scene_evidence_path:
        raise HTTPException(status_code=404,
                            detail="no scene evidence for this event")
    from services.timeline_service import can_access_event

    if not can_access_event(db, e, user=current_user):
        # 404, not 403: don't confirm the event exists on someone else's camera.
        raise HTTPException(status_code=404,
                            detail="no scene evidence for this event")
    from services.evidence_store import resolve_evidence

    path = resolve_evidence(e.scene_evidence_path)
    if path is None:
        raise HTTPException(status_code=404, detail="evidence file missing")
    # Everything the DB is needed for is done. Do NOT hold a pooled
    # connection for the length of a client-paced JPEG transfer: FastAPI
    # closes the session only after the body ships, and nginx runs this
    # path with proxy_buffering off. See core.database.release.
    release(db)
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "max-age=86400"})


@router.get("/events/{event_id}/plate-frame")
async def get_event_plate_frame(
    event_id: int,
    current_user: User = Depends(_require_recordings_view),
    db: Session = Depends(get_db),
):
    """The frame this row's plate crop was cut from.

    ``/plate-evidence`` is the plate rectangle; this is everything around
    it — the vehicle the number belongs to, at the moment it was read.
    Distinct from ``/evidence`` and ``/scene-evidence``, which show the
    visit's best-thumbnail moment and can be a different car when track
    association merged two vehicles into one visit. 404 for rows read
    before the column existed; callers fall back to ``/evidence``.
    """
    e = db.query(TimelineEvent).filter(TimelineEvent.id == event_id).first()
    if e is None or not e.plate_frame_path:
        raise HTTPException(status_code=404,
                            detail="no plate frame for this event")
    from services.timeline_service import can_access_event

    if not can_access_event(db, e, user=current_user):
        # 404, not 403: don't confirm the event exists on someone else's camera.
        raise HTTPException(status_code=404,
                            detail="no plate frame for this event")
    from services.evidence_store import resolve_evidence

    path = resolve_evidence(e.plate_frame_path)
    if path is None:
        raise HTTPException(status_code=404, detail="evidence file missing")
    # Everything the DB is needed for is done. Do NOT hold a pooled
    # connection for the length of a client-paced JPEG transfer: FastAPI
    # closes the session only after the body ships, and nginx runs this
    # path with proxy_buffering off. See core.database.release.
    release(db)
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "max-age=86400"})


@router.get("/events/plate-stats")
async def get_plate_stats(
    days: int = 7,
    current_user: User = Depends(_require_recordings_view),
    db: Session = Depends(get_db),
):
    """Aggregates for the Vehicles page (plate reads over the last
    ``days``): totals, unique plates, per-camera and per-day counts.
    Owner-scoped like /events; superusers see the fleet."""
    from services.timeline_service import plate_stats

    return plate_stats(
        db,
        days=max(1, min(int(days), 90)),
        scope=visible_camera_ids(db, current_user),
    )


@router.get("/events/plate-summary")
async def get_plate_summary(
    plate: str,
    current_user: User = Depends(_require_recordings_view),
    db: Session = Depends(get_db),
):
    """All-time history for ONE plate — the Vehicles page drill-down:
    first seen, last seen, total reads, per-camera counts. Owner-scoped
    like /events; superusers see the fleet."""
    from services.timeline_service import plate_summary

    if not plate or not plate.strip():
        raise HTTPException(status_code=422, detail="plate is required")
    return plate_summary(
        db,
        plate=plate,
        scope=visible_camera_ids(db, current_user),
    )


def _parse_camera_ids(raw: str) -> list[int]:
    out = []
    for part in (raw or "").split(","):
        part = part.strip()
        if part:
            try:
                out.append(int(part))
            except ValueError:
                raise HTTPException(status_code=422,
                                    detail=f"bad camera id: {part!r}")
    return out


@router.get("/events/plate-sessions")
async def get_plate_sessions(
    plate: str,
    in_cameras: str = "",
    out_cameras: str = "",
    limit: int = 50,
    current_user: User = Depends(_require_recordings_view),
    db: Session = Depends(get_db),
):
    """Gate in / gate out history for one plate. ``in_cameras`` /
    ``out_cameras`` are comma-separated camera ids — which camera is
    which gate lives in the providing app's config, so the caller
    passes the sets and this stays stateless. Owner-scoped."""
    from services.timeline_service import plate_sessions

    if not plate or not plate.strip():
        raise HTTPException(status_code=422, detail="plate is required")
    return plate_sessions(
        db,
        plate=plate,
        in_cameras=_parse_camera_ids(in_cameras),
        out_cameras=_parse_camera_ids(out_cameras),
        scope=visible_camera_ids(db, current_user),
        limit=max(1, min(int(limit), 200)),
    )


@router.get("/events/gate-occupancy")
async def get_gate_occupancy(
    in_cameras: str = "",
    out_cameras: str = "",
    hours: int = 24,
    current_user: User = Depends(_require_recordings_view),
    db: Session = Depends(get_db),
):
    """How many vehicles are inside right now (last gate read within
    the window was an entry). Windowed so missed exits age out."""
    from services.timeline_service import gate_occupancy

    return gate_occupancy(
        db,
        in_cameras=_parse_camera_ids(in_cameras),
        out_cameras=_parse_camera_ids(out_cameras),
        hours=max(1, min(int(hours), 24 * 7)),
        scope=visible_camera_ids(db, current_user),
    )


@router.get("/events/vehicle-counts")
async def get_vehicle_counts(
    hours: int = 24,
    bucket: str = "hour",
    camera_id: str = "",
    current_user: User = Depends(_require_recordings_view),
    db: Session = Depends(get_db),
):
    """Vehicles seen per camera per hour or day over the last ``hours``,
    by type and colour (enrichment claims, falling back to the detector's
    label). Owner-scoped like /events. ``camera_id`` is a comma-separated
    list; empty means every visible camera."""
    from services.timeline_service import vehicle_counts

    if bucket not in ("hour", "day"):
        raise HTTPException(status_code=422, detail="bucket must be hour or day")
    return vehicle_counts(
        db,
        hours=max(1, min(int(hours), 24 * 31)),
        bucket=bucket,
        camera_ids=set(_parse_camera_ids(camera_id)) or None,
        scope=visible_camera_ids(db, current_user),
    )


@router.get("/events/vehicle-report")
async def get_vehicle_report(
    year: int,
    month: int,
    current_user: User = Depends(_require_recordings_view),
    db: Session = Depends(get_db),
):
    """One calendar month of vehicle movement, aggregated for the
    printable monthly report. Owner-scoped like /events."""
    from services.timeline_service import vehicle_report

    if not (1 <= int(month) <= 12):
        raise HTTPException(status_code=422, detail="month must be 1..12")
    return vehicle_report(
        db,
        year=year,
        month=month,
        scope=visible_camera_ids(db, current_user),
    )
