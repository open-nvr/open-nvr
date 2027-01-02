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
Cameras router for camera management operations.
Handles CRUD operations for cameras with proper authentication and ownership checks.
"""

import shutil
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from core.auth import get_current_active_user, get_current_admin
from core.client_ip import get_client_ip
from urllib.parse import urlparse

from core.camera_source import SOURCE_PUBLISHER, is_publisher
from core.config import _host_is_internal, settings
from core.database import get_db, release
from core.logging_config import camera_logger
from core.permissions import RequireCamera, RequirePermission, RequirePersonPermission
from models import (
    Camera,
    CameraConfig,
    CameraEvent,
    CameraPermission,
    Recording,
    TimelineEvent,
    User,
)
from schemas import (
    CameraCreate,
    CameraHardDeleteRequest,
    CameraList,
    CameraPermissionAssign,
    CameraPermissionEntry,
    CameraPermissionResponse,
    CameraResponse,
    CameraUpdate,
    DeletedCameraInfo,
    DeletedCameraList,
    TransportSecurityUpdate,
)
from services import owner, rtsp_login_hold
from services.audit_service import audit_request, write_audit_log
from services.camera_identity import path_name_for_camera, read_marker
from services.camera_service import CameraService, camera_location_filter, camera_search_filter
from services.owner import actor_label as _actor_label
from services.camera_status_service import get_camera_status_service
from services.mediamtx_admin_service import MediaMtxAdminService
from services.recording_watchdog import (
    GRACE_PERIOD_SECONDS,
    stall_threshold_seconds,
    stall_thresholds,
)
from services.storage_service import get_effective_recordings_base_path
from services.stream_service import _build_stream_name, build_secure_whep_url_for_user
from utils.mfa_guard import require_mfa_code
from utils.url_redaction import redact_url_credentials

router = APIRouter(prefix="/cameras", tags=["cameras"])


def _derive_recording_state(
    camera: Camera,
    recording_enabled: bool | None,
    latest_recording: datetime | None,
    now: datetime,
    live_online: bool | None = None,
    online_since: datetime | None = None,
    degraded: bool = False,
    stall_after: float | None = None,
) -> str:
    """Observed recording health for one camera.

    ``stall_after``: this camera's stall threshold in seconds, from
    ``recording_watchdog.stall_thresholds`` — it grows with the camera's
    segment length. None means the threshold for the global segment length.

    ``degraded``: the segment-health check (services.segment_health) has an
    active ``recording_degraded`` alarm on this camera — segments keep
    landing, so every rule below says "recording", but they hold no
    playable video. That outranks "recording" and nothing else: a dead
    stream is still "not_recording" / "stalled".

    ``recording_enabled`` only says recording is configured — on an NVR that
    is true for everything provisioned and cannot be turned off, so it can sit
    next to a dead stream claiming to record. This reports what the recorder
    has actually written instead: MediaMTX's recorder is publisher-driven, so
    when a source drops it stops emitting segments while its config stays
    untouched, and the newest indexed segment is the only honest signal.

    That signal LAGS, though. "A segment landed recently" keeps reading as
    "recording" for the whole stall threshold after a source dies, so on its
    own it will happily report Recording beside a Disconnected stream. When
    the connectivity tracker says the source is down we take its word for it,
    because a publisher-driven recorder with no publisher is, definitionally,
    writing nothing. ``live_online=None`` means the tracker has no opinion yet
    (it re-seeds a little after startup), and then segment age is all we have.

    Deliberately built on the recording watchdog's own thresholds so this
    badge and the ``recording_stalled`` alert can never disagree — a camera
    shown as stalled here is exactly one the watchdog will alarm on. Note that
    "not_recording" is deliberately NOT "stalled": the watchdog has not
    alarmed yet, and pre-empting it here would break that agreement.

    ``online_since`` is when the source came up, and exists because the two
    signals settle on different timescales: connectivity is instantaneous,
    while segment age lags by up to a segment duration in one direction and a
    whole stall threshold in the other. Without it the badge contradicts the
    stream beside it every time a camera reconnects.
    """
    # A paused camera is not supposed to be recording, so its stale segments
    # are expected, not a fault. The watchdog skips inactive cameras for the
    # same reason; reporting "Stalled 3h" beside a "paused" stream badge
    # invents an incident out of a deliberate act.
    if not getattr(camera, "is_active", True):
        return "off"
    if not recording_enabled:
        return "off"

    if stall_after is None:
        stall_after = stall_threshold_seconds()

    stream_down = live_online is False

    # A camera added moments ago has not had time to close its first segment,
    # so age alone would libel it — unless we already know nothing is arriving.
    created = getattr(camera, "created_at", None)
    if created is not None:
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        if (now - created).total_seconds() < GRACE_PERIOD_SECONDS:
            return "not_recording" if stream_down else "recording"

    if stream_down:
        if latest_recording is None:
            return "never"
        if (now - latest_recording).total_seconds() > stall_after:
            return "stalled"
        return "not_recording"

    # Stream is up (or unknown). Segment age alone is not enough here: MediaMTX
    # indexes a segment only when it CLOSES, so for one segment duration after
    # a reconnect the newest indexed segment still predates the outage and the
    # camera reads as stalled while it is demonstrably streaming. Take the
    # later of "last segment" and "stream came up" — nothing can have been
    # recorded before there was a source to record.
    reference = latest_recording
    if online_since is not None and (reference is None or online_since > reference):
        reference = online_since

    if reference is None:
        return "never"
    if (now - reference).total_seconds() > stall_after:
        # Past the threshold with the stream up is a genuine recorder failure,
        # which is exactly what the watchdog alarms on. "never" stays "never":
        # nothing was ever written, and saying so is more use than "stalled".
        return "stalled" if latest_recording is not None else "never"
    return "degraded" if degraded else "recording"


def _log_camera_creation_start(
    user_id: int, camera_create: CameraCreate, request: Request
):
    camera_logger.log_action(
        "camera.create_start",
        user_id=user_id,
        message=f"Attempting to create camera: {camera_create.name}",
        extra_data=camera_create.model_dump(exclude={"password"}),
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )


def _log_camera_creation_success(user_id: int, cam: Camera, request: Request):
    camera_logger.log_action(
        "camera.create_success",
        user_id=user_id,
        camera_id=cam.id,
        message=f"Camera created successfully: {cam.name} (ID: {cam.id})",
        extra_data={
            "camera_id": cam.id,
            "name": cam.name,
            "ip": cam.ip_address,
            "owner_id": cam.owner_id,
        },
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )


def _record_audit_log(db: Session, user_id: int, cam: Camera, request: Request):
    try:
        write_audit_log(
            db,
            action="camera.create",
            user_id=user_id,
            entity_type="camera",
            entity_id=cam.id,
            details={"name": cam.name, "ip": cam.ip_address},
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        camera_logger.error(f"Failed to write audit log: {e}", exc_info=True)


def _find_duplicate_cameras(
    db: Session, user_id: int, ip_address: str, rtsp_url: str | None
) -> list[Camera]:
    """Existing non-deleted cameras of this owner matching the new camera's
    IP address or exact RTSP URL. Inactive (paused) cameras count — they can
    be reactivated; binned ones don't."""
    conditions = [Camera.ip_address == ip_address]
    if rtsp_url:
        conditions.append(Camera.rtsp_url == rtsp_url)
    return (
        db.query(Camera)
        .filter(
            Camera.owner_id == user_id,
            Camera.deleted_at.is_(None),
            or_(*conditions),
        )
        .all()
    )


