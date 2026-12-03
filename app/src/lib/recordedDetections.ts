// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// Detection boxes for RECORDED video: the frames core kept while the
// camera was live (server services/track_history), replayed at the
// position the video is showing.
//
// It is a DetectionFeed, so the live overlay draws it unchanged —
// smoothing, fades, labels, layers. What differs is the clock: a live
// frame is "now" when it arrives; a recorded frame is due when the
// video's wall-clock position reaches its capture time. So instead of
// pushing frames as they come, this polls the player's position a dozen
// times a second and hands the overlay the frame each source had at that
// instant. While paused it keeps handing the same frame, so the boxes
// stay up; a seek simply lands on another frame.
//
// Frames are fetched a minute at a time around the position (the minute
// after is prefetched) and minutes far from it are dropped, so a long
// session holds a few minutes of boxes, not the day.

import { apiService } from './apiService'
import type { DetectionFeed, OverlayFrame, OverlayTrack } from './detectionFeed'
import { framesAt, HOLD_MS, parseFrames, type RecordedFrame } from './recordedFrames'

export const CHUNK_MS = 60_000
/** How often the position is read. */
const TICK_MS = 80
/** Re-hand an unchanged frame this often, so the overlay's stale timer
 *  (set below this feed's hold) does not retire boxes while paused. */
const REFRESH_MS = 200
/** Chunks kept around the position. */
const KEEP_CHUNKS = 3
/** A chunk fetched while its minute was still being recorded is fetched
 *  again after this long (the server writes boxes every couple of seconds). */
const OPEN_CHUNK_REFETCH_MS = 15_000
const ERROR_RETRY_MS = 10_000

interface Chunk {
  state: 'loading' | 'ok' | 'error'
  frames: RecordedFrame[]
  fetchedAt: number
  abort?: AbortController
}

/**
 * A feed that replays a camera's stored boxes at `getWallMs()` — the
 * wall-clock instant the player is showing, or null when it shows no
 * footage (gap, loading, live edge), which clears the boxes.
 */
export function recordedDetectionFeed(getWallMs: () => number | null): DetectionFeed {
  return (cameraId, fn) => {
    const chunks = new Map<number, Chunk>()
    const lastHanded = new Map<string, { t: number; at: number }>()
    let closed = false

    const load = (start: number) => {
      const prev = chunks.get(start)
      prev?.abort?.abort()
      const abort = new AbortController()
      const chunk: Chunk = { state: 'loading', frames: prev?.frames ?? [], fetchedAt: Date.now(), abort }
      chunks.set(start, chunk)
      apiService
        .getRecordedTracks(
          cameraId,
          { start: new Date(start).toISOString(), end: new Date(start + CHUNK_MS).toISOString() },
          abort.signal,
        )
        .then((res: any) => {
          if (closed || chunks.get(start) !== chunk) return
          chunk.frames = parseFrames(res?.data)
          chunk.state = 'ok'
          chunk.fetchedAt = Date.now()
        })
        .catch(() => {
          if (closed || chunks.get(start) !== chunk) return
          chunk.state = 'error'
          chunk.fetchedAt = Date.now()
        })
        .finally(() => { chunk.abort = undefined })
    }

    const ensure = (start: number) => {
      const c = chunks.get(start)
      const now = Date.now()
      if (!c) return load(start)
      if (c.state === 'error' && now - c.fetchedAt > ERROR_RETRY_MS) return load(start)
      // Fetched before its minute was over: there may be more by now.
      if (c.state === 'ok' && c.fetchedAt < start + CHUNK_MS + 5_000 && now - c.fetchedAt > OPEN_CHUNK_REFETCH_MS) load(start)
    }

    const tick = () => {
      const t = getWallMs()
      if (t == null || !Number.isFinite(t)) return
      const cur = Math.floor(t / CHUNK_MS) * CHUNK_MS
      ensure(cur)
      ensure(cur + CHUNK_MS)
      // A frame held across the minute boundary lives in the previous chunk.
      if (t - cur < HOLD_MS) ensure(cur - CHUNK_MS)
      for (const [start, c] of chunks) {
        if (Math.abs(start - cur) > KEEP_CHUNKS * CHUNK_MS) { c.abort?.abort(); chunks.delete(start) }
      }
      const frames = [
        ...(chunks.get(cur - CHUNK_MS)?.frames ?? []),
        ...(chunks.get(cur)?.frames ?? []),
      ]
      const now = Date.now()
      for (const [source, f] of framesAt(frames, t)) {
        const last = lastHanded.get(source)
        if (last && last.t === f.t && now - last.at < REFRESH_MS) continue
        lastHanded.set(source, { t: f.t, at: now })
        const frame: OverlayFrame = {
          cameraId, source, receivedAt: now, calibrating: f.calibrating,
          // Copies: the overlay keeps the box arrays it is given and
          // glides them in place.
          tracks: f.tracks.map((k) => ({ ...k, box: [...k.box] as OverlayTrack['box'] })),
        }
        fn(frame)
      }
    }

    const timer = window.setInterval(tick, TICK_MS)
    tick()
    return () => {
      closed = true
      window.clearInterval(timer)
      for (const c of chunks.values()) c.abort?.abort()
      chunks.clear()
    }
  }
}

/** Overlay stale window to pair with this feed: past the refresh, under
 *  the hold — boxes go soon after the video leaves the detection. */
export const RECORDED_STALE_MS = 450
