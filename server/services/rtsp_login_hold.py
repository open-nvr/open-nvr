# Copyright (c) 2026 OpenNVR
# This file is part of OpenNVR.
#
# OpenNVR is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# OpenNVR is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.

"""Stop MediaMTX from pulling a camera whose RTSP login is refused.

MediaMTX retries a failed source every few seconds, forever. With a wrong
password in the camera's stream URL that is a wrong login every ~5 s (twice
with a substream), and a Hikvision device locks the account after a handful:
the camera's own web page and every other client are then locked out too,
and stay locked while OpenNVR keeps trying (Discord report, 2026-11-27).

MediaMTX does not report why a source fails (its path API has no error), so
OpenNVR asks the camera itself, with one DESCRIBE whose Digest/Basic login
is answered on the same connection as its challenge:

* **Gate** (``gate``): ``provision_path``/``replace_path`` call it before
  creating a pulled path. A refused login is never handed to MediaMTX.
* **Detection** (``check_offline_camera``): when a camera goes or stays
  offline, its stored login is probed once (at most every
  ``CHECK_INTERVAL_S``). Refused: the camera's paths (main and sub) are
  removed from MediaMTX, which stops its retries.
* **Retry** (``retry_due``): a held camera is provisioned again every
  ``HOLD_S`` through the gate, so a still-wrong password costs one wrong
  login per ``HOLD_S`` instead of ~12 a minute. Saving a different password
  is tried at once (a different credential is a different key).

Only a definite refusal holds a camera: a 401 to a login we actually sent.
Anything this probe cannot read (RTSPS, an unknown auth scheme, a timeout,
a non-RTSP answer) is "unknown" and changes nothing, so a camera this probe
misunderstands still streams exactly as before.

A refusal is remembered for the ADDRESS it came from, not only the login
(#1458). Some cameras answer 401 for a stream address they do not serve,
with the right password: a Reolink whose ONVIF answer gave a main stream
address with no stream name did. Held by login alone, the corrected address
was then refused on save without being tried, and the old address renewed
the hold every ``HOLD_S``. So:

* when a camera that was refused gets another address, that address is tried
  at once, whatever hold the login has (one login, and only when somebody
  saves a new address for that camera);
* another camera with the same login on the same device is NOT tried during
  the hold. The channels of a recorder are such cameras: each has its own
  address, and trying each one would send a wrong password once per channel
  and lock the account, which is what the hold is for;
* when the camera's other stream accepts the same login, the refusal is
  about the address (``WRONG_ADDRESS``) and the message says so.

With a password that really is wrong this costs one extra wrong login, once
per device and login (one other stream is asked, a single time); after that
it is one per ``HOLD_S``, as before, however many cameras share the login.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any
from urllib.parse import unquote, urlsplit

from core.logging_config import main_logger
from services import camera_auth_guard as guard

#: How long a refused RTSP login is held before one more try.
HOLD_S = 600.0
#: How often an offline camera's login is probed at most.
CHECK_INTERVAL_S = 60.0
#: An accepted login is not probed again within this window (provisioning
#: runs for every camera at startup and on every edit).
ACCEPTED_TTL_S = 600.0
PROBE_TIMEOUT_S = 2.0

REFUSED = "refused"
#: Refused at this address while the same login works on the camera's other
#: stream: the address is wrong, not the password.
WRONG_ADDRESS = "wrong_address"
ACCEPTED = "accepted"
UNKNOWN = "unknown"
#: The verdicts that withhold a path from MediaMTX.
_WITHHELD = (REFUSED, WRONG_ADDRESS)

#: camera_id -> why its paths are withheld (REFUSED or WRONG_ADDRESS).
_held: dict[int, str] = {}
#: camera_id -> monotonic time of its last offline check.
_last_check: dict[int, float] = {}
#: (credential key, address) -> monotonic time the login was last accepted
#: there.
_accepted: dict[tuple, float] = {}
#: credential key -> the addresses that refused this login. Kept until the
#: login is accepted somewhere, so that a retry after the hold asks one
#: address, not every address again.
_refused_uris: dict[tuple, set[str]] = {}
#: (credential key, address) -> monotonic time until which an address that
#: refuses a working login is left alone.
_address_until: dict[tuple, float] = {}
#: credential key -> addresses held without being asked, because the login
#: was refused at another camera's address. They are not known to be wrong,
#: so they are released, not held as addresses, when the login is accepted.
_waiting: dict[tuple, set[str]] = {}
#: camera_id -> (credential key, address) of its last refusal. A camera that
#: comes back with the same login and another address was edited by somebody,
#: and only that lets an address through during the login's hold.
_camera_uri: dict[int, tuple] = {}
_tasks: set[asyncio.Task] = set()
#: Off only in tests that provision made-up camera URLs (tests/conftest.py).
_enabled = True


def _parts(url: str | None) -> tuple[str, int, str, str, str] | None:
    """(host, port, uri-without-login, user, password) for a plain rtsp://
    URL that carries a login; None for anything this probe does not judge."""
    if not url:
        return None
    try:
        u = urlsplit(url)
        port = u.port or 554
    except ValueError:
        return None
    if u.scheme.lower() != "rtsp" or not u.hostname or u.username is None:
        return None
    host = u.hostname
    netloc = f"[{host}]" if ":" in host else host
    uri = f"rtsp://{netloc}:{port}{u.path or '/'}"
    if u.query:
        uri += f"?{u.query}"
    return host, port, uri, unquote(u.username), unquote(u.password or "")


def _key(host: str, user: str, pw: str) -> tuple:
    return guard._key(guard.RTSP, host, user, pw)


def refused_detail(left_s: float | None = None) -> str:
    text = (
        "The camera refused the RTSP username or password, so OpenNVR stopped "
        "connecting to it: every retry is another wrong login, and cameras "
        "such as Hikvision lock the account after a few."
    )
    minutes = max(1, round((left_s if left_s is not None else HOLD_S) / 60))
    return text + (
        f" It tries once more in about {minutes} min, or as soon as a different "
        "password or stream address is saved for the camera."
    )


def address_detail(left_s: float | None = None) -> str:
    minutes = max(1, round((left_s if left_s is not None else HOLD_S) / 60))
    return (
        "The camera accepts this username and password on its other stream "
        "but refuses them at this stream address, so the address (RTSP URL) "
        "is probably wrong. OpenNVR stopped connecting to it. It tries once "
        f"more in about {minutes} min, or as soon as a different stream "
        "address is saved for the camera."
    )


# --- the probe ---------------------------------------------------------------


async def _read_response(reader: asyncio.StreamReader, timeout: float):
    status = await asyncio.wait_for(reader.readline(), timeout)
    parts = status.decode("latin-1", "replace").split()
    if len(parts) < 2 or not parts[0].upper().startswith("RTSP/") or not parts[1].isdigit():
        return None, []
    challenges: list[str] = []
    length = 0
    while True:
        line = await asyncio.wait_for(reader.readline(), timeout)
        if not line or line in (b"\r\n", b"\n"):
            break
        name, _, value = line.decode("latin-1", "replace").partition(":")
        name = name.strip().lower()
        if name == "www-authenticate":
            challenges.append(value.strip())
        elif name == "content-length" and value.strip().isdigit():
            length = int(value.strip())
    if length:
        await asyncio.wait_for(reader.readexactly(length), timeout)
    return int(parts[1]), challenges


async def probe_login(url: str | None, timeout: float = PROBE_TIMEOUT_S) -> str:
    """REFUSED, ACCEPTED or UNKNOWN for the login in an rtsp:// URL.

    One DESCRIBE; if challenged, the answer is sent on the same connection
    (some cameras bind the Digest nonce to it). REFUSED only for a 401 to a
    login that was sent.
    """
    from services.camera_source_resolver import _build_rtsp_auth

    parts = _parts(url)
    if parts is None:
        return UNKNOWN
    host, port, uri, user, pw = parts
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout
        )
    except (TimeoutError, OSError):
        return UNKNOWN

    def _send(cseq: int, auth: str | None) -> None:
        lines = [f"DESCRIBE {uri} RTSP/1.0", f"CSeq: {cseq}",
                 "Accept: application/sdp", "User-Agent: OpenNVR"]
        if auth:
            lines.append(f"Authorization: {auth}")
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))

    try:
        _send(1, None)
        await asyncio.wait_for(writer.drain(), timeout)
        code, challenges = await _read_response(reader, timeout)
        if code == 200:
            return ACCEPTED
        if code != 401:
            return UNKNOWN
        # Prefer Digest when the camera offers both.
        challenges.sort(key=lambda c: not c.lower().startswith("digest"))
        auth = next(
            (a for a in (_build_rtsp_auth("DESCRIBE", uri, user, pw, c) for c in challenges) if a),
            None,
        )
        if auth is None:
            return UNKNOWN
        _send(2, auth)
        await asyncio.wait_for(writer.drain(), timeout)
        code, _ = await _read_response(reader, timeout)
        if code == 401:
            return REFUSED
        return ACCEPTED if code == 200 else UNKNOWN
    except (TimeoutError, OSError, ValueError, asyncio.IncompleteReadError):
        return UNKNOWN
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(writer.wait_closed(), timeout)


def _held_for(url: str | None) -> tuple[str, float] | None:
    """(verdict, seconds left) while this address is not to be asked; None
    when it may be asked now. Never touches the network."""
    parts = _parts(url)
    if parts is None:
        return None
    host, _port, uri, user, pw = parts
    key = _key(host, user, pw)
    until = _address_until.get((key, uri))
    if until is not None:
        left = until - time.monotonic()
        if left > 0:
            return WRONG_ADDRESS, left
        _address_until.pop((key, uri), None)
    left = guard.refused_for(guard.RTSP, host, user, pw)
    if left is not None and (
        uri in _refused_uris.get(key, ()) or uri in _waiting.get(key, ())
    ):
        return REFUSED, left
    return None


def _login_works_elsewhere(key: tuple, uri: str) -> bool:
    now = time.monotonic()
    return any(
        k == key and u != uri and now - seen < ACCEPTED_TTL_S
        for (k, u), seen in _accepted.items()
    )


async def _vouches(other: str | None, key: tuple, uri: str) -> bool:
    """True when the camera's other stream accepts the same login, which
    makes a refusal at ``uri`` a matter of the address.

    Asks at most once per login: once any address has refused this login,
    no other stream is asked to vouch for it, so a password that is simply
    wrong costs one extra wrong login in total, whichever camera retries.
    """
    if _login_works_elsewhere(key, uri):
        return True
    parts = _parts(other)
    if parts is None:
        return False
    host, _port, other_uri, user, pw = parts
    if _key(host, user, pw) != key or other_uri == uri:
        return False
    if _refused_uris.get(key):
        return False
    verdict = await probe_login(other)
    if verdict == ACCEPTED:
        _accepted[(key, other_uri)] = time.monotonic()
        return True
    if verdict == REFUSED:
        _refused_uris.setdefault(key, set()).add(other_uri)
    return False


async def _verdict(
    url: str | None, other: str | None = None, camera_id: int | None = None
) -> tuple[str, float | None]:
    """(verdict, seconds left on a hold), using and updating the memory.

    ``other`` is the camera's other stream address (its substream), asked
    only to tell a wrong address from a wrong password. ``camera_id`` tells
    a camera whose address somebody changed from another camera that shares
    the login.
    """
    parts = _parts(url)
    if parts is None:
        return UNKNOWN, None
    held = _held_for(url)
    if held is not None:
        return held
    host, _port, uri, user, pw = parts
    key = _key(host, user, pw)
    seen = _accepted.get((key, uri))
    if seen is not None and time.monotonic() - seen < ACCEPTED_TTL_S:
        return ACCEPTED, None
    left = guard.refused_for(guard.RTSP, host, user, pw)
    if left is not None:
        # The login is on hold and this address was not asked yet. Ask it
        # only for a camera that was refused at another address: somebody
        # corrected it (#1458). Any other camera waits, unasked.
        last = _camera_uri.get(camera_id) if camera_id is not None else None
        if last is None or last[0] != key or last[1] == uri:
            _waiting.setdefault(key, set()).add(uri)
            if camera_id is not None:
                _camera_uri[camera_id] = (key, uri)
            return REFUSED, left
    verdict = await probe_login(url)
    if verdict == ACCEPTED:
        now = time.monotonic()
        _accepted[(key, uri)] = now
        _waiting.pop(key, None)
        if camera_id is not None:
            _camera_uri.pop(camera_id, None)
        # The login works, so whatever refused it before was an address.
        left = guard.refused_for(guard.RTSP, host, user, pw)
        refused = _refused_uris.pop(key, set())
        for old in refused:
            if left is not None:
                _address_until[(key, old)] = now + left
        # A camera held at one of those addresses is held for its address
        # from now on, and the camera list says so without waiting for the
        # next retry.
        for cid, (k, u) in list(_camera_uri.items()):
            if k == key and u in refused:
                _camera_uri.pop(cid, None)
                if left is not None and _held.get(cid) == REFUSED:
                    _held[cid] = WRONG_ADDRESS
        guard.note_accepted(guard.RTSP, host, user, pw)
        return ACCEPTED, None
    if verdict != REFUSED:
        return verdict, None
    _accepted.pop((key, uri), None)
    if await _vouches(other, key, uri):
        _address_until[(key, uri)] = time.monotonic() + HOLD_S
        return WRONG_ADDRESS, HOLD_S
    _refused_uris.setdefault(key, set()).add(uri)
    if camera_id is not None:
        _camera_uri[camera_id] = (key, uri)
    guard.note_refused(guard.RTSP, host, user, pw, hold_s=HOLD_S)
    return REFUSED, HOLD_S


# --- gate / detection / retry ----------------------------------------------


async def gate(camera_id: int, path_name: str, config: dict[str, Any]) -> dict[str, Any] | None:
    """None to go ahead; a provisioning error result to withhold the path."""
    if not _enabled:
        return None
    url = config.get("source_url") if isinstance(config, dict) else None
    other = config.get("substream_url") if isinstance(config, dict) else None
    verdict, left = await _verdict(url, other, camera_id)
    if verdict not in _WITHHELD:
        _held.pop(camera_id, None)
        return None
    _held[camera_id] = verdict
    if verdict == WRONG_ADDRESS:
        main_logger.warning(
            "Camera %s: the camera refuses its RTSP login at this stream "
            "address and accepts it on the other stream; path %s not "
            "provisioned (held %.0f s)",
            camera_id, path_name, left or HOLD_S,
        )
        return {
            "status": "error",
            "path": path_name,
            "action": "rtsp_address_refused",
            "details": {"error": address_detail(left)},
        }
    main_logger.warning(
        "Camera %s: RTSP login refused by the camera; path %s not provisioned "
        "(held %.0f s so the camera does not lock the account)",
        camera_id, path_name, left or HOLD_S,
    )
    return {
        "status": "error",
        "path": path_name,
        "action": "rtsp_login_refused",
        "details": {"error": refused_detail(left)},
    }


def is_held(camera_id: int) -> bool:
    return camera_id in _held


def held_reason(camera_id: int) -> str | None:
    """Why this camera's stream is withheld, for the camera list: ``"login"``
    (the camera refuses the username or password), ``"address"`` (it accepts
    them on its other stream and refuses this address) or None."""
    verdict = _held.get(camera_id)
    if verdict is None:
        return None
    return "address" if verdict == WRONG_ADDRESS else "login"


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def schedule_offline_check(camera_id: int) -> None:
    """Fire-and-forget ``check_offline_camera`` (from the status service)."""
    if not _enabled or camera_id in _held:
        return
    now = time.monotonic()
    last = _last_check.get(camera_id)
    if last is not None and now - last < CHECK_INTERVAL_S:
        return
    _last_check[camera_id] = now
    _spawn(check_offline_camera(camera_id))


async def check_offline_camera(camera_id: int) -> str:
    """Probe an offline camera's stored login; withhold its paths if refused."""
    from core.database import SessionLocal
    from models import Camera
    from core.camera_source import is_publisher

    with SessionLocal() as db:
        camera = db.query(Camera).filter(Camera.id == camera_id).first()
        if camera is None or not camera.is_active or is_publisher(camera):
            return UNKNOWN
        url, ip = camera.rtsp_url, camera.ip_address
        other = getattr(camera, "substream_url", None)
    verdict, _left = await _verdict(url, other, camera_id)
    if verdict not in _WITHHELD or camera_id in _held:
        return verdict
    _held[camera_id] = verdict
    if verdict == WRONG_ADDRESS:
        main_logger.warning(
            "Camera %s: the camera refuses its RTSP login at the stored stream "
            "address and accepts it on the other stream; removing its "
            "MediaMTX paths so the retries stop (retry in %.0f s)",
            camera_id, HOLD_S,
        )
    else:
        main_logger.warning(
            "Camera %s: RTSP login refused by the camera; removing its MediaMTX "
            "paths so retries stop locking the account (retry in %.0f s)",
            camera_id, HOLD_S,
        )
    from services.mediamtx_admin_service import MediaMtxAdminService

    with contextlib.suppress(Exception):
        await MediaMtxAdminService.unprovision_path(camera_id, ip)
    return verdict


