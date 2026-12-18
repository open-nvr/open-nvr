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
MediaMTX admin control router.

Provides superuser-only control API passthrough for:
- Global configuration (get/patch)
- Path defaults (get/patch)
- Per-path configuration (CRUD)
- Recording control (enable/disable/status)
- Stream pushing and auto-provisioning
"""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from core.auth import get_current_active_user, get_current_admin
from core.config import settings
from core.database import get_db
from models import Camera, User

# Import hook token verification (shared with mediamtx_hooks router)
from routers.mediamtx_hooks import _verify_hook_token
from services.mediamtx_admin_service import (
    MediaMtxAdminService,
    _pathdefaults_patch_failure,
)
from services.mediamtx_config_service import MediaMtxConfigService
from services.owner import is_admin as _is_admin
from services.storage_service import get_effective_recordings_base_path

mediamtx_logger = logging.getLogger("opennvr.mediamtx")

router = APIRouter(
    prefix="/mediamtx", tags=["mediamtx", "control-api"]
)  # mounted at /api/v1


def get_current_admin_on_camera(camera_id: int, db: Session = Depends(get_db),
                     current_user=Depends(get_current_admin)):
    """An administrator acting on one camera's stream or recordings: full
    access does not add cameras (D5), so the camera must be one it manages.
    The system administrator manages every camera."""
    from services.camera_scope import manageable_camera_ids

    scope = manageable_camera_ids(db, current_user)
    if scope is not None and camera_id not in scope:
        raise HTTPException(status_code=403, detail="You can only do this on cameras you manage.")
    return current_user


# ---- Simple health endpoint (any signed-in user; details are superuser) ----
@router.get("/health")
async def mediamtx_health(
    current_user: User = Depends(get_current_active_user),
):
    """Lightweight health check for MediaMTX Admin API.

    Returns { status: "ok"|"down", admin_api?: str | None, http_status?: int }

    AUTHENTICATION, added after a coordinated disclosure (S9S Security
    Research, 2026): this was the one endpoint in the router with no
    dependency at all, and no middleware covers it, so it answered
    anonymously — publishing ``mediamtx_admin_api``, the internal admin
    URL, and raw exception text to anyone who asked.

    It stays open to any signed-in user rather than superusers because
    the UI shows a health dot to everyone; the ADDRESS and the error
    detail are the parts that are privileged, so those are returned only
    to a superuser. Everyone else gets the up/down they need.
    """
    detailed = _is_admin(current_user)
    try:
        if not MediaMtxAdminService.is_configured():
            return {
                "status": "down",
                "admin_api": settings.mediamtx_admin_api,
                "reason": "no_admin_api",
            }
        # Use global_get as a cheap probe
        res = await MediaMtxAdminService.global_get()
        healthy = (res or {}).get("status") == "ok" and (res or {}).get(
            "http_status"
        ) in (200, 201)
        out: dict = {"status": "ok" if healthy else "down"}
        if detailed:
            out["admin_api"] = settings.mediamtx_admin_api
        if "http_status" in res:
            out["http_status"] = res["http_status"]
        return out
    except Exception as e:
        # The exception text can name internal hosts and ports; it goes to
        # the log unconditionally and to the caller only if privileged.
        mediamtx_logger.warning("mediamtx health probe failed: %s", e)
        out = {"status": "down"}
        if detailed:
            out["admin_api"] = settings.mediamtx_admin_api
            out["error"] = str(e)
        return out


# ---- Control API passthrough (superuser) ----


@router.get("/admin/global")
async def mtx_global_get(
    current_user=Depends(get_current_admin),
):
    return await MediaMtxAdminService.global_get()


@router.patch("/admin/global")
async def mtx_global_patch(
    payload: dict[str, Any],
    current_user=Depends(get_current_admin),
):
    return await MediaMtxAdminService.global_patch(payload)


@router.get("/admin/pathdefaults")
async def mtx_pathdefaults_get(
    current_user=Depends(get_current_admin),
):
    return await MediaMtxAdminService.pathdefaults_get()


@router.patch("/admin/pathdefaults")
async def mtx_pathdefaults_patch(
    payload: dict[str, Any],
    current_user=Depends(get_current_admin),
):
    try:
        result = await MediaMtxAdminService.pathdefaults_patch(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if result.get("validation_error"):
        raise HTTPException(status_code=422, detail=result.get("message", "Invalid path defaults"))
    failure = _pathdefaults_patch_failure(result)
    if failure:
        status_code, message = failure
        raise HTTPException(status_code=status_code, detail=message)
    return result


@router.patch("/admin/paths/{camera_id}")
async def mtx_paths_patch(
    camera_id: int,
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin_on_camera),
):
    cam = db.query(Camera).filter(Camera.id == camera_id).first()
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found")

    # If the payload changes the camera's ingest source URL, the per-camera
    # transport policy applies here too (admin/debug surface). See V-003.
    from models import CameraConfig
    from services.transport_probe_service import TransportPolicyViolation

    cfg = (
        db.query(CameraConfig).filter(CameraConfig.camera_id == cam.id).first()
    )
    policy = cfg.transport_security if cfg is not None else None

    try:
        return await MediaMtxAdminService.patch_path(
            camera_id, cam.ip_address, payload, transport_security=policy
        )
    except TransportPolicyViolation as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/admin/paths/list")
async def mtx_paths_list(
    current_user=Depends(get_current_admin),
):
    """List all active paths/streams."""
    return await MediaMtxAdminService.list_active_paths()


@router.get("/admin/paths/{camera_id}")
async def mtx_paths_get(
    camera_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin_on_camera),
):
    """Get active path information for a camera."""
    cam = db.query(Camera).filter(Camera.id == camera_id).first()
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found")
    return await MediaMtxAdminService.get_active_path(camera_id, cam.ip_address)


@router.post("/admin/streams/push/{camera_id}")
async def push_rtsp_stream(
    camera_id: int,
    rtsp_url: str,
    enable_recording: bool = False,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin_on_camera),
):
    """Push RTSP stream to MediaMTX.

    NVR policy: recording is mandatory, so ``enable_recording`` is forced on
    here regardless of the query param — a `curl` cannot provision a camera
    without recording. Enforced at the HTTP entry point (not in the shared
    service, which stays policy-neutral and DB-free for unit tests).
    """
    enable_recording = True  # NVR: recording can't be opted out of
    cam = db.query(Camera).filter(Camera.id == camera_id).first()
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found")

    # Respect the camera's stored transport policy even on this admin/debug
    # surface, so a privileged user can't re-introduce plaintext for an
    # rtsps_required camera. cfg=None (un-provisioned) skips the gate. See V-003.
    from models import CameraConfig
    from services.transport_probe_service import TransportPolicyViolation

    cfg = (
        db.query(CameraConfig).filter(CameraConfig.camera_id == cam.id).first()
    )
    policy = cfg.transport_security if cfg is not None else None

    try:
        return await MediaMtxAdminService.push_rtsp_stream(
            camera_id,
            cam.ip_address,
            rtsp_url,
            enable_recording,
            transport_security=policy,
        )
    except TransportPolicyViolation as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/admin/recordings/list")
async def mtx_recordings_list(
    camera_id: int | None = None,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin),
):
    """List all recordings or for a specific camera."""
    from services.camera_scope import manageable_camera_ids

    scope = manageable_camera_ids(db, current_user)
    if scope is not None and (not camera_id or camera_id not in scope):
        # Full access does not add cameras (D5): one managed camera at a time.
        raise HTTPException(status_code=403, detail="You can only do this on cameras you manage.")
    camera_ip = None
    if camera_id:
        cam = db.query(Camera).filter(Camera.id == camera_id).first()
        if not cam:
            raise HTTPException(status_code=404, detail="Camera not found")
        camera_ip = cam.ip_address

    return await MediaMtxAdminService.list_recordings(camera_id, camera_ip)


@router.get("/admin/recordings/{camera_id}/{segment}")
async def mtx_recording_get(
    camera_id: int,
    segment: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin_on_camera),
):
    """Get recording segment information."""
    cam = db.query(Camera).filter(Camera.id == camera_id).first()
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found")

    return await MediaMtxAdminService.get_recording_segment(
        camera_id, cam.ip_address, segment
    )


@router.delete("/admin/recordings/{camera_id}/{segment}")
async def mtx_recording_delete(
    camera_id: int,
    segment: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin_on_camera),
):
    """Delete a recording segment (with a second person's approval when the
    site's two-person policy covers deletion, RBAC P6-5)."""
    cam = db.query(Camera).filter(Camera.id == camera_id).first()
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found")
    from routers.footage_requests import raise_for
    from services import footage_approval

    try:
        footage_approval.gate(db, current_user, "delete_segment", camera_id, {"segment": segment}, request=request)
    except (footage_approval.ApprovalNeededError, footage_approval.ApprovalRefusedError) as e:
        raise_for(e)

    return await MediaMtxAdminService.delete_recording_segment(
        camera_id, cam.ip_address, segment
    )


@router.post("/admin/recordings/enable/{camera_id}")
async def enable_recording(
    camera_id: int,
    duration: str | None = None,
    part_duration: str | None = "1s",
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin_on_camera),
):
    """Enable recording for a camera stream with configurable duration.

    `duration` is the segment length (`recordSegmentDuration`) — when a new
    recording file is started. Defaults to the configured
    RECORDING_SEGMENT_SECONDS (single source of truth).

    `part_duration` is the fMP4 part length (`recordPartDuration`) — the
    flush/seek granularity *inside* each file. Defaults to `1s` to match the
    mediamtx*.yml configs and favour low-latency playback.
    """
    cam = db.query(Camera).filter(Camera.id == camera_id).first()
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found")

    # Default the segment length to the configured RECORDING_SEGMENT_SECONDS
    # instead of a hardcoded value — single source of truth.
    if duration is None:
        duration = f"{settings.recording_segment_seconds}s"

    # Use effective path from database (user setting) or settings fallback
    base_path = get_effective_recordings_base_path(db)

    # Create recording configuration payload. %path (not a literal cam-<id>)
    # so the layout matches pathDefaults exactly — see recording_paths.py.
    from services.recording_paths import NEW_LAYOUT_RECORD_PATH

    recording_config = {
        "record": True,
        "recordPath": f"{base_path}/{NEW_LAYOUT_RECORD_PATH}",
        # fmp4, NOT progressive mp4: the byte-range playback path indexes
        # moof/mdat fragments — a progressive file silently degrades every
        # clip to the MediaMTX proxy fallback.
        "recordFormat": "fmp4",
        "recordPartDuration": part_duration,
        "recordSegmentDuration": duration,
        "recordDeleteAfter": "0s",  # backend owns retention (retention_service)
    }

    return await MediaMtxAdminService.patch_path(
        camera_id, cam.ip_address, recording_config
    )


