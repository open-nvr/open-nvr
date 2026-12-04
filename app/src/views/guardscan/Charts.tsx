/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

// The figures at the top of Entry Screening, drawn small enough to sit
// in one band and plain enough to read across the room.
//
//  * ComplianceRing — the one number a manager acts on, as a gauge with
//    its status in words (colour is never the only carrier).
//  * OutcomeBar — what the screenings were made of, one bar, every
//    outcome counted.
//  * HourChart — screenings through the day, and how many of them were
//    complete: when the door is busy, and whether the scans get worse
//    when it is.

import { useState } from 'react'
import { VERDICT_LABEL, type Tally } from '../../services/guardScanService'
import { complianceStatus, VERDICT_COLOUR, VERDICT_ORDER } from './screeningFormat'

export function ComplianceRing({ value, size = 88 }: { value: number | null; size?: number }) {
  const stroke = 9
  const r = (size - stroke) / 2
  const c = 2 * Math.PI * r
  const shown = value === null ? 0 : Math.max(0, Math.min(100, value))
  const { tone } = complianceStatus(value)
  return (
    <div className="relative shrink-0" style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true"
           className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none"
                stroke="var(--border)" strokeWidth={stroke} />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none"
                stroke={tone} strokeWidth={stroke} strokeLinecap="round"
                strokeDasharray={`${(shown / 100) * c} ${c}`}
                className="transition-[stroke-dasharray] duration-500" />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className="text-xl font-semibold leading-none tabular-nums">
          {value === null ? '—' : `${Math.round(value)}%`}
        </span>
        <span className="mt-0.5 text-[9px] uppercase tracking-wide text-[var(--text-dim)]">complete</span>
      </div>
    </div>
  )
}

/** Every screening in one bar, split by how it went. */
export function OutcomeBar({ totals }: { totals: Tally }) {
  const all = totals.screenings || 1
  return (
    <div>
      <div className="flex h-2.5 gap-[2px] overflow-hidden rounded" role="img"
           aria-label={VERDICT_ORDER.map((v) => `${VERDICT_LABEL[v]} ${totals[v]}`).join(', ')}>
        {totals.screenings === 0
          ? <div className="h-full flex-1 bg-[var(--border)]" />
          : VERDICT_ORDER.map((v) => totals[v] > 0 && (
            <div key={v} className="h-full first:rounded-l last:rounded-r"
                 style={{ width: `${(totals[v] / all) * 100}%`, background: VERDICT_COLOUR[v] }}
                 title={`${VERDICT_LABEL[v]}: ${totals[v]}`} />
          ))}
      </div>
      {/* The key for every outcome colour on the page, the History
          chart's included, with the count beside each. */}
      <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5">
        {VERDICT_ORDER.map((v) => (
          <span key={v} className="flex items-center gap-1 text-[11px]">
            <span className="inline-block h-2 w-2 shrink-0 rounded-sm" style={{ background: VERDICT_COLOUR[v] }} />
            <span className="text-[var(--text-dim)]">{VERDICT_LABEL[v]}</span>
            <span className="tabular-nums">{totals[v]}</span>
          </span>
        ))}
      </div>
    </div>
  )
}

type Hour = Tally & { hour: number }

/**
 * Screenings per hour of the day, and the complete ones under them.
 *
 * Both lines count screenings, so they share one axis honestly: the gap
 * between them IS the scans that were not complete. The SVG stretches
 * to its box (preserveAspectRatio none, strokes kept at 2px), and the
 * hover layer is plain HTML columns, one per hour, so the pointer finds
 * an hour anywhere in its column rather than only on the line.
 */