def retry_due() -> None:
    """Provision again every held camera whose hold ran out (one login each);
    the gate holds it again if the camera still refuses."""
    if not _enabled or not _held:
        return
    from core.database import SessionLocal
    from models import Camera

    due: list[int] = []
    with SessionLocal() as db:
        for camera_id in list(_held):
            camera = db.query(Camera).filter(Camera.id == camera_id).first()
            parts = _parts(camera.rtsp_url) if camera is not None else None
            if parts is None or not camera.is_active:
                _held.pop(camera_id, None)
                continue
            if _held_for(camera.rtsp_url) is None:
                due.append(camera_id)
    for camera_id in due:
        _held.pop(camera_id, None)
        _spawn(_reprovision(camera_id))


async def _reprovision(camera_id: int) -> None:
    from services.mediamtx_startup_service import MediaMtxStartupService

    try:
        await MediaMtxStartupService.provision_camera_by_id(camera_id)
    except Exception:  # noqa: BLE001 - the next reconcile pass tries again
        main_logger.exception("Camera %s: re-provision after RTSP login hold failed", camera_id)


def reset() -> None:
    """Forget every hold and check (tests)."""
    _held.clear()
    _last_check.clear()
    _accepted.clear()
    _refused_uris.clear()
    _address_until.clear()
    _waiting.clear()
    _camera_uri.clear()