def _record_forced_duplicate_audit(
    db: Session,
    user_id: int,
    cam: Camera,
    duplicates: list[Camera],
    request: Request,
):
    try:
        write_audit_log(
            db,
            action="camera.create_forced_duplicate",
            user_id=user_id,
            entity_type="camera",
            entity_id=cam.id,
            details={
                "name": cam.name,
                "ip": cam.ip_address,
                "duplicate_of": [d.id for d in duplicates],
            },
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        camera_logger.error(f"Failed to write audit log: {e}", exc_info=True)


def _check_duplicate_ips(db: Session, user_id: int, cam: Camera):
    cameras_same_ip = (
        db.query(Camera)
        .filter(
            and_(
                Camera.ip_address == cam.ip_address,
                Camera.owner_id == user_id,
                Camera.is_active == True,
                Camera.deleted_at.is_(None),
                Camera.id != cam.id,
            )
        )
        .count()
    )

    if cameras_same_ip > 0:
        camera_logger.log_action(
            "camera.multiple_ip_notice",
            user_id=user_id,
            camera_id=cam.id,
            message=f"Multiple cameras detected on IP {cam.ip_address} ({cameras_same_ip + 1} total)",
            extra_data={
                "ip_address": cam.ip_address,
                "total_cameras": cameras_same_ip + 1,
                "rtsp_url": cam.rtsp_url,
            },
        )


#: Adding a camera makes the caller its OWNER — and an owner sees that
#: camera everywhere (timeline, alerts, apps). Left open to any active
#: user, "add a camera" was a self-service way to widen one's own scope.
#: ``cameras.manage`` is the seeded permission the operator role holds
#: and the viewer role does not (scripts/init_db.py), and the one the
#: UI already keys its Add Camera button on.
require_cameras_manage = RequirePermission("cameras.manage")
# PTZ needs the permission AND the camera at the manage tier (owner, a
# can_manage grant or superuser), as the IP-keyed /onvif PTZ routes do.
# HA-004 granted ptz.control to every role that had live.view, so nobody who
# could steer a camera before lost that.
require_ptz_control = RequirePermission("ptz.control")
# A camera's live picture (stream URLs, current still) needs live.view AND
# the camera grant (#1155).
require_live_view = RequirePermission("live.view")


def _shown(db: Session, viewer, cameras) -> list[CameraResponse]:
    """``cameras`` as ``viewer`` may see them: the system administrator's id
    never shows as who added a camera (services.owner.PUBLIC_ID)."""
    hidden = owner.hidden_ids(db, viewer)
    out = []
    for cam in cameras:
        resp = CameraResponse.model_validate(cam)
        resp.owner_id = owner.public_id(cam.owner_id, hidden)
        out.append(resp)
    return out


def _camera_at(db: Session, user, camera_id: int, tier: str) -> Camera:
    """The camera, if ``user`` reaches it at ``tier`` (view: owner, can_view
    grant; manage: owner, can_manage grant; superuser always; an API token
    within its allow-list). 404 for no such camera, 403 otherwise. The
    permission for the action is the route's other layer."""
    from services.camera_scope import require_camera

    return require_camera(db, user, camera_id, tier)


def _reject_external_camera_hosts(camera_create) -> None:
    """403 unless every host this create or edit would dial is on the
    operator's own network. Covers ``ip_address`` and the hosts inside
    ``rtsp_url`` and ``substream_url``, which are separate caller-controlled
    inputs reached by different code paths (MediaMTX pulls from both URLs).

    ``camera_create`` is a CameraCreate, or any object with those three
    attributes (an edit passes only the fields it changes).

    A webcam has no host: CameraCreate refuses an address or URL for one
    and stores the placeholder, which is never dialled."""
    if getattr(camera_create, "source_type", None) == SOURCE_PUBLISHER:
        return
    hosts: list[tuple[str, str]] = []
    if getattr(camera_create, "ip_address", None):
        hosts.append(("ip_address", str(camera_create.ip_address)))
    for field in ("rtsp_url", "substream_url"):
        url = getattr(camera_create, field, None)
        if not url:
            continue
        try:
            parsed = urlparse(str(url))
            hostname = parsed.hostname
        except Exception:
            raise HTTPException(status_code=400, detail=f"{field} is not a valid URL")
        if hostname:
            hosts.append((field, hostname))

    for field, host in hosts:
        if not _host_is_internal(host):
            raise HTTPException(
                status_code=403,
                detail=(
                    f"Refusing to reach non-internal address {host!r} "
                    f"({field}); cameras are reached on the local network."
                ),
            )


async def _discover_substream_for_create(camera_create):
    """Store the camera's substream on creation when one can be found AND
    answers (services.substream_discovery): the device's ONVIF profiles
    first, then the vendor-convention URL derived from the main one. This
    is what lets Tier-0 detect on the cheap stream from the first minute
    on every hardware flavour, with evidence still cut from the main
    stream. Best-effort: nothing found or no network means the camera is
    added exactly as before, on its main stream."""
    from services.substream_discovery import discover_substream

    try:
        found = await discover_substream(
            camera_create.rtsp_url, camera_create.ip_address,
            camera_create.username, camera_create.password,
        )
    except Exception:
        camera_logger.debug("substream discovery failed for camera %s",
                            camera_create.name, exc_info=True)
        return camera_create
    if found is None:
        return camera_create
    camera_logger.info(
        "camera %s: substream discovered via %s (%s) — Tier-0 will detect on it",
        camera_create.name, found.source, found.resolution,
    )
    return camera_create.model_copy(update={"substream_url": found.url})


async def _discover_substream_for_update(camera) -> str | None:
    """The update-path twin of the above: the camera row's main URL and
    credentials, guarded on the URL's host being internal. Returns the URL
    to store, or None."""
    from urllib.parse import urlsplit

    from services.substream_discovery import discover_substream

    try:
        host = urlsplit(camera.rtsp_url or "").hostname
    except ValueError:
        return None
    if not _host_is_internal(host):
        return None
    try:
        found = await discover_substream(
            camera.rtsp_url, camera.ip_address, camera.username, camera.password,
        )
    except Exception:
        camera_logger.debug("substream discovery failed for camera %s",
                            getattr(camera, "id", "?"), exc_info=True)
        return None
    if found is None:
        return None
    camera_logger.info(
        "camera %s: substream discovered via %s (%s) — Tier-0 will detect on it",
        getattr(camera, "id", "?"), found.source, found.resolution,
    )
    return found.url


@router.post("/", response_model=CameraResponse)
async def create_camera(
    camera_create: CameraCreate,
    force: bool = Query(
        False,
        description="Add the camera even when its IP or RTSP URL matches an existing one.",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_cameras_manage),
    request: Request = None,
):
    """Create a new camera. Requires the ``cameras.manage`` permission
    (superusers hold it implicitly).

    When no RTSP URL is supplied but credentials are, the server derives it
    from the IP + credentials (ONVIF direct-connect, then vendor RTSP
    templates) and back-fills the camera's identity — so operators normally
    only need IP + username + password.
    """
    return await create_camera_checked(
        camera_create, force=force, db=db, current_user=current_user, request=request
    )


async def create_camera_checked(
    camera_create: CameraCreate,
    *,
    force: bool,
    db: Session,
    current_user: User,
    request: Request | None,
    probe: bool = True,
    duplicate_check: bool = True,
) -> CameraResponse:
    """Everything POST /cameras/ does, callable from the camera import
    (services/camera_import.py) so an imported camera goes through the same
    SSRF guard, RTSP derivation, duplicate check and provisioning as one
    added by hand. ``probe=False`` skips reading the device's identity and
    setting its clock for a camera whose RTSP URL is given — seconds per
    camera that a thousand-camera import would otherwise spend; a camera
    without an RTSP URL is still resolved, as it cannot be added otherwise.
    ``duplicate_check=False`` is for the import, which matches cameras itself:
    the owner-wide IP check here would refuse every channel of an NVR after
    the first, as they all share its address.
    """
    owner_id = current_user.id
    _log_camera_creation_start(owner_id, camera_create, request)

    # A webcam (core/camera_source.py) has no address: nothing below dials
    # anything for it (the schema refused credentials and URLs), and every
    # webcam shares the placeholder IP, so the IP-based duplicate checks
    # would only ever match other webcams.
    webcam = camera_create.source_type == SOURCE_PUBLISHER
    if webcam:
        if (settings.mediamtx_path_mode or "id").lower() == "ip":
            raise HTTPException(
                status_code=422,
                detail=(
                    "Webcam cameras need MediaMTX paths named by camera id "
                    "(MEDIAMTX_PATH_MODE=id); this server names them by IP."
                ),
            )
        duplicate_check = False
        # A USB webcam MediaMTX serves itself names its device by the stable
        # /dev/v4l/by-id entry; it has to be one this machine shows right
        # now, or the path would run a capture of nothing forever.
        from services.local_webcams import available as _webcams_available, find_local_webcam, is_local_device
        _dev = getattr(camera_create, "source_device", None)
        if is_local_device(_dev):
            if not _webcams_available():
                raise HTTPException(
                    status_code=422,
                    detail="USB webcams are not enabled on this server (WEBCAMS=on in .env, Linux only).")
            if find_local_webcam(str(_dev)) is None:
                raise HTTPException(status_code=422, detail="That webcam is not plugged into this server.")
        # One webcam, one camera: a second capture of the same device fails
        # "device busy" for ever. Not bypassed by ``force`` or the import's
        # duplicate_check=False: those are about addresses, this is hardware.
        _owner = CameraService.webcam_device_owner(db, _dev)
        if _owner is not None:
            raise HTTPException(status_code=409, detail=_webcam_taken_detail(_owner))

    # SSRF guard, mirroring routers/onvif.py:83, which has always had it —
    # camera-create did not. It runs FIRST, before any branch, because
    # this handler dials the caller's input from four places and they do
    # not share a condition:
    #   resolve_source()          ip_address, when no rtsp_url was given
    #   fetch_identity()          ip_address, when one WAS given
    #   sync_camera_time()        ip_address
    #   TransportProbeService     the rtsp_url HOST — and this one runs
    #                             even with no credentials at all
    # Guarding inside the credentials branch (as the first cut of this fix
    # did) left that last path wide open: post a camera with no username
    # and an rtsp_url of your choosing and the server still opens a TCP +
    # TLS connection to it.
    #
    # Blind — nothing is reflected — but it is still this server's network
    # being used as someone else's port scanner, or as an out-of-band
    # beacon to a host they control.
    _reject_external_camera_hosts(camera_create)

    # Probes (resolve_source, fetch_identity, sync_camera_time, substream discovery)
    # can block on unreachable cameras past Postgres's 60s idle_in_transaction_session_timeout.
    # Release the auth dependency's open read transaction and pool slot before touching the
    # network; owner_id is cached above because release() expunges ORM instances.
    will_probe = bool(
        (camera_create.username and camera_create.password and (not camera_create.rtsp_url or probe))
        or (probe and camera_create.rtsp_url and not camera_create.substream_url)
    )
    if will_probe:
        release(db)

    # Referenced after creation regardless of the credentials branch below —
    # without these initializers a credential-less create crashed with
    # UnboundLocalError before ever returning.
    onvif_port = None
    control_scheme = None

    # On connect, when credentials are supplied: derive the RTSP URL (if none was
    # given), always back-fill device identity (manufacturer/model/firmware/serial),
    # and sync the camera's clock to correct time.
    if camera_create.username and camera_create.password:
        from services.camera_source_resolver import (
            fetch_identity,
            inject_credentials,
            resolve_source,
            sync_camera_time,
        )

        onvif_port = None
        control_scheme = None
        # Any identity fields the resolver returns; back-filled below without
        # ever overwriting values the caller (e.g. ONVIF discovery) already set.
        identity: dict | None = None

        if not camera_create.rtsp_url:
            # No URL provided — derive it (ONVIF, then vendor RTSP templates).
            try:
                derived = await resolve_source(
                    camera_create.ip_address,
                    camera_create.username,
                    camera_create.password,
                    camera_create.port or 554,
                )
            except Exception:
                derived = None
            if not (derived and derived.get("rtsp_url")):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "Couldn't automatically determine the RTSP stream for this "
                        "camera. Check the IP address and credentials, and that the "
                        "camera is reachable on the network."
                    ),
                )
            onvif_port = derived.get("onvif_port")
            control_scheme = derived.get("control_scheme")
            identity = derived
            updates: dict = {"rtsp_url": derived["rtsp_url"]}
            # Store the camera's OWN substream by default (it came from the
            # device's ONVIF profiles, not a guess) — so Tier-0 taps the
            # low-res stream out of the box instead of silently decoding the
            # full main stream (~5x the CPU) until an operator pastes a URL.
            # An operator-supplied substream_url always wins.
            if not camera_create.substream_url and derived.get("substream_url"):
                updates["substream_url"] = derived["substream_url"]
                camera_logger.info(
                    "camera %s: auto-stored ONVIF substream for Tier-0",
                    camera_create.name,
                )
            camera_create = camera_create.model_copy(update=updates)
        else:
            # URL supplied — embed the credentials into it when they aren't already
            # part of the URL. MediaMTX authenticates using the userinfo in the RTSP
            # URL, so a bare "rtsp://host/path" plus separate user/pass would fail to
            # stream. inject_credentials is a no-op if the URL already has userinfo,
            # and URL-encodes special characters (e.g. "@") in the password.
            url_with_creds = inject_credentials(
                camera_create.rtsp_url,
                camera_create.username,
                camera_create.password,
            )
            if url_with_creds and url_with_creds != camera_create.rtsp_url:
                camera_create = camera_create.model_copy(
                    update={"rtsp_url": url_with_creds}
                )
            # The same for a supplied substream: MediaMTX pulls the stored URL
            # as-is for the sub path, so a bare one failed auth while the main
            # stream played (an import's NVR rows, the ONVIF bulk add).
            sub_with_creds = inject_credentials(
                camera_create.substream_url,
                camera_create.username,
                camera_create.password,
            )
            if sub_with_creds and sub_with_creds != camera_create.substream_url:
                camera_create = camera_create.model_copy(
                    update={"substream_url": sub_with_creds}
                )
            # Still enrich identity + locate the ONVIF port (for time-sync).
            identity = await fetch_identity(
                camera_create.ip_address,
                camera_create.username,
                camera_create.password,
            ) if probe else None
            if identity:
                onvif_port = identity.get("onvif_port")
                control_scheme = identity.get("control_scheme")

        if identity:
            camera_create = camera_create.model_copy(
                update={
                    "manufacturer": camera_create.manufacturer or identity.get("manufacturer"),
                    "model": camera_create.model or identity.get("model"),
                    "firmware_version": camera_create.firmware_version
                    or identity.get("firmware_version"),
                    "serial_number": camera_create.serial_number
                    or identity.get("serial_number"),
                    "hardware_id": camera_create.hardware_id or identity.get("hardware_id"),
                }
            )

        # Correct the camera clock (fixes the timestamp burned into the video).
        # sync_camera_time is self-guarding — it returns False rather than raising.
        if probe:
            await sync_camera_time(
                camera_create.ip_address,
                camera_create.username,
                camera_create.password,
                onvif_port,
                control_scheme,
            )

    # The camera's substream, found and verified rather than typed. Only
    # when the caller gave none (the ONVIF-resolved branch above already
    # stores the device's own), and only when this call may touch the
    # network (``probe``). The main stream's host is the only host dialled,
    # and it passed the internal-host guard above like every other probe.
    if probe and camera_create.rtsp_url and not camera_create.substream_url:
        camera_create = await _discover_substream_for_create(camera_create)

    # Keep the stored RTSP port in step with the URL that will actually be
    # pulled. `port` defaults to 554, so a camera added with an explicit URL on
    # another port (rtsp://host:8554/...) used to keep the default and the
    # cameras list then rendered "host:554" — an address nothing answers on,
    # which is the first thing an operator checks when the stream drops.
    # Derived here, after both branches above have settled `rtsp_url`.
    from services.camera_source_resolver import rtsp_port_from_url

    _stream_port = rtsp_port_from_url(camera_create.rtsp_url)
    if _stream_port is not None and _stream_port != camera_create.port:
        camera_logger.info(
            "camera %s: port %s -> %s, taken from the RTSP URL",
            camera_create.name,
            camera_create.port,
            _stream_port,
        )
        camera_create = camera_create.model_copy(update={"port": _stream_port})

    # Duplicate guard — compared after RTSP derivation/credential injection so
    # the final URL is what's matched. 409 carries the matches so the client
    # can show "already added — add anyway?" and retry with ?force=true.
    duplicates = _find_duplicate_cameras(
        db, owner_id, camera_create.ip_address, camera_create.rtsp_url
    ) if duplicate_check else []
    if duplicates and not force:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "duplicate_camera",
                "message": (
                    "A camera with this IP address or stream URL is already added."
                ),
                "duplicates": [
                    {
                        "id": d.id,
                        "name": d.name,
                        "ip_address": d.ip_address,
                        "rtsp_url": redact_url_credentials(d.rtsp_url)
                        if d.rtsp_url
                        else None,
                        "is_active": d.is_active,
                    }
                    for d in duplicates
                ],
            },
        )

    try:
        cam = await CameraService.create_camera(
            db=db, camera_create=camera_create, owner_id=owner_id
        )

        if duplicates:
            # User explicitly confirmed past the duplicate warning.
            _record_forced_duplicate_audit(db, owner_id, cam, duplicates, request)

        # Persist the ONVIF control endpoint discovered above (Hikvision http:80,
        # Secureye/Tiandy http:8088, TLS-only devices https:…) so the driver
        # layer never re-guesses it. Any port/scheme on any camera works because
        # we remember what actually answered.
        if onvif_port or control_scheme:
            if onvif_port:
                cam.onvif_port = onvif_port
            if control_scheme:
                cam.control_scheme = control_scheme
            db.commit()
            db.refresh(cam)

        _log_camera_creation_success(owner_id, cam, request)
        _record_audit_log(db, owner_id, cam, request)
        if not webcam:
            _check_duplicate_ips(db, owner_id, cam)

        # Helper to construct response with computed fields
        # Ideally this should be in a schema converter or helper
        response_data = {
            "id": cam.id,
            "name": cam.name,
            "description": cam.description,
            "ip_address": cam.ip_address,
            "port": cam.port,
            "username": cam.username,
            "password": cam.password,
            "rtsp_url": cam.rtsp_url,
            "is_active": cam.is_active,
            "location": cam.location,
            "vlan": cam.vlan,
            "status": cam.status,
            "created_at": cam.created_at,
            "updated_at": cam.updated_at,
            "owner_id": cam.owner_id,
            "mediamtx_provisioned": cam.status == "provisioned",
            "recording_enabled": False,
            "source_type": cam.source_type,
            "source_device": cam.source_device,
        }

        return CameraResponse(**response_data)

    except Exception as e:
        camera_logger.error(
            f"Failed to create camera: {camera_create.name}",
            extra={
                "user_id": owner_id,
                "camera_data": camera_create.model_dump(exclude={"password"}),
                "ip_address": request.client.host
                if request and request.client
                else None,
                "user_agent": request.headers.get("user-agent") if request else None,
                "error_type": type(e).__name__,
                "action": "camera.create_failed",
            },
            exc_info=True,
        )
        raise


