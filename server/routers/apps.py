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
App Registry Router — the missing seam from App SDK spec §05.

Apps built on the OpenNVR App SDK self-register on boot
(``POST /apps/register``), exactly the shape adapters already use
against KAI-C. The registry stores the ``AppManifest.to_dict()``
snapshot plus operator config, and because ``manifest.params`` is
typed and declarative, ``PUT /apps/{id}/config`` validates without any
app-specific code (see :func:`validate_app_config`).

Routes (mounted under ``/api/v1``):

- ``GET  /apps``                 — catalog listing
- ``POST /apps/register``        — app calls this on boot (upsert)
- ``POST /apps/{id}/enable``     — operator toggles
- ``POST /apps/{id}/disable``
- ``PUT  /apps/{id}/config``     — validated vs manifest.params
- ``GET  /apps/{id}/status``     — proxies the app's /health + /state
"""

import ipaddress
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.auth import get_current_active_user, get_current_admin, principal_for_bearer
from core.database import get_db
from core.permissions import RequirePermission
from core.site_key import is_site_key
from models import AppInstallIntent, InstalledApp, User
from services.enrichment_backfill import FOOTAGE_APP_ID, forget_backfill_switch
from services.owner import actor_label as _actor_label, is_admin as _is_admin, public_name as _public_name
from services.app_keys import (
    AppPrincipal, issue_key, looks_like_app_key,
    resolve_app_key, revoke_key,
)
from services.app_tls import app_verify
from services.audit_service import write_audit_log
from services.app_entitlements import (
    entitlement_view, may_enable, start_trial_on_upgrade, store_license_key, trial_view, verify_soon,
    verify_with_app,
)
from services import app_egress
from services.app_egress import egress_view

# The one-click install/uninstall endpoints require this RBAC permission
# (in addition to the APPS_INSTALL_ENABLED opt-in). Reused as a FastAPI
# dependency on each mutating route below.
require_apps_install = RequirePermission("apps.install")

router = APIRouter(prefix="/apps", tags=["apps"])

logger = logging.getLogger(__name__)

# Seconds allowed for each proxied call to the app's /health and /state.
STATUS_PROBE_TIMEOUT_S = 3.0
# Actions can do real work (a footage query over SQLite); more generous
# than a health probe, still bounded so a hung app can't pin a worker.
ACTION_PROXY_TIMEOUT_S = 10.0
# How often the app's own config poll is allowed to write `last_seen`.
# The SDK polls every ~10s; the freshness windows that read this column
# are minutes wide, so a write per poll would be pure DB churn.
APP_SEEN_WRITE_EVERY = timedelta(seconds=30)


# ── App Store index (the "discover" half of the catalog) ───────────
#
# GET /apps/index reads a curated, product-owned YAML of installable
# apps (server/config/apps_index.yml) — the browse-and-install door,
# distinct from the installed_apps registry that /apps lists. The
# loader mirrors ai_models._load_use_case_map exactly: curated yaml →
# lru_cache → validated pydantic. Cross-referencing against
# installed_apps happens per request in the route, not in the cache.

APPS_INDEX_PATH = Path(__file__).resolve().parent.parent / "config" / "apps_index.yml"


class InstallSpec(BaseModel):
    """The exact copy-paste an operator runs to install one app: a
    docker-compose service block and the ``docker compose ... up``
    command that brings it up. No secrets — compose references
    ``${INTERNAL_API_KEY}`` from the operator's .env."""

    compose: str
    command: str


class IndexEntry(BaseModel):
    """One installable app in the store index — seeded from a shipped
    example's AppManifest (id/name/summary/category/version/
    requires_tasks/emits) plus store-only fields (image, docs_url,
    install). ``build_context`` is present while app images aren't yet
    published to GHCR (see apps_index.yml header) and is optional so it
    can drop out once they are; it is intentionally NOT part of the
    frontend response contract below."""

    id: str
    name: str
    summary: str
    category: str
    version: str
    # "installable" (default): a shipped image + compose service the
    # one-click installer applies. "external": a listing that links out
    # — a third-party app distributed elsewhere; the catalog shows
    # "Learn more" and never offers Install.
    kind: str = "installable"
    image: str | None = None
    external_url: str | None = None
    # Commerce, mirroring the manifest: free | paid | subscription |
    # contact, a human price line, and whether enabling needs a licence.
    pricing: str = "free"
    price_note: str = ""
    entitlement: str = "none"
    # Where an administrator asks for a longer trial of a licensed app: a
    # page the app's card links to with ?feature=<app id>&server=<server
    # ID>. Set here, in the reviewed catalog, never taken from the app's
    # own manifest; https only. Core never calls it.
    trial_request_url: str | None = None
    author: str = ""
    # Catalog curation (reviewer-set, never by the submitter's manifest):
    # ``verified`` = the maintainers vouch for the author (identity
    # confirmed, image reproducible from the linked source); ``featured``
    # = shown in the Featured row at the top of the catalog.
    verified: bool = False
    featured: bool = False
    # Catalog policy (docs/APP_LISTING_TERMS.md): an installable app is
    # open source under the open-nvr organisation — ``source`` is that
    # repository (or a path in this one), ``contact`` reaches its
    # maintainer, and ``network_egress`` lists every host it talks to
    # ([] = never leaves the site). The card shows all three.
    source: str | None = None
    contact: str | None = None
    network_egress: list[str] = []
    # The one exception to the open-source rule: a first-party app
    # (author OpenNVR) may be ``proprietary`` — an image built and signed
    # by the org's CI, with no ``source``. Absent = open source. The card
    # says which; scripts/validate_apps_index.py enforces who may.
    license: str | None = None
    # Who signs the image (scripts/app-installer/signing.py). Absent for
    # ghcr.io/open-nvr images — the org's CI signs those; declared
    # ({identity: <regexp>, issuer}) for an image built elsewhere.
    signing: dict[str, str] | None = None
    # "registry": the app's own repository releases it, and the update
    # runner moves sites to each release (docs/design/app-updates-from-
    # registry.md). Absent: it changes with OpenNVR releases.
    updates: str | None = None
    # Editorial popularity rank, 0-100, set by the maintainers — NOT a
    # measured install count. OpenNVR deployments never phone home (the
    # egress proxy exists precisely so apps cannot), so there is no
    # telemetry to count installs with, and inventing a number would be
    # a lie told in a security product. Absent = unranked; the catalog
    # sorts those last and never renders a fake total.
    popularity: int | None = None
    # Listing screenshots as paths inside the frontend build
    # (app/public/app-screenshots/<id>/...), served by core's static
    # route. Deliberately NOT remote URLs: a third-party image would
    # leak every catalog viewer's IP to that host and would not load at
    # all on an air-gapped site — both of which this product promises
    # against everywhere else.
    screenshots: list[str] = []
    requires_tasks: list[str] = []
    # RFC-0002 Phase 3 (decision 7): KAI-C adapters that must be
    # provisioned with the app; the reconciler ups + refcounts them.
    requires_adapters: list[str] = []
    emits: list[str] = []
    docs_url: str
    install: InstallSpec | None = None
    build_context: str | None = None
    # Optional sha256 digest the reconciler pins the image to. When
    # present, the one-click installer deploys ``image@sha256:...`` for
    # supply-chain integrity; when absent, the reconciler logs a loud
    # "UNPINNED — dev only" warning. Not for production without a digest.
    image_digest: str | None = None

    @model_validator(mode="after")
    def _shape_by_kind(self) -> "IndexEntry":
        if self.kind not in ("installable", "external"):
            raise ValueError("kind must be 'installable' or 'external'")
        if self.kind == "installable" and (not self.image or self.install is None):
            raise ValueError("installable entries need image + install")
        if self.kind == "external" and not (self.external_url or "").startswith("https://"):
            raise ValueError("external entries need an https:// external_url")
        if self.pricing not in ("free", "paid", "subscription", "contact"):
            raise ValueError("pricing must be free | paid | subscription | contact")
        if self.entitlement not in ("none", "license_key"):
            raise ValueError("entitlement must be none | license_key")
        if self.trial_request_url is not None and not self.trial_request_url.startswith("https://"):
            raise ValueError("trial_request_url must be an https:// URL")
        return self


def _signed_by(entry: IndexEntry) -> str | None:
    """Who the installer expects to have signed the image: ``"OpenNVR CI"``
    for the org's own images, the declared identity for others, ``None``
    when unsigned (only ever deploys with INSTALLER_SIGNATURES=off)."""
    if entry.kind == "external":
        return None
    if entry.signing and entry.signing.get("identity"):
        return str(entry.signing["identity"])
    if (entry.image or "").startswith("ghcr.io/open-nvr/"):
        return "OpenNVR CI"
    return None


@lru_cache(maxsize=1)
def _load_apps_index() -> list[IndexEntry]:
    """Load the curated index, skipping invalid ENTRIES.

    One malformed entry (a bad community merge that slipped past
    scripts/validate_apps_index.py) must degrade to "that card is
    missing + an error log" — not 500 the whole store page AND every
    install endpoint. A missing/unparseable FILE still raises: that's a
    broken deploy, not a broken entry."""
    raw = yaml.safe_load(APPS_INDEX_PATH.read_text()) or []
    entries: list[IndexEntry] = []
    for item in raw:
        try:
            entries.append(IndexEntry(**item))
        except Exception:
            bad_id = item.get("id") if isinstance(item, dict) else None
            logger.error(
                "apps_index.yml: skipping invalid entry %r — run "
                "scripts/validate_apps_index.py",
                bad_id,
                exc_info=True,
            )
    return entries


# ── Config validation (pure, reusable by the SDK conformance kit) ──

# Manifest param "type" names → Python types accepted on the wire.
# "float" accepts int too (JSON has one number type); bool is excluded
# from the numeric checks because bool is a subclass of int in Python.
_PRIMITIVE_TYPES: dict[str, tuple[type, ...]] = {
    "str": (str,),
    "int": (int,),
    "float": (int, float),
    "bool": (bool,),
    "list": (list,),
    "dict": (dict,),
}


def _is_point(p: Any) -> bool:
    return (isinstance(p, (list, tuple)) and len(p) == 2
            and all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in p))


def _is_hsv(value: Any) -> bool:
    """One HSV bound on OpenCV's 8-bit scale.

    Hue is 0-179 there, not 0-360 — the halved-degree convention of
    ``cv2.cvtColor(..., COLOR_BGR2HSV)`` on a uint8 image. A range
    written in degrees would pass any looser check and then silently
    match nothing at all.
    """
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return False
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value):
        return False
    h, sat, val = value
    return 0 <= h <= 179 and 0 <= sat <= 255 and 0 <= val <= 255


def _value_matches_type(value: Any, type_name: str) -> bool:
    """True when ``value`` is acceptable for a manifest param ``type``.

    Dotted UI-schema types are what the catalog's geometry editor
    writes and the SDK's ``geometry`` module reads:

    * ``geometry.polygon`` — a list of ``[x, y]`` points (unit space).
      The editor saves while a zone is still being drawn, so the point
      COUNT is the app's to judge; an empty list clears the zone.
    * ``geometry.tripwire`` — ``{"a": [x, y], "b": [x, y],
      "count_direction": both|a_to_b|b_to_a}`` (``Tripwire.from_config``);
      ``null`` clears it.
    * ``color.hsv_range`` — ``{"low": [h, s, v], "high": [h, s, v]}`` as
      the catalog's colour picker writes it, on OpenCV's 8-bit scale
      (hue 0-179, NOT 0-360). ``{}`` or ``null`` means unset.

    Other dotted types are list-shaped by convention. Unknown plain
    type names are not blocked.
    """
    if type_name == "geometry.tripwire":
        if value is None:
            return True
        return (isinstance(value, dict)
                and _is_point(value.get("a")) and _is_point(value.get("b"))
                and value.get("count_direction", "both") in ("both", "a_to_b", "b_to_a"))
    if type_name == "geometry.polygon":
        return isinstance(value, list) and all(_is_point(p) for p in value)
    if type_name == "color.hsv_range":
        if value is None or value == {}:
            return True         # unset: fall back to whatever else is configured
        if not isinstance(value, dict):
            return False
        return all(_is_hsv(value.get(k)) for k in ("low", "high"))
    if "." in type_name:
        return isinstance(value, list)
    expected = _PRIMITIVE_TYPES.get(type_name)
    if expected is None:
        return True
    if type_name in ("int", "float") and isinstance(value, bool):
        return False
    return isinstance(value, expected)


