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
MediaMTX Startup Service

This service handles automatic re-provisioning of camera streams when MediaMTX restarts.
It reads all active cameras from the database and provisions them in MediaMTX.

NOTE: All public methods are async — callers must await them.
"""

import asyncio
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session

from core.camera_source import SOURCE_PUBLISHER, is_publisher
from core.config import settings
from core.database import SessionLocal
from core.logging_config import mediamtx_logger
from models import Camera, CameraConfig
from services.mediamtx_admin_service import MediaMtxAdminService
from services.storage_service import get_effective_recordings_base_path
from services.stream_service import _build_stream_name, substream_name
from services.transport_probe_service import TransportPolicyViolation


class MediaMtxStartupService:
    """Service for handling MediaMTX startup and auto-provisioning."""

    @staticmethod
    async def push_path_defaults() -> dict[str, Any]:
        """
        Push the recording path defaults to MediaMTX.
        This ensures MediaMTX uses the user-configured recording path from the database.

        Returns:
            Dict with status and details of the operation
        """
        try:
            with SessionLocal() as db:
                base_path = get_effective_recordings_base_path(db)

            # Build path defaults payload with recording path
            # Use %path to include stream name in path
            record_path = f"{base_path}/%path/%Y-%m-%d/%H/%M-%S-%f"

            payload = {
                "recordPath": record_path,
                "record": True,  # Enable recording by default
            }

            mediamtx_logger.info(
                f"Pushing path defaults to MediaMTX: recordPath={record_path}",
                extra={
                    "action": "mediamtx.startup.push_path_defaults",
                    "record_path": record_path,
                },
            )

            result = await MediaMtxAdminService.pathdefaults_patch(payload)

            if result.get("status") == "ok":
                mediamtx_logger.info(
                    "Successfully pushed path defaults to MediaMTX",
                    extra={"action": "mediamtx.startup.path_defaults_success"},
                )
            else:
                mediamtx_logger.warning(
                    f"Failed to push path defaults: {result}",
                    extra={
                        "action": "mediamtx.startup.path_defaults_failed",
                        "result": result,
                    },
                )

            return result

        except Exception as e:
            mediamtx_logger.error(
                f"Error pushing path defaults: {e!s}",
                extra={"action": "mediamtx.startup.path_defaults_error"},
                exc_info=True,
            )
            return {"status": "error", "message": str(e)}

    @staticmethod
    async def auto_provision_all_cameras(
        delay_seconds: int = 5, max_retries: int = 3, retry_delay: int = 2
    ) -> dict[str, Any]:
        """
        Auto-provision all active cameras with valid configurations.

        Args:
            delay_seconds: Wait before starting provisioning (allows MediaMTX to fully start)
            max_retries: Number of retry attempts for each camera
            retry_delay: Delay between retry attempts
        """
        mediamtx_logger.info(
            f"MediaMTX startup auto-provisioning starting (delay: {delay_seconds}s)",
            extra={"action": "mediamtx.startup.auto_provision_start"},
        )

        # Wait for MediaMTX to be fully ready
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)

        # First, push the global path defaults (recording path) from database
        path_defaults_result = await MediaMtxStartupService.push_path_defaults()

        results = {
            "status": "completed",
            "path_defaults": path_defaults_result,
            "total_cameras": 0,
            "provisioned": 0,
            "failed": 0,
            "skipped": 0,
            # Policy-refused cameras get their own bucket, so "skipped" means
            # "not eligible" not "refused by policy". See V-003.
            "policy_blocked": 0,
            "cameras": [],
        }

        try:
            # Sweep orphaned camera paths before provisioning so a deleted
            # server webcam releases its video device before a replacement starts (#926).
            results["orphans"] = await MediaMtxStartupService.sweep_orphan_paths()

            with SessionLocal() as db:
                # Get all active cameras that have configurations
                cameras = MediaMtxStartupService._get_provisionable_cameras(db)
                results["total_cameras"] = len(cameras)

                mediamtx_logger.info(
                    f"Found {len(cameras)} cameras to provision",
                    extra={
                        "action": "mediamtx.startup.cameras_found",
                        "camera_count": len(cameras),
                    },
                )

                for camera, config in cameras:
                    # Identity-protect the recordings dir before (re)enabling
                    # recording: quarantines a tree this camera does not own
                    # (DB wipe + id reuse) and stamps its identity marker.
                    try:
                        from services.camera_identity import protect_camera_dir

                        await asyncio.to_thread(
                            protect_camera_dir, db, camera, "provision"
                        )
                    except Exception:
                        mediamtx_logger.error(
                            f"Recording-dir identity protection failed for "
                            f"camera {camera.id}",
                            exc_info=True,
                        )
                    camera_result = (
                        await MediaMtxStartupService._provision_camera_with_retry(
                            db, camera, config, max_retries, retry_delay
                        )
                    )
                    results["cameras"].append(camera_result)

                    if camera_result["status"] == "success":
                        results["provisioned"] += 1
                    elif camera_result["status"] == "failed":
                        results["failed"] += 1
                    elif camera_result["status"] == "blocked_by_policy":
                        results["policy_blocked"] += 1
                    else:
                        results["skipped"] += 1

                mediamtx_logger.info(
                    f"Auto-provisioning completed: {results['provisioned']} success, "
                    f"{results['failed']} failed, "
                    f"{results['policy_blocked']} policy_blocked, "
                    f"{results['skipped']} skipped",
                    extra={
                        "action": "mediamtx.startup.auto_provision_complete",
                        "results": results,
                    },
                )

        except Exception as e:
            mediamtx_logger.error(
                f"Error during auto-provisioning: {e!s}",
                extra={"action": "mediamtx.startup.auto_provision_error"},
                exc_info=True,
            )
            results["status"] = "error"
            results["error"] = str(e)

        return results

    @staticmethod
    async def sweep_orphan_paths() -> dict[str, Any]:
        """Delete camera paths MediaMTX still holds that no live camera owns (#926).

        Called before provisioning by both entry points: MediaMTX's startup
        hook and core's own boot loop. The second is the one that finds
        something: MediaMTX forgets its paths when it restarts, but it
        outlives a core restart or update, and a path whose delete failed
        would otherwise keep pulling and recording until MediaMTX itself
        restarted.

        Never raises. If the live cameras cannot be read, nothing is
        deleted: an empty keep-list would take every camera's path down.
        DB sessions are short and closed across the MediaMTX calls, so a
        slow reload cannot hit PostgreSQL's idle_in_transaction timeout.
        """

        def _load_active_names() -> set[str]:
            with SessionLocal() as snap_db:
                return MediaMtxStartupService._active_camera_path_names(snap_db)

        try:
            return await MediaMtxAdminService.delete_orphan_camera_paths(
                _load_active_names(), confirm_keep_names=_load_active_names
            )
        except Exception as exc:
            mediamtx_logger.warning(
                f"Orphan camera path sweep failed: {exc!s}",
                extra={"action": "mediamtx.startup.orphan_sweep_error"},
                exc_info=True,
            )
            return {"deleted": [], "failed": [], "error": str(exc)}

    @staticmethod
    def _active_camera_path_names(db: Session) -> set[str]:
        """Return main and substream path names owned by active, undeleted cameras."""
        prefix = settings.mediamtx_stream_prefix
        rows = (
            db.query(Camera.id, Camera.ip_address)
            # NULL is_active reads as active, matching the cameras list query.
            .filter(Camera.is_active.isnot(False))
            .filter(Camera.deleted_at.is_(None))
            .all()
        )
        names: set[str] = set()
        for camera_id, camera_ip in rows:
            main = _build_stream_name(prefix, camera_id, camera_ip)
            names.add(main)
            names.add(substream_name(main))
        return names

    @staticmethod
    def _get_provisionable_cameras(
        db: Session,
    ) -> list[tuple[Camera, CameraConfig | None]]:
        """Get all active cameras that can be provisioned."""
        query = (
            db.query(Camera, CameraConfig)
            .outerjoin(CameraConfig, Camera.id == CameraConfig.camera_id)
            .filter(Camera.is_active == True)
            .filter(Camera.deleted_at.is_(None))
            .filter(
                or_(
                    (Camera.rtsp_url.isnot(None)) & (Camera.rtsp_url != ""),
                    # A webcam has no URL; its path still has to exist for
                    # anything to publish into it.
                    Camera.source_type == SOURCE_PUBLISHER,
                )
            )
        )

        cameras = []
        for camera, config in query.all():
            # Skip cameras without basic info
            if not camera.rtsp_url and not is_publisher(camera):
                continue

            cameras.append((camera, config))

        return cameras

    @staticmethod
    async def _provision_camera_with_retry(
        db: Session,
        camera: Camera,
        config: CameraConfig | None,
        max_retries: int,
        retry_delay: int,
    ) -> dict[str, Any]:
        """Provision a single camera with retry logic."""
        camera_result = {
            "camera_id": camera.id,
            "camera_name": camera.name,
            "status": "unknown",
            "attempts": 0,
            "error": None,
            "mediamtx_response": None,
        }

        for attempt in range(max_retries):
            camera_result["attempts"] = attempt + 1

            try:
                # Build configuration for provisioning (pass db for effective path lookup)
                provision_config = MediaMtxStartupService.build_provision_config(
                    camera, config, db
                )

                # Thread the stored transport_security policy through to
                # provision_path so an rtsps_required camera with a plaintext
                # URL is refused at startup. config=None (no CameraConfig yet)
                # passes None so the gate skips. See V-003.
                if config is None:
                    # A camera with an RTSP URL but no CameraConfig is a data
                    # anomaly: proceed (operator may be mid-migration) but warn.
                    mediamtx_logger.warning(
                        f"Camera {camera.id} ({camera.name}) has no "
                        f"CameraConfig at auto-provision time — policy "
                        f"gate will skip. Consider re-probing.",
                        extra={
                            "action": "mediamtx.startup.camera_missing_config",
                            "camera_id": camera.id,
                            "camera_name": camera.name,
                        },
                    )
                transport_policy = (
                    config.transport_security if config is not None else None
                )

                # Attempt provisioning. upsert, not add: an existing path must
                # be REPLACED with the current config, not left alone. Plain
                # `add` answers "path already exists" for every camera that is
                # already streaming, which used to be counted as success below
                # — so this loop (and the MediaMTX runOnInit hook that drives
                # it) could never correct a camera whose URL had changed.
                result = await MediaMtxAdminService.upsert_path(
                    camera.id,
                    camera.ip_address,
                    provision_config,
                    transport_security=transport_policy,
                )

                camera_result["mediamtx_response"] = result

                if result.get("status") == "ok":
                    camera_result["status"] = "success"

                    # Update camera status and last provisioned time
                    camera.status = "provisioned"
                    if config:
                        config.last_provisioned_at = (
                            db.query(Camera)
                            .filter(Camera.id == camera.id)
                            .first()
                            .updated_at
                        )

                    db.commit()

                    mediamtx_logger.info(
                        f"Auto-provisioned camera {camera.id} ({camera.name})",
                        extra={
                            "action": "mediamtx.startup.camera_provisioned",
                            "camera_id": camera.id,
                            "camera_name": camera.name,
                            "attempt": attempt + 1,
                        },
                    )
                    break

                else:
                    # NB: "path already exists" is NOT handled here any more.
                    # upsert_path resolves that conflict by replacing the path
                    # in place, so it can only reach this branch as a genuine
                    # failure (the replace itself failed). Treating it as
                    # success — which this code used to do — is exactly what
                    # made an edited RTSP URL never reach MediaMTX: the path
                    # existed, so the new config was reported as applied and
                    # silently dropped. Retry it like any other error.
                    error_msg = str(
                        result.get("details", {}).get("error", "")
                    ).lower()
                    if "already exists" in error_msg:
                        mediamtx_logger.warning(
                            f"Camera {camera.id} ({camera.name}) still reports "
                            "'already exists' after an upsert — the replace "
                            "leg failed or MediaMTX reworded its error",
                            extra={
                                "action": "mediamtx.startup.upsert_conflict_unresolved",
                                "camera_id": camera.id,
                                "camera_name": camera.name,
                            },
                        )
                    camera_result["error"] = result.get("details", {}).get(
                        "error", "Unknown error"
                    )

                    if attempt < max_retries - 1:
                        mediamtx_logger.warning(
                            f"Camera {camera.id} provisioning failed, retrying (attempt {attempt + 1}/{max_retries})",
                            extra={
                                "action": "mediamtx.startup.camera_retry",
                                "camera_id": camera.id,
                                "attempt": attempt + 1,
                                "error": camera_result["error"],
                            },
                        )
                        await asyncio.sleep(retry_delay)
                    else:
                        camera_result["status"] = "failed"
                        camera.status = "provision_failed"
                        db.commit()

                        mediamtx_logger.error(
                            f"Camera {camera.id} provisioning failed after {max_retries} attempts",
                            extra={
                                "action": "mediamtx.startup.camera_failed",
                                "camera_id": camera.id,
                                "camera_name": camera.name,
                                "error": camera_result["error"],
                            },
                        )

            except TransportPolicyViolation as e:
                # A policy violation is deterministic — retrying won't help.
                # Mark the camera with a distinct status and stop retrying so
                # the operator can find blocked cameras by status. See V-003.
                camera_result["error"] = str(e)
                camera_result["status"] = "blocked_by_policy"
                camera.status = "policy_blocked"
                db.commit()
                mediamtx_logger.log_action(
                    "mediamtx.startup.camera_policy_blocked",
                    camera_id=camera.id,
                    message=(
                        f"Camera {camera.id} ({camera.name}) refused at "
                        f"startup: policy={e.policy} url_scheme={e.scheme}"
                    ),
                    extra_data={
                        "camera_id": camera.id,
                        "camera_name": camera.name,
                        "policy": e.policy,
                        "url_scheme": e.scheme,
                    },
                )
                break

            except Exception as e:
                camera_result["error"] = str(e)

                if attempt < max_retries - 1:
                    mediamtx_logger.warning(
                        f"Camera {camera.id} provisioning exception, retrying (attempt {attempt + 1}/{max_retries}): {e!s}",
                        extra={
                            "action": "mediamtx.startup.camera_exception_retry",
                            "camera_id": camera.id,
                            "attempt": attempt + 1,
                            "error": str(e),
                        },
                    )
                    await asyncio.sleep(retry_delay)
                else:
                    camera_result["status"] = "failed"
                    camera.status = "provision_failed"
                    db.commit()

                    mediamtx_logger.error(
                        f"Camera {camera.id} provisioning exception after {max_retries} attempts: {e!s}",
                        extra={
                            "action": "mediamtx.startup.camera_exception_failed",
                            "camera_id": camera.id,
                            "camera_name": camera.name,
                            "error": str(e),
                        },
                        exc_info=True,
                    )

        return camera_result

    @staticmethod
    def boot_path_config(camera: Camera, config: CameraConfig) -> dict[str, Any]:
        """The path config core's own boot loop (``main.py``) upserts for
        every active camera when it starts.

        A webcam also gets what its kind needs from
        ``local_webcams.provisioning_for``: the capture command for one
        MediaMTX serves itself, and the sub path for one whose ffmpeg also
        publishes ``<path>-sub``. This loop used to leave both out, so every
        core restart replaced a Linux webcam's path without its capture
        command and never created a host-agent webcam's sub (#900).
        """
        payload: dict[str, Any] = {
            # The camera row wins over the config row. config.source_url
            # is a snapshot taken when the camera was first provisioned;
            # reading it here is what used to revert an edited RTSP URL on
            # every restart. Keeping it as the fallback lets this loop
            # self-heal rows that drifted before the edit path started
            # syncing it — no migration.
            "source_url": camera.rtsp_url or config.source_url,
            # A webcam's path waits for a publisher.
            "source_type": camera.source_type,
            # Without this key _provision_substream falls back to deriving
            # the sub URL from vendor convention, silently discarding an
            # operator-stored one on every restart.
            "substream_url": camera.substream_url,
            "rtsp_transport": config.rtsp_transport,
            "recording_enabled": config.recording_enabled,
            "recording_path": config.recording_path,
            "recording_segment_seconds": config.recording_segment_seconds,
        }
        if is_publisher(camera):
            from services.local_webcams import provisioning_for
            payload.update(provisioning_for(camera))
        return payload

    @staticmethod
    def build_provision_config(
        camera: Camera, config: CameraConfig | None, db: Session = None
    ) -> dict[str, Any]:
        """Build provisioning configuration for a camera.

        Public because the camera-edit route builds the same payload against an
        uncommitted, in-request session (it must provision BEFORE it commits, so
        a MediaMTX refusal can roll the edit back) and therefore cannot go
        through ``provision_camera_by_id``, which opens a session of its own.
        Reads live off the Camera row, so it always carries the freshest URLs.
        """
        if is_publisher(camera):
            # A webcam: the path waits for a publisher (see _map_conf) — or,
            # for a USB webcam MediaMTX serves itself, runs the capture.
            from services.local_webcams import provisioning_for
            provision_config: dict[str, Any] = {"source_type": SOURCE_PUBLISHER,
                                                **provisioning_for(camera)}
        else:
            provision_config = {
                "source_url": camera.rtsp_url,
                "substream_url": camera.substream_url,
                "rtsp_transport": "tcp",  # Default transport
            }

        if config:
            # Use configuration values if available
            if config.rtsp_transport:
                provision_config["rtsp_transport"] = config.rtsp_transport

            # Recording configuration
            if config.recording_enabled:
                # Use user's custom path or effective base path from database/settings
                if config.recording_path:
                    recording_path = config.recording_path
                else:
                    # %path (NOT a literal cam-<id>): a literal camera dir made
                    # _normalize_record_path append the missing %path AFTER the
                    # timestamp, nesting every clip in its own directory with a
                    # name the timeline parser can't read.
                    from services.recording_paths import NEW_LAYOUT_RECORD_PATH

                    base_path = get_effective_recordings_base_path(db)
                    recording_path = f"{base_path}/{NEW_LAYOUT_RECORD_PATH}"
                provision_config["recording"] = {
                    "enabled": True,
                    "path": recording_path,
                    "segment_seconds": config.recording_segment_seconds
                    or settings.recording_segment_seconds,
                }
            elif config.recording_enabled is False:
                # Explicitly disabled - set recording to False
                provision_config["recording"] = {"enabled": False}
            # If recording_enabled is None, don't set recording - inherit from pathDefaults
        # No config at all - don't set recording, inherit from pathDefaults (which has record: True)

        return provision_config

    @staticmethod
    def get_startup_status() -> dict[str, Any]:
        """Get status of cameras and their provisioning state."""
        with SessionLocal() as db:
            cameras = MediaMtxStartupService._get_provisionable_cameras(db)

            status = {"total_cameras": len(cameras), "by_status": {}, "cameras": []}

            for camera, config in cameras:
                camera_info = {
                    "id": camera.id,
                    "name": camera.name,
                    "ip_address": camera.ip_address,
                    "status": camera.status,
                    "rtsp_url": camera.rtsp_url,
                    "has_config": config is not None,
                    "last_provisioned": config.last_provisioned_at.isoformat()
                    if config and config.last_provisioned_at
                    else None,
                }

                status["cameras"].append(camera_info)

                # Count by status
                camera_status = camera.status or "unknown"
                status["by_status"][camera_status] = (
                    status["by_status"].get(camera_status, 0) + 1
                )

            return status

    @staticmethod
    async def provision_camera_by_id(
        camera_id: int, force: bool = False
    ) -> dict[str, Any]:
        """Provision a specific camera by ID."""
        with SessionLocal() as db:
            camera = (
                db.query(Camera)
                .filter(
                    Camera.id == camera_id,
                    Camera.is_active == True,
                    Camera.deleted_at.is_(None),
                )
                .first()
            )

            if not camera:
                return {"status": "error", "error": "Camera not found or inactive"}

            if not camera.rtsp_url and not is_publisher(camera):
                return {"status": "error", "error": "Camera has no RTSP URL configured"}

            config = (
                db.query(CameraConfig)
                .filter(CameraConfig.camera_id == camera_id)
                .first()
            )

            return await MediaMtxStartupService._provision_camera_with_retry(
                db, camera, config, max_retries=3, retry_delay=1
            )
