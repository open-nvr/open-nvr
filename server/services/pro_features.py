# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Features an installed plugin provides: which app may serve which feature.

Some features are provided by a separately installed plugin, which runs as
its own container and talks to core over HTTP: core's open UI shows the
feature, the plugin does the work. Core owns this table, not the plugin:
the feature's id, the app id allowed to provide it, and the fixed address
core calls it at. A plugin can neither add a feature nor point core at
another address (no SSRF, no open paths a registration could add).

An app provides a feature when it is installed and enabled, holds its own
key (services/app_keys.py), and its manifest ``provides`` names
``feature:<id>``. Calls from core to it carry a short-lived token signed
with that key (``X-OpenNVR-Call``), never the site key.

The table also names the API paths core forwards to the plugin
(routers/pro_gateway.py): each either for signed-in users with a
permission, or public (the plugin authenticates its own clients). A plugin
cannot add or widen them. A feature that needs a licence (the app's
``entitlement: license_key``) is forwarded to only while its licence is
valid and not expired (services/app_entitlements.py).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session


@dataclass(frozen=True)
class GatewayPrefix:
    #: e.g. "/api/v1/sites": the path itself and everything under it.
    path: str
    #: Public: no core login; the plugin authenticates its own clients
    #: (a site agent's bearer). Otherwise a signed-in user with
    #: ``permission`` (a superuser always).
    public: bool = False
    permission: str | None = None
    #: On a public path: the only Authorization passed on is a bearer
    #: starting with this (the plugin's own clients' credential), never a
    #: user's core token.
    client_token_prefix: str | None = None


@dataclass(frozen=True)
class Feature:
    id: str
    #: The InstalledApp id that may provide it.
    app_id: str
    #: Where core calls it (Docker service name and port), never taken
    #: from a registration.
    base_url: str
    #: What core forwards to it (routers/pro_gateway.py).
    prefixes: tuple[GatewayPrefix, ...] = ()
    #: Request body limits: (path prefix, bytes), the longest match wins;
    #: anything else gets ``body_max``.
    body_limits: tuple[tuple[str, int], ...] = ()
    body_max: int = 1 << 20
    #: Shown when the feature is not available (the UI's Pro panel).
    title: str = ""
    summary: str = ""
    #: Where an administrator asks for a longer trial (a page the admin's
    #: browser opens, with ``feature`` and ``server`` in the query; core
    #: itself never calls it). Empty: no such offer.
    trial_request_url: str = ""
    #: The UI page the feature lives on (installed from there, not from the
    #: App Catalog: a plugin is part of OpenNVR, not an app).
    page: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def body_limit(self, path: str) -> int:
        best = ("", self.body_max)
        for prefix, limit in self.body_limits:
            if path.startswith(prefix) and len(prefix) > len(best[0]):
                best = (prefix, limit)
        return best[1]


#: Core's own list. A new pro feature is a row here.
FEATURES: dict[str, Feature] = {
    "sites": Feature(
        id="sites", app_id="sites", base_url="http://sites:9400",
        prefixes=(
            GatewayPrefix("/api/v1/sites", permission="cameras.manage"),
            GatewayPrefix("/api/v1/site-agent", public=True, client_token_prefix="site_"),
        ),
        body_limits=(
            ("/api/v1/site-agent/rpc/", 8 << 20),
            ("/api/v1/site-agent/speedtest/", 12 << 20),
        ),
        title="Remote sites",
        summary="Cameras at other places (shops, branches, warehouses), sent here by a small "
                "agent at each place over an outgoing connection: nothing to open on their router.",
        trial_request_url="https://opennvr.org/trial",
        page="/sites",
    ),
    "camera-push": Feature(
        id="camera-push", app_id="camera-push", base_url="http://camera-push:9410",
        prefixes=(
            GatewayPrefix("/api/v1/camera-push", permission="cameras.manage"),
        ),
        title="Camera push",
        summary="Cameras at other places that send their own video here over RTMP: nothing to "
                "install there and no fixed address needed. The camera is given this server's "
                "address and a key.",
        trial_request_url="https://opennvr.org/trial",
        page="/camera-push",
    ),
}


def plugin_app_ids() -> frozenset[str]:
    """The app ids that provide a feature: plugins. They install from the
    feature's own page and Settings → Plugins, and stay out of the App
    Catalog and the installed-apps list, which are for apps. Install,
    signing and updates are shared: a plugin keeps its apps_index.yml
    entry, so the same signed installer and update runner handle it."""
    return frozenset(f.app_id for f in FEATURES.values())