def validate_app_config(manifest: dict, config: dict) -> list[str]:
    """Validate operator ``config`` against ``manifest["params"]``.

    Returns a list of human-readable error strings (empty ⇒ valid):

    - config keys not declared in the manifest;
    - params with ``required=True`` and no default that are absent;
    - values whose type doesn't match the param ``type`` name;
    - values outside a declared ``choices`` set;
    - ``per_camera=True`` params must be a dict keyed by camera id
      whose values each pass the type check.
    """
    errors: list[str] = []
    params: dict[str, dict] = {
        p["name"]: p
        for p in (manifest.get("params") or [])
        if isinstance(p, dict) and "name" in p
    }

    unknown = sorted(set(config) - set(params))
    if unknown:
        errors.append(f"unknown config keys: {', '.join(unknown)}")

    for name, param in params.items():
        if name not in config:
            if param.get("required") and param.get("default") is None:
                errors.append(f"missing required param: {name}")
            continue

        value = config[name]
        type_name = str(param.get("type", ""))

        if param.get("per_camera"):
            if not isinstance(value, dict):
                errors.append(
                    f"param '{name}' is per_camera and must be a dict "
                    "keyed by camera id"
                )
                continue
            for camera_id, camera_value in value.items():
                if not _value_matches_type(camera_value, type_name):
                    errors.append(
                        f"param '{name}' for camera '{camera_id}' must be "
                        f"of type {type_name}"
                    )
            continue

        if not _value_matches_type(value, type_name):
            errors.append(f"param '{name}' must be of type {type_name}")
            continue

        if (bad := _not_a_choice(value, param)) is not None:
            errors.append(bad)

    return errors


def _not_a_choice(value, param: dict) -> str | None:
    """Reject a value the app said it would never accept.

    A ``choices`` param is a closed set — the form offers a select, but
    the API is the real boundary, and an app that receives a value it
    never declared will at best ignore it and at worst fall over on a
    thread where nobody sees it.
    """
    choices = param.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    allowed = [c.get("value") if isinstance(c, dict) else c for c in choices]
    # Numbers compare across int/float (0 and 0.0 are the same choice);
    # bool is excluded because in Python `True == 1`, and a boolean
    # sneaking past an integer choice set is the kind of thing that
    # only shows up in production.
    for candidate in allowed:
        if candidate == value and isinstance(candidate, bool) == isinstance(value, bool):
            return None
    shown = ", ".join(repr(c) for c in allowed)
    return f"param '{param['name']}' must be one of: {shown}"



def _per_camera_param_names(manifest: dict) -> set[str]:
    return {
        p["name"]
        for p in (manifest.get("params") or [])
        if isinstance(p, dict) and "name" in p and p.get("per_camera")
    }


def _scope_per_camera_config(manifest: dict, config: dict,
                             scope: set[int] | None) -> dict:
    """``config`` with every ``per_camera`` param trimmed to the camera
    keys inside ``scope`` (None = unrestricted)."""
    if scope is None:
        return config
    from services.camera_scope import in_scope

    out = dict(config)
    for name in _per_camera_param_names(manifest):
        value = out.get(name)
        if isinstance(value, dict):
            out[name] = {k: v for k, v in value.items() if in_scope(scope, k)}
    return out


#: What a non-superuser is shown in place of a stored secret. A secret is
#: write-only for them, ``apps.manage`` holders included: they may set a new
#: value, and a mask saved back keeps the stored one (:func:`_restore_masked`).
SECRET_MASK = "********"
#: Config keys, at any depth, whose string values are treated as secrets
#: even when the manifest does not say so (a bot token inside a channel
#: list, an MQTT password, a webhook key).
_SECRET_KEY_RE = re.compile(
    r"(token|password|passwd|passphrase|secret|api[_-]?key|private[_-]?key|credential|authorization)", re.I)


def _secret_param_names(manifest: dict) -> set[str]:
    """Params the manifest marks secret (``secret: true``, or a
    ``password`` / ``secret`` type)."""
    out: set[str] = set()
    for param in manifest.get("params") or []:
        if not (isinstance(param, dict) and param.get("name")):
            continue
        if param.get("secret") is True or str(param.get("type") or "").lower() in ("password", "secret"):
            out.add(str(param["name"]))
    return out


def _redact_value(value: Any, secret: bool = False) -> Any:
    if isinstance(value, dict):
        return {k: _redact_value(v, secret or bool(_SECRET_KEY_RE.search(str(k))))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(v, secret) for v in value]
    if secret and isinstance(value, str) and value:
        return SECRET_MASK
    return value


def _redact_config(manifest: dict, config: dict) -> dict:
    """``config`` with every secret string replaced by :data:`SECRET_MASK`.

    Site-wide settings are shown read-only to users who are not
    superusers; the secrets among them (an alert channel's bot token, a
    relay's password) are not theirs to read."""
    secret_names = _secret_param_names(manifest)
    return {k: _redact_value(v, k in secret_names or bool(_SECRET_KEY_RE.search(str(k))))
            for k, v in (config or {}).items()}


def _restore_masked(manifest: dict, stored: dict, incoming: dict) -> dict:
    """``incoming`` with every :data:`SECRET_MASK` put back to the stored
    value at the same place. The mask is what a reader was shown, never a
    value to keep: whoever saves a form holding one (any caller, any
    permission) leaves that secret as it was. A mask with nothing stored
    behind it becomes an empty string."""
    secret_names = _secret_param_names(manifest)

    def walk(new: Any, old: Any, secret: bool) -> Any:
        if isinstance(new, dict):
            old = old if isinstance(old, dict) else {}
            return {k: walk(v, old.get(k), secret or bool(_SECRET_KEY_RE.search(str(k))))
                    for k, v in new.items()}
        if isinstance(new, list):
            old = old if isinstance(old, list) else []
            return [walk(v, old[i] if i < len(old) else None, secret)
                    for i, v in enumerate(new)]
        if secret and new == SECRET_MASK:
            return old if isinstance(old, str) else ""
        return new

    stored = stored or {}
    return {k: walk(v, stored.get(k), k in secret_names or bool(_SECRET_KEY_RE.search(str(k))))
            for k, v in (incoming or {}).items()}


def _config_view(principal: Any, row: InstalledApp, db: Session,
                 visible: Any = None) -> dict:
    """The config of ``row`` as ``principal`` may read it.

    * the site key (``None``): all of it, as platform components need;
    * an app key: its own app's, trimmed to the cameras picked for it,
      and nothing of any other app's;
    * a superuser: all of it;
    * any other user: trimmed to the cameras they can see, secrets masked.

    ``visible`` is a callable returning the user's visible camera ids,
    so a listing works it out once."""
    config = row.config_json or {}
    manifest = row.manifest_json or {}
    if principal is None:
        return config
    if isinstance(principal, AppPrincipal):
        if principal.app_id != row.id:
            return {}
        from services.skill_assignments import picked_camera_ids as _picked

        return _scope_per_camera_config(manifest, config, _picked(db, row.id))
    if getattr(principal, "is_superuser", None) is True:
        return config
    if isinstance(principal, User):
        if visible is None:
            from services.camera_scope import visible_camera_ids

            scope = visible_camera_ids(db, principal)
        else:
            scope = visible()
        scoped = _scope_per_camera_config(manifest, config, scope)
        # An administrator reads the app's secrets; its cameras stay those
        # it is granted (single-superuser plan, D5).
        return scoped if _is_admin(principal) else _redact_config(manifest, scoped)
    return {}


def _serialize_for(principal: Any, row: InstalledApp, db: Session,
                   visible: Any = None) -> dict[str, Any]:
    """:func:`_serialize_app` with the config ``principal`` may read."""
    item = _serialize_app(row)
    item["config"] = _config_view(principal, row, db, visible)
    return item


def _keep_unseen_cameras(manifest: dict, stored: dict, incoming: dict,
                         seen: set[int] | None) -> dict:
    """``incoming`` with every ``per_camera`` entry for a camera outside
    ``seen`` (None = unrestricted) put back to its stored value.

    For an ``apps.manage`` holder who is not a superuser: they read the
    config trimmed to the cameras they can see, so a camera missing from
    their save is one they never saw, not one they emptied, and an entry
    they send for such a camera is not theirs to set."""
    if seen is None:
        return incoming
    from services.camera_scope import in_scope

    out = dict(incoming)
    for name in _per_camera_param_names(manifest):
        if name not in out:
            continue
        new = out[name] if isinstance(out[name], dict) else {}
        old = stored.get(name) if isinstance(stored.get(name), dict) else {}
        kept = {k: v for k, v in new.items() if in_scope(seen, k)}
        kept.update({k: v for k, v in old.items() if not in_scope(seen, k)})
        out[name] = kept
    return out


def _merge_scoped_config(manifest: dict, stored: dict, incoming: dict,
                         manage_scope: set[int] | None) -> tuple[dict, list[str]]:
    """Apply a NON-superuser's ``incoming`` config on top of ``stored``.

    Returns ``(merged, denied)``. ``denied`` names what they may not
    change — a site-wide (non per-camera) key whose value differs, or
    a per-camera entry for a camera outside ``manage_scope`` that
    differs — and a non-empty list means the write is refused whole.

    Absence is NOT a change here: a per-camera key left out of the
    payload is untouched, and within a key the caller read a config
    trimmed to their cameras (``_scope_per_camera_config``), so a
    camera missing from their payload is one they never saw and its
    stored entry is kept. Only a camera they can manage is removed by
    omission from a key they DID send — that is them erasing their own
    zone.
    """
    from services.camera_scope import in_scope

    per_camera = _per_camera_param_names(manifest)
    # What the caller was shown of each site-wide setting: secrets masked
    # (_redact_config). Sending that back unchanged is not a change.
    shown = _redact_config(manifest, stored)
    merged = dict(stored)
    denied: list[str] = []
    for key in sorted(set(stored) | set(incoming)):
        if key not in per_camera:
            if key in incoming and incoming[key] != stored.get(key)                     and incoming[key] != shown.get(key):
                denied.append(f"'{key}' (site-wide setting)")
            continue
        if key not in incoming:
            continue            # untouched: the stored entries stand
        before = stored.get(key) if isinstance(stored.get(key), dict) else {}
        after = incoming.get(key) if isinstance(incoming.get(key), dict) else {}
        result = dict(before)
        for cam in sorted(set(before) | set(after), key=str):
            if in_scope(manage_scope, cam):
                if cam in after:
                    result[cam] = after[cam]
                else:
                    result.pop(cam, None)
            elif cam in after and after[cam] != before.get(cam):
                denied.append(f"'{key}' for camera '{cam}'")
        merged[key] = result
    return merged, denied


# ── App URL sovereignty guard (SSRF) ───────────────────────────────

# RFC1918 private ranges — a single-box / LAN deployment's app
# containers live here (or on loopback); nothing else is a legitimate
# place for an SDK app to be reached from this server.
_RFC1918_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)


