# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Alarm sound as a permission (#1154 step 5, follow-up to #1148).

``alerts.sound`` ("Hear alarm sounds") says whether an account's dashboard
plays alarm sounds; the alerts themselves still show. It is backfilled from
``alerts.view``, so everyone who sees alarms keeps hearing them.

Silencing one person is a deny override; a whole role, taking the
permission off the role. #1148's per-user column ``users.alarm_sound_enabled``
is retired: on the boot that creates ``alerts.sound``, every account it had
silenced gets a deny override instead (:func:`carry_over_silenced_users`).
The column stays in the table, unread, until a later release drops it.

``alarm_sound_enabled`` on the users API is kept as a shortcut over the
permission: reading it gives whether the account holds ``alerts.sound``,
and setting it sets or clears the override (:func:`set_alarm_sound`).
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from core.permission_rule import WILDCARD, overrides, role_permission_names

SOUND_PERMISSION = "alerts.sound"

log = logging.getLogger(__name__)


def _role_gives_sound(user) -> bool:
    names = role_permission_names(user)
    if SOUND_PERMISSION in names:
        return True
    return WILDCARD in names and overrides(user).get(WILDCARD) is not False


def set_alarm_sound(db: Session, actor, user, on: bool, *, request=None) -> None:
    """Turn ``user``'s alarm sound on or off with the fewest override rows:
    off is a deny; on clears the override when the role gives the sound,
    and allows it otherwise. Raises ``OverrideRefusedError`` (a superuser
    target, a non-superuser actor)."""
    from services.permission_overrides import set_override

    # Off: deny. On: no override when the role gives it, else allow.
    want: bool | None = False
    if on:
        want = None if _role_gives_sound(user) else True
    set_override(db, actor, user, SOUND_PERMISSION, want, request=request)


def carry_over_silenced_users(db: Session, permission) -> int:
    """Give every account #1148 silenced a deny override on ``permission``.

    Runs in the transaction that creates ``alerts.sound`` (see
    services.permission_catalog), so it happens once. Superusers hold every
    permission and cannot be silenced this way: they are only logged. Returns
    the number of overrides written."""
    # The session's own connection: an inspector on the engine may hand back
    # this same connection and roll the open transaction back on release.
    insp = inspect(db.connection())
    if not insp.has_table("users") or not insp.has_table("user_permission_overrides"):
        return 0
    if "alarm_sound_enabled" not in {c["name"] for c in insp.get_columns("users")}:
        return 0
    rows = db.execute(text(
        "SELECT id, is_superuser FROM users WHERE alarm_sound_enabled = :off"),
        {"off": False}).all()
    from models import UserPermissionOverride

    written = 0
    for uid, is_superuser in rows:
        if is_superuser:
            continue
        exists = (db.query(UserPermissionOverride.id)
                  .filter(UserPermissionOverride.user_id == uid,
                          UserPermissionOverride.permission_id == permission.id)
                  .first())
        if exists is None:
            db.add(UserPermissionOverride(user_id=uid, permission_id=permission.id,
                                          allow=False))
            written += 1
    supers = sum(1 for _uid, s in rows if s)
    if written or supers:
        log.warning(
            "Alarm sound is now the %s permission: %d silenced account(s) "
            "got a deny override; %d silenced superuser(s) hear alarms again "
            "(a superuser holds every permission; mute the browser instead)",
            SOUND_PERMISSION, written, supers)
    return written
