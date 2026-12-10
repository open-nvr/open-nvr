# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0

"""Who is asking — the operator behind a ``/ui`` view or an action.

Core authenticates the person, then forwards their identity to the app
in ``X-OpenNVR-User``: a short-lived HS256 JWT signed with the SHA-256
of this app's own key (see ``credentials.py``) — a secret both sides
hold and never exchange. Inside ``ui_html()`` and ``on_action()`` an
app reads it with :func:`current_user`::

    def on_action(self, name, params):
        user = current_user()
        if user is None or not user.can_see(params["camera_id"]):
            raise ValueError("not your camera")

``None`` means core sent no context (an older core, no app key issued
yet, or a caller that is not the OpenNVR proxy). Verification is
stdlib-only; a token that fails any check is treated as absent, never
trusted partially.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass, field

logger = logging.getLogger("opennvr.app.user")

USER_CONTEXT_HEADER = "X-OpenNVR-User"
_LEEWAY_SECONDS = 30


@dataclass(frozen=True)
class UserContext:
    user_id: int
    username: str
    is_superuser: bool = False
    #: Camera ids (server-side ints) the user may VIEW; ``None`` = all.
    cameras: frozenset[int] | None = None
    #: Camera ids the user may MANAGE (control / configure); ``None`` = all.
    manage: frozenset[int] | None = None
    #: ``"ui"`` for a dashboard view, ``"action"`` for an invoked action.
    purpose: str = ""
    #: The user-context contract version core sent (1 when it sent none).
    version: int = 1
    #: Every permission the user holds, by name (version 2 and later).
    #: ``None`` from an older core, which sent no list.
    permissions: frozenset[str] | None = None
    raw: dict = field(default_factory=dict, compare=False, repr=False)

    def has_permission(self, name: str) -> bool:
        """May this user do ``name`` (``"alerts.sound"``, ``"apps.install"``)?

        A superuser may do everything. From an older core, which sends no
        permission list, nobody else is known to hold anything: the answer
        is the superuser flag, as apps decided before."""
        if self.is_superuser:
            return True
        if self.permissions is None:
            return False
        return name in self.permissions or "full_access" in self.permissions

    def can_see(self, camera) -> bool:
        """``camera`` as an int id or a ``camN`` handle."""
        return self.cameras is None or _camera_id(camera) in self.cameras

    def can_manage(self, camera) -> bool:
        return self.manage is None or _camera_id(camera) in self.manage

    def visible(self, camera_ids) -> list:
        """Filter a list of ids/handles down to what this user may see."""
        return [c for c in camera_ids if self.can_see(c)]


def _camera_id(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip().lower()
    if text.startswith("cam-"):
        text = text[4:]
    elif text.startswith("cam"):
        text = text[3:]
    return int(text) if text.isdigit() else None


_CURRENT: ContextVar[UserContext | None] = ContextVar("opennvr_user", default=None)


def current_user() -> UserContext | None:
    """The operator behind the request being served, or ``None``."""
    return _CURRENT.get()


def bind_user(user: UserContext | None):
    return _CURRENT.set(user)


def unbind_user(token) -> None:
    _CURRENT.reset(token)


def signing_secret(app_key: str | None) -> str | None:
    """What core signs with: the SHA-256 hex of the app's key."""
    if not app_key:
        return None
    return hashlib.sha256(app_key.encode("utf-8")).hexdigest()


def _b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _verified_claims(token: str | None, secret: str | None, *,
                     audience: str | None, now: float | None) -> dict | None:
    """HS256-verify a core-issued token against this app's secret and
    check issuer / audience / expiry. Any failure → ``None``."""
    if not token or not secret:
        return None
    try:
        header_b64, payload_b64, sig_b64 = token.split(".")
        header = json.loads(_b64url_decode(header_b64))
        if header.get("alg") != "HS256":
            return None
        expected = hmac.new(secret.encode("utf-8"),
                            f"{header_b64}.{payload_b64}".encode("ascii"),
                            hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64url_decode(sig_b64)):
            return None
        claims = json.loads(_b64url_decode(payload_b64))
    except Exception:  # noqa: BLE001 — malformed = absent
        return None
    if not isinstance(claims, dict) or claims.get("iss") != "opennvr":
        return None
    if audience is not None and claims.get("aud") != audience:
        return None
    clock = time.time() if now is None else now
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or clock > float(exp) + _LEEWAY_SECONDS:
        return None
    return claims


CALL_TOKEN_HEADER = "X-OpenNVR-Call"


def verify_call_token(token: str | None, secret: str | None, *,
                      audience: str | None = None, purpose: str | None = None,
                      now: float | None = None) -> dict | None:
    """Verify an ``X-OpenNVR-Call`` value — core proving a request to
    this app's write surfaces (``/actions/*``, ``/entitlement/verify``)
    is its own, signed with the sha256 of the app's key so no site-wide
    credential ever reaches the app. ``purpose`` must match when given.
    Returns the claims, or ``None``."""
    claims = _verified_claims(token, secret, audience=audience, now=now)
    if claims is None:
        return None
    if purpose is not None and claims.get("purpose") != purpose:
        return None
    return claims


def verify_user_context(token: str | None, secret: str | None, *,
                        audience: str | None = None,
                        now: float | None = None) -> UserContext | None:
    """Verify an ``X-OpenNVR-User`` value. Any failure → ``None``."""
    claims = _verified_claims(token, secret, audience=audience, now=now)
    if claims is None:
        return None
    try:
        user_id = int(claims["sub"])
    except (KeyError, TypeError, ValueError):
        return None
    cams = claims.get("cameras")
    manage = claims.get("manage")
    return UserContext(
        user_id=user_id,
        username=str(claims.get("username") or ""),
        is_superuser=bool(claims.get("is_superuser")),
        cameras=None if cams is None else frozenset(int(c) for c in cams),
        manage=None if manage is None else frozenset(int(c) for c in manage),
        purpose=str(claims.get("purpose") or ""),
        version=_int(claims.get("v"), 1),
        permissions=_names(claims.get("permissions")),
        raw=claims,
    )


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _names(value) -> frozenset[str] | None:
    if not isinstance(value, list):
        return None
    return frozenset(str(v) for v in value if isinstance(v, str))
