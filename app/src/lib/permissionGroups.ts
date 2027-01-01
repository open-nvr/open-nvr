// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { Translate } from '../locales/types'

// The permission catalogue's groups, shared by the role Permissions page and
// a person's permissions dialog so both list permissions the same way.

// Groups in the order the catalogue lists them; anything else follows, and
// rows OpenNVR does not use come last.
// i18n-ignore-start: the server's group names; permissionGroupLabel translates them
export const GROUP_ORDER = ['Admin', 'Users', 'Roles', 'Audit', 'Cameras', 'Live', 'Recordings', 'Alerts',
  'Settings', 'Network', 'AI', 'Apps', 'Workflows', 'Integrations', 'Cloud', 'System']
// i18n-ignore-end

/** A group's name as shown. `Custom` and groups a newer server adds are
 *  left to the caller and shown as sent. */
export function permissionGroupLabel(t: Translate, group: string): string {
  const key = `permissionGroup.${group.toLowerCase()}`
  const text = t(key)
  return text === key ? group : text
}

/** Everything (full_access): makes the holder an administrator, so it is
 *  never ticked by "select all". */
export const WILDCARD = 'full_access'

/** group and builtin come from the server's catalogue
 *  (core.permission_catalogue); builtin is false for a row OpenNVR does not use. */
export type Grouped = { group?: string | null; builtin?: boolean }

export function groupPermissions<P extends Grouped>(list: P[]): [string, P[]][] {
  const groups = new Map<string, P[]>()
  for (const p of list) {
    const g = p.builtin === false ? 'Custom' : (p.group || 'Custom') // i18n-ignore
    if (!groups.has(g)) groups.set(g, [])
    groups.get(g)!.push(p)
  }
  const rank = (g: string) => {
    if (g === 'Custom') return GROUP_ORDER.length + 1
    const i = GROUP_ORDER.indexOf(g)
    return i === -1 ? GROUP_ORDER.length : i
  }
  return [...groups.entries()].sort((a, b) => rank(a[0]) - rank(b[0]) || a[0].localeCompare(b[0]))
}
