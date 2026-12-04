# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Entry-screening compliance: the list, the report, the export.

The read side of ``services/guardscan_event_consumer.py``. Every
screening the guard-scan app ruled on is here, the clean ones included,
because that is what makes a compliance figure mean anything: complete
scans over ALL screenings, not a count of complaints.

Three surfaces, one table:

* ``GET /guardscan/screenings`` — the searchable history, with the
  photos of who was scanned.
* ``GET /guardscan/report``     — day, week or month buckets, per guard
  and per camera, in the operator's local time.
* ``GET /guardscan/export``     — the same rows as CSV.
* ``PUT /guardscan/screenings/{id}/review`` — what a person saw on the
  recording, part by part; ``GET /guardscan/reviews/export`` hands those
  back as the labels the rule is tuned against (tools/replay.py).

Scope: an operator sees screenings on cameras they may view
(``services.camera_scope``), exactly like alerts and events.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from datetime import UTC, datetime, timedelta, timezone

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from core.auth import get_current_active_user
from core.database import get_db, release
from core.permissions import RequirePermission
from core.pagination import resolve_total
from models import GuardScreening, User

logger = logging.getLogger(__name__)

#: Screenings are security records with photographs of customers, so
#: they sit behind the same permission as the alert inbox rather than a
#: new one — a new permission would be granted to nobody on an existing
#: install, and the page would be invisible until an admin noticed.
#: The SPA gates the page on the same name (see usePermissions), so the
#: two cannot drift into "the page is hidden but the API answers".
VIEW_PERMISSION = "alerts.view"

router = APIRouter(prefix="/guardscan", tags=["guard-scan"],
                   dependencies=[Depends(RequirePermission(VIEW_PERMISSION))])

VERDICTS = ("compliant", "partial", "incomplete", "no_scan")
_MAX_LIMIT = 200

#: The parts a reviewer judges on the recording: the procedure as guards
#: are seen doing it (both arms, then front and back, each from the
#: shoulders to the hips and from the hips to the feet). FIXED, not the
#: app's configured surfaces: the review records what happened, and the
#: same answers have to be comparable across every rule tried against
#: them. Feet are recorded but are not part of "complete".
REVIEW_PARTS = ("left_arm", "right_arm", "front_upper", "front_legs",
                "back_upper", "back_legs", "feet")
_SOP_PARTS = REVIEW_PARTS[:6]
Answer = Literal["yes", "no", "unsure"]


def review_outcome(verdict: str, review: dict | None) -> str | None:
    """How the system's verdict compares with what the reviewer saw.

    agrees            both say complete, or both say not
    too_strict        the reviewer saw every part scanned; the system did not
    missed_skip       the reviewer saw a part skipped; the system passed it
    not_a_screening   nobody was being screened; the system thought so
    unsure            the reviewer could not tell every part
    """
    if not review:
        return None
    if review.get("real") == "no":
        return "not_a_screening"
    if review.get("real") != "yes":
        return "unsure"
    parts = review.get("parts") or {}
    answers = [parts.get(p) for p in _SOP_PARTS]
    if "no" in answers:
        people_complete = False
    elif all(a == "yes" for a in answers):
        people_complete = True
    else:
        return "unsure"
    system_complete = verdict == "compliant"
    if people_complete == system_complete:
        return "agrees"
    return "too_strict" if people_complete else "missed_skip"


def _scope(q, scope: set[int] | None):
    """Restrict to the caller's visible cameras.

    A screening with no resolvable camera is visible to nobody but a
    superuser: it cannot be scoped, and guessing in the permissive
    direction is how a camera someone may not see leaks.
    """
    if scope is None:
        return q
    if not scope:
        return q.filter(False)
    return q.filter(GuardScreening.camera_id.in_(sorted(scope)))


