# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The provider API: what an installed plugin that owns cameras may ask of core.

A provider (services/pro_features.py) is an installed app that core lets
provide a feature, e.g. cameras at remote places that it relays here. It
calls these routes with its OWN app key only: the deployment's site key is
refused, so a provider never needs it. It may only touch the cameras it owns
(``managed_by`` = its id).

Some routes act for an admin, who asked the provider through core's UI
(creating cameras, probing devices with a password): those carry the user
grant core forwarded to the provider with that request
(``X-OpenNVR-User-Grant``, services/app_user_context.py), signed with a key
only core has, so a provider cannot make one up. Core checks it minted it
for this provider, that it is still fresh, that the user may manage cameras
(and, for one camera, that camera), and audits the action as that user,
via the provider.

Routes (under /api/v1/internal/provider):

* ``GET  /cameras``                     its cameras
* ``POST /cameras``                     add one (acting for a user)
* ``PATCH /cameras/{id}``               change one (acting for a user)
* ``DELETE /cameras/{id}``              delete one (acting for a user)
* ``POST /cameras/{id}/publish-token``  a short publish token for its paths
* ``POST /cameras/{id}/kick``           end its running sessions
* ``POST /cameras/{id}/release``        hand it back: an ordinary webcam
                                        camera again, recordings kept (acting for a user)
