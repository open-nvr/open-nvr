# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Permissions added after the initial seed, and how existing installs get them.

One list, used by both seeding paths so they cannot drift:

* ``scripts/init_db.py`` seeds them on a fresh install;
* ``main.py`` seeds them on the boot that upgrades an existing install.

``backfill_from`` is the behaviour-preserving rule (see
``services.apps_view_backfill.backfill_permission``). When a new permission
starts gating something people could already do, the roles that could do it
yesterday get it on the upgrade boot. ``None`` means the permission guards
a NEW ability, so only admins get it (through ``full_access``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple


class NewPermission(NamedTuple):
    name: str
    description: str
    #: Grant to every role holding this permission on the boot that creates it.
    backfill_from: str | None = None
    #: Called as ``on_create(db, permission)`` in the same transaction, on
    #: the boot that creates the permission: data to carry over once.
    on_create: Callable[[Any, Any], Any] | None = None


#: Home Assistant integration / API tokens (HA-004).
NEW_PERMISSIONS_HA: tuple[NewPermission, ...] = (
    # Checked by camera_settings.py since long ago but never seeded, so only
    # superusers passed. Seeding it changes nothing; granting it would widen
    # access to camera hardware settings, which is a product decision.
    NewPermission("camera_device.write", "Change settings on the camera device itself"),
    # PTZ today requires camera OWNERSHIP (or superuser) on /cameras/{id}/ptz
    # and the "manage" tier on the IP-keyed ONVIF tools. ptz.control is an
    # ADDITIONAL requirement HA-107 layers on top of those checks, never a
    # replacement, so it can only narrow who may steer a camera. It follows
    # live.view so that adding it narrows nobody who can PTZ today.
    NewPermission("ptz.control", "Move PTZ cameras and use presets", backfill_from="live.view"),
    NewPermission("events.create", "Create and end manual events"),
    NewPermission("apps.actions", "Trigger app actions through the API"),
    NewPermission("recordings.pause", "Pause recording (only when the site allows it)"),
    NewPermission("api_tokens.manage", "Create and revoke API tokens"),
)


#: Earlier late additions, seeded the same way (kept here so every
#: upgrade-path permission lives in one list).
_EARLIER_LATE_PERMISSIONS: tuple[NewPermission, ...] = (
    NewPermission("apps.install", "Install/uninstall curated App Store apps"),
    # apps.view took the App Catalog off ai.view. Creating the row alone would
    # REVOKE the catalog from everyone who could open it yesterday.
    NewPermission("apps.view", "Browse the App Catalog and view installed apps",
                  backfill_from="ai.view"),
)

#: OpenNVR updates from the app (docs/design/auto-update-implementation-plan.md,
#: UPD-301). A new ability, so nobody but admins gets it on upgrade.
NEW_PERMISSIONS_UPDATE: tuple[NewPermission, ...] = (
    NewPermission("system.update", "Install OpenNVR updates and set the update policy"),
)

#: Agentic Workflows (RFC #620, section 7). The RFC gives viewing to admin,
#: operator and viewer, and managing and approving to admin and operator:
#: exactly the roles that hold cameras.view and cameras.manage by default,
#: so those are the backfill sources.
NEW_PERMISSIONS_WORKFLOWS: tuple[NewPermission, ...] = (
    NewPermission("workflows.view", "View workflows and their runs",
                  backfill_from="cameras.view"),
    NewPermission("workflows.manage", "Create, edit and turn workflows on or off",
                  backfill_from="cameras.manage"),
    NewPermission("workflows.approve", "Answer a workflow's Ask a person approvals",
                  backfill_from="cameras.manage"),
)

#: Camera audio (#1149). Hearing a camera used to come with watching it, so
#: every role that can watch live keeps hearing: nobody loses sound on
#: upgrade. A user hears a camera only with this AND the camera grant's
#: can_hear (services/camera_audio).
NEW_PERMISSIONS_AUDIO: tuple[NewPermission, ...] = (
    NewPermission("live.audio", "Hear camera audio in the dashboard", backfill_from="live.view"),
)

#: Camera access delegation (#1154, step 4). A new ability: until now only a
#: camera's owner or a superuser could give access to it, so nobody gains it
#: on upgrade except through full_access.
NEW_PERMISSIONS_CAMERA_RIGHTS: tuple[NewPermission, ...] = (
    NewPermission("cameras.assign", "Assign camera access to users"),
)

def _carry_over_silenced_users(db, permission):
    from services.alarm_sound import carry_over_silenced_users

    return carry_over_silenced_users(db, permission)


#: Alarm sound (#1154 step 5, follow-up to #1148). Everyone who sees alarms
#: keeps hearing them; accounts #1148's column had silenced get a deny.
NEW_PERMISSIONS_ALARM_SOUND: tuple[NewPermission, ...] = (
    NewPermission("alerts.sound", "Hear alarm sounds", backfill_from="alerts.view",
                  on_create=_carry_over_silenced_users),
)

#: RBAC P3, apps area: enabling, disabling and configuring an app was
#: superuser-only, so it is a new ability for everyone but admins.
NEW_PERMISSIONS_APPS: tuple[NewPermission, ...] = (
    NewPermission("apps.manage", "Enable, disable and configure apps"),
)

#: RBAC P3, search area: search, people and journeys were every signed-in
#: user's (within their cameras). Everyone who sees cameras keeps them.
NEW_PERMISSIONS_SEARCH: tuple[NewPermission, ...] = (
    NewPermission("search.view", "Search visits, people and journeys",
                  backfill_from="cameras.view"),
)

#: RBAC P6-5: approving another person's footage export or deletion under
#: the two-person policy. A new ability, and the policy is off by default,
#: so nobody but admins gets it on upgrade.
NEW_PERMISSIONS_FOOTAGE_APPROVAL: tuple[NewPermission, ...] = (
    NewPermission("recordings.approve",
                  "Approve another person's footage export or deletion"),
)

def _carry_over_view_overrides(db, permission):
    from services.recordings_export import carry_over_view_overrides

    return carry_over_view_overrides(db, permission)


#: Downloading a clip used to come with recordings.view. Every role that
#: plays back keeps downloading, and so does every user given playback by
#: an allow override: nobody loses it on upgrade. An administrator then
#: takes it off the roles that should only watch.
NEW_PERMISSIONS_RECORDINGS_EXPORT: tuple[NewPermission, ...] = (
    NewPermission("recordings.export", "Download recording clips",
                  backfill_from="recordings.view", on_create=_carry_over_view_overrides),
)

#: Live View tours: creating and editing one needed cameras.manage, so a
#: role could not build tours for a display wall without also being able to
#: change cameras. Everyone who could edit tours yesterday keeps it.
NEW_PERMISSIONS_TOURS: tuple[NewPermission, ...] = (
    NewPermission("tours.manage", "Create and edit Live View tours",
                  backfill_from="cameras.manage"),
)

UPGRADE_PATH_PERMISSIONS: tuple[NewPermission, ...] = (
    *_EARLIER_LATE_PERMISSIONS,
    *NEW_PERMISSIONS_HA,
    *NEW_PERMISSIONS_UPDATE,
    *NEW_PERMISSIONS_WORKFLOWS,
    *NEW_PERMISSIONS_AUDIO,
    *NEW_PERMISSIONS_CAMERA_RIGHTS,
    *NEW_PERMISSIONS_ALARM_SOUND,
    *NEW_PERMISSIONS_APPS,
    *NEW_PERMISSIONS_SEARCH,
    *NEW_PERMISSIONS_FOOTAGE_APPROVAL,
    *NEW_PERMISSIONS_RECORDINGS_EXPORT,
    *NEW_PERMISSIONS_TOURS,
)


def seed_new_permissions(db) -> list[tuple[str, int, str | None]]:
    """Create any upgrade-path permission that is missing, with its grants.

    Returns ``(name, roles_granted, backfill_source)`` for each permission
    created on THIS call. The backfill runs only for a permission this call
    created: running it on every boot would resurrect a grant an
    administrator deliberately revoked.
    """
    from models import Permission
    from services.apps_view_backfill import backfill_permission

    created: list[tuple[str, int, str | None]] = []
    for perm in UPGRADE_PATH_PERMISSIONS:
        if db.query(Permission).filter(Permission.name == perm.name).first():
            continue
        # The permission and its behaviour-preserving grants land in ONE
        # transaction. Committed separately, a crash or DB error between the
        # two would leave the permission existing with no grants, and the
        # once-only rule would then never grant it: a silent revocation.
        try:
            row = Permission(name=perm.name, description=perm.description)
            db.add(row)
            db.flush()
            granted = (
                backfill_permission(db, perm.backfill_from, perm.name, commit=False)
                if perm.backfill_from else 0
            )
            if perm.on_create is not None:
                perm.on_create(db, row)
            db.commit()
        except Exception:
            db.rollback()
            raise
        created.append((perm.name, granted, perm.backfill_from))
    return created