def install_view(feature: Feature) -> dict[str, Any] | None:
    """How this plugin is installed here: its catalog entry's version, who
    signs it, the command to run, and whether one-click install is on.
    None when the catalog has no entry for it (a broken deploy)."""
    from core.config import settings
    from routers.apps import _load_apps_index, _signed_by, removal_command
    from services.update_status import app_offer, app_reports

    try:
        entry = next((e for e in _load_apps_index() if e.id == feature.app_id), None)
    except Exception:  # noqa: BLE001 - a broken index is reported by the catalog
        return None
    if entry is None or entry.install is None:
        return None
    report = app_reports().get(entry.id) if entry.updates == "registry" else None
    return {
        "version": entry.version,
        "signed_by": _signed_by(entry),
        # The installer checks the signature only of a digest-pinned image
        # (scripts/app-installer/reconciler.py); the UI says so only then.
        "pinned": bool(entry.image_digest),
        "command": entry.install.command,
        "remove_command": removal_command(entry.id),
        "one_click": bool(settings.apps_install_enabled),
        "installed_version": (report or {}).get("installed_version") or None,
        "update": app_offer(report) if report else None,
    }


def public_prefixes() -> tuple[str, ...]:
    """Paths any client may reach without a core login (the device
    firewall lets them through; the plugin authenticates them)."""
    return tuple(p.path + "/" for f in FEATURES.values() for p in f.prefixes if p.public)


# ── a feature's state ────────────────────────────────────────────────────

#: not_installed: no app provides it. disabled: installed, switched off.
#: unlicensed: it needs a licence that is missing or refused. expired: its
#: licence (or trial) ran out. ready: forwarded to.
STATES = ("not_installed", "disabled", "unlicensed", "expired", "ready")


def feature_state(db: Session, feature: Feature) -> tuple[str, Any]:
    """``(state, app row or None)``."""
    from models import InstalledApp
    from services.app_entitlements import requires_license

    row = db.get(InstalledApp, feature.app_id)
    provides = {str(p) for p in (((row.manifest_json or {}) if row else {}).get("provides") or [])}
    if row is None or f"feature:{feature.id}" not in provides or not row.api_key_hash:
        return "not_installed", None
    if requires_license(row):
        if (row.entitlement_status or "none") != "valid":
            return "unlicensed", row
        exp = row.entitlement_expires_at
        if exp is not None:
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=UTC)
            if exp <= datetime.now(UTC):
                return "expired", row
    if not row.enabled:
        return "disabled", row
    return "ready", row


def feature_view(db: Session, feature: Feature) -> dict[str, Any]:
    """What the UI shows about a feature (never a key)."""
    from services.app_entitlements import entitlement_view, requires_license

    state, row = feature_state(db, feature)
    out: dict[str, Any] = {"feature": feature.id, "state": state, "title": feature.title,
                           "summary": feature.summary, "app_id": feature.app_id,
                           "trial_request_url": feature.trial_request_url or None,
                           "page": feature.page or None,
                           "install": install_view(feature)}
    if row is not None:
        out["licence_required"] = requires_license(row)
        out["licence"] = entitlement_view(row)
        # The plugin's own trial terms (its manifest), and whether this
        # server already had one: the plugin's licence check decides.
        from services.app_entitlements import trial_view

        out.update(trial_view(row, db))
    return out


#: How long a plugin's health answer is trusted (GET /api/v1/features).
RUNNING_CACHE_S = 10.0
RUNNING_TIMEOUT_S = 2.0
_running: dict[str, tuple[float, bool]] = {}


async def is_running(feature: Feature, client: Any) -> bool:
    """Whether the plugin answers its health check now (cached briefly), on
    ``client`` (the gateway's httpx client). For the UI only: "managed by
    Sites (not running)" on its cameras."""
    import httpx

    hit = _running.get(feature.id)
    if hit and time.monotonic() - hit[0] < RUNNING_CACHE_S:
        return hit[1]
    try:
        r = await client.get(f"{feature.base_url}/health", timeout=RUNNING_TIMEOUT_S)
        ok = r.is_success
    except httpx.HTTPError:
        ok = False
    _running[feature.id] = (time.monotonic(), ok)
    return ok


def feature_for_prefix(path: str) -> tuple[Feature, GatewayPrefix] | None:
    for f in FEATURES.values():
        for p in f.prefixes:
            if path == p.path or path.startswith(p.path + "/"):
                return f, p
    return None

#: How long a lookup of the providing app is trusted.
_CACHE_S = 2.0
_cache: dict[str, tuple[float, Any]] = {}


def feature_for_app(row: Any) -> Feature | None:
    """The feature this installed app may provide, or None."""
    if row is None or not getattr(row, "enabled", False) or not getattr(row, "api_key_hash", None):
        return None
    provides = {str(p) for p in ((getattr(row, "manifest_json", None) or {}).get("provides") or [])}
    for f in FEATURES.values():
        if f.app_id == row.id and f"feature:{f.id}" in provides:
            return f
    return None


def _providing_app(db: Session, feature: Feature) -> Any:
    """The app, while the feature may run (enabled, licensed, in date)."""
    state, row = feature_state(db, feature)
    return row if state == "ready" else None


