// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Search result counts as the server reports them (#1220): exact up to its
// count cap, then an estimate ("≈ 756,000") or a lower bound ("100,000+").
// Used by components/SearchCount and views/Search.

export type CountKind = 'exact' | 'estimate' | 'lower_bound'

/** What became of an asked-for exact count. */
export type ExactStatus = 'counting' | 'done' | 'timeout' | 'busy' | 'error'

/** The operator's number formatter — `useDateFormat().number` — so
 *  thousands separators follow their language, not the browser's. */
export type NumberFormat = (v: number) => string

/** An estimate rounded to the thousand: the planner's figure is close,
 *  not exact, and seven significant digits would claim otherwise. */
export const roundEstimate = (value: number) => Math.round(value / 1000) * 1000

/** "756,260", "≈ 756,000" or "100,000+". */
export function formatCount(num: NumberFormat, value: number, kind: CountKind | undefined): string {
  if (kind === 'estimate') return `≈ ${num(roundEstimate(value))}`
  if (kind === 'lower_bound') return `${num(value)}+`
  return num(value)
}

/** The same, with its noun: "1 result", "≈ 756,000 results". */
export function formatResults(num: NumberFormat, value: number, kind: CountKind | undefined): string {
  const noun = kind === 'exact' || kind === undefined
    ? (value === 1 ? 'result' : 'results')
    : 'results'
  return `${formatCount(num, value, kind)} ${noun}`
}

/** Why an estimated count is estimated — for a hint that runs a different
 *  search when clicked, so cannot itself count. */
export function estimateNote(kind: CountKind | undefined): string | undefined {
  if (kind === 'estimate') return 'Estimated count; the exact number is close to this.'
  if (kind === 'lower_bound') return 'More than this matched; counting stopped here to keep search fast.'
  return undefined
}
