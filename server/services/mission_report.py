# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""A vehicle's mission report as one self-contained HTML page.

What a drone or ROV did and what its camera found, for someone who was
not watching: the numbers (time, distance, highest, deepest), a drawing
of the track with each finding marked where it was seen, and a table of
the findings with their pictures.

Self-contained on purpose: the pictures are embedded and the drawing is
inline SVG on a local metric grid, with no map tiles and no scripts, so
the page opens offline, can be saved, mailed or printed, and leaks
nothing to a tile server. Every value from the data is escaped.
"""
from __future__ import annotations

import base64
import html
import math
from datetime import datetime
from typing import Any

W, H, PAD = 640, 420, 36
#: Finding colours by label; never green or red, which mark start and end.
_COLOURS = ["#1971c2", "#e67700", "#9c36b5", "#0c8599", "#5f3dc4", "#364fc7", "#495057"]


def _e(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _time(iso: str | None) -> str:
    if not iso:
        return "—"
    return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M:%S UTC")


def _metres(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """lat/lon to metres east/north of the first point (equirectangular:
    within a few kilometres, off by well under a metre)."""
    lat0, lon0 = points[0]
    k = math.cos(math.radians(lat0))
    return [((lon - lon0) * 111_320 * k, (lat - lat0) * 110_574) for lat, lon in points]


def nice_length(target: float) -> float:
    """The largest 1, 2 or 5 x 10^n metres not above ``target``: a scale
    bar of a quarter of the drawing reads at a glance."""
    if target <= 1:
        return 1.0
    p = 10 ** math.floor(math.log10(target))
    return max(m * p for m in (1, 2, 5) if m * p <= target)


def label_colour(label: str | None) -> str:
    return _COLOURS[sum(map(ord, label or "")) % len(_COLOURS)]


def track_svg(track: list[dict], findings: list[dict]) -> str:
    """The track from above, start to end, findings numbered where seen;
    with north up and a scale bar. Empty string without a position fix."""
    fixed = [(p["lat"], p["lon"]) for p in track if p.get("lat") is not None]
    placed = [(i, f) for i, f in enumerate(findings, 1)
              if (f.get("where") or {}).get("lat") is not None]
    if not fixed:
        return ""
    xy = _metres(fixed + [(f["where"]["lat"], f["where"]["lon"]) for _, f in placed])
    xs, ys = [p[0] for p in xy], [p[1] for p in xy]
    xspan, yspan = max(max(xs) - min(xs), 20.0), max(max(ys) - min(ys), 20.0)
    scale = min((W - 2 * PAD) / xspan, (H - 2 * PAD) / yspan)    # metres keep their shape
    span = max(xspan, yspan)
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2

    def at(x: float, y: float) -> tuple[float, float]:
        return round(W / 2 + (x - cx) * scale, 1), round(H / 2 - (y - cy) * scale, 1)

    path = " ".join(f"{a},{b}" for a, b in (at(x, y) for x, y in xy[:len(fixed)]))
    sx, sy = at(*xy[0])
    ex, ey = at(*xy[len(fixed) - 1])
    marks = []
    for (n, f), (x, y) in zip(placed, xy[len(fixed):], strict=True):
        px, py = at(x, y)
        colour = label_colour(f.get("label"))
        marks.append(f'<circle cx="{px}" cy="{py}" r="9" fill="{colour}"/>'
                     f'<text x="{px}" y="{py + 4}" class="n">{n}</text>')
    bar = nice_length(span / 4)
    bar_px = bar * scale
    return f"""<svg viewBox="0 0 {W} {H}" role="img" aria-label="Track and findings">
<rect width="{W}" height="{H}" class="bg"/>
<polyline points="{path}" class="track"/>
{''.join(marks)}
<circle cx="{sx}" cy="{sy}" r="11" class="start"/><circle cx="{ex}" cy="{ey}" r="6" class="end"/>
<text x="{W - 24}" y="26" class="north">N ↑</text>
<line x1="{PAD}" y1="{H - 18}" x2="{PAD + bar_px:.1f}" y2="{H - 18}" class="bar"/>
<text x="{PAD}" y="{H - 24}" class="lbl">{bar:g} m</text>
</svg>"""


def depth_svg(track: list[dict]) -> str:
    """Depth over time, for a vehicle under water (no position fix there)."""
    pts = [(datetime.fromisoformat(p["t"]).timestamp(), p["depth_m"]) for p in track
           if p.get("depth_m") is not None]
    if len(pts) < 2:
        return ""
    t0, t1 = pts[0][0], pts[-1][0]
    dmax = max(max(d for _, d in pts), 1.0)
    line = " ".join(f"{PAD + (t - t0) / max(t1 - t0, 1) * (W - 2 * PAD):.1f},"
                    f"{PAD + d / dmax * (H - 2 * PAD):.1f}" for t, d in pts)
    return f"""<svg viewBox="0 0 {W} {H}" role="img" aria-label="Depth over time">