* ``POST /audit``                       an audit row for something it did for a user
* ``POST /probe``                       probe devices it found (acting for a user)
* ``POST /system-events``               raise or clear one of its own alerts
"""

from __future__ import annotations

import contextlib
import ipaddress
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.database import get_db
from models import Camera, InstalledApp, User

router = APIRouter(prefix="/internal/provider", tags=["provider"])


# ── who is calling ───────────────────────────────────────────────────────


class ProviderCaller:
    def __init__(self, row: InstalledApp, feature) -> None:
        self.row = row
        self.feature = feature

    @property
    def id(self) -> str:
        return self.row.id


def _provider(
    x_internal_api_key: str | None = Header(default=None, alias="X-Internal-Api-Key"),
    db: Session = Depends(get_db),
) -> ProviderCaller:
    from services.app_keys import looks_like_app_key, resolve_app_key
    from services.pro_features import feature_for_app

    if not looks_like_app_key(x_internal_api_key):
        # The site key included: a provider uses its own key, nothing more.
        raise HTTPException(status_code=401, detail="a provider calls with its own app key")
    row = resolve_app_key(db, x_internal_api_key)
    if row is None:
        raise HTTPException(status_code=401, detail="invalid or revoked app key")
    feature = feature_for_app(row)
    if feature is None:
        raise HTTPException(status_code=403, detail="this app provides no feature")
    return ProviderCaller(row, feature)


def _acting_user(
    caller: ProviderCaller = Depends(_provider),
    x_grant: str | None = Header(default=None, alias="X-OpenNVR-User-Grant"),
    db: Session = Depends(get_db),
) -> User:
    """The admin the provider acts for: a fresh grant core minted for this
    provider (never one it made), of an active user who may manage cameras."""
    from core.permissions import user_has_permission
    from services.app_user_context import verify_user_grant

    claims = verify_user_grant(caller.row, x_grant)
    if claims is None:
        raise HTTPException(status_code=401, detail="no valid user context for this request")
    try:
        user = db.get(User, int(claims.get("sub")))
    except (TypeError, ValueError):
        user = None
    if user is None or not getattr(user, "is_active", True):
        raise HTTPException(status_code=401, detail="no valid user context for this request")
    if not (user.is_superuser or user_has_permission(user, "cameras.manage")):
        raise HTTPException(status_code=403, detail="the user may not manage cameras")
    return user


def _may_manage(db: Session, user: User, camera_id: int) -> None:
    """The acting user's own camera scope: a manager of some cameras only
    acts on those."""
    from services.camera_scope import manageable_camera_ids

    allowed = manageable_camera_ids(db, user)
    if allowed is not None and camera_id not in allowed:
        raise HTTPException(status_code=403, detail="the user may not manage this camera")


def _feature_ready(db: Session, caller: ProviderCaller) -> None:
    """Writes (new cameras, changes) only while the feature may run."""
    from services.pro_features import feature_state

    if feature_state(db, caller.feature)[0] != "ready":
        raise HTTPException(status_code=402, detail="the feature is not licensed or not enabled")


def _own_camera(db: Session, caller: ProviderCaller, camera_id: int) -> Camera:
    cam = db.get(Camera, camera_id)
    if cam is None or cam.deleted_at is not None or (cam.managed_by or "") != caller.id:
        # The same answer for another's camera and none: nothing to learn.
        raise HTTPException(status_code=404, detail="camera not found")
    return cam


def _paths(cam: Camera) -> tuple[str, str]:
    from core.config import settings
    from services.stream_service import _build_stream_name, substream_name

    main = _build_stream_name(settings.mediamtx_stream_prefix, cam.id, cam.ip_address)
    return main, substream_name(main)


def _view(cam: Camera) -> dict[str, Any]:
    main, sub = _paths(cam)
    return {
        "id": cam.id, "name": cam.name, "external_ref": cam.external_ref,
        "external_label": cam.external_label, "is_active": bool(cam.is_active),
        "control_via_provider": bool(cam.control_via_provider),
        "publisher_substream": bool(cam.publisher_substream),
        "username": cam.username, "has_password": bool(cam.encrypted_password),
        "stream_name": main, "sub_stream_name": sub if cam.publisher_substream else None,
    }


def _audit(db: Session, request: Request, caller: ProviderCaller, action: str, user: User | None,
           camera_id: int | None, details: dict[str, Any] | None = None) -> None:
    from services.audit_service import audit_request

    audit_request(db, request, action=action, user_id=user.id if user else None,
                  entity_type="camera" if camera_id else "provider", entity_id=camera_id,
                  details={"provider": caller.id, **(details or {})})


async def _reprovision(camera_id: int) -> None:
    from services.mediamtx_startup_service import MediaMtxStartupService

    # A failure is fixed by the startup reconcile, which provisions it again.
    with contextlib.suppress(Exception):
        await MediaMtxStartupService.provision_camera_by_id(camera_id, force=True)


# ── cameras ──────────────────────────────────────────────────────────────

_REF = r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$"


class ProviderCameraIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    external_ref: str = Field(..., pattern=_REF)
    external_label: str | None = Field(None, max_length=200)
    location: str | None = Field(None, max_length=200)
    control_via_provider: bool = False
    publisher_substream: bool = False
    username: str | None = Field(None, max_length=50)
    password: str | None = Field(None, max_length=200)


class ProviderCameraPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    external_label: str | None = Field(None, max_length=200)
    control_via_provider: bool | None = None
    publisher_substream: bool | None = None
    username: str | None = Field(None, max_length=50)
    #: "" clears it; omitted keeps it.
    password: str | None = Field(None, max_length=200)


def _set_credentials(cam: Camera, username: str | None, password: str | None) -> None:
    from utils.encryption import encrypt_value

    if username is not None:
        cam.username = username.strip()[:50] or None
    if password is not None:
        cam.encrypted_password = encrypt_value(password) if password else None


@router.get("/cameras")
def list_cameras(caller: ProviderCaller = Depends(_provider), db: Session = Depends(get_db)):
    rows = (db.query(Camera).filter(Camera.managed_by == caller.id, Camera.deleted_at.is_(None))
            .order_by(Camera.id).all())
    return [_view(c) for c in rows]


@router.post("/cameras", status_code=201)
async def create_camera(body: ProviderCameraIn, request: Request, caller: ProviderCaller = Depends(_provider),
                        user: User = Depends(_acting_user), db: Session = Depends(get_db)):
    """A publisher camera the provider feeds, created like any camera
    (POST /cameras/: provisioning, licence limits on camera counts, the
    audit) and marked as the provider's."""
    from routers.cameras import create_camera_checked
    from schemas import CameraCreate

    _feature_ready(db, caller)
    taken = db.query(Camera.id).filter(Camera.managed_by == caller.id, Camera.external_ref == body.external_ref,
                                       Camera.deleted_at.is_(None)).first()
    if taken:
        raise HTTPException(status_code=409, detail="the provider already has a camera with this reference")
    made = await create_camera_checked(
        CameraCreate(name=body.name.strip(), source_type="publisher", location=body.location),
        force=True, db=db, current_user=user, request=request, probe=False, duplicate_check=False,
    )
    cam = db.get(Camera, made.id)
    cam.managed_by = caller.id
    cam.external_ref = body.external_ref
    cam.external_label = body.external_label
    cam.control_via_provider = body.control_via_provider or None
    cam.publisher_substream = body.publisher_substream or None
    _set_credentials(cam, body.username, body.password)
    db.commit()
    await _reprovision(cam.id)
    _audit(db, request, caller, "provider.camera_create", user, cam.id, {"external_ref": body.external_ref})
    return _view(cam)


