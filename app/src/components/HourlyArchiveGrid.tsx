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

/**
 * Hourly archive grid: the selected day as one row per hour, each camera a
 * strip of 2-minute bars. A bar's height is the footage stored in that slice
 * (bytes, scaled per camera so a 4K camera does not flatten the others); no
 * bar means nothing was recorded. Clicking a bar seeks playback there.
 *
 * All cameras share one strip per hour: each 2-minute slice is one stacked
 * bar, one piece per camera with footage there, always in the same order,
 * each camera in its own series colour. A piece is that camera's footage
 * stored as a share of the bar (1/N of it at the camera's busiest slice), so
 * a full bar means every camera recorded its most there. A bar is as wide
 * as the footage in its slice and sits where that footage is, so a slice
 * recorded for 30 s shows a quarter-width bar at those 30 s. The page's camera list carries each camera's colour
 * dot (the legend), and the tooltip names the camera, so identity never
 * rests on colour alone. The play position is
 * a thin neutral line, so it is never mistaken for a camera's bar.
 */

import { memo, useEffect, useMemo, useRef, useState } from 'react'
import type { TimelineSegment } from './PlaybackTimeline'
import type { FootageResponse } from '../lib/queries'
import { useTranslation, useDateFormat } from '../i18n'

export interface ArchiveCamera {
  id: number
  name: string
  segments: TimelineSegment[]
}

interface HourlyArchiveGridProps {
  cameras: ArchiveCamera[]
  /** Footage per camera id; missing while loading or for an older server. */
  footage: Record<number, FootageResponse | undefined>
  /** Bar colour per camera id (useCameraInks), shared with the camera list. */
  inks: Record<number, string>
  /** Local day window (epoch ms). */
  dayStart: number
  dayEnd: number
  currentTime: number
  onSeek: (ms: number) => void
  onCameraClick?: (id: number) => void
  className?: string
}

const BUCKET_MS = 120_000
const HOUR_MS = 3_600_000
const PER_HOUR = HOUR_MS / BUCKET_MS
/** A slice with any footage stays visible even when it is small. */
const MIN_BAR = 0.12

interface Strip {
  /** 0..1 bar height per bucket; 0 = no footage. */
  heights: Float32Array
  bytes: Float64Array
  seconds: Float32Array
  /** Where in the slice the footage starts and ends (0..1). */
  from: Float32Array
  to: Float32Array
}

function buildStrip(
  cam: ArchiveCamera,
  fp: FootageResponse | undefined,
  dayStart: number,
  n: number
): Strip {
  const heights = new Float32Array(n)
  const bytes = new Float64Array(n)
  const seconds = new Float32Array(n)
  const from = new Float32Array(n).fill(1)
  const to = new Float32Array(n)

  // Where footage exists, from the day's segments (always available, also
  // for cameras the recordings index does not cover).
  for (const s of cam.segments) {
    const a = Math.max(0, Math.floor((s.startMs - dayStart) / BUCKET_MS))
    const b = Math.min(n - 1, Math.floor((s.endMs - 1 - dayStart) / BUCKET_MS))
    for (let i = a; i <= b; i++) {
      const lo = Math.max(s.startMs, dayStart + i * BUCKET_MS)
      const hi = Math.min(s.endMs, dayStart + (i + 1) * BUCKET_MS)
      if (hi > lo) {
        seconds[i] += (hi - lo) / 1000
        const base = dayStart + i * BUCKET_MS
        from[i] = Math.min(from[i], (lo - base) / BUCKET_MS)
        to[i] = Math.max(to[i], (hi - base) / BUCKET_MS)
      }
    }
  }

  // How much is stored, from the footage index. Its buckets are aligned to
  // the same local day start.
  let maxBytes = 0
  if (fp && Date.parse(fp.start) === dayStart && fp.bucket_seconds * 1000 === BUCKET_MS) {
    for (let i = 0; i < n && i < fp.bytes.length; i++) {
      bytes[i] = fp.bytes[i] || 0
      if (fp.seconds[i] > seconds[i]) seconds[i] = fp.seconds[i]
      if (bytes[i] > maxBytes) maxBytes = bytes[i]
    }
  }

  for (let i = 0; i < n; i++) {
    if (seconds[i] <= 0 && bytes[i] <= 0) continue
    const h =
      maxBytes > 0 && bytes[i] > 0
        ? bytes[i] / maxBytes
        : Math.min(1, seconds[i] / (BUCKET_MS / 1000))
    heights[i] = Math.max(MIN_BAR, h)
    // Footage the index knows of but the day's segments do not: no
    // position to go on, so the whole slice.
    if (to[i] <= from[i]) {
      from[i] = 0
      to[i] = 1
    }
  }
  return { heights, bytes, seconds, from, to }
}

