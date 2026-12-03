# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Detection boxes kept next to the recordings, for playback.

The live overlay's frames (Tier-0 tracks and the boxes of apps allowed to
draw) used to go to the WebSocket and nowhere else, so a recording played
back with no boxes on it. This keeps them:

* **Where.** ``<recordings root>/.tracks/cam-<id>/YYYY-MM-DD/HH.jsonl.gz``,
  named in UTC (a local name repeats an hour at the DST fall-back). The
  recordings volume, like ``.evidence/``: the boxes describe the footage
  and should live and die with it, on the disk that is sized for it.
* **What.** One JSON line per overlay frame — the frame's capture time in
  epoch ms, its source (``tier0`` / ``app:<id>``), and its boxes already
  normalized to 0..1, exactly what the live overlay draws.
* **How.** Frames are buffered on the event loop and appended every few
  seconds from a worker thread, one gzip member per append. Postgres is
  deliberately not involved: at ~5 frames a second per camera this is a
  write stream the shared DB pool must not carry.
* **Until when.** ``prune()`` drops hours older than the camera's oldest
  indexed recording (so age AND space rotation are both followed, and a
  protected old clip keeps its boxes), or older than the age cutoff when
  the recordings index is not in use.

Everything here is best-effort: a full disk or an unreadable file loses
boxes, never a frame of video or a request.
"""
from __future__ import annotations

import gzip
import json
import logging
import shutil
import time
import zlib
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

TRACKS_DIR = ".tracks"
#: How often buffered frames are written out.
FLUSH_EVERY_S = 2.0
#: Lines held while the disk refuses writes; beyond this the oldest go.
MAX_PENDING_LINES = 50_000
#: Longest window one read may ask for.
MAX_READ_WINDOW_S = 15 * 60
#: Most frames one read returns — a busy camera over the longest window
#: at Tier-0's rate is well inside this.
MAX_READ_FRAMES = 20_000
#: A camera with no indexed footage at all keeps its boxes this long (the
#: recording just started, or the index has not caught up yet).
NO_FOOTAGE_GRACE = timedelta(days=1)


def tracks_root() -> Path:
    from core.config import settings

    return Path(settings.recordings_base_path) / TRACKS_DIR


def hour_file(root: Path, camera_id: int, ts_ms: int) -> Path:
    t = datetime.fromtimestamp(ts_ms / 1000, tz=UTC)
    return root / f"cam-{int(camera_id)}" / t.strftime("%Y-%m-%d") / f"{t.strftime('%H')}.jsonl.gz"


def to_epoch_ms(value: Any) -> int | None:
    """Epoch seconds (float/int) or an ISO-8601 string → epoch ms."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        # Epoch seconds since 2001 and before 2286; anything else (a
        # monotonic reading, ms already) is not a date we can trust.
        return int(v * 1000) if 1e9 <= v < 1e10 else None
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.timestamp() * 1000)
    return None


def frame_time_ms(raw: dict[str, Any], *, now_ms: int | None = None) -> int:
    """When the frame was CAPTURED, as best the producer says.

    ``capture_wall_ts`` (Tier-0 since this change) is the capture instant;
    ``wall_ts`` is publish time, after decode and inference — a few hundred
    ms late on a busy box, which is visible against the video. Falls back
    to now when the producer gave nothing usable.
    """
    for key in ("capture_wall_ts", "wall_ts", "ts"):
        ms = to_epoch_ms(raw.get(key))
        if ms is not None:
            return ms
    return now_ms if now_ms is not None else int(time.time() * 1000)


def encode_frame(ts_ms: int, source: str, payload: dict[str, Any]) -> str:
    """One stored line. Short keys: this is written ~5 times a second per
    camera for the whole retention window."""
    tracks = []
    for t in payload.get("tracks") or []:
        row: dict[str, Any] = {
            "i": t.get("id"),
            "l": t.get("label"),
            "p": t.get("score"),
            "b": [round(float(v), 4) for v in t.get("box") or []],
        }
        if t.get("stationary"):
            row["st"] = 1
        if t.get("track") is not None:
            row["tr"] = t["track"]
        if t.get("layer"):
            row["ly"] = t["layer"]
        tracks.append(row)
    line: dict[str, Any] = {"t": int(ts_ms), "s": source, "k": tracks}
    if payload.get("calibrating"):
        line["c"] = 1
    return json.dumps(line, separators=(",", ":"))