@router.get("/", response_model=CameraList)
def get_cameras(
    skip: int = 0,
    limit: int = 100,
    active_only: bool = True,
    # Name/IP search for the Cameras page. The UI always sent it; the endpoint
    # never declared it, so FastAPI dropped it and the search box filtered
    # nothing. Missing or empty = the unfiltered list, exactly as before.
    q: str | None = Query(None, max_length=100),
    # The Cameras page's Location filter: one location (trimmed, any case),
    # or no_location for cameras with none. Missing = every location.
    location: str | None = Query(None, max_length=100),
    no_location: bool = False,
    # The Cameras page's group filter: the cameras of one camera group
    # (All cameras: no narrowing). Missing = every group.
    group_id: int | None = None,
    # The Cameras page's All / Active / Inactive switch. Given, it replaces
    # active_only (kept for every older caller).
    status: Literal["all", "active", "inactive"] | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(RequirePersonPermission("cameras.view")),
    request: Request = None,
):
    """Get list of cameras (user's own cameras + permitted cameras; superusers see all).

    ``counts`` is how many cameras are active and inactive under the same
    search, location and permissions, whatever ``status`` picked, so the
    page can label its switch without a second request."""
    camera_logger.log_action(
        "camera.list_request",
        user_id=current_user.id,
        message=f"User requesting camera list (skip={skip}, limit={limit}, active_only={active_only})",
        extra_data={
            "skip": skip,
            "limit": limit,
            "active_only": active_only,
            "is_superuser": current_user.is_superuser,
        },
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )

    from services.camera_scope import visible_camera_ids

    # One query for every caller, narrowed to what they may see: a superuser
    # everything, a user own + can_view grants, an API token its owner's view
    # cut to its allow-list (camera_scope does all three). Users used to page
    # their owned and granted cameras separately and merge the two pages,
    # which skipped rows on later pages and put the page size in `total`
    # (#671). Ordered by id so skip/limit pages are stable.
    scope = visible_camera_ids(db, current_user)
    query = db.query(Camera).filter(Camera.deleted_at.is_(None))
    if scope is not None:
        query = query.filter(Camera.id.in_(scope or {-1}))
    match = camera_search_filter(q)
    if match is not None:
        query = query.filter(match)
    place = camera_location_filter(location, no_location)
    if place is not None:
        query = query.filter(place)
    if group_id is not None:
        from models import CameraGroup, CameraGroupMember
        from services.camera_groups import ALL_KEY

        group = db.get(CameraGroup, group_id)
        if group is None:
            query = query.filter(Camera.id.in_([-1]))
        elif group.key != ALL_KEY:
            members = db.query(CameraGroupMember.camera_id).filter(
                CameraGroupMember.group_id == group_id)
            query = query.filter(Camera.id.in_(members))
    # Counted before the status filter: the switch shows all three numbers.
    # NULL is_active reads as active, as everywhere else.
    by_state = dict(
        query.with_entities(func.coalesce(Camera.is_active, True), func.count(Camera.id))
        .group_by(func.coalesce(Camera.is_active, True))
        .all()
    )
    counts = {
        "active": int(by_state.get(True, 0)),
        "inactive": int(by_state.get(False, 0)),
    }
    counts["all"] = counts["active"] + counts["inactive"]
    if status is None:
        status = "active" if active_only else "all"
    if status == "active":
        query = query.filter(Camera.is_active.isnot(False))
    elif status == "inactive":
        query = query.filter(Camera.is_active.is_(False))
    total = query.count()
    cameras = query.order_by(Camera.id).offset(skip).limit(limit).all()
    camera_logger.log_action(
        "camera.list_success",
        user_id=current_user.id,
        message=f"Retrieved {len(cameras)} cameras (total: {total})",
        extra_data={"camera_count": len(cameras), "total": total},
        ip_address=request.client.host if request and request.client else None,
    )

    # Two page-scoped grouped queries before the loop, never per-camera — this
    # list serves up to `limit` rows.
    camera_ids = [c.id for c in cameras]
    # Live connectivity comes straight off the in-memory tracker — a dict read
    # per row, no query and no MediaMTX round trip. This is what lets the UI
    # drop its per-camera /mediamtx-status fan-out (3 MediaMTX calls each).
    _status_svc = get_camera_status_service()
    live_status = _status_svc.snapshot(camera_ids)
    # When each source came up, so recording health can tell "just reconnected,
    # first segment still open" apart from "streaming fine, recorder dead".
    online_since = _status_svc.online_since(camera_ids)
    latest_recordings: dict[int, datetime] = {}
    recording_configs: dict[int, bool] = {}
    # Each camera's own stall threshold: it grows with its segment length.
    stall_after = stall_thresholds(db, camera_ids)
    if camera_ids:
        # Newest indexed segment per camera, for the observed state below.
        # Same shape the recording watchdog uses, narrowed to this page and
        # served by ix_recordings_camera_start.
        latest_recordings = dict(
            db.query(Recording.camera_id, func.max(Recording.start_time))
            .filter(Recording.camera_id.in_(camera_ids))
            .group_by(Recording.camera_id)
            .all()
        )
        # Batched because `camera.config` is a lazy relationship: reading it
        # inside the loop cost one extra SELECT per row.
        recording_configs = dict(
            db.query(CameraConfig.camera_id, CameraConfig.recording_enabled)
            .filter(CameraConfig.camera_id.in_(camera_ids))
            .all()
        )

    now = datetime.now(UTC)
    # One settings read for the page: who paused what, and until when.
    from services import recording_pause

    pauses = recording_pause.paused(db) if camera_ids else {}
    # One query for the page: whose segments arrive but hold no video.
    try:
        from services.segment_health import degraded_cameras

        degraded_ids = degraded_cameras(db, camera_ids) if camera_ids else set()
    except Exception:  # noqa: BLE001 - a badge must never cost the list
        degraded_ids = set()
    # One evaluation for the page: which cameras have a proposal or a
    # decision about detecting on the main stream (cached a minute).
    try:
        from services import evidence_escalation

        escalations = evidence_escalation.summary(db, list(camera_ids)) if camera_ids else {}
    except Exception:  # noqa: BLE001 - a badge must never cost the list
        escalations = {}
    # PTZ support per camera: what a PTZ command last showed (freshest),
    # else what the device-settings probe recorded, else unknown. One
    # query for the page.
    from services.ptz_service import ptz_support

    try:
        from models import CameraCapability

        probed_areas = dict(
            db.query(CameraCapability.camera_id, CameraCapability.supported_areas)
            .filter(CameraCapability.camera_id.in_(camera_ids))
            .all()
        ) if camera_ids else {}
    except Exception:  # noqa: BLE001 - a badge must never cost the list
        probed_areas = {}

    def _ptz_supported(camera_id: int) -> bool | None:
        seen = ptz_support(camera_id)
        if seen is not None:
            return seen
        areas = probed_areas.get(camera_id)
        if isinstance(areas, dict) and "ptz" in areas:
            return bool(areas["ptz"])
        return None

    # Populate extra fields for response
    hidden = owner.hidden_ids(db, current_user)
    results = []
    for c in cameras:
        # Create response object from ORM model
        c_resp = CameraResponse.model_validate(c)
        c_resp.owner_id = owner.public_id(c.owner_id, hidden)

        # Set computed fields
        c_resp.mediamtx_provisioned = c.status == "provisioned"

        # Get recording status from config if available
        c_resp.recording_enabled = bool(recording_configs.get(c.id, False))

        latest = latest_recordings.get(c.id)
        if latest is not None and latest.tzinfo is None:
            # SQLite hands back naive datetimes; the column is stored UTC.
            latest = latest.replace(tzinfo=UTC)
        c_resp.last_recording_at = latest
        # Paused cameras have no MediaMTX path, so the reconciler never walks
        # them and they never enter the tracker. Reporting False there would
        # render them "Disconnected" instead of "paused"; None keeps them in
        # the unknown bucket the UI already has wording for.
        c_resp.live_online = live_status.get(c.id) if c.is_active else None
        c_resp.stream_hold = rtsp_login_hold.held_reason(c.id) if c.is_active else None

        # Derived after live_online, and from it: a dead stream cannot be
        # recording, however recently the last segment landed.
        c_resp.recording_state = _derive_recording_state(
            c, c_resp.recording_enabled, latest, now, c_resp.live_online,
            online_since.get(c.id), degraded=c.id in degraded_ids,
            stall_after=stall_after.get(c.id),
        )
        c_resp.recording_pause = pauses.get(str(c.id))
        c_resp.escalation = escalations.get(c.id)
        c_resp.ptz_supported = _ptz_supported(c.id)

        results.append(c_resp)

    return CameraList(cameras=results, total=total, counts=counts)


@router.get("/by-ip/{ip_address}", response_model=list[CameraResponse])
def get_cameras_by_ip(
    ip_address: str,
    active_only: bool = True,
    db: Session = Depends(get_db),
    current_user: User = Depends(RequirePersonPermission("cameras.view")),
    request: Request = None,
):
    """Get all cameras for a specific IP address (user's own cameras + permitted cameras; superusers see all)."""
    camera_logger.log_action(
        "camera.list_by_ip_request",
        user_id=current_user.id,
        message=f"User requesting cameras for IP {ip_address} (active_only={active_only})",
        extra_data={
            "ip_address": ip_address,
            "active_only": active_only,
            "is_superuser": current_user.is_superuser,
        },
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )

    if current_user.is_superuser:
        query = db.query(Camera).filter(
            Camera.ip_address == ip_address, Camera.deleted_at.is_(None)
        )
        if active_only:
            query = query.filter(Camera.is_active == True)
        cameras = query.all()
        camera_logger.log_action(
            "camera.list_by_ip_success_admin",
            user_id=current_user.id,
            message=f"Superuser retrieved {len(cameras)} cameras for IP {ip_address}",
            extra_data={"camera_count": len(cameras), "ip_address": ip_address},
            ip_address=request.client.host if request and request.client else None,
        )
    else:
        # The cameras they may see (a grant or a role's every-camera tier).
        from services.camera_scope import visible_camera_ids

        scope = visible_camera_ids(db, current_user)
        permitted_query = db.query(Camera).filter(
            Camera.ip_address == ip_address, Camera.deleted_at.is_(None),
        )
        if scope is not None:
            permitted_query = permitted_query.filter(Camera.id.in_(scope or {-1}))
        if active_only:
            permitted_query = permitted_query.filter(Camera.is_active == True)
        permitted_cameras = permitted_query.all()

        cameras = permitted_cameras

        camera_logger.log_action(
            "camera.list_by_ip_success_user",
            user_id=current_user.id,
            message=f"User retrieved {len(cameras)} cameras for IP {ip_address} ({len(permitted_cameras)} granted)",
            extra_data={
                "camera_count": len(cameras),
                "permitted_count": len(permitted_cameras),
                "ip_address": ip_address,
            },
            ip_address=request.client.host if request and request.client else None,
        )

    return _shown(db, current_user, cameras)


# ── Import and export (the Cameras page's spreadsheet round trip) ──────
# Registered before GET /{camera_id}, which would otherwise take "export" and
# "import" for a camera id. The work is services/camera_io.py (reading,
# checking, writing) and services/camera_import.py (applying).

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _sheet_response(body: bytes, fmt: str, stem: str) -> Response:
    ext, media = ("xlsx", _XLSX) if fmt == "xlsx" else ("csv", "text/csv; charset=utf-8")
    return Response(content=body, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{stem}.{ext}"',
        "Cache-Control": "no-store",
    })


@router.get("/export")
def export_cameras(
    format: Literal["csv", "xlsx"] = "csv",
    include_passwords: bool = False,
    active_only: bool = False,
    q: str | None = Query(None, max_length=100),
    location: str | None = Query(None, max_length=100),
    no_location: bool = False,
    mfa_code: str | None = Header(None, alias="X-MFA-Code"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_cameras_manage),
    request: Request = None,
):
    """The cameras the caller manages as a spreadsheet, filtered as the
    Cameras page is. Passwords, and the logins inside RTSP URLs, are left
    out unless ``include_passwords``, which needs the caller's MFA code
    (X-MFA-Code) and is audited either way."""
    from services import camera_io
    from services.camera_scope import manageable_camera_ids

    if include_passwords:
        require_mfa_code(current_user, mfa_code)
    scope = manageable_camera_ids(db, current_user)
    query = db.query(Camera).filter(Camera.deleted_at.is_(None))
    if active_only:
        query = query.filter(Camera.is_active == True)  # noqa: E712
    if scope is not None:
        query = query.filter(Camera.id.in_(scope or {-1}))
    for cond in (camera_search_filter(q), camera_location_filter(location, no_location)):
        if cond is not None:
            query = query.filter(cond)
    cameras = query.order_by(
        func.lower(func.coalesce(Camera.location, "")), func.lower(Camera.name), Camera.id
    ).all()
    rows = camera_io.export_rows(cameras, include_passwords)
    body = camera_io.to_xlsx(rows) if format == "xlsx" else camera_io.to_csv(rows)
    write_audit_log(
        db, action="camera.export", user_id=current_user.id, entity_type="camera",
        details={"count": len(rows), "format": format, "include_passwords": include_passwords},
        ip=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )
    return _sheet_response(body, format, f"cameras-{datetime.now(UTC):%Y%m%d}")


@router.get("/import/template")
def camera_import_template(
    format: Literal["csv", "xlsx"] = "xlsx",
    current_user: User = Depends(require_cameras_manage),
):
    """An import file to fill. Both formats start with one marked example
    row that is skipped on import. As Excel: a formatted Cameras sheet, an
    Examples sheet and a sheet explaining every column. As CSV: the header
    and the example row."""
    from services import camera_io

    if format == "xlsx":
        body = camera_io.to_xlsx(camera_io.TEMPLATE_EXAMPLES, with_help=True)
    else:
        body = camera_io.to_csv([camera_io.TEMPLATE_SAMPLE])
    return _sheet_response(body, format, "camera-import-template")


async def _read_upload(file: UploadFile) -> bytes:
    from services.camera_io import MAX_FILE_BYTES

    data = await file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="The file is larger than 5 MB.")
    return data


def _plan_upload(db: Session, current_user: User, data: bytes, filename: str):
    from services import camera_io
    from services.camera_scope import manageable_camera_ids

    try:
        planned = camera_io.plan_rows(camera_io.read_table(data, filename))
    except camera_io.ImportFileError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Matched against every camera on the system, not only the caller's: an
    # NVR channel someone else added is "already here", not a second copy.
    existing = db.query(Camera).filter(Camera.deleted_at.is_(None)).all()
    camera_io.match_existing(planned, existing, manageable_camera_ids(db, current_user))
    return planned


@router.post("/import/preview")
async def preview_camera_import(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_cameras_manage),
):
    """What importing ``file`` would do, row by row; nothing is saved."""
    from services import camera_io

    planned = _plan_upload(db, current_user, await _read_upload(file), file.filename or "")
    return {
        "filename": file.filename,
        "summary": camera_io.summary(planned),
        "rows": [camera_io.preview_row(p) for p in planned],
    }


@router.post("/import")
async def run_camera_import(
    file: UploadFile = File(...),
    mode: Literal["add", "add_update"] = Form("add"),
    probe: bool = Form(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_cameras_manage),
):
    """Import ``file``: add its new cameras and, with mode=add_update, change
    the ones it matches. The file is checked again here, so it is applied
    as it is now, not as it was at preview. Runs in the background; poll
    GET /cameras/import/jobs/{id}. ``probe`` also reads each camera's
    identity and sets its clock (slower)."""
    from services import camera_import

    if camera_import.running_job(current_user.id):
        raise HTTPException(status_code=409, detail="An import of yours is still running.")
    planned = _plan_upload(db, current_user, await _read_upload(file), file.filename or "")
    job = camera_import.start_import(
        current_user.id, file.filename or "", planned, mode=mode, probe=probe
    )
    return job.as_dict()


class BulkCameraRow(BaseModel):
    """One camera of a bulk add: an NVR channel the Add Camera dialog
    connected to over ONVIF. URLs come WITHOUT a login; the create path
    embeds the username and password (a no-op when a URL already has one)."""

    name: str = Field(..., min_length=1, max_length=100)
    ip_address: str = Field(..., max_length=45)
    port: int = Field(554, ge=1, le=65535)
    username: str | None = Field(None, max_length=50)
    password: str | None = Field(None, max_length=255)
    rtsp_url: str = Field(..., max_length=500)
    substream_url: str | None = Field(None, max_length=500)
    manufacturer: str | None = Field(None, max_length=100)
    model: str | None = Field(None, max_length=100)
    firmware_version: str | None = Field(None, max_length=100)
    serial_number: str | None = Field(None, max_length=100)
    hardware_id: str | None = Field(None, max_length=100)
    # Object detection on this channel (issue #1437); on unless asked.
    detection_enabled: bool = True


class BulkCameraCreate(BaseModel):
    #: Where the rows came from, for the job and its audit entry
    #: (e.g. "onvif:192.168.1.50").
    source: str = Field(..., min_length=1, max_length=100)
    #: The ONVIF control endpoint the rows were read from, stored on each
    #: camera so the settings drivers never re-guess it.
    onvif_port: int | None = Field(None, ge=1, le=65535)
    control_scheme: Literal["http", "https"] | None = None
    cameras: list[BulkCameraRow] = Field(..., min_length=1)