def validate_app_url(url: str) -> str | None:
    """Return an operator-facing error string if ``url`` is not a safe
    app base URL, or ``None`` when it is acceptable.

    ``GET /apps/{id}/status`` server-side fetches ``{url}/health`` and
    ``{url}/state`` and reflects the bodies to the caller, so an
    arbitrary registered URL is an SSRF primitive. This guard mirrors
    the V-022 sovereignty precedent in ``kai-c/kai_c/sovereignty.py``
    (adapters must live on this machine / the operator's own network):

    - scheme must be ``http`` or ``https`` and a hostname is required;
    - IP literals: loopback (``127/8``, ``::1``) and RFC1918 private
      (``10/8``, ``172.16/12``, ``192.168/16``) are allowed; link-local
      ``169.254/16`` (cloud metadata) and all public addresses are
      refused;
    - hostnames: ``localhost`` and single-label Docker service names
      (no dots, e.g. ``loitering``) are allowed; dotted FQDNs are
      refused.

    Pure — no DNS resolution, so the answer can't be spoofed by a
    resolver and the check is safe to run per request.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return f"app url {url!r}: scheme must be http or https"
    host = parsed.hostname
    if not host:
        return f"app url {url!r}: hostname is required"

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # A name, not an IP literal: localhost or a single-label Docker
        # service name only. Dotted FQDNs point off-box.
        if host == "localhost" or "." not in host:
            return None
        return (
            f"app url {url!r}: host {host!r} is a dotted hostname; only "
            "localhost, single-label Docker service names, loopback, or "
            "RFC1918 private IPs are allowed"
        )

    if ip.is_link_local:
        return (
            f"app url {url!r}: host {host!r} is link-local "
            "(169.254/16 — cloud metadata range) and is refused"
        )
    if ip.is_loopback:
        return None
    if ip.version == 4 and any(ip in net for net in _RFC1918_NETS):
        return None
    return (
        f"app url {url!r}: host {host!r} is not a loopback or RFC1918 "
        "private address"
    )


# ── Registration auth (user JWT or service key) ────────────────────

# Registration is a service-to-service call: SDK apps boot with only
# the deployment's INTERNAL_API_KEY (the same secret adapters use
# against KAI-C), not a user JWT. ``POST /apps/register`` therefore
# accepts EITHER a normal user bearer token OR an ``X-Internal-Api-Key``
# header matching ``settings.internal_api_key``. Every other route
# (enable/disable/config/status) is an operator action and stays
# strictly user-authenticated via ``get_current_active_user``.

# auto_error=False: a missing Authorization header must fall through to
# the service-key check instead of short-circuiting with a 403.
_optional_bearer = HTTPBearer(auto_error=False)


class PluginBootstrap:
    """A registration with an app's bootstrap token
    (services/pro_features.py): it may register the one app id the token
    was written for, and is given that app's key. Nothing else."""

    def __init__(self, token: str) -> None:
        self.token = token


def get_register_principal(
    request: Request,
    x_internal_api_key: str | None = Header(default=None, alias="X-Internal-Api-Key"),
    x_plugin_token: str | None = Header(default=None, alias="X-OpenNVR-Plugin-Token"),
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_bearer),
    db: Session = Depends(get_db),
) -> User | AppPrincipal | PluginBootstrap | None:
    """Authenticate a registration call.

    Returns the ``User`` for the JWT path, or ``None`` for the
    service-key path (audit-logged as the ``app-sdk`` service
    identity), or a :class:`PluginBootstrap` for a plugin's bootstrap
    token (checked against the app id in the body). Raises 401 when no
    credential is valid.
    """
    if x_plugin_token and not x_internal_api_key and credentials is None:
        return PluginBootstrap(x_plugin_token)
    return _service_or_user_principal(x_internal_api_key, credentials, db, request)


def _service_or_user_principal(
    x_internal_api_key: str | None,
    credentials: HTTPAuthorizationCredentials | None,
    db: Session,
    request: Request,
) -> User | AppPrincipal | None:
    """Shared body of the two service-capable principals.

    Three credential kinds, checked in this order:

    * an **app key** (``oak_…``, in either header) → :class:`AppPrincipal`
      for that app — it may read its own registry rows and re-register;
    * the deployment's ``INTERNAL_API_KEY`` → ``None`` (platform
      service identity, unscoped);
    * a user JWT → the ``User``.
    """
    bearer = credentials.credentials if credentials is not None else None
    for candidate in (x_internal_api_key, bearer):
        if looks_like_app_key(candidate):
            row = resolve_app_key(db, candidate)
            if row is not None:
                return AppPrincipal(app_id=row.id)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or revoked app key",
            )

    if x_internal_api_key is not None:
        # Refused on requests through the public edge (core.site_key).
        if is_site_key(x_internal_api_key, request):
            from services import site_key_usage

            site_key_usage.note(request)
            return None  # service identity
        # The SDK sends its one token as BOTH headers (it can't know
        # which kind the operator provisioned) — a non-matching key
        # only fails the request when there's no bearer to fall back to.
        if credentials is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid internal API key",
            )

    if credentials is not None:
        # Exactly what get_current_user checks: an API token's route table
        # and scopes; a JWT's token version, active account and MFA wall.
        return principal_for_bearer(request, db, credentials.credentials)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Provide a bearer token, an app key, or X-Internal-Api-Key",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _own_app_only(principal, app_id: str) -> None:
    """An app key reads ITS OWN registry rows and nothing else."""
    if isinstance(principal, AppPrincipal) and principal.app_id != app_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An app key may only access its own app",
        )


def get_read_principal(
    request: Request,
    x_internal_api_key: str | None = Header(default=None, alias="X-Internal-Api-Key"),
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_bearer),
    db: Session = Depends(get_db),
) -> User | AppPrincipal | None:
    """Authenticate a READ-ONLY registry call (``GET /apps`` and
    ``GET /apps/{id}/status``).

    Mirrors :func:`get_register_principal` exactly — same constant-time,
    empty-key-safe compare, same JWT fallback — but is a *separate*
    dependency so it reads clearly at the call sites as "reads only".
    A registered SDK app / a companion service (e.g. the OpenNVR Agent)
    needs to *see* the catalog and probe an app's health to relay its
    state conversationally; it holds only the deployment's
    ``INTERNAL_API_KEY``, not a user JWT.

    Returns the ``User`` for the JWT path, or ``None`` for the
    service-key path. Raises 401 when neither credential is valid. The
    write routes (enable/disable/config/register) never call this — they
    stay strictly ``get_current_active_user`` (register additionally
    accepts the key via :func:`get_register_principal`).
    """
    return _service_or_user_principal(x_internal_api_key, credentials, db, request)



# ── Request schemas / serialization ────────────────────────────────


class AppRegisterRequest(BaseModel):
    """What the SDK POSTs on boot: where the app lives + its manifest."""

    url: str
    manifest: dict[str, Any]
    # The SDK's own version, for the compatibility line in the response
    # and the audit row. Optional: older SDKs send nothing.
    sdk_version: str | None = None
    # "I hold no app key" — an app booting without a persisted key (no
    # volume, first run) registers with the site key and asks for one;
    # the registry (re)issues it. An app registering WITH its own key
    # never gets a new one back.
    wants_key: bool = False


#: The app-registry contract version the SDK negotiates against, and
#: the oldest SDK this server still speaks to. Bump API_VERSION on any
#: change to the register/config/state/actions shapes; bump
#: MIN_SDK_VERSION only when an old SDK would misbehave, not merely
#: miss a feature.
API_VERSION = "1.4"
MIN_SDK_VERSION = "0.2.0"


def _serialize_app(row: InstalledApp) -> dict[str, Any]:
    """The wire shape of one installed app (list + register response)."""
    return {
        "id": row.id,
        "name": row.name,
        "category": row.category,
        "version": row.version,
        "url": row.url,
        "enabled": bool(row.enabled),
        "status": row.status,
        "last_seen": row.last_seen,
        "manifest": row.manifest_json,
        "config": row.config_json or {},
        # What the app may do on the apps bus beyond the base set, and what
        # a newer manifest asks for that waits for approval.
        "scopes": _scopes_view(row),
        # Credential state only — the key itself is returned once, at issue.
        "has_api_key": bool(row.api_key_hash),
        "api_key_issued_at": row.api_key_issued_at,
        # Licence verdict (never the key) — services/app_entitlements.py.
        "entitlement": entitlement_view(row),
        # The app's built-in trial (its manifest's terms) and whether this
        # server used it; where to ask for a longer one (the catalog's).
        **trial_view(row),
        "trial_request_url": _trial_request_url(row.id),
        # Network: what the listing declared, what the operator allowed,
        # what the proxy refused — services/app_egress.py.
        "egress": egress_view(row),
        "overlay_enabled": bool(getattr(row, "overlay_enabled", False)),
        # Whether this app takes a camera pick at all. Apps that read no
        # camera data (they act on other apps' alerts) declare False.
        "camera_picker": (row.manifest_json or {}).get("camera_picker", True) is not False,
        # Runs on every camera without a pick (the agent). The platform
        # holds its picks; the catalog says "All cameras" instead of
        # warning that none were selected.
        "all_cameras": (row.manifest_json or {}).get("all_cameras") is True,
        # The model skills a pick of this app brings to a camera.
        "skills": _app_tasks_of(row),
        "hardware": _hardware_of(row),
        # The copy-paste that removes this app's container when one-click
        # removal is off or refused — the catalog shows it beside the
        # refusal instead of a bare "disabled" note.
        "remove_command": removal_command(row.id),
    }


def _scopes_view(row: InstalledApp) -> dict[str, Any]:
    from services.nats_users import pending_grants, wanted_grants

    approved = getattr(row, "approved_scopes", None)
    return {
        "approved": approved if approved is not None else wanted_grants(row.manifest_json),
        "pending": pending_grants(row.manifest_json, approved),
    }


def _trial_request_url(app_id: str) -> str | None:
    """The catalog's extended-trial page for ``app_id``, or None."""
    try:
        entries = _load_apps_index()
    except Exception:  # noqa: BLE001 - a broken index is reported elsewhere
        return None
    for entry in entries:
        if entry.id == app_id:
            return entry.trial_request_url
    return None


# A compose service name as the app blocks spell them: kebab-case, nothing
# a shell or ``docker compose`` could read as a flag.
_SERVICE_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def removal_command(app_id: str) -> str | None:
    """The command that removes one installed app's container from the
    OpenNVR host: ``docker compose rm -s -f <id>`` in the checkout, where
    .env carries the compose file set start.sh resolved, so Compose finds
    the service whatever overlay defines it. No ``-f``: an explicit file
    list replaces that set (see scripts/validate_apps_index.py). ``None``
    for an id that is not a compose service name — the card then shows
    no command rather than one that cannot work."""
    if not _SERVICE_ID_RE.fullmatch(app_id or ""):
        return None
    return f"docker compose rm -s -f {app_id}"


def _hardware_of(row: InstalledApp) -> dict[str, Any] | None:
    """The bar the installed app's required tasks set, and its fit on
    this box (services/hardware_profile). Required tasks only: an
    enrich task the box lacks degrades the app, it does not stop it."""
    from services.hardware_profile import describe
    manifest = row.manifest_json or {}
    tasks = manifest.get("requires_tasks") if isinstance(manifest, dict) else None
    try:
        return describe([str(t) for t in (tasks or []) if isinstance(t, str)])
    except Exception:  # noqa: BLE001
        logger.debug("hardware bar for app %s unavailable", row.id, exc_info=True)
        return None


def _app_tasks_of(row) -> list[str]:
    from services.skill_assignments import app_tasks
    return app_tasks(row.manifest_json)


def _get_app_or_404(db: Session, app_id: str) -> InstalledApp:
    row = db.query(InstalledApp).filter(InstalledApp.id == app_id).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"App '{app_id}' is not registered",
        )
    return row


# ── Routes ─────────────────────────────────────────────────────────


