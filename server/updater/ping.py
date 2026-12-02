# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The install count: one small, anonymous request a day.

On when ``INSTALL_COUNT=on`` in ``.env``. A new installation gets that
without a question; one installed before that default, which nobody asked,
stays uncounted; and an air-gapped one (``AIR_GAPPED=on``) is never
counted, whatever ``INSTALL_COUNT`` says. When on, the daily
update check also tells the project that this installation is alive. What is
sent is exactly this, and docs/WHAT_OPENNVR_SENDS.md says the same::

    {"id": "<random UUID made here>", "version": "0.1.12", "platform": "linux/arm64"}

No email, host name, address or camera data. The ID is random, not derived
from the hardware, and turning the count off deletes it. A failure of any
kind is silent: the update check never waits on this and never fails for it.
"""

from __future__ import annotations

import contextlib
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from updater import envfile

DEFAULT_URL = "https://updates.opennvr.org"
ID_FILE = "install-id"
STAMP_FILE = "install-count.env"

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,31}$")
_PLATFORM = re.compile(r"^[a-z0-9][a-z0-9/_.-]{0,39}$")


_ON = ("on", "true", "yes", "1")


def enabled(env: dict[str, str]) -> bool:
    """On when ``.env`` says so, and never on an air-gapped site: there,
    ``AIR_GAPPED=on`` wins over any ``INSTALL_COUNT``."""
    if env.get("AIR_GAPPED", "").strip().lower() in _ON:
        return False
    return env.get("INSTALL_COUNT", "").strip().lower() in _ON


def install_id(work: Path) -> str:
    """This installation's random ID, made on first use and kept in *work*."""
    path = work / ID_FILE
    try:
        current = path.read_text(encoding="utf-8").strip()
    except OSError:
        current = ""
    if _UUID.match(current):
        return current
    new = str(uuid.uuid4())
    path.write_text(new + "\n", encoding="utf-8", newline="\n")
    return new


def forget(work: Path) -> None:
    """The count is off: nothing of it stays on disk."""
    for name in (ID_FILE, STAMP_FILE):
        with contextlib.suppress(OSError):
            (work / name).unlink(missing_ok=True)


def _post(url: str, body: dict[str, str]) -> bool:
    import httpx

    r = httpx.post(url, json=body, timeout=5.0, follow_redirects=False)
    return 200 <= r.status_code < 300


def send(work: Path, env: dict[str, str], version: str, platform: str, *,
         now: datetime | None = None, post: Callable[[str, dict[str, str]], bool] = _post) -> str:
    """Count this installation for today. Returns what happened: ``off``,
    ``already`` (counted today), ``sent``, ``skipped`` (nothing well-formed to
    send) or ``failed``. Never raises."""
    try:
        if not enabled(env):
            forget(work)
            return "off"
        day = (now or datetime.now(UTC)).strftime("%Y-%m-%d")
        stamp = envfile.read_env(work / STAMP_FILE)
        if stamp.get("DAY") == day and stamp.get("VERSION") == version:
            return "already"
        platform = platform.strip().lower()
        if not _VERSION.match(version) or not _PLATFORM.match(platform):
            return "skipped"
        work.mkdir(parents=True, exist_ok=True)
        base = (env.get("OPENNVR_NOTIFY_URL") or DEFAULT_URL).rstrip("/")
        body = {"id": install_id(work), "version": version, "platform": platform}
        if not post(f"{base}/v1/ping", body):
            return "failed"
        envfile.write_kv(work / STAMP_FILE, {"DAY": day, "VERSION": version})
        return "sent"
    except Exception:  # see the module docstring: this never reaches the update check
        return "failed"
