# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every route's gate, and every permission's routes (RBAC plan P1-1, P1-4).

Each route is classified by what its dependencies check:

* ``permission:<name>`` — ``RequirePermission`` (the target for people);
* ``admin``              — ``get_current_admin`` (the system administrator or
  a ``full_access`` holder);
* ``owner``              — ``get_current_owner`` (the system administrator);
* ``signed-in``          — any active user, nothing more;
* ``machine:<dep>``      — a service credential (site key, app key, host
  agent, media server hook, provider);
* ``own-check``          — the handler authenticates the caller itself;
* ``public``             — no credential (sign-in, health, the SPA).

The test is a report that cannot grow: ``tests/data/route_gates.json`` lists
every route that is ``signed-in``, ``own-check`` or ``public`` today, and every
catalogue permission no route checks yet. A new route of those kinds, or a
new permission nothing checks, fails here; as routes gain a permission
check, delete them from the file (a stale entry fails too). Regenerate
with ``UPDATE_ROUTE_GATES=1 pytest tests/test_route_gates.py`` and review
the diff.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1]
BASELINE = SERVER / "tests" / "data" / "route_gates.json"

#: Dependencies that authenticate a service, not a person.
MACHINE = {
    "_require_internal_key", "_provider", "_acting_user", "_require_agent",
    "get_register_principal", "get_read_principal", "egress_check",
    "_require_site_key",
}
#: Handlers that read the credential themselves (recordings: a bearer;
#: media-server hooks: their secret; signed media: the signature; the
#: plugin gateway: the plugin's own client token).
OWN_CHECK_PREFIXES = ("/api/v1/recordings/", "/api/v1/mediamtx/", "/api/v1/media/s/",
                      "/api/v1/events/ws", "/api/v1/site-agent")
#: Routes meant to answer without a credential: sign-in, health, the
#: public signing keys, and a browser asking about its own firewall state
#: (reachable while blocked, by design).
PUBLIC_PREFIXES = ("/api/v1/auth/", "/health", "/.well-known/",
                   "/api/v1/device-firewall/status")
#: The dashboard's own routes. main.py registers ``/{file_path:path}`` when
#: the app is built and ``/`` when it is not (CI, API-only), so they are
#: left out of the map: they serve the public page, never data.
DASHBOARD_PATHS = frozenset({"/", "/{file_path:path}"})


def _deps(dependant, out: set[str]) -> None:
    from core.permissions import RequirePermission

    call = dependant.call
    if isinstance(call, RequirePermission):
        out.add("permission:" + call.permission_name)
    else:
        out.add(getattr(call, "__name__", type(call).__name__))
    for sub in dependant.dependencies:
        _deps(sub, out)


def _gate(path: str, deps: set[str]) -> str:
    perms = sorted(d for d in deps if d.startswith("permission:"))
    if perms:
        return " + ".join(perms)
    if "get_current_owner" in deps:
        return "owner"
    if "get_current_admin" in deps:
        return "admin"
    machine = sorted(deps & MACHINE)
    if machine:
        return "machine:" + machine[0]
    if deps & {"get_current_active_user", "get_current_user"}:
        return "signed-in"
    if path.startswith(OWN_CHECK_PREFIXES):
        return "own-check"
    if path.startswith(PUBLIC_PREFIXES):
        return "public"
    return "unknown"


def _route_gates() -> dict[str, str]:
    from fastapi.routing import APIRoute, APIWebSocketRoute

    import main

    gates: dict[str, str] = {}
    for route in main.app.routes:
        if not isinstance(route, (APIRoute, APIWebSocketRoute)):
            continue
        if route.path in DASHBOARD_PATHS:
            continue
        deps: set[str] = set()
        _deps(route.dependant, deps)
        methods = sorted(getattr(route, "methods", None) or ["WS"])
        for method in methods:
            gates[f"{method} {route.path}"] = _gate(route.path, deps)
    return gates


def _catalogue() -> set[str]:
    init_db = (SERVER / "scripts" / "init_db.py").read_text(encoding="utf-8")
    late = (SERVER / "services" / "permission_catalog.py").read_text(encoding="utf-8")
    return (set(re.findall(r'get_or_create_perm\(\s*"([a-z_.]+)"', init_db))
            | set(re.findall(r'NewPermission\(\s*"([a-z_.]+)"', late)))


def _checked_in_code() -> set[str]:
    """Permissions checked anywhere: route dependencies and the explicit
    checks in handlers and services (user_has_permission, holds, ...)."""
    names: set[str] = set()
    pattern = re.compile(r'["\']([a-z_]+\.[a-z_.]+)["\']')
    catalogue = _catalogue()
    for folder in ("routers", "services", "core", "middleware"):
        for path in (SERVER / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "permission" not in text.lower():
                continue
            names |= {n for n in pattern.findall(text) if n in catalogue}
    return names


@pytest.fixture(scope="module")
def report():
    gates = _route_gates()
    by_kind = {k: sorted(r for r, g in gates.items() if g == k)
               for k in ("signed-in", "own-check", "public", "unknown")}
    used = {p.split(":", 1)[1] for g in gates.values() for p in g.split(" + ")
            if p.startswith("permission:")}
    unchecked = sorted(_catalogue() - used - {"full_access"})
    current = {**by_kind, "permissions_no_route_checks": unchecked}
    if os.environ.get("UPDATE_ROUTE_GATES"):
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return gates, current, json.loads(BASELINE.read_text(encoding="utf-8"))


def test_no_route_has_an_unknown_gate(report):
    _gates, current, _base = report
    assert current["unknown"] == [], "classify these routes in test_route_gates.py"


@pytest.mark.parametrize("kind", ["signed-in", "own-check", "public"])
def test_no_new_route_skips_a_permission(report, kind):
    _gates, current, base = report
    new = sorted(set(current[kind]) - set(base[kind]))
    assert not new, (f"New {kind} route(s): give each a RequirePermission (or an "
                     f"admin gate) rather than adding it to {BASELINE.name}: {new}")


@pytest.mark.parametrize("kind", ["signed-in", "own-check", "public"])
def test_the_baseline_only_shrinks(report, kind):
    _gates, current, base = report
    stale = sorted(set(base[kind]) - set(current[kind]))
    assert not stale, f"Remove from {BASELINE.name} ({kind}): {stale}"


def test_no_new_permission_goes_unchecked(report):
    _gates, current, base = report
    new = sorted(set(current["permissions_no_route_checks"]) - set(base["permissions_no_route_checks"]))
    assert not new, f"Permission(s) no route checks: {new}"
    stale = sorted(set(base["permissions_no_route_checks"]) - set(current["permissions_no_route_checks"]))
    assert not stale, f"Now checked by a route; remove from {BASELINE.name}: {stale}"


def test_the_permissions_nothing_checks_at_all():
    """The worst case: a permission no route and no handler checks, so
    ticking it on a role does nothing. Each is on the RBAC plan."""
    never = _catalogue() - _checked_in_code() - {"full_access"}
    base = set(json.loads(BASELINE.read_text(encoding="utf-8"))["permissions_no_route_checks"])
    assert never <= base, sorted(never - base)
