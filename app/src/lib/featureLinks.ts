/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

/** A pro feature's view (``feature``, ``licence``) or an installed app's
 *  (``id``, ``entitlement``): both say where a longer trial is asked for. */
type TrialRequestable = {
  feature?: string
  id?: string
  trial_request_url?: string | null
  licence?: { server_id?: string } | null
  entitlement?: { server_id?: string } | null
}

/** The page for a longer trial, with this product (feature or app id) and
 *  this server's ID filled in; opened by the admin's browser (core never
 *  calls it). Only an https page is offered. */
export function trialRequestHref(view: TrialRequestable): string | null {
  const product = view.feature ?? view.id
  if (!view.trial_request_url || !product) return null
  let u: URL
  try {
    u = new URL(view.trial_request_url)
  } catch {
    return null
  }
  if (u.protocol !== 'https:') return null
  u.searchParams.set('feature', product)
  const server = view.licence?.server_id ?? view.entitlement?.server_id
  if (server) u.searchParams.set('server', server)
  return u.toString()
}

/** Whether a plugin is installed but its container does not answer. Nothing
 *  can be done with it then (the plugin itself checks a licence), except
 *  starting it again. Unknown (an older core) is not "not running". */
export function pluginNotRunning(view: { state: string; running?: boolean | null }): boolean {
  return view.state !== 'not_installed' && view.running === false
}

type TrialTerms = {
  trial?: { days?: number } | null
  trial_used?: boolean
  trial_until?: string | null
  trial_resumable?: boolean
}

/** What to offer of a built-in trial while there is no working licence:
 *  start it, resume the one still running, say it ended, or nothing. */
export function trialOffer(view: TrialTerms, now = Date.now()): 'start' | 'resume' | 'ended' | null {
  if (!view.trial?.days) return null
  if (!view.trial_used) return 'start'
  if (view.trial_resumable) return 'resume'
  return view.trial_until && Date.parse(view.trial_until) <= now ? 'ended' : null
}

/** Whole days left before ``iso`` (0 when past; null when unknown). */
export function daysLeft(iso: string | null | undefined, now = Date.now()): number | null {
  if (!iso) return null
  const t = Date.parse(iso)
  return Number.isNaN(t) ? null : Math.max(0, Math.ceil((t - now) / 86_400_000))
}