def _row_out(row: GuardScreening) -> dict:
    def _load(text):
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return None

    return {
        "id": row.id,
        "session_id": row.session_id,
        "camera_id": row.camera_id,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "ended_at": row.ended_at.isoformat() if row.ended_at else None,
        "verdict": row.verdict,
        "score": row.score,
        "coverage": row.coverage,
        "order_score": row.order_score,
        "steps_done": _load(row.steps_done) or [],
        "steps_missing": _load(row.steps_missing) or [],
        # Seconds after started_at at which each surface was credited;
        # {} for screenings recorded before the app sent them.
        "step_times": _load(row.step_times) or {},
        # The rule that judged it; null for screenings from before the
        # app sent one.
        "rule": _load(row.rule),
        "review": _load(row.review),
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
        "review_outcome": review_outcome(row.verdict, _load(row.review)),
        "flagged": bool(row.flagged),
        "ended_by": row.ended_by,
        "duration_s": row.duration_s,
        "engaged_s": row.engaged_s,
        "guard_key": row.guard_key,
        "guard_name": row.guard_name,
        # The alarm this screening raised, when it raised one. Stored
        # since the ledger was added and returned by nothing, so a
        # flagged screening and the critical alert about it could not be
        # joined by anyone reading either surface.
        "alert_id": row.alert_id,
        # Names only; the bytes come from the image route below.
        "images": sorted((_load(row.images) or {}).keys()),
    }


