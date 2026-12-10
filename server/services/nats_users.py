# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Per-app credentials on the event bus.

Apps used to join NATS with the deployment's ``INTERNAL_API_KEY`` — the
same token the platform components use — and could therefore publish
and subscribe to everything. Now every app connects to the **apps bus**
(the ``nats-apps`` leaf server, ``nats/apps.conf``) as its own user:

* user     = the app id
* password = the app's own key (``oak_<app-id>_…``), bcrypt-hashed here
* permissions = derived from the manifest, below

Core renders those users into one NATS config fragment
(``settings.nats_users_conf``, a file on a volume the ``nats-apps``
container includes and reloads when it changes — see
``nats/apps-entrypoint.sh``). Nothing here talks to NATS; it writes a
file, atomically, whenever a key is issued, rotated or revoked, and at
start-up.

Permissions (v1 — the manifest is the source of truth):

* subscribe: the platform's inference broadcasts (``opennvr.inference.>``,
  ``opennvr.tier0.>``) and the alert stream (``opennvr.alerts.>``) for
  every app; a domain-event family only when the manifest asked for it
  (``requires_scopes: ["events:plate.recognized"]`` →
  ``opennvr.events.plate.recognized.>``). This is where
  ``requires_scopes`` stops being an audit row and becomes a wall.
* publish: the app's OWN alert subjects (``opennvr.alerts.app.<id>.>``),
  and on the domain-event tree only the event families its ``provides``
  capabilities stand for (``PROVIDES_PUBLISHES``), plus
  ``overlay.boxes`` for an app that declares ``overlay``. Not the whole
  tree: consumers act on these events (a gate relay closes on
  ``access.decided``), so an app that counts people must not be able to
  publish a gate decision. ``_INBOX.>`` both ways for request/reply.
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable

logger = logging.getLogger(__name__)

APPS_BUS_USER_PREFIX = ""          # user name == app id
_SAFE_SUBJECT = re.compile(r"^[A-Za-z0-9_.*>-]+$")
_SCOPE_RE = re.compile(r"^events:([a-z0-9_]+(?:\.[a-z0-9_]+)*)$")

#: What every app may read: the platform's own broadcasts. Roster
#: scoping of frames/events for people lives on the HTTP routes; the
#: bus carries detections for all cameras, as it always has.
BASE_SUBSCRIBE = ("opennvr.inference.>", "opennvr.tier0.>", "opennvr.alerts.>", "_INBOX.>")
BASE_PUBLISH = ("_INBOX.>",)


#: The domain-event families (``<domain>.<event>``, every version and
#: camera) an app may publish, by the capability its manifest ``provides``.
#: A capability that is not listed publishes no domain event. Add a row
#: when an app starts publishing a contracted event
#: (docs/EVENT_CONTRACTS.md); tests/test_nats_event_publish_scope.py holds
#: the shipped apps to this table.
PROVIDES_PUBLISHES: dict[str, tuple[str, ...]] = {
    "vehicles": ("access.decided",),
    "vehicle_telemetry": ("vehicle.pose",),
    "attendance": ("access.decided",),
    "society": ("access.decided",),
    "guard_scan": ("screening.completed",),
    "occupancy": ("occupancy.changed", "occupancy.heatmap", "occupancy.footfall"),
    "loitering": ("occupancy.footfall",),
    "crossings": ("occupancy.footfall",),
}
#: What an app that declares ``overlay`` may publish, whatever it provides.
OVERLAY_FAMILY = "overlay.boxes"


def event_families(manifest: dict[str, Any] | None) -> list[str]:
    """The domain-event families this manifest may publish, in a stable
    order."""
    manifest = manifest if isinstance(manifest, dict) else {}
    provides = manifest.get("provides")
    families: list[str] = []
    for capability in ([provides] if isinstance(provides, str) else provides or []):
        for family in PROVIDES_PUBLISHES.get(str(capability), ()):
            if family not in families:
                families.append(family)
    if manifest.get("overlay") is True and OVERLAY_FAMILY not in families:
        families.append(OVERLAY_FAMILY)
    return families


def _subject_ok(subject: str) -> bool:
    return bool(subject) and bool(_SAFE_SUBJECT.match(subject)) and len(subject) <= 200