@router.get("")
async def list_apps(
    principal: User | None = Depends(get_read_principal),
    db: Session = Depends(get_db),
):
    """
    List all installed apps — the catalog's data source.

    Each card checks ``manifest.requires_tasks`` against
    ``GET /api/v1/adapters`` client-side to grey out apps whose model
    prerequisites aren't met.

    Requires an authenticated user OR the deployment's internal API key
    (``X-Internal-Api-Key``) — a service (the OpenNVR Agent) reads the
    catalog to relay installed apps as conversational skills. Read only;
    see :func:`get_read_principal`.
    """
    from sqlalchemy import func

    from models import Camera, SkillAssignment
    from services.skill_assignments import APP_CONSUMER_PREFIX

    # A plugin registers like an app (its own key, its licence) but is a
    # feature of OpenNVR, not an app: GET /api/v1/features shows it.
    from services.pro_features import plugin_app_ids
    plugins = plugin_app_ids()
    rows = [r for r in db.query(InstalledApp).order_by(InstalledApp.id).all() if r.id not in plugins]
    # How many live cameras each app picked, in one query — so a card
    # can say "No cameras picked" without a request per app.
    picked_counts = dict(
        db.query(SkillAssignment.consumer, func.count(func.distinct(SkillAssignment.camera_id)))
        .join(Camera, Camera.id == SkillAssignment.camera_id)
        .filter(SkillAssignment.consumer.like(f"{APP_CONSUMER_PREFIX}%"),
                Camera.deleted_at.is_(None))
        .group_by(SkillAssignment.consumer)
        .all()
    )
    visible_cache: list = []

    def _visible():
        # The caller's visible cameras, worked out once for the listing.
        if not visible_cache:
            from services.camera_scope import visible_camera_ids

            visible_cache.append(visible_camera_ids(db, principal))
        return visible_cache[0]

    out = []
    for row in rows:
        item = _serialize_for(principal, row, db, _visible)
        item["picked_cameras"] = int(picked_counts.get(f"{APP_CONSUMER_PREFIX}{row.id}", 0))
        out.append(item)
    return out


@router.get("/bus")
async def get_apps_bus(
    current_user: User = Depends(RequirePermission("apps.view")),
):
    """The apps bus and its leaf link to the platform bus, as core last
    saw it (``services/apps_bus_watch.py``). ``linked: false`` for more
    than the grace period is the "apps are up but alerts stopped"
    condition; the inbox alert says the same thing."""
    from core.config import settings
    from services import apps_bus_watch

    url = apps_bus_watch.monitor_url(settings.nats_apps_url, settings.nats_apps_monitor_url)
    return {
        "enabled": bool(settings.nats_apps_url),
        "url": settings.nats_apps_url or None,
        "monitor_url": url or None,
        **apps_bus_watch.state(),
    }


@router.get("/index")
async def get_apps_index(
    current_user: User = Depends(RequirePermission("apps.view")),
    db: Session = Depends(get_db),
):
    """
    The App Store "discover" listing — the browse-and-install catalog.

    Loads the curated ``apps_index.yml`` (product-owned editorial, one
    entry per shipped example) and cross-references the ``installed_apps``
    registry so each entry carries ``installed`` (an installed_apps row
    with that id exists) and ``enabled`` (that row's flag, or ``null``
    when not installed). The UI shows "installed" vs "available to
    install" from this alone.

    Never 404s — an entry that isn't installed simply has
    ``installed=false, enabled=null``. The index yaml ships with the
    server, so a load/validation failure is a 500 (a broken deploy),
    not an empty list.

    Requires authenticated user.
    """
    try:
        entries = _load_apps_index()
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to load apps index: {e!s}",
        )

    installed = {row.id: row for row in db.query(InstalledApp).all()}
    # Install requests the installer has not finished, so a card can say
    # "Installing…" after the operator closed the dialog or came back to
    # the page later. With one-click install off nothing carries them out.
    from core.config import settings
    requests = {
        row.id: row
        for row in db.query(AppInstallIntent).filter(AppInstallIntent.desired == "installed").all()
    } if settings.apps_install_enabled else {}
    from services.hardware_profile import describe, host_profile
    from services.update_status import app_offer, app_reports
    host = host_profile()
    # Apps released from the registry: what the host's last check found
    # (scripts/update-host.*, docs/design/app-updates-from-registry.md).
    reports = app_reports()

    # Plugins (services/pro_features.py) are part of OpenNVR, not apps:
    # they install from their feature's page and Settings → Plugins. Their
    # entries stay in the index for the installer and the update runner.
    from services.pro_features import plugin_app_ids
    plugins = plugin_app_ids()

    apps: list[dict[str, Any]] = []
    for entry in entries:
        if entry.id in plugins:
            continue
        row = installed.get(entry.id)
        apps.append(
            {
                "id": entry.id,
                "name": entry.name,
                "summary": entry.summary,
                "category": entry.category,
                "version": entry.version,
                "kind": entry.kind,
                "image": entry.image,
                "external_url": entry.external_url,
                "pricing": entry.pricing,
                "price_note": entry.price_note,
                "entitlement": entry.entitlement,
                "author": entry.author,
                "verified": entry.verified,
                "featured": entry.featured,
                "popularity": entry.popularity,
                "screenshots": entry.screenshots,
                "source": entry.source,
                "license": entry.license,
                "contact": entry.contact,
                "network_egress": entry.network_egress,
                # Signed: the one-click installer verifies a Sigstore
                # signature from this identity before any pinned install.
                "signed_by": _signed_by(entry),
                "requires_tasks": entry.requires_tasks,
                # Derived from the tasks, never declared: the bar those
                # tasks set in tasks.yml and whether this box meets it.
                "hardware": describe(list(entry.requires_tasks or []), host),
                "emits": entry.emits,
                "docs_url": entry.docs_url,
                "install": {
                    "compose": entry.install.compose,
                    "command": entry.install.command,
                } if entry.install is not None else None,
                "installed": row is not None,
                "enabled": bool(row.enabled) if row is not None else None,
                "install_request": _install_request(requests.get(entry.id)) if row is None else None,
                "updates": entry.updates,
                # The release this site runs and the newest it may move to
                # (None until the host has checked this app).
                "update": {
                    "installed_version": reports[entry.id].get("installed_version") or None,
                    "available": app_offer(reports[entry.id]),
                } if entry.updates == "registry" and entry.id in reports else None,
            }
        )
    return {"apps": apps}


def _install_request(intent: AppInstallIntent | None) -> dict[str, Any] | None:
    """An unfinished install request for the index card: ``pending``
    (the installer has not got to it, or is pulling) or ``failed`` (it
    retries by itself). None once applied, and when never requested."""
    if intent is None or intent.status not in ("pending", "failed"):
        return None
    return {
        "status": intent.status,
        "requested_at": intent.requested_at,
        "updated_at": intent.updated_at,
    }


def _removal_under_way(db: Session, app_id: str) -> bool:
    """Whether an administrator asked to remove ``app_id`` and the
    installer has not finished.

    Uninstall deletes the registration at once, but the container runs
    until the installer's next sweep stops it. An app that registers again
    in between would leave a row for a container that is about to go, shown
    as installed for good. Once the removal is ``applied`` the container is
    gone, so a registration after that is an app somebody started again by
    hand. With one-click install off nothing carries a removal out, so a
    request left from before holds nothing back.
    """
    from core.config import settings

    if not settings.apps_install_enabled:
        return False
    intent = db.query(AppInstallIntent).filter(AppInstallIntent.id == app_id).first()
    return intent is not None and intent.desired == "absent" and intent.status != "applied"


