# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Seabed Survey example app: a litter survey from an underwater vehicle's
camera.

Pick the vehicle's camera for this app. For each dive it lists every
litter find with its class, material, time, depth and position, counts
them per class, shows the pictures, and exports the dive as CSV.

    $ python seabed_survey.py --config config.yml report --format csv > dive.csv

How it works
------------

The app keeps no store and runs no model. Two things already happen in
OpenNVR and it reads both when asked:

* the detector on the camera records what it sees, one row per object
  it tracked (a find);
* the MAVLink bridge records where the vehicle was once a second
  (depth, heading, and position when the vehicle has one).

``nvr.vehicles.track`` gives the path, ``nvr.vehicles.findings`` gives
the finds with the nearest pose attached. The app cuts the path into
dives, puts each find in its dive, and groups the labels.

What it does not do: it does not steer the vehicle, it does not measure
the size or weight of anything, and its counts are counts of what the
detector reported. A detector trained on SeaClear's label set is what
the grouping is written for; the README says how good that detector is.

Run::

    python seabed_survey.py --config config.yml serve
    python seabed_survey.py --config config.yml report
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import logging
import signal
import sys
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from opennvr_app_sdk import Action, AppManifest, ContractApp, Param, StateView
from opennvr_app_sdk.client import OpenNVR
from opennvr_app_sdk.config import load_yaml

import survey as sv

logger = logging.getLogger("seabed-survey")

#: Poses asked for per request (core's most).
POSE_PAGE = 20_000
#: A survey reads at most this many requests of each kind per camera, so
#: a camera with a week of telemetry cannot hold a state request for
#: minutes. Reading is newest first: what is left out is the oldest.
MAX_PAGES = 8

MANIFEST = AppManifest(
    id="seabed-survey",
    name="Seabed Survey",
    version="0.1.0",
    category="analytics",
    summary=(
        "A litter survey from an underwater vehicle's camera: every find "
        "per dive with its class, picture, time, depth and position, "
        "counts per class, and a CSV to export."
    ),
    # It runs no model itself, but it has nothing to read unless the
    # camera's detector is detecting and tracking.
    requires_tasks=["object_detection", "multi_object_tracking"],
    subscribes=None,     # no stream: everything is read from core when asked
    # The detector tracks people, vehicles and pets unless told otherwise,
    # and none of the seabed model's classes are among them. Selecting a
    # camera for this app adds these to what that camera tracks; without
    # it the seabed model would detect litter and record none of it.
    tier0_labels=list(sv.SEABED_LABELS),
    params=[
        Param("lookback_hours", int, default=24, label="Look back (hours)",
              description="How far back to look for dives (1 to 168)."),
        Param("min_score", float, default=0.5, label="Lowest score to count",
              description="A find the detector scored below this is left out (0 to 1)."),
        Param("min_depth_m", float, default=0.3, label="Diving below (m)",
              description="The vehicle is on a dive while it is deeper than this."),
        Param("dive_gap_s", int, default=300, label="Same dive within (s)",
              description=("Surfacing for less than this does not end a dive; "
                           "longer starts a new one.")),
    ],
    emits=[],            # a survey; it raises no alerts
    state_schema=[
        # A log, not a metric: it is a sentence, and the catalogue draws
        # a log across the page and colours a warning.
        StateView(name="status", label="Status", kind="log", path="status", limit=1),
        StateView(name="dives", label="Dives found", kind="metric", path="dive_count"),
        StateView(name="litter", label="Litter on the latest dive", kind="metric",
                  path="latest.litter"),
        StateView(name="dive_table", label="Dives", kind="table", path="dives",
                  columns=["dive", "camera", "started", "minutes", "max_depth_m",
                           "litter", "animals", "plants", "most_found", "telemetry"],
                  description="Newest first. Times are UTC."),
        StateView(name="classes", label="Latest dive: litter per class", kind="table",
                  path="latest.classes", columns=["class", "material", "count"]),
        StateView(name="finds", label="Latest dive: litter finds", kind="table",
                  path="latest.finds",
                  columns=["time_utc", "class", "material", "score", "depth_m",
                           "lat", "lon", "event_id"],
                  description="The newest 50. The dive report action lists them all."),
        StateView(name="pictures", label="Latest dive: pictures", kind="gallery",
                  path="latest.pictures", limit=12),
        StateView(name="recent", label="Recent", kind="log", path="recent", limit=10),
    ],
    actions=[
        Action(
            "dive_report", "Dive report",
            params=[
                Param("dive", str, default="latest",
                      description="A dive id from the Dives table, or 'latest'."),
                Param("include", str, default="litter",
                      suggestions=["litter", "litter,animal,plant", "all"],
                      description=("Which finds to list: litter, animal, plant, "
                                   "unknown, vehicle, separated by commas, or 'all'.")),
            ],
            description="Every find on one dive, as a table.",
        ),
        Action(
            "export_csv", "Export dive as CSV",
            params=[
                Param("dive", str, default="latest",
                      description="A dive id from the Dives table, or 'latest'."),
                Param("include", str, default="litter",
                      suggestions=["litter", "litter,animal,plant", "all"]),
            ],
            description="The same finds as CSV text, to save as a file.",
        ),
    ],
)


