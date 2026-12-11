# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Downloading recorded footage: the ``recordings.export`` permission.

Playing footage back (``recordings.view``) leaves it on the site; a
download is a copy that leaves it. They used to be one permission, so a
role that should only watch could take clips away. Now a download takes
both, and the camera grant as before.

Upgrade: on the boot that creates ``recordings.export``, every role holding
``recordings.view`` gets it (services.permission_catalog backfill), and so
does every user given ``recordings.view`` by an allow override
(``carry_over_view_overrides``). Nobody loses downloads on upgrade.

API tokens: the token route table and the published contract keep
``recordings.view`` as the scope of the export ticket, so a Home Assistant
token minted before this change keeps working. The token's OWNER must hold
``recordings.export``, so taking it off a role stops that role's tokens too.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect
from sqlalchemy.orm import Session

log = logging.getLogger(__name__)

EXPORT_PERMISSION = "recordings.export"
VIEW_PERMISSION = "recordings.view"


def can_export(user) -> bool:
    """Whether ``user`` (a signed-in user or an API token) may download a
    clip. Assumes ``recordings.view`` was already checked."""
    from core.permission_rule import holds
    from services.api_tokens import is_token_principal

    if is_token_principal(user):
        # The scope is recordings.view (contract.json); the owner decides.
        return holds(user.user, EXPORT_PERMISSION)
    return holds(user, EXPORT_PERMISSION)


def carry_over_view_overrides(db: Session, permission) -> int:
    """Give every user with an allow override on ``recordings.view`` the same
    allow (and the same end date) on ``permission``.

    Runs in the transaction that creates ``recordings.export`` (see
    services.permission_catalog), so it happens once. A deny on
    ``recordings.view`` needs no copy: a download takes both permissions.
    Returns the number of overrides written."""
    from models import Permission, UserPermissionOverride

    # The session's own connection: an inspector on the engine may hand back
    # this same connection and roll the open transaction back on release.
    if not inspect(db.connection()).has_table("user_permission_overrides"):
        return 0

    view = db.query(Permission).filter(Permission.name == VIEW_PERMISSION).first()
    if view is None:
        return 0
    allows = (db.query(UserPermissionOverride)
              .filter(UserPermissionOverride.permission_id == view.id,
                      UserPermissionOverride.allow.is_(True))
              .all())
    written = 0
    for row in allows:
        exists = (db.query(UserPermissionOverride.id)
                  .filter(UserPermissionOverride.user_id == row.user_id,
                          UserPermissionOverride.permission_id == permission.id)
                  .first())
        if exists is None:
            db.add(UserPermissionOverride(
                user_id=row.user_id, permission_id=permission.id, allow=True,
                created_by=row.created_by, expires_at=row.expires_at))
            written += 1
    if written:
        log.warning("Downloading clips is now the %s permission: %d user(s) "
                    "allowed %s by an override got it too",
                    EXPORT_PERMISSION, written, VIEW_PERMISSION)
    return written