def decode_frame(obj: dict[str, Any]) -> dict[str, Any]:
    """A stored line → the frame shape the browser overlay reads."""
    tracks = []
    for r in obj.get("k") or []:
        t: dict[str, Any] = {
            "id": r.get("i"), "label": r.get("l") or "object",
            "score": r.get("p"), "box": r.get("b"),
            "stationary": bool(r.get("st")),
        }
        if r.get("tr") is not None:
            t["track"] = r["tr"]
        if r.get("ly"):
            t["layer"] = r["ly"]
        tracks.append(t)
    return {"t": obj["t"], "source": obj.get("s") or "tier0",
            "calibrating": bool(obj.get("c")), "tracks": tracks}


# ---------------------------------------------------------------------------
# Writing


class TrackHistoryWriter:
    """Buffers frames on the event loop; ``write()`` runs in a thread."""

    def __init__(self, root_fn=tracks_root) -> None:
        self._root_fn = root_fn
        self._pending: dict[Path, list[str]] = {}
        self._count = 0
        self.dropped = 0
        self.write_errors = 0

    def record(self, camera_id: int, source: str, payload: dict[str, Any],
               raw: dict[str, Any] | None = None) -> None:
        """Queue one overlay frame. Cheap and synchronous: no I/O here."""
        ts = frame_time_ms(raw if raw is not None else payload)
        path = hour_file(self._root_fn(), camera_id, ts)
        self._pending.setdefault(path, []).append(encode_frame(ts, source, payload))
        self._count += 1
        if self._count > MAX_PENDING_LINES:
            self._shed()

    def _shed(self) -> None:
        # The disk has been refusing writes for a while: drop the oldest
        # hour's lines rather than grow without bound.
        oldest = min(self._pending)
        n = len(self._pending.pop(oldest))
        self._count -= n
        self.dropped += n

    def take(self) -> dict[Path, list[str]]:
        """Hand the buffer over (on the loop) for a thread to write."""
        batch, self._pending, self._count = self._pending, {}, 0
        return batch

    def requeue(self, batch: dict[Path, list[str]]) -> None:
        for path, lines in batch.items():
            self._pending.setdefault(path, [])[:0] = lines
            self._count += len(lines)
        while self._count > MAX_PENDING_LINES and self._pending:
            self._shed()

    @staticmethod
    def write(batch: dict[Path, list[str]]) -> dict[Path, list[str]]:
        """Append each hour's lines as one gzip member. Returns what could
        not be written, for the caller to try again next time."""
        failed: dict[Path, list[str]] = {}
        for path, lines in batch.items():
            if not lines:
                continue
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with gzip.open(path, "ab", compresslevel=6) as f:
                    f.write(("\n".join(lines) + "\n").encode("utf-8"))
            except OSError:
                failed[path] = lines
        return failed


_writer: TrackHistoryWriter | None = None


def get_writer() -> TrackHistoryWriter:
    global _writer
    if _writer is None:
        _writer = TrackHistoryWriter()
    return _writer


def history_enabled() -> bool:
    """The .env master switch (DETECTION_TRACKS_HISTORY_ENABLED)."""
    from core.config import settings

    return bool(getattr(settings, "detection_tracks_history_enabled", True))


# ---------------------------------------------------------------------------
# Who wants boxes kept: the site switch (Settings → Recording) and each
# camera's opt-out (its detection settings). Both live in the DB; frames
# arrive several times a second per camera, so they are read here from a
# cache the writer loop refreshes off the event loop, never per frame.

