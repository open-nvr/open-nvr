# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Child processes that end when the server process ends.

A child started with ``subprocess.Popen`` outlives its parent: when the
server is killed or crashes, the child is handed to PID 1 and keeps
running with nothing tracking it. On Linux the kernel can be asked to
signal a child when its parent dies; ``parent_death_preexec`` returns the
``preexec_fn`` that asks for it.

This module imports nothing from the rest of the server, so a test can
load it in a bare interpreter.
"""
from __future__ import annotations

import ctypes
import signal
import sys
from collections.abc import Callable

_PR_SET_PDEATHSIG = 1

# Loaded here, in the parent: the function that runs between fork and exec
# must do as little as it can, and must not import or open anything.
_libc = None
if sys.platform == "linux":
    try:
        _libc = ctypes.CDLL(None, use_errno=True)
        _libc.prctl  # noqa: B018 - fail here, not in the child
    except (OSError, AttributeError):
        _libc = None


def _die_with_parent() -> None:
    _libc.prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)


def parent_death_preexec() -> Callable[[], None] | None:
    """The ``preexec_fn`` that ends a child when its parent dies.

    ``None`` where the kernel has no such request (anything but Linux),
    which ``Popen`` takes as "no preexec_fn".

    The kernel ties the request to the THREAD that started the child, not
    to the process: start the child from a thread that lives as long as
    the server (the event loop's), not from a short-lived worker thread,
    or the child is signalled when that worker ends.
    """
    return _die_with_parent if _libc is not None else None
