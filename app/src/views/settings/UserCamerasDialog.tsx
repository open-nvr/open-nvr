// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// One user's cameras: the camera groups they are given (superusers change
// these), what their roles give them (read only: it belongs to the role),
// and their own grant on each camera (#1154, step 4: view, manage, hear,
// and what they can actually do once their permissions are counted too).
// A box beyond what the editor holds on that camera stays off; clearing
// every box removes the grant. Changes wait for Save.

import { useCallback, useEffect, useMemo, useState } from 'react'
import { Video } from 'lucide-react'
import { Modal } from '../../components/Modal'
import { Button } from '../../components/ui'
import { Checkbox } from '../../components/ui/form'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useTranslation } from '../../i18n'
import { canTurnOn, grantChanges, NO_GRANT, type CameraAccessRow, type Grant } from '../../lib/cameraGrants'
import { AccessRows, sameAccess, type AccessItem } from '../../components/ui/AccessRows'
import { groupOptions } from './RoleCamerasDialog'
import { usePermissions } from '../../hooks/usePermissions'

type GroupRow = { group_id: number; name: string; key?: string | null; view: boolean; manage: boolean; hear: boolean }
type FromRole = { role_id: number; role_name: string; groups: GroupRow[]; cameras: { camera_id: number; name: string; view: boolean; manage: boolean; hear: boolean }[] }
type GroupInfo = { id: number; name: string; key?: string | null; camera_count: number }

type Props = {
  user: { id: number; username: string }
  onClose: () => void
}

const BOXES: Array<{ key: keyof Grant; label: string }> = [
  { key: 'can_view', label: 'camera.canView' },
  { key: 'can_manage', label: 'camera.canManage' },
  { key: 'can_hear', label: 'camera.canHear' },
]