@router.post("/admin/recordings/disable/{camera_id}")
async def disable_recording(
    camera_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin_on_camera),
):
    """Disable recording for a camera stream."""
    cam = db.query(Camera).filter(Camera.id == camera_id).first()
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found")

    # Disable recording
    recording_config = {"record": False}

    return await MediaMtxAdminService.patch_path(
        camera_id, cam.ip_address, recording_config
    )


@router.get("/admin/recordings/status/{camera_id}")
async def get_recording_status(
    camera_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin_on_camera),
):
    """Get current recording status for a camera."""
    cam = db.query(Camera).filter(Camera.id == camera_id).first()
    if not cam:
        raise HTTPException(status_code=404, detail="Camera not found")

    path_info = await MediaMtxAdminService.get_active_path(camera_id, cam.ip_address)

    # Extract recording status from path configuration
    if path_info and "conf" in path_info:
        conf = path_info["conf"]
        return {
            "camera_id": camera_id,
            "recording_enabled": conf.get("record", False),
            "record_path": conf.get("recordPath"),
            "record_format": conf.get("recordFormat", "mp4"),
            "part_duration": conf.get("recordPartDuration", "1s"),
            "segment_duration": conf.get(
                "recordSegmentDuration", f"{settings.recording_segment_seconds}s"
            ),
            "delete_after": conf.get("recordDeleteAfter", "168h"),
        }

    return {
        "camera_id": camera_id,
        "recording_enabled": False,
        "message": "Stream not active or configuration not available",
    }


