// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// Stored detection frames: parsing the server's answer and picking what
// is on screen at an instant. Pure, so node's test runner can load it
// (lib/recordedDetections does the fetching and the timing).

import type { OverlayTrack } from './detectionFeed'

export interface RecordedFrame {
  /** Capture time, epoch ms. */
  t: number
  source: string
  calibrating: boolean
  tracks: OverlayTrack[]
}

/** A frame stays current this long after its capture time. Tier-0 sends
 *  frames only while something is detected, at its detect rate (2–5 fps),
 *  so a longer gap means nothing was there. */
export const HOLD_MS = 1_000

/** The frame each source shows at `t`: the latest one captured at or
 *  before `t`, if no older than `holdMs`. `frames` sorted by `t`. */
export function framesAt(frames: RecordedFrame[], t: number, holdMs = HOLD_MS): Map<string, RecordedFrame> {
  const out = new Map<string, RecordedFrame>()
  // Binary search for the first frame after t.
  let lo = 0, hi = frames.length
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (frames[mid].t <= t) lo = mid + 1
    else hi = mid
  }
  for (let i = lo - 1; i >= 0; i--) {
    const f = frames[i]
    if (t - f.t > holdMs) break
    if (!out.has(f.source)) out.set(f.source, f)
  }
  return out
}

/** `GET /recordings/tracks/{id}` → frames sorted by time. Malformed
 *  frames and boxes are dropped, not drawn. */
export function parseFrames(data: unknown): RecordedFrame[] {
  const raw = Array.isArray((data as { frames?: unknown })?.frames) ? (data as { frames: any[] }).frames : []
  const out: RecordedFrame[] = []
  for (const f of raw) {
    const t = Number(f?.t)
    if (!Number.isFinite(t) || !Array.isArray(f?.tracks)) continue
    const tracks: OverlayTrack[] = []
    for (const k of f.tracks) {
      const b = k?.box
      if (!Array.isArray(b) || b.length !== 4 || !b.every((v: unknown) => typeof v === 'number' && Number.isFinite(v))) continue
      tracks.push({
        id: k.id ?? null,
        label: String(k.label ?? 'object'),
        score: typeof k.score === 'number' ? k.score : null,
        box: [b[0], b[1], b[2], b[3]],
        stationary: !!k.stationary,
        track: k.track ?? null,
        layer: k.layer ?? null,
      })
    }
    out.push({ t, source: String(f.source || 'tier0'), calibrating: !!f.calibrating, tracks })
  }
  out.sort((a, b) => a.t - b.t)
  return out
}
