# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Suite-wide isolation for the ``core.*`` module objects.

Every test module is imported at collection time, so a module-level
``from core.config import settings`` binds the object that exists
*then*. A few suites (``test_m1b_mediamtx_hardening``,
``test_m1c_transport_probe``) later purge ``core`` and ``core.*`` from
``sys.modules`` to re-validate ``Settings`` against a fresh
environment. From that point on, any code that resolves the module
lazily — ``routers.apps._internal_api_key`` doing
``from core.config import settings`` at call time — sees a NEW
``settings`` object, while the test module's monkeypatch landed on
the OLD one. The symptom is a test that passes alone and fails in the
full run with a 401 (``test_registry_contract`` found it; several
suites carry private work-arounds for the same thing, e.g.
``test_camera_settings._stable_core_env``).

This fixture snapshots the ``core`` namespace of ``sys.modules``
before each test module runs and restores it afterwards, so a purge
is confined to the module that asked for it. Per-module scope, not
per-test: a module that purges expects its own later tests to keep
the fresh objects.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import sqlite3
import sys

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

_NAMESPACE = ("core",)


def _is_core(name: str) -> bool:
    return any(name == ns or name.startswith(ns + ".") for ns in _NAMESPACE)


@event.listens_for(Engine, "connect")
def _no_disk_sync_for_test_databases(dbapi_connection, _record):
    """SQLite test databases skip the fsync after every commit.

    ``create_all`` commits each table and index on its own, and many tests
    build the whole schema in a fresh file: the syncs took up to 4 s per
    test. They only protect the file against a power cut or an OS crash.
    What SQL does (constraints, transactions, what another connection sees)
    is the same without them.
    """
    if isinstance(dbapi_connection, sqlite3.Connection):
        dbapi_connection.execute("PRAGMA synchronous=OFF")


# RFC 5737 TEST-NET-1: the tests' cameras live here, and nothing ever answers.
_TEST_NET = ipaddress.ip_network("192.0.2.0/24")


def _in_test_net(host) -> bool:
    try:
        return ipaddress.ip_address(host) in _TEST_NET
    except ValueError:  # a name, or None
        return False


@pytest.fixture(autouse=True, scope="session")
def _test_net_refuses_at_once():
    """Connecting to a TEST-NET camera fails now, not after the timeout.

    A route that probes the camera's ports waited out a timeout on each one
    (100 s for one snapshot request). The camera is unreachable either way.
    Every other address is left alone.
    """
    real = asyncio.BaseEventLoop.create_connection

    async def create_connection(self, protocol_factory, host=None, port=None, **kwargs):
        if _in_test_net(host):
            raise ConnectionRefusedError(f"{host}:{port} is a TEST-NET address")
        return await real(self, protocol_factory, host, port, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(asyncio.BaseEventLoop, "create_connection", create_connection)
        yield


@pytest.fixture(autouse=True, scope="module")
def _restore_core_modules():
    before = {k: v for k, v in sys.modules.items() if _is_core(k)}
    yield
    for k in [k for k in sys.modules if _is_core(k)]:
        if k not in before:
            del sys.modules[k]
    sys.modules.update(before)


@pytest.fixture(autouse=True, scope="module")
def _restore_environment():
    """What a test file writes to ``os.environ`` ends with that file.

    The same suites that purge ``core`` also rewrite the environment
    directly, to build ``Settings`` against a known one
    (``test_m1b_mediamtx_hardening._apply_env`` deletes and sets dozens of
    variables). Without this the values stay for every file that runs
    later in the same process. ``MEDIAMTX_BASE_URL=http://mediamtx:8889``
    left behind made ``Settings()`` fail its V-015 check in three other
    files, on whichever pytest-xdist worker ran that suite first.

    Per file, not per test, for the same reason as the fixture above: a
    file that sets its environment expects its own later tests to see it.
    Variables set while the files are imported (the ``os.environ.setdefault``
    lines at the top of many of them) are already in place when the first
    file's snapshot is taken, so they are kept.
    """
    before = dict(os.environ)
    yield
    for key in [k for k in os.environ if k not in before]:
        del os.environ[key]
    for key, value in before.items():
        if os.environ.get(key) != value:
            os.environ[key] = value


@pytest.fixture(autouse=True)
def _fresh_enrichment_gates():
    """Gate state (in-flight counts, breaker) is per process; a timeout
    one test provokes must not trip the breaker for the next."""
    try:
        from services.enrichment_gate import _reset_for_tests
        from services.enrichment_governor import _reset_for_tests as _reset_gov
        from services.enrichment_requests import _reset_for_tests as _reset_req
    except Exception:  # noqa: BLE001 — a test that never imports services
        yield
        return
    _reset_for_tests(); _reset_gov(); _reset_req()
    yield
    _reset_for_tests(); _reset_gov(); _reset_req()


@pytest.fixture(autouse=True)
def _fresh_camera_auth_guard():
    """Remembered login refusals are per process; one test's wrong password
    must not answer for the next test's camera."""
    try:
        from services import camera_auth_guard
    except Exception:  # noqa: BLE001 — a test that never imports services
        yield
        return
    camera_auth_guard.clear()
    yield
    camera_auth_guard.clear()


@pytest.fixture(autouse=True)
def _rtsp_login_hold_off(request):
    """Most suites provision made-up camera URLs: no real RTSP probes there.
    test_rtsp_login_hold switches it on for itself."""
    try:
        from services import rtsp_login_hold
    except Exception:  # noqa: BLE001 — a test that never imports services
        yield
        return
    rtsp_login_hold.reset()
    rtsp_login_hold._enabled = request.module.__name__.endswith("test_rtsp_login_hold")
    yield
    rtsp_login_hold.reset()
    rtsp_login_hold._enabled = True
