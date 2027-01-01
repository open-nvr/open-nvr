"""Cameras in and out of a spreadsheet: the Cameras page's Import and Export.

One row is one camera, or one NVR/DVR expanded into its channels: a row
with ``channels`` ("1-16", "1,3,5-8") and a ``vendor`` (or an ``rtsp_url``
holding ``{ch}``) becomes a camera per channel, named "<name> Ch <n>", each
with that channel's RTSP URL. That is what makes a 350-recorder site 350
rows instead of a thousand.

This module is the pure part: reading CSV and Excel, checking every row,
matching rows to cameras already on the system, and writing the export and
the template. It touches the database only to read. Creating and updating
cameras is services/camera_import.py, through the same code paths as the
Cameras page.

Matching an existing camera, so a file can be imported again:

* a row with an RTSP URL (given, or built from the vendor's channel
  pattern) matches the camera with that URL, logins ignored;
* a row with only an address matches the one camera at that address; with
  several there, the row has to give the RTSP URL to say which.

A file never deletes a camera: one missing from the file is left alone.

A camera an app feeds (the Sites app, for a camera on a remote site) is
exported too, so the file lists every real camera, wherever it is. Its
``source`` column names the app, ``site`` where the camera is, and it has
no address or RTSP URL. Webcams are left out. An import cannot make or
change a site camera (its app owns it): a row for one already here reads
as unchanged, any other is an error saying where to add it.
"""

from __future__ import annotations

import csv
import io
import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse, urlunparse

from core.camera_source import is_publisher

#: Columns in export and template order. ``channels`` and ``vendor`` are
#: blank on an export (one row per camera) and are there so an exported file
#: and the template read the same way.
COLUMNS = [
    "name", "location", "ip_address", "port", "username", "password",
    "rtsp_url", "substream_url", "description", "vlan", "active", "detection",
    "channels", "vendor", "source", "site",
]

#: ``source`` for a camera this recorder dials (blank reads the same).
SOURCE_IP = "ip camera"
#: ``source`` for a webcam that publishes into the recorder.
SOURCE_WEBCAM = "webcam"
_IP_SOURCES = {"", SOURCE_IP, "ip", "rtsp", "ipcam", "ip cam"}

#: What each column means, for the template's "How to fill" sheet and docs.
COLUMN_HELP = {
    "name": "Camera name (required). For an NVR row, the recorder's name: each channel becomes '<name> Ch <n>'.",
    "location": "Where it is, e.g. North Zone, Branch 12. The Cameras page and tours filter by it.",
    "ip_address": "The camera's or recorder's address. Optional when rtsp_url is given.",
    "port": "RTSP port, 554 if blank.",
    "username": "Login for the camera or recorder.",
    "password": "Its password. Blank on update keeps the stored one.",
    "rtsp_url": "Main stream, rtsp://host:port/path. Blank: found by ONVIF from the address and login. May hold {ch} for an NVR row.",
    "substream_url": "Optional low-resolution stream for live walls. May hold {ch}.",
    "description": "Free text.",
    "vlan": "Optional VLAN label.",
    "active": "yes or no (paused). Blank: yes for a new camera, unchanged for an existing one.",
    "detection": "Object detection on this camera: yes or no. Each camera with detection uses CPU and memory; "
                 "no keeps it recording without it. Blank: yes for a new camera, unchanged for an existing one.",
    "channels": "NVR/DVR only: the channels to add, e.g. 1-16 or 1,3,5-8.",
    "vendor": "NVR/DVR only, with channels: hikvision, uniview, dahua or cpplus. Not needed when rtsp_url holds {ch}.",
    "source": "Leave blank (or 'ip camera') when adding cameras. An export also lists cameras that come from a remote site, with the app that brings them in (e.g. sites). Those rows are for reference; import cannot add or change them.",
    "site": "Export only: where a camera from an app is, e.g. the remote site and its address on that site's network.",
}

#: The most rows a file may have, and cameras an import may make (an NVR row
#: makes one per channel). Generous for one site, a stop for a wrong file.
MAX_ROWS = 5000
MAX_CAMERAS = 10000
MAX_CHANNELS = 256
MAX_FILE_BYTES = 5 * 1024 * 1024

