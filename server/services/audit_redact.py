# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Credentials out of audit-log reads (RBAC plan P3, audit area).

The audit log was superuser-only, and some writers recorded settings with
their credentials in them (cloud storage keys, a streaming token). Now
``audit.view`` reads it, so every read for someone other than a superuser
masks any value whose key names a credential, in rows old and new.
"""
from __future__ import annotations

import json
import re
from typing import Any

MASK = "********"

#: Keys whose values are credentials, wherever they sit in ``details``.
_SECRET_KEY = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key"
    r"|_pem$|^pem$|credential)",
    re.IGNORECASE,
)


def redact(value: Any) -> Any:
    """``value`` with every credential-named entry masked, at any depth."""
    if isinstance(value, dict):
        return {
            k: (MASK if isinstance(k, str) and _SECRET_KEY.search(k)
                and v not in (None, "", False) and not isinstance(v, (dict, list))
                else redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def redact_text(details: str | None) -> str | None:
    """The same for a stored JSON string; text that is not JSON is kept."""
    if not details:
        return details
    try:
        parsed = json.loads(details)
    except (TypeError, ValueError):
        return details
    return json.dumps(redact(parsed))