<rect width="{W}" height="{H}" class="bg"/>
<polyline points="{line}" class="track"/>
<text x="{PAD}" y="{PAD - 10}" class="lbl">surface</text>
<text x="{PAD}" y="{H - 10}" class="lbl">{dmax:.1f} m deep</text>
</svg>"""


def render_html(report: dict, images: dict[int, bytes] | None = None) -> str:
    """The page. ``images`` maps event id to its evidence JPEG (embedded);
    a finding without one shows no picture."""
    images = images or {}
    s, f = report["summary"], report["findings"]
    title = f"{report.get('vehicle') or 'Vehicle'}: {'flight' if report['flight'] else 'window'}"
    drawing = track_svg(report["track"], f["findings"]) or depth_svg(report["track"]) or (
        "<p class='muted'>No position fix and no depth in this window.</p>")
    stats = [("Start", _time(s["started_at"])), ("End", _time(s["ended_at"])),
             ("Duration", f"{s['duration_s'] / 60:.1f} min"),
             ("Distance", f"{s['distance_m']:.0f} m"),
             ("Highest", "—" if s["max_rel_alt_m"] is None else f"{s['max_rel_alt_m']:.1f} m"),
             ("Deepest", "—" if s["max_depth_m"] is None else f"{s['max_depth_m']:.1f} m"),
             ("Findings", f"{f['count']} ({f['geotagged']} placed)")]
    labels = ", ".join(
        f'<span class="key"><span class="dot" style="background:{label_colour(k)}"></span>'
        f'{_e(k)} {v}</span>'
        for k, v in sorted(f["labels"].items())) or "none"
    rows = []
    for n, x in enumerate(f["findings"], 1):
        w = x.get("where") or {}
        where = (f"{w['lat']:.6f}, {w['lon']:.6f}" if w.get("lat") is not None else
                 (f"depth {w['depth_m']:.1f} m" if w.get("depth_m") is not None else "not placed"))
        alt = "" if w.get("rel_alt_m") is None else f"{w['rel_alt_m']:.1f} m"
        img = images.get(x["event_id"])
        pic = (f'<img src="data:image/jpeg;base64,{base64.b64encode(img).decode()}" alt="">'
               if img else "")
        rows.append(f"<tr><td>{n}</td><td>{pic}</td><td>{_e(x['label'])}"
                    f"{' · ' + _e(x['plate_text']) if x.get('plate_text') else ''}</td>"
                    f"<td>{_e(_time(x['seen_at']))}</td><td>{_e(where)}</td><td>{_e(alt)}</td></tr>")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)}</title>
<style>
body{{font:15px/1.45 system-ui,sans-serif;margin:24px auto;max-width:900px;padding:0 16px;color:#1b1b1b;background:#fff}}
h1{{font-size:22px;margin:0 0 4px}} .muted{{color:#666}}
dl{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px 16px;margin:16px 0}}
dt{{color:#666;font-size:12px;text-transform:uppercase}} dd{{margin:0;font-weight:600}}
svg{{width:100%;height:auto;border:1px solid #ddd;border-radius:6px}}
.bg{{fill:#f6f7f9}} .track{{fill:none;stroke:#343a40;stroke-width:2}}
.start{{fill:none;stroke:#2f9e44;stroke-width:4}} .end{{fill:#c92a2a;stroke:#fff;stroke-width:2}} .bar{{stroke:#343a40;stroke-width:3}}
.n{{fill:#fff;font:bold 11px system-ui;text-anchor:middle}} .lbl,.north{{font:12px system-ui;fill:#343a40}}
table{{border-collapse:collapse;width:100%;margin-top:16px}} td,th{{border-bottom:1px solid #eee;padding:6px;text-align:left;vertical-align:top}}
img{{max-width:140px;max-height:100px;border-radius:4px}}
.key{{white-space:nowrap}} .dot{{display:inline-block;width:10px;height:10px;border-radius:50%;margin:0 4px 0 6px}}
@media print{{body{{margin:0}}}}
</style></head><body>
<h1>{_e(title)}</h1>
<p class="muted">{_e(report.get('kind') or 'vehicle')} · camera {_e(report['camera_id'])} · OpenNVR mission report</p>
<dl>{''.join(f'<div><dt>{_e(k)}</dt><dd>{_e(v)}</dd></div>' for k, v in stats)}</dl>
{drawing}
<p class="muted">Green ring: start. Red dot: end. Numbers: findings, where they were seen (the nearest
position within a few seconds). Found: {labels}.</p>
<table><thead><tr><th>#</th><th></th><th>What</th><th>Seen</th><th>Where</th><th>Height</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan="6" class="muted">Nothing detected.</td></tr>'}</tbody></table>
</body></html>"""
