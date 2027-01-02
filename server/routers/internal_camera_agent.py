# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Internal camera-agent integration endpoints.

These endpoints are for trusted in-stack services, not browsers. They let the
camera-agent reuse cameras already configured in OpenNVR without knowing camera
passwords or requiring an operator login token.
"""

from __future__ import annotations

import asyncio
import binascii
import logging
from datetime import UTC, datetime
from urllib.parse import quote as urlquote

from fastapi import (
    Body,
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.camera_source import is_publisher
from core.config import settings
from core.database import get_db, release
from core.short_lived_token import ShortLivedTokenCache
from core.site_key import is_site_key
from models import (
    Camera,
    CameraConfig,
    EventText,
    Recording,
    SecuritySetting,
    TimelineEvent,
)
from services.app_keys import (
    AppPrincipal,
    app_camera_ids,
    looks_like_app_key,
    resolve_app_key,
)
from services.skill_assignments import camera_adopted, camera_skills
from services.stream_service import _build_stream_name

logger = logging.getLogger(__name__)

#: Decode backends under which a camera with a sub stream keeps it on the
#: "auto" tap policy. Every other value means a decoder that can take
#: full-resolution video from every camera.
_SUB_STREAM_BACKENDS = frozenset({"", "cpu", "qualcomm"})

router = APIRouter(prefix="/internal/camera-agent", tags=["internal-camera-agent"])


def _require_internal_key(
    request: Request,
    x_internal_api_key: str | None = Header(default=None, alias="X-Internal-Api-Key"),
    x_internal_api_key_alt: str | None = Header(default=None, alias="X-Internal-API-Key"),
    db: Session = Depends(get_db),
):
    """Authenticate an internal-door call.

    Returns ``None`` for the deployment's ``INTERNAL_API_KEY`` (a platform
    component — unscoped), or an :class:`services.app_keys.AppPrincipal`
    for an app presenting its own key (``oak_…`` — scoped to the app's
    camera roster on the read routes below, refused on the pipeline's
    write routes). 401 otherwise.
    """
    supplied = x_internal_api_key or x_internal_api_key_alt
    if looks_like_app_key(supplied):
        row = resolve_app_key(db, supplied)
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid or revoked app key",
            )
        return AppPrincipal(app_id=row.id)
    # Constant-time; refused on requests through the public edge (core.site_key).
    if not is_site_key(supplied, request):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid internal api key",
        )
    from services import site_key_usage

    site_key_usage.note(request)
    return None


def _platform_only(principal) -> None:
    """The pipeline's write routes and platform config: site key only."""
    if isinstance(principal, AppPrincipal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="this route is for platform components, not apps",
        )


def _app_roster(db: Session, principal) -> set[int] | None:
    """Camera ids an app principal may read (None = unrestricted)."""
    if not isinstance(principal, AppPrincipal):
        return None
    from models import InstalledApp

    row = db.query(InstalledApp).filter(InstalledApp.id == principal.app_id).first()
    if row is None:
        return set()
    return app_camera_ids(db, row)


def _evidence_facts(payload: "TrackEventIn") -> dict | None:
    """The visit's evidence facts as stored under ``payload["evidence"]``;
    None when the pipeline sent none (an older image)."""
    src = (payload.evidence_source or "").strip().lower()[:16] or None
    out: dict = {}
    if src:
        out["source"] = src
    if payload.evidence_box_px is not None:
        out["box_px"] = max(0, int(payload.evidence_box_px))
    if payload.evidence_frame_px is not None:
        out["frame_px"] = max(0, int(payload.evidence_frame_px))
    if payload.evidence_skew_s is not None:
        out["skew_s"] = round(float(payload.evidence_skew_s), 3)
    return out or None


class TrackEventIn(BaseModel):
    """One finished object visit, posted by the detect-pipeline at track end."""

    camera_id: int
    label: str
    score: float | None = None
    track_id: str | None = None
    started_at: datetime
    ended_at: datetime | None = None
    stationary: bool | None = None
    # The most people the detector had in frame at once during this
    # visit, this one included (detect-pipeline counts confirmed tracks of
    # the same label per frame). Kept under payload["people"]; the search
    # answers "three people together" from it.
    people_in_frame: int | None = None
    # Best-frame crop (JPEG, base64). Optional: a visit with no retained crop
    # is still history worth keeping.
    evidence_jpeg_b64: str | None = None
    # Multi-frame OCR: up to a handful of plate-candidate crops (JPEG,
    # base64), most promising first. Enrichment sweeps them in order —
    # several diverse OCR attempts per vehicle instead of one.
    candidate_jpegs_b64: list[str] | None = None
    # Wall-clock capture time of each candidate above, same order. The
    # winning read's stamp becomes the row's observed_at — the one time
    # on a plate row that belongs to the vehicle the number came off.
    # Ignored unless it lines up 1:1 with the crops: a short list would
    # hand a read someone else's timestamp, which is worse than none.
    candidate_ts: list[float] | None = None
    # Capture time of ``evidence_jpeg_b64``. A visit from a camera without
    # the LPR skill ships no candidates at all, so the sweep below reads
    # the evidence crop — and until this arrived that read got no
    # observed_at, which on a default install is EVERY read (#451).
    evidence_ts: float | None = None
    # The whole camera frame the best crop came from (JPEG, base64). The
    # crop answers "what was it"; a 163x187 rectangle of knuckles cannot
    # answer "where was it and what else was in shot". Optional, and DROPPED
    # rather than 422'd when oversized or malformed — see the ingest below.
    scene_jpeg_b64: str | None = None
    # Where the object stood over the visit: bottom-centre of its box,
    # normalised 0..1, downsampled by the pipeline (HA-109). Used to file the
    # visit under the camera's zones. Optional; a malformed path is ignored,
    # never a 422 (history beats zone tags).
    path: list[list[float]] | None = None
    # Where ``evidence_jpeg_b64`` came from and how good a look it was
    # (services/evidence_escalation.py reads these over a window of visits):
    # the stream the crop was cut from ("detect" = the sub-sized fallback,
    # "main" = the keyframe path, "playback" = the recording), the smaller
    # side of the subject's box on the detect frame in pixels, the detect
    # frame's height, and the crop's time skew from the detect frame.
    evidence_source: str | None = None
    evidence_box_px: int | None = None
    evidence_frame_px: int | None = None
    evidence_skew_s: float | None = None


def _zone_ids_for(db: Session, payload: TrackEventIn) -> list[int] | None:
    from services.zones import clean_path, zones_for_path

    path = clean_path(payload.path)
    if path is None:
        return None
    try:
        return zones_for_path(db, payload.camera_id, payload.label, path)
    except Exception:  # noqa: BLE001 - zone tags never cost a visit
        main_logger.warning("zone tagging failed for camera %s", payload.camera_id,
                            exc_info=True)
        return None


