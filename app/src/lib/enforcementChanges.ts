/**
 * Copyright (c) 2026 OpenNVR
 * Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
 */

// The Permissions screen's "changes from the upgrade" panel
// (views/settings/EnforcementChanges.tsx): when it starts folded, and which
// changes concern the role being edited.

export type EnforcementChange = {
  kind: string
  role?: string
  user?: string
  reverted_at?: string
}

/**
 * The changes an administrator has to look at: what the upgrade gave
 * (`role_grant`, `user_allow`) or took (`role_strip`). A "holds" record
 * (`role_holds`, `user_holds`) changed nothing, only noted that a
 * permission already held now reaches more pages; it stays in the system
 * events log, not in a warning on the Permissions screen.
 */
export const REVIEWABLE = new Set(['role_grant', 'user_allow', 'role_strip'])

export function reviewable<T extends EnforcementChange>(changes: T[] | null | undefined): T[] {
  return (changes ?? []).filter((c) => REVIEWABLE.has(c.kind))
}

/**
 * Whether the panel is folded.
 *
 * - `sig` names the upgrades shown; `hiddenSig` is what Hide stored in this
 *   browser, so a fold lasts until a later upgrade adds changes.
 * - With nothing left to decide (every change undone) it starts folded to
 *   its one-line summary, unless opened on this visit (`openedSig`).
 */
export function isFolded(sig: string, hiddenSig: string, pending: number, openedSig: string): boolean {
  if (!sig) return false
  if (hiddenSig === sig) return true
  return pending === 0 && openedSig !== sig
}

/** The change is about this role (by name); user changes never are. */
export function concernsRole(change: EnforcementChange, role: string | null | undefined): boolean {
  return !!role && change.role === role
}
