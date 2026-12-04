/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

// Small shared readings of a screening, for the list and the review.

import type { ReviewOutcome, ReviewPart, Screening } from '../../services/guardScanService'

/** The order a procedure is written in, so every screening lists its
 *  surfaces the same way whatever order they were credited in. */
export const SURFACE_ORDER = ['Left arm', 'Right arm', 'Front', 'Back', 'Body']

/** Every surface this screening was held to, in procedure order. */
export function surfacesOf(s: Screening): { name: string; done: boolean }[] {
  const all = [...s.steps_done, ...s.steps_missing.filter((m) => !s.steps_done.includes(m))]
  const rank = (n: string) => {
    const i = SURFACE_ORDER.indexOf(n)
    return i < 0 ? SURFACE_ORDER.length : i
  }
  return all
    .sort((a, b) => rank(a) - rank(b))
    .map((name) => ({ name, done: !s.steps_missing.includes(name) }))
}

/** 107 -> "1m 47s"; 42 -> "42s". */
export function seconds(v: number | null | undefined): string {
  if (v === null || v === undefined) return '—'
  const s = Math.round(v)
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`
}

/** "Left arm" -> "L arm": a chip in a table row, with the full name on hover. */
export function shortSurface(name: string): string {
  return name.replace(/^Left /, 'L ').replace(/^Right /, 'R ')
}

// Verdicts are STATUS, not series identity, so they wear the status
// palette and every one of them is labelled — never colour alone.
export const VERDICT_COLOUR: Record<string, string> = {
  compliant: 'var(--ok)',
  partial: 'var(--warn)',
  incomplete: 'var(--danger)',
  no_scan: 'var(--critical)',
}

export const VERDICT_ORDER = ['compliant', 'partial', 'incomplete', 'no_scan'] as const

/** Where compliance stands, in words: the ring's colour says the same. */
export function complianceStatus(value: number | null): { tone: string; text: string } {
  if (value === null) return { tone: 'var(--text-dim)', text: 'Nothing screened' }
  if (value >= 95) return { tone: 'var(--ok)', text: 'On target' }
  if (value >= 80) return { tone: 'var(--warn)', text: 'Below target' }
  return { tone: 'var(--danger)', text: 'Needs attention' }
}

// ── the reviewer's side ──

export const PART_LABEL: Record<ReviewPart, string> = {
  left_arm: 'Left arm',
  right_arm: 'Right arm',
  front_upper: 'Front, upper body',
  front_legs: 'Front, legs',
  back_upper: 'Back, upper body',
  back_legs: 'Back, legs',
  feet: 'Feet',
}

export const OUTCOME_TEXT: Record<ReviewOutcome, { text: string; tone: string }> = {
  agrees: { text: 'The system agrees with you', tone: 'var(--ok)' },
  too_strict: { text: 'The system was too strict: it called a complete scan incomplete', tone: 'var(--warn)' },
  missed_skip: { text: 'The system missed a skip: it passed a scan with a part not done', tone: 'var(--danger)' },
  not_a_screening: { text: 'Nobody was being screened: the system was wrong to record it', tone: 'var(--warn)' },
  unsure: { text: 'Some parts could not be told, so this is not counted either way', tone: 'var(--text-dim)' },
}

/** One line saying which rule judged the screening. */
export function ruleSummary(rule: Screening['rule']): string | null {
  if (!rule) return null
  const bits: string[] = []
  if (rule.surfaces?.length) bits.push(`${rule.surfaces.length} surfaces`)
  bits.push(rule.front_back === 'guard_side' ? 'front/back by where the guard stands'
    : 'front/back by the face')
  if (rule.split_legs) bits.push('upper body and legs separately')
  if (typeof rule.arm_width === 'number') bits.push(`arm width ${rule.arm_width}`)
  if (typeof rule.dwell_s === 'number') bits.push(`${rule.dwell_s}s per surface`)
  if (rule.order_weight) bits.push('order counts')
  return bits.join(' · ')
}