@router.post("/bulk")
async def bulk_create_cameras(
    body: BulkCameraCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_cameras_manage),
):
    """Add several cameras at once: the channels of an NVR the Add Camera
    dialog connected to over ONVIF. Runs as an import job (poll GET
    /cameras/import/jobs/{id}), so each camera goes through the same
    checks and provisioning as one added by hand, a few at a time, and a
    channel already on the system (same stream, anyone's) is skipped, never
    added twice. No device probe: the identity came from the connect that
    produced these rows."""
    from services import camera_import, camera_io
    from services.camera_scope import manageable_camera_ids

    if len(body.cameras) > camera_io.MAX_CHANNELS:
        raise HTTPException(
            status_code=422, detail=f"At most {camera_io.MAX_CHANNELS} cameras at once."
        )
    if camera_import.running_job(current_user.id):
        raise HTTPException(status_code=409, detail="An import of yours is still running.")

    planned = []
    for i, row in enumerate(body.cameras, start=1):
        fields = row.model_dump(exclude_none=True)
        if body.onvif_port:
            fields["onvif_port"] = body.onvif_port
        if body.control_scheme:
            fields["control_scheme"] = body.control_scheme
        planned.append(camera_io.PlannedCamera(row=i, channel=i, fields=fields))
    existing = db.query(Camera).filter(Camera.deleted_at.is_(None)).all()
    camera_io.match_existing(planned, existing, manageable_camera_ids(db, current_user))
    job = camera_import.start_import(
        current_user.id, body.source, planned, mode="add", probe=False
    )
    return job.as_dict()


@router.get("/import/jobs/{job_id}")
def camera_import_job(job_id: str, current_user: User = Depends(require_cameras_manage)):
    """An import's progress and, row by row, what it did."""
    from services import camera_import

    job = camera_import.get_job(job_id, current_user.id)
    if job is None:
        raise HTTPException(status_code=404, detail="No such import (results are kept two hours).")
    return job.as_dict()


# NOTE: must be registered before GET /{camera_id} — otherwise "locations"
# would be parsed as the int camera_id and 422.
@router.get("/locations")
def get_camera_locations(
    active_only: bool = True,
    db: Session = Depends(get_db),
    current_user: User = Depends(RequirePersonPermission("cameras.view")),
):
    """Every Location among the cameras the caller can see, with how many
    cameras each has, for the Cameras page's Location filter. Spellings that
    differ only in case are one location (the filter treats them alike),
    named by its most common spelling. Cameras with no location are counted
    in ``none``, not listed."""
    from services.camera_scope import visible_camera_ids

    scope = visible_camera_ids(db, current_user)
    place = func.trim(Camera.location)
    query = db.query(place, func.count(Camera.id)).filter(Camera.deleted_at.is_(None))
    if active_only:
        query = query.filter(Camera.is_active == True)  # noqa: E712
    if scope is not None:
        query = query.filter(Camera.id.in_(scope or {-1}))
    merged: dict[str, dict] = {}
    none = 0
    for name, count in query.group_by(place).all():
        if not name:
            none += count
            continue
        row = merged.setdefault(name.lower(), {"location": name, "count": 0, "_top": 0})
        row["count"] += count
        # Most cameras wins; a tie goes to the one sorting first, which puts
        # "North Zone" before "north zone" whatever order the rows come in.
        if count > row["_top"] or (count == row["_top"] and name < row["location"]):
            row["location"], row["_top"] = name, count
    locations = [{"location": r["location"], "count": r["count"]} for r in merged.values()]
    locations.sort(key=lambda row: row["location"].lower())
    return {"locations": locations, "none": none}


