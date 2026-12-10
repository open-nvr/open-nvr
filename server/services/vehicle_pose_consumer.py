# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Core consumes ``vehicle.pose.v1`` into vehicle tracks.

A vehicle's bridge reports where it is (docs/EVENT_CONTRACTS.md: a drone
or ROV over MAVLink, a robot over ROS 2); core remembers, on the
vehicle's camera, so the camera's recordings and detections can say
where they were. The bridge keeps no history and can restart freely.

Best-effort by design, like the occupancy consumer: no NATS URL, missing
nats-py or a down broker degrades to "no track accrues"; nothing else
depends on it. Retention is enforced here (the only writer): every
``_PRUNE_EVERY`` poses, rows older than ``RETENTION_DAYS`` are deleted.
At the bridge's default one pose a second, a vehicle flying all day
writes about 86,000 rows a day.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import re
from datetime import UTC, datetime, timedelta

logger = logging.getLogger(__name__)

SUBJECT = "opennvr.events.vehicle.pose.v1.>"
RETENTION_DAYS = 30
_PRUNE_EVERY = 1000
_RETRY_SECONDS = 60.0
_CAMERA_HANDLE = re.compile(r"^cam(\d+)$")
_KINDS = {"air", "ground", "surface", "underwater", "unknown"}
_applies_since_prune = 0


def _num(v, lo: float | None = None, hi: float | None = None) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        return None
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        return None
    return float(v)


def _when(payload: dict, envelope: dict) -> datetime:
    """The pose's time: the producer's ``observed_at``, else the envelope's
    ``ts``, else now. Naive times are not trusted."""
    for raw in (payload.get("observed_at"), envelope.get("ts")):
        if isinstance(raw, str):
            try:
                t = datetime.fromisoformat(raw)
            except ValueError:
                continue
            if t.tzinfo is not None:
                return t
    return datetime.now(UTC)


def apply_pose_event(envelope: object) -> str:
    """Store one ``vehicle.pose.v1`` envelope. Pure decision plus one row,
    unit-testable without a bus. Status tokens: ``"applied"``,
    ``"malformed"`` (not on contract), ``"bad-camera"`` (no ``camN``)."""
    global _applies_since_prune
    if not isinstance(envelope, dict) or not isinstance(envelope.get("payload"), dict):
        return "malformed"
    p = envelope["payload"]
    vehicle = p.get("vehicle")
    if not isinstance(vehicle, str) or not vehicle.strip() or not isinstance(p.get("armed"),
                                                                              bool):
        return "malformed"
    m = _CAMERA_HANDLE.match(str(envelope.get("camera_id") or ""))
    if not m:
        return "bad-camera"
    lat, lon = _num(p.get("lat"), -90, 90), _num(p.get("lon"), -180, 180)
    if lat is None or lon is None:
        lat = lon = None                        # half a position is no position
    battery = _num(p.get("battery_pct"), 0, 100)

    from core.database import SessionLocal
    from models import VehiclePose

    db = SessionLocal()
    try:
        db.add(VehiclePose(
            camera_id=int(m.group(1)), vehicle=vehicle.strip()[:64],
            kind=p.get("kind") if p.get("kind") in _KINDS else "unknown",
            ts=_when(p, envelope), lat=lat, lon=lon,
            alt_m=_num(p.get("alt_m")), rel_alt_m=_num(p.get("rel_alt_m")),
            depth_m=_num(p.get("depth_m"), 0), heading_deg=_num(p.get("heading_deg"), 0, 360),
            ground_speed_mps=_num(p.get("ground_speed_mps"), 0),
            fix=str(p.get("fix") or "none")[:8], armed=p["armed"],
            mode=str(p["mode"])[:32] if p.get("mode") else None,
            battery_pct=int(battery) if battery is not None else None))
        _applies_since_prune += 1
        if _applies_since_prune >= _PRUNE_EVERY:
            _applies_since_prune = 0
            cutoff = datetime.now(UTC) - timedelta(days=RETENTION_DAYS)
            db.query(VehiclePose).filter(VehiclePose.ts < cutoff).delete()
        db.commit()
        return "applied"
    finally:
        db.close()


async def _handle_message(msg) -> None:
    try:
        envelope = json.loads(msg.data)
    except (ValueError, UnicodeDecodeError):
        logger.warning("vehicle pose: skipping non-JSON message on %s", msg.subject)
        return
    try:
        status = await asyncio.to_thread(apply_pose_event, envelope)
    except Exception:
        logger.exception("vehicle pose: storing a pose failed")
        return
    if status != "applied":
        logger.debug("vehicle pose on %s: %s", msg.subject, status)


async def run_consumer_loop() -> None:
    """Subscribe to ``vehicle.pose.v1`` for the process lifetime. Returns
    at once with no NATS URL; retries slowly otherwise."""
    from core.config import settings

    url = (getattr(settings, "nats_url", "") or "").strip()
    if not url:
        logger.info("vehicle pose consumer disabled (no NATS_URL): no tracks accrue")
        return
    try:
        import nats
    except ImportError:
        logger.warning("vehicle pose consumer disabled: nats-py not installed")
        return
    token = (getattr(settings, "internal_api_key", "") or "").strip() or None
    # Teardown is explicit on the exception paths, not an awaiting
    # ``finally`` (see the occupancy consumer for why).
    while True:
        client = None
        try:
            client = await nats.connect(url, connect_timeout=5, token=token)
            await client.subscribe(SUBJECT, cb=_handle_message)
            logger.info("vehicle pose consumer subscribed to %s", SUBJECT)
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await _teardown(client)
            raise
        except Exception as exc:
            await _teardown(client)
            logger.warning("vehicle pose consumer: connect/subscribe failed (%s); "
                           "retrying in %ss", exc, int(_RETRY_SECONDS))
            await asyncio.sleep(_RETRY_SECONDS)


async def _teardown(client) -> None:
    if client is None:
        return
    with contextlib.suppress(Exception):
        await client.drain()
