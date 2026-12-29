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
Camera connectivity tracker — turns MediaMTX path ready/not-ready signals into
debounced online/offline transitions.

Signals arrive from two directions:

* **Push** — MediaMTX ``runOnReady``/``runOnNotReady`` hooks hitting
  routers.mediamtx_hooks, which call ``handle_signal()``. Instant, but a hook
  curl can be lost if the backend is briefly down.
* **Pull** — ``reconcile_loop()`` polls ``/v3/paths/list`` as the safety net
  for missed hooks and for restarts of either process (MediaMTX dies without
  firing runOnNotReady; this backend restarts with empty in-memory state).

Committed transitions are published on the in-process event bus
(EVENT_CAMERA_STATUS → the /events/ws WebSocket) and persisted best-effort as
CameraEvent rows (event_type="connection", event_state active=offline /
inactive=restored), mirroring camera_event_manager.

State is in-memory only, like the event bus itself: after a restart the first
reconcile pass re-seeds silently so a reboot never produces an alert storm.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from typing import Any

from core.logging_config import main_logger

# A source that drops and re-attaches within this window never surfaces as a
# transition — flapping cameras must not spam alerts.
OFFLINE_DEBOUNCE_SECONDS = 10.0

RECONCILE_INTERVAL_SECONDS = 30.0

# Delay before the first reconcile pass, so startup provisioning has settled
# and sources have had a chance to connect before we seed baseline state.
RECONCILE_INITIAL_DELAY_SECONDS = 30.0


_NANOS = re.compile(r"(\.\d{6})\d+")


def _parse_ready_time(value: Any) -> datetime | None:
    """Parse MediaMTX's readyTime, or None if it is absent/unusable.

    Go emits nanosecond precision ("...:56.44637033+05:30"); fromisoformat
    accepts at most microseconds, so the fraction is trimmed rather than
    letting the whole timestamp fail to parse.
    """
    if not isinstance(value, str) or not value:
        return None
    trimmed = _NANOS.sub(lambda m: m.group(1), value)
    try:
        parsed = datetime.fromisoformat(trimmed)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


