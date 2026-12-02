/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * How the UI follows a one-click install or removal.
 *
 * The app-installer (scripts/app-installer/main.py) never gives up on a
 * request: a failed attempt is retried after 10 s, then twice as long each
 * time, up to 15 minutes, until it succeeds or the request changes. The
 * request keeps status "failed" between attempts, and its updated_at moves
 * on each one. So "failed" is the outcome of the LAST ATTEMPT, not the end:
 * a page that stopped watching there kept showing the error while the
 * installer went on and succeeded (#1102).
 */

import type { DateFormatters } from '../i18n'

export type InstallPhase = 'none' | 'pending' | 'applied' | 'failed' | string

/** "Pending" this long without an answer: the installer may not be running. */
export const PENDING_WATCH_MAX_MS = 5 * 60_000
/** A failing request is followed this long; the installer goes on after. */
export const RETRY_WATCH_MAX_MS = 30 * 60_000
export const PENDING_POLL_MS = 2_000
export const RETRY_POLL_MS = 5_000

export const INSTALL_RETRY_NOTE =
  'The installer tries again by itself, waiting longer after each failure (up to 15 minutes). ' +
  'This page keeps checking.'

export const RETRY_WATCH_ENDED_NOTE =
  'The installer is still retrying in the background. Reload this page later to see whether it succeeded.'

/**
 * The next poll delay for a request in ``status`` that has been followed
 * for ``elapsedMs``, or ``null`` to stop: on success, on a request never
 * made, or when the phase's watch budget is spent.
 */
export function nextInstallPoll(status: InstallPhase | undefined, elapsedMs: number): number | null {
  if (status === undefined || status === 'pending') {
    return elapsedMs > PENDING_WATCH_MAX_MS ? null : PENDING_POLL_MS
  }
  if (status === 'failed') {
    return elapsedMs > RETRY_WATCH_MAX_MS ? null : RETRY_POLL_MS
  }
  return null // applied, none, or anything the installer has no retry for
}

/** "Last attempt 02:21:09" from the request's updated_at, or ''. The time
 *  is in the operator's chosen format (the date-format hook's ``time``), not the
 *  browser's: pass the formatters in. */
export function lastAttemptText(updatedAt: string | null | undefined, fmt: Pick<DateFormatters, 'time'>): string {
  if (!updatedAt || Number.isNaN(new Date(updatedAt).getTime())) return ''
  const time = fmt.time(updatedAt)
  return time ? `Last attempt ${time}` : ''
}
