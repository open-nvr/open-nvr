# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""core.permission_rule.explain: the one rule, saying what decided it."""
from __future__ import annotations

import itertools
from types import SimpleNamespace

from core.permission_rule import WILDCARD, explain, holds


def _role(name, *perms):
    return SimpleNamespace(id=hash(name), name=name, permissions=[SimpleNamespace(name=p) for p in perms])


def _user(role=None, extra=(), overrides=None, superuser=False):
    rows = [SimpleNamespace(permission=SimpleNamespace(name=k), allow=v) for k, v in (overrides or {}).items()]
    return SimpleNamespace(is_superuser=superuser, role=role, extra_roles=list(extra),
              permission_overrides=rows)


def test_each_source():
    viewer = _role("viewer", "live.view")
    admin = _role("admin", WILDCARD)
    assert explain(_user(superuser=True), "x") == (True, "superuser", ())
    assert explain(_user(viewer), "live.view") == (True, "role", ("viewer",))
    assert explain(_user(viewer, [admin]), "users.manage") == (True, "wildcard", ("admin",))
    assert explain(_user(viewer, overrides={"live.view": False}), "live.view") == (False, "override", ())
    assert explain(_user(admin, overrides={WILDCARD: False}), "users.manage") == (
        False, "wildcard_denied", ("admin",))
    assert explain(_user(viewer), "users.manage") == (False, "none", ())


def test_every_role_that_gives_it_is_named():
    a, b = _role("a", "live.view"), _role("b", "live.view")
    assert explain(_user(a, [b]), "live.view").roles == ("a", "b")


def test_an_allow_override_on_full_access_is_ignored():
    viewer = _role("viewer", "live.view")
    assert explain(_user(viewer, overrides={WILDCARD: True}), "users.manage") == (False, "none", ())


def test_holds_is_explain_allowed_in_every_combination():
    roles = [None, _role("r", "p"), _role("w", WILDCARD), _role("rw", "p", WILDCARD)]
    over = [{}, {"p": True}, {"p": False}, {WILDCARD: False}, {WILDCARD: True}]
    for role, extra, ov, su in itertools.product(roles, roles, over, (False, True)):
        u = _user(role, [extra] if extra else [], ov, su)
        for perm in ("p", "q", WILDCARD):
            assert holds(u, perm) is explain(u, perm).allowed
            # The rule as documented, written out independently.
            if su:
                want = True
            elif perm in ov and not (perm == WILDCARD and ov[perm]):
                want = ov[perm]
            else:
                names = {p.name for r in (role, extra) if r for p in r.permissions}
                want = perm in names or (WILDCARD in names and ov.get(WILDCARD) is not False)
            assert holds(u, perm) is want, (role and role.name, extra and extra.name, ov, su, perm)
