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


// The live drawing of a flight: the track so far, where the vehicle is now
// and which way it points, where it was sent, the surveyed points, and every
// finding where it was seen. Drawn from the positions alone, with no map
// tiles, so it works on a site with no internet; the same rules as the
// mission report's drawing, so the two look alike.

import { useMemo } from 'react'
import { useTranslation } from '../../i18n'
import type { Finding, Pose } from '../../services/missionsService'
import { fit, labelColour, niceLength, toMetres, type LatLon } from '../../lib/missionMap'

const W = 640
const H = 420
const PAD = 36
/** Text stays readable where it crosses the track. */
const HALO = { stroke: 'var(--panel-2)', strokeWidth: 3, paintOrder: 'stroke' } as const

export type MapPoint = LatLon & { name: string }

export function MissionMap({ poses, findings, target, points = [] }: {
  poses: Pose[]
  findings: Finding[]
  /** Where the drone was sent, while a dispatch is on. */
  target?: MapPoint | null
  /** Every surveyed point a drone can be sent to. */
  points?: MapPoint[]
}) {
  const { t } = useTranslation()
  const drawing = useMemo(() => {
    const fixed = poses.filter((p) => p.lat != null && p.lon != null) as (Pose & LatLon)[]
    const placed = findings.filter((f) => f.where?.lat != null && f.where?.lon != null)
    const origin: LatLon | undefined = fixed[0] ?? target ?? points[0]
    if (!origin) return null
    const m = (p: LatLon) => toMetres(p, origin)
    const track = fixed.map(m)
    const finds = placed.map((f) => ({ f, at: m({ lat: f.where!.lat!, lon: f.where!.lon! }) }))
    const marks = points.map((p) => ({ p, at: m(p) }))
    const goal = target ? m(target) : null
    const frame = fit(
      [...track, ...finds.map((x) => x.at), ...marks.map((x) => x.at), ...(goal ? [goal] : [])],
      W, H, PAD,
    )
    const bar = niceLength(frame.span / 4)
    const now = fixed[fixed.length - 1]
    return { frame, track, finds, marks, goal, bar, now }
  }, [poses, findings, target, points])

  if (!drawing) {
    return (
      <div className="flex h-64 items-center justify-center text-sm text-[var(--text-dim)]">
        {t('missions.map.noPosition')}
      </div>
    )
  }
  const { frame, track, finds, marks, goal, bar, now } = drawing
  const at = frame.at
  const path = track.map((p) => { const q = at(p); return `${q.x.toFixed(1)},${q.y.toFixed(1)}` }).join(' ')
  const start = track.length ? at(track[0]) : null
  const here = track.length ? at(track[track.length - 1]) : null

  return (
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={t('missions.map.label')} className="w-full h-auto">
      <rect width={W} height={H} fill="var(--panel-2)" />
      {marks.map(({ p, at: m }) => {
        const q = at(m)
        // Named on the side with room, so a point near the edge keeps its name.
        const left = q.x > W / 2
        return (
          <g key={`${p.name}-${p.lat}`}>
            <rect x={q.x - 5} y={q.y - 5} width={10} height={10} fill="none" stroke="var(--text-dim)" strokeWidth={1.5} />
            <text x={left ? q.x - 9 : q.x + 9} y={q.y + 4} fontSize={12} textAnchor={left ? 'end' : 'start'} {...HALO}
                  fill="var(--text-dim)">{p.name}</text>
          </g>
        )
      })}
      {goal && (() => {
        const q = at(goal)
        return (
          <g aria-label={t('missions.map.target')}>
            <circle cx={q.x} cy={q.y} r={14} fill="none" stroke="var(--warn)" strokeWidth={2} strokeDasharray="4 3" />
            <circle cx={q.x} cy={q.y} r={3} fill="var(--warn)" />
          </g>
        )
      })()}
      {path && <polyline points={path} fill="none" stroke="var(--accent)" strokeWidth={2.5} strokeLinejoin="round" />}
      {finds.map(({ f, at: m }) => {
        const q = at(m)
        return (
          <circle key={f.event_id} cx={q.x} cy={q.y} r={6} fill={labelColour(f.label)} stroke="white" strokeWidth={1.5}>
            <title>{`${f.label ?? '?'} ${f.score != null ? Math.round(f.score * 100) + ' %' : ''}`}</title>
          </circle>
        )
      })}
      {start && <circle cx={start.x} cy={start.y} r={7} fill="none" stroke="var(--text)" strokeWidth={2} />}
      {here && now && (
        <g transform={`translate(${here.x} ${here.y}) rotate(${now.heading_deg ?? 0})`} aria-label={t('missions.map.now')}>
          {now.heading_deg != null
            ? <polygon points="0,-12 8,9 0,4 -8,9" fill="var(--accent)" stroke="white" strokeWidth={1.5} />
            : <circle r={7} fill="var(--accent)" stroke="white" strokeWidth={1.5} />}
        </g>
      )}
      <text x={W - 14} y={22} fontSize={13} textAnchor="end" {...HALO} fill="var(--text-dim)">N ↑</text>
      <line x1={PAD} y1={H - 18} x2={PAD + bar * frame.scale} y2={H - 18} stroke="var(--text)" strokeWidth={3} />
      <text x={PAD} y={H - 24} fontSize={12} {...HALO} fill="var(--text-dim)">{`${bar} m`}</text>
    </svg>
  )
}
