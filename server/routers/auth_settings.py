# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Superuser settings for how people sign in: the identity provider
(OpenID Connect) and the mail server the password reset uses. Secrets
are write-only here: the responses say whether one is stored, never
what it is."""
from __future__ import annotations

import contextlib
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from core.auth import get_current_admin, get_current_owner
from core.database import get_db
from models import Role
from services import mailer, oidc
from services.audit_service import write_audit_log
from services.owner import public_name

router = APIRouter(prefix="/auth-settings", tags=["auth-settings"])


def _audit(db, request, user, what: str, details: dict[str, Any]) -> None:
    with contextlib.suppress(Exception):
        write_audit_log(db, action="settings.update", user_id=user.id, entity_type="auth_settings",
                        entity_id=what, details=details,
                        ip=request.client.host if request and request.client else None,
                        user_agent=request.headers.get("user-agent") if request else None)


# ── mail ────────────────────────────────────────────────────────────

class MailSettingsUpdate(BaseModel):
    host: str | None = Field(None, max_length=255)
    port: int | None = Field(None, ge=1, le=65535)
    security: str | None = Field(None, pattern="^(none|starttls|tls)$")
    username: str | None = Field(None, max_length=255)
    password: str | None = Field(None, max_length=255)      # "" keeps, null clears
    from_address: str | None = Field(None, max_length=255)
    from_name: str | None = Field(None, max_length=100)
    #: Where a reader of a mail reaches this site: links in mail (password
    #: reset) are built on it, never on what a request says its host is.
    site_url: str | None = Field(None, max_length=255)


# Mail stays the system administrator's alone (single-superuser plan, D1):
# that account's password reset link travels through this relay and is
# built on the site address, so whoever sets them could catch it.
@router.get("/mail")
async def get_mail(db: Session = Depends(get_db), _: Any = Depends(get_current_owner)):
    return mailer.public(db)


@router.put("/mail")
async def put_mail(payload: MailSettingsUpdate, request: Request, db: Session = Depends(get_db),
                   user: Any = Depends(get_current_owner)):
    try:
        out = mailer.save(db, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(db, request, user, "mail", {k: ("***" if k == "password" else v)
                                        for k, v in payload.model_dump(exclude_unset=True).items()})
    return out


class MailTest(BaseModel):
    to: EmailStr


@router.post("/mail/test")
async def test_mail(body: MailTest, db: Session = Depends(get_db), user: Any = Depends(get_current_owner)):
    try:
        await mailer.send(db, str(body.to), "OpenNVR test message",
                          f"This is a test message from OpenNVR, sent by {public_name(user)}. Mail is configured.\n")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Sending failed: {exc}") from exc
    return {"ok": True}


# ── OpenID Connect ──────────────────────────────────────────────────

class OidcSettingsUpdate(BaseModel):
    enabled: bool | None = None
    issuer: str | None = Field(None, max_length=512)
    client_id: str | None = Field(None, max_length=255)
    client_secret: str | None = Field(None, max_length=1024)   # "" keeps, null clears
    scopes: str | None = Field(None, max_length=255)
    button_label: str | None = Field(None, max_length=60)
    auto_create: bool | None = None
    default_role_id: int | None = None
    role_claim: str | None = Field(None, max_length=100)
    role_map: dict[str, str] | None = None
    superuser_values: list[str] | None = None
    allow_local_login: bool | None = None


def _oidc_view(db) -> dict[str, Any]:
    """The settings and the roles to offer new accounts. GET and PUT both
    answer with it: the page redraws from what a save returns, and without
    the roles it crashed after every successful save."""
    out = oidc.public(db)
    out["roles"] = [{"id": r.id, "name": r.name} for r in db.query(Role).order_by(Role.id).all()]
    return out


@router.get("/oidc")
async def get_oidc(db: Session = Depends(get_db), _: Any = Depends(get_current_admin)):
    return _oidc_view(db)


#: What decides who single sign-on lets in, and with which claims.
_PROVIDER_KEYS = ("issuer", "client_id", "client_secret", "role_claim", "auto_create")


@router.put("/oidc")
async def put_oidc(payload: OidcSettingsUpdate, request: Request, db: Session = Depends(get_db),
                   user: Any = Depends(get_current_admin)):
    patch = payload.model_dump(exclude_unset=True)
    from services.owner import is_owner

    if "superuser_values" in patch and not is_owner(user) and \
            sorted(patch["superuser_values"] or []) != sorted(oidc.load(db).get("superuser_values") or []):
        # Single sign-on must not make a second system administrator.
        raise HTTPException(status_code=403,
                            detail="Only the system administrator can change which sign-in values make a superuser.")
    current = oidc.load(db)
    if current.get("superuser_values") and not is_owner(user):
        # While sign-in values make superusers, who answers for them is the
        # system administrator's too: a provider an administrator points
        # this at could send those values and make a superuser.
        changed = [k for k in _PROVIDER_KEYS if k in patch and (
            patch[k] != "" if k == "client_secret" else patch[k] != current.get(k))]
        if changed:
            raise HTTPException(
                status_code=403,
                detail="While single sign-on makes superusers, only the system administrator "
                       f"can change {', '.join(changed)}.")
    if patch.get("default_role_id") is not None and \
            db.query(Role).filter(Role.id == patch["default_role_id"]).first() is None:
        raise HTTPException(status_code=422, detail="default_role_id is not a role")
    if patch.get("enabled"):
        cfg = {**oidc.load(db), **{k: v for k, v in patch.items() if v is not None}}
        if not (cfg["issuer"] and cfg["client_id"]):
            raise HTTPException(status_code=422, detail="issuer and client_id are needed before enabling")
    oidc.save(db, patch)
    _audit(db, request, user, "oidc", {k: ("***" if k == "client_secret" else v) for k, v in patch.items()})
    return _oidc_view(db)


class OidcTest(BaseModel):
    issuer: str = Field(..., max_length=512)


@router.post("/oidc/test")
async def test_oidc(body: OidcTest, _: Any = Depends(get_current_admin)):
    """Fetch the provider's discovery document and key set, and say what
    it supports — before anyone is locked out by a typo."""
    try:
        doc = await oidc.discover(body.issuer.strip(), fresh=True)
        keys = await oidc.jwks(doc, fresh=True)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Discovery failed: {exc}") from exc
    return {"ok": True, "issuer": doc.get("issuer"), "authorization_endpoint": doc.get("authorization_endpoint"),
            "token_endpoint": doc.get("token_endpoint"), "userinfo_endpoint": doc.get("userinfo_endpoint"),
            "scopes_supported": doc.get("scopes_supported"), "claims_supported": doc.get("claims_supported"),
            "pkce": "S256" in (doc.get("code_challenge_methods_supported") or []),
            "keys": len(keys.get("keys") or [])}


# ── single sign-in (one open session per account) ───────────────────

class SingleSessionUpdate(BaseModel):
    mode: str = Field(..., pattern="^(off|newest_wins|ask)$")
    #: Only people holding one of these roles (primary or extra); empty
    #: means everyone, superusers included.
    role_ids: list[int] = []


@router.get("/single-session")
async def get_single_session(db: Session = Depends(get_db),
                             _: Any = Depends(get_current_admin)):
    from services import single_session

    return single_session.policy(db)


@router.put("/single-session")
async def put_single_session(payload: SingleSessionUpdate, request: Request,
                             db: Session = Depends(get_db),
                             user: Any = Depends(get_current_admin)):
    """Allow each account one open session at a time: ``newest_wins`` ends
    the other sessions at sign-in; ``ask`` stops the new sign-in and offers
    to sign the other sessions out. ``role_ids`` limits it to those roles."""
    from services import single_session

    before = single_session.policy(db)
    try:
        out = single_session.set_policy(db, payload.mode, payload.role_ids)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if out != before:
        _audit(db, request, user, "single_session", {"before": before, "after": out})
    return out
