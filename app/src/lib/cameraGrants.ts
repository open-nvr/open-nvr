// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/** One user's access to one camera, as GET /users/{id}/cameras gives it (#1154). */
export type Grant = { can_view: boolean; can_manage: boolean; can_hear: boolean }

export type CameraAccessRow = {
  camera_id: number
  name: string
  is_owner: boolean
  grant: Grant | null
  effective: { view: boolean; live: boolean; manage: boolean; hear: boolean }
  editable: boolean
  /** The most the person editing may turn on here. */
  may_give: { view: boolean; manage: boolean; hear: boolean }
}

export const NO_GRANT: Grant = { can_view: false, can_manage: false, can_hear: false }

export type GrantChange =
  | { camera_id: number; action: 'assign'; grant: Grant }
  | { camera_id: number; action: 'revoke' }

const same = (a: Grant, b: Grant) =>
  a.can_view === b.can_view && a.can_manage === b.can_manage && a.can_hear === b.can_hear

/** The requests that turn the saved grants into the edited ones: an edit
 *  with every box clear removes the grant, and an edit put back to the
 *  saved value is no change. */
export function grantChanges(rows: CameraAccessRow[], edits: Record<number, Grant>): GrantChange[] {
  const out: GrantChange[] = []
  for (const r of rows) {
    const want = edits[r.camera_id]
    if (!want || !r.editable) continue
    const was = r.grant ?? NO_GRANT
    if (same(want, was)) continue
    if (same(want, NO_GRANT)) {
      if (r.grant) out.push({ camera_id: r.camera_id, action: 'revoke' })
    } else {
      out.push({ camera_id: r.camera_id, action: 'assign', grant: want })
    }
  }
  return out
}

/** Whether a box may be ticked: on already, or within what the editor may give. */
export function canTurnOn(r: CameraAccessRow, key: keyof Grant, current: Grant): boolean {
  if (current[key]) return true
  const was = (r.grant ?? NO_GRANT)[key]
  if (was) return true
  return { can_view: r.may_give.view, can_manage: r.may_give.manage, can_hear: r.may_give.hear }[key]
}