# Main and sub stream path per vendor, {ch} the 1-based channel. Hikvision and
# Uniview number streams <channel><stream>; Dahua and CP Plus take a query.
_VENDOR_PATHS = {
    "hikvision": ("/Streaming/Channels/{ch}01", "/Streaming/Channels/{ch}02"),
    "uniview": ("/Streaming/Channels/{ch}01", "/Streaming/Channels/{ch}02"),
    "dahua": ("/cam/realmonitor?channel={ch}&subtype=0", "/cam/realmonitor?channel={ch}&subtype=1"),
    "cpplus": ("/cam/realmonitor?channel={ch}&subtype=0", "/cam/realmonitor?channel={ch}&subtype=1"),
}
_VENDOR_ALIASES = {
    "hik": "hikvision", "hikvision": "hikvision", "unv": "uniview", "uniview": "uniview",
    "dahua": "dahua", "cpplus": "cpplus", "cp plus": "cpplus", "cp-plus": "cpplus",
}

# Header spellings people use for each column.
_HEADER_ALIASES = {
    "name": "name", "camera": "name", "camera name": "name",
    "location": "location", "zone": "location", "site": "location",
    "ip": "ip_address", "ip address": "ip_address", "ip_address": "ip_address", "address": "ip_address", "host": "ip_address",
    "port": "port", "rtsp port": "port",
    "username": "username", "user": "username", "login": "username",
    "password": "password", "pass": "password",
    "rtsp": "rtsp_url", "rtsp url": "rtsp_url", "rtsp_url": "rtsp_url", "stream": "rtsp_url", "main stream": "rtsp_url",
    "substream": "substream_url", "sub stream": "substream_url", "substream url": "substream_url", "substream_url": "substream_url",
    "description": "description", "notes": "description",
    "vlan": "vlan",
    "active": "active", "enabled": "active",
    "detection": "detection", "object detection": "detection", "detection enabled": "detection",
    "detection_enabled": "detection",
    "channels": "channels", "channel": "channels",
    "vendor": "vendor", "brand": "vendor", "make": "vendor",
    "source": "source", "camera source": "source",
}

_YES = {"yes", "y", "true", "1", "on", "active"}
_NO = {"no", "n", "false", "0", "off", "paused", "inactive"}
_HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
# A cell a spreadsheet would run as a formula; written with a leading quote.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


class ImportFileError(ValueError):
    """The file as a whole cannot be read: a message for the operator."""


# ── Reading ───────────────────────────────────────────────────────────


def read_table(data: bytes, filename: str) -> list[tuple[int, dict[str, str]]]:
    """The file's rows as (row number in the file, {column: text}), blank
    rows dropped. Headers are matched loosely ("IP Address", "ip"), unknown
    columns ignored. Raises ImportFileError for a file it cannot use."""
    if len(data) > MAX_FILE_BYTES:
        raise ImportFileError("The file is larger than 5 MB.")
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")) or data[:2] == b"PK":
        grid = _read_xlsx(data)
    elif name.endswith((".csv", ".txt")) or not name:
        grid = _read_csv(data)
    else:
        raise ImportFileError("Use a .csv or .xlsx file.")
    if not grid:
        raise ImportFileError("The file is empty.")

    header_at = next((i for i, cells in enumerate(grid) if any(c.strip() for c in cells)), None)
    if header_at is None:
        raise ImportFileError("The file is empty.")
    columns = [_HEADER_ALIASES.get(_norm_header(c)) for c in grid[header_at]]
    # "site" is the export's site column when the file also has a location
    # column (an exported file); on its own, people mean the location.
    site_cols = {i for i, c in enumerate(grid[header_at]) if _norm_header(c) == "site"}
    has_location = any(c == "location" for i, c in enumerate(columns) if i not in site_cols)
    for i in site_cols:
        columns[i] = "site" if has_location else "location"
    if "name" not in columns:
        raise ImportFileError("No 'name' column. Start from the template, or name the first row's columns as it does.")

    rows: list[tuple[int, dict[str, str]]] = []
    saw_sample = False
    for offset, cells in enumerate(grid[header_at + 1:], start=header_at + 2):
        if not any(c.strip() for c in cells):
            continue
        row: dict[str, str] = {}
        for col, cell in zip(columns, cells):
            if col and col not in row:
                row[col] = _unquote(cell.strip())
        if _is_sample_name(row.get("name", "")):
            # The template's marked example row: left in, it is never imported.
            saw_sample = True
            continue
        rows.append((offset, row))
        if len(rows) > MAX_ROWS:
            raise ImportFileError(f"More than {MAX_ROWS} rows. Split the file.")
    if not rows:
        if saw_sample:
            raise ImportFileError("The file has only the example row. Add your cameras below it.")
        raise ImportFileError("The file has a header but no cameras.")
    return rows


