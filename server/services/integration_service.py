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

import asyncio
import hashlib
import hmac
import json
import logging
import smtplib
import time
import uuid
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import httpx

from models import Integration

logger = logging.getLogger(__name__)


def _bridge_offer(integration_id: int, suffix: str, body: dict) -> bool:
    """Hand a message to the live MQTT bridge for this integration, if
    any. Best-effort: import or queue failures mean "no bridge"."""
    try:
        import json as _json

        from services.ha_mqtt_discovery import manager
        return manager.offer(integration_id, suffix, _json.dumps(body, default=str))
    except Exception:  # noqa: BLE001 — aiomqtt missing, or no bridge
        return False


#: Signed webhook deliveries (docs/WEBHOOKS.md). The signature covers the
#: timestamp and the exact body bytes sent, so a receiver that checks it
#: knows the delivery came from this OpenNVR, unchanged, and recently.
SIGNATURE_HEADER = "X-OpenNVR-Signature"
TIMESTAMP_HEADER = "X-OpenNVR-Timestamp"
DELIVERY_HEADER = "X-OpenNVR-Delivery"
#: How old a signed delivery a receiver should still accept (replay window).
SIGNATURE_TOLERANCE_S = 300


def sign_webhook(secret: str, body: bytes, timestamp: int) -> str:
    """``v1=`` and the hex HMAC-SHA256 of ``"<timestamp>.<body>"`` under
    ``secret``. ``v1`` names the scheme, so it can change without breaking
    receivers that check the prefix."""
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return "v1=" + mac.hexdigest()


def verify_webhook(secret: str, body: bytes, timestamp: str | None, signature: str | None,
                   *, now: float | None = None,
                   tolerance_s: int = SIGNATURE_TOLERANCE_S) -> bool:
    """What a receiver does (docs/WEBHOOKS.md): the timestamp is recent and
    the signature matches, compared in constant time. False on anything
    missing or malformed."""
    if not secret or not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs((time.time() if now is None else now) - ts) > tolerance_s:
        return False
    return hmac.compare_digest(sign_webhook(secret, body, ts), signature)


_METADATA_REFUSAL = "Refusing to send to the cloud metadata endpoint"


def _is_metadata_address(addr) -> bool:
    """``addr`` is a cloud metadata address, written plainly or as an
    IPv4-mapped IPv6 address (``::ffff:169.254.169.254``)."""
    from core.config import _METADATA_ADDRESSES

    mapped = getattr(addr, "ipv4_mapped", None)
    return addr in _METADATA_ADDRESSES or (
        mapped is not None and mapped in _METADATA_ADDRESSES)


def _literal_address(host: str):
    """The address ``host`` IS, or None when it is a name.

    Includes the spellings the resolver takes as an IPv4 address without
    asking DNS — ``2852039166``, ``0xa9fea9fe``, ``169.254.43518`` — which
    ``ipaddress`` alone reads as names."""
    import ipaddress
    import socket

    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.ip_address(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def _webhook_target_refusal(url: str) -> str | None:
    """An operator-facing reason to refuse this webhook target, or None.

    A webhook is SUPPOSED to leave the building — Slack, Teams, a
    customer endpoint — so this is not the camera/ONVIF guard inverted
    onto it. Two things are refused:

    * cloud instance metadata (169.254.169.254 and friends), which no
      real webhook targets and which hands out cloud credentials to
      anyone who can aim a request at it; and
    * anything outside ``settings.webhook_allowed_hosts`` when the
      operator has set that allowlist.

    This is a privilege boundary, not only hardening: the alarm relay
    URL is set by anyone holding ``alerts.manage``, and neither that nor
    "superuser" means "may read the cloud account's credentials".

    Reads the URL only — no DNS — so it is safe on the event loop. A
    NAME that resolves to metadata is ``webhook_send_refusal``'s job.
    """
    from urllib.parse import urlparse

    from core.config import settings

    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").strip().lower()
    except Exception:
        return "Webhook URL could not be parsed"
    if parsed.scheme not in ("http", "https"):
        return "Webhook URL must be http or https"
    if not host:
        return "Webhook URL has no host"

    addr = _literal_address(host)
    if addr is not None and _is_metadata_address(addr):
        return _METADATA_REFUSAL

    allow = [h.strip().lower() for h in
             (settings.webhook_allowed_hosts or "").split(",") if h.strip()]
    if allow and host not in allow:
        return (f"Host {host!r} is not in webhook_allowed_hosts; "
                "add it there to allow this destination")
    return None


def _resolved_addresses(host: str) -> list[str]:
    """What ``host`` resolves to; empty when it does not resolve (the
    request then fails on its own)."""
    import socket

    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, ValueError):
        return []
    return [str(info[4][0]).split("%")[0] for info in infos]


