# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every permission OpenNVR knows, in code.

The ``permissions`` table mirrors this list for foreign keys; it is not
edited through the API any more. A permission name is never renamed or
split once shipped: API token scopes, plugins and Home Assistant refer to
it, and ``services.api_tokens.ALLOWED_SCOPES`` silently drops unknown names.

``kind`` says what holding the permission means:

* ``view``   — reading something; safe to hand out widely;
* ``admin``  — changing configuration or acting on other people's things;
* ``wildcard`` — ``full_access``: every permission (core.permission_rule).

The seeding lists (scripts/init_db.py, services/permission_catalog.py) still
decide which roles get a permission on a fresh install and on upgrade; a test
keeps them and this catalogue the same set.
"""
from __future__ import annotations

from typing import Literal, NamedTuple

Kind = Literal["view", "admin", "wildcard"]


class CataloguePermission(NamedTuple):
    name: str
    group: str
    label: str
    kind: Kind


def _p(name: str, group: str, label: str, kind: Kind) -> CataloguePermission:
    return CataloguePermission(name, group, label, kind)


CATALOGUE: tuple[CataloguePermission, ...] = (
    _p("full_access", "Admin", "Everything (administrators)", "wildcard"),
    # Users and roles
    _p("users.view", "Users", "See users", "view"),
    _p("users.manage", "Users", "Create and manage users", "admin"),
    _p("roles.view", "Roles", "See roles", "view"),
    _p("roles.manage", "Roles", "Create, rename and delete roles", "admin"),
    _p("permissions.manage", "Roles", "Set what a role may do", "admin"),
    # Audit
    _p("audit.view", "Audit", "See the audit log", "view"),
    _p("compliance.view", "Audit", "See compliance reports", "view"),
    # Cameras
    _p("cameras.view", "Cameras", "See cameras", "view"),
    _p("cameras.manage", "Cameras", "Add, edit and delete cameras", "admin"),
    _p("cameras.assign", "Cameras", "Give people access to cameras", "admin"),
    _p("camera_device.write", "Cameras", "Change settings on the camera itself", "admin"),
    _p("ptz.control", "Cameras", "Move PTZ cameras and use presets", "view"),
    _p("onvif.discover", "Cameras", "Discover and probe ONVIF devices", "admin"),
    # Live
    _p("live.view", "Live", "Watch live video", "view"),
    _p("live.audio", "Live", "Hear camera audio", "view"),
    _p("tours.manage", "Live", "Create and edit Live View tours", "admin"),
    # Recordings
    _p("recordings.view", "Recordings", "Play back recordings", "view"),
    _p("recordings.export", "Recordings", "Download recording clips", "view"),
    _p("recordings.manage", "Recordings", "Recording schedule, storage and retention", "admin"),
    _p("recordings.pause", "Recordings", "Pause recording", "admin"),
    _p("recordings.approve", "Recordings", "Approve footage exports and deletions", "admin"),
    _p("events.create", "Recordings", "Create and end manual events", "admin"),
    _p("search.view", "Recordings", "Search visits, people and journeys", "view"),
    # Alerts
    _p("alerts.view", "Alerts", "See alarms", "view"),
    _p("alerts.sound", "Alerts", "Hear alarm sounds", "view"),
    _p("alerts.manage", "Alerts", "Alarm actions and alarm settings", "admin"),
    # Settings and network
    _p("settings.view", "Settings", "See settings", "view"),
    _p("settings.manage", "Settings", "Change settings", "admin"),
    _p("network.view", "Network", "See network settings", "view"),
    _p("network.manage", "Network", "Change network settings", "admin"),
    # AI and apps
    _p("ai.view", "AI", "See AI engines and models", "view"),
    _p("ai.manage", "AI", "Configure AI engines and models", "admin"),
    _p("byom.manage", "AI", "Manage custom AI models", "admin"),
    _p("apps.view", "Apps", "Browse the App Catalog and installed apps", "view"),
    _p("apps.actions", "Apps", "Trigger app actions", "admin"),
    _p("apps.install", "Apps", "Install and uninstall apps", "admin"),
    _p("apps.manage", "Apps", "Enable, disable and configure apps", "admin"),
    _p("workflows.view", "Workflows", "See workflows and their runs", "view"),
    _p("workflows.manage", "Workflows", "Create, edit and switch workflows", "admin"),
    _p("workflows.approve", "Workflows", "Answer workflow approvals", "admin"),
    # Integrations and cloud
    _p("integrations.view", "Integrations", "See integrations", "view"),
    _p("integrations.manage", "Integrations", "Configure integrations", "admin"),
    _p("cloud.view", "Cloud", "See cloud settings", "view"),
    _p("cloud.manage", "Cloud", "Configure cloud settings", "admin"),
    _p("api_tokens.manage", "Integrations", "Create and revoke API tokens", "admin"),
    # System
    _p("firmware.view", "System", "See firmware and update status", "view"),
    _p("firmware.manage", "System", "Apply firmware updates", "admin"),
    _p("system.update", "System", "Install OpenNVR updates", "admin"),
    _p("byok.manage", "System", "Manage encryption keys", "admin"),
)

BY_NAME: dict[str, CataloguePermission] = {p.name: p for p in CATALOGUE}
NAMES: frozenset[str] = frozenset(BY_NAME)

#: The permission every administrator role holds; the built-in ``admin``
#: role never loses it.
WILDCARD = "full_access"


def is_builtin(name: str) -> bool:
    return name in BY_NAME


def describe(name: str) -> dict:
    """What the dashboard shows for a permission row: its group, label and
    kind, or ``custom`` for a row OpenNVR does not use."""
    entry = BY_NAME.get(name)
    if entry is None:
        return {"group": "Custom", "label": name, "kind": "custom", "builtin": False}
    return {"group": entry.group, "label": entry.label, "kind": entry.kind, "builtin": True}
