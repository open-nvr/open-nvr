# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Re-grade stored screenings under different settings.

Every screening leaves a session log (per-frame keypoints) in the app's
volume. This runs those frames back through the real surface rules
(``ScanEngine._check_steps``) with whatever settings you give it, so a
change can be judged on a site's own screenings before it goes near
the site.

    python tools/replay.py LOGDIR                       # today's settings
    python tools/replay.py LOGDIR --set arm_width=1.5
    python tools/replay.py LOGDIR --sweep arm_width=0.55,1.0,1.5,2.0
    python tools/replay.py LOGDIR --surfaces left_arm,right_arm,body
    python tools/replay.py LOGDIR --set arm_width=1.5 --marks judged.csv
    python tools/replay.py LOGDIR --camera cam6 --zone 0.55,0.55:0.70,0.55:0.70,0.72:0.55,0.72

What it can and cannot replay:

* Surface credit (widths, steady scale, facing hold, body) works on
  every log.
* Logs before schema 2 hold only the wrist the app chose, not the
  guard's body. On those, "the detector hand" cannot be re-chosen, and
  whether the hand was ON the person is approximated by distance alone
  (the app also requires the arm to point at them).
* Who the guard is and where a screening starts and ends are taken as
  recorded; this replays what was credited within each screening.
