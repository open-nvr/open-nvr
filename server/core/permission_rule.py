# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one rule for whether a signed-in user holds a permission (#1154).

It used to live in three places that had to agree by hand:
``core.permissions.user_has_permission``, ``services.api_tokens._owner_has``
(a copy, to dodge the core.auth <-> core.permissions import cycle) and
``GET /users/me/permissions``. All three now call this module, which
imports nothing from the app, so any of them can use it without a cycle.

The rule: a superuser holds everything; otherwise the user's role does,
with ``full_access`` as a wildcard. API tokens are narrowed further by their
scopes in ``services.api_tokens``; this rule is about the person.
"""

from __future__ import annotations

from collections.abc import Iterable

#: The role permission that stands for every permission.
WILDCARD = "full_access"


def role_permission_names(user) -> frozenset[str]:
    """The names of the permissions on the user's role (empty with none)."""
    role = getattr(user, "role", None)
    perms = getattr(role, "permissions", None) or []
    return frozenset(p.name for p in perms)


def holds(user, permission: str) -> bool:
    """True if the signed-in ``user`` holds ``permission``."""
    if getattr(user, "is_superuser", False):
        return True
    names = role_permission_names(user)
    return WILDCARD in names or permission in names


def effective_permissions(user, catalogue: Iterable[str]) -> list[str]:
    """Every permission in ``catalogue`` the user holds, in catalogue order:
    what the dashboard is told the user may do."""
    return [name for name in catalogue if holds(user, name)]