def _parse_bound(value: str | None):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@router.get("/screenings")
async def list_screenings(
    camera_id: int | None = Query(None),
    verdict: str | None = Query(None, description="compliant|partial|incomplete|no_scan"),
    outcome: str | None = Query(
        None, description="'problems' for everything that was not a complete "
                          "scan, 'compliant' for the clean ones"),
    guard: str | None = Query(None, description="Guard name or key"),
    flagged: bool | None = Query(None, description="Only scanner-flagged"),
    alert_id: str | None = Query(None, max_length=64,
                                 description="The screening that raised this alarm"),
    reviewed: bool | None = Query(None, description="Only reviewed (true) "
                                  "or only waiting for a review (false)"),
    from_: str | None = Query(None, alias="from"),
    to: str | None = Query(None),
    skip: int = Query(0, ge=0, le=100_000),
    limit: int = Query(50, ge=1, le=_MAX_LIMIT),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """Screenings, newest first — the searchable history."""
    from services.camera_scope import visible_camera_ids

    q = _scope(db.query(GuardScreening), visible_camera_ids(db, current_user))
    if camera_id is not None:
        q = q.filter(GuardScreening.camera_id == camera_id)
    if verdict:
        q = q.filter(GuardScreening.verdict == verdict)
    # The rows an operator came for are the ones that went wrong, and on
    # a busy door they are a handful among hundreds — findable only by
    # scrolling past everything that went right.
    if outcome == "problems":
        q = q.filter(GuardScreening.verdict != "compliant")
    elif outcome == "compliant":
        q = q.filter(GuardScreening.verdict == "compliant")
    if guard:
        like = f"%{guard}%"
        q = q.filter(GuardScreening.guard_name.ilike(like)
                     | GuardScreening.guard_key.ilike(like))
    if flagged is not None:
        q = q.filter(GuardScreening.flagged.is_(flagged))
    # The alarm bell opens the screening an alarm is about, not a
    # generic photo viewer; the alarm only knows its own id.
    if alert_id:
        q = q.filter(GuardScreening.alert_id == alert_id)
    if reviewed is True:
        q = q.filter(GuardScreening.reviewed_at.isnot(None))
    elif reviewed is False:
        q = q.filter(GuardScreening.reviewed_at.is_(None))
    if (lower := _parse_bound(from_)) is not None:
        q = q.filter(GuardScreening.ended_at >= lower)
    if (upper := _parse_bound(to)) is not None:
        q = q.filter(GuardScreening.ended_at <= upper)

    rows = (q.order_by(GuardScreening.ended_at.desc(), GuardScreening.id.desc())
            .offset(skip).limit(limit).all())
    return {"screenings": [_row_out(r) for r in rows],
            "total": resolve_total(len(rows), skip, limit, q.count)}


@router.get("/live")
async def live_screenings(
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """Screenings under way right now, from the app's progress messages.

    Held in memory, never stored (services/guardscan_live.py): which
    surfaces are done, which one the wand is on now, and how long it has
    run. A screening leaves this list as it is recorded as completed.
    """
    from services import guardscan_live
    from services.camera_scope import visible_camera_ids

    scope = visible_camera_ids(db, current_user)
    release(db)
    return {"screenings": guardscan_live.snapshot(scope)}


@router.get("/report")
async def compliance_report(
    days: int = Query(7, ge=1, le=92),
    period: str = Query("day", description="day|week|month"),
    camera_id: int | None = Query(None),
    tz_offset_minutes: int = Query(0),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """How consistently the procedure was followed, by period and guard.

    Buckets are formed in the operator's LOCAL time, as the browser
    reports it: a shift that runs to 01:00 belongs to the day the guard
    thinks it does, not to whatever UTC says.
    """
    from services.camera_scope import visible_camera_ids

    now = datetime.now(UTC)
    local = timezone(timedelta(minutes=max(-14 * 60,
                                           min(14 * 60, int(tz_offset_minutes)))))
    start = now - timedelta(days=days)

    q = _scope(db.query(GuardScreening), visible_camera_ids(db, current_user))
    q = q.filter(GuardScreening.ended_at >= start)
    if camera_id is not None:
        q = q.filter(GuardScreening.camera_id == camera_id)
    rows = q.all()

    buckets: dict[str, dict] = {}
    guards: dict[str, dict] = {}
    cameras: dict[int, dict] = {}
    hours: dict[int, dict] = {}
    missed: dict[str, int] = {}
    totals = _tally()
    reviews = {"reviewed": 0, "agrees": 0, "too_strict": 0, "missed_skip": 0,
               "not_a_screening": 0, "unsure": 0}

    for row in rows:
        when = row.ended_at
        if when is None:
            continue
        here = _utc(when).astimezone(local)
        key, label, short = _bucket(here, period)
        _count(buckets.setdefault(key, _tally(label=label, key=key, short=short)),
               row)
        who = row.guard_name or row.guard_key or "unidentified"
        _count(guards.setdefault(who, _tally(label=who)), row)
        cam = row.camera_id
        if cam is not None:
            _count(cameras.setdefault(cam, _tally(label=f"cam{cam}",
                                                  camera_id=cam)), row)
        # Hour of the working day, in the operator's OWN time — a
        # compliance rate that collapses at closing is a staffing fact,
        # and "closing" is a local idea. The same reason the day buckets
        # use `local`.
        _count(hours.setdefault(here.hour, _tally(label=f"{here.hour:02d}:00",
                                                  hour=here.hour)), row)
        # Which surfaces actually get skipped. The rows have carried this
        # since the ledger landed and nothing ever counted it, yet it is
        # the most actionable number here: "the back is missed four times
        # more than anything else" is a training instruction, where a
        # compliance percentage is only a score.
        for step in _steps(row.steps_missing):
            missed[step] = missed.get(step, 0) + 1
        _count(totals, row)
        # How often the field agrees with the system: the measure of the
        # rule itself, where compliance is the measure of the guards.
        if row.reviewed_at is not None:
            outcome = review_outcome(row.verdict, _load_json(row.review))
            if outcome:
                reviews["reviewed"] += 1
                reviews[outcome] += 1

    return {
        "days": days,
        "period": period,
        "tz_offset_minutes": int(tz_offset_minutes),
        "generated_at": now.isoformat(),
        "totals": _finish(totals),
        "buckets": [_finish(b) for b in
                    sorted(buckets.values(), key=lambda b: b["key"], reverse=True)],
        "guards": [_finish(g) for g in
                   sorted(guards.values(), key=lambda g: -g["screenings"])],
        "cameras": [_finish(c) for c in
                    sorted(cameras.values(), key=lambda c: -c["screenings"])],
        # Worst first: the report reads top-down and the top line is the
        # one to act on.
        "missed": [{"step": step, "count": n} for step, n in
                   sorted(missed.items(), key=lambda kv: (-kv[1], kv[0]))],
        # Chronological, and only the hours that saw anybody — a table of
        # twenty-four rows, twenty of them zero, hides the four that matter.
        "hours": [_finish(h) for h in
                  sorted(hours.values(), key=lambda h: h["hour"])],
        "reviews": reviews,
    }


def _cell(text: str) -> str:
    """Free text bound for a spreadsheet: a leading = + - @ would be run
    as a formula when the file is opened, so it is quoted off."""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _load_json(text: str | None):
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _utc(when: datetime) -> datetime:
    """Read a stored timestamp as UTC when it carries no zone.

    ``ended_at`` is documented tz-aware UTC and Postgres returns it that
    way, but a backend that drops the zone (SQLite does) hands back a
    NAIVE datetime — and `.astimezone()` then reads it as the SERVER's
    local time, not UTC. On a machine in Delhi that silently moves every
    screening five and a half hours, which lands them in the wrong day
    bucket and the wrong hour of the working day.

    The same assumption `_parse_bound` already makes for query bounds.
    """
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _steps(text: str | None) -> list[str]:
    """The step labels stored on a screening, or nothing.

    Bad JSON is treated as no steps rather than raised: one malformed
    row written by some future producer must not take the whole report
    down with it.
    """
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except ValueError:
        return []
    return [s for s in parsed if isinstance(s, str)] if isinstance(parsed, list) else []


def _tally(**extra) -> dict:
    out = {"screenings": 0, "flagged": 0, "score_sum": 0.0}
    out.update({v: 0 for v in VERDICTS})
    out.update(extra)
    return out


def _count(tally: dict, row: GuardScreening) -> None:
    tally["screenings"] += 1
    if row.verdict in tally:
        tally[row.verdict] += 1
    if row.flagged:
        tally["flagged"] += 1
    tally["score_sum"] += float(row.score or 0.0)


def _finish(tally: dict) -> dict:
    total = tally["screenings"]
    out = dict(tally)
    out.pop("score_sum", None)
    # Compliance is complete scans over ALL screenings. With nothing
    # screened it is not "100%" — it is not a number at all, and saying
    # 100 would put a green tile over a camera nobody walked past.
    out["compliance"] = round(100.0 * tally["compliant"] / total, 1) if total else None
    out["mean_score"] = round(tally["score_sum"] / total, 1) if total else None
    return out


def _bucket(when: datetime, period: str) -> tuple[str, str, str]:
    """Sort key, full label, and a label short enough for an axis.

    Two labels because they answer in different amounts of room. A
    chart's axis gives a bucket about forty pixels, where "September
    2026" is an ellipsis; a tooltip has the whole line and should say
    which September. The short form is built HERE rather than clipped in
    the browser — the client used to take the first two words, which
    turned "Week 37, 2026" into "Week 37," with the comma still on.

    A short month needs no year: this report spans at most 92 days, so
    two months in one chart are never the same month.
    """
    if period == "month":
        return when.strftime("%Y-%m"), when.strftime("%B %Y"), when.strftime("%b")
    if period == "week":
        year, week, _ = when.isocalendar()
        return (f"{year:04d}-W{week:02d}", f"Week {week}, {year}", f"W{week:02d}")
    return (when.strftime("%Y-%m-%d"), when.strftime("%a %d %b %Y"),
            when.strftime("%a %d"))


@router.get("/export")
async def export_screenings(
    days: int = Query(30, ge=1, le=92),
    camera_id: int | None = Query(None),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """The screenings as CSV, for an audit file or a spreadsheet."""
    from services.camera_scope import visible_camera_ids

    q = _scope(db.query(GuardScreening), visible_camera_ids(db, current_user))
    q = q.filter(GuardScreening.ended_at >= datetime.now(UTC) - timedelta(days=days))
    if camera_id is not None:
        q = q.filter(GuardScreening.camera_id == camera_id)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ended_at", "camera_id", "guard", "verdict", "score",
                     "steps_done", "steps_missing", "flagged", "duration_s",
                     "ended_by", "session_id", "alert_id"])
    for row in q.order_by(GuardScreening.ended_at.desc()).limit(20_000):
        writer.writerow([
            row.ended_at.isoformat() if row.ended_at else "",
            row.camera_id or "",
            row.guard_name or row.guard_key or "",
            row.verdict,
            row.score,
            " ".join(json.loads(row.steps_done or "[]")),
            " ".join(json.loads(row.steps_missing or "[]")),
            "yes" if row.flagged else "no",
            row.duration_s or "",
            row.ended_by or "",
            row.session_id,
            row.alert_id or "",
        ])
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M")
    return Response(
        content=buf.getvalue(), media_type="text/csv",
        headers={"Content-Disposition":
                 f'attachment; filename="screenings-{stamp}.csv"'})


@router.get("/screenings/{screening_id}/images/{name}")
async def get_screening_image(
    screening_id: int,
    name: str,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """One evidence photo from a screening — who was scanned, and by whom."""
    from services.camera_scope import visible_camera_ids

    row = (_scope(db.query(GuardScreening), visible_camera_ids(db, current_user))
           .filter(GuardScreening.id == screening_id).first())
    if row is None or not row.images:
        raise HTTPException(status_code=404, detail="no such screening image")
    try:
        rel = (json.loads(row.images) or {}).get(name)
    except ValueError:
        rel = None
    if not isinstance(rel, str) or not rel:
        raise HTTPException(status_code=404, detail="no such screening image")

    from services.evidence_store import resolve_evidence

    path = resolve_evidence(rel)
    if path is None:
        raise HTTPException(status_code=404, detail="evidence file missing")
    release(db)
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "max-age=86400"})


class ReviewIn(BaseModel):
    """What a reviewer saw on the recording."""

    real: Answer = Field(description="Was somebody being screened at all")
    parts: dict[str, Answer] = Field(default_factory=dict)
    #: Seconds after the screening started at which the reviewer saw the
    #: wand on each part: what tells a rule that credited the right part
    #: from one that credited it by accident.
    at: dict[str, float] = Field(default_factory=dict)
    note: str = Field("", max_length=500)

    @field_validator("parts", "at")
    @classmethod
    def _known_parts(cls, value: dict) -> dict:
        unknown = sorted(set(value) - set(REVIEW_PARTS))
        if unknown:
            raise ValueError(f"unknown part(s): {', '.join(unknown)}")
        return value

    @field_validator("at")
    @classmethod
    def _sane_times(cls, value: dict) -> dict:
        for part, secs in value.items():
            if not 0 <= secs <= 86_400:
                raise ValueError(f"{part}: time out of range")
        return {k: round(float(v), 1) for k, v in value.items()}


@router.put("/screenings/{screening_id}/review")
async def review_screening(
    screening_id: int,
    body: ReviewIn,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """Record what a person saw on the recording of a screening.

    Saving again replaces the earlier review; the audit log keeps who
    said what, and when. Same permission as acknowledging the alarm the
    screening raised: whoever may act on the alarm may say whether the
    alarm was right.
    """
    from services.camera_scope import visible_camera_ids

    row = (_scope(db.query(GuardScreening), visible_camera_ids(db, current_user))
           .filter(GuardScreening.id == screening_id).first())
    if row is None:
        raise HTTPException(status_code=404, detail="no such screening")
    now = datetime.now(UTC)
    review = {
        "real": body.real,
        "parts": {p: body.parts[p] for p in REVIEW_PARTS if p in body.parts},
        "at": {p: body.at[p] for p in REVIEW_PARTS if p in body.at},
        "note": body.note.strip(),
        "by": current_user.username,
        "by_id": current_user.id,
    }
    row.review = json.dumps(review)
    row.reviewed_at = now
    db.commit()

    from services.audit_service import audit_request

    audit_request(
        db, request, action="guardscan.review", user_id=current_user.id,
        entity_type="guard_screening", entity_id=str(row.id),
        details={"session": row.session_id, "verdict": row.verdict,
                 "outcome": review_outcome(row.verdict, review),
                 "real": body.real, "parts": review["parts"]},
    )
    return _row_out(row)


@router.get("/reviews/export")
async def export_reviews(
    days: int = Query(92, ge=1, le=92),
    camera_id: int | None = Query(None),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """Every reviewed screening as CSV: the labels the rule is tuned with.

    One row per screening, in the shape ``tools/replay.py --labels``
    reads: the session, the system's verdict, and the reviewer's answer
    and moment for each part (seconds after the screening started).
    """
    from services.camera_scope import visible_camera_ids

    q = _scope(db.query(GuardScreening), visible_camera_ids(db, current_user))
    q = q.filter(GuardScreening.reviewed_at.isnot(None),
                 GuardScreening.ended_at >= datetime.now(UTC) - timedelta(days=days))
    if camera_id is not None:
        q = q.filter(GuardScreening.camera_id == camera_id)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["session", "camera_id", "started_at", "ended_at", "verdict",
                     "steps_done", "outcome", "real_screening", *REVIEW_PARTS,
                     *(f"{p}_at_s" for p in REVIEW_PARTS), "notes", "labeller",
                     "reviewed_at", "rule"])
    for row in q.order_by(GuardScreening.ended_at.desc()).limit(20_000):
        review = _load_json(row.review) or {}
        parts, at = review.get("parts") or {}, review.get("at") or {}
        writer.writerow([
            row.session_id, row.camera_id or "",
            row.started_at.isoformat() if row.started_at else "",
            row.ended_at.isoformat() if row.ended_at else "",
            row.verdict, " ".join(_steps(row.steps_done)),
            review_outcome(row.verdict, review) or "",
            review.get("real", ""),
            *(parts.get(p, "") for p in REVIEW_PARTS),
            *(at.get(p, "") for p in REVIEW_PARTS),
            _cell(review.get("note", "")), _cell(review.get("by", "")),
            row.reviewed_at.isoformat() if row.reviewed_at else "",
            row.rule or "",
        ])
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M")
    return Response(
        content=buf.getvalue(), media_type="text/csv",
        headers={"Content-Disposition":
                 f'attachment; filename="screening-reviews-{stamp}.csv"'})