# NOTE: must be registered before GET /{camera_id} — otherwise "deleted"
# would be parsed as the int camera_id and 422.
@router.get("/deleted", response_model=DeletedCameraList)
def get_deleted_cameras(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """List binned (soft-deleted) cameras — the Deleted Cameras page.

    Superusers see every binned camera, other users those they may see
    (their history outlives the camera). These
    cameras can never be edited or reactivated; their recordings remain
    playable (via the returned ``path``) until retention removes them, and a
    superuser can purge them permanently via the hard-delete endpoint.
    """
    query = db.query(Camera).filter(Camera.deleted_at.isnot(None))
    if not current_user.is_superuser:
        from services.camera_scope import visible_camera_ids

        scope = visible_camera_ids(db, current_user)
        if scope is not None:
            query = query.filter(Camera.id.in_(scope or {-1}))
    cameras = query.order_by(Camera.deleted_at.desc()).all()
    hidden = owner.hidden_ids(db, current_user)

    items = [
        DeletedCameraInfo(
            id=c.id,
            name=c.name,
            ip_address=c.ip_address,
            location=c.location,
            owner_id=owner.public_id(c.owner_id, hidden),
            deleted_at=c.deleted_at,
            path=path_name_for_camera(c),
        )
        for c in cameras
    ]
    return DeletedCameraList(cameras=items, total=len(items))


@router.get("/{camera_id}/used-by")
def camera_used_by(
    camera_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(RequirePersonPermission("cameras.view")),
):
    """The apps that picked this camera — read-only, for the camera page.

    Picks are made in each app's configuration; this only answers "what
    is this camera being used for" from the camera's side."""
    from models import InstalledApp
    from services.camera_scope import in_scope, visible_camera_ids
    from services.skill_assignments import apps_using_camera

    if not in_scope(visible_camera_ids(db, current_user), camera_id):
        raise HTTPException(status_code=404, detail="Camera not found")
    app_ids = apps_using_camera(db, camera_id)
    names = {
        row.id: row.name
        for row in db.query(InstalledApp).filter(InstalledApp.id.in_(app_ids)).all()
    } if app_ids else {}
    return {"apps": [{"app_id": a, "name": names.get(a) or a} for a in app_ids]}


@router.get("/{camera_id}", response_model=CameraResponse)
def get_camera(
    camera_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(RequirePersonPermission("cameras.view")),
    request: Request = None,
):
    """Get camera by ID (owner, superuser, or permitted users)."""
    camera_logger.log_action(
        "camera.get_request",
        user_id=current_user.id,
        camera_id=camera_id,
        message=f"User requesting camera details: ID {camera_id}",
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )

    try:
        camera = _camera_at(db, current_user, camera_id, "view")
    except HTTPException as e:
        camera_logger.log_action(
            "camera.get_forbidden" if e.status_code == 403 else "camera.get_not_found",
            user_id=current_user.id,
            camera_id=camera_id,
            message=f"Camera {camera_id}: {e.detail}",
            ip_address=request.client.host if request and request.client else None,
        )
        raise
    camera_logger.log_action(
        "camera.get_success",
        user_id=current_user.id,
        camera_id=camera_id,
        message=f"Camera details retrieved: {camera.name}",
        extra_data={"camera_name": camera.name, "camera_ip": camera.ip_address},
        ip_address=request.client.host if request and request.client else None,
    )
    return _shown(db, current_user, [camera])[0]


#: Fields that describe where an IP camera is. A webcam has none of them.
_WEBCAM_ABSENT_FIELDS = (
    "ip_address", "port", "username", "password", "rtsp_url", "substream_url",
)


def _webcam_taken_detail(owner: Camera) -> str:
    """The 409 for a webcam that already feeds another camera."""
    return (
        f"That webcam already feeds the camera “{owner.name}”. "
        "A webcam can feed only one camera: use that one, or pick another webcam."
    )


def _strip_webcam_stream_fields(camera: Camera, update_fields: dict) -> None:
    """Drop the address/stream fields an edit form re-sends for a webcam.

    Empty or unchanged values are dropped silently, which matters: the form
    sends ``rtsp_url: ""``, and "" against the stored NULL would read as
    "source removed" below and tear the webcam's path down. A real value is
    refused, since a webcam cannot become an IP camera by edit.
    """
    from core.camera_source import PUBLISHER_IP_SENTINEL

    refused = []
    for field in _WEBCAM_ABSENT_FIELDS:
        if field not in update_fields:
            continue
        value = update_fields.pop(field)
        if value in (None, "", PUBLISHER_IP_SENTINEL) or value == getattr(camera, field, None):
            continue
        refused.append(field)
    if refused:
        raise HTTPException(
            status_code=422,
            detail=(
                "A webcam camera has no address, stream URL or credentials "
                f"to change (got: {', '.join(refused)})"
            ),
        )


@router.put("/{camera_id}", response_model=CameraResponse)
async def update_camera(
    camera_id: int,
    camera_update: CameraUpdate,
    camera: Camera = Depends(RequireCamera("manage")),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_cameras_manage),
    request: Request = None,
):
    """Update camera information (owner or superuser).

    Toggling ``is_active`` is the reversible pause: deactivating immediately
    tears down the camera's MediaMTX path (stops live view and recording),
    reactivating re-provisions it. The flag is the source of truth — a
    MediaMTX hiccup never blocks the state change.
    """
    camera_logger.log_action(
        "camera.update_start",
        user_id=current_user.id,
        camera_id=camera_id,
        message=f"Attempting to update camera {camera_id}",
        extra_data={
            "updated_fields": list(camera_update.model_dump(exclude_unset=True).keys()),
            "update_data": camera_update.model_dump(exclude_unset=True),
        },
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )

    try:
        from models import CameraConfig
        from services.camera_source_resolver import replace_credentials
        from services.mediamtx_startup_service import MediaMtxStartupService
        from services.transport_probe_service import TransportPolicyViolation

        # Snapshot BEFORE the setattr loop. Two of these are load-bearing:
        #  * before_ip keys the OLD MediaMTX path. Under MEDIAMTX_PATH_MODE=ip
        #    the path name is derived from the address, so an edit that changes
        #    the IP renames the path — tearing down with the post-edit IP would
        #    delete a path that does not exist and orphan the live one.
        #  * before_password reads through the decrypting property. Never
        #    compare encrypted_password: Fernet is non-deterministic, so the
        #    ciphertext differs on every write and would report a change always.
        was_active = bool(camera.is_active)
        before_ip = camera.ip_address
        before_rtsp_url = camera.rtsp_url
        before_substream_url = camera.substream_url
        before_username = camera.username
        before_password = camera.password
        before_source_device = camera.source_device
        old_path_name = _build_stream_name(
            settings.mediamtx_stream_prefix, camera.id, before_ip
        )

        update_fields = camera_update.model_dump(exclude_unset=True)
        # Audit-only, never a camera column: take it out before setattr.
        reason = update_fields.pop("reason", None)
        if is_publisher(camera):
            _strip_webcam_stream_fields(camera, update_fields)
            if "source_device" in update_fields:
                update_fields["source_device"] = update_fields["source_device"] or None
                # Switching to a webcam another camera already uses: refused,
                # as on create (one webcam, one camera).
                _owner = CameraService.webcam_device_owner(
                    db, update_fields["source_device"], exclude_camera_id=camera.id
                )
                if _owner is not None:
                    raise HTTPException(status_code=409, detail=_webcam_taken_detail(_owner))
                # A USB webcam MediaMTX serves itself: the same checks as on
                # create, or the path would run a capture of nothing forever.
                _dev = update_fields["source_device"]
                if _dev != before_source_device:
                    from services.local_webcams import available as _webcams_available, find_local_webcam, is_local_device
                    if is_local_device(_dev):
                        if not _webcams_available():
                            raise HTTPException(
                                status_code=422,
                                detail="USB webcams are not enabled on this server (WEBCAMS=on in .env, Linux only).")
                        if find_local_webcam(str(_dev)) is None:
                            raise HTTPException(status_code=422, detail="That webcam is not plugged into this server.")
        elif update_fields.get("source_device"):
            raise HTTPException(
                status_code=422,
                detail="source_device is only for a webcam camera",
            )
        else:
            update_fields.pop("source_device", None)
        from services import api_tokens

        if api_tokens.is_token_principal(current_user):
            allowed = set(api_tokens.TOKEN_CAMERA_FIELDS)
            if "is_active" in update_fields:
                # Turning a camera off also stops its recording, so a token
                # may only do it where recording may be paused at all.
                from services.site_settings import recording_pause_enabled

                if not recording_pause_enabled(db):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Turning a camera off stops recording, which this "
                               "site does not allow API tokens to do",
                    )
                allowed.add("is_active")
            refused = sorted(set(update_fields) - allowed)
            if refused:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"An API token cannot change these camera fields: {refused}",
                )
        if "audio_enabled" in update_fields:
            from services.camera_audio import is_audio_admin

            if update_fields["audio_enabled"] is None:
                update_fields.pop("audio_enabled")
            elif not is_audio_admin(current_user):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only an administrator can turn camera audio on or off",
                )
        was_detecting = camera.detection_enabled is not False
        # Skills follow apps. The camera page used to write skill rows of
        # its own; now a camera carries exactly the skills the enabled
        # apps using it bring, so there is nothing to set here — refuse
        # before any other field of this edit is applied.
        if update_fields.pop("assignments", None) is not None:
            raise HTTPException(
                status_code=422,
                detail="Skills are brought by apps: to run a skill on this "
                       "camera, select the camera in that app's configuration "
                       "(App Catalog → Configure → Cameras).",
            )
        source_change = None
        if "analytics_source" in update_fields:
            # The source decides detection_enabled for camera-only mode; set
            # it through the service so the two never contradict each other.
            from services.native_analytics import apply_source
            source_change = apply_source(camera, update_fields.pop("analytics_source"))
            update_fields.pop("detection_enabled", None)
        # The same rule as on create: an edit must not point the camera at a
        # host outside the operator's network (MediaMTX and the server's own
        # probes then dial it). Only the address fields this edit changes are
        # checked, so a camera that already sits on such an address can still
        # be renamed or paused.
        if not is_publisher(camera):
            _moved = {
                f: update_fields[f]
                for f in ("ip_address", "rtsp_url", "substream_url")
                if update_fields.get(f) and update_fields[f] != getattr(camera, f)
            }
            if _moved:
                _reject_external_camera_hosts(SimpleNamespace(**_moved))
        for field, value in update_fields.items():
            setattr(camera, field, value)

        # MediaMTX authenticates to the camera with the credentials embedded in
        # the source URL; Camera.username/password never reach it. The edit form
        # re-submits the URL it was prefilled with, so a password rotation would
        # otherwise be stored on the row and never take effect on the stream.
        # Rewriting here is offline and idempotent (a no-op when the client
        # already sent a URL carrying the new credentials).
        if camera.username != before_username or camera.password != before_password:
            camera.rtsp_url = replace_credentials(
                camera.rtsp_url, camera.username, camera.password
            )
            camera.substream_url = replace_credentials(
                camera.substream_url, camera.username, camera.password
            )

        # A main URL or credentials that changed, and no substream stored:
        # find one, as creation does. Only when the caller did not set
        # substream_url themselves (an explicit null is their decision), and
        # only for a host inside the trust zone — the update route never
        # dialled the camera before, and must not start dialling anything.
        creds_changed = (camera.username != before_username
                         or camera.password != before_password)
        if (camera.rtsp_url and not camera.substream_url
                and "substream_url" not in update_fields
                and (camera.rtsp_url != before_rtsp_url or creds_changed)):
            found_sub = await _discover_substream_for_update(camera)
            if found_sub:
                camera.substream_url = found_sub

        # Re-point `port` whenever the stream URL moves, for the same reason the
        # create path derives it: MediaMTX pulls `rtsp_url`, so that URL's port
        # is the only one worth showing. A `port` sent in the same request loses
        # to the URL rather than leaving the two contradicting each other.
        # Runs after the credential rewrite above so it reads the final URL;
        # userinfo cannot move the port, but deriving from anything other than
        # what MediaMTX will be handed is how these two drifted apart before.
        if "rtsp_url" in update_fields:
            from services.camera_source_resolver import rtsp_port_from_url

            stream_port = rtsp_port_from_url(camera.rtsp_url)
            if stream_port is not None and stream_port != camera.port:
                camera_logger.info(
                    "camera %s: port %s -> %s, taken from the updated RTSP URL",
                    camera.id,
                    camera.port,
                    stream_port,
                )
                camera.port = stream_port

        now_active = bool(camera.is_active)
        new_path_name = _build_stream_name(
            settings.mediamtx_stream_prefix, camera.id, camera.ip_address
        )
        # Key the address case off the DERIVED PATH NAME, not the raw IP: in the
        # default path mode ("id") the IP never reaches MediaMTX as data, so an
        # address edit is a genuine no-op and must not cost a round trip. One
        # expression covers both modes honestly.
        path_renamed = new_path_name != old_path_name
        # Presence in model_dump(exclude_unset=True) is NOT a change signal —
        # the edit form always re-sends ip_address, port, username, rtsp_url,
        # substream_url and is_active, so a pure rename would re-provision on
        # every save. Diff the values. `port` is deliberately absent: it is
        # create-time metadata for resolve_source, and the port MediaMTX
        # actually dials lives inside rtsp_url.
        stream_changed = (
            camera.rtsp_url != before_rtsp_url
            or camera.substream_url != before_substream_url
        )
        # A webcam camera switched to another source (browser tab, a USB
        # webcam MediaMTX serves, one the host agent streams): its path has
        # to change with it — the capture command (runOnInit) and the -sub
        # path come from provisioning_for. Without this the edit was stored
        # and MediaMTX kept the old path until core restarted. The row's sub
        # marker follows, as on create, so detection reads the small path.
        device_changed = is_publisher(camera) and camera.source_device != before_source_device
        if device_changed:
            from services.local_webcams import provisioning_for, substream_marker
            from services.stream_service import substream_name
            if provisioning_for(camera).get("substream"):
                camera.substream_url = substream_marker(substream_name(new_path_name))
            else:
                camera.substream_url = None

        stream_action = None
        stream_warning = None

        if now_active and stream_changed and not camera.rtsp_url:
            # The source was REMOVED. Same transactional contract, mirrored:
            # the operator asked for this camera to stop streaming, so if the
            # path cannot be torn down we must not report that it was. Leaving
            # it up would keep MediaMTX pulling and recording from a camera the
            # database says has no source at all.
            db.flush()
            stream_action = "unprovision"
            try:
                res = await MediaMtxAdminService.unprovision_path(camera.id, before_ip)
            except Exception as e:
                db.rollback()
                camera_logger.error(
                    f"Camera {camera_id} update rolled back; stream teardown failed: {e}",
                    extra={
                        "camera_id": camera_id,
                        "action": "camera.update_unprovision_exception",
                    },
                    exc_info=True,
                )
                raise HTTPException(
                    status_code=502,
                    detail=(
                        "Camera not updated: the stream could not be stopped "
                        f"after clearing its source ({e})."
                    ),
                ) from e
            if res.get("status") not in ("ok", "success", "no_admin_api"):
                db.rollback()
                raise HTTPException(
                    status_code=502,
                    detail=(
                        "Camera not updated: the stream could not be stopped "
                        f"after clearing its source ({res.get('status')})."
                    ),
                )
            cfg = (
                db.query(CameraConfig)
                .filter(CameraConfig.camera_id == camera.id)
                .first()
            )
            if cfg:
                cfg.source_url = None
            camera.status = "unknown"
            db.commit()
            db.refresh(camera)

        elif now_active and (((stream_changed or path_renamed) and camera.rtsp_url) or device_changed):
            # The source this camera streams from changed. Unlike the is_active
            # branches below, this is TRANSACTIONAL: push it to MediaMTX first
            # and only commit if it lands, so the database and the media server
            # can never disagree about where a camera's video comes from.
            #
            # This is why the branch cannot reuse provision_camera_by_id, which
            # opens a SessionLocal() of its own and so cannot see uncommitted
            # rows. Flush instead — same session, same connection, new values
            # visible to build_provision_config, still rollback-able.
            db.flush()
            stream_action = "repathed" if path_renamed else "reprovision"
            cfg = (
                db.query(CameraConfig)
                .filter(CameraConfig.camera_id == camera.id)
                .first()
            )
            provision_config = MediaMtxStartupService.build_provision_config(
                camera, cfg, db
            )
            try:
                res = await MediaMtxAdminService.upsert_path(
                    camera.id,
                    camera.ip_address,
                    provision_config,
                    # A webcam has no source URL for a transport policy to
                    # judge (its path source is "publisher").
                    transport_security=(cfg.transport_security
                                        if cfg and not is_publisher(camera) else None),
                )
            except TransportPolicyViolation as exc:
                # Deterministic refusal (rtsps_required camera, plaintext URL).
                # Raised before any HTTP, so MediaMTX is untouched. 409: the
                # request is well-formed but conflicts with the stored policy.
                db.rollback()
                camera_logger.log_action(
                    "camera.transport_policy_refused",
                    message=(
                        f"Refused to update camera {camera_id}: "
                        f"policy={exc.policy} url_scheme={exc.scheme}"
                    ),
                    user_id=current_user.id,
                    camera_id=camera_id,
                    extra_data={"policy": exc.policy, "url_scheme": exc.scheme},
                )
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except Exception as e:
                db.rollback()
                camera_logger.error(
                    f"Camera {camera_id} update rolled back; MediaMTX unreachable: {e}",
                    extra={
                        "camera_id": camera_id,
                        "action": "camera.update_reprovision_exception",
                    },
                    exc_info=True,
                )
                raise HTTPException(
                    status_code=502,
                    detail=(
                        "Camera not updated: the media server could not be "
                        f"reached to re-point the stream ({e})."
                    ),
                ) from e

            # "no_admin_api" means this deployment has no MediaMTX admin API at
            # all — there is nothing to provision and editing must still work.
            if res.get("status") not in ("ok", "no_admin_api"):
                db.rollback()
                detail = (
                    res.get("details", {}).get("error")
                    or res.get("message")
                    or res.get("status")
                )
                camera_logger.log_action(
                    "camera.update_reprovision_failed",
                    user_id=current_user.id,
                    camera_id=camera_id,
                    message=(
                        f"Camera {camera_id} update rejected; MediaMTX refused "
                        f"the new stream config: {detail}"
                    ),
                    extra_data={"provision_result": res},
                )
                raise HTTPException(
                    status_code=502,
                    detail=(
                        "Camera not updated: the stream could not be "
                        f"re-pointed ({detail})."
                    ),
                )

            if path_renamed:
                # Create-new-then-delete-old, never the reverse: delete + re-add
                # is not atomic and a lost race leaves the camera with no path
                # at all (issue #218). Best-effort — the new path is already
                # serving, so a failed cleanup is a leak, not an outage.
                #
                # Known limitation, ip mode only: the on-disk recordings dir is
                # named from this same builder (camera_identity.path_name_for_camera),
                # so the previous tree is orphaned here too. Recoverable via
                # Settings -> Recording. Does not arise in the default id mode.
                try:
                    await MediaMtxAdminService.unprovision_path(camera.id, before_ip)
                except Exception as e:  # pragma: no cover - best effort
                    stream_warning = (
                        f"stream moved to {new_path_name}, but the old path "
                        f"{old_path_name} could not be removed: {e}"
                    )
                    camera_logger.error(
                        f"Camera {camera_id} re-pathed but old path teardown failed: {e}",
                        extra={
                            "camera_id": camera_id,
                            "action": "camera.repath_old_teardown_failed",
                        },
                        exc_info=True,
                    )

            # Keep CameraConfig.source_url honest, in the same transaction.
            # It is what main.py's startup re-provisioner, _reconcile_stream
            # (encoder changes) and camera_config_service.provision all read —
            # leaving it stale is what made an edited URL revert on restart.
            if cfg:
                cfg.source_url = camera.rtsp_url
                cfg.last_provisioned_at = func.now()
            camera.status = "provisioned"

            camera_logger.log_action(
                "camera.update_reprovision",
                user_id=current_user.id,
                camera_id=camera_id,
                message=(
                    f"Camera {camera_id} stream re-provisioned "
                    f"({res.get('action') or res.get('status')})"
                ),
                extra_data={"provision_result": res, "path_renamed": path_renamed},
            )
            db.commit()
            db.refresh(camera)

        elif was_active and not now_active:
            # Pause: stop the stream (and with it, recording) right now, not
            # at the next restart. Best-effort — see docstring.
            db.commit()
            db.refresh(camera)
            stream_action = "deactivate"
            try:
                # before_ip, not camera.ip_address: "change the address and
                # pause in one save" must tear down the path that actually
                # exists.
                res = await MediaMtxAdminService.unprovision_path(
                    camera.id, before_ip
                )
                camera_logger.log_action(
                    "camera.deactivate_unprovision",
                    user_id=current_user.id,
                    camera_id=camera.id,
                    message=f"Camera {camera.id} deactivated; MediaMTX path removed",
                    extra_data={"unprovision_result": res},
                )
            except Exception as e:
                stream_warning = f"camera paused, but the stream teardown failed: {e}"
                camera_logger.error(
                    f"Camera {camera.id} deactivated but MediaMTX teardown failed: {e}",
                    extra={"camera_id": camera.id, "action": "camera.deactivate_unprovision_failed"},
                    exc_info=True,
                )
        elif not was_active and now_active:
            # Resume with an unchanged source: re-provision. Best-effort, and
            # provision_camera_by_id re-reads the camera in its own session —
            # so the commit must land first. (A resume that ALSO changed the
            # source took the transactional branch above and never reaches
            # here, so a camera is provisioned exactly once per edit.)
            db.commit()
            db.refresh(camera)
            stream_action = "activate"

            try:
                res = await MediaMtxStartupService.provision_camera_by_id(camera.id)
                if res.get("status") != "success":
                    stream_warning = (
                        "camera resumed, but the stream did not come back: "
                        f"{res.get('error') or res.get('status')}"
                    )
                camera_logger.log_action(
                    "camera.activate_provision",
                    user_id=current_user.id,
                    camera_id=camera.id,
                    message=f"Camera {camera.id} reactivated; MediaMTX provisioning: {res.get('status')}",
                    extra_data={"provision_result": res},
                )
            except Exception as e:
                stream_warning = f"camera resumed, but the stream did not come back: {e}"
                camera_logger.error(
                    f"Camera {camera.id} reactivated but MediaMTX provisioning failed: {e}",
                    extra={"camera_id": camera.id, "action": "camera.activate_provision_failed"},
                    exc_info=True,
                )
            # provision_camera_by_id wrote camera.status in a session of its
            # own; refresh so the response carries the real value.
            db.refresh(camera)
        else:
            # Nothing stream-relevant changed, or the camera is paused. A paused
            # camera has no MediaMTX path — do not resurrect it on a URL edit;
            # it picks the new source up on resume. Still sync source_url so the
            # change is not lost when it does resume, or at the next restart.
            stream_action = "none"
            if stream_changed:
                cfg = (
                    db.query(CameraConfig)
                    .filter(CameraConfig.camera_id == camera.id)
                    .first()
                )
                if cfg:
                    cfg.source_url = camera.rtsp_url
            db.commit()
            db.refresh(camera)

        camera_logger.log_action(
            "camera.update_success",
            user_id=current_user.id,
            camera_id=camera_id,
            message=f"Camera updated successfully: {camera.name}",
            extra_data={
                "camera_name": camera.name,
                "updated_fields": list(
                    camera_update.model_dump(exclude_unset=True).keys()
                ),
            },
            ip_address=request.client.host if request and request.client else None,
        )

        if source_change:
            # Listen to the camera when its events are wanted, stop when not —
            # after the commit, so a failure here cannot undo the edit.
            from services.native_analytics import sync_subscription
            try:
                await sync_subscription(camera.id, camera.analytics_source)
            except Exception as exc:
                camera_logger.warning("camera %s: event subscription sync failed: %s", camera.id, exc)

        # Legacy audit log
        try:
            write_audit_log(
                db,
                action="camera.update",
                user_id=current_user.id,
                entity_type="camera",
                entity_id=camera.id,
                details={
                    "updated_fields": [
                        k for k in camera_update.model_dump(exclude_unset=True).keys()
                        if k != "reason"
                    ],
                    **({"reason": reason} if reason else {}),
                    **({"detection_enabled": {"from": was_detecting,
                                              "to": camera.detection_enabled is not False}}
                       if "detection_enabled" in update_fields else {}),
                    **({"analytics_source": source_change} if source_change else {}),
                    **({"stream_action": stream_action} if stream_action else {}),
                    **({"stream_warning": stream_warning} if stream_warning else {}),
                },
                ip=request.client.host if request and request.client else None,
                user_agent=request.headers.get("user-agent") if request else None,
            )
        except Exception as e:
            camera_logger.error(f"Failed to write audit log: {e}", exc_info=True)

        # model_copy rather than setting attributes on the ORM instance: these
        # two fields describe THIS request, not the camera row.
        return CameraResponse.model_validate(camera).model_copy(
            update={
                "owner_id": owner.public_id(camera.owner_id, owner.hidden_ids(db, current_user)),
                "mediamtx_provisioned": camera.status == "provisioned",
                "stream_action": stream_action,
                "stream_warning": stream_warning,
            }
        )

    except HTTPException:
        raise
    except Exception as e:
        camera_logger.error(
            f"Failed to update camera {camera_id}",
            extra={
                "user_id": current_user.id,
                "camera_id": camera_id,
                "update_data": camera_update.model_dump(exclude_unset=True),
                "error_type": type(e).__name__,
                "action": "camera.update_failed",
            },
            exc_info=True,
        )
        raise