#: How long a policy read is trusted. A save through the API invalidates it,
#: so a change made in the UI applies at the writer's next pass (~2 s).
POLICY_TTL_S = 30.0


class _Policy:
    site = True
    cameras_off: frozenset[int] = frozenset()
    loaded_at = 0.0     # monotonic; 0 = load on the next pass


_policy = _Policy()


def load_policy(db=None) -> tuple[bool, frozenset[int]]:
    """(site keeps boxes, cameras that opted out), from the DB. Blocking.
    Opens its own session unless one is given."""
    if db is None:
        from core.database import SessionLocal

        with SessionLocal() as own:
            return load_policy(own)
    from models import Camera, SecuritySetting
    from services.detection_settings import normalize

    site = True
    row = (db.query(SecuritySetting.json_value)
           .filter(SecuritySetting.key == "recordings_retention").first())
    if row and row[0]:
        try:
            site = json.loads(row[0]).get("keep_detection_boxes", True) is not False
        except (ValueError, AttributeError):
            site = True
    off = {int(cam_id) for cam_id, ds in
           db.query(Camera.id, Camera.detection_settings)
             .filter(Camera.detection_settings.isnot(None)).all()
           if normalize(ds).get("keep_boxes") is False}
    return site, frozenset(off)


def set_policy(site: bool, cameras_off: frozenset[int]) -> None:
    _policy.site = bool(site)
    _policy.cameras_off = frozenset(cameras_off)
    _policy.loaded_at = time.monotonic()


def invalidate_policy() -> None:
    """A setting changed: re-read it at the writer's next pass."""
    _policy.loaded_at = 0.0


