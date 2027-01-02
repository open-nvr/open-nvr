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

"""Recording-health watchdog.

For an NVR, "a camera silently stopped recording" is the worst failure mode —
before this watchdog, nothing surfaced it and the gap was only discovered when
someone went looking for footage days later.

Every couple of minutes: one indexed query for the newest segment per active
recording-enabled camera. A camera whose latest segment is older than its
stall threshold (a few missed segments, scaled to the camera's segment
length: see ``stall_threshold_seconds``) gets a ``recording_stalled``
CameraEvent (state ``active``); recovery writes state ``inactive``. Events
land in the existing camera_events store, so they show up wherever camera
events do and are pruned by the normal retention housekeeping.

Each pass also returns every camera stalled right now; main.py hands those to
``services.stall_reconnect``, which reconnects the ones still connected.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func

from core.camera_source import is_publisher
from core.config import settings
from core.database import SessionLocal
from core.logging_config import recording_logger
from models import Camera, CameraEvent, Recording
from services.recording_paths import find_latest_recording_file
from services.segment_health import segment_seconds_for
from services.storage_service import get_effective_recordings_base_path

EVENT_TYPE = "recording_stalled"

# The threshold at the default 1-minute segments, and the floor for every
# other length: 3 missed segments + one segment length of slack for webhook
# lag. Compare against ``stall_threshold_seconds``, not this, wherever the
# camera is known: a longer segment needs a longer threshold.
STALL_THRESHOLD_SECONDS = 4 * 60
# MediaMTX's limit for recordSegmentDuration (schemas.MAX_RECORDING_SEGMENT_SECONDS).
MAX_SEGMENT_SECONDS = 86_400
# Don't flag cameras that were only just created/enabled.
GRACE_PERIOD_SECONDS = 5 * 60

CHECK_INTERVAL_SECONDS = 2 * 60


def effective_segment_seconds(per_camera: int | None) -> int:
    """The longest segment this camera's recorder may be writing: its own
    configured length or the global one. The pause/resume path writes the
    global length, so the running recorder may use either.

    Never more than a day, which is the longest segment MediaMTX cuts: the
    stall threshold grows with this, and a row holding a nonsense value
    (written before the API bounded it) must not silence the alarm."""
    longest = max(int(per_camera or 0), int(settings.recording_segment_seconds or 60))
    return min(longest, MAX_SEGMENT_SECONDS)


def stall_threshold_seconds(segment_seconds: int | None = None) -> int:
    """How old the newest segment's START may be before the camera counts as
    stalled, for a recorder cutting ``segment_seconds`` segments (None: the
    global length).

    A segment is indexed only when it closes, so on a healthy camera the
    newest indexed segment started up to two segment lengths ago: one for
    itself, one for the segment still being written. Past that, plus slack
    for webhook lag and the wait for a keyframe, a segment is missing. At
    the default 60 s this is ``STALL_THRESHOLD_SECONDS``. A fixed 4 minutes
    flagged every camera with segments longer than about two minutes as
    stalled between closes (#1443).
    """
    seg = effective_segment_seconds(segment_seconds)
    return max(STALL_THRESHOLD_SECONDS, 2 * seg + 120)


def stall_thresholds(db, camera_ids) -> dict[int, int]:
    """``stall_threshold_seconds`` for each of ``camera_ids``, in one query.

    For every reader of recording state (the camera list, the metrics, the
    agent status): they must judge a camera by the threshold the watchdog
    uses for it, or the badge and the ``recording_stalled`` alarm disagree.
    """
    from models import CameraConfig

    ids = [int(i) for i in camera_ids]
    out = dict.fromkeys(ids, stall_threshold_seconds())
    if ids:
        rows = (
            db.query(CameraConfig.camera_id, CameraConfig.recording_segment_seconds)
            .filter(CameraConfig.camera_id.in_(ids))
            .all()
        )
        for cid, seg in rows:
            out[int(cid)] = stall_threshold_seconds(seg)
    return out


def _still_stalled_on_disk(
    camera_id: int, root, threshold: datetime, now: datetime
) -> bool:
    """Filesystem cross-check for a suspected stall.

    The recordings table is webhook-fed; a webhook lag while recording
    continues would look like a stall. Return True only if the disk also has
    no clip newer than ``threshold`` (scans just the current/previous hour
    dir, so it is cheap). On any error, fall back to trusting the DB verdict.
    """
    if root is None:
        return True
    try:
        fs_latest = find_latest_recording_file(camera_id, root, now)
    except Exception:
        return True
    return fs_latest is None or fs_latest[1] < threshold


def _purged_since(camera_id: int, since: datetime) -> bool:
    """True when a disk-pressure purge removed footage of this camera that
    was recorded after ``since`` (the stall threshold).

    Such a clip would have shown the camera recording; with it gone a camera
    that is still closing segments would get a false ``recording_stalled``
    in the gap before the next segment lands (#1280). A purge that only took
    older footage (ordinary rotation) changes nothing the verdict rests on,
    so it defers nothing: a camera that really stopped is still reported.
    The deferral ends by itself once the threshold has moved past the
    removed clip.
    """
    try:
        from services.retention_service import newest_purged_footage_at

        purged = newest_purged_footage_at(camera_id)
    except Exception:
        return False
    if purged is None:
        return False
    if purged.tzinfo is None:
        purged = purged.replace(tzinfo=UTC)
    return purged >= since


def _webcam_publishing_ids(cameras, now: datetime) -> set[int]:
    """Webcams that have had a publisher for at least their stall threshold.

    A webcam records only while something publishes into its path, and a
    closed browser tab is a normal state, not a recording failure: status
    already shows it offline. So a webcam is judged only once its publisher
    has been up long enough for a segment to have closed.
    """
    webcams = [c for c in cameras if is_publisher(c)]
    ids = [c.id for c in webcams]
    if not ids:
        return set()
    limits = {c.id: stall_threshold_seconds(segment_seconds_for(c)) for c in webcams}
    from services.camera_status_service import get_camera_status_service

    svc = get_camera_status_service()
    live = svc.snapshot(ids)
    since = svc.online_since(ids)
    out: set[int] = set()
    for cid in ids:
        up = since.get(cid)
        if up is not None and up.tzinfo is None:
            up = up.replace(tzinfo=UTC)
        if live.get(cid) and up is not None and (now - up).total_seconds() >= limits[cid]:
            out.add(cid)
    return out


def check_recording_health() -> dict:
    """One watchdog pass. Runs in a worker thread (own DB session).

    Returns counts, the cameras stalled right now (``stalled_cameras``, input
    of ``stall_reconnect.run_pass``; webcams left out, there is no source to
    reconnect), plus the per-camera state transitions of this pass, so the
    async caller (main.py) can publish them on the live event bus — a thread
    can't publish, and without the bus copy a stall only surfaces on the next
    manual page load.
    """
    stalled = 0
    recovered = 0
    transitions: list[dict] = []
    stalled_cameras: list[dict] = []
    now = datetime.now(UTC)

    db = SessionLocal()
    try:
        cameras = db.query(Camera).filter(Camera.is_active == True).all()  # noqa: E712

        try:
            root = Path(get_effective_recordings_base_path(db))
        except Exception:
            root = None

        # Newest segment per camera — one grouped, indexed query.
        latest_rows = dict(
            db.query(Recording.camera_id, func.max(Recording.start_time))
            .group_by(Recording.camera_id)
            .all()
        )

        webcams_publishing = _webcam_publishing_ids(cameras, now)

        for cam in cameras:
            cfg = getattr(cam, "config", None)
            if cfg is not None and not getattr(cfg, "recording_enabled", True):
                continue
            created = getattr(cam, "created_at", None)
            if created is not None:
                if created.tzinfo is None:
                    created = created.replace(tzinfo=UTC)
                if (now - created).total_seconds() < GRACE_PERIOD_SECONDS:
                    continue

            # Per camera: a camera cutting 10-minute segments is not stalled
            # four minutes after its last one.
            threshold = now - timedelta(
                seconds=stall_threshold_seconds(segment_seconds_for(cam))
            )
            latest = latest_rows.get(cam.id)
            if latest is not None and latest.tzinfo is None:
                latest = latest.replace(tzinfo=UTC)
            is_stalled = latest is None or latest < threshold
            # Don't alarm on a webhook lag: confirm against the filesystem.
            if is_stalled:
                is_stalled = _still_stalled_on_disk(cam.id, root, threshold, now)
            if is_stalled and _purged_since(cam.id, threshold):
                # A purge removed footage newer than the threshold: the clip
                # this verdict would have rested on. Judge the camera on its
                # next segment instead of opening an alarm for a gap the
                # purge created.
                recording_logger.info(
                    f"Recording watchdog: camera {cam.id} "
                    f"({cam.name or 'unnamed'}) had recent footage removed by "
                    "a disk purge; deferring stall verdict"
                )
                continue

            # Current alarm state = the most recent stall event's state.
            last_event = (
                db.query(CameraEvent)
                .filter(
                    CameraEvent.camera_id == cam.id,
                    CameraEvent.event_type == EVENT_TYPE,
                )
                .order_by(CameraEvent.id.desc())
                .first()
            )
            alarm_active = last_event is not None and last_event.event_state == "active"

            if is_publisher(cam) and cam.id not in webcams_publishing:
                # Nobody is publishing: not a stall. Close an alarm raised
                # while it was publishing, rather than leave it open forever.
                if alarm_active:
                    db.add(
                        CameraEvent(
                            camera_id=cam.id,
                            event_type=EVENT_TYPE,
                            event_state="inactive",
                            description="Webcam stopped publishing",
                            occurred_at=now,
                        )
                    )
                    transitions.append({
                        "camera_id": cam.id,
                        "camera_name": cam.name,
                        "event_state": "inactive",
                        "description": "Webcam stopped publishing",
                    })
                continue

            if is_stalled and not is_publisher(cam):
                stalled_cameras.append({
                    "camera_id": cam.id,
                    "camera_name": cam.name,
                    "ip_address": cam.ip_address,
                    # The pause/resume path writes the global length, so the
                    # running recorder may use either.
                    "segment_seconds": effective_segment_seconds(segment_seconds_for(cam)),
                })

            if is_stalled and not alarm_active:
                last_str = latest.isoformat() if latest else "never"
                description = f"No new recording segment since {last_str}"
                db.add(
                    CameraEvent(
                        camera_id=cam.id,
                        event_type=EVENT_TYPE,
                        event_state="active",
                        description=description,
                        occurred_at=now,
                    )
                )
                stalled += 1
                transitions.append({
                    "camera_id": cam.id,
                    "camera_name": cam.name,
                    "event_state": "active",
                    "description": description,
                })
                recording_logger.warning(
                    f"Recording stalled on camera {cam.id} "
                    f"({cam.name or 'unnamed'}): last segment {last_str}"
                )
            elif not is_stalled and alarm_active:
                db.add(
                    CameraEvent(
                        camera_id=cam.id,
                        event_type=EVENT_TYPE,
                        event_state="inactive",
                        description="Recording resumed",
                        occurred_at=now,
                    )
                )
                recovered += 1
                transitions.append({
                    "camera_id": cam.id,
                    "camera_name": cam.name,
                    "event_state": "inactive",
                    "description": "Recording resumed",
                })
                recording_logger.info(
                    f"Recording recovered on camera {cam.id} ({cam.name or 'unnamed'})"
                )

        db.commit()
    except Exception as e:
        db.rollback()
        # The commit failed -> the CameraEvent rows were rolled back; don't
        # publish transitions that never persisted.
        transitions = []
        recording_logger.error(f"Recording watchdog pass failed: {e}", exc_info=True)
    finally:
        db.close()
    return {
        "stalled": stalled,
        "recovered": recovered,
        "transitions": transitions,
        "stalled_cameras": stalled_cameras,
    }