@router.patch("/cameras/{camera_id}")
async def update_camera(camera_id: int, body: ProviderCameraPatch, request: Request,
                        caller: ProviderCaller = Depends(_provider), user: User = Depends(_acting_user),
                        db: Session = Depends(get_db)):
    _feature_ready(db, caller)
    cam = _own_camera(db, caller, camera_id)
    _may_manage(db, user, cam.id)
    sub_before = bool(cam.publisher_substream)
    if body.name is not None:
        cam.name = body.name.strip()
    if body.external_label is not None:
        cam.external_label = body.external_label or None
    if body.control_via_provider is not None:
        cam.control_via_provider = body.control_via_provider or None
    if body.publisher_substream is not None:
        cam.publisher_substream = body.publisher_substream or None
    _set_credentials(cam, body.username, body.password)
    db.commit()
    if bool(cam.publisher_substream) != sub_before:
        await _reprovision(cam.id)
    _audit(db, request, caller, "provider.camera_update", user, cam.id,
           {"fields": sorted(k for k, v in body.model_dump(exclude={"password"}).items() if v is not None)
            + (["password"] if body.password is not None else [])})
    return _view(cam)


@router.delete("/cameras/{camera_id}")
async def delete_camera(camera_id: int, request: Request, caller: ProviderCaller = Depends(_provider),
                        user: User = Depends(_acting_user), db: Session = Depends(get_db)):
    """Deleted exactly as an admin deletes a camera (routers/cameras.py):
    its stream stops, it goes to the bin, its recordings stay until
    retention ages them out."""
    from routers import cameras as cameras_router

    cam = _own_camera(db, caller, camera_id)
    _may_manage(db, user, cam.id)
    out = await cameras_router.delete_camera(camera_id, camera=cam, db=db, current_user=user, request=request)
    _audit(db, request, caller, "provider.camera_delete", user, camera_id)
    return out


# ── streams ──────────────────────────────────────────────────────────────


@router.post("/cameras/{camera_id}/publish-token")
def publish_token(camera_id: int, caller: ProviderCaller = Depends(_provider), db: Session = Depends(get_db)):
    """A short publish token for the camera's path (and its sub path)."""
    from core.camera_source import PUBLISH_TOKEN_MINUTES
    from services.mediamtx_jwt_service import MediaMtxJwtService
    from services.pro_features import feature_state

    if feature_state(db, caller.feature)[0] != "ready":
        # Disabled, unlicensed or out of date: no new stream starts (and the
        # provider kicks the running ones).
        raise HTTPException(status_code=402, detail="the feature is not licensed or not enabled")
    cam = _own_camera(db, caller, camera_id)
    if not cam.is_active:
        raise HTTPException(status_code=409, detail="the camera is paused")
    main, sub = _paths(cam)
    extra = [sub] if cam.publisher_substream else []
    token = MediaMtxJwtService.create_publish_token(
        camera_id=cam.id, camera_path=main, expiry_minutes=PUBLISH_TOKEN_MINUTES, extra_paths=extra)
    return {"token": token, "stream_name": main, "sub_stream_name": sub if extra else None,
            "expires_in": PUBLISH_TOKEN_MINUTES * 60}


@router.post("/cameras/{camera_id}/kick")
async def kick(camera_id: int, caller: ProviderCaller = Depends(_provider), db: Session = Depends(get_db)):
    """End the camera's running sessions (a publish token is checked only
    when a session starts): what a provider does when it stops relaying."""
    from services.mediamtx_admin_service import MediaMtxAdminService

    cam = _own_camera(db, caller, camera_id)
    return await MediaMtxAdminService.kick_path_sessions(list(_paths(cam)))


@router.post("/cameras/{camera_id}/release")
async def release(camera_id: int, request: Request, caller: ProviderCaller = Depends(_provider),
                  user: User = Depends(_acting_user), db: Session = Depends(get_db)):
    """The provider stops feeding the camera and gives it back: it stays,
    with its recordings, as a camera no provider owns (a publisher nothing
    publishes into until someone does). Its running sessions end."""
    from services.mediamtx_admin_service import MediaMtxAdminService

    cam = _own_camera(db, caller, camera_id)
    _may_manage(db, user, cam.id)
    paths = list(_paths(cam))
    cam.managed_by = None
    cam.external_ref = None
    cam.external_label = None
    cam.control_via_provider = None
    cam.publisher_substream = None
    db.commit()
    await _reprovision(cam.id)
    kicked = await MediaMtxAdminService.kick_path_sessions(paths)
    _audit(db, request, caller, "provider.camera_release", user, camera_id)
    return {"released": camera_id, "kicked": kicked}


