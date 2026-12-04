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
    python tools/replay.py LOGDIR --labels labels.csv --selection selection.csv --compare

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

``--labels`` reads the reviews Entry Screening exports ("Reviews"
button: one row per reviewed screening), or the CSV the offline
labelling page exports (one row per clip:
real_screening, left_arm, right_arm, front_upper, front_legs, back_upper,
back_legs as yes / no / unsure), joined to sessions by ``--selection``
(clip -> session). Front and back are judged the way the SOP means them:
done only when BOTH halves were scanned, not done when either was not.

``--compare`` replays the same screenings under each rule in VARIANTS
and prints one table: per surface, false alarms and misses caught, and
per screening whether the verdict "complete" matches what people saw.
When the labels carry stamps (``<part>_at_s``, the moment in the clip the
hand was on that part), it also says how often the rule put the hand on
the stamped part within half a second: the check that tells whether the
upper body / legs split can be trusted, since the counts alone cannot.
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
    trace = []                      # (t, surface the hand counted towards)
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
            trace.append((t, engine._check_steps(session, sub, wrist, t, guard)))
    res = session.result()
    verdict = res["verdict"]
    if site.zone_configured and not session.in_zone:
        verdict = "dropped"         # never on the spot: not a screening
    return {"session": rec.get("session"), "camera": rec.get("camera"),
            "recorded": rec.get("verdict"), "verdict": verdict,
            "done": set(session.done), "steps": list(rules.steps),
            "flips": flips, "schema": 2 if v2 else 1, "trace": trace}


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


#: Rules --compare puts side by side: (name, settings, surfaces).
VARIANTS = [
    ("today (face, 4 surfaces)", {}, None),
    ("guard side, 4 surfaces", {"front_back": "guard_side"}, None),
    ("guard side, legs split", {"front_back": "guard_side", "split_legs": True}, None),
    ("guard side, legs split, by distance",
     {"front_back": "guard_side", "split_legs": True, "nearest_by": "distance"}, None),
    ("face, legs split, by distance",
     {"split_legs": True, "nearest_by": "distance"}, None),
]

PARTS = ("left_arm", "right_arm", "front_upper", "front_legs", "back_upper", "back_legs")

#: Seconds of video the labelling clips start before the screening does
#: (cut_clips.py), so a stamp at 7.0 s in a clip is 2.0 s into the log.
CLIP_LEAD_S = 5.0
#: How far either side of a stamp a frame may be and still count for it:
#: people press the stamp button a beat late, and frames come ~10 a second.
STAMP_WINDOW_S = 0.5