def _alert_token(value: str) -> str:
    """Byte-for-byte the SDK's ``alerts._sanitize_subject_token``: the
    app's alert subject is ``opennvr.alerts.app.<this>.<camera>``, so the
    publish permission must be spelled exactly as the SDK spells it."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", value).strip("_")
    return cleaned or "unknown"


def requested_scopes(manifest: dict[str, Any] | None) -> list[str]:
    """The well-formed ``requires_scopes`` of a manifest, in order."""
    manifest = manifest if isinstance(manifest, dict) else {}
    out: list[str] = []
    for scope in manifest.get("requires_scopes") or []:
        text = str(scope).strip()
        if _SCOPE_RE.match(text) and text not in out:
            out.append(text)
    return out


def wanted_grants(manifest: dict[str, Any] | None) -> dict[str, list[str]]:
    """What a manifest asks for on the bus beyond the base set: event
    scopes to read and event families to publish."""
    return {"scopes": requested_scopes(manifest), "families": event_families(manifest)}


def pending_grants(manifest: dict[str, Any] | None,
                   approved: dict[str, Any] | None) -> dict[str, list[str]]:
    """What the manifest asks for that has not been approved. ``approved``
    None (a row from before approvals) means nothing is pending."""
    wanted = wanted_grants(manifest)
    if approved is None:
        return {"scopes": [], "families": []}
    return {k: [v for v in wanted[k] if v not in set(approved.get(k) or [])] for k in wanted}


def app_permissions(app_id: str, manifest: dict[str, Any] | None,
                    approved: dict[str, Any] | None = None) -> dict[str, list[str]]:
    """``{"publish": [...], "subscribe": [...]}`` for one app.

    ``approved`` (``{"scopes": [...], "families": [...]}``) limits the
    event scopes and published families to what was approved; a widened
    manifest gets nothing more until someone approves it. None keeps the
    manifest's own asks (a row from before approvals existed)."""
    manifest = manifest if isinstance(manifest, dict) else {}
    ok_scopes = None if approved is None else set(approved.get("scopes") or [])
    ok_families = None if approved is None else set(approved.get("families") or [])
    subscribe: list[str] = list(BASE_SUBSCRIBE)
    publish: list[str] = list(BASE_PUBLISH)

    # The subject pattern the manifest declares it consumes — honoured
    # when it stays inside the families above (a manifest cannot widen
    # itself onto the domain-event tree; scopes do that).
    declared = manifest.get("subscribes")
    for pattern in ([declared] if isinstance(declared, str) else declared or []):
        if not isinstance(pattern, str) or not _subject_ok(pattern):
            continue
        if pattern.startswith(("opennvr.inference.", "opennvr.tier0.", "opennvr.alerts.")):
            if pattern not in subscribe:
                subscribe.append(pattern)

    for scope in requested_scopes(manifest):
        if ok_scopes is not None and scope not in ok_scopes:
            continue
        m = _SCOPE_RE.match(scope)
        if m:
            subject = f"opennvr.events.{m.group(1)}.>"
            if subject not in subscribe:
                subscribe.append(subject)

    publish.append(f"opennvr.alerts.app.{_alert_token(app_id)}.>")
    for family in event_families(manifest):
        if ok_families is not None and family not in ok_families:
            continue
        publish.append(f"opennvr.events.{family}.>")
    return {"publish": publish, "subscribe": subscribe}


def _q(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_users_conf(apps: Iterable[Any]) -> str:
    """The NATS ``authorization`` block for every app that holds a key.
    ``apps`` are InstalledApp rows (need ``id``, ``manifest_json``,
    ``nats_password_bcrypt``)."""
    entries: list[str] = []
    for row in apps:
        pw = getattr(row, "nats_password_bcrypt", None)
        if not pw or not re.match(r"^[A-Za-z0-9._-]{1,100}$", str(row.id)):
            continue
        perms = app_permissions(str(row.id), getattr(row, "manifest_json", None),
                                getattr(row, "approved_scopes", None))
        entries.append(
            "    {\n"
            f"      user: {_q(str(row.id))}\n"
            f"      password: {_q(str(pw))}\n"
            "      permissions: {\n"
            f"        publish: {{ allow: [{', '.join(_q(s) for s in perms['publish'])}] }}\n"
            f"        subscribe: {{ allow: [{', '.join(_q(s) for s in perms['subscribe'])}] }}\n"
            "      }\n"
            "    }"
        )
    if not entries:
        # NATS rejects an empty users list; a user nobody can match keeps
        # the file valid until the first app is issued a key.
        entries.append(
            "    { user: \"_no_apps_yet\", password: \"$2b$10$"
            "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\", "
            "permissions: { publish: { deny: [\">\"] }, subscribe: { deny: [\">\"] } } }"
        )
    body = ",\n".join(entries)
    return (
        "# Generated by OpenNVR core (services/nats_users.py) — do not edit.\n"
        "# One user per installed app: user = app id, password = bcrypt(app key).\n"
        "authorization {\n"
        "  users: [\n"
        f"{body}\n"
        "  ]\n"
        "}\n"
    )


def write_users_conf(db, path: str | os.PathLike | None = None) -> bool:
    """Render every installed app into the users file, atomically.
    ``False`` (and a log line) when the path is unset or unwritable —
    the bus keeps its previous users; nothing else fails."""
    from core.config import settings
    from models import InstalledApp

    configured = str(path or settings.nats_users_conf or "").strip()
    if not configured:
        return False
    target = Path(configured)
    rows = db.query(InstalledApp).all()
    text = render_users_conf(rows)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".users.", suffix=".conf", dir=str(target.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o640)
        os.replace(tmp, target)
    except OSError as exc:
        logger.error("could not write the apps-bus users file %s: %s — the apps bus "
                     "keeps its previous users and refuses every app whose key is not "
                     "in it. Usually ownership: the directory must be writable by the "
                     "user core runs as (docker-entrypoint.sh chowns it on start)",
                     target, exc)
        return False
    logger.info("apps-bus users file written: %d app(s) → %s",
                sum(1 for r in rows if getattr(r, "nats_password_bcrypt", None)), target)
    return True
