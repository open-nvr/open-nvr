# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Who still calls core with the site key (``INTERNAL_API_KEY``)?

Apps are moving to their own credentials: a bootstrap token to register,
their app key for everything after. Before the site key can stop being
handed to app containers, an operator needs to see which callers still
present it. Each caller address that does is recorded once a day in the
audit log (``site_key.used``), with the container name Docker's DNS gives
for it and the path it called. Loopback callers (KAI-C, in core's own
container) are left out.

Recording never slows or fails the request: the name lookup and the
audit write run on a short-lived thread with their own session.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

#: One audit row per caller address per this many seconds.
WINDOW_SECONDS = 24 * 3600
_MAX_TRACKED = 4096

_lock = threading.Lock()
_last_noted: dict[str, float] = {}


def _peer(request: Any) -> str | None:
    client = getattr(request, "client", None)
    host = getattr(client, "host", None)
    return str(host) if host else None


def _is_loopback(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return ip in ("localhost", "testclient")


def _reverse_name(ip: str) -> str | None:
    try:
        return socket.gethostbyaddr(ip)[0]
    except (OSError, UnicodeError):
        return None


def _record(ip: str, path: str) -> None:
    from services import audit_service

    host = _reverse_name(ip)
    db = audit_service._audit_session()
    try:
        audit_service.write_audit_log(
            db,
            action="site_key.used",
            entity_type="site_key",
            details={"ip": ip, "host": host, "path": path},
            ip=ip,
        )
    except Exception:  # noqa: BLE001 - a record, never the request's failure
        logger.exception("site key use from %s not recorded", ip)
    finally:
        db.close()


def _spawn(ip: str, path: str) -> None:
    threading.Thread(target=_record, args=(ip, path), name="site-key-usage", daemon=True).start()


def note(request: Any) -> None:
    """The site key was accepted on ``request``: record its caller, at
    most once per address per :data:`WINDOW_SECONDS`."""
    if request is None:
        return
    ip = _peer(request)
    if not ip or _is_loopback(ip):
        return
    now = time.monotonic()
    with _lock:
        last = _last_noted.get(ip)
        if last is not None and now - last < WINDOW_SECONDS:
            return
        if len(_last_noted) >= _MAX_TRACKED:
            _last_noted.clear()
        _last_noted[ip] = now
    path = str(getattr(getattr(request, "url", None), "path", "") or "")
    try:
        _spawn(ip, path)
    except Exception:  # noqa: BLE001
        logger.exception("site key use from %s not recorded", ip)


def reset() -> None:
    """Forget what was recorded (tests)."""
    with _lock:
        _last_noted.clear()