export function HourChart({ hours }: { hours: Hour[] }) {
  const [hover, setHover] = useState<number | null>(null)
  const byHour = new Map(hours.map((h) => [h.hour, h]))
  const seen = hours.map((h) => h.hour)
  // The working day, not midnight to midnight: from an hour before the
  // first screening to an hour after the last, never fewer than 8 hours.
  let from = seen.length ? Math.max(0, Math.min(...seen) - 1) : 8
  let to = seen.length ? Math.min(23, Math.max(...seen) + 1) : 20
  while (to - from < 7) {
    if (from > 0) from -= 1
    if (to - from < 7 && to < 23) to += 1
  }
  const span = Array.from({ length: to - from + 1 }, (_, i) => from + i)
  const top = Math.max(1, ...span.map((h) => byHour.get(h)?.screenings ?? 0))
  const x = (i: number) => (span.length === 1 ? 50 : (i / (span.length - 1)) * 100)
  const y = (n: number) => 100 - (n / top) * 92
  const line = (pick: (t: Tally | undefined) => number) =>
    span.map((h, i) => `${i ? 'L' : 'M'}${x(i)},${y(pick(byHour.get(h)))}`).join(' ')
  const all = line((t) => t?.screenings ?? 0)
  const done = line((t) => t?.compliant ?? 0)
  const shown = hover === null ? null : span[hover]
  const tip = shown === null ? undefined : byHour.get(shown)
  const every = span.length > 12 ? 3 : 2

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="relative min-h-0 flex-1">
        {/* Recessive grid: the top and the middle of the scale. */}
        <div className="pointer-events-none absolute inset-x-0 top-[8%] border-t border-dashed border-[var(--border)]" />
        <div className="pointer-events-none absolute inset-x-0 top-[54%] border-t border-dashed border-[var(--border)]" />
        <span className="pointer-events-none absolute left-0 top-0 -translate-y-1/2 bg-[var(--panel-2)] pr-1
                         text-[9px] tabular-nums leading-none text-[var(--text-dim)]">{top}</span>
        <svg className="absolute inset-0 h-full w-full overflow-visible" viewBox="0 0 100 100"
             preserveAspectRatio="none" role="img"
             aria-label="Screenings and complete scans for each hour of the day">
          <path d={`${all} L100,100 L0,100 Z`} fill="var(--accent)" opacity={0.08} />
          <path d={all} fill="none" stroke="var(--accent)" strokeWidth={2}
                vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
          <path d={done} fill="none" stroke="var(--ok)" strokeWidth={2}
                vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
          {hover !== null && (
            <line x1={x(hover)} x2={x(hover)} y1={0} y2={100} stroke="var(--text-dim)"
                  strokeWidth={1} vectorEffect="non-scaling-stroke" strokeDasharray="3 3" />
          )}
        </svg>
        {hover !== null && tip && (
          <>
            {(['screenings', 'compliant'] as const).map((k) => (
              <span key={k}
                    className="pointer-events-none absolute h-2 w-2 -translate-x-1/2 -translate-y-1/2 rounded-full
                               ring-2 ring-[var(--panel-2)]"
                    style={{ left: `${x(hover)}%`, top: `${y(tip[k])}%`,
                             background: k === 'compliant' ? 'var(--ok)' : 'var(--accent)' }} />
            ))}
          </>
        )}
        <div className="absolute inset-0 flex">
          {span.map((h, i) => (
            <div key={h} className="h-full flex-1"
                 onMouseEnter={() => setHover(i)}
                 onMouseLeave={() => setHover((v) => (v === i ? null : v))} />
          ))}
        </div>
        {shown !== null && hover !== null && (
          <div
            className={`pointer-events-none absolute top-0 z-20 whitespace-nowrap rounded border
                        border-[var(--border)] bg-[var(--bg-2)] px-2 py-1 text-[10px] shadow-lg`}
            style={hover < span.length / 2
              ? { left: `calc(${x(hover)}% + 8px)` }
              : { right: `calc(${100 - x(hover)}% + 8px)` }}
          >
            <div className="font-medium text-[var(--text)]">
              {String(shown).padStart(2, '0')}:00 – {String(shown + 1).padStart(2, '0')}:00
            </div>
            {tip ? (
              <>
                <div className="text-[var(--text-dim)]">
                  {tip.screenings} screening{tip.screenings === 1 ? '' : 's'}
                  {' · '}{tip.compliant} complete
                </div>
                {tip.compliance !== null && (
                  <div className="text-[var(--text-dim)]">{tip.compliance}% complete</div>
                )}
              </>
            ) : (
              <div className="text-[var(--text-dim)]">Nobody screened</div>
            )}
          </div>
        )}
      </div>
      <div className="relative mt-1 h-3 shrink-0">
        {span.map((h, i) => (i % every === 0 || i === span.length - 1) && (
          <span key={h}
                // The end labels sit inside the plot, not centred off it.
                className={`absolute text-[9px] leading-none tabular-nums text-[var(--text-dim)] ${
                  i === 0 ? '' : i === span.length - 1 ? '-translate-x-full' : '-translate-x-1/2'}`}
                style={{ left: `${x(i)}%` }}>
            {String(h).padStart(2, '0')}
          </span>
        ))}
      </div>
    </div>
  )
}
