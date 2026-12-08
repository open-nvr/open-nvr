# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Role permissions that media routes enforce for signed-in users (#1155).

Watching a camera takes two layers: the role permission (``live.view`` for
live video, ``recordings.view`` for recorded footage and visits,
``alerts.view`` for alarms and their photos) AND the camera grant.
API tokens have always been held to the first layer (``services.api_tokens``:
a scope per route and per event type); signed-in users were held to the
camera grant only. The routes now require the permission, and this module
covers what a route dependency can't: the event types on the events socket.
"""

from __future__ import annotations

from core.permissions import user_has_permission

#: Permissions enforced for signed-in users on the media routes. Each entry is announced once to administrators on upgrade
#: (services.permission_enforcement_notice).
ENFORCED_PERMISSIONS: tuple[str, ...] = ("live.view", "recordings.view", "alerts.view")

#: The subset enforced on the events socket. ``live.view`` guards the live
#: detection feeds, which ARE live video in another form; ``alerts.view``
#: guards ``app_alert``, the alarms themselves. ``recordings.view``
#: is not here: the types API tokens file under it (``camera_event``,
#: ``media_ready``) carry recording-health alerts, the motion events that
#: switch tours, and notices that a clip exists, not footage. Fetching the
#: footage itself goes through the playback routes, which do check it.
SOCKET_ENFORCED_PERMISSIONS: tuple[str, ...] = ("live.view", "alerts.view")


def denied_event_types(user) -> frozenset[str] | None:
    """Event types a signed-in user may not receive on the events socket
    because their role lacks the permission the type needs (the same map
    API tokens use). ``None`` when nothing is denied.

    A deny-list on purpose: types that need no enforced permission keep
    reaching the user exactly as before."""
    from services.api_tokens import TOKEN_EVENT_SCOPES

    denied = {event_type for event_type, perm in TOKEN_EVENT_SCOPES.items()
              if perm in SOCKET_ENFORCED_PERMISSIONS
              and not user_has_permission(user, perm)}
    return frozenset(denied) or None
