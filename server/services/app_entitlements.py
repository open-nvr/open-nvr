# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Licensed apps — the platform side of ``manifest.entitlement``.

An app that declares ``entitlement: license_key`` cannot be enabled
until an administrator enters a licence key AND the app itself says
the key is valid. Core is deliberately not the judge: it stores the key
(Fernet-encrypted, never returned), asks the app over its contract
surface (``POST {app}/entitlement/verify``, site-key gated like
actions) and records the verdict — status, plan, expiry, message,
limits. The verdict rides the app's live config poll so the app can
feature-gate itself, and the catalog shows it to the administrator.

Free apps (``entitlement: none``) have status ``none`` and are never
asked. Re-verification happens on every key change and on demand
(``POST /apps/{id}/license/verify``); an app that is unreachable when
asked keeps its previous verdict with a message, so a restart never
silently un-licenses a site.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.orm import Session

from core.config import settings
from services.server_identity import server_id


logger = logging.getLogger(__name__)

VERIFY_TIMEOUT_S = 10.0
STATUSES = ("none", "unverified", "valid", "invalid")


def entitlement_mode(row) -> str:
    manifest = row.manifest_json if isinstance(row.manifest_json, dict) else {}
    mode = str(manifest.get("entitlement") or "none")
    return mode if mode in ("none", "license_key") else "none"


def requires_license(row) -> bool:
    return entitlement_mode(row) == "license_key"


def entitlement_view(row) -> dict[str, Any]:
    """What the catalog, the app and ``GET /apps`` see — never the key."""
    return {
        "mode": entitlement_mode(row),
        "status": row.entitlement_status or "none",
        "plan": row.entitlement_plan,
        "expires_at": row.entitlement_expires_at.isoformat()
        if row.entitlement_expires_at else None,
        "message": row.entitlement_message or "",
        "limits": row.entitlement_limits or {},
        "checked_at": row.entitlement_checked_at.isoformat()
        if row.entitlement_checked_at else None,
        "has_license_key": bool(row.license_key_encrypted),
        # What a licence sold for one server is made out to (shown beside
        # the licence box; services/server_identity.py).
        "server_id": server_id(),
    }


def may_enable(row) -> tuple[bool, str]:
    """Whether the app may be switched on, and why not."""
    if not requires_license(row):
        return True, ""
    if row.entitlement_status == "valid":
        expires = row.entitlement_expires_at
        if expires is not None and expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)   # SQLite hands back naive
        if expires is not None and expires < datetime.now(UTC):
            return False, "the licence has expired"
        return True, ""
    if not row.license_key_encrypted:
        return False, "this app requires a licence key — enter one in the catalog"
    return False, (row.entitlement_message
                   or "the app has not accepted the licence key")


def _vault():
    from services.credential_vault_service import CredentialVaultService

    return CredentialVaultService(settings)


def store_license_key(row, license_key: str | None) -> None:
    """Set (encrypted) or clear the key; the verdict resets to
    unverified / none until the app is asked."""
    if license_key:
        row.license_key_encrypted = _vault().encrypt_token(license_key.strip())
        row.entitlement_status = "unverified"
    else:
        row.license_key_encrypted = None
        row.entitlement_status = "none"
    row.entitlement_plan = None
    row.entitlement_expires_at = None
    row.entitlement_message = None
    row.entitlement_limits = None
    row.entitlement_checked_at = None


def _stored_key(row) -> str | None:
    if not row.license_key_encrypted:
        return None
    try:
        return _vault().decrypt_token(row.license_key_encrypted)
    except Exception:  # noqa: BLE001
        logger.error("app %s: stored licence key could not be decrypted", row.id)
        return None


# ── A trial, remembered for good ────────────────────────────────────────
#
# A trial verdict's end is kept apart from the verdict itself: a later key
# (or none) replaces the verdict, but never the record that this server had
# a trial and until when. It goes to the app with every check, so a
# reinstalled app with no state of its own cannot start the trial again.


def _trial_key(app_id: str) -> str:
    return f"trial_used:{app_id}"[:50]