def provider_for(provider_id: str):
    """services/camera_http.py's resolver: the provider camera requests for
    ``provider_id`` go to, or None. ``provider_id`` is a camera's
    ``managed_by``, which is the providing app's id."""
    from core.database import SessionLocal
    from services.app_user_context import mint_call_token
    from services.camera_http import Provider

    hit = _cache.get(provider_id)
    if hit and time.monotonic() - hit[0] < _CACHE_S:
        return hit[1]
    feature = next((f for f in FEATURES.values() if f.app_id == provider_id), None)
    prov = None
    if feature is not None:
        with SessionLocal() as db:
            row = _providing_app(db, feature)
            if row is not None:
                # Detached copy of what the token needs, not the session's row.
                snap = type("AppKey", (), {"id": row.id, "api_key_hash": row.api_key_hash})()

                def headers(purpose: str = "relay", snap=snap) -> dict[str, str]:
                    token = mint_call_token(snap, purpose=purpose)
                    return {"X-OpenNVR-Call": token} if token else {}

                prov = Provider(provider_id, feature.base_url, headers)
    _cache[provider_id] = (time.monotonic(), prov)
    return prov


def forget(provider_id: str | None = None) -> None:
    """Drop cached lookups (an app was enabled, disabled or re-keyed)."""
    if provider_id is None:
        _cache.clear()
    else:
        _cache.pop(provider_id, None)


# ── a plugin's first registration, without the site key ──────────────────

#: Where core keeps each feature's bootstrap token: one folder per app id,
#: and only that app's container mounts its own folder (read-only).
PLUGIN_KEYS_DIR_DEFAULT = "/app/plugin-keys"
TOKEN_FILE = "token"


def _keys_dir() -> str:
    import os

    return os.environ.get("OPENNVR_PLUGIN_KEYS_DIR") or PLUGIN_KEYS_DIR_DEFAULT


#: An app id that may name a token folder: the catalog is curated, but the
#: id still becomes a path on the host, so nothing that could leave it.
_SAFE_APP_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def _catalog_app_ids() -> set[str]:
    """The ids in the curated app catalog (server/config/apps_index.yml).

    Read here rather than through routers/apps.py so core startup does not
    import the router. An unreadable catalog yields no ids: the apps then
    register with the site key, as before."""
    from pathlib import Path

    import yaml

    path = Path(__file__).resolve().parent.parent / "config" / "apps_index.yml"
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    except Exception:  # noqa: BLE001 - a broken catalog is reported by its own loader
        return set()
    return {str(item["id"]) for item in raw if isinstance(item, dict) and item.get("id")}


def bootstrap_app_ids() -> set[str]:
    """Every app that is given a bootstrap token: each feature plugin in
    the table and each app in the curated catalog."""
    ids = {f.app_id for f in FEATURES.values()} | _catalog_app_ids()
    return {i for i in ids if _SAFE_APP_ID.match(i)}


def ensure_bootstrap_tokens() -> None:
    """A random token per app (feature plugins and catalog apps), written
    once: the app registers with it the first time (or after losing its own
    key) and is given its own app key, so it never needs the site key. Its
    compose service mounts only its own folder, read-only. Core startup."""
    import os
    import secrets

    for app_id in sorted(bootstrap_app_ids()):
        d = os.path.join(_keys_dir(), app_id)
        path = os.path.join(d, TOKEN_FILE)
        try:
            os.makedirs(d, exist_ok=True)
            if not os.path.exists(path):
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="ascii") as fh:
                    fh.write(secrets.token_urlsafe(32))
                os.chmod(tmp, 0o644)  # the folder is mounted into one container only
                os.replace(tmp, path)
        except OSError as e:
            # Without its token a plugin can never register the first
            # time, and its page says "Not installed" while it runs: say
            # why where an operator looks (docker-entrypoint.sh chowns the
            # folder; a mount it cannot fix shows up here).
            import logging

            logging.getLogger(__name__).warning(
                "plugin %s: cannot write its bootstrap token %s (%s); it cannot "
                "register until core can write to %s", app_id, path, e, _keys_dir())
            continue


def bootstrap_token_ok(app_id: str, supplied: str | None) -> bool:
    """Is ``supplied`` the bootstrap token of ``app_id``? Only a feature
    plugin or a catalog app has one."""
    import os
    import secrets

    if not supplied or app_id not in bootstrap_app_ids():
        return False
    try:
        with open(os.path.join(_keys_dir(), app_id, TOKEN_FILE), encoding="ascii") as fh:
            expected = fh.read().strip()
    except OSError:
        return False
    return bool(expected) and secrets.compare_digest(expected.encode("utf-8"), supplied.strip().encode("utf-8"))


def install() -> None:
    """Point services/camera_http.py at this table (core startup)."""
    from services import camera_http

    camera_http.set_resolver(provider_for)
    ensure_bootstrap_tokens()