@router.get("/setup")
async def get_mediamtx_setup(
    request: Request,
    current_user=Depends(get_current_admin),
):
    """Get MediaMTX setup instructions and configuration."""
    base_url = f"{request.url.scheme}://{request.url.netloc}"
    return MediaMtxConfigService.get_setup_instructions(base_url)


# ---- Startup and Auto-Provisioning ----


@router.get("/startup/hook")
async def mediamtx_startup_hook(
    request: Request,
    delay: int = Query(
        default=5, description="Delay in seconds before starting auto-provisioning"
    ),
):
    """
    MediaMTX startup hook endpoint.
    Called by MediaMTX runOnInit hook when server starts.
    Triggers automatic re-provisioning of all cameras from database.
    """
    if not _verify_hook_token(request):
        raise HTTPException(status_code=401, detail="Invalid token")

    import asyncio

    from services.mediamtx_startup_service import MediaMtxStartupService

    # Run auto-provisioning in background to not block MediaMTX startup
    async def run_auto_provision():
        try:
            result = await MediaMtxStartupService.auto_provision_all_cameras(
                delay_seconds=delay
            )
            mediamtx_logger.info(
                f"MediaMTX startup auto-provisioning completed: {result}"
            )
        except Exception as e:
            mediamtx_logger.error(f"MediaMTX startup auto-provisioning failed: {e}")
        # Re-apply the admin's stored STUN/TURN so a restarted MediaMTX uses the
        # same ICE servers as the browser (not just the compile-time default).
        try:
            from routers.webrtc import _apply_stored_ice_to_mediamtx

            await _apply_stored_ice_to_mediamtx()
        except Exception as e:
            mediamtx_logger.warning(f"Could not apply stored WebRTC ICE servers: {e}")
        # Re-advertise the ICE host addresses. MediaMTX gathers only its own
        # container interfaces (127.0.0.1 + the Docker bridge), neither of
        # which a LAN browser can route to, so without this every WHEP session
        # dies on a 10s ICE timeout and the UI silently falls back to HLS.
        # Doing it here — on every MediaMTX start — is what makes it survive a
        # `docker compose up -d` that recreates the container with an empty
        # MTX_WEBRTCADDITIONALHOSTS.
        try:
            from core.database import SessionLocal
            from services.webrtc_ice_host_service import WebRTCIceHostService

            with SessionLocal() as db:
                await WebRTCIceHostService.apply_to_mediamtx(db)
        except Exception as e:
            mediamtx_logger.warning(f"Could not apply WebRTC ICE hosts: {e}")

    # Start background task
    asyncio.create_task(run_auto_provision())

    return {
        "status": "accepted",
        "message": "Auto-provisioning started in background",
        "delay_seconds": delay,
    }


