# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one rule for whether a signed-in user holds a permission (#1154).

It used to live in three places that had to agree by hand:
``core.permissions.user_has_permission``, ``services.api_tokens._owner_has``
(a copy, to dodge the core.auth <-> core.permissions import cycle) and
``GET /users/me/permissions``. All three now call this module, which
imports nothing from the app, so any of them can use it without a cycle.

The rule, in order:

1. a superuser holds everything (overrides on a superuser are refused);
2. a per-user override decides, if there is one: allow or deny. A deny beats
   the role's ``full_access``;
3. otherwise the roles do (the primary role and any extra roles, added
   together), with ``full_access`` as a wildcard, unless the
   user has a deny on ``full_access`` itself.

An allow override on ``full_access`` is never honoured: making someone an
administrator happens through their role or superuser status. API tokens
are narrowed further by their scopes in ``services.api_tokens``; this rule
is about the person.
"""

from __future__ import annotations

from collections.abc import Iterable

#: The role permission that stands for every permission.
WILDCARD = "full_access"


def roles_of(user) -> list:
    """The user's roles: the primary one first, then any extra roles
    (#1154 step 6), without repeats."""
    out, seen = [], set()
    for role in [getattr(user, "role", None), *(getattr(user, "extra_roles", None) or [])]:
        # By id where there is one; a bare object (a stand-in role) by itself.
        key = getattr(role, "id", None) or id(role)
        if role is not None and key not in seen:
            seen.add(key)
            out.append(role)
    return out


def role_permission_names(user) -> frozenset[str]:
    """The names of the permissions on all the user's roles, added
    together (empty with none)."""
    return frozenset(p.name for role in roles_of(user)
                     for p in (getattr(role, "permissions", None) or []))


def overrides(user) -> dict[str, bool]:
    """The user's per-user overrides, ``{permission: allow}``. Loaded with the
    user (``User.permission_overrides``), so reading them costs no query."""
    rows = getattr(user, "permission_overrides", None) or []
    out: dict[str, bool] = {}
    for row in rows:
        perm = getattr(row, "permission", None)
        if perm is not None:
            out[perm.name] = bool(row.allow)
    return out


def holds(user, permission: str) -> bool:
    """True if the signed-in ``user`` holds ``permission``."""
    if getattr(user, "is_superuser", False):
        return True
    own = overrides(user)
    if permission in own and not (permission == WILDCARD and own[permission]):
        return own[permission]
    names = role_permission_names(user)
    if permission in names:
        return True
    return WILDCARD in names and own.get(WILDCARD) is not False


def effective_permissions(user, catalogue: Iterable[str]) -> list[str]:
    """Every permission in ``catalogue`` the user holds, in catalogue order:
    what the dashboard is told the user may do. ``full_access`` is left out
    when the user has any deny: the dashboard reads it as "everything" and
    would show controls the server refuses."""
    held = [name for name in catalogue if holds(user, name)]
    if WILDCARD in held and not all(overrides(user).values()):
        held.remove(WILDCARD)
    return held
