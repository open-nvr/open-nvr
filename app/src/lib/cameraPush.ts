/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Camera push (services/cameraPushService.ts): what a row and the Add
 * button show, worked out from what the plugin reports.
 */

export type PushState = 'paused' | 'live' | 'connecting' | 'waiting'

/** One word for a row: paused here, video reaching OpenNVR, connected but
 *  not yet handed on, or nothing arriving. */
export function pushState(c: { enabled: boolean; sending: boolean; relaying: boolean }): PushState {
  if (!c.enabled) return 'paused'
  if (c.sending && c.relaying) return 'live'
  return c.sending ? 'connecting' : 'waiting'
}

/** Whether another camera fits the licence or trial. */
export function roomForAnother(s: { cameras: number; camera_limit?: number | null } | undefined): boolean {
  if (!s || s.camera_limit === null || s.camera_limit === undefined) return true
  return s.cameras < s.camera_limit
}