def read_labels(labels: Path, selection: Path | None = None) -> dict:
    """Labels as marks keyed by session, from either source:

    * the reviews core exports (Entry Screening, "Reviews"): a ``session``
      column, stamps already in seconds from the screening's start;
    * the offline labelling page: a ``clip`` column joined to sessions by
      ``selection``, stamps in clip seconds (CLIP_LEAD_S ahead).
    """
    session_of = {}
    if selection is not None:
        with open(selection, newline="", encoding="utf-8") as fh:
            session_of = {r["clip"].strip(): r["session"].strip()
                          for r in csv.DictReader(fh)}
    marks = {}
    with open(labels, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            clip = (row.get("clip") or "").strip().zfill(2)
            direct = bool((row.get("session") or "").strip())
            sid = row["session"].strip() if direct else session_of.get(clip)
            lead = 0.0 if direct else CLIP_LEAD_S
            got = {k: (row.get(k) or "").strip().lower() for k in ("real_screening", *PARTS)}
            if not sid or not got["real_screening"]:
                continue                      # not labelled yet
            for side in ("front", "back"):
                halves = (got[f"{side}_upper"], got[f"{side}_legs"])
                got[side] = ("no" if "no" in halves
                             else "yes" if halves == ("yes", "yes") else "unsure")
            got["clip"] = clip
            # The stamps people pressed while the hand was on a part:
            # clip seconds, turned into seconds from the screening's start.
            got["stamps"] = {}
            for part in PARTS:
                raw = (row.get(f"{part}_at_s") or "").strip()
                try:
                    got["stamps"][part] = float(raw) - lead
                except ValueError:
                    pass
            marks[sid] = got
    return marks


def judged(rows, marks, steps):
    """Per surface (false alarms, of n said scanned; caught, of n said
    skipped) and per screening (complete said / ruled), labelled rows only."""
    per = {}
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
        per[s] = (fa, fa_n, mc, mc_n)
    both = Counter()
    for r in rows:
        m = marks.get(r["session"])
        if not m or m.get("real_screening") != "yes":
            continue
        truth = [m.get(s, "") for s in steps]
        if "unsure" in truth or "" in truth:
            continue
        said = all(x == "yes" for x in truth)
        ruled = r["verdict"] == "compliant"
        both[(said, ruled)] += 1
    return per, both


def same_surface(hit, part) -> bool:
    """Whether a surface the rule credited covers a part people stamped."""
    if hit == part or hit == "body" and not part.endswith("_arm"):
        return True
    return hit in ("front", "back") and part.startswith(hit + "_")


def stamp_check(rows, marks):
    """Where the rule put the hand at the moments people stamped a part.

    Returns (right, wrong Counter of (part, credited), unattributed, n).
    "Unattributed" means no frame near the stamp counted the hand towards
    any surface: the hand was off the person, or beside them with the
    side unknown.
    """
    right = gone = n = 0
    wrong = Counter()
    for r in rows:
        m = marks.get(r["session"]) or {}
        for part, at in (m.get("stamps") or {}).items():
            if m.get(part) != "yes":
                continue                  # a stamp on a part not scanned
            n += 1
            hits = [h for t, h in r["trace"]
                    if abs(t - at) <= STAMP_WINDOW_S and h is not None]
            if not hits:
                gone += 1
            elif any(same_surface(h, part) for h in hits):
                right += 1
            else:
                wrong[(part, Counter(hits).most_common(1)[0][0])] += 1
    return right, wrong, gone, n


def compare(recs, frame, polygon, marks, base: ScanSettings):
    print(f"{len(recs)} logs; {sum(1 for r in recs if r.get('session') in marks)} labelled")
    for name, overrides, surfaces in VARIANTS:
        settings = replace(base, **overrides)
        rules = G.ScanRules({"steps": [{"name": s} for s in surfaces.split(",")]}
                            if surfaces else None)
        rows = [replay_one(rec, settings, rules,
                           G.SiteConfig({"scan_zone": {"polygon": polygon}}), frame)
                for rec in recs]
        rows = [r for r in rows if r["verdict"] != "dropped"]
        labelled = [r for r in rows if r["session"] in marks]
        steps = list(rules.steps)
        per, both = judged(labelled, marks, steps)
        n = len(rows)
        print(f"\n== {name} ==  ruled complete {sum(r['verdict'] == 'compliant' for r in rows)}/{n} of all logs")
        for s in steps:
            fa, fa_n, mc, mc_n = per[s]
            print(f"   {G.STEP_LABEL[s]:18s} false alarms {fa}/{fa_n:<3d}  skips caught "
                  + (f"{mc}/{mc_n}" if mc_n else "- (none skipped)"))
        ok = both[(True, True)] + both[(False, False)]
        tot = sum(both.values())
        print(f"   verdict: {ok}/{tot} agree · complete called incomplete {both[(True, False)]}"
              f" · skipped scan passed as complete {both[(False, True)]}")
        right, wrong, gone, n_st = stamp_check(labelled, marks)
        if n_st:
            print(f"   stamps: hand put on the stamped part {right}/{n_st}"
                  f" · on another part {sum(wrong.values())} · on none {gone}")
            for (part, got), k in wrong.most_common(4):
                print(f"      {part} stamped, credited {got}: {k}")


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
    ap.add_argument("--labels", type=Path, help="CSV exported by the labelling page")
    ap.add_argument("--selection", type=Path,
                    help="clip -> session CSV, for labels from the offline page")
    ap.add_argument("--compare", action="store_true",
                    help="replay every rule in VARIANTS side by side")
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
    if args.labels:
        marks = read_labels(args.labels, args.selection)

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
    if args.compare:
        compare(recs, frame, polygon, marks or {}, base)
        return 0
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