export function UserCamerasDialog({ user, onClose }: Props) {
  const { t } = useTranslation()
  const [rows, setRows] = useState<CameraAccessRow[] | null>(null)
  const [edits, setEdits] = useState<Record<number, Grant>>({})
  const [filter, setFilter] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const { isAdmin } = usePermissions()
  const canEditGroups = isAdmin
  // Camera groups: what exists, what the person holds, and what their roles give.
  const [allGroups, setAllGroups] = useState<GroupInfo[] | null>(null)
  const [heldGroups, setHeldGroups] = useState<AccessItem[]>([])
  const [draftGroups, setDraftGroups] = useState<AccessItem[]>([])
  const [fromRoles, setFromRoles] = useState<FromRole[]>([])

  const load = useCallback(async () => {
    try {
      const { data } = await apiService.userCameras(user.id)
      setRows(data.cameras ?? [])
    } catch (e) {
      setError(extractApiError(e, t('userCams.loadFailed')))
    }
    try {
      const [g, a] = await Promise.all([apiService.getCameraGroups(), apiService.getUserCameraGroups(user.id)])
      setAllGroups(g.data.groups ?? [])
      const held = (a.data.groups as GroupRow[]).map((r) => ({ id: r.group_id, view: r.view, manage: r.manage, hear: r.hear }))
      setHeldGroups(held)
      setDraftGroups(held)
      setFromRoles(a.data.from_roles ?? [])
    } catch {
      // Without roles.view / users.view / cameras.assign the groups stay hidden.
      setAllGroups(null)
    }
  }, [user.id, t])

  useEffect(() => { load() }, [load])

  const changes = useMemo(() => grantChanges(rows ?? [], edits), [rows, edits])
  const groupsDirty = !sameAccess(draftGroups, heldGroups)
  const pending = changes.length + (groupsDirty ? 1 : 0)
  const shown = useMemo(() => {
    const q = filter.trim().toLowerCase()
    return (rows ?? []).filter((r) => !q || r.name.toLowerCase().includes(q))
  }, [rows, filter])

  const save = async () => {
    setBusy(true)
    setError(null)
    let failed = 0
    let firstError: string | null = null
    if (groupsDirty) {
      try {
        await apiService.setUserCameraGroups(user.id, draftGroups.map((g) => ({ group_id: g.id, view: g.view, manage: g.manage, hear: g.hear })))
      } catch (e) {
        failed++
        firstError = extractApiError(e, t('userCams.saveFailed'))
      }
    }
    for (const c of changes) {
      try {
        if (c.action === 'revoke') await apiService.revokeCameraPermission(c.camera_id, user.id)
        else await apiService.assignCameraPermission(c.camera_id, { user_id: user.id, ...c.grant })
      } catch (e) {
        failed++
        firstError = firstError ?? extractApiError(e, t('userCams.saveFailed'))
      }
    }
    setEdits({})
    await load()
    if (failed) setError(t('userCams.partial', { failed, total: pending, reason: firstError ?? '' }))
    setBusy(false)
    if (!failed) onClose()
  }

  const tierText = (g: { view: boolean; manage: boolean; hear: boolean }) =>
    (['view', 'manage', 'hear'] as const).filter((k) => g[k]).map((k) => t(`cameraGroups.tier.${k}`)).join(', ')
  const roleLines = fromRoles.flatMap((r) => [
    ...r.groups.map((g) => ({ key: `${r.role_id}-g${g.group_id}`, role: r.role_name, what: g.name, tiers: tierText(g) })),
    ...r.cameras.map((c) => ({ key: `${r.role_id}-c${c.camera_id}`, role: r.role_name, what: c.name, tiers: tierText(c) })),
  ])

  const can = (r: CameraAccessRow) => {
    const e = r.effective
    const parts = [
      e.live ? t('userCams.watchLive') : e.view ? t('userCams.see') : null,
      e.manage ? t('userCams.manage') : null,
      e.hear ? t('userCams.hear') : null,
    ].filter(Boolean)
    return parts.length ? parts.join(' · ') : t('userCams.nothing')
  }

  return (
    <Modal
      open
      title={<span className="font-semibold flex items-center gap-2"><Video size={18} /> {t('userCams.title', { user: user.username })}</span>}
      onClose={onClose}
      widthClassName="w-[calc(100vw-2rem)] max-w-3xl"
      closeOnBackdrop={false}
      data-testid="user-cameras-dialog"
    >
      <div className="space-y-3 p-1">
        {error && (
          <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">{error}</div>
        )}
        {allGroups && (
          <section className="space-y-2">
            <h3 className="text-sm font-semibold">{t('access.groups')}</h3>
            <AccessRows
              items={draftGroups}
              options={groupOptions(allGroups, t)}
              onChange={setDraftGroups}
              readOnly={!canEditGroups || busy}
              addPlaceholder={t('access.addGroup')}
              emptyText={t('access.noGroupsPerson')}
              testId="user-groups"
            />
            <div className="text-xs text-[var(--text-dim)]" data-testid="user-from-roles">
              <div className="mb-1 font-medium text-[var(--text)]">{t('access.fromRoles')}</div>
              {roleLines.length === 0 ? t('access.fromRolesNone') : (
                <ul className="space-y-0.5">
                  {roleLines.map((l) => (
                    <li key={l.key}>{t('access.fromRoleLine', { role: l.role, what: l.what, tiers: l.tiers })}</li>
                  ))}
                </ul>
              )}
            </div>
          </section>
        )}
        <h3 className="text-sm font-semibold">{t('access.cameras')}</h3>
        <p className="text-xs text-[var(--text-dim)]">{t('userCams.intro')}</p>
        <input
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder={t('userCams.search')}
          aria-label={t('userCams.search')}
          className="w-full bg-[var(--bg-2)] border border-[var(--border)] px-3 py-1.5 text-sm"
        />
        {rows === null ? (
          <div className="text-sm text-[var(--text-dim)]">{t('userPerms.loading')}</div>
        ) : rows.length === 0 ? (
          <div className="text-sm text-[var(--text-dim)]">{t('userCams.none')}</div>
        ) : (
          <div className="max-h-[55vh] overflow-y-auto border border-[var(--border)]">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-[var(--panel-2)] text-left">
                <tr>
                  <th className="p-2">{t('userCams.camera')}</th>
                  <th className="p-2">{t('userCams.access')}</th>
                  <th className="p-2">{t('userCams.canDo')}</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((r) => {
                  const current = edits[r.camera_id] ?? r.grant ?? NO_GRANT
                  const dirty = edits[r.camera_id] !== undefined
                  return (
                    <tr key={r.camera_id} className="odd:bg-[var(--bg-2)] even:bg-[var(--panel)]" data-testid={`cam-row-${r.camera_id}`}>
                      <td className="p-2">{r.name}</td>
                      <td className="p-2">
                        <div className="flex flex-wrap items-center gap-3">
                          {BOXES.map(({ key, label }) => (
                            <Checkbox
                              key={key}
                              className="!items-center !text-[13px]"
                              label={t(label)}
                              checked={current[key]}
                              disabled={busy || !r.editable || !canTurnOn(r, key, current)}
                              title={!r.editable ? t('userCams.locked') : !canTurnOn(r, key, current) ? t('userCams.beyondYou') : undefined}
                              onChange={(e) => setEdits((all) => ({ ...all, [r.camera_id]: { ...current, [key]: e.target.checked } }))}
                            />
                          ))}
                          {r.is_owner && (
                            <span className="text-xs text-[var(--text-dim)]">{t('userCams.owner')}</span>
                          )}
                        </div>
                      </td>
                      <td className="p-2 text-xs text-[var(--text-dim)]">{dirty ? t('userPerms.unsaved') : can(r)}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
        <div className="flex items-center justify-between gap-2 border-t border-[var(--border)] pt-3">
          <span className="text-xs text-[var(--text-dim)]">{pending ? t('userPerms.pending', { count: pending }) : ''}</span>
          <div className="flex gap-2">
            {pending > 0 && <Button variant="outline" onClick={() => { setEdits({}); setDraftGroups(heldGroups) }} disabled={busy}>{t('userPerms.discard')}</Button>}
            <Button variant="outline" onClick={onClose}>{t('userPerms.close')}</Button>
            <Button variant="primary" onClick={save} disabled={busy || pending === 0} data-testid="user-cameras-save">
              {busy ? t('userPerms.saving') : t('userPerms.save')}
            </Button>
          </div>
        </div>
      </div>
    </Modal>
  )
}