class CameraStatusService:
    def __init__(self) -> None:
        # camera_id -> online? Cameras absent from the map are unknown: their
        # first signal seeds state silently instead of raising an alert.
        self._status: dict[int, bool] = {}
        # camera_id -> when the source most recently came up. Consumers use it
        # as a floor on "should something have been recorded by now?": a
        # segment cannot predate the stream that produced it.
        self._online_since: dict[int, datetime] = {}
        self._pending_offline: dict[int, asyncio.Task] = {}
        self._seeded = False
        self._mediamtx_reachable: bool | None = None

    def is_online(self, camera_id: int) -> bool | None:
        return self._status.get(camera_id)

    def mediamtx_reachable(self) -> bool | None:
        """Whether the last reconcile pass could read MediaMTX's path list.

        None before the first pass, and when MediaMTX's admin API is not
        configured: nothing was asked, so nothing is known. While it is
        False the tracker holds every camera at its last known state (see
        reconcile_once), so a reader of the snapshot should say so.
        """
        return self._mediamtx_reachable

    def online_since(self, camera_ids: list[int]) -> dict[int, datetime | None]:
        """When each camera's source last came up; None if it is not up.

        MediaMTX only indexes a segment once it CLOSES, so for one segment
        duration after a reconnect the newest indexed segment still predates
        the outage. Callers that judge recording health by segment age need
        this floor, or a camera that just came back looks stalled.
        """
        return {cid: self._online_since.get(cid) for cid in camera_ids}

    def snapshot(self, camera_ids: list[int]) -> dict[int, bool | None]:
        """Last-known connectivity for a page of cameras.

        Missing == unknown (None): the process restarted and the first
        reconcile pass has not run yet, or the camera has never been seen.
        Callers must render unknown distinctly from offline — reporting it as
        "offline" would flap the whole fleet red for the first
        RECONCILE_INITIAL_DELAY_SECONDS after every restart.

        Plain dict reads, so this is safe to call from a sync (threadpool)
        request handler. Per-process state, like the event bus and the
        /events/ws ticket store: it assumes a single uvicorn worker.
        """
        return {cid: self._status.get(cid) for cid in camera_ids}

    async def handle_signal(
        self,
        *,
        camera_id: int,
        camera_name: str,
        path: str,
        online: bool,
        reason: str,
        online_since: datetime | None = None,
    ) -> None:
        """Ingest a ready/not-ready signal for a camera's main path.

        ``online_since`` is MediaMTX's own readyTime where the caller has it
        (the reconciler does); hooks fire at the moment of the transition, so
        they leave it None and get ``now``.
        """
        if online:
            pending = self._pending_offline.pop(camera_id, None)
            if pending is not None:
                pending.cancel()
            previous = self._status.get(camera_id)
            self._status[camera_id] = True
            # Only stamp on an actual rise; a repeated ready signal for a
            # source that never dropped must not keep pushing the floor
            # forward and mask a genuinely dead recorder.
            if previous is not True or camera_id not in self._online_since:
                self._online_since[camera_id] = online_since or datetime.now(UTC)
            if previous is False:
                await self._emit(
                    camera_id=camera_id,
                    camera_name=camera_name,
                    path=path,
                    online=True,
                    reason=reason,
                )
            return

        # A camera that just dropped may have had its password changed: find
        # out now, before MediaMTX's retries lock its account.
        _check_login(camera_id)

        if self._status.get(camera_id) is not True:
            # Already offline, or never seen online (e.g. still connecting at
            # boot) — record state, don't alert.
            self._status[camera_id] = False
            self._online_since.pop(camera_id, None)
            return
        if camera_id in self._pending_offline:
            return

        async def _commit() -> None:
            try:
                await asyncio.sleep(OFFLINE_DEBOUNCE_SECONDS)
                self._status[camera_id] = False
                self._online_since.pop(camera_id, None)
                await self._emit(
                    camera_id=camera_id,
                    camera_name=camera_name,
                    path=path,
                    online=False,
                    reason=reason,
                )
            except asyncio.CancelledError:
                pass
            finally:
                self._pending_offline.pop(camera_id, None)

        self._pending_offline[camera_id] = asyncio.create_task(_commit())

    async def _emit(
        self,
        *,
        camera_id: int,
        camera_name: str,
        path: str,
        online: bool,
        reason: str,
    ) -> None:
        from services.event_bus_service import publish_camera_status

        occurred_at = datetime.now(UTC)
        try:
            await publish_camera_status(
                camera_id=camera_id,
                status="online" if online else "offline",
                payload={
                    "path": path,
                    "camera_name": camera_name,
                    "reason": reason,
                    "occurred_at": occurred_at.isoformat(),
                },
            )
        except Exception:
            main_logger.exception("Failed to publish camera_status event")

        # Persist off the event loop: a blocking DB commit here would stall
        # every other async task (the pattern this overhaul removed elsewhere).
        await asyncio.to_thread(self._persist, camera_id, online, occurred_at)
        main_logger.info(
            "Camera %s (%s) is %s [%s]",
            camera_id, camera_name, "online" if online else "offline", reason,
        )

    def _persist(self, camera_id: int, online: bool, occurred_at: datetime) -> None:
        from core.database import SessionLocal
        from models import CameraEvent

        db = SessionLocal()
        try:
            db.add(CameraEvent(
                camera_id=camera_id,
                event_type="connection",
                event_state="inactive" if online else "active",
                description=(
                    "Camera stream restored" if online else "Camera stream offline"
                ),
                occurred_at=occurred_at,
            ))
            db.commit()
        except Exception:
            db.rollback()
            main_logger.exception("Failed to persist camera connection event")
        finally:
            db.close()

    async def reconcile_loop(self) -> None:
        from core.background_tasks import mark_success, register_periodic

        register_periodic("camera-status", RECONCILE_INTERVAL_SECONDS,
                          first_due_s=RECONCILE_INITIAL_DELAY_SECONDS)
        await asyncio.sleep(RECONCILE_INITIAL_DELAY_SECONDS)
        while True:
            try:
                await self.reconcile_once()
                mark_success("camera-status")
            except asyncio.CancelledError:
                raise
            except Exception:
                main_logger.exception("Camera status reconcile pass failed")
            await asyncio.sleep(RECONCILE_INTERVAL_SECONDS)

    async def reconcile_once(self) -> None:
        from core.config import settings
        from core.database import SessionLocal
        from models import Camera
        from services.mediamtx_admin_service import MediaMtxAdminService
        from services.stream_service import _build_stream_name

        result = await MediaMtxAdminService.list_active_paths()
        status = result.get("status")
        self._mediamtx_reachable = None if status == "no_admin_api" else status == "ok"
        if status != "ok":
            # MediaMTX down or restarting. Its view of the world is gone, not
            # the cameras — skipping avoids mass-flapping the fleet offline.
            main_logger.debug(
                "Skipping camera status reconcile: MediaMTX paths/list -> %s",
                status,
            )
            return

        ready_by_path: dict[str, bool] = {}
        ready_at_by_path: dict[str, datetime | None] = {}
        for item in result.get("details", {}).get("items", []):
            name = item.get("name")
            if not name:
                continue
            ready_by_path[name] = bool(item.get("ready")) and (
                int(item.get("bytesReceived") or 0) > 0
            )
            # MediaMTX's own notion of when the source came up. Preferred over
            # "now" because it survives a backend restart: after one, seeding
            # with `now` would claim every long-running stream had only just
            # started and suppress genuine stall reporting for a few minutes.
            ready_at_by_path[name] = _parse_ready_time(item.get("readyTime"))

        db = SessionLocal()
        try:
            cameras: list[Any] = (
                db.query(Camera).filter(Camera.is_active == True).all()  # noqa: E712
            )
            cam_info = [
                (
                    c.id,
                    c.name or f"Camera {c.id}",
                    _build_stream_name(
                        settings.mediamtx_stream_prefix, c.id, c.ip_address
                    ),
                )
                for c in cameras
            ]
        finally:
            db.close()

        seeding = not self._seeded
        for camera_id, camera_name, path in cam_info:
            online = ready_by_path.get(path, False)
            ready_at = ready_at_by_path.get(path)
            if not online:
                # Covers cameras that never came up (no hook fires for them)
                # and a restart of this backend while MediaMTX kept retrying.
                _check_login(camera_id)
            if seeding:
                self._status[camera_id] = online
                if online:
                    self._online_since[camera_id] = ready_at or datetime.now(UTC)
                continue
            if camera_id in self._pending_offline:
                # A hook-driven offline is already debouncing; the pending task
                # owns this camera's transition.
                continue
            if self._status.get(camera_id) == online:
                continue
            await self.handle_signal(
                camera_id=camera_id,
                camera_name=camera_name,
                path=path,
                online=online,
                reason="reconciler",
                online_since=ready_at,
            )
        self._seeded = True
        try:
            from services import rtsp_login_hold

            rtsp_login_hold.retry_due()
        except Exception:  # noqa: BLE001 - never breaks status tracking
            main_logger.exception("RTSP login hold retry pass failed")


def _check_login(camera_id: int) -> None:
    """Probe an offline camera's RTSP login in the background (rate-limited
    there); a refused one gets its MediaMTX paths withheld."""
    try:
        from services import rtsp_login_hold

        rtsp_login_hold.schedule_offline_check(camera_id)
    except Exception:  # noqa: BLE001 - never breaks status tracking
        main_logger.exception("RTSP login check for camera %s failed to start", camera_id)


_service: CameraStatusService | None = None


def get_camera_status_service() -> CameraStatusService:
    global _service
    if _service is None:
        _service = CameraStatusService()
    return _service
