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
System control endpoints (shutdown/reboot).

Guarded by superuser. In debug mode, actions are NO-OP for safety and only log/acknowledge.
"""

import json
import platform
import subprocess
import time
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.auth import get_current_active_user, get_current_admin
from core.config import settings
from core.database import get_db
from core.policy import current_posture
from models import Camera, CameraEvent, SecuritySetting, SystemEvent
from routers.internal_camera_agent import _platform_only, _require_internal_key
from schemas import SystemMonitoringSettings
from services.owner import actor_label as _actor_label

router = APIRouter(prefix="/system", tags=["system"])  # mounted at /api/v1

# Process start, for /system/info uptime.
_STARTED_MONOTONIC = time.monotonic()


@router.get("/info")
async def get_system_info(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_active_user),
):
    """Identity and capabilities of this OpenNVR site, for API clients.

    The Home Assistant integration keys its config entry on ``site_id``
    (stable across URL changes), checks ``contract_version`` before it
    starts, and feature-detects on ``features``. ``latest_version`` is null
    unless the operator opted in with UPDATE_CHECK.
    """
    from core.contract import CONTRACT_VERSION, FEATURES
    from services import site_settings
    from services.api_tokens import PASSTHROUGH_ALLOWLIST, describe_caller
    from services.update_check import latest_version

    return {
        "site_id": site_settings.get_site_id(db),
        "name": site_settings.get_site_name(db),
        "version": _server_version(),
        "contract_version": CONTRACT_VERSION,
        "features": list(FEATURES),
        "recording_pause_enabled": site_settings.recording_pause_enabled(db),
        "uptime_s": int(time.monotonic() - _STARTED_MONOTONIC),
        "latest_version": await latest_version(),
        "caller": describe_caller(db, current_user),
        # Clients compare it with their own clock: signed media and token
        # expiry are judged by the server's.
        "server_time": datetime.now(UTC).isoformat(),
        # Whether that clock is NTP-synchronised, and its last step (#1023):
        # recording times, MFA codes and certificates all depend on it.
        "clock": _clock_status(),
        "network": _network_facts(db),
        # Read-only paths an integration may relay for a dashboard card.
        "passthrough_allowlist": list(PASSTHROUGH_ALLOWLIST),
        # Home Assistant MQTT discovery is publishing (HA-402): the native
        # integration warns, since running both duplicates every entity.
        "mqtt_discovery": _mqtt_discovery_active(),
        # The deprecated home-assistant-relay app is installed and on: it
        # publishes its own alert entities, so the native integration warns
        # (running both shows every alert twice).
        "relay_installed": _relay_installed(db),
    }


def _server_version() -> str:
    try:
        from main import __version__  # noqa: PLC0415
    except Exception:  # noqa: BLE001 — tests import the router alone
        return "unknown"
    return __version__


def _clock_status() -> dict:
    try:
        from services.clock_jump import clock_status

        return clock_status()
    except Exception:  # never fail /system/info over it
        return {"synchronized": None, "last_jump": None}


def _relay_installed(db) -> bool:
    try:
        from models import InstalledApp
        row = db.query(InstalledApp).filter(InstalledApp.id == "home-assistant-relay").first()
        return bool(row is not None and row.enabled)
    except Exception:  # noqa: BLE001
        return False


def _mqtt_discovery_active() -> bool:
    try:
        from services.ha_mqtt_discovery import manager
    except Exception:  # noqa: BLE001 - aiomqtt missing: not active
        return False
    return manager.active()


def _network_facts(db: Session) -> dict:
    """What a client on another machine can reach (docs/HOME_ASSISTANT.md):
    whether MediaMTX advertises any WebRTC ICE host (the admin's public
    address, the STUN-discovered IP or the LAN seed), and whether RTSPS is
    published beyond loopback. Booleans only."""
    import ipaddress
    from urllib.parse import urlsplit

    from services.webrtc_ice_host_service import WebRTCIceHostService

    try:
        ice = bool(WebRTCIceHostService.resolve(db))
    except Exception:  # noqa: BLE001 - a fact we can't read is not a fact
        ice = None
    host = urlsplit(settings.mediamtx_external_rtsps_url or "").hostname or ""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host in ("", "localhost")
    return {"webrtc_ice_hosts": ice, "rtsps_exposed": not loopback}


@router.get("/posture")
async def get_security_posture(current_user=Depends(get_current_active_user)):
    """Expose the active offline-first policy so the UI can show a
    deployment-mode badge and the operator can confirm the sovereignty profile.
    See V-009 / V-022.

    Read-only and authenticated-user-scope (not just superuser) — operators
    monitoring the system should be able to see this without admin rights.
    Mirrors the boot-time audit entry written by core.policy.audit_boot_posture.
    """
    return current_posture()


@router.get("/metrics")
def get_system_metrics(
    db: Session = Depends(get_db),
    principal=Depends(_require_internal_key),
):
    """Prometheus exposition for the NVR itself: host resources, camera
    connectivity and recording health, footage, open alerts
    (services/nvr_metrics.py, docs/OBSERVABILITY.md).

    Site key, like /search/metrics: these are numbers about the whole
    deployment, not about the caller's cameras, and a scraper is a
    platform component rather than a person. A plain ``def`` because the
    scrape reads the database: FastAPI runs it in the threadpool, off the
    event loop.
    """
    _platform_only(principal)
    from services import nvr_metrics

    body = nvr_metrics.render(
        db,
        version=_server_version(),
        uptime_seconds=time.monotonic() - _STARTED_MONOTONIC,
    )
    return Response(content=body, media_type="text/plain; version=0.0.4")


# =============================================================================
# Host resource monitoring (see services/system_monitor_service.py)
# =============================================================================


@router.get("/hardware")
async def get_system_hardware(
    current_user=Depends(get_current_active_user),
):
    """What this box has, as the catalog's fit badge sees it: cores after
    the cgroup quota, RAM, the accelerator from DETECT_HWACCEL. Advisory
    (services/hardware_profile): the same detect-recommend-never-gate
    rule as the installer."""
    from services.hardware_profile import host_profile

    return host_profile().as_dict()


@router.get("/resources")
async def get_system_resources(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_active_user),
):
    """Latest host resource sample (CPU / memory / recordings-volume disk)
    plus active alerts and the effective thresholds. Active-user scope: this
    powers the dashboard health card, same rationale as /posture."""
    from services.system_monitor_service import (
        get_system_monitor,
        load_monitoring_settings,
    )

    out = get_system_monitor().snapshot(load_monitoring_settings(db))
    # Disk rotation (retention_service): on while core deletes the oldest
    # recordings to keep its headroom. The dashboard says so, with the
    # effective retention, instead of a bare "Degraded".
    try:
        from models import SystemEvent
        from services.retention_service import ROTATION_EVENT

        row = (
            db.query(SystemEvent)
            .filter(SystemEvent.event_type == ROTATION_EVENT)
            .order_by(SystemEvent.id.desc())
            .first()
        )
        if row is not None and row.event_state == "active":
            # ``data`` is JSON text. It was splatted as if it were a dict,
            # which raised, and the except below turned every active
            # rotation into None: the dashboard never showed it.
            try:
                stored = json.loads(row.data) if row.data else {}
            except (TypeError, ValueError):
                stored = {}
            if not isinstance(stored, dict):
                stored = {}
            rotation = {"active": True, "description": row.description, **stored}
            # The row is from the moment rotation began. What the disk holds
            # now (how much footage is kept, what takes the space) is read
            # live, so the dashboard does not show an hours-old sentence.
            try:
                from services.retention_service import RetentionService

                rotation.update(RetentionService.live_rotation(db) or {})
            except Exception:  # noqa: BLE001 - the stored row is the fallback
                pass
            out["rotation"] = rotation
        else:
            out["rotation"] = None
    except Exception:  # noqa: BLE001 - informational
        out["rotation"] = None
    # Background loops that stopped (core/background_tasks.py): the health
    # bar's "Background" chip, shown only while one is listed. Read from
    # memory; the same state raises the background_task_* system alert.
    try:
        from core.background_tasks import task_health
        from services import task_health_watch as thw

        out["background_tasks"] = {"stopped": [
            {"name": t["name"], "label": thw.label(t["name"]),
             "description": thw.describe(t)}
            for t in task_health() if not t["up"]
        ]}
    except Exception:  # informational: never costs the health card
        out["background_tasks"] = None
    return out


@router.get("/resources/history")
async def get_system_resources_history(
    minutes: int = Query(60, ge=1, le=1440),
    current_user=Depends(get_current_active_user),
):
    """Recent resource samples from the in-memory ring buffers (15s grain up
    to 1h, 5-min averages up to 24h). History does not survive restarts —
    persistent history would mean constant writes on the monitored volume."""
    from services.system_monitor_service import get_system_monitor

    return {"minutes": minutes, "samples": get_system_monitor().history(minutes)}


@router.get("/events")
async def list_system_events(
    limit: int = Query(200, ge=1, le=1000),
    event_type: str | None = Query(None, max_length=50),
    include_camera_alerts: bool = Query(True),
    db: Session = Depends(get_db),
    current_user=Depends(get_current_active_user),
):
    """System alert history, newest first. With ``include_camera_alerts``
    (default), recent ``recording_stalled``, ``recording_degraded`` and
    ``recording_reconnect`` camera events are merged in (with camera id/name)
    so the Alerts view gets both from one call."""
    q = db.query(SystemEvent)
    if event_type:
        q = q.filter(SystemEvent.event_type == event_type)
    rows = q.order_by(SystemEvent.id.desc()).limit(limit).all()
    events = [
        {
            "id": f"sys-{r.id}",
            "event_type": r.event_type,
            "event_state": r.event_state,
            "severity": r.severity,
            "description": r.description,
            "data": json.loads(r.data) if r.data else None,
            "camera_id": None,
            "camera_name": None,
            "occurred_at": r.occurred_at.isoformat() if r.occurred_at else None,
        }
        for r in rows
    ]

    if include_camera_alerts and not event_type:
        # Camera events only for cameras the caller may see: these rows
        # carry the camera's name and what its recording is doing.
        from services.camera_scope import scope_query, visible_camera_ids

        cam_rows = (
            scope_query(
                db.query(CameraEvent, Camera.name)
                .outerjoin(Camera, Camera.id == CameraEvent.camera_id)
                .filter(CameraEvent.event_type.in_(
                    ["recording_stalled", "recording_degraded", "recording_reconnect"])),
                CameraEvent.camera_id,
                visible_camera_ids(db, current_user),
            )
            .order_by(CameraEvent.id.desc())
            .limit(limit)
            .all()
        )
        events.extend(
            {
                "id": f"cam-{r.id}",
                "event_type": r.event_type,
                "event_state": r.event_state,
                "severity": "warning" if r.event_state == "active" else "info",
                "description": r.description,
                "data": None,
                "camera_id": r.camera_id,
                "camera_name": cam_name,
                "occurred_at": r.occurred_at.isoformat() if r.occurred_at else None,
            }
            for r, cam_name in cam_rows
        )
        events.sort(key=lambda e: e["occurred_at"] or "", reverse=True)
        events = events[:limit]

    return {"events": events}


MONITORING_SETTINGS_KEY = "system_monitoring"


def _get_or_init_monitoring(db: Session) -> SecuritySetting:
    row = (
        db.query(SecuritySetting)
        .filter(SecuritySetting.key == MONITORING_SETTINGS_KEY)
        .first()
    )
    if not row:
        row = SecuritySetting(
            key=MONITORING_SETTINGS_KEY,
            json_value=json.dumps(SystemMonitoringSettings().model_dump()),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


class RecordingPauseSetting(BaseModel):
    enabled: bool


@router.get("/settings/recording-pause")
async def get_recording_pause_setting(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin),
):
    """Whether recording may be paused on this site, and what is paused."""
    from services import recording_pause, site_settings

    return {"enabled": site_settings.recording_pause_enabled(db),
            "paused": recording_pause.paused(db)}


@router.put("/settings/recording-pause")
async def set_recording_pause_setting(
    payload: RecordingPauseSetting,
    request: Request,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin),
):
    """Allow or forbid pausing recording (off by default: this is a
    recorder). Forbidding it resumes every camera paused through it."""
    from services import recording_pause, site_settings
    from services.audit_service import audit_request

    site_settings.set_json(db, site_settings.RECORDING_PAUSE_KEY, bool(payload.enabled))
    resumed: list[int] = []
    if not payload.enabled:
        resumed = await recording_pause.resume_all(
            db, actor=_actor_label(current_user), reason="recording pause turned off")
    audit_request(
        db, request, action="settings.recording_pause", user_id=current_user.id,
        entity_type="setting", entity_id=None,
        details={"enabled": bool(payload.enabled), "resumed_cameras": resumed},
    )
    return {"enabled": bool(payload.enabled), "resumed_cameras": resumed,
            "paused": recording_pause.paused(db)}


@router.get("/monitoring-settings")
async def get_monitoring_settings(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin),
):
    """Get host monitoring thresholds."""
    from services.system_monitor_service import load_monitoring_settings

    _get_or_init_monitoring(db)
    return load_monitoring_settings(db).model_dump()


@router.put("/monitoring-settings")
async def update_monitoring_settings(
    payload: SystemMonitoringSettings,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_admin),
):
    """Update host monitoring thresholds."""
    row = _get_or_init_monitoring(db)
    obj = SystemMonitoringSettings(**payload.model_dump())
    row.json_value = json.dumps(obj.model_dump())
    db.commit()
    return obj.model_dump()


def _run_command(cmd: list[str]):
    # Security: Whitelist allowed executables to prevent command injection
    allowed_executables = {"shutdown", "reboot", "sudo"}
    if not cmd or cmd[0] not in allowed_executables:
        raise HTTPException(
            status_code=500, detail="Security Violation: Unauthorized command"
        )

    try:
        # Security: shell=False prevents shell injection attacks
        subprocess.Popen(
            cmd, shell=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to execute command: {e}")


@router.post("/shutdown")
async def shutdown(current_user=Depends(get_current_admin)):
    if settings.debug:
        return {"accepted": True, "message": "Shutdown requested (debug mode: no-op)"}
    system = platform.system().lower()
    if system.startswith("win"):
        _run_command(["shutdown", "/s", "/t", "0"])
    else:
        _run_command(["sudo", "shutdown", "-h", "now"])
    return {"accepted": True}


@router.post("/reboot")
async def reboot(current_user=Depends(get_current_admin)):
    if settings.debug:
        return {"accepted": True, "message": "Reboot requested (debug mode: no-op)"}
    system = platform.system().lower()
    if system.startswith("win"):
        _run_command(["shutdown", "/r", "/t", "0"])
    else:
        _run_command(["sudo", "reboot"])
    return {"accepted": True}
