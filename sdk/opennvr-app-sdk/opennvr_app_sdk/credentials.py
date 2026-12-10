# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0

"""The credential an app presents to OpenNVR core — and where it lives.

An app has, in order of preference:

1. **its own app key** (``oak_<app-id>_…``), minted by core the first
   time the app registers and handed back once. It authenticates the
   app *as itself*: its own config and live state, the cameras the
   operator assigned to it, nothing else. Persisted to a small file
   (``OPENNVR_APP_KEY_FILE``, default ``.opennvr/app.key`` under the
   working directory — mount a volume there to survive restarts) or
   supplied outright by the operator in ``OPENNVR_APP_KEY``;
2. its **bootstrap token**, a file core writes for each catalog app and
   its compose service mounts read-only
   (``OPENNVR_APP_BOOTSTRAP_TOKEN_FILE``, default
   ``/run/opennvr-plugin/token``): an app that holds no key of its own
   registers with it and asks core for one (``wants_key``). It is good
   for that one app's registration and nothing else;
3. the deployment's **site key** (``OPENNVR_INTERNAL_API_KEY`` or the
   config's ``opennvr_token``) — the older bootstrap credential, used
   when there is no token file or core does not know the token yet.
   After registration every call switches to the app key.

Every SDK client that talks to core (registration, the config poll,
camera discovery, the events store) takes its headers from
:func:`auth_headers` so a rotation lands everywhere at once.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger("opennvr.app.credentials")

APP_KEY_PREFIX = "oak_"
DEFAULT_KEY_FILE = ".opennvr/app.key"
DEFAULT_BOOTSTRAP_TOKEN_FILE = "/run/opennvr-plugin/token"
#: The header core reads a bootstrap token from (routers/apps.py).
BOOTSTRAP_TOKEN_HEADER = "X-OpenNVR-Plugin-Token"


def key_file() -> Path:
    return Path(os.environ.get("OPENNVR_APP_KEY_FILE") or DEFAULT_KEY_FILE)


def bootstrap_token() -> str | None:
    """This app's one-time registration token, if its container mounts one."""
    path = Path(os.environ.get("OPENNVR_APP_BOOTSTRAP_TOKEN_FILE") or DEFAULT_BOOTSTRAP_TOKEN_FILE)
    try:
        value = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value or None


#: Keys core issued during THIS run, by the file they belong to, so
#: every :class:`AppCredentials` in the process can see them. The file
#: is the usual channel between them, but it is not always writable (a
#: read-only rootfs, no volume for ``.opennvr``), and an app whose
#: clients fall back to the site key stops being scoped to its own
#: cameras — too much to lose to a failed write. Keyed by path rather
#: than held as one global so a test (or a process running two apps)
#: that redirects ``OPENNVR_APP_KEY_FILE`` is isolated by construction.
_ISSUED_KEYS: dict[str, str] = {}


def issued_app_key() -> str | None:
    """The key core issued for this key file during this run, if any."""
    return _ISSUED_KEYS.get(str(key_file()))


def stored_app_key() -> str | None:
    """The persisted app key, if any (env ``OPENNVR_APP_KEY`` wins)."""
    env = (os.environ.get("OPENNVR_APP_KEY") or "").strip()
    if env:
        return env
    try:
        text = key_file().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def store_app_key(key: str) -> bool:
    """Persist a freshly issued key (0600). ``False`` when the location
    is not writable — the app keeps working from memory for this run
    and asks for a new key next boot."""
    path = key_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key.strip() + "\n", encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError as exc:
        logger.warning(
            "could not persist the app key to %s (%s) — set "
            "OPENNVR_APP_KEY_FILE to a writable path or mount a volume; "
            "the app will request a fresh key on every start", path, exc)
        return False
    return True


# ── The apps bus ───────────────────────────────────────────────────────
#
# Since api_version 1.3 core tells a registering app where to join the
# event bus with ITS OWN key (``registry.bus = {url, auth: "app_key"}``):
# user = the app id, password = the app key, on the ``nats-apps`` leaf
# server whose permissions are derived from the manifest. Remembered next
# to the key so a restart joins the right bus before re-registering.


def bus_file() -> Path:
    return key_file().with_name(key_file().name + ".bus")