* ``--zone`` (fractions of the frame, as the catalog's editor saves them)
  drops a screening whose person never stood in it, as the app does.
  The logs do not record the frame size: give ``--frame`` (default
  640x524, what the client cameras decode to at frame_width 640).

``--marks`` is a CSV of people's judgements: a ``session`` column and one
column per surface (left_arm, right_arm, front, back, body) holding
yes / no / unsure. With it the report gives, per surface:

  false alarms   of surfaces people say WERE scanned, the share called missed
  misses caught  of surfaces people say were NOT scanned, the share flagged

Plain agreement is not reported: it rewards crediting everything.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from guard_scan import core as G  # noqa: E402
from guard_scan.settings import ScanSettings  # noqa: E402

MIN_CONF = 0.35          # what the app hands Body (guard_scan_compliance._bodies_from)


def load(path: Path) -> dict:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def logs_in(folder: Path):
    for p in sorted(folder.iterdir()):
        if p.name.endswith((".json", ".json.gz")):
            try:
                yield p, load(p)
            except (OSError, ValueError) as exc:
                print(f"skip {p.name}: {exc}", file=sys.stderr)


def body(track_id, kps) -> G.Body:
    arr = np.asarray(kps, dtype=np.float32)
    xs, ys = arr[:, 0], arr[:, 1]
    return G.Body(track_id, (float(xs.min()), float(ys.min()),
                             float(xs.max()), float(ys.max())), arr, MIN_CONF)


def replay_one(rec: dict, settings: ScanSettings, rules: G.ScanRules,
               site: G.SiteConfig | None = None, frame=(640, 524)) -> dict:
    """One screening under `settings`: what would have been credited."""
    site = site or G.SiteConfig()
    site.zone = site.zone_for(*frame)
    engine = G.ScanEngine(settings, site=site, rules=rules,
                          camera=rec.get("camera", "cam"))
    session = G.ScanSession(rec.get("subject_track", 0), 0.0, rules)
    flips, last_facing = 0, None
    v2 = int(rec.get("schema", 1)) >= 2
    for f in rec.get("keypoints") or []:
        t = float(f["t"])
        sub = body(2, f["subject"])
        if site.in_scan_zone(sub):
            session.in_zone = True
        session.scales.append(sub.scale)
        engine._update_facing(session, sub, t)
        if last_facing is not None and session.facing != last_facing:
            flips += 1
        last_facing = session.facing

        guard = body(1, f["guard"]) if v2 and f.get("guard") else None
        wrist = None
        if guard is not None and getattr(settings, "hand_hold_s", 0) > 0:
            held = engine._held_hand(guard, t)
            wrist = held[1] if held else None
        if wrist is None and f.get("guard_wrist"):
            wrist = tuple(f["guard_wrist"])
        if wrist is None:
            continue
        near = G._dist(wrist, sub.torso) < sub.scale * settings.reach_dist
        if guard is not None:
            near = near and G._points_at(guard, wrist, sub, settings.reach_cos)
        if near:
            engine._check_steps(session, sub, wrist, t)
    res = session.result()
    verdict = res["verdict"]
    if site.zone_configured and not session.in_zone:
        verdict = "dropped"         # never on the spot: not a screening
    return {"session": rec.get("session"), "camera": rec.get("camera"),
            "recorded": rec.get("verdict"), "verdict": verdict,
            "done": set(session.done), "steps": list(rules.steps),
            "flips": flips, "schema": 2 if v2 else 1}


def parse_kv(items):
    out = {}
    for item in items or []:
        k, _, v = item.partition("=")
        out[k.strip()] = v.strip()
    return out


def typed(settings: ScanSettings, key: str, raw: str):
    current = getattr(settings, key)
    if isinstance(current, bool):
        return raw.lower() in ("1", "true", "yes", "on")
    if isinstance(current, int) and not isinstance(current, bool):
        return int(raw)
    if isinstance(current, float):
        return float(raw)
    return raw


def read_marks(path: Path) -> dict:
    marks = {}
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            sid = (row.get("session") or "").strip()
            if sid:
                marks[sid] = {k: (v or "").strip().lower()
                              for k, v in row.items() if k != "session"}
    return marks


def report(rows, marks=None, title=""):
    if title:
        print(f"\n== {title} ==")
    by_cam = defaultdict(list)
    for r in rows:
        by_cam[r["camera"]].append(r)
    steps = rows[0]["steps"] if rows else []
    for cam, rs in sorted(by_cam.items()):
        n = len(rs)
        verdicts = Counter(r["verdict"] for r in rs)
        credit = {s: sum(s in r["done"] for r in rs) for s in steps}
        same = sum(r["verdict"] == r["recorded"] for r in rs)
        print(f"{cam}: {n} screenings  verdicts {dict(verdicts)}")
        print("   credited: " + "  ".join(
            f"{G.STEP_LABEL[s]} {credit[s]}/{n} ({100 * credit[s] / n:.0f}%)"
            for s in steps))
        print(f"   facing flips per screening: median "
              f"{statistics.median(r['flips'] for r in rs):.0f}"
              f"   same verdict as recorded: {same}/{n}"
              f"   schema-1 logs: {sum(r['schema'] == 1 for r in rs)}")
    if not marks:
        return
    print("against people's judgements:")
    for s in steps:
        fa_n = fa = mc_n = mc = 0
        for r in rows:
            m = (marks.get(r["session"]) or {}).get(s, "")
            if m == "yes":
                fa_n += 1
                fa += s not in r["done"]
            elif m == "no":
                mc_n += 1
                mc += s not in r["done"]
        fa_txt = f"{fa}/{fa_n}" if fa_n else "-"
        mc_txt = f"{mc}/{mc_n}" if mc_n else "- (no real misses judged)"
        print(f"   {G.STEP_LABEL[s]:9s} false alarms {fa_txt:8s} misses caught {mc_txt}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("logdir", type=Path)
    ap.add_argument("--set", action="append", metavar="KEY=VALUE",
                    help="a ScanSettings field, e.g. arm_width=1.5")
    ap.add_argument("--sweep", metavar="KEY=V1,V2,...",
                    help="replay once per value of one setting")
    ap.add_argument("--surfaces", help="e.g. left_arm,right_arm,body")
    ap.add_argument("--camera", help="only this camera handle, e.g. cam4")
    ap.add_argument("--marks", type=Path, help="CSV of people's judgements")
    ap.add_argument("--zone", help="scan zone as x,y:x,y:... fractions")
    ap.add_argument("--frame", default="640x524", help="WxH the app decoded at")
    args = ap.parse_args(argv)

    base = ScanSettings()
    for k, v in parse_kv(args.set).items():
        if not hasattr(base, k):
            ap.error(f"unknown setting {k}")
        base = replace(base, **{k: typed(base, k, v)})
    rules_data = None
    if args.surfaces:
        rules_data = {"steps": [{"name": s.strip()}
                                for s in args.surfaces.split(",") if s.strip()]}

    recs = [rec for _p, rec in logs_in(args.logdir)
            if not args.camera or rec.get("camera") == args.camera]
    if not recs:
        print("no session logs found", file=sys.stderr)
        return 1
    marks = read_marks(args.marks) if args.marks else None

    runs = [("", base)]
    if args.sweep:
        key, _, values = args.sweep.partition("=")
        if not hasattr(base, key):
            ap.error(f"unknown setting {key}")
        runs = [(f"{key}={v}", replace(base, **{key: typed(base, key, v)}))
                for v in values.split(",")]
    frame = tuple(int(v) for v in args.frame.lower().split("x"))
    polygon = ([[float(c) for c in pt.split(",")] for pt in args.zone.split(":")]
               if args.zone else [])
    for title, settings in runs:
        rules = G.ScanRules(rules_data)
        rows = [replay_one(rec, settings, rules,
                           G.SiteConfig({"scan_zone": {"polygon": polygon}}),
                           frame)
                for rec in recs]
        kept = [r for r in rows if r["verdict"] != "dropped"]
        if len(kept) != len(rows):
            print(f"{len(rows) - len(kept)} screening(s) dropped: the person "
                  "never stood in the zone")
        report(kept, marks, title)
    return 0


if __name__ == "__main__":
    sys.exit(main())