@router.post("/events", status_code=201)
async def ingest_track_event(
    payload: TrackEventIn,
    background: BackgroundTasks,
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """Canonical-store ingest (RFC-0001 C1): persist a visit + its evidence.

    Called by the detect-pipeline when a track ends — the moment its best
    frame is final. Idempotent enough for retries: identical evidence
    content-addresses to the same file; duplicate rows are tolerated and
    cheap to de-dup at query time via (camera_id, track_id, started_at).
    """
    _platform_only(principal)
    camera = db.query(Camera).filter(Camera.id == payload.camera_id).first()
    if camera is None:
        raise HTTPException(status_code=404, detail="unknown camera_id")

    evidence_rel = None
    if payload.evidence_jpeg_b64:
        import base64

        from services.evidence_store import MAX_EVIDENCE_BYTES, save_evidence_jpeg

        # Reject oversized payloads BEFORE decoding: base64 is 4/3 the raw
        # size, so anything beyond that bound can't be a valid crop and
        # shouldn't cost us the decode allocation.
        if len(payload.evidence_jpeg_b64) > (MAX_EVIDENCE_BYTES * 4) // 3 + 8:
            raise HTTPException(status_code=422, detail="evidence too large")
        try:
            evidence_rel = save_evidence_jpeg(
                base64.b64decode(payload.evidence_jpeg_b64, validate=True)
            )
        except (ValueError, binascii.Error) as e:
            raise HTTPException(status_code=422, detail=f"bad evidence: {e}")

    scene_rel = None
    if payload.scene_jpeg_b64:
        # Aliased import on purpose: the `import base64` above is INSIDE the
        # evidence branch, so it binds a function-local that does not exist
        # on a scene-without-crop payload. The candidate block below dodges
        # the same trap the same way.
        import base64 as _b64s

        from services.evidence_store import (
            MAX_EVIDENCE_BYTES as _MAXS,
            save_evidence_jpeg as _save_scene,
        )

        # Drop the image, never the visit. The evidence branch above 422s,
        # which raises BEFORE record_track_visit — correct for the primary
        # photo, catastrophic for a garnish: one oversized scene frame would
        # cost the visit its place in history.
        if len(payload.scene_jpeg_b64) <= (_MAXS * 4) // 3 + 8:
            try:
                scene_rel = _save_scene(
                    _b64s.b64decode(payload.scene_jpeg_b64, validate=True)
                )
            except (ValueError, binascii.Error):
                logger.debug(
                    "scene evidence rejected for camera %s", payload.camera_id,
                    exc_info=True,
                )

    from sqlalchemy.exc import IntegrityError

    from services.timeline_service import record_track_visit

    try:
        row = record_track_visit(
            db,
            camera_id=payload.camera_id,
            label=payload.label,
            started_at=payload.started_at,
            ended_at=payload.ended_at,
            score=payload.score,
            track_id=payload.track_id,
            stationary=payload.stationary,
            evidence_path=evidence_rel,
            scene_evidence_path=scene_rel,
            zone_ids=_zone_ids_for(db, payload),
            evidence=_evidence_facts(payload),
            people=(max(1, int(payload.people_in_frame)) if payload.people_in_frame else None),
        )
    except IntegrityError:
        # Retry raced an earlier success — the visit already exists
        # (uq_events_visit). Idempotent: report the existing row.
        db.rollback()
        from models import TimelineEvent

        existing = (
            db.query(TimelineEvent)
            .filter(
                TimelineEvent.camera_id == payload.camera_id,
                TimelineEvent.track_id == (payload.track_id or "")[:40],
                TimelineEvent.started_at == payload.started_at,
            )
            .first()
        )
        duplicate_id = existing.id if existing else None
        # Same reason as the release below: this early return still has a
        # background task ahead of it in the exit stack.
        release(db)
        return {"id": duplicate_id, "duplicate": True}
    # HA-113: say when this visit's clip is playable (a new visit only).
    try:
        from services.media_ready import schedule_for_visit

        schedule_for_visit(row)
    except Exception:  # noqa: BLE001 - a nudge never costs the visit
        logger.debug("media_ready scheduling failed", exc_info=True)
    # PR-C: vehicle visit with evidence -> queue ONE OCR pass over the best
    # frame (background — never on the ingest path). Best-effort: no adapter,
    # no plate, no problem.
    # Multi-frame OCR, latency half: an early attempt may already have
    # read this vehicle's plate while it was still in frame — claim it
    # (time-window checked; recycled track ids from a restarted worker
    # fail the window and are ignored).
    from services.plate_enrichment import (
        MAX_INGEST_ATTEMPTS,
        VEHICLE_LABELS as _VEHICLES,
        enrich_event_plate,
        wants_plate,
    )

    # Duplicate-sighting dedup: a fragmented track re-reads the car we
    # just read. When the claimed early read matches a plate seen on
    # this camera within the rolling window, the sighting is FOLDED —
    # no plate written AND no enrichment sweep queued (the identity is
    # established; further OCR on this visit is pure waste).
    plate_resolved_as_duplicate = False
    early_read = False
    if (row.label or "") in _VEHICLES \
            and payload.track_id and not row.plate_text:
        from services.descriptor_store import sync_plate_claim
        from services.plate_attempt_cache import cache as _attempt_cache
        from services.plate_enrichment import (
            dedup_window_s,
            is_duplicate_sighting,
            note_sighting,
            observed_dt,
            stamp_plate_evidence,
        )

        pending = _attempt_cache.claim(
            payload.camera_id, payload.track_id,
            started_ts=payload.started_at.timestamp(),
            ended_ts=(payload.ended_at or payload.started_at).timestamp(),
        )
        if pending is not None:
            plate = pending.plate[:32]
            if is_duplicate_sighting(payload.camera_id, plate):
                note_sighting(payload.camera_id, plate)
                plate_resolved_as_duplicate = True
                logger.info(
                    "plate ingest: event %s reads %s — seen on cam %s "
                    "within %.0fs, sighting folded (no plate written)",
                    row.id, plate, payload.camera_id, dedup_window_s(),
                )
            else:
                row.plate_text = plate
                # The attempt's own capture time — the frame this read
                # came off, not this ingest. Tier-0 fires the attempt
                # the moment the track confirms, which can be minutes
                # before the visit closes and lands here.
                row.observed_at = observed_dt(pending.attempt_ts)
                # Marked as a SINGLE early look: the sweep below may
                # confirm it (and say how many looks agree) or, when
                # several later looks disagree, replace it.
                stamp_plate_evidence(row, pending.plate_evidence_path,
                                     frame_path=pending.plate_frame_path,
                                     reads=1, source="early",
                                     confidence=pending.confidence)
                note_sighting(payload.camera_id, plate)
                # A plate is a claim as well as a column: the attr
                # filter and journey.py's plate anchor read descriptors.
                # After the stamp, so the claim carries its confidence.
                sync_plate_claim(db, row)
                db.commit()
                early_read = True
                logger.info(
                    "plate ingest: event %s -> %s (early attempt, conf=%.2f)",
                    row.id, row.plate_text, pending.confidence,
                )

    # Multi-frame OCR, recall half: decode the candidate crops (bounded:
    # same per-image cap as evidence, at most MAX_INGEST_ATTEMPTS) and
    # hand them to the enrichment sweep. Bad candidates are dropped, not
    # fatal — the visit itself is already persisted. An early read does
    # NOT skip this any more: the candidates are the looks that confirm
    # (or overturn) it — see plate_enrichment's consensus policy.
    candidates: list[bytes] = []
    candidate_stamps: list[float | None] = []
    if payload.candidate_jpegs_b64 and (not row.plate_text or early_read) \
            and not plate_resolved_as_duplicate:
        import base64 as _b64

        from services.evidence_store import MAX_EVIDENCE_BYTES as _MAX

        # Zipped, not indexed: a crop that fails to decode must take its
        # stamp out of the list with it, or every later read inherits the
        # timestamp of a different look.
        stamps = payload.candidate_ts or []
        if len(stamps) != len(payload.candidate_jpegs_b64):
            stamps = []                  # partial/absent -> no observed_at
        # strict: both branches of the fallback above are exactly as long
        # as the crop list, so this cannot raise today — it is here so a
        # future edit that breaks that invariant fails loudly instead of
        # silently dating reads by another look's clock.
        paired = list(zip(
            payload.candidate_jpegs_b64,
            stamps or [None] * len(payload.candidate_jpegs_b64),
            strict=True,
        ))
        for encoded, stamp in paired[:MAX_INGEST_ATTEMPTS]:
            if not isinstance(encoded, str) \
                    or len(encoded) > (_MAX * 4) // 3 + 8:
                continue
            try:
                candidates.append(_b64.b64decode(encoded, validate=True))
            except (ValueError, binascii.Error):
                continue
            candidate_stamps.append(
                float(stamp) if isinstance(stamp, (int, float))
                and not isinstance(stamp, bool) else None
            )

    # An early read is re-checked only against CANDIDATES (fresh looks);
    # OCR-ing the evidence frame alone would be one more single look.
    if ((not row.plate_text) or (early_read and candidates)) \
            and not plate_resolved_as_duplicate \
            and wants_plate(
        row.label, evidence_rel or (candidates and "candidates"),
        settings.events_plate_enrichment,
        # The assignment gate. `camera` is already in hand from the
        # existence check above, so this costs no extra query on the
        # hot path — and without it every vehicle on every camera
        # bought an OCR inference.
        camera_skills(camera),
    ):
        # Registered BEFORE the task is queued: KAI-C republishes every
        # accepted read this sweep makes as plate.recognized.v1, and the
        # bus consumer must not race the sweep for its own row.
        from services.plate_enrichment import mark_sweep_pending

        mark_sweep_pending(row.id)
        background.add_task(enrich_event_plate, row.id, candidates or None,
                            candidate_stamps or None, payload.evidence_ts)

    # Describe the visit's best frame, so the canonical store holds the
    # WORDS search matches on and not only a class label and a time.
    # Same three gates as the plate sweep above — feature flag, a label
    # worth describing, and the per-camera skill assignment — and the
    # same background-task shape, so an unassigned camera costs nothing
    # and a missing captioner leaves the row exactly as it is today.
    from services.caption_enrichment import enrich_event_caption, wants_caption

    if wants_caption(row.label, evidence_rel,
                     settings.events_caption_enrichment,
                     camera_skills(camera),
                     camera_id=getattr(camera, "id", None)):
        background.add_task(enrich_event_caption, row.id)

    # And what the box's OWN skills can claim about it — colour, vehicle
    # type. Plan-driven rather than hardcoded: it runs what KAI-C reports
    # registered and healthy, so a site with no VLM pays nothing and
    # loses nothing it had. Same three gates, same background shape.
    from services.descriptor_enrichment import (
        enrich_event_descriptors,
        wants_descriptors,
    )

    if wants_descriptors(row.label, evidence_rel,
                         settings.events_descriptor_enrichment,
                         camera_skills(camera),
                         # People are a separate, deliberate opt-in: two
                         # questions per person visit is a different
                         # order of cost from two per vehicle.
                         getattr(settings, "events_descriptor_people", False)):
        background.add_task(enrich_event_descriptors, row.id)

    # Third enricher, same three gates and the same background shape: a
    # vector of the best frame, so search can rank by meaning as well as
    # by whichever words a captioner happened to choose. Off by default
    # — an embedding model is the heaviest per-visit inference in the
    # stack — and a silent no-op when no adapter advertises `embed`,
    # which is what most sites will be.
    from services.embed_enrichment import (
        enrich_event_embedding,
        wants_embedding,
    )

    if wants_embedding(row.label, evidence_rel,
                       getattr(settings, "events_embed_enrichment", False),
                       camera_skills(camera),
                       camera_id=getattr(camera, "id", None)):
        background.add_task(enrich_event_embedding, row.id)
    # Read the id BEFORE releasing: record_track_visit committed, which
    # expires every attribute, so a post-close row.id would try to refresh a
    # detached instance.
    event_id = row.id
    # Starlette runs BackgroundTasks inside Response.__call__ — still inside
    # FastAPI's request exit stack — so without this the connection is pinned
    # for the WHOLE OCR sweep queued above. At ~1 visit/sec that alone
    # exhausted the pool, and plate reads stopped while events kept flowing.
    release(db)
    return {"id": event_id, "evidence_path": evidence_rel,
            "scene_evidence_path": scene_rel}


class PlateAttemptIn(BaseModel):
    """One early OCR attempt from Tier-0 — a plate candidate crop for a
    vehicle whose track just confirmed (multi-frame OCR, latency half)."""

    camera_id: int
    track_id: str
    ts: float                    # wall-clock seconds of the attempt
    jpeg_b64: str


async def run_early_plate_attempt(
    camera_id: int, track_id: str, ts: float, jpeg: bytes,
) -> None:
    """Background: OCR the early candidate; park an accepted read for
    the visit to claim at ingest. If the visit ALREADY landed (the
    attempt raced ingest, or core was slow), write the plate straight
    onto the row instead — the cache is a waiting room, not a detour.

    Best-effort everywhere: a failed early attempt costs latency only;
    the ingest-time candidate sweep is the safety net."""
    from services.plate_attempt_cache import cache as _attempt_cache
    from services.plate_enrichment import _ocr_jpeg

    read = await _ocr_jpeg(jpeg, f"cam{camera_id}")
    if read is None or not read.get("accepted"):
        return
    # #382: this crop is the image the plate was READ from, and it is
    # gone the moment this task returns. Store it ONCE here and carry
    # the path — both the claim below and the ingest-time claim need it,
    # and content-addressing makes a repeat store free anyway.
    # #385: narrowed to the plate the adapter localised in THESE bytes;
    # the attempt itself is a vehicle crop.
    from services.plate_enrichment import store_plate_images

    # Threaded for the same reason as the ingest sweep: a cv2 decode plus
    # a file write has no business on the event loop. Both images in one
    # hop — the uncropped attempt is the only picture guaranteed to show
    # the car this plate came off, when a merged track makes the visit's
    # own best frame a different vehicle.
    plate_crop_rel, plate_frame_rel = await asyncio.to_thread(
        store_plate_images, jpeg, read.get("box"))
    _attempt_cache.put(
        camera_id, track_id,
        plate=read["plate"], confidence=read["confidence"], attempt_ts=ts,
        plate_evidence_path=plate_crop_rel,
        plate_frame_path=plate_frame_rel,
    )
    # Duplicate sighting (fragmented track re-reading the car we just
    # read): still PARK the read — the ingest claim is what lets the
    # visit skip its whole OCR sweep — but skip the race-cover row
    # write; the claim path makes the fold decision with fresher state.
    from services.descriptor_store import sync_plate_claim
    from services.plate_enrichment import (
        is_duplicate_sighting,
        note_sighting,
        stamp_plate_evidence,
    )

    if is_duplicate_sighting(camera_id, read["plate"]):
        note_sighting(camera_id, read["plate"])
        return
    # Race cover: visit already ingested and still unplated → apply now.
    try:
        from datetime import timedelta

        from core.database import SessionLocal
        from models import TimelineEvent

        attempt_dt = datetime.fromtimestamp(ts, tz=UTC)
        db = SessionLocal()
        try:
            row = (
                db.query(TimelineEvent)
                .filter(
                    TimelineEvent.camera_id == int(camera_id),
                    TimelineEvent.track_id == str(track_id)[:40],
                    TimelineEvent.plate_text.is_(None),
                    TimelineEvent.started_at
                    <= attempt_dt + timedelta(seconds=10),
                )
                .order_by(TimelineEvent.started_at.desc())
                .first()
            )
            if row is not None and (
                row.ended_at is None
                or row.ended_at >= attempt_dt - timedelta(seconds=10)
            ):
                row.plate_text = read["plate"][:32]
                # Same capture time the cache would have carried had the
                # claim path won this race — the row must not read
                # differently for having been ingested a moment earlier.
                row.observed_at = attempt_dt
                stamp_plate_evidence(row, plate_crop_rel,
                                     frame_path=plate_frame_rel,
                                     reads=1, source="early",
                                     confidence=read["confidence"])
                note_sighting(camera_id, row.plate_text)
                sync_plate_claim(db, row)
                db.commit()
                logger.info(
                    "plate attempt: event %s -> %s (raced ingest, conf=%.2f)",
                    row.id, row.plate_text, read["confidence"],
                )
        finally:
            db.close()
    except Exception:
        logger.debug("early plate attempt row-apply failed", exc_info=True)


class EventTextIn(BaseModel):
    """Searchable words for one visit, posted by an enricher."""

    event_id: int
    #: What a captioner said about the frame.
    caption: str | None = None
    #: Space-joined attribute words ("red van rear-door") from an
    #: enricher that classifies rather than describes.
    attributes: str | None = None
    #: Which enricher wrote this, so a bad one can be found and re-run.
    source: str | None = None


@router.post("/events/text", status_code=204)
async def ingest_event_text(
    payload: EventTextIn,
    request: Request,
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """Attach or replace the searchable text on a visit.

    Enrichment runs behind Tier-0 and is re-runnable, so this is an
    upsert rather than an insert: a captioner that improves, or a second
    pass with a better model, overwrites its own row instead of
    multiplying it. Writing nothing at all (both fields empty) DELETES
    the row — how an enricher retracts a caption it should not have
    made, which matters because these words are what search will show an
    operator as fact.

    An unknown event id is a 404 rather than a silent no-op: an enricher
    posting into the void should find out on the first row, not after a
    day of work nobody can find.
    """
    row = db.get(TimelineEvent, int(payload.event_id))
    if row is None:
        raise HTTPException(status_code=404, detail="unknown event")
    # An APP key writes text only on a camera it was given, as for
    # descriptors below: these words are shown to operators as fact, so an
    # app must not be able to put them on, or take them off, another
    # camera's visit. 404, not 403: whether the visit exists is not the
    # app's business either.
    roster = _app_roster(db, principal)
    if roster is not None and row.camera_id not in roster:
        raise HTTPException(status_code=404, detail="unknown event")
    caption = (payload.caption or "").strip() or None
    attributes = (payload.attributes or "").strip() or None
    existing = db.get(EventText, row.id)
    if caption is None and attributes is None:
        if existing is not None:
            db.delete(existing)
            db.commit()
            _audit_app_event_text(db, request, principal, row, "event_text.delete")
        return None
    if existing is None:
        existing = EventText(event_id=row.id)
        db.add(existing)
    existing.caption = caption
    existing.attributes = attributes
    existing.source = (payload.source or "")[:60] or None
    existing.updated_at = datetime.now(UTC)
    db.commit()
    _audit_app_event_text(db, request, principal, row, "event_text.write")
    return None


def _audit_app_event_text(db: Session, request: Request, principal, row, action: str) -> None:
    """An audit row when an APP changes a visit's text. The platform's own
    enricher writes one caption per visit and is not audited here: its rows
    would bury everything else in the log."""
    if not isinstance(principal, AppPrincipal):
        return
    from services.audit_service import audit_request

    audit_request(db, request, action=action, entity_type="timeline_event", entity_id=row.id,
                  details={"app_id": principal.app_id, "camera_id": row.camera_id})


class DescriptorIn(BaseModel):
    """One claim a skill makes about a visit."""

    kind: str
    value: str
    confidence: float | None = None
    source_task: str | None = None
    source_adapter: str | None = None
    model_fingerprint: str | None = None


class DescriptorsIn(BaseModel):
    """Everything one enrichment pass learned about one visit."""

    event_id: int
    descriptors: list[DescriptorIn] = []
    #: Tasks that were RUN and found nothing. Recorded so a reader can
    #: tell "nobody looked" from "looked and saw no plate" — the
    #: distinction every attribute-matching scheme gets wrong, because
    #: treating the two alike makes a missing skill look like a mismatch.
    ran_tasks: list[str] = []


@router.post("/events/descriptors", status_code=200)
async def ingest_event_descriptors(
    payload: DescriptorsIn,
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """Attach what the skills said about a visit.

    Upsert per (visit, kind, task): re-running a skill replaces what IT
    said, while a second task's disagreement is kept — two views of the
    same object is information about the skills, not a conflict to
    resolve here.

    Returns the tasks recorded, so an enricher can log what it actually
    contributed rather than assuming.
    """
    row = db.get(TimelineEvent, int(payload.event_id))
    if row is None:
        raise HTTPException(status_code=404, detail="unknown event")

    # An APP key may only write to a camera it was given. This endpoint
    # took the site key when it was written — the enricher and the agent
    # are unscoped platform components — and then app keys became valid
    # here too, which left any app able to attach a claim to any visit
    # on the site. A claim can be a NAME; that is a worse hole than any
    # read, and it was open because the scoping lives one layer up in
    # the app routes and nobody carried it down here.
    #
    # 404 rather than 403: whether a visit exists on a camera this app
    # does not hold is not this app's business either.
    roster = _app_roster(db, principal)
    if roster is not None and row.camera_id not in roster:
        raise HTTPException(status_code=404, detail="unknown event")

    # One implementation, shared with core's own plan-driven enricher —
    # see services/descriptor_store for why the upsert key, the conflict
    # count and the ran_tasks rule must not exist twice.
    from services.descriptor_store import apply_descriptors

    written = apply_descriptors(db, row, payload.descriptors, payload.ran_tasks)
    db.commit()
    return {"ok": True, "written": written,
            "enriched_by": (row.payload or {}).get("enriched_by", [])}


@router.post("/plates/attempt", status_code=202)
async def ingest_plate_attempt(
    payload: PlateAttemptIn,
    background: BackgroundTasks,
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """Accept one early plate attempt (multi-frame OCR). The OCR runs
    in the background — this endpoint only validates and queues, so the
    Tier-0 poster thread never waits on an inference."""
    _platform_only(principal)
    camera = db.query(Camera).filter(Camera.id == payload.camera_id).first()
    if camera is None:
        raise HTTPException(status_code=404, detail="unknown camera_id")
    if not settings.events_plate_enrichment:
        return {"status": "disabled"}
    # The same assignment gate the ingest sweep applies. Tier-0 already
    # declines to POST here for an unassigned camera, so today this is
    # belt and braces — but the endpoint is reachable by any platform
    # key, and "no producer currently misuses it" is not a gate.
    from services.plate_enrichment import PLATE_SKILL

    if not camera_adopted(camera, PLATE_SKILL):
        return {"status": "unassigned"}

    from services.evidence_store import MAX_EVIDENCE_BYTES

    if len(payload.jpeg_b64) > (MAX_EVIDENCE_BYTES * 4) // 3 + 8:
        raise HTTPException(status_code=422, detail="candidate too large")
    try:
        import base64 as _b64

        jpeg = _b64.b64decode(payload.jpeg_b64, validate=True)
    except (ValueError, binascii.Error) as e:
        raise HTTPException(status_code=422, detail=f"bad candidate: {e}")

    background.add_task(
        run_early_plate_attempt,
        payload.camera_id, payload.track_id, payload.ts, jpeg,
    )
    return {"status": "queued"}


@router.get("/events")
async def internal_list_events(
    camera_id: int | None = None,
    label: str | None = None,
    plate: str | None = None,
    from_: datetime | None = Query(default=None, alias="from"),
    to: datetime | None = None,
    limit: int = 100,
    attr: list[str] | None = Query(
        default=None,
        description=(
            "What a skill said about the visit: 'blue', 'van', 'hi-vis'. "
            "Repeatable and ANDed. 'kind:value' scopes to one kind; a bare "
            "value matches any kind, which is the safe spelling."),
    ),
    describe: bool = Query(
        True,
        description="With attr: queue the matching visits that carry no such "
                    "claim yet for description now, and report it under "
                    "`pending` (see /search)."),
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """Event-store read for trusted internal components (the camera agents).

    Same OVERLAP query the user API serves, fleet-wide: the agent is a
    platform component like tier0, not a per-user browser session — its
    answers are already scoped by which cameras it is configured to see.
    """
    from services.timeline_service import count_events, query_events

    # "blue" or "colour:blue". A bare value is the DEFAULT spelling on
    # purpose: the kind is `colour`, every caller who has not read
    # descriptor_enrichment.LABEL_KINDS will write `color`, and a
    # kind-scoped query with the wrong spelling returns nothing while
    # looking exactly like "no blue cars".
    attrs: list[tuple[str | None, str]] = []
    for raw in attr or []:
        if not (raw or "").strip():
            continue
        kind, _, value = raw.partition(":")
        attrs.append((kind, value) if value else (None, kind))

    scope = _app_roster(db, principal)
    # An app key sees its own roster's visits only (site key: the fleet).
    rows = query_events(db, camera_id=camera_id, label=label, plate=plate,
                        from_=from_, to=to, limit=limit,
                        attrs=attrs or None, scope=scope)

    # WAS THE QUESTION EVEN ASKABLE?
    #
    # An empty result for an attribute query has two causes that look
    # identical and mean opposite things: nothing in the window was
    # blue, or nothing in the window was ever LOOKED at — no descriptor
    # adapter registered, enrichment off, the visits predating it. The
    # caller cannot tell, and a camera agent that says "no, I saw no
    # blue car" when the honest answer is "nothing described what
    # colour anything was" is confidently wrong about a security
    # question.
    #
    # So when attributes were asked for, count the same window WITHOUT
    # them and again for rows that carry any descriptor at all. Costs
    # two counts on a path that already ran a query, and only when the
    # caller used the feature.
    described: dict[str, int] | None = None
    if attrs:
        base = dict(camera_id=camera_id, label=label, plate=plate,
                    from_=from_, to=to, scope=scope)
        try:
            described = {
                "in_window": count_events(db, **base),
                "with_any_descriptor": count_events(
                    db, has_descriptor=True, **base),
            }
        except Exception:  # noqa: BLE001 — a hint must never break a read
            described = None

    # The agent asked "did a blue car come?": the visits in the window
    # that nobody has asked a colour of yet are queued to be described
    # now, and the answer says so — "not yet" is a different answer from
    # "no" (services/enrichment_requests).
    pending: dict | None = None
    if attrs and describe:
        from services.enrichment_requests import kinds_for_attrs, pending_for

        try:
            pending = await pending_for(
                db, filters=dict(camera_id=camera_id, label=None, plate=plate,
                                 from_=from_, to=to, scope=scope),
                labels=[label] if label else None, camera_ids=None,
                want_caption=False, want_kinds=kinds_for_attrs(attrs))
        except Exception:  # noqa: BLE001 — a hint must never break a read
            logger.debug("internal events: pending lookup failed", exc_info=True)
            pending = None
    return {
        **({"attrs_applied": [f"{k}:{v}" if k else v for k, v in attrs]}
           if attrs else {}),
        **({"described": described} if described else {}),
        **({"pending": pending} if pending else {}),
        "events": [
            {
                "id": e.id,
                "camera_id": e.camera_id,
                "label": e.label,
                "score": e.score,
                "started_at": e.started_at.isoformat() if e.started_at else None,
                "ended_at": e.ended_at.isoformat() if e.ended_at else None,
                # When the plate was seen, for apps that log or report on
                # reads — the visit's start is a different moment. Null
                # when unknown; fall back to started_at.
                "observed_at": (
                    e.observed_at.isoformat() if e.observed_at else None
                ),
                "stationary": (e.payload or {}).get("stationary"),
                "plate_text": e.plate_text,
                "has_evidence": bool(e.evidence_path),
                # False when the two paths are equal: a frame-filling box
                # crops to the frame itself, and content-addressing then
                # makes them ONE file — there is no second image to fetch.
                "has_scene_evidence": bool(
                    e.scene_evidence_path
                    and e.scene_evidence_path != e.evidence_path
                ),
                # The frame the plate was read from, and the plate cut out
                # of it: the pictures that belong to plate_text, where
                # evidence belongs to the track (see /plate-frame).
                "has_plate_frame": bool(e.plate_frame_path),
                "has_plate_evidence": bool(e.plate_evidence_path),
            }
            for e in rows
        ]
    }


@router.get("/events/{event_id}/evidence")
async def internal_event_evidence(
    event_id: int,
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """The visit's best-frame JPEG, for agent-side face match / VLM looks."""
    from fastapi.responses import FileResponse

    from models import TimelineEvent
    from services.evidence_store import resolve_evidence

    e = db.query(TimelineEvent).filter(TimelineEvent.id == event_id).first()
    roster = _app_roster(db, principal)
    if e is not None and roster is not None and int(e.camera_id) not in roster:
        e = None   # 404, not 403: another app's camera is not confirmed to exist
    if e is None or not e.evidence_path:
        raise HTTPException(status_code=404, detail="no evidence")
    path = resolve_evidence(e.evidence_path)
    if path is None:
        raise HTTPException(status_code=404, detail="evidence missing")
    return FileResponse(path, media_type="image/jpeg")


@router.get("/events/{event_id}/scene-evidence")
async def internal_event_scene_evidence(
    event_id: int,
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """The whole frame behind the best crop — a wider look for the VLM path.

    404 when the pipeline sent no scene frame (or the row predates the
    column); callers fall back to ``/evidence``.
    """
    from fastapi.responses import FileResponse

    from models import TimelineEvent
    from services.evidence_store import resolve_evidence

    e = db.query(TimelineEvent).filter(TimelineEvent.id == event_id).first()
    roster = _app_roster(db, principal)
    if e is not None and roster is not None and int(e.camera_id) not in roster:
        e = None   # 404, not 403: another app's camera is not confirmed to exist
    if e is None or not e.scene_evidence_path:
        raise HTTPException(status_code=404, detail="no scene evidence")
    path = resolve_evidence(e.scene_evidence_path)
    if path is None:
        raise HTTPException(status_code=404, detail="evidence missing")
    return FileResponse(path, media_type="image/jpeg")


def _plate_image(db: Session, principal, event_id: int, column: str):
    """One of a visit's two plate images, scoped like its other photos."""
    from fastapi.responses import FileResponse

    from models import TimelineEvent
    from services.evidence_store import resolve_evidence

    e = db.query(TimelineEvent).filter(TimelineEvent.id == event_id).first()
    roster = _app_roster(db, principal)
    if e is not None and roster is not None and int(e.camera_id) not in roster:
        e = None   # 404, not 403: another app's camera is not confirmed to exist
    rel = getattr(e, column, None) if e is not None else None
    if not rel:
        raise HTTPException(status_code=404, detail="no plate image for this event")
    path = resolve_evidence(rel)
    if path is None:
        raise HTTPException(status_code=404, detail="evidence missing")
    return FileResponse(path, media_type="image/jpeg")


@router.get("/events/{event_id}/plate-frame")
async def internal_event_plate_frame(
    event_id: int,
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """The frame this visit's plate was read from: the vehicle the number
    belongs to, at the moment it was read.

    ``/evidence`` is the best view of the TRACK. When two vehicles follow
    each other closely the tracker can carry one track across both, and
    the best view is then of whichever looked best: a different car from
    the one whose plate is on the row. An app that shows a picture beside
    a plate (a gate desk, a parking log) had only ``/evidence`` to show,
    and showed the wrong car. The operator's Vehicles page has had this
    image since it was stored; an app could not reach it.

    404 when the read predates the column or came off the evidence frame
    itself; callers fall back to ``/evidence``.
    """
    return _plate_image(db, principal, event_id, "plate_frame_path")


@router.get("/events/{event_id}/plate-evidence")
async def internal_event_plate_evidence(
    event_id: int,
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """The plate rectangle itself, cut from the frame it was read from.
    404 as for ``/plate-frame``."""
    return _plate_image(db, principal, event_id, "plate_evidence_path")


GATE_MODE_KEY = "detect_gate_mode"
SHADOW_SINCE_KEY = "detect_shadow_since"
_VALID_GATE_MODES = ("off", "shadow", "enforce")
DETECT_PROFILE_KEY = "detect_profile"
# detect-pipeline profiles.py: PROFILE_NAMES and "manual" (the DETECT_*
# values of the install, as written).
VALID_DETECT_PROFILES = ("auto", "accurate", "fast", "classic", "manual")
# The step down the detect-pipeline made on profile auto after sustained
# overload (detect-pipeline overload.py): JSON {from, to, at, missed_pct,
# shed_pct, cameras}. Kept until an administrator takes it back or chooses a profile.
DETECT_STEP_DOWN_KEY = "detect_step_down"


def read_step_down(db: Session) -> dict | None:
    import json

    row = db.query(SecuritySetting).filter(SecuritySetting.key == DETECT_STEP_DOWN_KEY).first()
    try:
        step = json.loads(row.json_value) if row and row.json_value else None
    except ValueError:
        return None
    return step if isinstance(step, dict) and step.get("to") else None


class StepDownIn(BaseModel):
    from_: str = Field(alias="from", min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    to: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    missed_pct: int = Field(default=0, ge=0, le=100)
    # Detected on, but with regions left out for load.
    shed_pct: int = Field(default=0, ge=0, le=100)
    cameras: int | None = Field(default=None, ge=0, le=100000)


@router.get("/detect-config")
async def get_detect_config(
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """Effective Tier-0 gate override for the detect-pipeline.

    The pipeline polls this on its reconcile tick (guided promotion: an admin
    flips shadow->enforce in the UI; the pipeline applies it live, no
    redeploy). ``gate_mode: null`` means "no override — follow your env".
    """
    _platform_only(principal)
    row = (
        db.query(SecuritySetting)
        .filter(SecuritySetting.key == GATE_MODE_KEY)
        .first()
    )
    mode = (row.json_value or "").strip().lower() if row else ""
    # The detector profile an administrator chose on the AI page; null =
    # none, the install's DETECT_PROFILE applies. The pipeline reads it at
    # start and restarts itself when it changes (a model is never swapped
    # under a running detector).
    prow = (
        db.query(SecuritySetting)
        .filter(SecuritySetting.key == DETECT_PROFILE_KEY)
        .first()
    )
    profile = (prow.json_value or "").strip().lower() if prow else ""
    return {
        "gate_mode": mode if mode in _VALID_GATE_MODES else None,
        "profile": profile if profile in VALID_DETECT_PROFILES else None,
        # The pipeline starts profile auto from ``to`` while this stands.
        "step_down": read_step_down(db),
    }


@router.post("/detect-step-down", status_code=201)
async def record_detect_step_down(
    body: StepDownIn,
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """The detect-pipeline, on profile auto, steps down to a faster model
    because the box did not keep up. Stored so the next start follows it
    and the AI page shows it; written to the audit log, since it changes
    what is detected and nobody clicked anything."""
    import json

    _platform_only(principal)
    step = {
        "from": body.from_, "to": body.to, "missed_pct": body.missed_pct,
        "shed_pct": body.shed_pct,
        "cameras": body.cameras, "at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    row = db.query(SecuritySetting).filter(SecuritySetting.key == DETECT_STEP_DOWN_KEY).first()
    if row is None:
        row = SecuritySetting(key=DETECT_STEP_DOWN_KEY, json_value="")
        db.add(row)
    row.json_value = json.dumps(step)
    db.commit()
    try:
        from services.audit_service import write_audit_log
        write_audit_log(db, action="tier0.detector_step_down", entity_type="tier0", details=step)
    except Exception:
        pass
    return step


_PLAYBACK_TOKEN_TTL_MIN = 60


_listing_token_cache = ShortLivedTokenCache(reuse_s=60.0)


def _playback_token_once() -> str | None:
    """A playback token for the listing, minted at most once a minute: the
    pipeline re-reads the listing every reconcile tick, so a fresh one is
    always on its way before the previous expires. Re-minted at once when
    the wall clock jumps (issue #1023).

    Playback and nothing else. The pipeline only fetches recorded frames
    with it (detect-pipeline playback.py), so it carries no ``read``,
    ``publish`` or ``api`` right: whoever holds the listing's credential
    gets no more from this token than recorded footage. Core's own MediaMTX
    calls mint their admin tokens where they are used and never hand them
    out (services/mediamtx_admin_service.py, services/mediamtx_client.py)."""
    from services.mediamtx_jwt_service import MediaMtxJwtService

    try:
        return _listing_token_cache.get(
            lambda: MediaMtxJwtService.create_stream_token(
                user_id=0,
                username="platform-listing-playback",
                camera_path="~.*",
                actions=["playback"],
                expiry_minutes=_PLAYBACK_TOKEN_TTL_MIN))
    except Exception as exc:
        logger.debug("could not mint a playback token for the listing: %s", exc)
        return None


def _mint_mediamtx_jwt(camera_path: str = "~.*",
                       username: str = "camera-agent-internal") -> str | None:
    """Mint a short-lived MediaMTX JWT with wildcard read scope.

    The camera-agent reads frames directly from MediaMTX's internal RTSP
    loopback (``rtsp://mediamtx:8554/cam-N``). MediaMTX requires a signed
    JWT on every RTSP connection — without it the connection is rejected with
    401 Unauthorized.

    This mirrors ``KaiCService._get_inference_mediamtx_jwt()``: wildcard read
    scope (``~.*``), 60-minute lifetime. Returns ``None`` on any error so the
    caller can fall back to the bare URL gracefully.
    """
    try:
        # Late import — MediaMtxJwtService loads RSA keys on first call.
        from services.mediamtx_jwt_service import MediaMtxJwtService

        return MediaMtxJwtService.create_stream_token(
            user_id=0,
            username=username,
            camera_id=None,
            camera_path=camera_path,
            actions=["read"],
            expiry_minutes=60,
        )
    except Exception as exc:
        logger.warning(
            "camera-agent endpoint: failed to mint MediaMTX JWT (%s) — "
            "returning bare RTSP URLs (camera-agent will get 401 from MediaMTX)",
            exc,
        )
        return None


#: How long the platform components' shared wildcard token is reused before
#: a fresh one is minted. The token itself lives 60 minutes; the pipeline and
#: the agent re-read the roster every 30 s and adopt whatever URL it carries
#: on their next respawn, so a token handed out at most 30 minutes old is
#: always at least 30 minutes from expiry.
_PLATFORM_TOKEN_REUSE_S = 30 * 60


_platform_token_cache = ShortLivedTokenCache(reuse_s=_PLATFORM_TOKEN_REUSE_S)
_platform_token_minter: list = [None]


def _platform_token_once() -> str | None:
    """The shared wildcard read token for platform callers, minted at most
    every _PLATFORM_TOKEN_REUSE_S instead of on every roster request.

    Two pollers at 30 s each made this endpoint sign an RSA token 240 times
    an hour on the Ventuno Q (2026-11-09) and log every one of them — pure
    cost: every token was identical in scope and nothing ever used two at
    once. A None from the minter (keys not configured) is never reused, so
    the bare-URL fallback stays live. A change of minter function empties
    the cache, so a test that swaps ``_mint_mediamtx_jwt`` starts afresh.

    The reuse is timed on both clocks (ShortLivedTokenCache, issue #1023).
    Timed on the monotonic clock alone, a host that slept — Docker Desktop
    on a laptop: monotonic time stops, the wall clock steps forward on wake
    — kept handing the pipeline a token whose ``exp`` had passed, and every
    read of the camera got 401 from MediaMTX until the window ran out."""
    minter = _mint_mediamtx_jwt
    if _platform_token_minter[0] is not minter:
        _platform_token_cache.clear()
        _platform_token_minter[0] = minter
    return _platform_token_cache.get(minter)


@router.get("/cameras")
def list_camera_agent_sources(
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
    x_detect_hwaccel: str | None = Header(default=None, alias="X-Detect-Hwaccel"),
) -> dict[str, object]:
    """Return active cameras as frame sources for camera-agent.

    ``X-Detect-Hwaccel`` is the caller's **resolved** decode backend — what it
    can actually do, not what it was configured to want. When present it wins
    over ``settings.detect_hwaccel`` for the auto tap decision below.

    Why: handing out the full-resolution main stream is a bet that the reader
    has a GPU to absorb it. That bet used to be placed on a setting BOTH sides
    read independently, so a deployment with ``DETECT_HWACCEL=vaapi`` but no
    ``/dev/dri`` passed through got the main stream *and* software decode —
    several times the intended cost, silently. The reader is the only party
    that knows whether the render node is really there, so it now says so and
    we believe it. A caller that sends no header keeps the old behaviour.

    Prefer the MediaMTX internal RTSP tap so OpenNVR remains the owner of the
    camera connection. If the deployment disables that tap, fall back to the
    stored camera RTSP URL.

    The returned ``frame_url`` for MediaMTX tap paths includes a signed JWT
    (``?jwt=<token>``) so the camera-agent can authenticate with MediaMTX
    without needing the ``MEDIAMTX_SECRET`` key in its own config.
    """
    # An app key gets its roster; the site key gets every camera.
    roster = _app_roster(db, principal)
    is_app = roster is not None
    # Platform components share ONE wildcard token, minted once and reused
    # across requests for half its life (_platform_token_once). An app
    # never gets it: apps sit on a shared network, and a "~.*" token would
    # read every camera in the building and undo the roster below. Each
    # app URL carries a token for exactly its own camera path instead.
    cameras = (
        db.query(Camera)
        .filter(Camera.is_active == True)  # noqa: E712 - SQLAlchemy expression
        .order_by(Camera.id.asc())
        .all()
    )
    # An app key gets the cameras picked for it, and only those — an app
    # with nothing picked gets an empty roster rather than the fleet. The
    # site key (detect-pipeline, KAI-C) still gets every camera. Enforced
    # here, where the frames are actually handed out.
    if is_app:
        cameras = [c for c in cameras if int(c.id) in roster]
    # A webcam has no URL of its own, so it is served through the tap
    # even when the tap is switched off for IP cameras.
    any_webcam = any(is_publisher(c) for c in cameras)
    mediamtx_jwt: str | None = (
        _platform_token_once()
        if (settings.inference_use_mediamtx_tap or any_webcam) and not is_app
        else None
    )
    # The operator's masks (services.masks), one query for the fleet: what
    # the detect-pipeline's motion gate and object filter must ignore.
    from services.detection_settings import for_pipeline as detection_for_pipeline
    from services.detection_settings import normalize as normalize_detection
    from services.masks import masks_for_cameras

    masks = masks_for_cameras(db, (int(c.id) for c in cameras))
    # Cameras an app holds a live stay-active lease on (a class running):
    # the detect-pipeline keeps them at full decode instead of idling.
    from services.skill_assignments import stay_active_cameras

    try:
        stay_active = stay_active_cameras(db)
    except Exception:  # noqa: BLE001 — a lease never costs the fleet its listing
        logger.debug("stay-active leases unreadable", exc_info=True)
        db.rollback()   # a failed query poisons the transaction on Postgres
        stay_active = set()
    out: list[dict[str, object]] = []
    for cam in cameras:
        evidence_url: str | None = None
        playback_url: str | None = None
        stream_name = _build_stream_name(
            settings.mediamtx_stream_prefix,
            int(cam.id),
            str(cam.ip_address or ""),
        )
        if settings.inference_use_mediamtx_tap or is_publisher(cam):
            base = (settings.mediamtx_rtsp_url or "rtsp://mediamtx:8554").rstrip("/")
            # Serve the LOW-RES SUBSTREAM tap when this camera has a sub
            # source (stored substream_url or a derivable vendor path —
            # mirroring exactly the condition under which the provisioner
            # creates the {name}-sub MediaMTX path) AND the tap policy says
            # so. Policy (settings.inference_tap_stream): 'auto' picks the
            # substream on CPU-only decode and the MAIN stream when
            # hardware decode is configured (a GPU box can afford full-res
            # decode and gets full-res evidence crops; detection accuracy
            # is equal either way — the model input is a fixed square);
            # 'sub'/'main' force it. Cameras with no sub source keep the
            # main tap regardless. This is what makes "configure the
            # camera's substream" actually reach Tier-0: decoding the sub
            # instead of the full main stream is the ~5x CPU difference
            # the detect-pipeline README documents.
            from services.stream_service import substream_name

            # STORED substream_url ONLY — deliberately narrower than the
            # provisioner (which also derives vendor-convention URLs for
            # the agent's on-demand live view, where a wrong guess merely
            # falls back to stills). Tier-0 is ALWAYS-ON: handing it a
            # derived URL that happens to be wrong — a Hikvision-shaped
            # path on a camera whose substream is disabled — would kill
            # detection for that camera outright. The operator's stored
            # URL is their explicit, presumably verified word; a guess is
            # not, so a guess never steers the detector.
            has_sub = bool((cam.substream_url or "").strip())
            mode = (settings.inference_tap_stream or "auto").strip().lower()
            # The camera's own choice (detection settings → detect_stream)
            # wins over the service-wide policy: 'main' hands the main tap
            # (full-res detection and evidence on one stream), 'sub' pins the
            # sub tap. 'auto' leaves the decision here, plus the pipeline's
            # own floor on the sub stream's height.
            per_cam = (normalize_detection(cam.detection_settings) or {}).get("detect_stream")
            if per_cam in ("sub", "main"):
                mode = per_cam
            if mode == "main":
                use_sub = False
            elif mode == "sub":
                use_sub = has_sub
            else:  # auto (and any unknown value degrades to auto)
                # The caller's REPORTED capability wins; the setting is only a
                # declaration of intent. No header = pre-handshake caller, so
                # keep reading the setting for it.
                hw = (
                    x_detect_hwaccel
                    if x_detect_hwaccel is not None
                    else (settings.detect_hwaccel or "cpu")
                ).strip().lower()
                # "qualcomm" decodes a couple of streams on the board's
                # video hardware and the rest in software (detect-pipeline's
                # qualcomm_decode), so it is not a licence to hand every
                # caller of this endpoint full-resolution video: the camera
                # agent and the apps decode what they are given themselves.
                use_sub = has_sub and hw in _SUB_STREAM_BACKENDS
            tap_name = substream_name(stream_name) if use_sub else stream_name
            frame_url = f"{base}/{tap_name}"
            # Append JWT so the camera-agent can authenticate with MediaMTX.
            # Fall back to bare URL when minting failed (keys not configured,
            # test environment, etc.) — agent will still start, just unable
            # to fetch frames for the tap path.
            token = (
                _mint_mediamtx_jwt(camera_path=tap_name,
                                   username=f"app:{getattr(principal, 'app_id', 'app')}")
                if is_app else mediamtx_jwt
            )
            if token:
                frame_url = f"{frame_url}?jwt={urlquote(token, safe='.')}"
            source = "mediamtx-sub" if use_sub else "mediamtx"
            if use_sub:
                # The MAIN tap beside the sub one: the detect-pipeline
                # detects on the sub and cuts its evidence (best-frame
                # crops, scenes, plate candidates, Tier-1 escalations)
                # from the main stream while something is in front of
                # the camera — full-resolution evidence at substream
                # decode cost. Its own token for an app (one path per
                # token); the platform wildcard covers both for the rest.
                evidence_url = f"{base}/{stream_name}"
                main_token = (
                    _mint_mediamtx_jwt(camera_path=stream_name,
                                       username=f"app:{getattr(principal, 'app_id', 'app')}")
                    if is_app else mediamtx_jwt
                )
                if main_token:
                    evidence_url = f"{evidence_url}?jwt={urlquote(main_token, safe='.')}"
                # The recorder's playback endpoint for the same main stream:
                # the detect-pipeline fetches the frame of the MOMENT a
                # track's best crop was seen (playback.py), instead of the
                # nearest decoded keyframe. One playback-only token per
                # listing (_playback_token_once). For the platform's pipeline
                # only, never an app: it covers every camera's recordings,
                # which would undo the app's roster.
                playback_token = None if is_app else _playback_token_once()
                if settings.mediamtx_playback_url and playback_token:
                    playback_url = (f"{settings.mediamtx_playback_url.rstrip('/')}/get"
                                    f"?path={stream_name}&jwt={urlquote(playback_token, safe='.')}")
        elif is_app:
            # No tap: the camera's own RTSP URL is all there is, and it
            # embeds the camera's credentials. Never hand that to an app —
            # it would be the camera's password, not a scoped grant. The
            # app still sees the camera in its roster and can use the
            # roster-scoped snapshot route.
            frame_url = ""
            source = "none"
        elif cam.rtsp_url:
            frame_url = str(cam.rtsp_url)
            source = "camera"
        else:
            continue

        name = str(cam.name or f"Camera {cam.id}")
        role_bits = [name]
        if cam.location:
            role_bits.append(f"location: {cam.location}")
        if cam.description:
            role_bits.append(str(cam.description))
        role = "; ".join(role_bits)

        out.append(
            {
                "camera_id": f"cam{cam.id}",
                "open_nvr_camera_id": str(cam.id),
                "name": name,
                "frame_url": frame_url,
                "role": role,
                "source": source,
                # The main tap, offered only beside a sub frame_url (see
                # above); None otherwise. The detect-pipeline's evidence
                # source reads it; everything else may ignore it.
                "evidence_url": evidence_url,
                # MediaMTX playback for the main stream, beside evidence_url
                # (None without a sub tap or a playback server).
                "playback_url": playback_url,
                # Per-camera capability assignment. [] = nothing
                # assigned: the camera is eligible for any skill's picker
                # but adopted by none, so no app inference runs on it.
                "assignments": list(cam.assignments or []),
                # Tier-0 detection on/off (NULL = on). detect-pipeline
                # skips a camera with analyze=false; it keeps recording.
                "analyze": cam.detection_enabled is not False,
                # The operator's masks (services.masks): polygons in 0..1
                # of the frame. motion_masks blind the motion gate;
                # object_masks drop detections standing inside them.
                # Always present (empty lists = none drawn).
                **masks.get(int(cam.id), {"motion_masks": [], "object_masks": []}),
                # This camera's overrides of the pipeline's global knobs
                # (services/detection_settings.py). {} = inherit all.
                # Core-only fields (keep_boxes) stay out of it.
                "detection": detection_for_pipeline(cam.detection_settings),
                # An app needs this camera watched closely right now
                # (services.skill_assignments, stay-active leases): no
                # idle decode while it is true.
                "stay_active": int(cam.id) in stay_active,
            }
        )

    return {"cameras": out}



@router.post("/interactive", status_code=204)
def camera_agent_interactive(
    principal=Depends(_require_internal_key),
    source: str = Body("camera-agent", embed=True),
) -> None:
    """The camera agent is in a conversation: hold the enrichment
    backfill (services.enrichment_governor.note_interactive) so a person
    talking to the box never queues behind history on the adapters.
    The agent sends one of these per turn, rate-limited on its side."""
    from services.enrichment_governor import note_interactive

    note_interactive(str(source or "camera-agent")[:40])


@router.get("/cameras/{camera_id}/description")
async def camera_description(
    camera_id: int,
    max_age_s: float = 30.0,
    prefer_store: bool = False,
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """What is on this camera now, from one shared path (RFC-0004 step 3,
    ``services/camera_description.py``): one gated caption of the
    pipeline's current full frame, shared by every asker while it runs
    and kept for ``max_age_s``; with ``prefer_store`` the newest described
    visit answers first when it is younger than ``max_age_s`` and nothing
    newer has started (an app that wants "what was just seen"); when no
    fresh look can be made, the newest thing known, stamped stale with a
    reason. The agent's live look and the Mirror's scene line ask here
    instead of the caption model: the same whole-frame answer as before,
    once per interval instead of once per asker.
    """
    from services.camera_description import describe

    # An APP key asks only about a camera it was given, as on the apps'
    # own door (app_platform): the answer is what the camera sees, and
    # asking can make the caption model run.
    roster = _app_roster(db, principal)
    if roster is not None and int(camera_id) not in roster:
        raise HTTPException(status_code=404, detail="unknown camera")
    max_age_s = max(0.0, min(3600.0, float(max_age_s)))
    return await describe(int(camera_id), max_age_s, prefer_store=bool(prefer_store))


@router.get("/status")
def camera_agent_system_status(
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """The system as the camera agent can speak it: each active camera's
    live connectivity and observed recording state, and the recording
    disk against its purge floor.

    One read for "is everything okay?", "is any camera offline?", "is the
    gate recording?", "how much space is left?". The same derivations the
    operator's camera list and the retention service use, so the agent and
    the UI never disagree (Ventuno Q, 2026-11-09: camera 23's recordings
    froze for hours while the agent could only describe the live frame).
    An app key sees its roster; the site key sees every camera.
    """
    import shutil
    from pathlib import Path

    from sqlalchemy import func

    from routers.cameras import _derive_recording_state
    from services.camera_status_service import get_camera_status_service
    from services.segment_health import degraded_cameras
    from services.retention_service import RetentionService
    from services.storage_service import get_effective_recordings_base_path

    roster = _app_roster(db, principal)
    cameras = (
        db.query(Camera)
        .filter(Camera.is_active == True)  # noqa: E712 - SQLAlchemy expression
        .order_by(Camera.id.asc())
        .all()
    )
    if roster is not None:
        cameras = [c for c in cameras if int(c.id) in roster]
    ids = [int(c.id) for c in cameras]
    svc = get_camera_status_service()
    live = svc.snapshot(ids) if ids else {}
    since = svc.online_since(ids) if ids else {}
    latest: dict[int, datetime] = {}
    rec_cfg: dict[int, bool] = {}
    if ids:
        latest = dict(
            db.query(Recording.camera_id, func.max(Recording.start_time))
            .filter(Recording.camera_id.in_(ids))
            .group_by(Recording.camera_id)
            .all()
        )
        rec_cfg = dict(
            db.query(CameraConfig.camera_id, CameraConfig.recording_enabled)
            .filter(CameraConfig.camera_id.in_(ids))
            .all()
        )
    try:
        degraded_ids = degraded_cameras(db, ids) if ids else set()
        from services.frame_health import frozen_cameras

        frozen_ids = frozen_cameras(db, ids) if ids else set()
    except Exception:  # noqa: BLE001 - a status read must never raise
        degraded_ids = set()
        frozen_ids = set()
    now = datetime.now(UTC)
    from services.recording_watchdog import stall_thresholds

    stall_after = stall_thresholds(db, ids)
    out: list[dict[str, object]] = []
    for cam in cameras:
        last = latest.get(cam.id)
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        enabled = bool(rec_cfg.get(cam.id, False))
        online = live.get(cam.id)
        up_since = since.get(cam.id)
        out.append({
            "camera_id": f"cam{cam.id}",
            "open_nvr_camera_id": str(cam.id),
            "name": cam.name,
            "online": online,
            "online_since": up_since.isoformat() if up_since else None,
            "recording_enabled": enabled,
            "recording_state": _derive_recording_state(
                cam, enabled, last, now, online, up_since, degraded=cam.id in degraded_ids,
                stall_after=stall_after.get(cam.id)),
            "last_recording_at": last.isoformat() if last else None,
            # "frozen": the same frame keeps coming back (a stuck stream
            # or relay, a looping file); "live" otherwise. From the
            # enrichment tier's own reuse signal, services/frame_health.py.
            "picture": "frozen" if cam.id in frozen_ids else "live",
        })
    # The recording disk: free space against the retention floor. Never
    # fails the read — a missing path or settings row leaves the fields
    # null and the agent says it could not check the disk.
    storage: dict[str, object] = {"path": None, "free_gb": None, "total_gb": None, "min_free_gb": None}
    try:
        base = Path(get_effective_recordings_base_path(db))
        storage["path"] = str(base)
        if base.exists():
            usage = shutil.disk_usage(str(base))
            storage["free_gb"] = round(usage.free / (1024 ** 3), 1)
            storage["total_gb"] = round(usage.total / (1024 ** 3), 1)
        floor = RetentionService.effective_min_free_gb(
            RetentionService._get_retention_settings(db), base)
        storage["min_free_gb"] = round(float(floor), 1) if floor is not None else None
    except Exception:  # noqa: BLE001 - a status read must never raise
        logger.debug("camera-agent status: storage read failed", exc_info=True)
    return {"cameras": out, "storage": storage, "checked_at": now.isoformat()}


@router.get("/recordings/frame")
async def internal_recording_frame(
    camera_id: int = Query(..., description="Camera ID"),
    at: str = Query(..., description="Wall-clock instant (ISO 8601)"),
    principal=Depends(_require_internal_key),
    db: Session = Depends(get_db),
):
    """One JPEG from recorded footage at a past instant, for the agent's
    describe_window. Reuses the recordings clip-resolution + ffmpeg extract;
    internal-key authed like the other camera-agent endpoints."""
    import asyncio
    from datetime import UTC, datetime

    from fastapi.responses import Response

    from routers.recordings import _extract_recording_frame, _resolve_frame_job

    try:
        at_dt = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail="bad 'at' timestamp")
    if at_dt.tzinfo is None:
        at_dt = at_dt.replace(tzinfo=UTC)

    roster = _app_roster(db, principal)
    if roster is not None and int(camera_id) not in roster:
        raise HTTPException(status_code=404, detail="no recording at that time")
    job = _resolve_frame_job(db, camera_id, at_dt)
    if job is None:
        raise HTTPException(status_code=404, detail="no recording at that time")
    jpeg = await asyncio.to_thread(_extract_recording_frame, job[0], job[1])
    if not jpeg:
        raise HTTPException(status_code=502, detail="could not extract frame")
    return Response(
        content=jpeg, media_type="image/jpeg",
        headers={"Cache-Control": "max-age=86400"},
    )


@router.get("/skills", dependencies=[Depends(_require_internal_key)])
async def internal_skills_registry(db: Session = Depends(get_db)):
    """RFC-0002 Phase 1: the skills-registry view, on the internal door.

    Same derivation (and same TTL-cached KAI-C probes) as the operator's
    ``GET /api/v1/skills`` — this route exists because the camera agent
    is a service authenticating with ``X-Internal-Api-Key``, not a user
    with a JWT. One view, two doors; the derivation stays in
    ``services/skills_registry.py`` so they can never drift.
    """
    from models import InstalledApp
    from routers.ai_models import _load_tasks_registry
    from routers.skills import _kai_c_view
    from services import skill_assignments
    from services.skills_registry import derive_skills

    health, caps = await _kai_c_view()
    return derive_skills(
        tasks_registry=_load_tasks_registry(),
        adapters_health=health,
        adapters_caps=caps,
        apps_rows=db.query(InstalledApp).all(),
        assignments=skill_assignments.assignments_by_skill(db),
    )