def stored_bus_url() -> str | None:
    env = (os.environ.get("OPENNVR_APP_BUS_URL") or "").strip()
    if env:
        return env
    try:
        text = bus_file().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def store_bus_url(url: str) -> None:
    path = bus_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(url.strip() + "\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("could not persist the apps-bus URL to %s (%s)", path, exc)


def forget_bus_url() -> None:
    try:
        bus_file().unlink()
    except OSError:
        pass


# ── KAI-C ──────────────────────────────────────────────────────────────
#
# A core whose KAI-C checks app keys says so at registration
# (``registry.kaic = {auth: "app_key"}``); from then on the app runs
# inference with its own key rather than the site key. Remembered next to
# the key (and in memory, should the file not be writable) so a restart
# keeps using it. An older core says nothing and the site key is sent.

_KAIC_TAKES_APP_KEY: dict[str, bool] = {}


def kaic_file() -> Path:
    return key_file().with_name(key_file().name + ".kaic")


def kaic_takes_app_key() -> bool:
    if _KAIC_TAKES_APP_KEY.get(str(key_file())):
        return True
    return kaic_file().exists()


def store_kaic_takes_app_key(yes: bool) -> None:
    path = kaic_file()
    if yes:
        _KAIC_TAKES_APP_KEY[str(key_file())] = True
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("app_key\n", encoding="utf-8")
        except OSError:
            pass
        return
    _KAIC_TAKES_APP_KEY.pop(str(key_file()), None)
    try:
        path.unlink()
    except OSError:
        pass


def kaic_key(creds: "AppCredentials", explicit: str | None = None) -> str | None:
    """What to send KAI-C: an explicit KAI-C key when configured, else the
    app's own key when core's KAI-C takes it, else the site key."""
    if explicit:
        return explicit
    own = creds.app_key
    if own and kaic_takes_app_key():
        return own
    return (os.environ.get("OPENNVR_INTERNAL_API_KEY") or "").strip() or None


def app_id_from_key(key: str | None) -> str | None:
    """``oak_<app-id>_<hex>`` → ``<app-id>``; the bus user name."""
    if not key or not is_app_key(key):
        return None
    body = key[len(APP_KEY_PREFIX):]
    app_id, sep, tail = body.rpartition("_")
    return app_id if sep and app_id else None


def bus_connection(credentials: "AppCredentials | None", fallback_url: str | None,
                   fallback_token: str | None) -> dict[str, Any]:
    """nats.connect() kwargs for this app. With an app key AND a bus URL
    from core: the apps bus as user=<app id> / password=<key>. Otherwise
    the configured ``nats_url`` (+ ``nats_token``), as before — an older
    core, or a bare dev run."""
    creds = credentials or AppCredentials()
    bus = creds.bus_url
    user = app_id_from_key(creds.app_key)
    if bus and user and creds.app_key:
        return {"servers": [bus], "user": user, "password": creds.app_key}
    out: dict[str, Any] = {"servers": [fallback_url] if fallback_url else []}
    if fallback_token:
        out["token"] = fallback_token
    return out


def forget_app_key() -> None:
    """Drop the persisted key (after a 401 — it was rotated or revoked)."""
    try:
        key_file().unlink()
    except OSError:
        pass


def site_key(explicit: str | None = None) -> str | None:
    """The deployment's ``INTERNAL_API_KEY`` as this app knows it."""
    if explicit:
        return str(explicit)
    key = (os.environ.get("OPENNVR_INTERNAL_API_KEY") or "").strip()
    return key or None


def is_app_key(value: str | None) -> bool:
    return bool(value) and str(value).startswith(APP_KEY_PREFIX)


class AppCredentials:
    """Resolve, remember and rotate the app's credential.

    ``explicit`` is the config's ``opennvr_token`` (either kind).
    """

    def __init__(self, explicit: str | None = None) -> None:
        self._explicit = str(explicit) if explicit else None
        #: Set only when the operator supplied an app key outright, or
        #: when core issued one to THIS instance (``adopt``). Otherwise
        #: left empty and resolved per call from the key file — see
        #: :attr:`app_key`.
        self._app_key: str | None = (
            self._explicit if is_app_key(self._explicit) else None)

    @property
    def app_key(self) -> str | None:
        """The app's own key, re-read from the key file when this
        instance was not handed one.

        An app holds MORE THAN ONE of these objects — the contract has
        its own, and so does every client the app builds — but only the
        contract's is given the key core issues at registration. Resolving
        the file once in ``__init__`` therefore left any client built
        BEFORE that registration (an app that keeps an ``OpenNVR()`` in
        its constructor) presenting the site key for the life of the
        process. To core a site-key caller is a platform component, not
        an app: unscoped, every camera in the building, the operator's
        camera selection silently bypassed. The file is the shared truth
        between the two objects, so read it per call and construction
        order stops mattering.
        """
        return self._app_key or issued_app_key() or stored_app_key()

    @property
    def has_app_key(self) -> bool:
        return bool(self.app_key)

    @property
    def bus_url(self) -> str | None:
        """Where to join the event bus with the app key (core told us)."""
        return stored_bus_url()

    @property
    def app_id(self) -> str | None:
        return app_id_from_key(self.app_key)

    def adopt_bus(self, url: str) -> None:
        if url and url != stored_bus_url():
            store_bus_url(url)
            logger.info("apps bus at %s — joining NATS as this app, not with the site key", url)

    def token(self) -> str | None:
        """What to send: the app key when we have one, else the site key."""
        return self.app_key or site_key(
            None if is_app_key(self._explicit) else self._explicit)

    def headers(self) -> dict[str, str]:
        """Both header shapes core accepts, so one value works whether
        it is an app key, the site key or a user JWT."""
        tok = self.token()
        if not tok:
            return {}
        return {"Authorization": f"Bearer {tok}", "X-Internal-Api-Key": tok}

    def adopt(self, key: str) -> None:
        """A key just issued by core: use it from now on and persist it."""
        self._app_key = key.strip()
        # Before the file, so the app's other credentials still
        # authenticate as the app when the file cannot be written.
        _ISSUED_KEYS[str(key_file())] = self._app_key
        store_app_key(self._app_key)
        logger.info("app key issued by OpenNVR — using it for every core call")

    def invalidate(self) -> None:
        """Core refused our app key (rotated/revoked): fall back to the
        site key so the next registration can ask for a new one."""
        if self.app_key:
            logger.warning("OpenNVR rejected the app key — discarding it; "
                           "will request a new one at next registration")
        self._app_key = None
        _ISSUED_KEYS.pop(str(key_file()), None)
        forget_app_key()
        forget_bus_url()


def auth_headers(explicit: str | None = None) -> dict[str, str]:
    """One-shot helper for clients that don't hold an AppCredentials."""
    return AppCredentials(explicit).headers()
