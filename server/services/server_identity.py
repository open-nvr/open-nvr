# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""This server's ID, for licences that are sold for one server.

The ID is derived from core's own SECRET_KEY, so it stays the same across
restarts, updates and a plugin's reinstall, and differs between servers. It
reveals nothing of the key (an HMAC, cut short). An administrator reads it
beside the licence box and sends it to whoever sells the licence; core sends
it to a licensed app with every licence check
(``POST /entitlement/verify``, field ``server_id``), and the app refuses a
licence made for another server.

It changes only when SECRET_KEY does, which also signs everyone out: a
licence tied to this server then needs re-issuing for the new ID.
"""

from __future__ import annotations

import base64
import hashlib
import hmac


def server_id() -> str:
    """Sixteen letters and digits in four groups, e.g. ``K7QM-2XRA-PL4D-WZ6T``."""
    from core.config import settings

    digest = hmac.new(settings.secret_key.encode("utf-8"), b"opennvr-server-id", hashlib.sha256).digest()
    raw = base64.b32encode(digest[:10]).decode("ascii")
    return "-".join(raw[i:i + 4] for i in range(0, 16, 4))