def webhook_send_refusal(url: str) -> str | None:
    """``_webhook_target_refusal`` plus the check it cannot make from the
    URL alone: a NAME that resolves to a cloud metadata address
    (``metadata.google.internal``, or any record someone points there).

    Blocking — it asks DNS — so call it from a thread, never the event
    loop. The name is resolved again when the request is made, so a
    record that changes between the two answers is not caught here; the
    allowlist is the control for a site that needs that closed.
    """
    import ipaddress
    from urllib.parse import urlparse

    refusal = _webhook_target_refusal(url)
    if refusal is not None:
        return refusal
    host = (urlparse(url).hostname or "").strip().lower()
    for text in _resolved_addresses(host):
        try:
            addr = ipaddress.ip_address(text)
        except ValueError:
            continue
        if _is_metadata_address(addr):
            return _METADATA_REFUSAL
    return None


class IntegrationService:
    @staticmethod
    async def test_integration(integration: Integration) -> dict:
        """
        Test the integration connection based on its type.
        Returns a dict with success=True/False and a message.
        """
        try:
            if integration.type == "email":
                return await IntegrationService._test_email(integration.config)
            elif integration.type in ["webhook", "slack", "teams"]:
                return await IntegrationService._test_webhook(integration)
            elif integration.type == "home_assistant":
                return await IntegrationService._test_home_assistant(integration)
            elif integration.type == "telegram":
                return await IntegrationService._test_telegram(integration)
            elif integration.type == "mqtt":
                from services.mqtt_settings import test_connection

                return await test_connection(integration.config)
            else:
                # For other types, we just acknowledge for now
                return {
                    "success": True,
                    "message": f"Simulation: Test event sent to {integration.type} integration.",
                }
        except Exception as e:
            logger.error(f"Integration test failed: {e!s}")
            return {"success": False, "message": f"Test failed: {e!s}"}

    @staticmethod
    async def _send_email(config: dict, subject: str, body: str) -> dict:
        """Send one email through the integration's SMTP config."""
        smtp_host = config.get("smtp_host")
        smtp_port = config.get("smtp_port", 587)
        username = config.get("username")
        password = config.get("password")
        use_tls = config.get("use_tls", True)
        from_addr = config.get("from_addr")
        to_addrs = config.get("to_addrs")

        if not all([smtp_host, from_addr, to_addrs]):
            return {
                "success": False,
                "message": "Missing SMTP configuration (host, from, or to)",
            }

        msg = MIMEMultipart()
        msg["From"] = from_addr
        msg["To"] = to_addrs
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain"))

        try:
            # Synchronous SMTP offloaded to the default executor so it never
            # blocks the event loop.
            import asyncio

            def send_sync():
                with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                    if use_tls:
                        server.starttls()
                    if username and password:
                        server.login(username, password)
                    server.send_message(msg)

            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, send_sync)

            return {"success": True, "message": f"Email sent to {to_addrs}"}

        except smtplib.SMTPAuthenticationError:
            return {
                "success": False,
                "message": "SMTP Authentication failed. Check username/password.",
            }
        except smtplib.SMTPConnectError:
            return {"success": False, "message": "Could not connect to SMTP server."}
        except Exception as e:
            return {"success": False, "message": f"SMTP Error: {e!s}"}

    @staticmethod
    async def _test_email(config: dict) -> dict:
        return await IntegrationService._send_email(
            config,
            "OpenNVR - Integration Test",
            "This is a test email from your OpenNVR system. If you received "
            "this, your email integration is working correctly.",
        )

    @staticmethod
    async def _send_webhook(integration: Integration, payload: dict,
                            *, transport: httpx.AsyncBaseTransport | None = None) -> dict:
        """POST a payload to the integration's webhook URL (webhook/slack/teams).

        A webhook integration with a ``webhook_secret`` signs every delivery
        (``X-OpenNVR-Signature`` over ``X-OpenNVR-Timestamp`` and the body,
        docs/WEBHOOKS.md). The body is serialised once and those exact bytes
        are sent, so what was signed is what arrives. Every delivery carries
        ``X-OpenNVR-Delivery``, a fresh id a receiver can de-duplicate on."""
        config = integration.config
        url = ""

        if integration.type == "webhook":
            url = config.get("url")
        elif integration.type in ["slack", "teams"]:
            url = config.get("webhook_url")

        if not url:
            return {"success": False, "message": "Missing Webhook URL"}

        refusal = await asyncio.to_thread(webhook_send_refusal, url)
        if refusal:
            return {"success": False, "message": refusal}

        body = json.dumps(payload, separators=(",", ":"), default=str).encode()
        headers = {"Content-Type": "application/json", DELIVERY_HEADER: uuid.uuid4().hex}
        if integration.type == "webhook":
            # A shared token, for receivers that only compare a header.
            if config.get("secret"):
                headers["X-Auth-Token"] = config.get("secret")
            # A signature, for receivers that verify (the stronger choice).
            if config.get("webhook_secret"):
                ts = int(time.time())
                headers[TIMESTAMP_HEADER] = str(ts)
                headers[SIGNATURE_HEADER] = sign_webhook(config["webhook_secret"], body, ts)

        async with httpx.AsyncClient(transport=transport) as client:
            try:
                resp = await client.post(url, content=body, headers=headers, timeout=10.0)
                resp.raise_for_status()
                return {
                    "success": True,
                    "message": f"Webhook delivered successfully (HTTP {resp.status_code})",
                }
            except httpx.HTTPStatusError as e:
                return {
                    "success": False,
                    "message": f"Webhook endpoint returned error: {e.response.status_code}",
                }
            except httpx.RequestError as e:
                # Coarse on purpose. The exact error distinguishes
                # "connection refused" from "timed out", which turns a
                # webhook test into an internal port scanner that reports
                # its findings. The detail goes to the log instead.
                logger.warning("webhook delivery failed for integration %s: %s",
                               getattr(integration, "id", "?"), e)
                return {
                    "success": False,
                    "message": "Webhook connection failed — see the server log.",
                }

    @staticmethod
    async def call_home_assistant(integration: Integration, service: str, data: dict,
                                  *, transport: httpx.AsyncBaseTransport | None = None) -> dict:
        """Call a Home Assistant service, ``domain.service`` (``lock.unlock``),
        with ``data`` (``{"entity_id": "lock.front_door"}``), through HA's
        REST API as the integration's long-lived token. The target is held
        to the webhooks' policy (no cloud metadata; the operator's allowlist
        when set), and errors are as coarse as a webhook's."""
        config = integration.config or {}
        url, token = (config.get("url") or "").rstrip("/"), config.get("token")
        if not url or not token:
            return {"success": False, "message": "the integration has no URL or token"}
        refusal = await asyncio.to_thread(webhook_send_refusal, url)
        if refusal:
            return {"success": False, "message": refusal}
        domain, _, name = service.partition(".")
        if not domain or not name:
            return {"success": False, "message": f"{service!r} is not a domain.service"}
        async with httpx.AsyncClient(transport=transport) as client:
            try:
                resp = await client.post(
                    f"{url}/api/services/{domain}/{name}", json=data or {}, timeout=10.0,
                    headers={"Authorization": f"Bearer {token}"})
                resp.raise_for_status()
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                why = {401: " (the token was refused)",
                       400: " (the service or its data was refused)",
                       404: " (no such service)"}.get(code, "")
                return {"success": False, "message": f"Home Assistant returned {code}{why}"}
            except httpx.RequestError as e:
                logger.warning("home assistant call failed for integration %s: %s",
                               getattr(integration, "id", "?"), e)
                return {"success": False,
                        "message": "Home Assistant connection failed — see the server log."}
        return {"success": True, "message": f"{service} called (HTTP {resp.status_code})"}

    @staticmethod
    async def _test_home_assistant(integration: Integration,
                                   *, transport: httpx.AsyncBaseTransport | None = None) -> dict:
        """``GET /api/``: answers when the URL is HA and the token is good."""
        config = integration.config or {}
        url, token = (config.get("url") or "").rstrip("/"), config.get("token")
        if not url or not token:
            return {"success": False, "message": "Missing URL or token"}
        refusal = await asyncio.to_thread(webhook_send_refusal, url)
        if refusal:
            return {"success": False, "message": refusal}
        async with httpx.AsyncClient(transport=transport) as client:
            try:
                resp = await client.get(f"{url}/api/", timeout=10.0,
                                        headers={"Authorization": f"Bearer {token}"})
            except httpx.RequestError as e:
                logger.warning("home assistant test failed for integration %s: %s",
                               getattr(integration, "id", "?"), e)
                return {"success": False,
                        "message": "Home Assistant connection failed — see the server log."}
        if resp.status_code == 401:
            return {"success": False, "message": "Home Assistant refused the token"}
        if resp.status_code != 200:
            return {"success": False, "message": f"Home Assistant returned {resp.status_code}"}
        return {"success": True, "message": "Connected to Home Assistant"}

    #: Telegram's Bot API. A test passes its own ``transport``; nothing
    #: else ever points a bot elsewhere.
    TELEGRAM_API = "https://api.telegram.org"

    @staticmethod
    async def _telegram(integration: Integration, method: str, body: dict,
                        *, transport: httpx.AsyncBaseTransport | None = None,
                        timeout: float = 10.0) -> dict:
        """One Bot API call as the integration's bot: ``{"success", "message",
        "result"}``. The token is in the URL, so neither it nor the URL is
        ever logged or returned; errors are Telegram's own description."""
        token = (integration.config or {}).get("token")
        if not token:
            return {"success": False, "message": "the integration has no bot token"}
        refusal = _webhook_target_refusal(IntegrationService.TELEGRAM_API)
        if refusal:
            return {"success": False, "message": refusal}
        async with httpx.AsyncClient(transport=transport) as client:
            try:
                resp = await client.post(
                    f"{IntegrationService.TELEGRAM_API}/bot{token}/{method}", json=body,
                    timeout=timeout)
            except httpx.RequestError:
                logger.warning("telegram %s failed for integration %s (connection)",
                               method, getattr(integration, "id", "?"))
                return {"success": False,
                        "message": "Telegram connection failed — see the server log."}
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code == 401:
            return {"success": False, "message": "Telegram refused the bot token"}
        if not data.get("ok"):
            why = str(data.get("description") or f"HTTP {resp.status_code}")[:200]
            return {"success": False, "message": f"Telegram: {why}"}
        return {"success": True, "message": f"Telegram {method} ok", "result": data.get("result")}

    @staticmethod
    async def send_telegram(integration: Integration, text: str, *, silent: bool = False,
                            reply_markup: dict | None = None,
                            transport: httpx.AsyncBaseTransport | None = None) -> dict:
        """A message to the integration's chat (``disable_notification`` when
        ``silent``; ``reply_markup`` for buttons). Telegram caps a message at
        4096 characters."""
        chat = (integration.config or {}).get("chat_id")
        if not chat:
            return {"success": False, "message": "the integration has no chat id"}
        body = {"chat_id": chat, "text": text[:4096], "disable_notification": silent}
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        out = await IntegrationService._telegram(integration, "sendMessage", body,
                                                 transport=transport)
        if out["success"]:
            out["message"] = "Telegram message sent"
        return out

    @staticmethod
    async def _test_telegram(integration: Integration,
                             *, transport: httpx.AsyncBaseTransport | None = None) -> dict:
        """``getMe`` then ``getChat``, sending nothing: a bot removed from its
        group has a perfectly good token and can deliver nothing."""
        me = await IntegrationService._telegram(integration, "getMe", {}, transport=transport)
        if not me["success"]:
            return me
        chat = (integration.config or {}).get("chat_id")
        if not chat:
            return {"success": False, "message": "Missing chat id"}
        got = await IntegrationService._telegram(integration, "getChat", {"chat_id": chat},
                                                 transport=transport)
        if not got["success"]:
            return {"success": False,
                    "message": f"the bot cannot reach that chat ({got['message']})"}
        name = (me.get("result") or {}).get("username") or "the bot"
        return {"success": True, "message": f"@{name} can post to that chat"}

    @staticmethod
    async def _test_webhook(integration: Integration) -> dict:
        payload = {
            "event": "integration.test",
            "message": "This is a test event from OpenNVR.",
            "timestamp": "2024-01-01T00:00:00Z",
        }
        # Slack/Teams specific formatting could go here, but raw JSON usually works or gives a 400
        if integration.type == "slack" or integration.type == "teams":
            payload = {"text": "🔔 OpenNVR: Integration Test Successful!"}
        return await IntegrationService._send_webhook(integration, payload)

    @staticmethod
    async def send_alert(*, subject: str, message: str, payload: dict) -> None:
        """Fan an alert out to every enabled email/webhook/slack/teams/
        telegram integration. Best-effort per integration — one failing endpoint never
        blocks the others, and callers treat the whole send as fire-and-forget.
        """
        from core.database import SessionLocal

        db = SessionLocal()
        try:
            rows = (
                db.query(Integration)
                .filter(Integration.enabled == True)  # noqa: E712
                .all()
            )
        finally:
            db.close()

        async def deliver(integration) -> None:
            try:
                if integration.type == "email":
                    result = await IntegrationService._send_email(
                        integration.config, subject, message
                    )
                elif integration.type in ["slack", "teams"]:
                    result = await IntegrationService._send_webhook(
                        integration, {"text": f"🚨 {subject}\n{message}"}
                    )
                elif integration.type == "webhook":
                    result = await IntegrationService._send_webhook(
                        integration,
                        {"subject": subject, "message": message, **payload},
                    )
                elif integration.type == "telegram":
                    result = await IntegrationService.send_telegram(
                        integration, f"🚨 {subject}\n{message}")
                elif integration.type == "mqtt":
                    from services.mqtt_settings import publish_once
                    body = {"subject": subject, "message": message, **payload}
                    # Ride the discovery bridge's standing session when it
                    # has one: a busy site rings thousands of alerts a day,
                    # and a connect/publish/disconnect per alert was a
                    # connection storm on the broker. One-off only when no
                    # bridge is up (discovery off, or the broker is down).
                    if _bridge_offer(integration.id, "alerts", body):
                        result = {"success": True, "message": "published via bridge"}
                    else:
                        result = await publish_once(integration.config, "alerts", body)
                else:
                    return
                if not result.get("success"):
                    logger.warning(
                        f"Alert delivery to integration '{integration.name}' "
                        f"failed: {result.get('message')}"
                    )
            except Exception as e:
                logger.warning(
                    f"Alert delivery to integration '{integration.name}' raised: {e}"
                )

        # Side by side: an unreachable broker or mail server must not delay
        # the others by its connect timeout.
        import asyncio

        await asyncio.gather(*(deliver(i) for i in rows))