# ── Config ─────────────────────────────────────────────────────────


@dataclass
class AppConfig:
    lookback_hours: int = 24
    min_score: float = 0.5
    min_depth_m: float = 0.3
    dive_gap_s: int = 300
    #: How long a survey answer is reused before core is asked again.
    refresh_s: float = 20.0

    contract_port: int | None = None
    contract_bind_host: str | None = None
    contract_host: str | None = None
    opennvr_url: str | None = None
    opennvr_token: str | None = None


def _number(raw: dict, key: str, default, kind, low, high):
    value = raw.get(key, default)
    try:
        value = kind(value)
    except (TypeError, ValueError):
        raise ValueError(f"config: '{key}' must be a number") from None
    if not low <= value <= high:
        raise ValueError(f"config: '{key}' must be between {low} and {high}")
    return value


def settings_from(raw: dict, base: AppConfig | None = None) -> dict[str, Any]:
    """The four survey settings, checked. Shared by the config file and
    by a live edit in the catalog, so both refuse the same values."""
    base = base or AppConfig()
    return {
        "lookback_hours": _number(raw, "lookback_hours", base.lookback_hours, int, 1, 168),
        "min_score": _number(raw, "min_score", base.min_score, float, 0.0, 1.0),
        "min_depth_m": _number(raw, "min_depth_m", base.min_depth_m, float, 0.0, 50.0),
        "dive_gap_s": _number(raw, "dive_gap_s", base.dive_gap_s, int, 10, 7200),
    }


def load_config(path: str) -> AppConfig:
    raw = load_yaml(path)
    opennvr_url = str(raw["opennvr_url"]).strip() if raw.get("opennvr_url") else ""
    if not opennvr_url:
        raise ValueError(
            "config: 'opennvr_url' is required: this app reads the vehicle's "
            "track and finds from OpenNVR and keeps no store of its own")
    port = raw.get("contract_port")
    return AppConfig(
        **settings_from(raw),
        refresh_s=_number(raw, "refresh_s", 20.0, float, 5.0, 600.0),
        contract_port=int(port) if port is not None else None,
        contract_bind_host=str(raw["contract_bind_host"]) if raw.get("contract_bind_host") else None,
        contract_host=str(raw["contract_host"]) if raw.get("contract_host") else None,
        opennvr_url=opennvr_url,
        opennvr_token=str(raw["opennvr_token"]) if raw.get("opennvr_token") else None,
    )


# ── Reading the survey from core ───────────────────────────────────


class StoreUnreachable(RuntimeError):
    """Core did not answer. Never the same thing as "no dives": telling
    a survey team the seabed was clean when nobody was able to look is
    the worst answer this app can give."""


@dataclass
class Survey:
    """Everything one read of core produced."""

    taken_at: datetime
    cameras: int                 # cameras picked for the app
    dives: list[sv.Dive]         # newest first
    outside: int = 0             # finds seen while the vehicle was not diving
    below_score: int = 0         # finds left out by min_score
    truncated: bool = False      # the oldest part of the window was not read


