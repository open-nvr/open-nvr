# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0
"""Licences and trials for paid apps, checked offline.

Install with the extra: ``pip install "opennvr-app-sdk[licensing]"``.

Any publisher can use this with its own keys (``opennvr-licence keygen``);
OpenNVR's own apps use it with :data:`OPENNVR_KEYS`. See
``docs_src/guides/selling.md`` and ``cookbook/10_selling_an_app.py``.
"""

from __future__ import annotations

try:
    import cryptography  # noqa: F401
except ImportError as exc:  # pragma: no cover - depends on the install
    raise ImportError(
        'opennvr_app_sdk.licensing needs the licensing extra: pip install "opennvr-app-sdk[licensing]"'
    ) from exc

from ._core import (
    CLOCK_SLACK,
    PREFIX,
    TRIAL_KEY,
    Licence,
    TrialStore,
    caps_problem,
    check,
    clock_ok,
    normalise_server_id,
    parse_licence,
    public_key_from_b64,
    sign_licence,
    verdict,
)
from .app import FileTrialStore, Gate, make_verifier
from .keys import OPENNVR_KEYS, OPENNVR_KEYS_B64, OPENNVR_REVOKED, OPENNVR_TRIAL_KEYS, OPENNVR_TRIAL_KEYS_B64

__all__ = [
    "CLOCK_SLACK",
    "OPENNVR_KEYS",
    "OPENNVR_KEYS_B64",
    "OPENNVR_REVOKED",
    "OPENNVR_TRIAL_KEYS",
    "OPENNVR_TRIAL_KEYS_B64",
    "PREFIX",
    "TRIAL_KEY",
    "FileTrialStore",
    "Gate",
    "Licence",
    "TrialStore",
    "caps_problem",
    "check",
    "clock_ok",
    "make_verifier",
    "normalise_server_id",
    "parse_licence",
    "public_key_from_b64",
    "sign_licence",
    "verdict",
]