def policy_due(now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    return _policy.loaded_at == 0.0 or now - _policy.loaded_at >= POLICY_TTL_S


def keeps(camera_id: int) -> bool:
    """Should this camera's frames be kept right now?"""
    return history_enabled() and _policy.site and int(camera_id) not in _policy.cameras_off


def record(camera_id: int, source: str, payload: dict[str, Any],
           raw: dict[str, Any] | None = None) -> None:
    """Keep one overlay frame for playback. Never raises."""
    try:
        if not keeps(camera_id):
            return
        get_writer().record(camera_id, source, payload, raw)
    except Exception:  # noqa: BLE001
        logger.debug("track history: could not queue a frame", exc_info=True)


async def run_writer(flush_every_s: float = FLUSH_EVERY_S) -> None:
    """Write buffered frames out every few seconds, for the process lifetime."""
    import asyncio

    writer = get_writer()
    while True:
        if policy_due():
            try:
                set_policy(*await asyncio.to_thread(load_policy))
            except Exception:  # noqa: BLE001
                # Keep the last answer; try again after the TTL, not every pass.
                _policy.loaded_at = time.monotonic()
                logger.warning("track history: could not read the keep-boxes settings",
                               exc_info=True)
        try:
            await asyncio.sleep(flush_every_s)
        except asyncio.CancelledError:
            # Shutdown: what is buffered is a couple of seconds of boxes.
            batch = writer.take()
            if batch:
                TrackHistoryWriter.write(batch)
            raise
        batch = writer.take()
        if not batch:
            continue
        try:
            failed = await asyncio.to_thread(TrackHistoryWriter.write, batch)
        except Exception:  # noqa: BLE001
            failed = batch
        if failed:
            writer.write_errors += 1
            if writer.write_errors in (1, 10, 100) or writer.write_errors % 1000 == 0:
                logger.warning("track history: %d hour file(s) could not be written "
                               "(failure #%d); keeping them for the next pass",
                               len(failed), writer.write_errors)
            writer.requeue(failed)


# ---------------------------------------------------------------------------
# Reading

_cache: OrderedDict[tuple[str, int, int], list[dict[str, Any]]] = OrderedDict()
_CACHE_FILES = 8


def _load_hour(path: Path) -> list[dict[str, Any]]:
    """Every stored line of one hour file, oldest first.

    Cached by (path, size, mtime): playback asks for the same hour every
    minute or so as it moves through it. A torn last member (the writer is
    appending as we read) ends the read where it tears.
    """
    try:
        st = path.stat()
    except OSError:
        return []
    key = (str(path), st.st_size, st.st_mtime_ns)
    hit = _cache.get(key)
    if hit is not None:
        _cache.move_to_end(key)
        return hit
    out: list[dict[str, Any]] = []
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and isinstance(obj.get("t"), int):
                    out.append(obj)
    except (OSError, EOFError, zlib.error):
        pass  # keep what was read before the tear
    out.sort(key=lambda o: o["t"])
    # Drop older versions of this file from the cache before adding.
    for k in [k for k in _cache if k[0] == key[0]]:
        del _cache[k]
    _cache[key] = out
    while len(_cache) > _CACHE_FILES:
        _cache.popitem(last=False)
    return out


def read_frames(camera_id: int, start_ms: int, end_ms: int,
                root: Path | None = None) -> list[dict[str, Any]]:
    """Stored overlay frames for a camera with ``start_ms <= t < end_ms``."""
    import bisect

    root = root or tracks_root()
    frames: list[dict[str, Any]] = []
    hour = (start_ms // 3_600_000) * 3_600_000
    while hour < end_ms and len(frames) < MAX_READ_FRAMES:
        rows = _load_hour(hour_file(root, camera_id, hour))
        if rows:
            ts = [r["t"] for r in rows]
            lo = bisect.bisect_left(ts, start_ms)
            hi = bisect.bisect_left(ts, end_ms)
            for r in rows[lo:hi]:
                frames.append(decode_frame(r))
                if len(frames) >= MAX_READ_FRAMES:
                    break
        hour += 3_600_000
    return frames


# ---------------------------------------------------------------------------
# Retention


def _hour_of(path: Path) -> datetime | None:
    """The UTC hour an hour file covers, from its path."""
    try:
        day = path.parent.name
        hh = path.name.split(".", 1)[0]
        return datetime.strptime(f"{day} {hh}", "%Y-%m-%d %H").replace(tzinfo=UTC)
    except ValueError:
        return None


def prune(*, oldest_footage: dict[int, datetime] | None,
          age_cutoff: datetime | None,
          now: datetime | None = None,
          root: Path | None = None) -> int:
    """Delete hour files no recording still needs. Returns files deleted.

    ``oldest_footage``: camera id → start of its oldest indexed recording,
    or None when the recordings index is not in use. With it, a camera's
    hours before its oldest footage go (a camera with no footage keeps
    ``NO_FOOTAGE_GRACE``); without it, ``age_cutoff`` decides, and None
    there means keep everything.
    """
    root = root or tracks_root()
    now = now or datetime.now(UTC)
    if not root.is_dir():
        return 0
    deleted = 0
    for cam_dir in root.iterdir():
        if not cam_dir.is_dir() or not cam_dir.name.startswith("cam-"):
            continue
        try:
            cam_id = int(cam_dir.name[4:])
        except ValueError:
            continue
        if oldest_footage is not None:
            oldest = oldest_footage.get(cam_id)
            cutoff = oldest if oldest is not None else now - NO_FOOTAGE_GRACE
        else:
            cutoff = age_cutoff
        if cutoff is None:
            continue
        # An hour file is needed while any of its hour is at/after cutoff.
        for day_dir in sorted(p for p in cam_dir.iterdir() if p.is_dir()):
            for f in day_dir.glob("*.jsonl.gz"):
                hour = _hour_of(f)
                if hour is not None and hour + timedelta(hours=1) <= cutoff:
                    try:
                        f.unlink()
                        deleted += 1
                    except OSError:
                        continue
            try:
                next(day_dir.iterdir())
            except StopIteration:
                shutil.rmtree(day_dir, ignore_errors=True)
            except OSError:
                pass
        try:
            next(cam_dir.iterdir())
        except StopIteration:
            shutil.rmtree(cam_dir, ignore_errors=True)
        except OSError:
            pass
    return deleted
