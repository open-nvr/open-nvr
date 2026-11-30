/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

type TrialRequestable = {
  feature: string
  trial_request_url?: string | null
  licence?: { server_id?: string } | null
}

/** The page for a longer trial, with this feature and this server's ID
 *  filled in; opened by the admin's browser (core never calls it). Only
 *  an https page is offered. */
export function trialRequestHref(view: TrialRequestable): string | null {
  if (!view.trial_request_url) return null
  let u: URL
  try {
    u = new URL(view.trial_request_url)
  } catch {
    return null
  }
  if (u.protocol !== 'https:') return null
  u.searchParams.set('feature', view.feature)
  if (view.licence?.server_id) u.searchParams.set('server', view.licence.server_id)
  return u.toString()
}

/** Whole days left before ``iso`` (0 when past; null when unknown). */
export function daysLeft(iso: string | null | undefined, now = Date.now()): number | null {
  if (!iso) return null
  const t = Date.parse(iso)
  return Number.isNaN(t) ? null : Math.max(0, Math.ceil((t - now) / 86_400_000))
}