class AuditIn(BaseModel):
    action: str = Field(..., pattern=r"^[a-z0-9][a-z0-9_.]{0,79}$")
    entity_type: str | None = Field(None, pattern=r"^[a-z0-9_]{1,40}$")
    entity_id: str | None = Field(None, max_length=80)
    details: dict[str, Any] | None = None


@router.post("/audit", status_code=204)
def audit(body: AuditIn, request: Request, caller: ProviderCaller = Depends(_provider),
          x_grant: str | None = Header(default=None, alias="X-OpenNVR-User-Grant"),
          db: Session = Depends(get_db)):
    """An audit row for something the provider did: as the user it acted
    for (a fresh user context), or as the provider alone. The action is
    always ``<provider>.<action>``, so it can never pass for core's own."""
    from services.app_user_context import verify_user_grant

    claims = verify_user_grant(caller.row, x_grant) if x_grant else None
    if x_grant and claims is None:
        raise HTTPException(status_code=401, detail="no valid user grant for this request")
    try:
        user_id = int(claims["sub"]) if claims else None
    except (KeyError, TypeError, ValueError):
        user_id = None
    if user_id is not None and db.get(User, user_id) is None:
        raise HTTPException(status_code=401, detail="no valid user grant for this request")
    from services.audit_service import audit_request

    details = body.details or {}
    if len(str(details)) > 4000:
        details = {"truncated": True}
    audit_request(db, request, action=f"{caller.id}.{body.action}", user_id=user_id,
                  entity_type=body.entity_type or caller.id, entity_id=body.entity_id,
                  details={**details, "provider": caller.id})


# ── probing devices the provider found ───────────────────────────────────


class ProbeIn(BaseModel):
    #: The provider's own word for where the devices are (one of its sites,
    #: say), passed back to it with every request (services/camera_http.py).
    context: str = Field(..., pattern=r"^[a-z0-9]{1,20}$")
    devices: list[str] = Field(..., min_length=1, max_length=64)
    username: str | None = Field(None, max_length=50)
    password: str | None = Field(None, max_length=200)


@router.post("/probe")
async def probe(body: ProbeIn, request: Request, caller: ProviderCaller = Depends(_provider),
                user: User = Depends(_acting_user), db: Session = Depends(get_db)):
    """Probe devices the provider found (ONVIF, then the usual RTSP paths),
    every request through the provider (services/provider_probe.py). Only
    private IPv4 addresses; the provider still decides which it reaches."""
    from services import provider_probe

    ips: list[str] = []
    for raw in body.devices:
        try:
            ip = ipaddress.IPv4Address(raw.strip())
        except ValueError as e:
            raise HTTPException(status_code=422, detail=f"not an IPv4 address: {raw!r}") from e
        if not ip.is_private or ip.is_loopback or ip.is_link_local:
            raise HTTPException(status_code=422, detail=f"not a camera address: {raw!r}")
        ips.append(str(ip))
    ips = list(dict.fromkeys(ips))
    results = await provider_probe.probe_devices(caller.id, body.context, ips, body.username or "",
                                                 body.password or "")
    _audit(db, request, caller, "provider.probe", user, None,
           {"devices": len(ips), "password_sent_to": len(ips) if body.password else 0})
    return {"results": results}


# ── its own alerts ───────────────────────────────────────────────────────


class SystemEventIn(BaseModel):
    key: str = Field(..., pattern=r"^[a-z0-9][a-z0-9_:.-]{0,79}$")
    active: bool
    severity: str = Field("warning", pattern=r"^(info|warning|critical)$")
    description: str | None = Field(None, max_length=500)
    data: dict[str, Any] | None = None


@router.post("/system-events")
async def system_event(body: SystemEventIn, caller: ProviderCaller = Depends(_provider)):
    """Raise or clear one of the provider's own alerts, edge-triggered: a
    row and an alert only when its state changes. The event type is always
    ``<provider>:<key>``, so a provider can never raise core's own alerts."""
    from services.event_bus_service import publish_system_alert
    from services.system_events import record_system_event_edge

    event_type = f"{caller.id}:{body.key}"
    row = record_system_event_edge(event_type=event_type, active=body.active, severity=body.severity,
                                   description=body.description,
                                   data={**(body.data or {}), "provider": caller.id})
    if row:
        await publish_system_alert(alert_type=event_type.split(":", 1)[0], state=row["event_state"],
                                   severity=row["severity"], payload=row)
    return {"changed": bool(row)}