@router.delete("/{camera_id}")
async def delete_camera(
    camera_id: int,
    camera: Camera = Depends(RequireCamera("manage")),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_cameras_manage),
    request: Request = None,
):
    """Delete a camera (irreversible soft delete).

    Tears down the MediaMTX path immediately (stops live view and recording),
    stamps ``deleted_at`` and moves the camera to the bin: it disappears from
    every normal list, can never be edited or reactivated, and its recordings
    stay viewable only through the bin until retention ages them out. The
    already-deleted case 404s via RequireCamera.
    """
    camera_logger.log_action(
        "camera.delete_start",
        user_id=current_user.id,
        camera_id=camera_id,
        message=f"Attempting to delete camera {camera_id}",
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )

    camera_name = camera.name

    try:
        # Stop the stream first — best-effort, idempotent, no-op when the
        # MediaMTX admin API isn't configured. The tombstone below is what
        # keeps every (re)provisioning path from resurrecting it.
        teardown = None
        try:
            teardown = await MediaMtxAdminService.unprovision_path(
                camera.id, camera.ip_address
            )
        except Exception as e:
            camera_logger.error(
                f"MediaMTX teardown failed while deleting camera {camera_id}: {e}",
                extra={"camera_id": camera_id, "action": "camera.delete_unprovision_failed"},
                exc_info=True,
            )

        # We already have the camera via dependency and ownership is confirmed.
        # Irreversible soft delete: tombstone + deactivate.
        camera.is_active = False
        camera.deleted_at = datetime.now(UTC)
        # #372: a binned camera must not keep claiming skills — a stale
        # claim scoped consumers (the LPR app) to a camera that no
        # longer exists while every live camera was ignored. Released in
        # the same commit as the tombstone.
        from services.skill_assignments import release_camera_claims
        released_claims = release_camera_claims(db, camera_id)
        db.commit()

        camera_logger.log_action(
            "camera.delete_success",
            user_id=current_user.id,
            camera_id=camera_id,
            message=f"Camera deleted successfully: {camera_name}",
            extra_data={"camera_name": camera_name},
            ip_address=request.client.host if request and request.client else None,
        )

        teardown_status = (teardown or {}).get("status", "failed")

        # Legacy audit log
        try:
            write_audit_log(
                db,
                action="camera.delete",
                user_id=current_user.id,
                entity_type="camera",
                entity_id=camera_id,
                details={
                    "camera_name": camera_name,
                    "deleted_at": camera.deleted_at.isoformat(),
                    "stream_teardown": teardown_status,
                    "stream_teardown_http_status": (teardown or {}).get("http_status"),
                    "stream_teardown_sub_http_status": (teardown or {}).get("sub_http_status"),
                    "stream_teardown_details": (teardown or {}).get("details"),
                    "skill_claims_released": released_claims,
                },
                ip=request.client.host if request and request.client else None,
                user_agent=request.headers.get("user-agent") if request else None,
            )
        except Exception as e:
            camera_logger.error(f"Failed to write audit log: {e}", exc_info=True)

        # A camera a provider (plugin) feeds: tell it, so it stops carrying
        # the camera now (its own reconcile pass is the backstop).
        if camera.managed_by:
            from services.provider_events import send_soon

            send_soon(camera.managed_by, "camera.deleted",
                      {"camera_id": camera_id, "external_ref": camera.external_ref})

        if teardown_status not in ("ok", "success", "no_admin_api"):
            return {
                "message": (
                    "Camera deleted, but its stream could not be stopped and may "
                    "still be running until the next MediaMTX restart."
                ),
                "stream_teardown": teardown_status,
                "stream_warning": (
                    "the stream may still be running and will be stopped on the "
                    "next MediaMTX restart."
                ),
            }
        return {
            "message": "Camera deleted successfully",
            "stream_teardown": teardown_status,
        }

    except HTTPException:
        raise
    except Exception as e:
        camera_logger.error(
            f"Failed to delete camera {camera_id}",
            extra={
                "user_id": current_user.id,
                "camera_id": camera_id,
                "camera_name": camera_name,
                "error_type": type(e).__name__,
                "action": "camera.delete_failed",
            },
            exc_info=True,
        )
        raise


@router.post("/{camera_id}/hard-delete")
async def hard_delete_camera(
    camera_id: int,
    payload: CameraHardDeleteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin),
    request: Request = None,
    mfa_code: str | None = Header(None, alias="X-MFA-Code"),
):
    """Permanently delete a binned camera: its DB rows and its recordings.

    Administrators only, on cameras they manage (full access adds no
    cameras, D5), and deliberately hard to trigger by accident:
    - the camera must already be in the bin (soft-deleted) — 409 otherwise;
    - the caller's current TOTP code must be in the X-MFA-Code header;
    - the body must carry the exact phrase
      ``hard delete <camera name> and it's recording``.

    Files are purged before rows so a failed purge stays retryable. A
    recordings dir whose identity marker belongs to a *different* camera uuid
    is skipped, never deleted (it is that camera's archive).
    """
    camera = db.query(Camera).filter(Camera.id == camera_id).first()
    if not camera:
        raise HTTPException(status_code=404, detail="Camera not found")
    from services.camera_scope import can_manage_camera

    if not can_manage_camera(db, current_user, camera.id):
        # The bin lists only an administrator's own cameras: a camera it
        # cannot see is "not found" here too.
        raise HTTPException(status_code=404, detail="Camera not found")
    if camera.deleted_at is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Camera is not in the bin. Delete it first, then purge it from the bin.",
        )

    require_mfa_code(current_user, mfa_code)

    expected_phrase = f"hard delete {camera.name} and it's recording"
    if payload.confirmation_phrase != expected_phrase:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Confirmation phrase mismatch. Type exactly: "{expected_phrase}"',
        )

    # Defensive teardown — delete already unprovisioned it, but the purge must
    # never race a still-writing publisher.
    try:
        await MediaMtxAdminService.unprovision_path(camera.id, camera.ip_address)
    except Exception:
        camera_logger.error(
            f"MediaMTX teardown failed during hard delete of camera {camera_id}",
            extra={"camera_id": camera_id},
            exc_info=True,
        )

    # Purge recording files first; DB rows only fall once the disk is clean,
    # so an rmtree failure leaves everything retryable.
    files_result = "no-directory"
    cam_dir = Path(get_effective_recordings_base_path(db)) / path_name_for_camera(camera)
    if cam_dir.is_dir():
        marker, _corrupt = read_marker(cam_dir)
        marker_uuid = (marker or {}).get("camera_uuid")
        if marker_uuid and camera.uuid and marker_uuid != camera.uuid:
            # Different camera's archive living under this reused path name.
            files_result = "skipped-identity-mismatch"
            camera_logger.log_action(
                "camera.hard_delete_dir_skipped",
                user_id=current_user.id,
                camera_id=camera_id,
                message=f"Recordings dir {cam_dir.name} owned by another camera uuid; not deleted",
                extra_data={"dir": str(cam_dir), "marker_uuid": marker_uuid},
            )
        else:
            try:
                shutil.rmtree(cam_dir)
                files_result = "deleted"
            except Exception as e:
                camera_logger.error(
                    f"Failed to purge recordings dir for camera {camera_id}: {e}",
                    extra={"camera_id": camera_id, "dir": str(cam_dir)},
                    exc_info=True,
                )
                raise HTTPException(
                    status_code=500,
                    detail="Failed to delete the camera's recordings from disk. "
                    "Nothing was removed from the database; try again.",
                )

    # Rows without an ORM cascade from Camera go first, then the camera row
    # (config/permissions/capability cascade via the relationships).
    camera_name = camera.name
    recording_rows = (
        db.query(Recording).filter(Recording.camera_id == camera_id).delete()
    )
    event_rows = (
        db.query(TimelineEvent).filter(TimelineEvent.camera_id == camera_id).delete()
    )
    camera_event_rows = (
        db.query(CameraEvent).filter(CameraEvent.camera_id == camera_id).delete()
    )
    # #372: skill claims have a plain FK to cameras (no cascade) — they
    # must go before the camera row, and normally already went at soft
    # delete; this catches rows left by installs that binned the camera
    # before that cleanup existed.
    from services.skill_assignments import release_camera_claims
    release_camera_claims(db, camera_id)
    # Its place in camera groups and on roles: explicit, as SQLite enforces
    # ON DELETE CASCADE only when asked to.
    from models import CameraGroupMember, RoleCameraAccess

    db.query(CameraGroupMember).filter(CameraGroupMember.camera_id == camera_id).delete()
    db.query(RoleCameraAccess).filter(RoleCameraAccess.camera_id == camera_id).delete()
    db.delete(camera)
    db.commit()

    summary = {
        "message": "Camera permanently deleted",
        "camera_id": camera_id,
        "camera_name": camera_name,
        "files": files_result,
        "recording_rows_deleted": recording_rows,
        "event_rows_deleted": event_rows + camera_event_rows,
    }

    camera_logger.log_action(
        "camera.hard_delete",
        user_id=current_user.id,
        camera_id=camera_id,
        message=f"Camera permanently deleted: {camera_name}",
        extra_data=summary,
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )
    try:
        write_audit_log(
            db,
            action="camera.hard_delete",
            user_id=current_user.id,
            entity_type="camera",
            entity_id=camera_id,
            details=summary,
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception as e:
        camera_logger.error(f"Failed to write audit log: {e}", exc_info=True)

    return summary


def _assignable_camera(
    camera_id: int,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> Camera:
    """The camera, when the requester may give access to it: a superuser,
    the person who added it while they manage it, or a holder of
    cameras.assign who manages it (#1154)."""
    from services.camera_grants import may_assign

    camera = db.query(Camera).filter(Camera.id == camera_id).first()
    if camera is None or camera.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Camera not found")
    if not may_assign(db, current_user, camera):
        raise HTTPException(status_code=403, detail="Not enough permissions")
    return camera


@router.post("/{camera_id}/permissions", response_model=CameraPermissionResponse)
def assign_camera_permission(
    camera_id: int,
    payload: CameraPermissionAssign,
    camera: Camera = Depends(_assignable_camera),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    request: Request = None,
):
    """Give a user access to a camera, or change it. Nobody may give more
    than they hold on the camera, nor change their own access."""
    from services.camera_grants import GrantRefusedError, assign

    try:
        perm = assign(db, current_user, camera, payload.user_id,
                      can_view=payload.can_view, can_manage=payload.can_manage,
                      can_hear=payload.can_hear)
    except GrantRefusedError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message) from e
    try:
        write_audit_log(
            db,
            action="camera.permission.assign",
            user_id=current_user.id,
            entity_type="camera",
            entity_id=camera_id,
            details={
                "target_user_id": payload.user_id,
                "can_view": bool(perm.can_view),
                "can_manage": bool(perm.can_manage),
                "can_hear": perm.can_hear is not False,
            },
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception:
        pass
    return perm


@router.get("/{camera_id}/permissions", response_model=list[CameraPermissionEntry])
def list_camera_permissions(
    camera_id: int,
    camera: Camera = Depends(_assignable_camera),
    db: Session = Depends(get_db),
):
    """Every grant on a camera — who may view it, who may manage it; the
    person who added it is flagged ``is_owner``. The same gate as assigning; the
    assignment API was write-only before this, so an
    admin could grant but never audit."""
    rows = (
        db.query(CameraPermission, User.username)
        .join(User, User.id == CameraPermission.user_id)
        .filter(CameraPermission.camera_id == camera.id,
                # The system administrator reaches every camera without a
                # grant and is nobody else's to see (services.owner).
                User.is_superuser.isnot(True))
        .order_by(User.username.asc())
        .all()
    )
    # owner_id only records who added the camera; their access is the
    # grant row like anyone else's, flagged so the dialog can say so.
    out: list[CameraPermissionEntry] = []
    for perm, username in rows:
        out.append(CameraPermissionEntry(
            user_id=perm.user_id, username=username,
            can_view=bool(perm.can_view), can_manage=bool(perm.can_manage),
            can_hear=perm.can_hear is not False,
            is_owner=perm.user_id == camera.owner_id))
    return out


@router.delete("/{camera_id}/permissions/{user_id}")
def revoke_camera_permission(
    camera_id: int,
    user_id: int,
    camera: Camera = Depends(_assignable_camera),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    request: Request = None,
):
    """Take a user's access to a camera away."""
    from services.camera_grants import GrantRefusedError, revoke

    try:
        success = revoke(db, current_user, camera, user_id)
    except GrantRefusedError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message) from e
    if not success:
        raise HTTPException(status_code=404, detail="Permission not found")
    try:
        write_audit_log(
            db,
            action="camera.permission.revoke",
            user_id=current_user.id,
            entity_type="camera",
            entity_id=camera_id,
            details={"target_user_id": user_id},
            ip=request.client.host if request and request.client else None,
            user_agent=request.headers.get("user-agent") if request else None,
        )
    except Exception:
        pass
    return {"message": "Permission revoked"}


@router.get("/{camera_id}/permissions/check")
def check_camera_permission(
    camera_id: int,
    require_manage: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(RequirePersonPermission("cameras.view")),
):
    """Check if current user has permission to view/manage a camera."""
    from models import Camera as _Cam
    from services.camera_scope import explain_camera

    cam = db.query(_Cam).filter(_Cam.id == camera_id, _Cam.deleted_at.is_(None)).first()
    allowed = cam is not None and explain_camera(
        db, current_user, cam, "manage" if require_manage else "view").allowed
    return {
        "camera_id": camera_id,
        "allowed": allowed,
        "require_manage": require_manage,
    }


@router.get("/{camera_id}/mediamtx-status")
async def get_camera_mediamtx_status(
    camera_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(RequirePersonPermission("cameras.view")),
):
    """Get MediaMTX status for a camera including recording configuration."""
    from services.mediamtx_admin_service import MediaMtxAdminService

    # Get camera and check permissions
    camera = _camera_at(db, current_user, camera_id, "view")
    if not camera:
        raise HTTPException(status_code=404, detail="Camera not found")

    # Get path status
    path_status = await MediaMtxAdminService.path_status(camera_id, camera.ip_address)

    # Get active path info
    active_path = await MediaMtxAdminService.get_active_path(
        camera_id, camera.ip_address
    )

    # Get recording status
    recording_status = await MediaMtxAdminService.get_recording_status(camera_id, db)

    # Check if camera is actually streaming (receiving data)
    # MediaMTX returns bytesReceived > 0 when data is actually flowing
    details = active_path.get("details", {})
    is_streaming = False

    if isinstance(details, dict):
        # Check if bytes are being received (actual data flowing)
        bytes_received = details.get("bytesReceived", 0)
        # Also check if source is ready AND has received data. The field is
        # `ready` — /v3/paths/get has no `sourceReady`, so reading that name
        # made path_active false even for healthy cameras.
        source_ready = details.get("ready", False)
        is_streaming = source_ready and bytes_received > 0

        # Debug logging to see what MediaMTX is actually returning
        camera_logger.info(
            f"Camera {camera_id} ({camera.name}) MediaMTX status: ready={source_ready}, bytesReceived={bytes_received}, is_streaming={is_streaming}"
        )
        camera_logger.debug(f"Camera {camera_id} full details: {details}")

    return {
        "camera_id": camera_id,
        "camera_name": camera.name,
        "path_configured": path_status.get("status") == "ok",
        "path_active": is_streaming,  # Only true if actively receiving data
        "path_status": path_status,
        "active_path": active_path,
        "recording_status": recording_status,
    }


def _log_provision_start(user_id: int, camera_id: int, request: Request, **kwargs):
    camera_logger.log_action(
        "camera.manual_provision_start",
        user_id=user_id,
        camera_id=camera_id,
        message=f"Attempting to manually provision camera {camera_id} in MediaMTX",
        extra_data=kwargs,
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )


def _log_provision_result(
    user_id: int, camera_id: int, result: dict, enable_recording: bool
):
    if result.get("status") == "ok":
        camera_logger.log_action(
            "camera.manual_provision_success",
            user_id=user_id,
            camera_id=camera_id,
            message=f"Camera {camera_id} manually provisioned in MediaMTX",
            extra_data={"result": result, "recording_enabled": enable_recording},
        )
    else:
        camera_logger.log_action(
            "camera.manual_provision_failed",
            user_id=user_id,
            camera_id=camera_id,
            message=f"Failed to manually provision camera {camera_id} in MediaMTX",
            extra_data={"result": result},
        )


@router.post("/{camera_id}/provision-mediamtx")
async def provision_camera_mediamtx(
    camera_id: int,
    enable_recording: bool = False,
    rtsp_transport: str = "tcp",
    recording_segment_seconds: int = settings.recording_segment_seconds,
    recording_path: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_cameras_manage),
    request: Request = None,
):
    """Manually provision a camera in MediaMTX.

    NVR policy: recording is mandatory, so ``enable_recording`` is forced on here
    regardless of the query param — a `curl` with ``?enable_recording=false``
    still provisions with recording enabled. Enforcement also lives at the
    service choke point (push_rtsp_stream); this keeps the response/logs honest.
    """
    from schemas import MAX_RECORDING_SEGMENT_SECONDS
    from services.mediamtx_admin_service import MediaMtxAdminService

    # Recording cannot be opted out of on an NVR. See docstring.
    enable_recording = True
    # The stall threshold grows with the segment length: a nonsense value
    # here would hold the recording_stalled alarm back for as long.
    if not 1 <= recording_segment_seconds <= MAX_RECORDING_SEGMENT_SECONDS:
        raise HTTPException(
            status_code=422,
            detail=(
                "recording_segment_seconds must be between 1 and "
                f"{MAX_RECORDING_SEGMENT_SECONDS}"
            ),
        )

    _log_provision_start(
        current_user.id,
        camera_id,
        request,
        enable_recording=enable_recording,
        rtsp_transport=rtsp_transport,
        recording_segment_seconds=recording_segment_seconds,
        recording_path=recording_path,
    )

    try:
        # Get camera and check permissions
        camera = _camera_at(db, current_user, camera_id, "manage")
        if not camera:
            raise HTTPException(status_code=404, detail="Camera not found")

        if is_publisher(camera):
            # A webcam: a path for a publisher, no source to pull — plus the
            # capture command and sub path its kind needs, as camera create
            # and the startup reconcile provision it (#900).
            from services.local_webcams import provisioning_for

            extra = provisioning_for(camera)
            result = await MediaMtxAdminService.push_publisher_path(
                camera_id=camera.id,
                camera_ip=camera.ip_address,
                enable_recording=enable_recording,
                recording_segment_seconds=recording_segment_seconds,
                recording_path=recording_path,
                run_on_init=extra.get("run_on_init"),
                substream=bool(extra.get("substream")),
            )
            if result.get("status") == "ok":
                camera.status = "provisioned"
                db.commit()
            _log_provision_result(current_user.id, camera_id, result, enable_recording)
            return {
                "camera_id": camera_id,
                "mediamtx_result": result,
                "recording_enabled": enable_recording,
                "recording_path": recording_path,
            }

        if not camera.rtsp_url:
            raise HTTPException(
                status_code=400, detail="Camera has no RTSP URL configured"
            )

        # Thread the transport policy through to push_rtsp_stream so an
        # rtsps_required camera refuses a plaintext URL. No CameraConfig yet
        # (never provisioned) → pass None, gate skips. See V-003.
        from models import CameraConfig
        from services.transport_probe_service import TransportPolicyViolation

        cfg = (
            db.query(CameraConfig)
            .filter(CameraConfig.camera_id == camera.id)
            .first()
        )
        policy = cfg.transport_security if cfg is not None else None

        # Provision in MediaMTX
        transport = "automatic" if rtsp_transport == "auto" else rtsp_transport

        try:
            result = await MediaMtxAdminService.push_rtsp_stream(
                camera_id=camera.id,
                camera_ip=camera.ip_address,
                rtsp_url=camera.rtsp_url,
                enable_recording=enable_recording,
                rtsp_transport=transport,
                recording_segment_seconds=recording_segment_seconds,
                recording_path=recording_path,
                transport_security=policy,
            )
        except TransportPolicyViolation as exc:
            camera_logger.log_action(
                "camera.transport_policy_refused",
                message=(
                    f"Refused to provision camera {camera.id}: "
                    f"policy={exc.policy} url_scheme={exc.scheme}"
                ),
                user_id=current_user.id,
                camera_id=camera.id,
                extra_data={
                    "policy": exc.policy,
                    "url_scheme": exc.scheme,
                },
            )
            # 409 Conflict: the request is well-formed but conflicts
            # with the stored policy for this resource. The client
            # needs to either update the URL or change the policy.
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        if result.get("status") == "ok":
            camera.status = "provisioned"
            db.commit()

        _log_provision_result(current_user.id, camera_id, result, enable_recording)

        return {
            "camera_id": camera_id,
            "mediamtx_result": result,
            "recording_enabled": enable_recording,
            "rtsp_transport": rtsp_transport,
            "recording_path": recording_path,
        }

    except HTTPException:
        raise
    except Exception as e:
        camera_logger.error(
            f"Exception during manual provisioning of camera {camera_id}",
            extra={
                "user_id": current_user.id,
                "camera_id": camera_id,
                "error_type": type(e).__name__,
                "action": "camera.manual_provision_exception",
            },
            exc_info=True,
        )
        raise HTTPException(
            status_code=500, detail="Internal server error during provisioning"
        )


