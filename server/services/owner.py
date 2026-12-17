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

#: The id others see in place of the account's own: on a camera it added,
#: as the ``sub`` of an app's user context. Ids start at 1, so 0 is nobody else.
PUBLIC_ID = 0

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


def is_admin(user) -> bool:
    """True for an administrator: the system administrator, or a person
    whose roles give ``full_access`` (a deny override on ``full_access``
    takes it away). Administrators may do whatever only the system
    administrator could before, except act on that account
    (:func:`guard_target`). API tokens and apps are never administrators,
    whatever scope they carry, so routes that refuse every token still do."""
    if is_owner(user):
        return True
    from models import User

    if not isinstance(user, User):
        return False
    from core.permission_rule import WILDCARD, holds

    return holds(user, WILDCARD)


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


# ── hidden from everyone else (plan S3) ───────────────────────────────


def visible_users(query, viewer):
    """Narrow a ``User`` query to the accounts ``viewer`` may see: every
    account but a superuser other than ``viewer``."""
    from sqlalchemy import or_

    from models import User

    viewer_id = getattr(viewer, "id", None) if is_owner(viewer) else None
    if viewer_id is None:
        return query.filter(User.is_superuser.isnot(True))
    return query.filter(or_(User.is_superuser.isnot(True), User.id == viewer_id))


def owner_ids(db) -> set[int]:
    """Ids of every superuser account."""
    from models import User

    return {uid for (uid,) in db.query(User.id).filter(User.is_superuser.is_(True))}


def hidden_ids(db, viewer) -> set[int]:
    """Ids ``viewer`` must not see: every superuser but ``viewer`` itself."""
    ids = owner_ids(db)
    if is_owner(viewer):
        ids.discard(getattr(viewer, "id", None))
    return ids


def public_id(user_id, hidden: set[int]):
    """``user_id`` as a viewer who may not see ``hidden`` may see it."""
    return PUBLIC_ID if user_id is not None and user_id in hidden else user_id


def subject(user) -> str:
    """The user id handed to an app (token ``sub``): PUBLIC_ID for the
    system administrator, whose own id an app has no need for."""
    from services.api_tokens import is_token_principal

    # Looks through an API token to its owner, as public_name does.
    person = getattr(user, "user", None) if is_token_principal(user) else user
    return str(PUBLIC_ID if getattr(person, "is_superuser", False) is True else user.id)


def user_for_subject(db, sub):
    """The user an app's ``sub`` names (see :func:`subject`), or ``None``."""
    from models import User

    try:
        uid = int(sub)
    except (TypeError, ValueError):
        return None
    if uid == PUBLIC_ID:
        return (db.query(User).filter(User.is_superuser.is_(True))
                .order_by(User.id.asc()).first())
    user = db.get(User, uid)
    # A superuser is reached only as PUBLIC_ID, the one name it is given.
    return None if user is None or user.is_superuser is True else user


def public_name(user) -> str | None:
    """The name to write into a record others will read: the username, or
    "System administrator" for a superuser."""
    if user is None:
        return None
    from services.api_tokens import is_token_principal

    # A token acts for its owner and carries the owner's username: an API
    # token of the system administrator is named like the account.
    person = getattr(user, "user", None) if is_token_principal(user) else user
    if getattr(person, "is_superuser", False) is True:
        return DISPLAY_NAME
    return getattr(user, "username", None)


class Masker:
    """Rewrites records for ``viewer`` so a hidden superuser shows as
    "System administrator": no id, no username, no e-mail, wherever they
    appear (the actor, the subject of a ``user`` row, strings in details)."""

    def __init__(self, db, viewer):
        from models import User

        self.ids = hidden_ids(db, viewer)
        self.words: set[str] = set()
        if self.ids:
            for username, email in db.query(User.username, User.email).filter(
                    User.id.in_(self.ids)):
                self.words |= {w for w in (username, email) if w}

    def __bool__(self) -> bool:
        return bool(self.ids)

    def hides(self, user_id) -> bool:
        try:
            return user_id is not None and int(user_id) in self.ids
        except (TypeError, ValueError):
            return False

    def actor(self, user_id, username):
        """(user_id, username) as ``viewer`` may see them."""
        if self.hides(user_id):
            return None, DISPLAY_NAME
        return user_id, username

    def entity(self, entity_type, entity_id):
        if entity_type == "user" and self.hides(entity_id):
            return None
        return entity_id

    def scrub(self, value, key: str | None = None):
        """``value`` with the hidden accounts' usernames and e-mail addresses
        replaced, recursively through dicts and lists. Only under keys that
        name a person (``username``, ``email``, ``requested_by``...): a
        username such as "admin" is also a role name, and a role stays."""
        if not self.words:
            return value
        if isinstance(value, int) and not isinstance(value, bool) and _ids_a_person(key):
            return None if self.hides(value) else value
        if isinstance(value, str):
            return DISPLAY_NAME if (_names_a_person(key) and value in self.words) else value
        if isinstance(value, dict):
            return {k: self.scrub(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [self.scrub(v, key) for v in value]
        return value

    def scrub_text(self, text):
        """A JSON details string, scrubbed as :meth:`scrub` does; text that
        is not JSON is left as it is."""
        if not self.words or not isinstance(text, str):
            return text
        import json

        try:
            parsed = json.loads(text)
        except ValueError:
            return text
        return json.dumps(self.scrub(parsed))


#: Keys whose string values name a person.
_PERSON_KEYS = frozenset({
    "username", "user", "email", "actor", "by", "owner", "holder", "target",
    "requested_by", "decided_by", "acknowledged_by", "created_by", "approved_by",
})


def _ids_a_person(key) -> bool:
    """Keys whose integer values are a user id (``user_id``,
    ``target_user_id``, a camera's ``owner_id``...)."""
    return bool(key) and str(key).lower().endswith(("user_id", "owner_id"))


def _names_a_person(key) -> bool:
    if not key:
        return False
    k = str(key).lower()
    return k in _PERSON_KEYS or k.endswith(("_username", "_email", "_user"))


def actor_label(user) -> str:
    """``user:<name>`` for records that name who acted (timeline events,
    site mode, entity commands): the system administrator acts as
    ``user:System administrator``."""
    return f"user:{public_name(user)}"
