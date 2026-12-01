# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0
"""Signed licences and trials, checked offline.

A licence is signed offline by its publisher and checked offline by the app
(no phone-home; air-gapped sites work)::

    onvl1.<base64url(payload JSON)>.<base64url(ed25519 signature)>

The signature covers ``onvl1.<payload part>``. The payload::

    {"kid": "k1", "lid": "<licence id>", "licensee": "...",
     "features": ["my-app"], "limits": {"cameras": 16},
     "iat": 1795900000, "exp": 1827436000 | null, "trial": false,
     "server": "ABCD-EFGH-JKLM-NPQR" | absent}

``server`` binds the licence to one OpenNVR server: core's server ID, which
core derives from its own secret and shows beside the licence box. A licence
with ``server`` is refused on any other server, and on a core too old to say
its ID. A licence without it works on any server. It is a soft lock: a copied
server copies its ID too; the licence terms are the real limit.

Trial keys: an app may also trust keys that sign trials only (an online
service that hands out extended trials after an email check holds one). A
licence signed with a trial key is accepted only when it is a trial, is made
out to one server, and runs no longer and allows no more than the app's caps
(``trial_caps``). A leaked trial key can then make nothing but small, short
trials for one server each.

``kid`` names the public key it verifies with (keys are rotated by shipping
a new key with an app update); ``lid`` can be revoked by a list shipped the
same way.

A built-in trial needs no signature: the administrator starts it from core
(the licence key ``trial``), and the app applies its own terms (days,
limits) from the first start. The start is kept in the app's store and,
through core, in core's record of the last verdict (``previous``), so
reinstalling the app cannot start it again. A clock set back past the latest
time seen counts as expired, and a trial record that ends later than any
trial could is refused (it was edited).

Every function returns a verdict as core expects it from
``POST /entitlement/verify``: ``{"valid", "plan", "expires_at", "message",
"limits"}``.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

PREFIX = "onvl1"
TRIAL_KEY = "trial"
#: A clock may drift; set back by more than this, it is not trusted.
CLOCK_SLACK = timedelta(hours=1)


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def verdict(valid: bool, *, plan: str | None = None, expires: datetime | None = None,
            message: str = "", limits: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "valid": bool(valid),
        "plan": plan,
        "expires_at": expires.astimezone(UTC).isoformat().replace("+00:00", "Z") if expires else None,
        "message": message,
        "limits": limits or {},
    }


# ── signing (the publisher's offline tool) ───────────────────────────────


def sign_licence(private_key: Ed25519PrivateKey, payload: dict[str, Any]) -> str:
    body = _b64e(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    sig = private_key.sign(f"{PREFIX}.{body}".encode())
    return f"{PREFIX}.{body}.{_b64e(sig)}"


# ── checking ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Licence:
    kid: str
    lid: str
    licensee: str
    features: tuple[str, ...]
    limits: dict[str, Any]
    expires: datetime | None
    trial: bool
    server: str | None = None
    issued: datetime | None = None


def parse_licence(token: str, keys: dict[str, Ed25519PublicKey]) -> Licence:
    """The licence in ``token``, or ValueError: malformed, unknown key, or a
    signature that does not match."""
    parts = (token or "").strip().split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        raise ValueError("not a licence key")
    try:
        payload = json.loads(_b64d(parts[1]))
        sig = _b64d(parts[2])
    except (ValueError, json.JSONDecodeError) as e:
        raise ValueError("not a licence key") from e
    if not isinstance(payload, dict):
        raise ValueError("not a licence key")  # noqa: TRY004 - callers catch ValueError for any bad key
    key = keys.get(str(payload.get("kid") or ""))
    if key is None:
        raise ValueError("this licence was signed with a key this version does not know")
    try:
        key.verify(sig, f"{PREFIX}.{parts[1]}".encode())
    except InvalidSignature as e:
        raise ValueError("the licence key is not genuine") from e
    exp = payload.get("exp")
    return Licence(
        kid=str(payload["kid"]),
        lid=str(payload.get("lid") or ""),
        licensee=str(payload.get("licensee") or ""),
        features=tuple(str(f) for f in (payload.get("features") or [])),
        limits=payload.get("limits") if isinstance(payload.get("limits"), dict) else {},
        expires=datetime.fromtimestamp(int(exp), UTC) if exp else None,
        trial=bool(payload.get("trial")),
        server=normalise_server_id(payload.get("server")) or None,
        issued=datetime.fromtimestamp(int(payload["iat"]), UTC) if payload.get("iat") else None,
    )


def normalise_server_id(value: Any) -> str:
    """A server ID as compared: upper case, no spaces; dashes kept."""
    return "".join(str(value or "").split()).upper()


class TrialStore(Protocol):
    """Where an app keeps its trial start and the latest time it saw."""

    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...


def clock_ok(store: TrialStore, now: datetime) -> bool:
    """Remember the latest time seen; refuse a clock set back past it."""
    last = store.get("latest_seen")
    if last:
        seen = datetime.fromisoformat(last)
        if now < seen - CLOCK_SLACK:
            return False
        if now <= seen:
            return True
    store.set("latest_seen", now.isoformat())
    return True


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def caps_problem(trial_caps: dict[str, Any] | None) -> str | None:
    """Why ``trial_caps`` cannot bound licences signed with a trial key, or
    None. Both a length and at least one limit are required: caps without
    limits would let a trial key sign trials with no limit at all."""
    caps = trial_caps or {}
    try:
        days = int(caps.get("days") or 0)
    except (TypeError, ValueError):
        days = 0
    if days <= 0:
        return "trial_caps needs days > 0"
    limits = caps.get("limits")
    if not isinstance(limits, dict) or not limits:
        return "trial_caps needs at least one limit"
    if not all(isinstance(n, int) and n >= 0 for n in limits.values()):
        return "trial_caps limits must be whole numbers"
    return None


def check(key: str, *, feature: str, keys: dict[str, Ed25519PublicKey], store: TrialStore,
          trial_terms: dict[str, Any] | None = None, previous: dict[str, Any] | None = None,
          revoked: frozenset[str] = frozenset(), server_id: str | None = None,
          trial_keys: dict[str, Ed25519PublicKey] | None = None,
          trial_caps: dict[str, Any] | None = None,
          now: datetime | None = None) -> dict[str, Any]:
    """The verdict on ``key`` for ``feature``: a signed licence, or
    ``trial`` with this app's trial terms. ``server_id`` is the ID core
    says it has (None from a core too old to say)."""
    now = now or datetime.now(UTC)
    if not clock_ok(store, now):
        return verdict(False, message="This computer's clock is behind the time it showed before.")
    if (key or "").strip().lower() == TRIAL_KEY:
        return _trial(feature, store, trial_terms, trial_caps, previous or {}, now)
    trial_keys = trial_keys or {}
    try:
        lic = parse_licence(key, {**trial_keys, **keys})
    except ValueError as e:
        return verdict(False, message=str(e))
    if lic.kid in trial_keys and lic.kid not in keys:
        why = _trial_key_refusal(lic, trial_caps or {})
        if why:
            return verdict(False, message=f"This trial key may not issue that: {why}.")
    if lic.lid and lic.lid in revoked:
        return verdict(False, message="This licence was withdrawn.")
    if feature not in lic.features:
        return verdict(False, message=f"This licence does not include {feature}.")
    if lic.server:
        here = normalise_server_id(server_id)
        if not here:
            return verdict(False, message="This licence is for one server, and this OpenNVR is too old "
                                          "to say which server it is. Update OpenNVR, then enter the key again.")
        if here != lic.server:
            return verdict(False, message=f"This licence is for another server ({lic.server}). "
                                          f"This server's ID is {here}.")
    if lic.expires is not None and lic.expires <= now:
        return verdict(False, plan="trial" if lic.trial else "pro", expires=lic.expires,
                       message="This licence has expired.", limits=lic.limits)
    return verdict(True, plan="trial" if lic.trial else "pro", expires=lic.expires,
                   message=f"Licensed to {lic.licensee}." if lic.licensee else "", limits=lic.limits)


def _trial_key_refusal(lic: Licence, caps: dict[str, Any]) -> str | None:
    """Why a licence signed with a trial-only key is not one it may sign."""
    if caps_problem(caps):
        # No usable caps: nothing a trial key signs is accepted.
        return "anything, this app sets no trial caps"
    if not lic.trial:
        return "only trials"
    if not lic.server:
        return "only a trial for one server"
    days = int(caps.get("days") or 0)
    if lic.expires is None or lic.issued is None or lic.expires - lic.issued > timedelta(days=days):
        return f"no trial longer than {days} days"
    cap_limits = caps.get("limits") or {}
    for name, n in lic.limits.items():
        cap = cap_limits.get(name)
        if not isinstance(n, int) or cap is None or n > cap:
            return f"no more than {cap if cap is not None else 0} {name}"
    for name in cap_limits:
        if name not in lic.limits:
            return f"a trial with a limit on {name}"
    return None


def _trial(feature: str, store: TrialStore, terms: dict[str, Any] | None, caps: dict[str, Any] | None,
           previous: dict[str, Any], now: datetime) -> dict[str, Any]:
    days = int((terms or {}).get("days") or 0)
    limits = (terms or {}).get("limits") or {}
    if days <= 0:
        return verdict(False, message="No trial is offered.")
    # The longest trial that can exist here: the built-in one, or a signed
    # extended one (core records the end of both). A record ending later was
    # edited, not earned.
    longest = timedelta(days=max(days, int((caps or {}).get("days") or 0))) + CLOCK_SLACK
    name = f"trial_started:{feature}"
    started = _parse_time(store.get(name))
    # What core recorded before wins over a fresh store (a reinstall): its
    # lasting trial record first, else its last verdict, when a trial.
    prev_until = _parse_time(previous.get("trial_until"))
    if prev_until is None and previous.get("plan") == "trial":
        prev_until = _parse_time(previous.get("expires_at"))
    if (prev_until is not None and prev_until > now + longest) or (started is not None and started > now + CLOCK_SLACK):
        return verdict(False, message="The trial record is not valid.")
    if started is None and prev_until is not None:
        started = min(prev_until - timedelta(days=days), now)
        store.set(name, started.isoformat())
    if started is None:
        started = now
        store.set(name, started.isoformat())
    until = started + timedelta(days=days)
    if prev_until is not None and prev_until < until:
        until = prev_until
    if until <= now:
        return verdict(False, plan="trial", expires=until, limits=limits,
                       message="The trial has ended. Enter a licence key to continue.")
    return verdict(True, plan="trial", expires=until, limits=limits,
                   message=f"Trial until {until.date().isoformat()}.")


def public_key_from_b64(raw: str) -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(_b64d(raw))