@router.post("/{camera_id}/test-connection")
def test_camera_connection(
    camera_id: int,
    camera: Camera = Depends(RequireCamera("manage")),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_cameras_manage),
):
    """Test camera connection."""
    # Since we have the camera object via dependency, we could refactor the service to take camera obj
    # But for now, just delegate with confirmed permission.
    try:
        from services.camera_service import CameraService

        # Note: service call also checks perms again currently.
        # Ideally refactor service later.
        return CameraService.test_camera_connection(
            db=db, camera_id=camera_id, user_id=current_user.id
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _update_camera_recording_config(db: Session, camera_id: int, enable: bool):
    from services.recording_pause import set_recording_config

    set_recording_config(db, camera_id, enable)


class RecordingSwitch(BaseModel):
    enabled: bool
    #: Pause only: resume automatically after this many seconds.
    resume_after_s: int | None = Field(None, ge=60, le=7 * 24 * 3600)
    #: Why, for the audit log (e.g. the Home Assistant automation).
    reason: str | None = Field(None, max_length=200)


@router.post("/{camera_id}/recording")
async def set_camera_recording(
    camera_id: int,
    payload: RecordingSwitch,
    request: Request,
    camera: Camera = Depends(RequireCamera("manage")),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Pause or resume recording on one camera (HA-108).

    Recording is always on unless a site admin has allowed pausing
    (``PUT /system/settings/recording-pause``); with that off, pausing is
    refused (403) and the rule below stands. Resuming is always allowed.
    Pausing needs ``recordings.pause``. A pause survives a restart, and an
    automatic resume (``resume_after_s``) is rescheduled at boot.
    """
    from core.permissions import user_has_permission
    from core.request_context import current as current_ctx
    from services import recording_pause, site_settings

    if not payload.enabled:
        # The site flag first: its message is the one that tells an admin
        # what to change.
        if not site_settings.recording_pause_enabled(db):
            raise HTTPException(
                status_code=403,
                detail="Pausing recording is not allowed on this site "
                       "(Settings > Recording > Allow pausing recording)",
            )
        if not user_has_permission(current_user, "recordings.pause"):
            raise HTTPException(status_code=403, detail="Needs the recordings.pause permission")
        if not camera.is_active:
            raise HTTPException(status_code=409, detail="Camera is turned off")
    elif not user_has_permission(current_user, "recordings.pause") and \
            not user_has_permission(current_user, "cameras.manage"):
        raise HTTPException(status_code=403, detail="Needs recordings.pause or cameras.manage")

    ctx = current_ctx()
    actor = (ctx.actor if ctx is not None and ctx.actor else None) or _actor_label(current_user)
    try:
        if payload.enabled:
            await recording_pause.resume(db, camera.id, actor=actor, reason=payload.reason)
            state = None
        else:
            state = await recording_pause.pause(
                db, camera.id, actor=actor, reason=payload.reason,
                resume_after_s=payload.resume_after_s)
    except recording_pause.PauseError as exc:
        raise HTTPException(status_code=502, detail=f"Media server refused: {exc}") from exc
    audit_request(
        db, request, action="recording.resume" if payload.enabled else "recording.pause",
        user_id=current_user.id, entity_type="camera", entity_id=camera.id,
        details={"reason": payload.reason,
                 "resume_at": (state or {}).get("resume_at")},
    )
    return {"camera_id": camera.id, "recording": payload.enabled, "paused": state}


# DISABLED — this is a Network Video RECORDER: recording is automatic. This
# old toggle stays unrouted so a direct `curl` cannot switch recording off.
# The one supported way to pause is POST /{camera_id}/recording above, which
# only works when a site admin has allowed it (recording_pause_enabled, off
# by default), is audited, and can resume on its own. The handler is kept for
# reference.
# @router.post("/{camera_id}/toggle-recording")
async def toggle_camera_recording(
    camera_id: int,
    enable: bool,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    request: Request = None,
):
    """Enable/disable recording for a camera. (Route disabled — see note above.)"""
    # Check permissions
    if not CameraService.user_has_permission(
        db, camera_id, current_user.id, require_manage=True
    ):
        raise HTTPException(
            status_code=403, detail="Not enough permissions to manage recording"
        )

    from services.mediamtx_admin_service import MediaMtxAdminService

    camera_logger.log_action(
        "camera.toggle_recording_start",
        user_id=current_user.id,
        camera_id=camera_id,
        message=f"Toggling recording for camera {camera_id} to {enable}",
        extra_data={"enable": enable},
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )

    try:
        if enable:
            result = await MediaMtxAdminService.enable_recording(
                camera_id,
                duration=f"{settings.recording_segment_seconds}s",
                part_duration="1s",
            )
        else:
            result = await MediaMtxAdminService.disable_recording(camera_id)

        is_success = result.get("status") == "ok" or (
            result.get("status") != "error" and "recording_enabled" in result
        )

        if is_success:
            _update_camera_recording_config(db, camera_id, enable)
            camera_logger.log_action(
                "camera.toggle_recording_success",
                user_id=current_user.id,
                camera_id=camera_id,
                message=f"Recording {'enabled' if enable else 'disabled'} successfully",
                extra_data=result,
            )
        else:
            camera_logger.log_action(
                "camera.toggle_recording_failed",
                user_id=current_user.id,
                camera_id=camera_id,
                message="Failed to toggle recording",
                extra_data=result,
            )

        return result
    except Exception as e:
        camera_logger.error(
            f"Exception toggling recording for camera {camera_id}: {e}", exc_info=True
        )
        raise HTTPException(status_code=500, detail=str(e))


# Stream URLs (WHEP/HLS) - no FFmpeg/RTSP proxy required
@router.get("/{camera_id}/stream/urls", response_model=dict[str, str])
def stream_urls(
    camera_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_live_view),
):
    cam = _camera_at(db, current_user, camera_id, "view")
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found")
    # Build secure WHEP
    whep = build_secure_whep_url_for_user(camera_id, cam.ip_address, current_user.id)
    # Build HLS URL based on stream name - use HLS-specific URL (port 8888)
    stream_name = _build_stream_name(
        settings.mediamtx_stream_prefix, camera_id, cam.ip_address
    )
    hls_base = settings.mediamtx_hls_url or "http://localhost:8888"
    hls = hls_base.rstrip("/") + f"/{stream_name}/index.m3u8"
    return {"whep": whep, "hls": hls}


@router.get("/{camera_id}/stats")
async def get_camera_stats(
    camera_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(RequirePersonPermission("cameras.view")),
):
    """Health numbers for one camera: stream up, bitrate, detection fps,
    inference time, skipped frames, recording state, days of footage kept.

    Any user who can view the camera may read them. Sources that are absent
    (detect-pipeline not deployed, camera paused) read as null, not errors.
    Bitrate is measured between two reads, so the first call returns null.
    """
    from services.camera_scope import can_view_camera
    from services.camera_stats import get_camera_stats as _stats

    cam = (
        db.query(Camera)
        .filter(Camera.id == camera_id, Camera.deleted_at.is_(None))
        .first()
    )
    if cam is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    if not can_view_camera(db, current_user, camera_id):
        raise HTTPException(status_code=403, detail="Not allowed to view this camera")
    return await _stats(db, cam)


# ============================================================================
# PTZ Control Endpoints - Uses camera credentials from database
# ============================================================================


@router.post("/{camera_id}/ptz/move")
async def ptz_move(
    camera_id: int,
    x: float = Query(0.0, ge=-1.0, le=1.0),
    y: float = Query(0.0, ge=-1.0, le=1.0),
    z: float = Query(0.0, ge=-1.0, le=1.0),
    request: Request = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_ptz_control),
):
    """
    PTZ continuous move for a camera.

    Uses the camera's stored ONVIF credentials from the database.
    x: Pan speed (-1.0 to 1.0, negative=left, positive=right)
    y: Tilt speed (-1.0 to 1.0, negative=down, positive=up)
    z: Zoom speed (-1.0 to 1.0, negative=zoom out, positive=zoom in)
    409 when the camera has no PTZ.
    """
    from services.ptz_service import PTZService

    x = max(-1.0, min(1.0, x))
    y = max(-1.0, min(1.0, y))
    z = max(-1.0, min(1.0, z))
    target = _ptz_target(db, camera_id, current_user)
    result = await PTZService.move(**target, x=x, y=y, z=z)
    audit_request(
        db, request, action="ptz.move", user_id=current_user.id,
        entity_type="camera", entity_id=camera_id,
        details={"x": x, "y": y, "z": z,
                 "success": bool(isinstance(result, dict) and result.get("success"))},
    )
    return result


@router.post("/{camera_id}/ptz/stop")
async def ptz_stop(
    camera_id: int,
    request: Request = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_ptz_control),
):
    """
    Stop PTZ movement for a camera.

    Uses the camera's stored ONVIF credentials from the database.
    """
    from services.ptz_service import PTZService

    target = _ptz_target(db, camera_id, current_user)
    result = await PTZService.stop(**target)
    audit_request(
        db, request, action="ptz.stop", user_id=current_user.id,
        entity_type="camera", entity_id=camera_id,
        details={"success": bool(isinstance(result, dict) and result.get("success"))},
    )
    return result


def _ptz_camera(db: Session, camera_id: int, current_user) -> Camera:
    cam = _camera_at(db, current_user, camera_id, "manage")
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found")
    if not cam.username or not cam.password:
        raise HTTPException(
            status_code=400, detail="Camera ONVIF credentials not configured"
        )
    return cam


def _ptz_target(db: Session, camera_id: int, current_user) -> dict:
    """The PTZService keyword arguments for this camera, with the request's
    DB connection handed back before the caller waits on the camera.

    A camera can take seconds to answer, a minute when it has to be
    re-found; holding the session that long left the connection idle in a
    transaction until Postgres killed it, and the request then failed with
    a database error instead of the camera's. The audit write afterwards
    opens a fresh, short transaction on the same session.
    """
    from services.camera_http import control_host

    cam = _ptz_camera(db, camera_id, current_user)
    target = {
        # A provider's camera: its route name, so PTZ goes through the provider.
        "camera_id": cam.id, "ip": control_host(cam), "username": cam.username,
        "password": cam.password, "camera_port": cam.port,
    }
    release(db)
    return target


class PTZPresetSave(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    #: Overwrite this preset; omit to let the camera allocate a new one.
    token: str | None = Field(None, max_length=64)


@router.get("/{camera_id}/ptz/presets")
async def ptz_list_presets(
    camera_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_ptz_control),
):
    """The camera's stored PTZ presets: ``{"presets": [{"token", "name"}]}``."""
    from services.ptz_service import PTZService

    target = _ptz_target(db, camera_id, current_user)
    presets = await PTZService.presets(**target)
    return {"camera_id": camera_id, "presets": presets}


@router.post("/{camera_id}/ptz/presets")
async def ptz_save_preset(
    camera_id: int,
    payload: PTZPresetSave,
    request: Request = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_ptz_control),
):
    """Store the camera's current position as a preset (new, or overwrite
    ``token``). The camera keeps the preset; OpenNVR stores nothing."""
    from services.ptz_service import PTZService

    target = _ptz_target(db, camera_id, current_user)
    result = await PTZService.set_preset(
        **target, name=payload.name.strip(), preset_token=payload.token,
    )
    audit_request(
        db, request, action="ptz.preset_save", user_id=current_user.id,
        entity_type="camera", entity_id=camera_id,
        details={"name": payload.name.strip(), "token": result.get("token"),
                 "overwrite": payload.token is not None},
    )
    return {"camera_id": camera_id, **result}


@router.post("/{camera_id}/ptz/presets/{preset_token}/goto")
async def ptz_goto_preset(
    camera_id: int,
    preset_token: str,
    request: Request = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_ptz_control),
):
    """Move the camera to a stored preset."""
    from services.ptz_service import PTZService

    target = _ptz_target(db, camera_id, current_user)
    result = await PTZService.goto_preset(**target, preset_token=preset_token)
    audit_request(
        db, request, action="ptz.preset_goto", user_id=current_user.id,
        entity_type="camera", entity_id=camera_id, details={"token": preset_token},
    )
    return {"camera_id": camera_id, **result}


