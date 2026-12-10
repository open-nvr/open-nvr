// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
//
// How many results a search found, and how far that number can be trusted.
//
// The server counts exactly only up to a cap (COUNT_CAP, 100,000), because
// an exact count reads every matching row and on a big site that made each
// search slower than the last (#1220). Past the cap it reports either the
// database's own estimate ("≈ 756,000") or just "more than the cap"
// ("100,000+"). Neither is ever shown as if it were exact: the ≈ and the +
// are the honesty, and the number itself is the button that fetches the
// real figure when the operator wants it.

import { useId, useState, type SyntheticEvent } from 'react'
import { Loader2 } from 'lucide-react'

import { useDateFormat } from '../i18n'
import {
  formatResults, roundEstimate, type CountKind, type ExactStatus,
} from '../lib/searchCount'

const TIP: Record<ExactStatus | 'idle', string> = {
  idle: 'Estimated count. Click to count exactly — may take a few seconds.',
  counting: 'Counting exactly…',
  done: '',
  timeout: 'Too many to count right now. Try narrowing the time or camera.',
  busy: 'Another exact count is still running. Try again in a moment.',
  error: 'Couldn’t count exactly. Click to try again.',
}

/** The results count in the toolbar. Plain text when exact; a button with
 *  a tooltip (hover AND keyboard focus — a touch screen has no hover, so
 *  it has to be a real, tappable button) when estimated. */
export function ResultCount({
  value, kind, status, onCountExactly,
}: {
  value: number
  kind: CountKind
  status?: ExactStatus
  onCountExactly: () => void
}) {
  const id = useId()
  const fmt = useDateFormat()
  const num = (v: number) => fmt.number(v)
  const [flip, setFlip] = useState(false)
  const place = (e: SyntheticEvent<HTMLElement>) =>
    setFlip(e.currentTarget.getBoundingClientRect().left + 288 + 8 > window.innerWidth)

  if (kind === 'exact') return <>{formatResults(num, value, kind)}</>

  const counting = status === 'counting'
  const tip = kind === 'lower_bound' && (!status || status === 'done')
    ? `More than ${num(value)} matched. Click to count exactly — may take a few seconds.`
    : TIP[status ?? 'idle'] || TIP.idle
  const spoken = kind === 'estimate'
    ? `Approximately ${num(roundEstimate(value))} results. Count exactly.`
    : `More than ${num(value)} results. Count exactly.`

  return (
    <span className="group relative inline-flex" onMouseEnter={place} onFocus={place}>
      <button
        type="button"
        onClick={onCountExactly}
        disabled={counting}
        aria-label={spoken}
        aria-describedby={id}
        aria-busy={counting}
        className="inline-flex items-center gap-1 rounded-sm underline decoration-dotted underline-offset-2 hover:text-[var(--accent)] disabled:cursor-progress disabled:no-underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--accent)]"
      >
        {formatResults(num, value, kind)}
        {counting && <Loader2 size={12} className="animate-spin" aria-hidden />}
      </button>
      <span
        id={id}
        role="tooltip"
        className={`pointer-events-none hidden absolute ${flip ? 'right-0' : 'left-0'} top-full z-30 mt-1.5 w-72 max-w-[80vw] rounded-[var(--radius)] border border-[var(--border)] bg-[var(--panel)] px-3 py-2 text-xs font-normal leading-relaxed text-[var(--text)] shadow-lg group-hover:block group-focus-within:block`}
      >
        {tip}
      </span>
    </span>
  )
}
