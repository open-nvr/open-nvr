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

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from core.database import get_db
from core.permissions import RequirePermission
from models import Integration
from schemas import IntegrationCreate, IntegrationRead, IntegrationUpdate
from core.sealed_json import merge_masked, redact
from services.integration_service import IntegrationService

# Seeing integrations needs integrations.view; changing them
# integrations.manage (RBAC P3). Secrets are masked for everyone.
router = APIRouter(prefix="/integrations", tags=["integrations"])
VIEW = RequirePermission("integrations.view")
MANAGE = RequirePermission("integrations.manage")

logger = logging.getLogger(__name__)


def _is_mqtt(value) -> bool:
    return str(getattr(value, "value", value)) == "mqtt"


def _public(row: Integration) -> IntegrationRead:
    """The row as the API shows it: secrets masked. The stored value
    never leaves the server; the edit form echoes the mask back and the
    update keeps what is stored (merge_masked)."""
    return IntegrationRead.model_validate(row).model_copy(
        update={"config": redact(row.config)})


def _token_owner(db: Session, config: dict | None) -> int | None:
    """Whose API token an MQTT config acts as, or None if it names none."""
    from models import ApiToken

    token_id = (config or {}).get("api_token_id")
    if token_id is None:
        return None
    row = db.query(ApiToken).filter(ApiToken.id == token_id).first()
    return row.owner_user_id if row is not None else None


def _guard_token(db: Session, config: dict | None, user) -> None:
    """MQTT commands run with the rights of the API token the integration
    names. Someone who is not an administrator may name only their own token,
    and may not change an integration that acts as another user's token:
    pointing its broker elsewhere would hand that user's rights to whoever
    runs the broker (RBAC P3). Nobody but the system administrator may name
    its token: the integration would act with every right there is."""
    from services.owner import is_admin

    owner = _token_owner(db, config)
    if owner is not None and owner != user.id:
        from models import User

        named = db.get(User, owner)
        # Another superuser's token is never anyone else's to name, a
        # superuser's included; the refusal is the same as for any token.
        if is_admin(user) and not (named is not None and named.is_superuser):
            return
    elif is_admin(user):
        return
    if owner is not None and owner != user.id:
        raise HTTPException(
            status_code=403,
            detail="This MQTT integration acts as another user's API token: only an "
                   "administrator or that user can set or change it.")


def _check_mqtt(db: Session, config: dict | None) -> None:
    """422 for an MQTT config that can't work: a bad broker URL or prefix,
    or Home Assistant discovery without a live API token to act as."""
    from models import ApiToken
    from services.mqtt_settings import MqttSettings

    try:
        settings = MqttSettings.from_config(config)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if settings.api_token_id is not None:
        row = db.query(ApiToken).filter(ApiToken.id == settings.api_token_id,
                                        ApiToken.parent_id.is_(None)).first()
        if row is None or row.revoked_at is not None:
            raise HTTPException(status_code=422, detail="api_token_id: no such live API token")
        if row.allowed_cidrs:
            raise HTTPException(
                status_code=422,
                detail="api_token_id: this token is limited to certain addresses, and MQTT "
                       "commands arrive from the broker, not an address. Use a token "
                       "without address restrictions, made for MQTT.")


def _reload_mqtt() -> None:
    """Restart the MQTT bridges in the background (never blocks the reply)."""
    from core.background_tasks import spawn_background
    from services.ha_mqtt_discovery import manager

    spawn_background(manager.reload(), name="mqtt-bridges-reload")



@router.get("", response_model=list[IntegrationRead])
async def get_integrations(
    skip: int = 0, limit: int = 100, db: Session = Depends(get_db),
    current_user=Depends(VIEW),
):
    """List all configured integrations."""
    return [_public(r) for r in db.query(Integration).offset(skip).limit(limit).all()]


@router.post("", response_model=IntegrationRead)
async def create_integration(
    integration: IntegrationCreate, db: Session = Depends(get_db),
    current_user=Depends(MANAGE),
):
    """Create a new integration."""
    if _is_mqtt(integration.type):
        _check_mqtt(db, integration.config)
        _guard_token(db, integration.config, current_user)
    db_integration = Integration(
        name=integration.name,
        type=integration.type,
        enabled=integration.enabled,
        config=integration.config,
    )
    db.add(db_integration)
    db.commit()
    db.refresh(db_integration)
    if _is_mqtt(db_integration.type):
        _reload_mqtt()
    return _public(db_integration)


@router.get("/{integration_id}", response_model=IntegrationRead)
async def get_integration(integration_id: int, db: Session = Depends(get_db),
                          current_user=Depends(VIEW)):
    """Get specific integration details."""
    db_integration = (
        db.query(Integration).filter(Integration.id == integration_id).first()
    )
    if not db_integration:
        raise HTTPException(status_code=404, detail="Integration not found")
    return _public(db_integration)


@router.put("/{integration_id}", response_model=IntegrationRead)
async def update_integration(
    integration_id: int, integration: IntegrationUpdate, db: Session = Depends(get_db),
    current_user=Depends(MANAGE),
):
    """Update an integration."""
    db_integration = (
        db.query(Integration).filter(Integration.id == integration_id).first()
    )
    if not db_integration:
        raise HTTPException(status_code=404, detail="Integration not found")
    if _is_mqtt(db_integration.type):
        _guard_token(db, db_integration.config, current_user)

    if integration.name is not None:
        db_integration.name = integration.name
    if integration.enabled is not None:
        db_integration.enabled = integration.enabled
    if integration.config is not None:
        # Full replacement of the config — except a secret sent back as the
        # mask the API showed, which keeps the stored value.
        new_config = merge_masked(db_integration.config, integration.config)
        if _is_mqtt(db_integration.type):
            _check_mqtt(db, new_config)
            _guard_token(db, new_config, current_user)
        db_integration.config = new_config
    db.commit()
    db.refresh(db_integration)
    if _is_mqtt(db_integration.type):
        _reload_mqtt()
    return _public(db_integration)


@router.delete("/{integration_id}")
async def delete_integration(integration_id: int, db: Session = Depends(get_db),
                             current_user=Depends(MANAGE)):
    """Delete an integration."""
    db_integration = (
        db.query(Integration).filter(Integration.id == integration_id).first()
    )
    if not db_integration:
        raise HTTPException(status_code=404, detail="Integration not found")

    was_mqtt = _is_mqtt(db_integration.type)
    db.delete(db_integration)
    db.commit()
    if was_mqtt:
        _reload_mqtt()
    return {"status": "ok"}


@router.post("/{integration_id}/test")
async def test_integration(integration_id: int, db: Session = Depends(get_db),
                           current_user=Depends(MANAGE)):
    """Test an integration by sending a dummy event."""
    integration = db.query(Integration).filter(Integration.id == integration_id).first()
    if not integration:
        raise HTTPException(status_code=404, detail="Integration not found")

    if not integration.enabled:
        raise HTTPException(status_code=400, detail="Integration is disabled")

    result = await IntegrationService.test_integration(integration)

    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["message"])

    return {"status": "ok", "message": result["message"]}