def _pages(fetch, key: str, time_key: str, start: datetime, end: datetime,
           ident) -> tuple[list[dict], bool]:
    """Read a window in parts, newest part first; rows come back oldest
    first.

    Core caps each answer and says so with ``truncated``. A cut answer
    is followed by a request for the window up to its oldest row. Rows
    are de-duplicated by ``ident`` because the row at the boundary is
    returned twice. Returns the rows and whether ``MAX_PAGES`` left the
    OLDEST part of the window unread: the newest dive is the one a
    survey team is looking at, so it is the last thing to give up.
    Raises :class:`StoreUnreachable` when core does not answer: half a
    survey presented as a whole one is worse than none.
    """
    parts: list[list[dict]] = []
    seen: set = set()
    cursor = end
    for _ in range(MAX_PAGES):
        body = fetch(start, cursor)
        if not isinstance(body, dict):
            raise StoreUnreachable("OpenNVR did not answer")
        got = body.get(key) or []
        fresh = [r for r in got if ident(r) not in seen]
        seen.update(ident(r) for r in fresh)
        parts.append(fresh)
        if not body.get("truncated"):
            break
        oldest = sv.parse_time(got[0].get(time_key)) if got else None
        if oldest is None or oldest >= cursor or not fresh or oldest <= start:
            # More rows at one instant than an answer holds: no earlier
            # end would make progress, so say the window is cut short.
            return [r for part in reversed(parts) for r in part], True
        cursor = oldest
    else:
        return [r for part in reversed(parts) for r in part], True
    return [r for part in reversed(parts) for r in part], False


def read_survey(client: OpenNVR, cfg: AppConfig, *, now: datetime | None = None) -> Survey:
    now = now or datetime.now(UTC)
    start = now - timedelta(hours=cfg.lookback_hours)
    roster = client.roster()
    if roster is None:
        raise StoreUnreachable("OpenNVR did not answer")
    out = Survey(taken_at=now, cameras=len(roster), dives=[])
    for cam in roster:
        name = cam.name or cam.handle
        poses, cut_a = _pages(
            lambda a, b, c=cam: client.vehicles.track(c, start=a, end=b, limit=POSE_PAGE,
                                                      newest=True),
            "poses", "t", start, now, lambda r: r.get("t"))
        rows, cut_b = _pages(
            lambda a, b, c=cam: client.vehicles.findings(c, start=a, end=b, newest=True),
            "findings", "seen_at", start, now, lambda r: r.get("event_id"))
        out.truncated = out.truncated or cut_a or cut_b
        finds = [f for f in map(sv.to_find, rows) if f is not None]
        kept = [f for f in finds if f.score is None or f.score >= cfg.min_score]
        out.below_score += len(finds) - len(kept)
        if poses:
            dives = sv.find_dives(cam.id, name, poses, min_depth_m=cfg.min_depth_m,
                                  gap_s=cfg.dive_gap_s)
            out.outside += sv.assign(dives, kept)
        else:
            dives = sv.dives_without_telemetry(cam.id, name, kept, gap_s=cfg.dive_gap_s)
        out.dives.extend(dives)
    out.dives.sort(key=lambda d: d.started_at, reverse=True)
    return out