@router.post("/register")
async def register_app(
    request: AppRegisterRequest,
    principal: User | None = Depends(get_register_principal),
    db: Session = Depends(get_db),
):
    """
    Register (or re-register) an app — the SDK calls this on boot.

    Upserts by manifest id: url / manifest / name / version / category
    refresh on every boot, while the operator-owned ``enabled`` flag
    and ``config_json`` survive restarts.

    The app URL must pass :func:`validate_app_url` — /status later
    server-side fetches it, so off-box URLs are refused here (SSRF).

    Requires an authenticated user OR the deployment's internal API
    key (``X-Internal-Api-Key``) — registration is service-to-service;
    see :func:`get_register_principal`.
    """
    manifest = request.manifest
    missing = [key for key in ("id", "name", "version") if not manifest.get(key)]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Manifest is missing required fields: {', '.join(missing)}",
        )
    # An app key registers only the app it was minted for.
    _own_app_only(principal, str(manifest["id"]))
    # A signed-in user registers apps only with apps.install, as for
    # installing one: a registration replaces the app's address and manifest
    # (what it may do on the apps bus), and can hand out its key.
    if isinstance(principal, User):
        from core.permissions import user_has_permission

        if not user_has_permission(principal, "apps.install"):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="Registering an app needs the apps.install permission")
    from services.pro_features import FEATURES, bootstrap_token_ok

    feature_app = any(f.app_id == str(manifest["id"]) for f in FEATURES.values())
    existing = db.query(InstalledApp).filter(InstalledApp.id == str(manifest["id"])).first()
    # A bootstrap token registers only the app id it was written for.
    # A feature plugin's does so only while that app holds no key (its
    # first start, or after an administrator revoked its key), and is no
    # identity after. A catalog app's may also ask for a fresh key: most
    # app containers keep no key across a recreate, and before the token
    # they asked for one with the site key, which any app could present
    # for any other.
    via_bootstrap = isinstance(principal, PluginBootstrap)
    if via_bootstrap:
        if not bootstrap_token_ok(str(manifest["id"]), principal.token):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid plugin token")
        if feature_app and existing is not None and existing.api_key_hash:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail="This plugin already has its key; an administrator can revoke it")
        principal = None
    # A feature's plugin registers only as itself: its own key or its
    # bootstrap token. Neither a user nor the site key may (re)register it:
    # that would hand its key, and the feature, to whoever did.
    elif feature_app and not isinstance(principal, AppPrincipal):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="This plugin registers with its own key or its bootstrap token")

    url_error = validate_app_url(request.url)
    if url_error is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=url_error,
        )

    app_id = str(manifest["id"])
    row = db.query(InstalledApp).filter(InstalledApp.id == app_id).first()
    created = row is None
    if created and _removal_under_way(db, app_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"App '{app_id}' is being removed from this server; install it again to register it",
        )
    if created:
        row = InstalledApp(id=app_id, enabled=False, config_json={})
        db.add(row)

    # What this app may do on the apps bus is derived from its manifest
    # (requires_scopes, provides). Remembered before the manifest is
    # replaced, so a registration that changes it is seen as one.
    from services.nats_users import app_permissions, pending_grants, wanted_grants

    if not created and row.approved_scopes is None:
        # A row from before approvals: what its manifest asked for until
        # now is what it was granted. Anything this registration adds
        # waits for approval like any other widening.
        row.approved_scopes = wanted_grants(row.manifest_json)
    bus_before = None if created else app_permissions(app_id, row.manifest_json, row.approved_scopes)
    pending_before = None if created else pending_grants(row.manifest_json, row.approved_scopes)

    row.name = str(manifest["name"])
    row.version = str(manifest["version"])
    if request.sdk_version:
        row.sdk_version = str(request.sdk_version)[:32]
    row.category = manifest.get("category")
    row.url = request.url.rstrip("/")
    row.manifest_json = manifest
    if created:
        # Approved at install: whoever deployed the app (the one-click
        # installer needs apps.install) deployed what its manifest asks.
        row.approved_scopes = wanted_grants(manifest)
    pending_now = pending_grants(manifest, row.approved_scopes)
    row.status = "registered"
    row.last_seen = datetime.now(UTC)
    # An app the operator deployed is ON. ``enabled`` is now enforced —
    # a disabled app gets no roster, so it reads no camera and does no
    # work — which makes the flag the app is BORN with the difference
    # between a stock install that works and one that silently does
    # nothing until every app is toggled by hand. Presence is the
    # intent; the operator's later Disable is theirs to keep, so this
    # happens on FIRST registration only. A licensed app still has to
    # clear its entitlement, exactly as the enable route requires.
    if created:
        allowed, _reason = may_enable(row)
        row.enabled = bool(allowed)
    # A manifest that gains (or changes) ``tier0_labels`` must reach the
    # cameras picked BEFORE this version, or the upgrade silently changes
    # nothing until every camera is unpicked and re-picked.
    if not created:
        from services.skill_assignments import sync_app_pick_labels

        sync_app_pick_labels(db, app_id)
    # An app that runs on all cameras (the agent) holds a platform pick on
    # every live camera; a manifest that gains the flag reaches cameras
    # that predate it the same way tier0_labels do.
    from services.skill_assignments import (
        reproject_app_cameras, sync_all_camera_picks,
    )

    sync_all_camera_picks(db, app_id)
    # Skills follow the manifest: a version that gains or drops a task
    # must reach the cameras already picked for it — sync_app_pick_labels
    # above re-projects only when tier0_labels changed.
    if not created:
        reproject_app_cameras(db, app_id)
    # Per-app credential: issued on first registration, and re-issued
    # whenever the app registers with the SITE key (or a user) and says
    # it holds no key of its own (a fresh container with no persisted
    # key). An app presenting its own key keeps it. Audited below.
    issued_key: str | None = None
    if not isinstance(principal, AppPrincipal) and (
            created or not row.api_key_hash or request.wants_key):
        issued_key = issue_key(db, row)
    # A running app whose new version needs a licence starts its trial
    # rather than stopping on the upgrade (services/app_entitlements.py).
    trial_started = not created and start_trial_on_upgrade(row, db)
    db.commit()
    db.refresh(row)
    if feature_app:
        from services.pro_features import forget

        forget(str(manifest["id"]))  # core's view of the plugin (its key, its address)
    # The users file carries each app's permissions as well as its
    # credential. It used to be rewritten only when a key was issued, so
    # an upgrade whose manifest asked for a new event scope was granted
    # and audited here and still refused on the bus until core restarted.
    if issued_key is not None or created or             app_permissions(app_id, manifest, row.approved_scopes) != bus_before:
        _sync_bus_users(db)

    actor_user = principal if isinstance(principal, User) else None
    registered_by = (
        _actor_label(principal) if isinstance(principal, User)
        else f"app:{principal.app_id}" if isinstance(principal, AppPrincipal)
        else f"bootstrap:{app_id}" if via_bootstrap
        else "service:internal-api-key"
    )
    write_audit_log(
        db,
        action="app.register",
        # Service-key registrations have no user row; the actor is
        # recorded in details instead so the audit trail stays whole.
        user_id=actor_user.id if actor_user is not None else None,
        entity_type="app",
        entity_id=app_id,
        details={
            "created": created,
            "url": row.url,
            "version": row.version,
            "sdk_version": request.sdk_version,
            "registered_by": registered_by,
            "key_issued": issued_key is not None,
        },
    )
    # RFC-0002 Phase 5: event-scope grants. v1 policy is grant-on-
    # registration — but every grant is a distinct audit row (the RFC's
    # "every grant audited"), the manifest snapshot makes grants
    # catalog-visible, and the audit trail is what a future deny policy
    # or bus-side enforcement (per-app NATS users) will reconcile from.
    # Scopes are granted at install; a later manifest that asks for more
    # is held until a superuser approves it (POST /apps/{id}/scopes/approve)
    # and is audited once each time what is pending changes.
    if created:
        for scope in (row.approved_scopes or {}).get("scopes") or []:
            write_audit_log(
                db,
                action="app.scope_granted",
                user_id=actor_user.id if actor_user is not None else None,
                entity_type="app",
                entity_id=app_id,
                details={"scope": scope, "policy": "approved-at-install"},
            )
    elif pending_now != pending_before and (pending_now["scopes"] or pending_now["families"]):
        write_audit_log(
            db,
            action="app.scope_pending",
            user_id=actor_user.id if actor_user is not None else None,
            entity_type="app",
            entity_id=app_id,
            details={"pending": pending_now, "version": row.version},
        )
    if trial_started:
        write_audit_log(
            db,
            action="app.license.trial_auto",
            user_id=actor_user.id if actor_user is not None else None,
            entity_type="app",
            entity_id=app_id,
            details={"reason": "trial started automatically on upgrade", "version": row.version},
        )
        # The app is still starting: ask it once it answers.
        from core.background_tasks import spawn_background

        spawn_background(verify_soon(app_id), name=f"licence-verify-{app_id}")
    out = _serialize_for(principal, row, db)
    out["registry"] = _registry_info()
    if issued_key is not None:
        # The only time the key exists in the clear. The SDK persists it.
        out["api_key"] = issued_key
    return out


def _sync_bus_users(db: Session) -> None:
    """Re-render the apps-bus users file after a credential change.
    Best effort: a failure is logged, never surfaced to the app."""
    try:
        from services.nats_users import write_users_conf

        write_users_conf(db)
    except Exception:  # noqa: BLE001
        logger.exception("apps-bus users file not updated")


def _registry_info() -> dict[str, Any]:
    try:
        from main import __version__ as server_version  # noqa: PLC0415
    except Exception:  # noqa: BLE001 — tests import the router alone
        server_version = "unknown"
    from core.config import settings

    info: dict[str, Any] = {
        "server_version": server_version,
        "api_version": API_VERSION,
        "min_sdk_version": MIN_SDK_VERSION,
    }
    # Where an app joins the event bus with ITS OWN key (user = app id,
    # password = the key). Absent when the deployment has no apps bus
    # yet; the SDK then falls back to the configured nats_url + token.
    if settings.nats_apps_url:
        info["bus"] = {"url": settings.nats_apps_url, "auth": "app_key"}
    # KAI-C ships in core's image and checks an app key with
    # POST /apps/keys/introspect: an app may run inference with its own
    # key rather than the site key. An older core says nothing, and the
    # SDK keeps sending the site key there.
    info["kaic"] = {"auth": "app_key"}
    return info


class AppKeyIntrospect(BaseModel):
    key: str = Field(..., max_length=256)


def _require_site_key(
    request: Request,
    x_internal_api_key: str | None = Header(default=None, alias="X-Internal-Api-Key"),
) -> None:
    """The site key (``INTERNAL_API_KEY``) and nothing else: no app key,
    no user. 401 otherwise, and on any request through the public edge
    (core.site_key)."""
    if not is_site_key(x_internal_api_key, request):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Only the site key may introspect app keys")


@router.post("/keys/introspect", dependencies=[Depends(_require_site_key)])
async def introspect_app_key(
    body: AppKeyIntrospect,
    db: Session = Depends(get_db),
):
    """Whose app key is this? For KAI-C, which accepts an app's own key on
    its inference routes and asks core whether the key is live.

    Only the site key may ask: the answer says whether a guessed key is
    real. Answers ``{"active": false}`` for anything that is not a live
    app key, so KAI-C caches a refusal the same way as an acceptance.
    """
    if not looks_like_app_key(body.key):
        return {"active": False, "app_id": None}
    row = resolve_app_key(db, body.key)
    if row is None:
        return {"active": False, "app_id": None}
    return {"active": True, "app_id": row.id, "enabled": bool(row.enabled)}


class OverlayToggle(BaseModel):
    enabled: bool


@router.put("/{app_id}/overlay")
async def set_app_overlay(
    app_id: str,
    payload: OverlayToggle,
    current_user: User = Depends(RequirePermission("apps.manage")),
    db: Session = Depends(get_db),
):
    """Allow (or stop allowing) this app's ``overlay.boxes.v1`` events to
    be drawn over the live video. Superuser: an app painting on every
    operator's screen is a site decision. The app itself is untouched —
    it keeps publishing; the bridge just stops forwarding."""
    row = _get_app_or_404(db, app_id)
    row.overlay_enabled = bool(payload.enabled)
    db.commit()
    logger.info("app overlay %s: %s by %s",
                "enabled" if payload.enabled else "disabled",
                app_id, current_user.username)
    return _serialize_app(row)


@router.post("/{app_id}/enable")
async def enable_app(
    app_id: str,
    current_user: User = Depends(RequirePermission("apps.manage")),
    db: Session = Depends(get_db),
):
    """
    Enable an app. 404 if the app was never registered.

    Superuser only — turning a site-wide app on is a site decision.
    A licensed app (manifest ``entitlement: license_key``) also needs
    a key the app has accepted — 402 otherwise, with the reason.
    """
    row = _get_app_or_404(db, app_id)
    allowed, reason = may_enable(row)
    if not allowed:
        raise HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED,
                            detail=f"Cannot enable '{app_id}': {reason}")
    row.enabled = True
    # The picks this app holds count again: re-project the cameras it
    # picked so the union — and every consumer reading it — sees the
    # skill come back (#539). Picks were never dropped on Disable, so
    # this restores the operator's selection exactly.
    from services.skill_assignments import reproject_app_cameras

    db.flush()
    reproject_app_cameras(db, app_id)
    db.commit()
    db.refresh(row)

    write_audit_log(
        db,
        action="app.enable",
        user_id=current_user.id,
        entity_type="app",
        entity_id=app_id,
    )
    return _serialize_app(row)


