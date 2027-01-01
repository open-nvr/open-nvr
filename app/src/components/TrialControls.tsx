/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * The trial pieces a licensed app's card and a pro feature's page share:
 * start or resume the built-in trial, how long a trial has left, and where to ask
 * for a longer one.
 */

import { ExternalLink, Sparkles } from 'lucide-react'
import { Button } from './ui'
import { useDateFormat, useTranslation } from '../i18n'
import { daysLeft, trialOffer } from '../lib/featureLinks'

/** The built-in trial of an app or plugin with no working licence: a button
 *  to start it, or to resume one that still runs (removing an app forgets
 *  its key, not its trial), or when it ended. */
export function TrialOffer({ view, busy, onStart }: {
  view: Parameters<typeof trialOffer>[0]
  busy?: boolean
  onStart: (offer: 'start' | 'resume') => void
}) {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const offer = trialOffer(view)
  if (!offer) return null
  if (offer === 'ended') {
    return <p className="text-sm text-[var(--text-dim)]">{t('trialControls.ended', { date: fmt.date(view.trial_until) })}</p>
  }
  const left = daysLeft(view.trial_until)
  return (
    <Button variant="primary" disabled={busy} onClick={() => onStart(offer)}>
      <Sparkles size={14} />{' '}
      {offer === 'start'
        ? t('trialControls.start', { days: view.trial?.days ?? '' })
        : t(left === 1 ? 'trialControls.resume.one' : 'trialControls.resume.other', { count: left ?? '' })}
    </Button>
  )
}

/** "Trial: 9 days left", "Trial: ends today"; nothing when the end is unknown. */
export function TrialDaysLeft({ expiresAt, label }: { expiresAt: string | null | undefined; label?: string }) {
  const { t } = useTranslation()
  const left = daysLeft(expiresAt)
  if (left === null) return null
  const name = label ?? t('trialControls.trial')
  return <span>{left === 0
    ? t('trialControls.endsToday', { label: name })
    : t(left === 1 ? 'trialControls.daysLeft.one' : 'trialControls.daysLeft.other', { label: name, count: left })}</span>
}

export function ExtendedTrialLink({ href, children }: { href: string | null; children?: React.ReactNode }) {
  const { t } = useTranslation()
  if (!href) return null
  return (
    <a href={href} target="_blank" rel="noopener noreferrer"
      className="inline-flex items-center gap-1 text-[var(--accent)] hover:underline">
      {children ?? t('trialControls.requestExtended')} <ExternalLink size={12} />
    </a>
  )
}
