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

"""Recording storage layout: path building and timestamp parsing.

One shared implementation for every consumer (webhook, reconciler, storage
listing, playback file resolution, retention) — the previous copies drifted.

Three on-disk layouts coexist:

1. NEW (current):    ``cam-<id>/YYYY-MM-DD/HH/MM-SS-ffffff.mp4``
   Named in the DEPLOYMENT'S LOCAL TIMEZONE (the TZ env var, shared with the
   MediaMTX container which expands the recordPath pattern in its process-
   local time). One-minute clips grouped in hour directories.
2. Legacy flat:      ``cam-<id>/YYYY/MM/DD/HH-MM-SS-ffffff.mp4``
3. Legacy nested:    ``cam-<id>/YYYY/MM/DD/HH-MM-SS-ffffff/cam-<id>.mp4``
   Both legacy layouts were written while every container ran UTC, so their
   names are always parsed as UTC.

The layout itself encodes the timezone convention — no cutover flag needed:
old files keep meaning what they always meant, new files are local-named.
Parsed timestamps are returned as tz-aware UTC; local time exists only at
the filesystem-naming and presentation boundaries.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

from core.config import settings

# MediaMTX recordPath pattern for the new layout (relative to the recordings
# root). %path expands to the camera path (cam-<id>).
NEW_LAYOUT_RECORD_PATH = "%path/%Y-%m-%d/%H/%M-%S-%f"


_log = logging.getLogger(__name__)

#: TZ value -> (zone, why it is not the zone that was asked for, or "").
_tz_env_cache: dict[str, tuple[tzinfo | None, str]] = {}
_zoneinfo_works: bool | None = None


def _zoneinfo_available() -> bool:
    """Whether this host has a timezone database at all. Without one no name
    resolves, and that says nothing about the name."""
    global _zoneinfo_works
    if _zoneinfo_works is None:
        try:
            ZoneInfo("Asia/Kolkata")
            _zoneinfo_works = True
        except Exception:
            _zoneinfo_works = False
    return _zoneinfo_works


def _zone_of_tz_env(raw: str) -> tuple[tzinfo | None, str]:
    """The zone MediaMTX names recordings in for this ``TZ`` value.

    MediaMTX is a Go program: it takes ``TZ`` as an IANA name and, when the
    name does not load, uses UTC. This process's C library reads the same
    value as a POSIX string instead, where ``UTC+8`` means eight hours WEST
    of UTC. Following the C library there stored every recording eight hours
    off and playback found nothing (#1446). So ``TZ`` is read here the way
    the writer reads it. ``(None, "")`` means "no opinion, use the process's
    own zone": a file path in TZ, or a host with no timezone database.
    """
    value = raw.strip().removeprefix(":")
    if value in ("", "UTC"):
        return UTC, ""
    if value.startswith("/") or not _zoneinfo_available():
        return None, ""
    try:
        return ZoneInfo(value), ""
    except Exception:
        return UTC, (
            f"TZ={raw!r} is not an IANA timezone name (such as Asia/Shanghai or "
            "Europe/Berlin), so MediaMTX names recordings in UTC and they are "
            "read as UTC. Set TZ to an IANA name in .env and recreate the stack"
        )


def _tz_env_zone() -> tuple[tzinfo | None, str]:
    raw = os.environ.get("TZ")
    if raw is None:
        return None, ""
    hit = _tz_env_cache.get(raw)
    if hit is None:
        hit = _tz_env_cache[raw] = _zone_of_tz_env(raw)
        if hit[1]:
            _log.error(hit[1])
    return hit


def get_recording_tz() -> tzinfo:
    """Timezone that names NEW-layout files.

    ``settings.recording_timezone`` (IANA name) when set; otherwise the zone
    of the ``TZ`` variable, which docker-compose sets identically on this
    container and the MediaMTX container that writes the files, read the way
    MediaMTX reads it (see ``_zone_of_tz_env``); otherwise the process-local
    timezone.
    """
    name = (settings.recording_timezone or "").strip()
    if name:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    zone, _problem = _tz_env_zone()
    if zone is not None:
        return zone
    local = datetime.now().astimezone().tzinfo
    return local if local is not None else UTC


def recording_tz_report() -> tuple[str, list[str]]:
    """One line saying which zone recordings are read in and where it comes
    from, plus what is wrong with the configuration, for the startup log: a
    wrong zone otherwise shows only as playback that finds no footage."""
    problems: list[str] = []
    name = (settings.recording_timezone or "").strip()
    if name:
        try:
            ZoneInfo(name)
            return f"Recording timezone: {name} (RECORDING_TIMEZONE)", problems
        except Exception:
            problems.append(
                f"RECORDING_TIMEZONE={name!r} is not an IANA timezone name; ignoring it"
            )
    zone, problem = _tz_env_zone()
    if problem:
        problems.append(problem)
    raw = os.environ.get("TZ")
    if zone is not None:
        return f"Recording timezone: {zone} (TZ={raw!r})", problems
    return f"Recording timezone: {get_recording_tz()} (this process's own zone)", problems


def _fold_disambiguate(naive: datetime, tz: tzinfo, mtime: float | None) -> datetime:
    """Resolve a DST fall-back ambiguity using the file's mtime.

    During the repeated hour a local name maps to two UTC instants (fold 0/1).
    The file's mtime is ground truth for roughly when it was written, so pick
    the fold closer to it. Zones without DST (e.g. IST) never take the second
    branch.
    """
    first = naive.replace(tzinfo=tz, fold=0)
    second = naive.replace(tzinfo=tz, fold=1)
    if first.utcoffset() == second.utcoffset() or mtime is None:
        return first
    return min(
        (first, second),
        key=lambda d: abs(d.astimezone(UTC).timestamp() - mtime),
    )


def _micro(text: str | None) -> int:
    """The ``%f`` field of a recording's name as microseconds.

    MediaMTX writes six digits. A shorter field is a fraction of a second
    all the same ("5" is half a second), so it is padded on the right; a
    longer or unreadable one is cut or taken as 0, never refused: the
    whole seconds still date the file.
    """
    if not text or not text.isdigit():
        return 0
    return int(text[:6].ljust(6, "0"))


def parse_recording_time(
    path: Path | str, *, mtime: float | None = None
) -> datetime | None:
    """Timestamp (tz-aware UTC) encoded in a recording file's path.

    Accepts absolute or root-relative paths; only the trailing components are
    inspected. Returns None for paths that match no known layout. ``mtime``
    (file st_mtime) is optional and only used to disambiguate DST fall-back
    names in the new layout.
    """
    p = Path(path)
    parts = p.parts
    try:
        # NEW layout: .../cam-<id>/YYYY-MM-DD/HH/MM-SS-ffffff.mp4
        if len(parts) >= 3:
            date_dir, hour_dir, fname = parts[-3], parts[-2], parts[-1]
            stem = fname.split(".")[0]
            if (
                len(date_dir) == 10
                and date_dir[4] == "-"
                and date_dir[7] == "-"
                and hour_dir.isdigit()
                and len(hour_dir) <= 2
            ):
                t = stem.split("-")
                if len(t) >= 2 and t[0].isdigit() and t[1].isdigit():
                    y, mo, d = (int(x) for x in date_dir.split("-"))
                    # The fraction matters: a frame looked up "at" an instant is seeked to
                    # (instant - start), so a start cut to the second lands up to a second
                    # late in the footage.
                    naive = datetime(y, mo, d, int(hour_dir), int(t[0]), int(t[1]),
                                     _micro(t[2] if len(t) > 2 else None))
                    return _fold_disambiguate(naive, get_recording_tz(), mtime).astimezone(UTC)

        # Legacy nested: .../cam-<id>/YYYY/MM/DD/HH-MM-SS-ffffff/cam-<id>.mp4
        if len(parts) >= 5:
            parent = parts[-2]
            t = parent.split("-")
            if len(t) >= 3 and t[0].isdigit() and t[1].isdigit() and t[2].isdigit():
                yyyy, mm, dd = parts[-5], parts[-4], parts[-3]
                if yyyy.isdigit() and len(yyyy) == 4 and mm.isdigit() and dd.isdigit():
                    return datetime(
                        int(yyyy), int(mm), int(dd),
                        int(t[0]), int(t[1]), int(t[2]),
                        _micro(t[3] if len(t) > 3 else None),
                        tzinfo=UTC,
                    )

        # Legacy flat: .../cam-<id>/YYYY/MM/DD/HH-MM-SS-ffffff.mp4
        if len(parts) >= 4:
            yyyy, mm, dd = parts[-4], parts[-3], parts[-2]
            stem = parts[-1].split(".")[0]
            t = stem.split("-")
            if (
                yyyy.isdigit() and len(yyyy) == 4
                and mm.isdigit() and dd.isdigit()
                and len(t) >= 3
                and t[0].isdigit() and t[1].isdigit() and t[2].isdigit()
            ):
                return datetime(
                    int(yyyy), int(mm), int(dd),
                    int(t[0]), int(t[1]), int(t[2]),
                    _micro(t[3] if len(t) > 3 else None),
                    tzinfo=UTC,
                )
    except Exception:
        return None
    return None


def hour_dir_for(camera_id: int, instant_utc: datetime, root: Path) -> Path:
    """The NEW-layout hour directory that contains ``instant_utc``.

    Used by the live-edge probe: globbing one hour directory (≤ ~60 files)
    replaces the full-archive walk.
    """
    local = instant_utc.astimezone(get_recording_tz())
    return (
        root
        / f"cam-{int(camera_id)}"
        / local.strftime("%Y-%m-%d")
        / local.strftime("%H")
    )


def iter_recording_files(camera_dir: Path):
    """Yield every .mp4 under a camera directory, all layouts.

    Depth is bounded (≤4 levels) in every layout, so a recursive glob is
    equivalent to the old hand-rolled year/month/day walk while also covering
    the new date/hour layout.
    """
    if not camera_dir.exists():
        return
    yield from camera_dir.rglob("*.mp4")


def iter_recording_files_between(
    camera_id: int, root: Path, start_utc: datetime, end_utc: datetime
):
    """Yield .mp4 files whose directory can hold recordings in
    [start_utc, end_utc], scanning only the relevant date dirs — not the whole
    camera tree.

    Covers the new local-named layout (``cam-<id>/YYYY-MM-DD/HH/``) and both
    legacy UTC-named layouts (``cam-<id>/YYYY/MM/DD/``). A one-day margin on
    each end absorbs the timezone offset and clips that began just before the
    window; the caller still filters exact timestamps.
    """
    cam_dir = root / f"cam-{int(camera_id)}"
    if not cam_dir.exists():
        return
    tz = get_recording_tz()
    lo = start_utc - timedelta(days=1)
    hi = end_utc + timedelta(days=1)
    seen: set[Path] = set()

    # New layout: local-named day dirs (cam-<id>/YYYY-MM-DD/HH/*.mp4).
    d = lo.astimezone(tz).date()
    last = hi.astimezone(tz).date()
    while d <= last:
        day_dir = cam_dir / d.strftime("%Y-%m-%d")
        if day_dir.is_dir():
            for file in day_dir.glob("*/*.mp4"):
                if file not in seen:
                    seen.add(file)
                    yield file
        d += timedelta(days=1)

    # Legacy layouts: UTC-named YYYY/MM/DD day dirs (flat + nested).
    du = lo.date()
    lastu = hi.date()
    while du <= lastu:
        legacy_day = cam_dir / du.strftime("%Y") / du.strftime("%m") / du.strftime("%d")
        if legacy_day.is_dir():
            for file in list(legacy_day.glob("*.mp4")) + list(
                legacy_day.glob("*/*.mp4")
            ):
                if file not in seen:
                    seen.add(file)
                    yield file
        du += timedelta(days=1)


def find_latest_recording_file(
    camera_id: int, root: Path, now_utc: datetime | None = None
) -> tuple[Path, datetime] | None:
    """The newest recording file for a camera, WITHOUT walking the archive.

    Only the directories that can contain the newest file are globbed: the
    current and previous NEW-layout hour dirs (≤ ~120 files) plus the legacy
    UTC-named day dirs for today/yesterday (for archives predating the layout
    change). Returns ``(path, start_time_utc)`` or None.

    This replaces the old full-archive ``list_recordings`` walk on the
    live-edge hot path (polled every 10–15s per camera by the timeline).
    """
    now_utc = now_utc or datetime.now(UTC)
    cam_dir = root / f"cam-{int(camera_id)}"
    candidates: list[Path] = []

    for delta_h in (0, 1):
        hd = hour_dir_for(camera_id, now_utc - timedelta(hours=delta_h), root)
        if hd.is_dir():
            candidates.extend(hd.glob("*.mp4"))

    for delta_d in (0, 1):
        day = now_utc - timedelta(days=delta_d)
        legacy_day = cam_dir / day.strftime("%Y") / day.strftime("%m") / day.strftime("%d")
        if legacy_day.is_dir():
            candidates.extend(legacy_day.glob("*.mp4"))
            candidates.extend(legacy_day.glob("*/*.mp4"))

    best: tuple[Path, datetime] | None = None
    for f in candidates:
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        ts = parse_recording_time(f, mtime=mtime)
        if ts is None:
            continue
        if best is None or ts > best[1]:
            best = (f, ts)
    return best