def _session_of(row, db=None):
    from sqlalchemy.orm import object_session

    return db or object_session(row)


def _trial_record(row, db=None) -> tuple[datetime, bool] | None:
    """``(until, built_in)`` of this server's trial of ``row`` (an
    InstalledApp), or None if it never had one. ``built_in`` is False for an
    extended trial, which only its own signed key brings back; a record from
    before core kept the difference counts as built in. In the row's own
    session."""
    import json

    from models import SecuritySetting

    sess = _session_of(row, db)
    if sess is None:
        return None
    rec = sess.query(SecuritySetting).filter(SecuritySetting.key == _trial_key(row.id)).first()
    if rec is None:
        return None
    try:
        value = json.loads(rec.json_value)
        until = datetime.fromisoformat(value["until"])
    except (ValueError, KeyError, TypeError):
        return None
    return (until if until.tzinfo else until.replace(tzinfo=UTC)), value.get("built_in") is not False


def trial_used_until(row, db=None) -> datetime | None:
    """Until when this server's trial of ``row`` ran, or None if it never
    had one."""
    rec = _trial_record(row, db)
    return rec[0] if rec else None


def _remember_trial(row, until: datetime, *, built_in: bool) -> None:
    """Kept, and only ever moved later; committed with the verdict."""
    import json

    from models import SecuritySetting

    sess = _session_of(row)
    if sess is None:
        return
    prev = trial_used_until(row, sess)
    if prev is not None and prev >= until:
        return
    rec = sess.query(SecuritySetting).filter(SecuritySetting.key == _trial_key(row.id)).first()
    value = json.dumps({"until": until.isoformat(), "built_in": built_in})
    if rec is None:
        sess.add(SecuritySetting(key=_trial_key(row.id), json_value=value))
    else:
        rec.json_value = value


def trial_view(row, db=None) -> dict[str, Any]:
    """The app's own trial terms (its manifest's ``trial``: days, limits),
    whether this server has used its trial (a trial verdict now, or core's
    lasting record of one), until when it runs or ran, and whether it can be
    picked up again: removing an app forgets its key, not its trial. Shared
    by the app and feature views."""
    manifest = row.manifest_json if isinstance(row.manifest_json, dict) else {}
    trial = manifest.get("trial")
    if not requires_license(row):
        # A free app has no trial: no need to look for a record of one
        # (this runs for every app the catalog lists).
        return {"trial": None, "trial_used": False, "trial_until": None, "trial_resumable": False}
    trial = trial if isinstance(trial, dict) else None
    rec = _trial_record(row, db)
    return {
        "trial": trial,
        "trial_used": (row.entitlement_plan or "") == "trial" or rec is not None,
        "trial_until": rec[0].isoformat() if rec else None,
        "trial_resumable": trial is not None and rec is not None and _resumable(row, *rec),
    }


def _resumable(row, until: datetime, built_in: bool) -> bool:
    """Whether storing TRIAL_KEY again carries the trial on: it still runs,
    and no other key that works (or was not checked yet) would be lost."""
    if not built_in or until <= datetime.now(UTC):
        return False
    return row.entitlement_status not in ("valid", "unverified") or _stored_key(row) == TRIAL_KEY


#: The licence key that starts an app's built-in trial (the app decides
#: what it means; opennvr_app_sdk.licensing applies its manifest's terms).
TRIAL_KEY = "trial"


def start_trial_on_upgrade(row, db=None) -> bool:
    """An installed app that is on, and whose new version needs a licence,
    starts its trial by itself instead of stopping the moment it upgrades.
    Only when it offers a trial, has no key yet and never had a trial here;
    a new install, a disabled app or a used trial is left to the admin.
    True when the trial key was stored (the caller verifies it)."""
    if not row.enabled or not requires_license(row) or row.license_key_encrypted:
        return False
    view = trial_view(row, db)
    if view["trial"] is None or view["trial_used"]:
        return False
    store_license_key(row, TRIAL_KEY)
    return True


#: Waits before each try to verify a key stored while the app was still
#: starting (it registers before its contract server answers).
VERIFY_SOON_DELAYS_S = (5.0, 15.0, 30.0, 60.0, 120.0)