def thumbnail(jpeg: bytes, width: int = 320) -> str | None:
    """A find's picture as a small data URI for the catalog's gallery."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(jpeg)) as im:
            w, h = im.size
            if w > width:
                im = im.resize((width, max(1, int(h * width / w))))
            out = io.BytesIO()
            im.convert("RGB").save(out, "JPEG", quality=70)
    except Exception:  # noqa: BLE001 - an unreadable picture is no picture
        return None
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


def parse_include(value: Any) -> list[str]:
    words = [w.strip().lower() for w in str(value or "litter").split(",") if w.strip()]
    if "all" in words:
        return list(sv.KINDS)
    plural = {"animals": "animal", "plants": "plant"}
    kinds = [plural.get(w, w) for w in words]
    bad = [k for k in kinds if k not in sv.KINDS]
    if bad or not kinds:
        raise ValueError("'include' takes litter, animal, plant, unknown, vehicle or all")
    return kinds


# ── App ────────────────────────────────────────────────────────────


class SeabedSurvey(ContractApp):
    """The operator surface: the dives, the latest dive's finds and
    pictures, and two actions. Everything is read from core when asked
    and reused for ``refresh_s``."""

    manifest = MANIFEST

    def __init__(self, config: AppConfig, client: OpenNVR | None = None) -> None:
        self._client = client
        self._survey: Survey | None = None
        self._read_at = 0.0
        self._store_ok: bool | None = None
        self._thumbs: OrderedDict[int, str | None] = OrderedDict()
        self._recent: deque[dict[str, Any]] = deque(maxlen=25)
        super().__init__(config)

    @property
    def client(self) -> OpenNVR:
        """Built on first use: an app that cannot reach core should
        still serve ``/health`` and say why."""
        if self._client is None:
            self._client = OpenNVR(self.cfg.opennvr_url, token=self.cfg.opennvr_token)
        return self._client

    # ── reading ────────────────────────────────────────────────────

    def survey(self, *, fresh: bool = False) -> Survey:
        """The current survey, re-read when older than ``refresh_s``.

        When core does not answer, the last survey is NOT thrown away:
        ``state_snapshot`` keeps showing it, marked as old. This raises
        so a report or an export, which must not hand over stale data as
        current, can refuse.
        """
        age = time.monotonic() - self._read_at
        if self._survey is not None and not fresh and age < self.cfg.refresh_s:
            return self._survey
        try:
            self._survey = read_survey(self.client, self.cfg)
        except StoreUnreachable:
            if self._store_ok is not False:
                self._note("OpenNVR did not answer", level="warning")
            self._store_ok = False
            # Do not ask again on every state poll while core is down.
            self._read_at = time.monotonic()
            raise
        self._read_at = time.monotonic()
        if self._store_ok is not True:
            self._note("reading from OpenNVR")
        self._store_ok = True
        return self._survey

    def on_config_update(self, config: dict[str, Any]) -> None:
        """Apply the four survey settings live; the next read uses them."""
        try:
            new = settings_from(config or {}, self.cfg)
        except ValueError as exc:
            self._note(f"settings not applied: {exc}", level="warning")
            return
        if any(getattr(self.cfg, k) != v for k, v in new.items()):
            for k, v in new.items():
                setattr(self.cfg, k, v)
            self._read_at = 0.0
            self._note("settings changed")

    def on_cameras_update(self, camera_ids) -> None:
        self._read_at = 0.0

    # ── contract ───────────────────────────────────────────────────

    def not_ready_reason(self) -> str | None:
        if self._store_ok is False:
            return ("OpenNVR did not answer the last read, so the survey "
                    "shown may be out of date.")
        return None

    def _status(self, s: Survey | None) -> str:
        if s is None:
            return ("OpenNVR is not answering" if self._store_ok is False
                    else "not read yet")
        if self._store_ok is False:
            return f"OpenNVR is not answering; showing the survey read at {sv.stamp(s.taken_at)} UTC"
        if not s.cameras:
            return "no camera selected: pick the vehicle's camera for this app"
        hours = self.cfg.lookback_hours
        if not s.dives:
            return f"no dives in the last {hours} h on {s.cameras} camera(s)"
        parts = [f"{len(s.dives)} dive(s) in the last {hours} h"]
        if any(not d.telemetry for d in s.dives):
            parts.append("a camera sent no telemetry, so its finds have no depth or position")
        if s.outside:
            parts.append(f"{s.outside} find(s) seen while not diving left out")
        if s.below_score:
            parts.append(f"{s.below_score} below the score floor left out")
        if s.truncated:
            parts.append("more data than one read takes: the oldest part of the "
                         "look-back is left out")
        return "; ".join(parts)

    def _pictures(self, dive: sv.Dive, limit: int = 12) -> list[dict[str, Any]]:
        out = []
        newest = sorted((f for f in dive.of_kind("litter") if f.has_evidence),
                        key=lambda f: f.seen_at, reverse=True)[:limit]
        for f in newest:
            if f.event_id not in self._thumbs:
                jpeg = self.client.timeline.evidence(f.event_id)
                if jpeg is None:
                    continue     # could not be read now; ask again next time
                self._thumbs[f.event_id] = thumbnail(jpeg)
                while len(self._thumbs) > 64:
                    self._thumbs.popitem(last=False)
            image = self._thumbs.get(f.event_id)
            if image:
                depth = "" if f.depth_m is None else f" at {f.depth_m:.1f} m"
                out.append({"image": image, "label": f"{f.label}{depth}",
                            "time": f.seen_at.isoformat(timespec="seconds")})
        return out

    def state_snapshot(self) -> dict[str, Any]:
        try:
            s = self.survey()
        except StoreUnreachable:
            s = self._survey
        latest: dict[str, Any] = {"litter": None, "classes": [], "finds": [], "pictures": []}
        if s and s.dives:
            d = s.dives[0]
            rows = sv.report_rows(d)
            latest = {
                "dive": d.id,
                "litter": len(rows),
                "classes": [{"class": label, "material": sv.classify(label).material,
                             "count": n} for label, n in d.counts().items()],
                "finds": rows[::-1][:50],
                "pictures": self._pictures(d),
            }
        warn = self._store_ok is False or bool(s and s.truncated)
        return {
            "status": [{"message": self._status(s),
                        "level": "warning" if warn else "info",
                        "time": (s.taken_at if s else datetime.now(UTC)).isoformat(
                            timespec="seconds")}],
            "dive_count": len(s.dives) if s else None,
            "dives": [sv.dive_summary(d) for d in (s.dives if s else [])],
            "latest": latest,
            "recent": list(self._recent),
        }

    def _dive(self, s: Survey, wanted: Any) -> sv.Dive:
        key = str(wanted or "latest").strip()
        if not s.dives:
            raise ValueError(f"no dives in the last {self.cfg.lookback_hours} h")
        if key.lower() == "latest":
            return s.dives[0]
        match = next((d for d in s.dives if d.id == key), None)
        if match is None:
            raise ValueError(f"no dive '{key}'; the Dives table lists the ids")
        return match

    def on_action(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        if name not in ("dive_report", "export_csv"):
            raise KeyError(name)
        kinds = parse_include(params.get("include"))
        try:
            s = self.survey(fresh=True)     # never a report from a stale survey
        except StoreUnreachable:
            # A ValueError because that is the one error whose words the
            # contract server passes on; anything else reaches the
            # operator as "internal error", which says nothing they can
            # act on.
            raise ValueError("OpenNVR did not answer, so the report could not be "
                             "built. Try again when it is reachable.") from None
        dive = self._dive(s, params.get("dive"))
        rows = sv.report_rows(dive, kinds)
        self._note(f"{'report' if name == 'dive_report' else 'CSV'}: {dive.id}, {len(rows)} find(s)")
        if name == "export_csv":
            return {"filename": f"seabed-survey-{dive.id}.csv", "rows": len(rows),
                    "csv": sv.to_csv(rows)}
        return {"dive": sv.dive_summary(dive), "by_material": dive.by_material(),
                "results": rows}

    def _note(self, message: str, level: str = "info") -> None:
        self._recent.append({"message": message, "level": level,
                             "time": datetime.now(UTC).isoformat(timespec="seconds")})


# ── CLI ────────────────────────────────────────────────────────────


def format_report(s: Survey, dive: sv.Dive, rows: list[dict[str, Any]]) -> str:
    d = sv.dive_summary(dive)
    depth = "no depth" if d["max_depth_m"] is None else f"deepest {d['max_depth_m']} m"
    lines = [f"Dive {d['dive']} on {d['camera']}: started {d['started']} UTC, "
             f"{d['minutes']} min, {depth}",
             f"{d['litter']} litter find(s), {d['animals']} animal(s), {d['plants']} plant(s)"]
    for label, n in dive.counts().items():
        lines.append(f"  {n:4d}  {label}")
    for r in rows:
        where = "" if r["depth_m"] is None else f"  {r['depth_m']} m"
        if r["lat"] is not None and r["lon"] is not None:
            where += f"  {r['lat']:.6f},{r['lon']:.6f}"
        lines.append(f"  {r['time_utc']}  {r['class']}{where}  event #{r['event_id']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="seabed-survey",
        description="A litter survey from an underwater vehicle's camera.")
    parser.add_argument("--config", required=True, help="Path to config.yml")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="Serve the app contract (manifest, state, actions).")
    p_report = sub.add_parser("report", help="Print one dive's finds.")
    p_report.add_argument("--dive", default="latest", help="A dive id, or 'latest'.")
    p_report.add_argument("--include", default="litter",
                          help="litter, animal, plant, unknown, vehicle (commas) or all.")
    p_report.add_argument("--format", default="text", choices=["text", "csv"])

    args = parser.parse_args(argv)
    logging.basicConfig(level=args.log_level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        config = load_config(args.config)
    except (ValueError, OSError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    if args.command == "report":
        app = SeabedSurvey(config)
        try:
            kinds = parse_include(args.include)
            s = app.survey(fresh=True)
            dive = app._dive(s, args.dive)
        except StoreUnreachable as exc:
            # Exit 3, not an empty report: a script must be able to tell
            # "nothing found" from "nobody could look".
            print(f"survey unavailable: {exc}", file=sys.stderr)
            return 3
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        rows = sv.report_rows(dive, kinds)
        print(sv.to_csv(rows) if args.format == "csv" else format_report(s, dive, rows),
              end="" if args.format == "csv" else "\n")
        return 0

    app = SeabedSurvey(config)
    loop = asyncio.new_event_loop()

    def _handle_signal(_signum, _frame):
        logger.info("signal received, stopping")
        loop.call_soon_threadsafe(app.stop)

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    try:
        loop.run_until_complete(app.run())
    finally:
        loop.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