@router.post("/{app_id}/scopes/approve")
async def approve_app_scopes(
    app_id: str,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Approve what the app's current manifest asks for on the apps bus
    (event scopes to read, event families to publish). Superuser, like
    enabling an app: a new event family can act on the site (a gate
    relay acts on ``access.decided``)."""
    from services.nats_users import pending_grants, wanted_grants

    row = _get_app_or_404(db, app_id)
    pending = pending_grants(row.manifest_json, row.approved_scopes)
    row.approved_scopes = wanted_grants(row.manifest_json)
    db.commit()
    db.refresh(row)
    _sync_bus_users(db)
    write_audit_log(
        db,
        action="app.scope_approved",
        user_id=current_user.id,
        entity_type="app",
        entity_id=app_id,
        details={"approved": row.approved_scopes, "was_pending": pending,
                 "version": row.version},
    )
    return _serialize_app(row)


@router.post("/{app_id}/disable")
async def disable_app(
    app_id: str,
    current_user: User = Depends(RequirePermission("apps.manage")),
    db: Session = Depends(get_db),
):
    """
    Disable an app. 404 if the app was never registered.

    Superuser only — turning a site-wide app off silences it for
    every operator's cameras, not just the caller's.
    """
    row = _get_app_or_404(db, app_id)
    row.enabled = False
    # A disabled app stops being a consumer: re-project its cameras so
    # its picks drop out of the union (#539). Without this the app went
    # quiet but the compute it switched on did not — a disabled ANPR
    # kept buying plate OCR on every vehicle. The picks themselves stay,
    # so Enable restores the selection.
    from services.skill_assignments import reproject_app_cameras

    db.flush()
    reproject_app_cameras(db, app_id)
    db.commit()
    db.refresh(row)

    write_audit_log(
        db,
        action="app.disable",
        user_id=current_user.id,
        entity_type="app",
        entity_id=app_id,
    )
    return _serialize_app(row)


@router.get("/{app_id}/config")
async def get_app_config(
    app_id: str,
    principal: User | None = Depends(get_read_principal),
    db: Session = Depends(get_db),
):
    """
    Read one app's effective config from the registry.

    This is the poll target for the SDK's LIVE CONFIG DELIVERY: the
    registry is the single source of truth (spec §05) and the running
    app polls this endpoint (with the deployment's internal key it
    already holds for registration) to apply operator edits made in the
    catalog's config form WITHOUT a container restart.

    Read-only, hence ``get_read_principal`` (user JWT **or**
    ``X-Internal-Api-Key``): the app itself is the intended service
    caller. Writes stay user-JWT-only (``PUT`` below).
    """
    _own_app_only(principal, app_id)
    row = _get_app_or_404(db, app_id)

    # HEARTBEAT. The SDK polls this endpoint every ~10s from the running
    # app, which is the best liveness signal the platform has — and core
    # was throwing it away, leaving `last_seen` frozen at boot and the
    # skill badge reporting "no recent contact" (or a sticky "unreachable"
    # from one failed probe) for an app that had been talking to us all
    # along. Only an AppPrincipal for THIS app counts: the site's internal
    # key is held by companion services too, and their polling says
    # nothing about whether the app is alive.
    if isinstance(principal, AppPrincipal) and principal.app_id == app_id:
        now = datetime.now(UTC)
        prev = row.last_seen
        if prev is not None and prev.tzinfo is None:
            prev = prev.replace(tzinfo=UTC)
        # Throttled: at a 10s poll this would otherwise commit on every
        # request, per app, forever.
        if prev is None or (now - prev) > APP_SEEN_WRITE_EVERY:
            row.last_seen = now
            db.commit()

    config = row.config_json or {}
    if isinstance(principal, User) and not principal.is_superuser:
        # A user sees the site-wide settings (read-only for them) but
        # only THEIR cameras' per-camera entries — a zone drawn on a
        # camera they were never assigned is not theirs to look at.
        from services.camera_scope import visible_camera_ids

        config = _scope_per_camera_config(
            row.manifest_json or {}, config,
            visible_camera_ids(db, principal))
        # Site-wide settings stay readable, their secrets do not, not even
        # to apps.manage holders: they may set a secret, never read it back.
        config = _redact_config(row.manifest_json or {}, config)
    elif isinstance(principal, AppPrincipal):
        # The app itself gets per-camera settings (zones, ROIs) only for
        # the cameras picked for it. Stored entries for other cameras stay
        # in the registry — a camera unpicked and picked again keeps its
        # zone — but the app is never handed geometry for a camera it
        # does not work on.
        from services.skill_assignments import picked_camera_ids as _picked

        config = _scope_per_camera_config(
            row.manifest_json or {}, config, _picked(db, row.id))

    # The cameras picked for this app. Riding the config poll is what
    # lets a running app notice a pick within one poll: a pick changes no
    # config key, so without this the app would only find out on its own
    # roster refresh — or never.
    from services.camera_scope import visible_camera_ids as _visible
    from services.skill_assignments import picked_camera_ids

    picked = picked_camera_ids(db, row.id)
    if isinstance(principal, User) and not principal.is_superuser:
        scope = _visible(db, principal)
        if scope is not None:
            picked &= scope
    if isinstance(principal, AppPrincipal) and not row.enabled:
        # What the app is allowed to read (``app_camera_ids``), said on
        # the poll it already makes: a disabled app stops within one
        # poll instead of running on until someone stops its container.
        # The operator's own view keeps the selection — disabling an app
        # must not lose the cameras it was pointed at.
        picked = set()
    return {
        "id": row.id,
        "config": config,
        # The operator's switch, so the app can stop (and say why) rather
        # than discover it through empty rosters and 404s.
        "enabled": bool(row.enabled),
        "cameras": sorted(picked),
        "updated_at": row.updated_at,
        # The licence verdict rides the live config poll so the app can
        # feature-gate itself (ContractMixin.entitlement).
        "entitlement": entitlement_view(row),
    }


@router.get("/{app_id}/cameras")
async def get_app_cameras(
    app_id: str,
    current_user: User = Depends(RequirePermission("apps.view")),
    db: Session = Depends(get_db),
):
    """The camera picker for one app: every camera the caller can see,
    and whether this app has picked it.

    Picks are written through the ordinary claim routes
    (``PUT/DELETE /skills/{skill}/cameras/{camera_id}`` with
    ``consumer``) — returned here as ``skill``/``consumer`` so the UI
    never has to derive them. Those routes already require permission to
    manage the camera, which is the rule for changing a pick; ``can_manage``
    says so per camera so the picker can disable what the user can't
    change instead of failing on click.

    Each camera also carries what the picker shows beside it:
    ``live_online`` (off the in-memory status tracker; ``None`` = paused
    or not known yet) and ``used_by`` — the names of the OTHER installed
    apps that picked it, so "will this clash?" is answered on the tile
    (it never does: any number of apps may pick one camera).
    """
    from models import Camera, SkillAssignment
    from services.camera_scope import manageable_camera_ids, visible_camera_ids
    from services.camera_status_service import get_camera_status_service
    from services.skill_assignments import (
        APP_CONSUMER_PREFIX, app_consumer, app_pick_skill, picked_camera_ids,
    )

    row = _get_app_or_404(db, app_id)
    visible = visible_camera_ids(db, current_user)
    manageable = manageable_camera_ids(db, current_user)
    picked = picked_camera_ids(db, row.id)

    query = db.query(Camera).filter(Camera.deleted_at.is_(None))
    if visible is not None:
        query = query.filter(Camera.id.in_(visible or {-1}))
    rows = query.order_by(Camera.name, Camera.id).all()
    ids = [cam.id for cam in rows]

    # One grouped read each, never per camera.
    live = get_camera_status_service().snapshot(ids) if ids else {}
    app_names = {a.id: a.name for a in db.query(InstalledApp.id, InstalledApp.name).all()}
    used_by: dict[int, set[str]] = {}
    if ids:
        for camera_id, consumer in (
            db.query(SkillAssignment.camera_id, SkillAssignment.consumer)
            .filter(SkillAssignment.camera_id.in_(ids),
                    SkillAssignment.consumer.like(f"{APP_CONSUMER_PREFIX}%"),
                    SkillAssignment.consumer != app_consumer(row.id))
            .all()
        ):
            other = consumer[len(APP_CONSUMER_PREFIX):]
            if other in app_names:
                used_by.setdefault(camera_id, set()).add(app_names[other] or other)

    cameras = [
        {
            "id": cam.id,
            "handle": f"cam{cam.id}",
            "name": cam.name,
            "location": cam.location,
            "is_active": bool(cam.is_active),
            "live_online": live.get(cam.id) if cam.is_active else None,
            "picked": cam.id in picked,
            "can_manage": manageable is None or cam.id in manageable,
            "used_by": sorted(used_by.get(cam.id, ())),
        }
        for cam in rows
    ]
    return {
        "app_id": row.id,
        "skill": app_pick_skill(row.id),
        "consumer": app_consumer(row.id),
        "camera_picker": (row.manifest_json or {}).get("camera_picker", True) is not False,
        "all_cameras": (row.manifest_json or {}).get("all_cameras") is True,
        "skills": _app_tasks_of(row),
        "cameras": cameras,
    }


@router.put("/{app_id}/config")
async def update_app_config(
    app_id: str,
    config: dict[str, Any] = Body(...),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """
    Replace an app's config, validated against ``manifest.params``.

    Because the manifest is typed and declarative, this endpoint needs
    zero app-specific code — see :func:`validate_app_config`.

    Manifest defaults are materialized into the stored config: any
    param omitted from the payload whose manifest ``default`` is not
    None is filled in before persisting (provided values are never
    overwritten), so ``config_json`` is the effective config and the
    registry stays the single source of truth (spec §05).

    Authorization: a holder of ``apps.manage`` may change anything. Any other user may
    change ONLY the ``per_camera`` entries (zones, tripwires, per-camera
    limits) of cameras they can manage; a site-wide key or another
    camera's entry arriving CHANGED is a 403, and entries for cameras
    they cannot see (trimmed from their read) are preserved. The global
    settings of an app (its watchlists, thresholds, alarm policy) are a
    site decision, not a per-operator one.
    """
    row = _get_app_or_404(db, app_id)
    manifest = row.manifest_json or {}
    from core.permissions import user_has_permission

    # A mask is what a reader was shown, not a value: whoever saves it
    # back keeps the stored secret.
    config = _restore_masked(manifest, row.config_json or {}, config)
    # Site-wide settings need apps.manage (RBAC P3); per-camera entries need
    # only the right to manage that camera.
    if not user_has_permission(current_user, "apps.manage"):
        from services.camera_scope import manageable_camera_ids

        config, denied = _merge_scoped_config(
            manifest, row.config_json or {}, config,
            manageable_camera_ids(db, current_user))
        if denied:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=("Changing these needs the apps.manage permission: "
                        + ", ".join(denied)),
            )
    elif getattr(current_user, "is_superuser", None) is not True:
        from services.camera_scope import visible_camera_ids

        config = _keep_unseen_cameras(manifest, row.config_json or {}, config,
                                      visible_camera_ids(db, current_user))
    errors = validate_app_config(manifest, config)
    if errors:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid config: {'; '.join(errors)}",
        )

    effective = dict(config)
    for param in manifest.get("params") or []:
        if not (isinstance(param, dict) and "name" in param):
            continue
        name = param["name"]
        if name not in effective and param.get("default") is not None:
            effective[name] = param["default"]

    row.config_json = effective
    db.commit()
    db.refresh(row)
    if app_id == "license-plate-recognition":
        # The plate scan policy reads this row (cached briefly); a save
        # in the form should apply to the very next visit.
        from services.plate_policy import forget_cached_config

        forget_cached_config()
    elif app_id == FOOTAGE_APP_ID:
        # The enrichment backfill reads this row's "Backfill history"
        # switch (cached briefly); a save should apply to the next pass.
        forget_backfill_switch()

    write_audit_log(
        db,
        action="app.config.update",
        user_id=current_user.id,
        entity_type="app",
        entity_id=app_id,
        details={"config_keys": sorted(effective)},
    )
    return _serialize_for(current_user, row, db)


@router.post("/{app_id}/actions/{action_name}")
async def invoke_app_action(
    app_id: str,
    action_name: str,
    params: dict[str, Any] = Body(default_factory=dict),
    current_user: User = Depends(RequirePermission("apps.actions")),
    db: Session = Depends(get_db),
):
    """
    Invoke one manifest-declared action on the app's contract surface.

    GOVERNANCE: **user-JWT only** — deliberately NOT ``get_read_principal``.
    Actions are operator verbs (search footage, enroll a face); the
    OpenNVR Agent's service key must never satisfy THIS route. The full
    boundary is layered (see ``Action`` in the SDK's manifest module):
    this JWT gate on the proxy, the deployment-key check on the app's
    own POST surface, and the agent shipping no HTTP-POST tool at all.
    Do not widen this dependency.

    Gates, in order: the app must be registered AND enabled; the action
    must be DECLARED in the stored manifest (404 otherwise — the
    manifest is the single source of truth for operator verbs); params
    are validated against the declared ``Action.params`` exactly like
    ``PUT /config`` validates against ``params``; the stored URL is
    re-checked against :func:`validate_app_url` before any fetch. Every
    invocation writes an audit row. The app's response is returned
    verbatim (its 4xx/5xx map to 502 with the app's error detail).
    """
    row = _get_app_or_404(db, app_id)
    if not row.enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"App '{app_id}' is disabled — enable it first",
        )
    manifest = row.manifest_json or {}
    declared = {
        a.get("name"): a
        for a in (manifest.get("actions") or [])
        if isinstance(a, dict) and a.get("name")
    }
    action = declared.get(action_name)
    if action is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"App '{app_id}' declares no action '{action_name}' "
                "(manifest.actions is the source of truth)"
            ),
        )
    # Param validation — same typed-manifest mechanics as PUT /config.
    errors = validate_app_config({"params": action.get("params") or []}, params)
    if errors:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid action params: {'; '.join(errors)}",
        )
    # An action aimed at a camera (``camera_id`` / ``camera`` param —
    # open THIS gate, clear THIS zone) is a control on that camera:
    # the caller must be allowed to manage it. Actions with no camera
    # target (enroll a face, search footage) stay open to any user.
    if not current_user.is_superuser:
        from services.camera_scope import (
            camera_id_from_handle, manageable_camera_ids,
        )

        unset = object()
        scope = unset
        for key in ("camera_id", "camera"):
            target = params.get(key)
            if target is None:
                continue
            cam_id = camera_id_from_handle(target)
            if scope is unset:
                scope = manageable_camera_ids(db, current_user)
            # None = every camera: an API token whose owner is a superuser
            # (the token itself is never one) and that has no allow-list.
            if cam_id is None or (scope is not None and cam_id not in scope):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Not permitted to control this camera",
                )

    if validate_app_url(row.url.rstrip("/")) is not None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="App URL is blocked by the registry's URL policy",
        )

    write_audit_log(
        db,
        action="app.action.invoke",
        user_id=current_user.id,
        entity_type="app",
        entity_id=app_id,
        details={
            "actor": current_user.username,
            "action": action_name,
            # Param KEYS only — values may hold operator search terms
            # or personal data that doesn't belong in the audit log.
            "param_keys": sorted(params.keys()),
        },
    )

    return await call_app_action(db, row, action_name, params, current_user)


async def call_app_action(db: Session, row: InstalledApp, action_name: str,
                          params: dict[str, Any], current_user,
                          *, timeout: float = ACTION_PROXY_TIMEOUT_S) -> Any:
    """POST one action to the app's contract surface as ``current_user``
    and return its JSON. The caller has already checked the declaration,
    params, camera and audit (``invoke_app_action``; ``GET /search``'s
    footage query). An app error or non-JSON answer is a 502."""
    base_url = row.url.rstrip("/")
    if validate_app_url(base_url) is not None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="App URL is blocked by the registry's URL policy",
        )
    # Transport auth between core and the app: a per-app signed call
    # token (SDK ≥ 0.6), and the site key only for apps too old to verify
    # one (services/app_user_context.call_headers). The JWT gate above
    # remains the operator check.
    from services.app_user_context import call_headers, user_context_headers

    headers = call_headers(row, purpose="action")
    # Who is invoking, and which cameras they may see/manage — signed
    # for this app (services/app_user_context.py) so it can render or
    # refuse per user without a login of its own.
    headers.update(user_context_headers(db, row, current_user, purpose="action"))
    async with httpx.AsyncClient(timeout=timeout, verify=app_verify()) as client:
        try:
            resp = await client.post(
                f"{base_url}/actions/{action_name}",
                json=params,
                headers=headers,
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"App unreachable: {exc}",
            )
    if resp.status_code >= 400:
        detail: Any
        try:
            detail = resp.json()
        except Exception:  # noqa: BLE001
            detail = resp.text[:300]
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"app_status": resp.status_code, "app_error": detail},
        )
    try:
        return resp.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="App returned a non-JSON action response",
        )


class LicenseIn(BaseModel):
    license_key: str


@router.put("/{app_id}/license")
async def put_app_license(
    app_id: str,
    payload: LicenseIn,
    current_user: User = Depends(RequirePermission("apps.manage")),
    db: Session = Depends(get_db),
):
    """Store a licence key (encrypted, never returned) and ask the app
    to verify it. Superuser only. Returns the verdict; enabling the app
    is refused until it is ``valid``."""
    row = _get_app_or_404(db, app_id)
    key = payload.license_key.strip()
    if not key or len(key) > 2000:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="license_key must be 1..2000 characters")
    store_license_key(row, key)
    db.commit()
    view = await verify_with_app(row)
    db.commit()
    write_audit_log(db, action="app.license.set", user_id=current_user.id,
                    entity_type="app", entity_id=app_id,
                    details={"status": view["status"], "plan": view["plan"]})
    return {"id": app_id, "entitlement": view}


@router.post("/{app_id}/license/verify")
async def verify_app_license(
    app_id: str,
    current_user: User = Depends(RequirePermission("apps.manage")),
    db: Session = Depends(get_db),
):
    """Re-ask the app about the stored key (after a renewal, or when the
    app was down when the key was entered)."""
    row = _get_app_or_404(db, app_id)
    view = await verify_with_app(row)
    db.commit()
    return {"id": app_id, "entitlement": view}


@router.delete("/{app_id}/license")
async def delete_app_license(
    app_id: str,
    current_user: User = Depends(RequirePermission("apps.manage")),
    db: Session = Depends(get_db),
):
    """Forget the key. A licensed app that is enabled stays enabled
    until it is next toggled — revoking a key is not an outage."""
    row = _get_app_or_404(db, app_id)
    store_license_key(row, None)
    db.commit()
    write_audit_log(db, action="app.license.clear", user_id=current_user.id,
                    entity_type="app", entity_id=app_id)
    return {"id": app_id, "entitlement": entitlement_view(row)}


@router.post("/{app_id}/key/rotate")
async def rotate_app_key(
    app_id: str,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Mint a NEW app key and return it once; the old one stops working
    immediately. Superuser only. Hand the value to the app's operator
    (``OPENNVR_APP_KEY``), or restart the app with the site key and it
    asks for one itself (``wants_key``)."""
    row = _get_app_or_404(db, app_id)
    plain = issue_key(db, row)
    db.commit()
    _sync_bus_users(db)
    write_audit_log(db, action="app.key.rotate", user_id=current_user.id,
                    entity_type="app", entity_id=app_id)
    return {"id": app_id, "api_key": plain,
            "api_key_issued_at": row.api_key_issued_at}


@router.delete("/{app_id}/key")
async def revoke_app_key(
    app_id: str,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Revoke the app's key: it can no longer read its config, its
    roster, or re-register with that key. Superuser only."""
    row = _get_app_or_404(db, app_id)
    revoke_key(row)
    db.commit()
    _sync_bus_users(db)
    write_audit_log(db, action="app.key.revoke", user_id=current_user.id,
                    entity_type="app", entity_id=app_id)
    return {"id": app_id, "has_api_key": False}


@router.get("/{app_id}/status")
async def get_app_status(
    app_id: str,
    principal: User | None = Depends(get_read_principal),
    db: Session = Depends(get_db),
):
    """
    Proxy the app's live ``/health`` and ``/state`` endpoints.

    Degrades gracefully: an unreachable app yields
    ``{"health": {"status": "unreachable"}, "state": None}`` rather
    than a 5xx, and the stored row status flips to ``unreachable`` so
    the catalog dot goes red without polling the app itself.

    The stored URL is re-checked against :func:`validate_app_url`
    before any fetch (defense in depth for rows registered before the
    guard existed): a blocked URL short-circuits to
    ``{"health": {"status": "blocked_url"}, "state": None}``.

    Requires an authenticated user OR the deployment's internal API key
    (``X-Internal-Api-Key``) — a service reads live app state to relay
    it; see :func:`get_read_principal`. Read only.
    """
    _own_app_only(principal, app_id)
    row = _get_app_or_404(db, app_id)
    base_url = row.url.rstrip("/")

    if validate_app_url(base_url) is not None:
        row.status = "blocked_url"
        db.commit()
        return {"health": {"status": "blocked_url"}, "state": None}

    health: dict[str, Any]
    state: Any = None
    reachable = False
    async with httpx.AsyncClient(timeout=STATUS_PROBE_TIMEOUT_S, verify=app_verify()) as client:
        try:
            health_resp = await client.get(f"{base_url}/health")
            health_resp.raise_for_status()
            payload = health_resp.json()
            # /health is contractually an object. An app that answers 200
            # with a list or a bare scalar must not crash the probe (the
            # dict access below would raise and 500 the whole endpoint) —
            # keep the body for the operator under a key and carry on.
            health = payload if isinstance(payload, dict) else {"body": payload}
            reachable = True
        except Exception:
            health = {"status": "unreachable"}

        if reachable:
            try:
                state_resp = await client.get(f"{base_url}/state")
                state_resp.raise_for_status()
                state = state_resp.json()
            except Exception:
                state = None

    # SDK /health reports `ready` (spec §03); tolerate its absence on
    # a 200 rather than flagging a healthy app unreachable.
    ready = reachable and bool(health.get("ready", True))
    # Three states, not two. "unreachable" is reserved for an app that
    # did not answer at all — the catalog paints it red and the
    # operator goes looking for a dead container. An app that answered
    # and told us it cannot work is "degraded": amber, still running,
    # and the reason is in `not_ready`. Collapsing the two would send
    # somebody hunting a container that is perfectly alive.
    row.status = "ok" if ready else ("degraded" if reachable else "unreachable")
    # PUBLISH that verdict. The SDK's health_snapshot() speaks `ready`
    # and never sets `status`, so a consumer reading health["status"] saw
    # nothing for every SDK-built app and rendered it "unknown" — only
    # hand-written apps (the camera-agent) that happen to emit a `status`
    # string ever looked healthy, and the failure paths below are the
    # only reason "unreachable" showed at all. Normalising here keeps ONE
    # derivation of health: an app that sets its own `status` still wins.
    if reachable and not isinstance(health.get("status"), str):
        health["status"] = "ok" if ready else "degraded"
    if reachable:
        row.last_seen = datetime.now(UTC)
    db.commit()

    if isinstance(principal, User) and not principal.is_superuser:
        # Live state is per-camera data (occupancy per zone, the LPR
        # review queue, each camera's last read): a user gets their
        # cameras' slice. The service-key path (the agent) is scoped
        # by its own roster, and a superuser sees the site.
        from services.camera_scope import filter_app_state, visible_camera_ids

        state = filter_app_state(state, visible_camera_ids(db, principal))

    return {"health": health, "state": state}


# ── One-click install: desired-state writes only (NO docker here) ──────
#
# SECURITY INVARIANT: the web app process never runs Docker, never holds
# the docker socket, and never spawns a subprocess for installs. These
# endpoints do exactly three things — (a) gate on the APPS_INSTALL_ENABLED
# opt-in + the apps.install RBAC permission, (b) validate the id against
# the curated index and copy image/digest FROM the index (never from user
# input), and (c) upsert one desired-state row in app_install_intents and
# audit it. A separate, minimally-privileged reconciler
# (scripts/app-installer) is the only component that applies the intent.
# See docs/APPS_INSTALL.md.


def _require_install_enabled() -> None:
    """403 unless the operator has opted into one-click install.

    Reads ``settings.apps_install_enabled`` directly. That setting has a
    hard default of ``False`` in ``core/config.py`` (the sovereign /
    air-gapped posture), so this gate is fail-closed by construction: a
    missing or unparsed value never lands here as "enabled". We import
    settings inside the function (not at module load) so tests toggling
    the flag late still see it, but we do NOT wrap the read in a broad
    ``except`` — a genuinely broken settings object should surface as an
    error, not be silently masked into an env-var fallback that could
    read as enabled. When off, the copy-paste command path
    (GET /apps/index) stays available; only server-side
    install/uninstall is disabled.
    """
    from core.config import settings

    if not bool(settings.apps_install_enabled):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "one-click install disabled; use the copy-paste command "
                "(set APPS_INSTALL_ENABLED=true to opt in)"
            ),
        )


def _index_entry_or_404(app_id: str) -> IndexEntry:
    """Return the curated index entry for ``app_id`` or 404.

    INDEX-ONLY guard: only an app present in apps_index.yml is
    installable. An id that isn't in the curated index is rejected here,
    so no arbitrary image / user input can ever reach the reconciler.
    """
    try:
        entries = _load_apps_index()
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to load apps index: {e!s}",
        )
    for entry in entries:
        if entry.id == app_id:
            if entry.kind != "installable":
                # A link-out listing has no image and no compose service:
                # nothing for the reconciler to apply.
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"App '{app_id}' is an external listing — install it "
                           f"from {entry.external_url}",
                )
            return entry
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"App '{app_id}' is not in the curated App Store index",
    )


# Official apps that ship their own compose overlay instead of a block in
# docker-compose.apps.yml, so they are not in the curated index yet an
# administrator installs and removes them like any other app. One-click
# REMOVAL (never install) accepts them when a registration row exists:
# teardown only selects a service by id (the reconciler ignores the row's
# image on ``rm``), and the id is pinned here, so this widens nothing —
# an app registering under some other name still gets a 404.
OFFICIAL_OVERLAY_APPS: dict[str, str] = {
    "camera-agent": "ghcr.io/open-nvr/camera-agent",
}


@dataclass(frozen=True)
class _Removable:
    """What ``_write_intent`` needs of an entry: the id that selects the
    compose service and the image the intent row records."""

    id: str
    image: str
    image_digest: str | None = None


def _removable_entry_or_404(app_id: str, db: Session) -> IndexEntry | _Removable:
    """The curated entry for ``app_id``, or — for an official overlay app
    that is registered on this box — a stand-in carrying its id and
    image. 404 for anything else, as for install."""
    try:
        return _index_entry_or_404(app_id)
    except HTTPException as e:
        if e.status_code != status.HTTP_404_NOT_FOUND:
            raise
    image = OFFICIAL_OVERLAY_APPS.get(app_id)
    registered = (
        db.query(InstalledApp).filter(InstalledApp.id == app_id).first()
        if image is not None else None
    )
    if registered is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"App '{app_id}' is not in the curated App Store index — "
                "remove it with the command shown on its card"
            ),
        )
    return _Removable(id=app_id, image=image)


def _serialize_intent(row: AppInstallIntent) -> dict[str, Any]:
    """Wire shape of one desired-state install intent."""
    return {
        "id": row.id,
        "image": row.image,
        "image_digest": row.image_digest,
        "desired": row.desired,
        "status": row.status,
        "message": row.message,
        "requested_by": row.requested_by,
        "requested_at": row.requested_at,
        "updated_at": row.updated_at,
    }


def _write_intent(
    db: Session,
    entry: IndexEntry | _Removable,
    *,
    desired: str,
    actor: str,
) -> AppInstallIntent:
    """Upsert the desired-state row for ``entry`` and reset it to
    ``pending`` so the reconciler re-evaluates. image/image_digest are
    always taken from the curated index entry, never from the request."""
    def _apply(row: AppInstallIntent) -> AppInstallIntent:
        row.image = entry.image
        row.image_digest = entry.image_digest
        row.desired = desired
        row.status = "pending"
        row.message = None
        row.requested_by = actor
        row.requested_at = datetime.now(UTC)
        db.commit()
        db.refresh(row)
        return row

    row = (
        db.query(AppInstallIntent)
        .filter(AppInstallIntent.id == entry.id)
        .first()
    )
    if row is not None:
        return _apply(row)
    row = AppInstallIntent(id=entry.id)
    db.add(row)
    try:
        return _apply(row)
    except IntegrityError:
        # Two concurrent FIRST-TIME requests both saw "no row" and both
        # INSERTed; the PK rejects the loser. State is already correct
        # (the winner wrote the same desired data) — recover by updating
        # the winner's row instead of 500ing the losing click.
        db.rollback()
        row = (
            db.query(AppInstallIntent)
            .filter(AppInstallIntent.id == entry.id)
            .one()
        )
        return _apply(row)


@router.post("/index/{app_id}/install")
async def install_app(
    app_id: str,
    current_user: User = Depends(require_apps_install),
    db: Session = Depends(get_db),
):
    """
    Opt-in one-click install — write a DESIRED-STATE record only.

    Gated by BOTH ``APPS_INSTALL_ENABLED`` (403 when off — the sovereign
    default) AND the ``apps.install`` RBAC permission (via the dependency
    above). The app id must be in the curated ``apps_index.yml`` (404
    otherwise) — no arbitrary images. image/digest are copied from the
    index, never from the caller.

    This endpoint does NOT run Docker: it upserts one
    ``app_install_intents`` row with ``desired="installed"``,
    ``status="pending"`` and audits it. The ``scripts/app-installer``
    reconciler applies it.
    """
    _require_install_enabled()
    entry = _index_entry_or_404(app_id)

    row = _write_intent(
        db, entry, desired="installed", actor=_public_name(current_user)
    )

    write_audit_log(
        db,
        action="app.install.request",
        user_id=current_user.id,
        entity_type="app",
        entity_id=app_id,
        details={
            "actor": current_user.username,
            "image": entry.image,
            "image_digest": entry.image_digest,
            "desired": "installed",
        },
    )
    return _serialize_intent(row)


@router.post("/index/{app_id}/uninstall")
async def uninstall_app(
    app_id: str,
    current_user: User = Depends(require_apps_install),
    db: Session = Depends(get_db),
):
    """
    Opt-in one-click uninstall — flip the desired state to ``absent``.

    Same gates as install (opt-in flag + apps.install + index-only, the
    index widened by ``OFFICIAL_OVERLAY_APPS`` for removal). Writes
    ``desired="absent"``, ``status="pending"`` on the intent row and
    audits it; the reconciler brings the app's compose stack down.
    """
    _require_install_enabled()
    entry = _removable_entry_or_404(app_id, db)

    row = _write_intent(
        db, entry, desired="absent", actor=_public_name(current_user)
    )

    # Drop the registration row now (best-effort) so the catalog moves
    # the card back to "Available to install" immediately instead of
    # showing an immortal zombie "installed" card drifting to
    # unreachable — nothing else ever deletes installed_apps rows on
    # uninstall (the reconciler only stops the container). The app is
    # still running at this point: register_app refuses it until the
    # teardown is done (_removal_under_way), or it would put the row back.
    reg = db.query(InstalledApp).filter(InstalledApp.id == app_id).first()
    if reg is not None:
        db.delete(reg)
    # And its camera picks: nothing should keep running — or keep plate
    # OCR switched on — for an app that is gone. A reinstall starts with
    # nothing picked, like any fresh app.
    from services.skill_assignments import release_app_picks

    release_app_picks(db, app_id)
    db.commit()

    write_audit_log(
        db,
        action="app.uninstall.request",
        user_id=current_user.id,
        entity_type="app",
        entity_id=app_id,
        details={
            "actor": current_user.username,
            "image": entry.image,
            "image_digest": entry.image_digest,
            "desired": "absent",
        },
    )
    return _serialize_intent(row)


@router.get("/index/{app_id}/install-status")
async def get_install_status(
    app_id: str,
    current_user: User = Depends(RequirePermission("apps.view")),
    db: Session = Depends(get_db),
):
    """
    Report the desired-state + reconcile status for one curated app.

    Readable by any authenticated user (it's status, not a mutation).
    The id must be in the curated index (404 otherwise). When no intent
    has ever been written, returns ``desired=null, status="none"`` so the
    UI can distinguish "never requested" from "pending".
    """
    if app_id not in OFFICIAL_OVERLAY_APPS:
        _index_entry_or_404(app_id)  # index-only, even for reads

    row = (
        db.query(AppInstallIntent)
        .filter(AppInstallIntent.id == app_id)
        .first()
    )
    if row is None:
        return {
            "id": app_id,
            "desired": None,
            "status": "none",
            "image": None,
            "image_digest": None,
            "message": None,
        }
    return _serialize_intent(row)


# Cap on proxied app-UI documents. An app dashboard is a small
# self-contained page; anything bigger is a bug or an abuse vector.
UI_PROXY_MAX_BYTES = 1_000_000


# ── Network egress ────────────────────────────────────────────────
# Apps live on an internal network; the egress proxy asks core, per
# connection, whether the calling app may open a host. Policy and the
# denial memory live in services/app_egress.py.


class EgressCheckIn(BaseModel):
    client_ip: str
    host: str
    port: int = 443


class EgressAllowIn(BaseModel):
    allow: list[str] = []


@router.post("/egress/check")
async def egress_check(
    payload: EgressCheckIn,
    request: Request,
    x_internal_api_key: str | None = Header(default=None, alias="X-Internal-Api-Key"),
    db: Session = Depends(get_db),
):
    """The egress proxy's question — site key only. Answers
    ``{allowed, app_id, reason}``; a denial is logged, counted and, once
    per app and destination per hour, raised in the inbox."""
    if not is_site_key(x_internal_api_key, request):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="invalid internal api key")
    return app_egress.check(db, payload.client_ip, payload.host, payload.port)


@router.get("/{app_id}/egress")
async def get_app_egress(
    app_id: str,
    principal: User | None = Depends(get_read_principal),
    db: Session = Depends(get_db),
):
    """Declared, allowed and enforced hosts, plus recent denials. Any
    authenticated user, or the site key (the catalog reads it)."""
    return egress_view(_get_app_or_404(db, app_id))


@router.put("/{app_id}/egress")
async def put_app_egress(
    app_id: str,
    payload: EgressAllowIn,
    current_user: User = Depends(RequirePermission("apps.manage")),
    db: Session = Depends(get_db),
):
    """Replace the operator's allow list for this install (superuser).
    Host rules only: ``host``, ``*.domain``, an IPv4 address or CIDR,
    optionally ``:port``."""
    row = _get_app_or_404(db, app_id)
    try:
        allow = app_egress.validate_operator_rules(payload.allow)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail=str(exc)) from exc
    before = list(row.egress_allow or [])
    row.egress_allow = allow
    db.commit()
    app_egress.clear_denials(app_id)
    write_audit_log(
        db, action="app.egress.allow", user_id=current_user.id,
        entity_type="app", entity_id=app_id,
        details={"before": before, "after": allow},
    )
    return egress_view(row)


@router.get("/{app_id}/ui")
async def get_app_ui(
    app_id: str,
    current_user: User = Depends(RequirePermission("apps.view")),
    db: Session = Depends(get_db),
):
    """Proxy the app's ``GET /ui`` dashboard (RFC-0002 Phase 4).

    The app-surface routing convention: an app that sets ``has_ui`` in
    its manifest serves ONE self-contained HTML document at ``/ui`` on
    its contract port, and this route is how the operator UI reaches it
    — apps never get their own public ports. Deliberately minimal:

    * **user-JWT only** (like actions): dashboards are operator surface;
      the service key must never satisfy this route.
    * ``/ui`` exactly — no subpaths, no assets, no methods but GET. A
      dashboard that needs more than one self-contained document should
      argue for widening the convention in an RFC, not around it.
    * the response is size-capped and always served as text/html; the
      catalog renders it inside a SANDBOXED iframe (no scripts), so
      pages should be static HTML/CSS.
    """
    row = _get_app_or_404(db, app_id)
    manifest = row.manifest_json if isinstance(row.manifest_json, dict) else {}
    if not manifest.get("has_ui"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"App '{app_id}' declares no UI (manifest.has_ui).",
        )
    base_url = row.url.rstrip("/")
    if validate_app_url(base_url) is not None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="App URL is blocked by policy.",
        )
    # The viewer's identity and camera scope travel with the request
    # (signed for this app) so the page can be per-user.
    from services.app_user_context import user_context_headers

    headers = user_context_headers(db, row, current_user, purpose="ui")
    try:
        async with httpx.AsyncClient(timeout=STATUS_PROBE_TIMEOUT_S, verify=app_verify()) as client:
            resp = await client.get(f"{base_url}/ui", headers=headers)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"App '{app_id}' is unreachable.",
        )
    if resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"App '{app_id}' answered {resp.status_code} for /ui.",
        )
    body = resp.content[:UI_PROXY_MAX_BYTES]
    from fastapi.responses import HTMLResponse

    return HTMLResponse(content=body.decode("utf-8", errors="replace"))
