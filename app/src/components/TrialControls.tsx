/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * The trial pieces a licensed app's card and a pro feature's page share:
 * start the built-in trial, how long a trial has left, and where to ask
 * for a longer one.
 */

import { ExternalLink, Sparkles } from 'lucide-react'
import { Button } from './ui'
import { daysLeft } from '../lib/featureLinks'

export function StartTrialButton({ days, busy, onStart }: { days: number; busy?: boolean; onStart: () => void }) {
  return (
    <Button variant="primary" disabled={busy} onClick={onStart}>
      <Sparkles size={14} /> Start a {days}-day trial
    </Button>
  )
}

/** "Trial: 9 days left", "Trial: ends today"; nothing when the end is unknown. */
export function TrialDaysLeft({ expiresAt, label = 'Trial' }: { expiresAt: string | null | undefined; label?: string }) {
  const left = daysLeft(expiresAt)
  if (left === null) return null
  return <span>{label}: {left === 0 ? 'ends today' : `${left} day${left === 1 ? '' : 's'} left`}</span>
}

export function ExtendedTrialLink({ href, children }: { href: string | null; children?: React.ReactNode }) {
  if (!href) return null
  return (
    <a href={href} target="_blank" rel="noopener noreferrer"
      className="inline-flex items-center gap-1 text-[var(--accent)] hover:underline">
      {children ?? 'Request an extended trial'} <ExternalLink size={12} />
    </a>
  )
}
