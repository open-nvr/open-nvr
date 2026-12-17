# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The system administrator: the deployment's superuser account.

A deployment has one superuser, made at first-time setup
(docs/design/single-superuser-plan.md). It holds every permission and
every camera, but nobody else may see or act on it, administrators
included, and it may not change its own role, permissions, active
state, username, e-mail or names, nor delete itself. Its self-service is
its password and its own two-factor sign-in (My account).

:func:`guard_target` is the one rule every route and service that acts on
another account calls before it does anything:

* the target is not a superuser: nothing to do;
* someone else asks: 404 "User not found", exactly what an unknown id
  gets, so the answer does not reveal that the account exists;
* the superuser asks about themselves: allowed for a read
  (``self_ok=True``), refused with 403 for any change.

Until sites are moved to a single superuser, "the owner" is any superuser:
the rule then keeps superusers off each other's accounts too.
"""
from __future__ import annotations

from fastapi import HTTPException, status

#: How the account is named to anyone but itself (audit log, reports).
DISPLAY_NAME = "System administrator"

#: The answer to a change the account may not make to itself.
LOCKED = ("The system administrator account can't be changed here. Its password "
          "and two-factor sign-in are managed from My account.")


def is_owner(user) -> bool:
    """True for a person who is a superuser. API tokens and app principals
    are never the owner, even when they act for it."""
    if user is None:
        return False
    from services.api_tokens import is_token_principal

    if is_token_principal(user):
        return False
    return getattr(user, "is_superuser", False) is True


def not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")


def guard_target(actor, target, *, self_ok: bool = False) -> None:
    """Refuse ``actor`` acting on ``target`` when ``target`` is the owner.

    Someone else gets 404 (the account does not exist for them); the owner
    on their own account passes only when ``self_ok``, for a read."""
    if target is None or getattr(target, "is_superuser", False) is not True:
        return
    actor_id = getattr(actor, "id", None)
    from services.api_tokens import is_token_principal

    if actor is None or is_token_principal(actor) or actor_id != target.id:
        raise not_found()
    if not self_ok:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=LOCKED)


def guard_target_id(db, actor, user_id: int, *, self_ok: bool = False) -> None:
    """:func:`guard_target` for a route that has only the id."""
    from models import User

    target = db.query(User).filter(User.id == user_id).first()
    guard_target(actor, target, self_ok=self_ok)
