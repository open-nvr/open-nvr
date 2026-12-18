# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Who is asking? — user identity forwarded to an app.

Core authenticates the operator on ``GET /apps/{id}/ui`` and
``POST /apps/{id}/actions/{name}`` and then calls the app, which until
now saw only the deployment key: no user, no camera scope. An app could
not draw a per-user page or refuse an action on a camera the caller may
not touch, and the camera-agent example re-implemented login just to
find out who it was talking to.

The proxies now attach ``X-OpenNVR-User``: a short-lived (60 s) HS256
JWT describing the caller — id, username, superuser flag, the camera
ids they may VIEW (``null`` = every camera) and MANAGE, and the purpose
(``ui`` / ``action``). It is signed with the app's ``api_key_hash``:
the SHA-256 of the app's own key, which the app can compute from the
key it holds and core already stores — a per-app shared secret with
nothing new to provision. No key issued → no context is forwarded
(the app behaves as before).

The SDK verifies it in ``opennvr_app_sdk.usercontext`` and exposes
``current_user()`` inside ``ui_html()`` / ``on_action()``.

The contract is versioned (claim ``v``). Version 2 adds ``permissions``:
every permission the caller holds by core's one rule
(``core.permission_rule``: role, then the user's own allow/deny), so an
app or plugin can ask "may this user do X" instead of "is this a
superuser". Additions only: a reader of version 1 ignores the new claims,
and a reader of version 2 handed a version-1 token (an older core) gets
no permission list and falls back to the superuser flag.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from jose import jwt
from sqlalchemy.orm import Session

USER_CONTEXT_HEADER = "X-OpenNVR-User"
USER_CONTEXT_TTL_SECONDS = 60
ISSUER = "opennvr"
#: The user-context contract version (claim ``v``); see the module doc.
USER_CONTEXT_VERSION = 2


def mint_user_context(db: Session, row, user, *, purpose: str) -> str | None:
    """The signed ``X-OpenNVR-User`` value for ``user`` calling ``row``
    (an InstalledApp), or ``None`` when the app holds no key yet."""
    secret = getattr(row, "api_key_hash", None)
    if not secret:
        return None
    from core.permission_rule import effective_permissions
    from core.permissions import user_has_permission
    from models import Permission
    from services.camera_scope import manageable_camera_ids, visible_camera_ids
    from services.owner import public_name, subject

    view = visible_camera_ids(db, user)
    manage = manageable_camera_ids(db, user)
    now = datetime.now(UTC)
    catalogue = [name for (name,) in db.query(Permission.name).order_by(Permission.name)]
    claims = {
        "v": USER_CONTEXT_VERSION,
        "iss": ISSUER,
        "aud": row.id,
        # Apps show who is signed in: the system administrator under no name
        # and no id of its own (services.owner.PUBLIC_ID).
        "sub": subject(user),
        "username": public_name(user),
        "is_superuser": bool(getattr(user, "is_superuser", False)),
        "cameras": None if view is None else sorted(view),
        "manage": None if manage is None else sorted(manage),
        # False when the user lacks alerts.sound (silenced by an
        # administrator): an app with its own alarm should stay silent (and
        # keep its visuals).
        "alarm_sound": user_has_permission(user, "alerts.sound"),
        # Version 2: what the user may do, by name. A superuser holds all.
        "permissions": effective_permissions(user, catalogue),
        "purpose": purpose,
        "iat": now,
        "exp": now + timedelta(seconds=USER_CONTEXT_TTL_SECONDS),
    }
    return jwt.encode(claims, secret, algorithm="HS256")


# ── User grants: what a plugin hands back to act for a user ────────────
#
# The user context above is signed with the app's own key secret, which the
# app can compute: fine for the app to read, worthless as proof to core (the
# app could make one up). When core forwards a user's request to a plugin
# (routers/pro_gateway.py) it also sends a grant, signed with a key derived
# from core's own SECRET_KEY: the plugin can only pass it back, unchanged,
# when it acts for that user (routers/provider_api.py).

USER_GRANT_HEADER = "X-OpenNVR-User-Grant"
#: Long enough for one admin action that adds many cameras one by one.
USER_GRANT_TTL_SECONDS = 300


def _grant_key(app_id: str) -> str:
    import hashlib
    import hmac

    from core.config import settings

    return hmac.new(settings.secret_key.encode("utf-8"), f"opennvr-user-grant:{app_id}".encode(),
                    hashlib.sha256).hexdigest()


def mint_user_grant(row, user) -> str:
    from services.owner import subject

    now = datetime.now(UTC)
    # The plugin can read a grant: it names the user as the context does.
    claims = {"iss": ISSUER, "aud": row.id, "sub": subject(user), "purpose": "gateway",
              "jti": secrets.token_hex(8), "iat": now,
              "exp": now + timedelta(seconds=USER_GRANT_TTL_SECONDS)}
    return jwt.encode(claims, _grant_key(row.id), algorithm="HS256")


def verify_user_grant(row, token: str | None) -> dict | None:
    """The claims of a grant core minted for this app (and a user), still
    fresh; ``None`` for anything else, a self-made one included."""
    if not token or row is None:
        return None
    try:
        claims = jwt.decode(token, _grant_key(row.id), algorithms=["HS256"], audience=row.id, issuer=ISSUER,
                            options={"require_exp": True, "require_iat": True})
    except Exception:  # any failure is "not a valid grant"
        return None
    if claims.get("purpose") != "gateway" or not claims.get("sub"):
        return None
    return claims


def verify_user_context(row, token: str | None, *, purposes: tuple[str, ...] | None = None) -> dict | None:
    """The claims of an ``X-OpenNVR-User`` token core minted for this app
    (``row``), handed back by the app when it acts for that user, e.g. a
    plugin creating cameras for the admin who asked. ``None`` for anything
    else: another app's token, an expired one, a forged one."""
    secret = getattr(row, "api_key_hash", None)
    if not secret or not token:
        return None
    try:
        claims = jwt.decode(token, secret, algorithms=["HS256"], audience=row.id, issuer=ISSUER)
    except Exception:  # any failure is "not a valid context"
        return None
    if purposes is not None and claims.get("purpose") not in purposes:
        return None
    return claims


def user_context_headers(db: Session, row, user, *, purpose: str) -> dict[str, str]:
    token = mint_user_context(db, row, user, purpose=purpose)
    return {USER_CONTEXT_HEADER: token} if token else {}


# ── Call tokens: core → app, without the site key ─────────────────────
#
# The app's write surfaces (``/actions/{name}``, ``/entitlement/verify``)
# used to be gated on the deployment's INTERNAL_API_KEY, which meant core
# had to hand every app the site key on every call. Since SDK 0.6 the
# gate is a short-lived token signed with the SAME per-app secret as
# ``X-OpenNVR-User`` (the sha256 of the app's own key): the app can
# verify it came from its core, and never sees a credential that opens
# anything but itself. Older SDKs still gate on the site key; core keeps
# sending it to them until they upgrade (``needs_legacy_site_key``).

CALL_TOKEN_HEADER = "X-OpenNVR-Call"
CALL_TOKEN_TTL_SECONDS = 60
#: SDKs from this version verify X-OpenNVR-Call and no longer need the
#: site key on the wire.
CALL_TOKEN_MIN_SDK = (0, 6, 0)


def _vt(text: str | None) -> tuple[int, ...] | None:
    if not text:
        return None
    try:
        return tuple(int(p) for p in str(text).split(".")[:3])
    except ValueError:
        return None


def needs_legacy_site_key(row) -> bool:
    """Whether this app must still receive ``X-Internal-Api-Key`` on
    action / entitlement calls: no per-app secret to sign with, or an
    SDK too old to verify the call token."""
    if not getattr(row, "api_key_hash", None):
        return True
    ver = _vt(getattr(row, "sdk_version", None))
    return ver is None or ver < CALL_TOKEN_MIN_SDK


def mint_call_token(row, *, purpose: str) -> str | None:
    """A signed, single-purpose, 60-second token proving the request
    comes from this app's core; ``None`` when the app holds no key."""
    secret = getattr(row, "api_key_hash", None)
    if not secret:
        return None
    now = datetime.now(UTC)
    claims = {
        "iss": ISSUER,
        "aud": row.id,
        "purpose": purpose,
        "jti": secrets.token_hex(8),
        "iat": now,
        "exp": now + timedelta(seconds=CALL_TOKEN_TTL_SECONDS),
    }
    return jwt.encode(claims, secret, algorithm="HS256")


def call_headers(row, *, purpose: str) -> dict[str, str]:
    """Transport auth for a core → app call: the call token, plus the
    site key only for apps that cannot verify one yet."""
    headers: dict[str, str] = {}
    token = mint_call_token(row, purpose=purpose)
    if token:
        headers[CALL_TOKEN_HEADER] = token
    if needs_legacy_site_key(row):
        from core.config import settings

        if settings.internal_api_key:
            headers["X-Internal-Api-Key"] = settings.internal_api_key
    return headers