@router.post("/startup/provision-all")
async def provision_all_cameras(
    delay_seconds: int = 0,
    max_retries: int = 3,
    retry_delay: int = 2,
    current_user=Depends(get_current_admin),
):
    """Manually trigger auto-provisioning of all cameras."""
    from services.mediamtx_startup_service import MediaMtxStartupService

    result = await MediaMtxStartupService.auto_provision_all_cameras(
        delay_seconds=delay_seconds, max_retries=max_retries, retry_delay=retry_delay
    )

    return result


@router.post("/startup/provision-camera/{camera_id}")
async def provision_single_camera(
    camera_id: int,
    force: bool = False,
    current_user=Depends(get_current_admin_on_camera),
):
    """Manually provision a specific camera."""
    from services.mediamtx_startup_service import MediaMtxStartupService

    result = await MediaMtxStartupService.provision_camera_by_id(camera_id, force=force)
    return result


@router.get("/startup/status")
async def get_startup_status(
    current_user=Depends(get_current_admin),
):
    """Get status of all cameras and their provisioning state."""
    from services.mediamtx_startup_service import MediaMtxStartupService

    return MediaMtxStartupService.get_startup_status()


@router.post("/startup/push-path-defaults")
async def push_path_defaults(
    current_user=Depends(get_current_admin),
):
    """
    Manually push the recording path defaults to MediaMTX.
    This is useful when recording path is changed via UI and you want to apply it
    without restarting MediaMTX or the application server.
    """
    from services.mediamtx_startup_service import MediaMtxStartupService

    result = await MediaMtxStartupService.push_path_defaults()
    return result
