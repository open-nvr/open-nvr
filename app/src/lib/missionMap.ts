/**
 * Copyright (c) 2026 OpenNVR
 * This file is part of OpenNVR.
 *
 * OpenNVR is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * OpenNVR is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.
 */

// The live mission drawing's arithmetic: positions to metres, metres to the
// drawing, and the scale bar. The same rules as the mission report's
// drawing (server/services/mission_report.py), so the live view and the
// report afterwards look alike: north up, metres keep their shape, at
// least 20 m across, a scale bar of a 1, 2 or 5 a quarter of the width.
// No map tiles: the page works on a site with no internet.

export type LatLon = { lat: number; lon: number }
export type XY = { x: number; y: number }

/** Metres east and north of ``origin`` (equirectangular: within a few
 *  kilometres, off by well under a metre). */
export function toMetres(p: LatLon, origin: LatLon): XY {
  const k = Math.cos((origin.lat * Math.PI) / 180)
  return { x: (p.lon - origin.lon) * 111_320 * k, y: (p.lat - origin.lat) * 110_574 }
}

export type Frame = {
  /** Metres to drawing units: x right, y down. */
  at: (m: XY) => XY
  /** Drawing units per metre. */
  scale: number
  /** Metres across the wider side. */
  span: number
}

/** Fit every point into a ``width`` x ``height`` drawing with ``pad``
 *  around it, north up and without distorting distances. */
export function fit(points: XY[], width: number, height: number, pad: number, minSpan = 20): Frame {
  const xs = points.map((p) => p.x)
  const ys = points.map((p) => p.y)
  const [x0, x1] = points.length ? [Math.min(...xs), Math.max(...xs)] : [0, 0]
  const [y0, y1] = points.length ? [Math.min(...ys), Math.max(...ys)] : [0, 0]
  const xspan = Math.max(x1 - x0, minSpan)
  const yspan = Math.max(y1 - y0, minSpan)
  const scale = Math.min((width - 2 * pad) / xspan, (height - 2 * pad) / yspan)
  const cx = (x0 + x1) / 2
  const cy = (y0 + y1) / 2
  return {
    at: (m) => ({ x: width / 2 + (m.x - cx) * scale, y: height / 2 - (m.y - cy) * scale }),
    scale,
    span: Math.max(xspan, yspan),
  }
}

/** The largest 1, 2 or 5 x 10^n metres not above ``target``. */
export function niceLength(target: number): number {
  if (target <= 1) return 1
  const p = 10 ** Math.floor(Math.log10(target))
  return Math.max(...[1, 2, 5].map((m) => m * p).filter((v) => v <= target))
}

// The report's list, in its order (mission_report._COLOURS).
const COLOURS = ['#1971c2', '#e67700', '#9c36b5', '#0c8599', '#5f3dc4', '#364fc7', '#495057']

/** One colour per label, the same one the report gives it. */
export function labelColour(label: string | null | undefined): string {
  let sum = 0
  for (const ch of label ?? '') sum += ch.codePointAt(0) ?? 0
  return COLOURS[sum % COLOURS.length]
}

/** Seconds since ``iso`` (a pose's time), or null when there is none. */
export function ageSeconds(iso: string | null | undefined, now: number): number | null {
  if (!iso) return null
  const t = Date.parse(iso)
  return Number.isNaN(t) ? null : Math.max(0, (now - t) / 1000)
}

/** The current flight: the poses since the vehicle was last armed, or the
 *  whole window when it never was. A drone that landed keeps showing its
 *  last flight until it arms again. */
export function lastFlight<T extends { armed?: boolean | null }>(poses: T[]): T[] {
  let start = -1
  for (let i = poses.length - 1; i >= 0; i--) {
    if (poses[i].armed && (i === 0 || !poses[i - 1].armed)) { start = i; break }
  }
  return start < 0 ? poses : poses.slice(start)
}
