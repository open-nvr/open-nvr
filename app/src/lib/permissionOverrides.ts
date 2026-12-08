// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/** How one permission is set for one user over their role (#1154). */
export type OverrideWord = 'inherit' | 'allow' | 'deny'

export type PermissionRow = {
  name: string
  description: string | null
  effective: boolean
  /** superuser | override:allow | override:deny | role:<name> | none */
  source: string
  override: OverrideWord
}

/** The edits that differ from what the server holds, ready to send: an
 *  edit put back to the saved value is no change at all. */
export function pendingChanges(rows: PermissionRow[], edits: Record<string, OverrideWord>) {
  const out: Record<string, OverrideWord> = {}
  for (const r of rows) {
    const want = edits[r.name]
    if (want !== undefined && want !== r.override) out[r.name] = want
  }
  return out
}