def _read_csv(data: bytes) -> list[list[str]]:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - cp1252 decodes nearly anything
        raise ImportFileError("The file is not text. Save it as CSV (UTF-8) or as .xlsx.")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return [list(r) for r in csv.reader(io.StringIO(text), dialect)]


def _read_xlsx(data: bytes) -> list[list[str]]:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise ImportFileError("Could not read the Excel file. Save it again as .xlsx.") from exc
    try:
        ws = wb.worksheets[0]
        grid: list[list[str]] = []
        for values in ws.iter_rows(values_only=True):
            grid.append([_cell_text(v) for v in values])
            if len(grid) > MAX_ROWS + 50:
                break
        return grid
    finally:
        wb.close()


def _cell_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _norm_header(text: str) -> str:
    return re.sub(r"[\s_]+", " ", (text or "").strip().lower().lstrip("﻿"))


def _unquote(value: str) -> str:
    """Undo the quote an export puts before a formula-like cell."""
    if len(value) > 1 and value[0] == "'" and value[1] in "=+-@":
        return value[1:]
    return value


# ── Checking and expanding ─────────────────────────────────────────────


@dataclass
class PlannedCamera:
    """One camera a row asks for, after expanding NVR channels."""

    row: int
    channel: int | None
    fields: dict[str, Any]
    errors: list[str] = field(default_factory=list)
    #: new, update, unchanged, duplicate, error.
    status: str = "new"
    camera_id: int | None = None
    #: The fields an update would change.
    changes: list[str] = field(default_factory=list)
    #: Not an IP camera: the app that feeds it (e.g. "sites") or "webcam",
    #: as the row's source column says. Import never makes or changes one.
    source: str | None = None
    site: str | None = None

    @property
    def key(self) -> str | None:
        url = self.fields.get("rtsp_url")
        return stream_key(url) if url else None


