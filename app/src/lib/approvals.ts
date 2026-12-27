/**
 * Copyright (c) 2026 OpenNVR
 * This file is part of OpenNVR.
 *
 * OpenNVR is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * OpenNVR is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.
 */

// A workflow's questions to a person (server/routers/approvals.py).

export type Approval = {
  id: number
  workflow_name: string | null
  question: string
  replies: string[]
  created_at: string
  timeout_at: string
  state: 'open' | 'answered' | 'timed_out'
  reply: string | null
  camera: string | null
  camera_id: number | null
  /** The apps each reply sets in motion. */
  reply_apps: Record<string, string[]>
  run_status: string | null
  /** What the reply set off and did not work. */
  problems: string[]
}

export const sets = (a: Approval, reply: string, appId: string): boolean =>
  (a.reply_apps?.[reply] ?? []).includes(appId)

/** The open questions about this app, the one that runs out first on top. */
export function questionsFor(all: Approval[] | undefined, appId: string): Approval[] {
  return (all ?? [])
    .filter((a) => a.state === 'open' && a.replies.some((r) => sets(a, r, appId)))
    .sort((a, b) => Date.parse(a.timeout_at) - Date.parse(b.timeout_at))
}

/** Minutes and seconds left, never below 0:00. */
export function countdown(until: string, now: number): string {
  const s = Math.max(0, Math.ceil((Date.parse(until) - now) / 1000)) || 0
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}