function formatBytes(b: number) {
  if (b >= 1e9) return `${(b / 1e9).toFixed(2)} GB`
  if (b >= 1e6) return `${(b / 1e6).toFixed(1)} MB`
  if (b >= 1e3) return `${Math.round(b / 1e3)} kB`
  return `${Math.round(b)} B`
}

export const HourlyArchiveGrid = memo(function HourlyArchiveGrid({
  cameras,
  footage,
  inks,
  dayStart,
  dayEnd,
  currentTime,
  onSeek,
  onCameraClick,
  className = '',
}: HourlyArchiveGridProps) {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const scrollRef = useRef<HTMLDivElement>(null)
  const [hover, setHover] = useState<{ cam: number; i: number; x: number; y: number } | null>(null)

  const n = Math.max(0, Math.ceil((dayEnd - dayStart) / BUCKET_MS))
  // A DST day has 23 or 25 rows; each is labelled with its own local time.
  const hours = Math.ceil(n / PER_HOUR)

  const strips = useMemo(() => {
    const out: Record<number, Strip> = {}
    for (const c of cameras) out[c.id] = buildStrip(c, footage[c.id], dayStart, n)
    return out
  }, [cameras, footage, dayStart, n])

  const inkOf = (id: number) => inks[id] ?? 'var(--accent)'

  const playIdx =
    currentTime >= dayStart && currentTime < dayEnd
      ? Math.floor((currentTime - dayStart) / BUCKET_MS)
      : -1
  const playHour = playIdx >= 0 ? Math.floor(playIdx / PER_HOUR) : -1

  // Bring the playhead's hour into view when the grid opens or the day
  // changes — not on every tick, so the user can scroll freely.
  const scrolledFor = useRef<number | null>(null)
  useEffect(() => {
    if (playHour < 0 || scrolledFor.current === dayStart) return
    const row = scrollRef.current?.querySelector<HTMLElement>(`[data-hour="${playHour}"]`)
    if (row) {
      row.scrollIntoView({ block: 'center' })
      scrolledFor.current = dayStart
    }
  }, [playHour, dayStart])

  const hourLabel = (h: number) =>
    fmt.time(dayStart + h * HOUR_MS, { hour: '2-digit', minute: '2-digit', hour12: false })
  const clock = (ms: number) =>
    fmt.time(ms, { hour: '2-digit', minute: '2-digit', hour12: false })

  const seekBucket = (cam: ArchiveCamera, i: number) => {
    const lo = dayStart + i * BUCKET_MS
    const hi = lo + BUCKET_MS
    // Land on the first footage inside the slice, not on a gap before it.
    const seg = cam.segments.find((s) => s.endMs > lo && s.startMs < hi)
    onSeek(seg ? Math.max(lo, seg.startMs) : lo)
    onCameraClick?.(cam.id)
  }

  const hovered = hover ? cameras.find((c) => c.id === hover.cam) : null
  const hoveredStrip = hover ? strips[hover.cam] : null

  return (
    <div className={`relative flex flex-col min-h-0 text-[11px] ${className}`}>
      <div ref={scrollRef} className="overflow-y-auto min-h-0 pr-1" onMouseLeave={() => setHover(null)}>
        {Array.from({ length: hours }, (_, h) => {
          const hourStart = dayStart + h * HOUR_MS
          const playPct =
            h === playHour ? ((currentTime - hourStart) / HOUR_MS) * 100 : null
          return (
            <div
              key={h}
              data-hour={h}
              className={`flex items-stretch gap-2 h-9 py-0.5 ${h === playHour ? 'bg-[var(--panel)]' : ''}`}
            >
              <div
                className={`w-10 shrink-0 self-center font-mono tabular-nums ${
                  h === playHour ? 'text-[var(--text)]' : 'text-[var(--text-dim)]'
                }`}
              >
                {hourLabel(h)}
              </div>
              <div className="relative flex-1 min-w-0 flex items-end gap-[3px] border-b border-[var(--border)]">
                {Array.from({ length: PER_HOUR }, (_, k) => {
                  const i = h * PER_HOUR + k
                  if (i >= n) return <div key={k} className="flex-1" />
                  const share = 1 / Math.max(1, cameras.length)
                  const pieces = cameras
                    .map((c) => ({ c, v: strips[c.id]?.heights[i] ?? 0 }))
                    .filter((p) => p.v > 0)
                  // Bar spans the footage in this slice across all cameras.
                  let lo = 1
                  let hi = 0
                  for (const p of pieces) {
                    const st = strips[p.c.id]
                    lo = Math.min(lo, st.from[i])
                    hi = Math.max(hi, st.to[i])
                  }
                  // Never thinner than a hairline sliver can be clicked.
                  const w = Math.max(0.15, hi - lo)
                  const left = Math.min(lo, 1 - w)
                  return (
                    <div key={k} className="relative flex-1 min-w-0 h-full">
                    <div
                      className={`absolute bottom-0 h-full flex flex-col-reverse gap-[1px] ${pieces.length ? 'cursor-pointer' : ''}`}
                      style={{ left: `${left * 100}%`, width: `${w * 100}%` }}
                    >
                      {pieces.map(({ c, v }, pi) => (
                        <div
                          key={c.id}
                          onClick={() => seekBucket(c, i)}
                          onMouseEnter={(e) => {
                            const host = scrollRef.current?.parentElement?.getBoundingClientRect()
                            const r = e.currentTarget.getBoundingClientRect()
                            if (host) setHover({ cam: c.id, i, x: r.left + r.width / 2 - host.left, y: r.top - host.top })
                          }}
                          className={`w-full shrink-0 ${pi === pieces.length - 1 ? 'rounded-t-[2px]' : ''} ${
                            hover?.cam === c.id && hover.i === i ? 'ring-1 ring-inset ring-[var(--text)]' : ''
                          }`}
                          style={{ height: `${v * share * 100}%`, background: inkOf(c.id) }}
                        />
                      ))}
                    </div>
                    </div>
                  )
                })}
                {playPct !== null && (
                  <div
                    aria-hidden
                    className="pointer-events-none absolute top-0 bottom-0 w-[2px] -ml-px bg-[var(--text)]"
                    style={{ left: `${playPct}%` }}
                  />
                )}
              </div>
            </div>
          )
        })}
      </div>

      {hover && hovered && hoveredStrip && (
        <div
          role="tooltip"
          className="pointer-events-none absolute z-20 -translate-x-1/2 -translate-y-full -mt-1 px-2 py-1 whitespace-nowrap bg-[var(--panel-2)] border border-[var(--border)] shadow text-[11px] text-[var(--text)]"
          style={{ left: hover.x, top: hover.y }}
        >
          <div className="flex items-center gap-1.5 font-medium">
            <span className="w-2 h-2 rounded-[2px]" style={{ background: inkOf(hovered.id) }} />
            {hovered.name}
          </div>
          <div className="font-mono tabular-nums text-[var(--text-dim)]">
            {clock(dayStart + hover.i * BUCKET_MS)}–{clock(dayStart + (hover.i + 1) * BUCKET_MS)}
          </div>
          <div>
            {hoveredStrip.bytes[hover.i] > 0
              ? t('playback.archiveStored', {
                  size: formatBytes(hoveredStrip.bytes[hover.i]),
                  secs: Math.round(hoveredStrip.seconds[hover.i]),
                })
              : hoveredStrip.seconds[hover.i] > 0
                ? t('playback.archiveRecorded', { secs: Math.round(hoveredStrip.seconds[hover.i]) })
                : t('playback.archiveNoFootage')}
          </div>
        </div>
      )}
    </div>
  )
})