async def verify_soon(app_id: str, session_factory=None,
                      delays: tuple[float, ...] = VERIFY_SOON_DELAYS_S) -> str | None:
    """Ask the app about its stored key until it answers (valid or
    invalid), trying after each delay; the status reached. An app that
    never answers is left "unverified" for the daily re-check."""
    from models import InstalledApp

    if session_factory is None:
        from core.database import SessionLocal as session_factory
    status = None
    for delay in delays:
        await asyncio.sleep(delay)
        try:
            with session_factory() as db:
                row = db.get(InstalledApp, app_id)
                if row is None:
                    return None
                await verify_with_app(row)
                db.commit()
                status = row.entitlement_status
        except Exception:  # noqa: BLE001 - a failed try is retried, never raised
            logger.warning("app %s: licence verify after registration failed", app_id, exc_info=True)
            continue
        if status in ("valid", "invalid"):
            return status
    return status


def _unreachable_message(exc: Exception) -> str:
    """Why the licence could not be checked, for an administrator. The
    exception itself is in core's log."""
    if isinstance(exc, httpx.TimeoutException):
        return "the licence could not be checked: the app did not answer in time"
    if isinstance(exc, httpx.TransportError):
        return "the licence could not be checked: the app is not running"
    return f"the licence could not be checked: {exc}"[:500]


async def verify_with_app(row) -> dict[str, Any]:
    """Ask the app; record and return its verdict.

    Transport failure keeps the previous status (an unreachable app is
    not an invalid licence) and records the failure in ``message``.
    """
    now = datetime.now(UTC)
    if not requires_license(row):
        row.entitlement_status = "none"
        row.entitlement_checked_at = now
        return entitlement_view(row)
    key = _stored_key(row)
    if not key:
        row.entitlement_status = "none"
        row.entitlement_message = "no licence key stored"
        row.entitlement_checked_at = now
        return entitlement_view(row)
    from services.app_user_context import call_headers

    headers = call_headers(row, purpose="entitlement")
    # What core recorded last time, so an app that lost its own state (a
    # reinstall) still knows, e.g., that a trial was used and until when.
    trial_until = trial_used_until(row)
    previous = {
        "status": row.entitlement_status or "none",
        "plan": row.entitlement_plan,
        "expires_at": row.entitlement_expires_at.isoformat() if row.entitlement_expires_at else None,
        "trial_until": trial_until.isoformat() if trial_until else None,
    }
    try:
        async with httpx.AsyncClient(timeout=VERIFY_TIMEOUT_S) as client:
            resp = await client.post(f"{row.url.rstrip('/')}/entitlement/verify",
                                     json={"license_key": key, "previous": previous,
                                           "server_id": server_id()},
                                     headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        verdict = resp.json()
        if not isinstance(verdict, dict):
            raise RuntimeError("non-object verdict")
    except Exception as exc:
        logger.warning("app %s: licence verification unreachable: %s", row.id, exc)
        if row.entitlement_status in ("none", "unverified"):
            row.entitlement_status = "unverified"
        row.entitlement_message = _unreachable_message(exc)
        row.entitlement_checked_at = now
        return entitlement_view(row)

    row.entitlement_status = "valid" if verdict.get("valid") else "invalid"
    row.entitlement_plan = (str(verdict.get("plan") or "")[:100]) or None
    row.entitlement_message = (str(verdict.get("message") or "")[:500]) or None
    limits = verdict.get("limits")
    row.entitlement_limits = limits if isinstance(limits, dict) else None
    expires = verdict.get("expires_at")
    row.entitlement_expires_at = None
    if isinstance(expires, str) and expires:
        try:
            dt = datetime.fromisoformat(expires.replace("Z", "+00:00"))
            row.entitlement_expires_at = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            pass
    row.entitlement_checked_at = now
    if row.entitlement_plan == "trial" and row.entitlement_expires_at is not None:
        _remember_trial(row, row.entitlement_expires_at, built_in=key == TRIAL_KEY)
    return entitlement_view(row)
