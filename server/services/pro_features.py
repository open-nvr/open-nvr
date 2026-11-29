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
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session


@dataclass(frozen=True)
class Feature:
    id: str
    #: The InstalledApp id that may provide it.
    app_id: str
    #: Where core calls it (Docker service name and port), never taken
    #: from a registration.
    base_url: str


#: Core's own list. A new pro feature is a row here.
FEATURES: dict[str, Feature] = {
    "sites": Feature(id="sites", app_id="sites", base_url="http://sites:9400"),
}

#: How long a lookup of the providing app is trusted.
_CACHE_S = 15.0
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
    from models import InstalledApp

    row = db.get(InstalledApp, feature.app_id)
    return row if feature_for_app(row) is feature else None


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


def install() -> None:
    """Point services/camera_http.py at this table (core startup)."""
    from services import camera_http

    camera_http.set_resolver(provider_for)