def parse_channels(text: str) -> list[int]:
    """'1-16' / '1,3,5-8' as a sorted list of channels; ValueError if bad."""
    out: set[int] = set()
    for part in re.split(r"[,\s;]+", text.strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            if lo < 1 or hi < lo:
                raise ValueError(f"'{part}' is not a channel range")
            out.update(range(lo, hi + 1))
        elif part.isdigit() and int(part) >= 1:
            out.add(int(part))
        else:
            raise ValueError(f"'{part}' is not a channel")
        if len(out) > MAX_CHANNELS:
            raise ValueError(f"more than {MAX_CHANNELS} channels")
    if not out:
        raise ValueError("no channel given")
    return sorted(out)


def plan_rows(rows: list[tuple[int, dict[str, str]]]) -> list[PlannedCamera]:
    """Every camera the rows ask for, each with its own errors."""
    planned: list[PlannedCamera] = []
    for row_no, raw in rows:
        planned.extend(_plan_row(row_no, raw))
        if len(planned) > MAX_CAMERAS:
            raise ImportFileError(f"The file adds more than {MAX_CAMERAS} cameras. Split it.")
    return planned


def _plan_row(row_no: int, raw: dict[str, str]) -> list[PlannedCamera]:
    source = raw.get("source", "").strip().lower()
    # A row with an address or a URL is a camera to dial, whatever its source
    # cell says: people's own files have a "source" column too ("ONVIF", a
    # brand), and an exported site camera has neither.
    dialled = raw.get("ip_address", "").strip() or raw.get("rtsp_url", "").strip()
    if source not in _IP_SOURCES and not dialled:
        return [_plan_fed_row(row_no, raw, source)]
    errors: list[str] = []
    name = raw.get("name", "").strip()
    if not name:
        errors.append("name is missing")
    elif len(name) > 100:
        errors.append("name is longer than 100 characters")

    fields: dict[str, Any] = {"name": name}
    for col, limit in (("location", 200), ("description", 2000), ("vlan", 50), ("username", 50), ("password", 255)):
        value = raw.get(col, "")
        if col not in ("password",):
            value = value.strip()
        if value:
            if len(value) > limit:
                errors.append(f"{col} is longer than {limit} characters")
            fields[col] = value

    port_text = raw.get("port", "").strip()
    port: int | None = None
    if port_text:
        if port_text.isdigit() and 1 <= int(port_text) <= 65535:
            port = int(port_text)
        else:
            errors.append(f"port '{port_text}' is not a number from 1 to 65535")

    active_text = raw.get("active", "").strip().lower()
    if active_text in _YES:
        fields["is_active"] = True
    elif active_text in _NO:
        fields["is_active"] = False
    elif active_text:
        errors.append(f"active '{raw.get('active')}' should be yes or no")

    detection_text = raw.get("detection", "").strip().lower()
    if detection_text in _YES:
        fields["detection_enabled"] = True
    elif detection_text in _NO:
        fields["detection_enabled"] = False
    elif detection_text:
        errors.append(f"detection '{raw.get('detection')}' should be yes or no")

    rtsp = raw.get("rtsp_url", "").strip()
    sub = raw.get("substream_url", "").strip()
    for label, url in (("rtsp_url", rtsp), ("substream_url", sub)):
        if url and not re.match(r"^rtsps?://", url, re.I):
            errors.append(f"{label} should start with rtsp:// or rtsps://")
        elif url and len(url) > 500:
            errors.append(f"{label} is longer than 500 characters")

    ip = raw.get("ip_address", "").strip()
    if not ip and rtsp:
        ip = (urlparse(rtsp.replace("{ch}", "1")).hostname or "")
    if not ip:
        errors.append("ip_address is missing (give it, or an rtsp_url)")
    elif not _valid_host(ip):
        errors.append(f"ip_address '{ip}' is not an address or host name")
    fields["ip_address"] = ip
    if port is None and rtsp:
        port = urlparse(rtsp.replace("{ch}", "1")).port
    # Only a port the row gives (or its URL does): a blank cell must not move
    # an existing camera to 554. A new camera gets 554 when it is created.
    if port is not None:
        fields["port"] = port

    channels_text = raw.get("channels", "").strip()
    vendor_text = raw.get("vendor", "").strip().lower()
    vendor = _VENDOR_ALIASES.get(vendor_text) if vendor_text else None
    if vendor_text and not vendor:
        errors.append(f"vendor '{raw.get('vendor')}' is not one of hikvision, uniview, dahua, cpplus")

    if not channels_text:
        if "{ch}" in rtsp or "{ch}" in sub:
            errors.append("rtsp_url has {ch} but no channels are given")
        if rtsp:
            fields["rtsp_url"] = rtsp
        if sub:
            fields["substream_url"] = sub
        return [PlannedCamera(row=row_no, channel=None, fields=fields, errors=errors,
                              status="error" if errors else "new")]

    try:
        channels = parse_channels(channels_text)
    except ValueError as exc:
        errors.append(f"channels: {exc}")
        channels = []
    if rtsp and "{ch}" not in rtsp:
        errors.append("an NVR row's rtsp_url needs {ch} where the channel goes, or leave it blank and give the vendor")
    if not rtsp and not vendor and not errors:
        errors.append("an NVR row needs a vendor (hikvision, uniview, dahua, cpplus) or an rtsp_url with {ch}")
    if errors:
        return [PlannedCamera(row=row_no, channel=None, fields=fields, errors=errors, status="error")]

    base = f"rtsp://{_url_host(ip)}:{fields.get('port', 554)}"
    main_t, sub_t = (rtsp, sub) if rtsp else (base + _VENDOR_PATHS[vendor][0], sub or base + _VENDOR_PATHS[vendor][1])
    out = []
    for ch in channels:
        f = dict(fields)
        f["name"] = f"{name} Ch {ch}"[:100]
        f["rtsp_url"] = main_t.replace("{ch}", str(ch))
        if sub_t:
            f["substream_url"] = sub_t.replace("{ch}", str(ch))
        out.append(PlannedCamera(row=row_no, channel=ch, fields=f))
    return out


def _plan_fed_row(row_no: int, raw: dict[str, str], source: str) -> PlannedCamera:
    """A row for a camera an app or a webcam feeds: nothing to dial, so no
    address is asked for. match_existing finds it or says where to add it."""
    name = raw.get("name", "").strip()
    site = raw.get("site", "").strip() or None
    fields: dict[str, Any] = {"name": name, "ip_address": ""}
    location = raw.get("location", "").strip()
    if location:
        fields["location"] = location
    p = PlannedCamera(row=row_no, channel=None, fields=fields, source=source, site=site)
    if not name:
        p.errors.append("name is missing")
        p.status = "error"
    return p


def _source_of(cam: Any) -> str:
    """The export's source cell: blank-equivalent for an IP camera."""
    if not is_publisher(cam):
        return SOURCE_IP
    return (getattr(cam, "managed_by", None) or SOURCE_WEBCAM).lower()


def _valid_host(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return bool(_HOST_RE.match(text)) and len(text) <= 45


def _url_host(host: str) -> str:
    try:
        return f"[{host}]" if ipaddress.ip_address(host).version == 6 else host
    except ValueError:
        return host


def strip_userinfo(url: str | None) -> str | None:
    """``url`` without its user:password@, the query kept (Dahua's channel
    lives in it). Unlike utils.url_redaction, which also drops the query."""
    if not url:
        return url
    try:
        p = urlparse(url)
    except ValueError:
        return url
    if not (p.username or p.password):
        return url
    host = p.hostname or ""
    netloc = f"[{host}]" if ":" in host else host
    if p.port is not None:
        netloc = f"{netloc}:{p.port}"
    return urlunparse((p.scheme, netloc, p.path, p.params, p.query, p.fragment))


def stream_key(url: str) -> str:
    """What makes two RTSP URLs the same stream: no login, scheme and host
    in lower case, the default port spelled out."""
    p = urlparse(strip_userinfo(url) or "")
    host = (p.hostname or "").lower()
    port = p.port or (322 if p.scheme.lower() == "rtsps" else 554)
    q = f"?{p.query}" if p.query else ""
    return f"{p.scheme.lower()}://{host}:{port}{p.path}{q}"


# ── Matching against the cameras already here ──────────────────────────

#: Fields a matched row can change, and how they compare with the camera.
_UPDATABLE = ("name", "location", "description", "vlan", "username", "password",
              "rtsp_url", "substream_url", "ip_address", "port", "is_active", "detection_enabled")


def match_existing(planned: list[PlannedCamera], cameras: list[Any], manageable: set[int] | None) -> None:
    """Mark each planned camera new, update, unchanged, duplicate (twice in
    the file) or error, against ``cameras`` (every non-deleted camera on
    the system), ``manageable`` the ids the importer may change (None: all).
    """
    by_url: dict[str, list[Any]] = {}
    by_ip: dict[str, list[Any]] = {}
    fed: dict[tuple[str, str], list[Any]] = {}
    for cam in cameras:
        # A webcam is not in any file (export leaves it out) and must never
        # be matched by its placeholder address and turned into an IP camera.
        # A site camera is matched only by its own rows (source and name).
        if is_publisher(cam):
            if getattr(cam, "managed_by", None):
                fed.setdefault((_source_of(cam), (cam.name or "").strip().lower()), []).append(cam)
            continue
        if cam.rtsp_url:
            by_url.setdefault(stream_key(cam.rtsp_url), []).append(cam)
        by_ip.setdefault((cam.ip_address or "").lower(), []).append(cam)

    seen: dict[str, int] = {}
    for p in planned:
        if p.status == "error":
            continue
        if p.source:
            _match_fed(p, fed)
            continue
        key = p.key or f"ip:{p.fields['ip_address'].lower()}:{p.fields['name'].lower()}"
        if key in seen:
            p.status = "duplicate"
            p.errors.append(f"the same camera as row {seen[key]}")
            continue
        seen[key] = p.row

        if p.key:
            matches = by_url.get(p.key, [])
        else:
            matches = by_ip.get(p.fields["ip_address"].lower(), [])
            if len(matches) > 1:
                p.status = "error"
                p.errors.append(f"{len(matches)} cameras already use this address; give the rtsp_url to say which")
                continue
        if not matches:
            p.status = "new"
            continue
        cam = matches[0]
        p.camera_id = cam.id
        if manageable is not None and cam.id not in manageable:
            p.status = "error"
            p.errors.append("this camera is already on the system and you may not change it")
            continue
        p.changes = _changes(p.fields, cam)
        p.status = "update" if p.changes else "unchanged"


def _match_fed(p: PlannedCamera, fed: dict[tuple[str, str], list[Any]]) -> None:
    """A webcam or app camera row: listed for reference. One already here
    is unchanged (import never edits it); any other cannot be made here."""
    matches = fed.get((p.source or "", p.fields["name"].lower()), [])
    if matches:
        p.camera_id = matches[0].id
        p.status = "unchanged"
        return
    p.status = "error"
    if p.source == SOURCE_WEBCAM:
        p.errors.append("a webcam cannot be added from a file; add it from Add Camera on the computer it is plugged into")
    else:
        where = f" ({p.site})" if p.site else ""
        p.errors.append(f"this camera comes from the {p.source} app{where}; add it there, not by import")


def _changes(fields: dict[str, Any], cam: Any) -> list[str]:
    changed = []
    for name in _UPDATABLE:
        if name not in fields:
            continue
        want = fields[name]
        have = getattr(cam, name, None)
        if name in ("rtsp_url", "substream_url"):
            if stream_key(want) != (stream_key(have) if have else None):
                changed.append(name)
        elif name == "password":
            if want and want != have:
                changed.append(name)
        elif name == "ip_address":
            if str(want).lower() != str(have or "").lower():
                changed.append(name)
        elif name == "detection_enabled":
            # NULL in the database is on (cameras from before the column).
            if want != (have is not False):
                changed.append(name)
        elif want != have:
            changed.append(name)
    return changed


def summary(planned: list[PlannedCamera]) -> dict[str, int]:
    out = {"total": len(planned), "new": 0, "update": 0, "unchanged": 0, "duplicate": 0, "error": 0}
    for p in planned:
        out[p.status] = out.get(p.status, 0) + 1
    return out


def preview_row(p: PlannedCamera) -> dict[str, Any]:
    """A planned camera as the preview shows it: never a password."""
    f = p.fields
    return {
        "row": p.row,
        "channel": p.channel,
        "status": p.status,
        "name": f.get("name"),
        "location": f.get("location"),
        "ip_address": f.get("ip_address"),
        "port": f.get("port"),
        "rtsp_url": strip_userinfo(f.get("rtsp_url")),
        "has_password": bool(f.get("password")),
        "camera_id": p.camera_id,
        "source": p.source,
        "site": p.site,
        "changes": [c for c in p.changes],
        "errors": p.errors,
    }


# ── Writing ────────────────────────────────────────────────────────────


def export_rows(cameras: list[Any], include_passwords: bool) -> list[list[Any]]:
    """One row per camera in COLUMNS order. Without passwords, logins are
    taken out of the RTSP URLs too: the stored URL carries them.

    A camera an app feeds (a remote site's camera through the Sites app) is
    listed too, so the file holds every real camera: ``source`` names the
    app, ``site`` where it is, and its address, port, login and URLs stay
    blank (it has none of its own here; the app has them). Webcams are left
    out: a laptop or USB webcam is not a site camera to keep a list of."""
    out = []
    for c in cameras:
        active = "yes" if c.is_active is not False else "no"
        detection = "yes" if getattr(c, "detection_enabled", None) is not False else "no"
        if is_publisher(c):
            if not getattr(c, "managed_by", None):
                continue  # a webcam
            out.append([
                c.name, c.location or "", "", "", "", "", "", "",
                c.description or "", c.vlan or "", active, detection, "", "",
                _source_of(c), getattr(c, "external_label", None) or "",
            ])
            continue
        rtsp = c.rtsp_url if include_passwords else strip_userinfo(c.rtsp_url)
        sub = c.substream_url if include_passwords else strip_userinfo(c.substream_url)
        out.append([
            c.name, c.location or "", c.ip_address or "", c.port or "",
            c.username or "", (c.password or "") if include_passwords else "",
            rtsp or "", sub or "", c.description or "", c.vlan or "",
            active, detection, "", "", SOURCE_IP, "",
        ])
    return out


TEMPLATE_EXAMPLES = [
    ["Gate camera", "North Zone", "192.168.1.64", "554", "admin", "", "", "", "Main gate, facing the road", "", "yes", "yes", "", "", "", ""],
    ["Front desk", "North Zone", "", "", "admin", "", "rtsp://192.168.1.65:554/Streaming/Channels/101", "", "", "", "yes", "no", "", "", "", ""],
    ["NVR South 1", "South Zone", "10.1.2.20", "554", "admin", "", "", "", "16-channel recorder: one camera per channel", "", "yes", "yes", "1-16", "hikvision", "", ""],
]


#: The one example row the template's Cameras sheet (and CSV) starts with.
#: Its name marks it: a row with this name is skipped on import, so leaving
#: it in never makes a camera; overwrite it and it is an ordinary row.
TEMPLATE_SAMPLE_NAME = "EXAMPLE – Gate camera (skipped on import)"
TEMPLATE_SAMPLE = [TEMPLATE_SAMPLE_NAME, *TEMPLATE_EXAMPLES[0][1:]]


def _is_sample_name(name: str) -> bool:
    """The example row's name, whatever became of its dash: a CSV saved in
    an old encoding (Excel's "CSV (Macintosh)") reads back with another
    character there, and the row must still not become a camera."""
    text = name.strip().lower()
    return text.startswith("example") and text.endswith("(skipped on import)")


def to_csv(rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(COLUMNS)
    for r in rows:
        w.writerow([_guard(v) for v in r])
    # A BOM, so Excel opens it as UTF-8 rather than mangling names.
    return ("﻿" + buf.getvalue()).encode("utf-8")


#: Header text in the Excel file: readable, and every one reads back as its
#: column (``_HEADER_ALIASES``), so an exported sheet imports as it is. CSV
#: keeps the plain column names.
COLUMN_LABELS = {
    "name": "Name", "location": "Location", "ip_address": "IP address", "port": "Port",
    "username": "Username", "password": "Password", "rtsp_url": "RTSP URL",
    "substream_url": "Substream URL", "description": "Description", "vlan": "VLAN",
    "active": "Active", "detection": "Detection", "channels": "Channels", "vendor": "Vendor", "source": "Source", "site": "Site",
}

#: Column widths in the Excel file, wide enough for the header and a typical value.
_WIDTHS = {"name": 30, "location": 18, "ip_address": 16, "port": 9, "username": 14, "password": 14,
           "rtsp_url": 50, "substream_url": 50, "description": 36, "vlan": 9, "active": 10, "detection": 11,
           "channels": 12, "vendor": 14, "source": 13, "site": 34}

#: Empty, bordered rows the template's Cameras sheet offers to fill.
_TEMPLATE_BLANK_ROWS = 200


def to_xlsx(rows: list[list[Any]], *, with_help: bool = False) -> bytes:
    """``rows`` as a formatted workbook: a styled header and a grid. With
    ``with_help`` (the import template) ``rows`` are examples: they go on an
    Examples sheet; the Cameras sheet holds one highlighted example row
    (``TEMPLATE_SAMPLE``, skipped on import) and empty rows to fill (with
    dropdowns for active, detection and vendor); a How to fill sheet explains each
    column."""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.datavalidation import DataValidation

    edge = Side(style="thin", color="C7CDD6")
    grid = Border(left=edge, right=edge, top=edge, bottom=edge)
    head_font = Font(bold=True, color="FFFFFF", size=11)
    head_fill = PatternFill("solid", fgColor="1F4E79")
    head_align = Alignment(horizontal="left", vertical="center", indent=1)
    body_align = Alignment(horizontal="left", vertical="center", indent=1)
    wrap_align = Alignment(horizontal="left", vertical="top", wrap_text=True, indent=1)
    example_font = Font(italic=True, color="6B7280")
    sample_font = Font(italic=True, color="7A4F01")
    sample_fill = PatternFill("solid", fgColor="FFF2CC")

    def head(sheet, value):
        cell = WriteOnlyCell(sheet, value=value)
        cell.font, cell.fill, cell.border, cell.alignment = head_font, head_fill, grid, head_align
        return cell

    def body(sheet, value, *, wrap=False, font=None):
        cell = WriteOnlyCell(sheet, value=value if value != "" else None)
        if isinstance(value, str) and value:
            # Text, always: a name starting with "=" must not become a formula.
            cell.data_type = "s"
        cell.border = grid
        cell.alignment = wrap_align if wrap else body_align
        if font is not None:
            cell.font = font
        return cell

    def sample(sheet):
        cells = [body(sheet, v, font=sample_font) for v in TEMPLATE_SAMPLE]
        for cell in cells:
            cell.fill = sample_fill
        cells[0].comment = Comment("Example row: it shows how a camera is filled in and is "
                                   "skipped on import. Add your cameras in the rows below.", "OpenNVR")
        return cells

    def table(sheet, data, *, font=None, blank_rows=0, with_sample=False):
        sheet.freeze_panes = "A3" if with_sample else "A2"
        sheet.row_dimensions[1].height = 26
        for i, col in enumerate(COLUMNS, start=1):
            sheet.column_dimensions[_col_letter(i)].width = _WIDTHS.get(col, 14)
        sheet.append([head(sheet, COLUMN_LABELS[col]) for col in COLUMNS])
        if with_sample:
            sheet.append(sample(sheet))
        for r in data:
            sheet.append([body(sheet, v, font=font) for v in r])
        for _ in range(blank_rows):
            sheet.append([body(sheet, None) for _ in COLUMNS])

    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Cameras")
    if not with_help:
        table(ws, rows)
    else:
        last = _TEMPLATE_BLANK_ROWS + 2
        for col, options in (("active", "yes,no"), ("detection", "yes,no"), ("vendor", ",".join(sorted(_VENDOR_PATHS)))):
            letter = _col_letter(COLUMNS.index(col) + 1)
            dv = DataValidation(type="list", formula1=f'"{options}"', allow_blank=True)
            dv.add(f"{letter}3:{letter}{last}")
            ws.data_validations.append(dv)
        table(ws, [], blank_rows=_TEMPLATE_BLANK_ROWS, with_sample=True)

        ex = wb.create_sheet("Examples")
        table(ex, rows, font=example_font)
        ex.append([])
        ex.append([body(ex, "Examples only: this sheet is never imported. Fill the Cameras sheet.", font=Font(bold=True))])

        hs = wb.create_sheet("How to fill")
        hs.column_dimensions["A"].width = 18
        hs.column_dimensions["B"].width = 110
        hs.row_dimensions[1].height = 26
        hs.append([head(hs, "Column"), head(hs, "What to put in it")])
        for col in COLUMNS:
            hs.append([body(hs, COLUMN_LABELS[col], font=Font(bold=True)), body(hs, COLUMN_HELP[col], wrap=True)])
        hs.append([])
        hs.append(["", body(hs, "Fill the Cameras sheet: one row per camera, or one row per NVR/DVR with Channels and Vendor. "
                                "The yellow example row under the header is skipped on import; the Examples sheet "
                                "shows more filled rows. Importing the same file again changes nothing; "
                                "a camera left out of the file is not deleted.", wrap=True)])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _col_letter(i: int) -> str:
    from openpyxl.utils import get_column_letter

    return get_column_letter(i)


def _guard(v: Any) -> Any:
    """A CSV cell a spreadsheet would run as a formula, made plain text."""
    if isinstance(v, str) and v.startswith(_FORMULA_START):
        return "'" + v
    return v