# Proxy restart/status and publish URL endpoints removed (FFmpeg proxy eliminated)


# Re-probe a camera's RTSPS support and update its transport policy. See V-003.
@router.post("/{camera_id}/probe-transport")
async def probe_camera_transport(
    camera_id: int,
    port: int | None = Query(
        None,
        ge=1,
        le=65535,
        description=(
            "Override the RTSPS port for this probe. Useful when the "
            "camera multiplexes RTSPS onto a non-default port (e.g. 443). "
            "Omit to use the default port-selection rules."
        ),
    ),
    reset_policy: bool = Query(
        False,
        description=(
            "If True, overwrite any operator-set transport_security policy "
            "with the probe-driven value. Default False preserves the "
            "operator's explicit choice."
        ),
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_cameras_manage),
    request: Request = None,
):
    """V-003: re-run the RTSPS reachability probe against the camera
    and update its ``transport_security`` policy in CameraConfig.

    Useful when the operator has:

    * just connected a camera that wasn't reachable at create time
      (probe returned INCONCLUSIVE, policy stuck at ``rtsps_preferred``),
    * upgraded the camera's firmware to add RTSPS support,
    * swapped the underlying device while keeping the OpenNVR row.

    Honours the operator's existing explicit choice: if
    ``transport_security_operator_set`` is True (the operator previously
    set the policy via PUT ``/cameras/{id}/transport-security``), this
    endpoint refreshes the probe result but leaves the policy intact.
    Pass ``?reset_policy=true`` to clear the override AND let the probe
    drive the value.
    """
    # Imports inline to keep the import graph slim (matches other endpoints).
    from datetime import UTC, datetime

    from models import CameraConfig
    from services.transport_probe_service import (
        TransportProbeService,
        policy_for_outcome,
    )

    camera = _camera_at(db, current_user, camera_id, "manage")
    if not camera:
        raise HTTPException(status_code=404, detail="Camera not found")
    if not camera.rtsp_url:
        raise HTTPException(
            status_code=400,
            detail=(
                "A webcam has no RTSP source to probe"
                if is_publisher(camera)
                else "Camera has no RTSP URL configured; cannot probe"
            ),
        )

    config = (
        db.query(CameraConfig).filter(CameraConfig.camera_id == camera.id).first()
    )
    if not config:
        raise HTTPException(
            status_code=400,
            detail=(
                "Camera has no CameraConfig row yet — provision it first via "
                "POST /cameras/{id}/provision-mediamtx"
            ),
        )

    # Honour the port override so a camera with RTSPS on a non-default port
    # (some Hikvision firmware uses 443) can be probed without editing it.
    outcome = await TransportProbeService.probe(
        camera.rtsp_url, rtsps_port=port
    )

    # Use the explicit operator_set flag, not value pattern-matching, so a
    # deliberate "rtsps_preferred" choice is protected the same as "required".
    operator_set_explicitly = bool(config.transport_security_operator_set)
    if reset_policy or not operator_set_explicitly:
        config.transport_security = policy_for_outcome(outcome)
        # Reset the flag too — the policy is now probe-driven again.
        config.transport_security_operator_set = False

    config.transport_security_probe_result = outcome.value
    config.transport_security_probed_at = datetime.now(UTC)
    db.commit()
    db.refresh(config)

    camera_logger.log_action(
        "camera.transport_probe",
        message=(
            f"Camera {camera.id} re-probed: outcome={outcome.value} "
            f"policy={config.transport_security} "
            f"port_override={port}"
        ),
        user_id=current_user.id,
        camera_id=camera.id,
        extra_data={
            "outcome": outcome.value,
            "transport_security": config.transport_security,
            "reset_policy": reset_policy,
            "port_override": port,
            "ip": request.client.host if request and request.client else None,
        },
    )

    return {
        "camera_id": camera.id,
        "transport_security": config.transport_security,
        "transport_security_operator_set": config.transport_security_operator_set,
        "transport_security_probe_result": config.transport_security_probe_result,
        "transport_security_probed_at": (
            config.transport_security_probed_at.isoformat()
            if config.transport_security_probed_at
            else None
        ),
        "operator_override_preserved": (
            operator_set_explicitly and not reset_policy
        ),
    }


# Explicit operator-override endpoint. Setting the policy here flips
# transport_security_operator_set=True so a later re-probe won't walk it back.
@router.put("/{camera_id}/transport-security")
async def set_camera_transport_security(
    camera_id: int,
    payload: TransportSecurityUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_cameras_manage),
    request: Request = None,
):
    """V-003: explicitly set the camera's transport_security policy.

    Use to:

    * Lock a camera at ``rtsps_required`` so the stream service refuses
      plaintext fallback even if the camera temporarily fails the
      probe (V-003 strict mode).
    * Mark a legacy camera as ``plaintext_allowed`` so the UI stops
      flagging it as a posture warning.
    * Restore a custom-port camera to ``rtsps_preferred`` after a
      misleading probe.

    Sets ``transport_security_operator_set=True`` so subsequent calls
    to POST ``/probe-transport`` preserve the operator's choice.
    """
    from models import CameraConfig

    camera = _camera_at(db, current_user, camera_id, "manage")
    if not camera:
        raise HTTPException(status_code=404, detail="Camera not found")

    config = (
        db.query(CameraConfig).filter(CameraConfig.camera_id == camera.id).first()
    )
    if not config:
        raise HTTPException(
            status_code=400,
            detail=(
                "Camera has no CameraConfig row yet — provision it first via "
                "POST /cameras/{id}/provision-mediamtx"
            ),
        )

    previous = config.transport_security
    config.transport_security = payload.policy
    config.transport_security_operator_set = True
    db.commit()
    db.refresh(config)

    camera_logger.log_action(
        "camera.transport_security_set",
        message=(
            f"Camera {camera.id} transport_security: {previous} -> "
            f"{payload.policy} (operator override)"
        ),
        user_id=current_user.id,
        camera_id=camera.id,
        extra_data={
            "previous": previous,
            "new": payload.policy,
            "ip": request.client.host if request and request.client else None,
        },
    )

    return {
        "camera_id": camera.id,
        "transport_security": config.transport_security,
        "transport_security_operator_set": config.transport_security_operator_set,
        "previous": previous,
    }


@router.get("/{camera_id}/snapshot")
async def get_camera_snapshot(
    camera_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_live_view),
):
    """One JPEG still of the camera's CURRENT view.

    Backs the App Catalog's geometry editors: an operator draws a
    restricted zone / tripwire directly on what the camera actually
    sees, instead of hand-typing pixel coordinates. Served from the
    same persistent capture pool inference uses (in-memory JPEG, no
    disk round-trip), including the MediaMTX tap-URL resolution and
    stale-JWT self-heal.

    Ownership-checked like every camera read (owner or superuser);
    404 for unknown/unowned, 503 when no frame can be captured (camera
    offline / stream down) — the editor falls back to a plain grid.
    """
    from fastapi.responses import Response

    from services.kai_c_service import get_kai_c_service

    camera = _camera_at(db, current_user, camera_id, "view")
    if not camera:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found"
        )
    if not camera.rtsp_url and not is_publisher(camera):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Camera has no stream URL configured",
        )

    # A webcam has no URL; "" makes the capture read its MediaMTX path.
    rtsp_url, cam_id = camera.rtsp_url or "", int(camera.id)
    # The capture can wait out a 30 s stream timeout; the connection must
    # not sit idle in transaction for it.
    release(db)
    jpeg = await get_kai_c_service().capture_frame_bytes(rtsp_url, cam_id)
    if not jpeg:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not capture a frame (camera offline?)",
        )
    return Response(
        content=jpeg,
        media_type="image/jpeg",
        # Always-fresh: the editor wants the current view, and browsers
        # aggressively cache image GETs otherwise.
        headers={"Cache-Control": "no-store"},
    )


class DescribeIn(BaseModel):
    question: str | None = Field(None, max_length=300)


@router.post("/{camera_id}/describe")
async def describe_camera(
    camera_id: int,
    request: Request,
    body: DescribeIn | None = None,
    db: Session = Depends(get_db),
    # A live frame described is live view in words: live.view, as tokens.
    current_user: User = Depends(require_live_view),
):
    """The camera's current view in words, from a caption or visual-QA
    adapter through KAI-C (services/scene_description.py); with
    ``question``, its answer. ``available: false`` when no such adapter is
    installed or it declined. Audited: a frame went to a model. 429 past a
    few a minute; 503 when no frame can be captured."""
    from types import SimpleNamespace

    from core.database import SessionLocal, release
    from services import scene_description
    from services.camera_scope import can_view_camera

    row = db.query(Camera).filter(Camera.id == camera_id, Camera.deleted_at.is_(None)).first()
    if row is None or not can_view_camera(db, current_user, camera_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found")
    camera = SimpleNamespace(id=row.id, rtsp_url=row.rtsp_url)
    question = ((body.question or "").strip() or None) if body is not None else None
    user_id = current_user.id   # a token's owner: the limit is per person
    # The real client, not the reverse proxy: this row is read after the
    # fact by a person, and every other audit site resolves it the same way.
    ip = get_client_ip(request) or None
    agent = request.headers.get("user-agent")
    # Nothing below needs this session: the frame grab and the model take up
    # to a minute, and a connection must not sit idle in a transaction.
    release(db)
    try:
        result = await scene_description.describe(camera, f"user:{user_id}", question)
    except scene_description.RateLimited:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail="Too many descriptions; try again in a minute",
                            headers={"Retry-After": "60"})
    except scene_description.Busy:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="The image model is busy; try again shortly",
                            headers={"Retry-After": "30"})
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    with SessionLocal() as audit_db:
        write_audit_log(
            audit_db, action="camera.describe", user_id=user_id, entity_type="camera",
            entity_id=camera.id,
            # Not the question or the answer: they may describe people.
            details={"model": result["model"], "task": result["task"],
                     "answered": result["available"], "question": question is not None},
            ip=ip, user_agent=agent,
        )
    return {"camera_id": camera.id, "at": datetime.now(UTC).isoformat(), **result}
