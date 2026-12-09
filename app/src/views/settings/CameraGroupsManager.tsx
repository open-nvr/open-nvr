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

// Camera groups (RBAC P6-1): named sets of cameras ("Floor 2", "Entrances")
// that roles and people reach per tier, like a grant on every camera in the
// group, including cameras added to it later. Superusers change them;
// people who administer access can read them.

import { useEffect, useMemo, useState } from 'react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useAuth } from '../../auth/AuthContext'
import { usePermissions } from '../../hooks/usePermissions'
import { useSnackbar } from '../../components/Snackbar'
import { useConfirm } from '../../components/ui/ConfirmDialog'
import { useTranslation } from '../../i18n'

type Tiers = { view: boolean; manage: boolean; hear: boolean }
type Group = {
  id: number
  name: string
  description?: string | null
  cameras: { id: number; name: string }[]
  roles: ({ role_id: number; role_name: string } & Tiers)[]
  users: ({ user_id: number; username: string } & Tiers)[]
}
const NO_TIERS: Tiers = { view: false, manage: false, hear: false }
const TIER_KEYS: (keyof Tiers)[] = ['view', 'manage', 'hear']
const input = 'bg-[var(--bg-2)] border border-[var(--border)] px-2 py-1 text-sm'

export function CameraGroupsManager() {
  const { t } = useTranslation()
  const { showSuccess } = useSnackbar()
  const confirm = useConfirm()
  const { user: me } = useAuth()
  const { hasAnyPermission } = usePermissions()
  const canRead = hasAnyPermission('roles.view', 'users.view', 'cameras.assign')
  const canEdit = !!me?.is_superuser
  const [groups, setGroups] = useState<Group[]>([])
  const [allCameras, setAllCameras] = useState<{ id: number; name: string }[]>([])
  const [roles, setRoles] = useState<{ id: number; name: string }[]>([])
  const [users, setUsers] = useState<{ id: number; username: string }[]>([])
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // The group being edited (name, description, cameras), or a new one.
  const [draft, setDraft] = useState<{ id: number | null; name: string; description: string; camera_ids: number[] } | null>(null)
  const [addUserId, setAddUserId] = useState<number | ''>('')

  const tierLabel: Record<keyof Tiers, string> = {
    view: t('cameraGroups.tier.view'), manage: t('cameraGroups.tier.manage'), hear: t('cameraGroups.tier.hear'),
  }

  const load = async () => {
    try {
      const { data } = await apiService.getCameraGroups()
      setGroups(data.groups || [])
      if (data.cameras) setAllCameras(data.cameras)
    } catch (e) {
      setError(extractApiError(e, t('cameraGroups.failedLoad')))
    }
  }

  useEffect(() => {
    if (!canRead) return
    void load()
    if (canEdit) {
      apiService.getRoles().then(({ data }) => setRoles((data as any).roles ?? data ?? [])).catch(() => undefined)
      apiService.getUsers({ limit: 500, active_only: true }).then(({ data }) => setUsers(data.users ?? [])).catch(() => undefined)
    }
  }, [canRead, canEdit])

  const selected = useMemo(() => groups.find((g) => g.id === selectedId) ?? null, [groups, selectedId])

  const run = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true)
    setError(null)
    try {
      await fn()
      showSuccess(done)
      await load()
    } catch (e) {
      setError(extractApiError(e, t('cameraGroups.failedSave')))
    } finally {
      setBusy(false)
    }
  }

  const saveDraft = () => {
    if (!draft || !draft.name.trim()) return
    const body = { name: draft.name.trim(), description: draft.description.trim(), camera_ids: draft.camera_ids }
    void run(async () => {
      if (draft.id == null) {
        const { data } = await apiService.createCameraGroup(body)
        setSelectedId(data.id)
      } else {
        await apiService.updateCameraGroup(draft.id, body)
      }
      setDraft(null)
    }, t('cameraGroups.saved'))
  }

  const remove = async (g: Group) => {
    if (!(await confirm({ title: t('cameraGroups.confirmDelete', { name: g.name }), confirmLabel: t('cameraGroups.delete'), danger: true }))) return
    void run(async () => { await apiService.deleteCameraGroup(g.id); setSelectedId(null) }, t('cameraGroups.deleted'))
  }

  const setRoleTier = (g: Group, roleId: number, tiers: Tiers) =>
    void run(() => apiService.setCameraGroupRole(g.id, roleId, tiers), t('cameraGroups.saved'))
  const setUserTier = (g: Group, userId: number, tiers: Tiers) =>
    void run(() => apiService.setCameraGroupUser(g.id, userId, tiers), t('cameraGroups.saved'))

  if (!canRead) return <div className="text-sm text-[var(--warn)]">{t('admin.needsPermission', { perm: 'roles.view' })}</div>

  const tierBoxes = (current: Tiers, onChange: (next: Tiers) => void, testid: string) => (
    <div className="flex gap-3" data-testid={testid}>
      {TIER_KEYS.map((k) => (
        <label key={k} className="flex items-center gap-1">
          <input type="checkbox" className="accent-[var(--accent)]" checked={current[k]} disabled={!canEdit || busy}
            onChange={(e) => {
              const next = { ...current, [k]: e.target.checked }
              // Hearing needs sight; managing a camera you cannot see is not offered either.
              if (k === 'view' && !e.target.checked) { next.hear = false; next.manage = false }
              if ((k === 'hear' || k === 'manage') && e.target.checked) next.view = true
              onChange(next)
            }} />
          {tierLabel[k]}
        </label>
      ))}
    </div>
  )

  return (
    <div className="space-y-3 text-sm" data-testid="camera-groups">
      <div className="flex items-center gap-2">
        <h2 className="text-base font-semibold">{t('cameraGroups.title')}</h2>
        {canEdit && (
          <button type="button" className="ml-auto px-2 py-1 bg-[var(--accent)] text-white" disabled={busy}
            onClick={() => setDraft({ id: null, name: '', description: '', camera_ids: [] })}>
            {t('cameraGroups.add')}
          </button>
        )}
      </div>
      <div className="text-xs text-[var(--text-dim)]">{t('cameraGroups.intro')}</div>
      {error && <div className="text-[var(--danger)]">{error}</div>}

      {draft && (
        <fieldset className="border border-[var(--border)] p-3 space-y-2">
          <legend className="px-1 font-semibold">{draft.id == null ? t('cameraGroups.add') : t('cameraGroups.edit')}</legend>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <label className="flex flex-col gap-1">
              <span className="text-xs text-[var(--text-dim)]">{t('cameraGroups.name')}</span>
              <input className={input} value={draft.name} maxLength={100} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-[var(--text-dim)]">{t('cameraGroups.description')}</span>
              <input className={input} value={draft.description} maxLength={255} onChange={(e) => setDraft({ ...draft, description: e.target.value })} />
            </label>
          </div>
          <div className="text-xs text-[var(--text-dim)]">{t('cameraGroups.cameras')}</div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-1 max-h-60 overflow-y-auto">
            {allCameras.map((c) => (
              <label key={c.id} className="flex items-center gap-1">
                <input type="checkbox" className="accent-[var(--accent)]" checked={draft.camera_ids.includes(c.id)}
                  onChange={(e) => setDraft({ ...draft, camera_ids: e.target.checked ? [...draft.camera_ids, c.id] : draft.camera_ids.filter((id) => id !== c.id) })} />
                {c.name}
              </label>
            ))}
          </div>
          <div className="flex gap-2">
            <button type="button" className="px-2 py-1 bg-[var(--accent)] text-white disabled:opacity-50" disabled={busy || !draft.name.trim()} onClick={saveDraft}>{t('admin.save')}</button>
            <button type="button" className="px-2 py-1 border border-[var(--border)]" onClick={() => setDraft(null)}>{t('common.cancel')}</button>
          </div>
        </fieldset>
      )}

      <div className="flex flex-col md:flex-row gap-3">
        <ul className="md:w-64 shrink-0 border border-[var(--border)]">
          {groups.map((g) => (
            <li key={g.id}>
              <button type="button" onClick={() => setSelectedId(g.id)}
                className={`w-full text-left px-2 py-2 ${g.id === selectedId ? 'bg-[var(--panel-2)]' : 'hover:bg-[var(--panel-2)]'}`}>
                <div className="font-medium">{g.name}</div>
                <div className="text-xs text-[var(--text-dim)]">{t('cameraGroups.cameraCount', { count: g.cameras.length })}</div>
              </button>
            </li>
          ))}
          {groups.length === 0 && <li className="p-2 text-[var(--text-dim)]">{t('cameraGroups.none')}</li>}
        </ul>

        {selected && (
          <div className="flex-1 min-w-0 space-y-3">
            <div className="flex items-center gap-2">
              <h3 className="font-semibold">{selected.name}</h3>
              {canEdit && (
                <>
                  <button type="button" className="ml-auto px-2 py-1 border border-[var(--border)]"
                    onClick={() => setDraft({ id: selected.id, name: selected.name, description: selected.description ?? '', camera_ids: selected.cameras.map((c) => c.id) })}>
                    {t('cameraGroups.edit')}
                  </button>
                  <button type="button" className="px-2 py-1 border border-[var(--danger)] text-[var(--danger)]" onClick={() => void remove(selected)}>{t('cameraGroups.delete')}</button>
                </>
              )}
            </div>
            {selected.description && <div className="text-[var(--text-dim)]">{selected.description}</div>}
            <div>{selected.cameras.map((c) => c.name).join(', ') || <span className="text-[var(--text-dim)]">{t('cameraGroups.noCameras')}</span>}</div>

            <fieldset className="border border-[var(--border)] p-2 space-y-2">
              <legend className="px-1 font-semibold">{t('cameraGroups.roles')}</legend>
              {(canEdit ? roles.map((r) => ({ id: r.id, name: r.name })) : selected.roles.map((r) => ({ id: r.role_id, name: r.role_name }))).map((r) => {
                const cur = selected.roles.find((x) => x.role_id === r.id) ?? NO_TIERS
                return (
                  <div key={r.id} className="flex flex-wrap items-center gap-3">
                    <span className="w-40 truncate">{r.name}</span>
                    {tierBoxes({ view: cur.view, manage: cur.manage, hear: cur.hear }, (next) => setRoleTier(selected, r.id, next), `group-role-${r.id}`)}
                  </div>
                )
              })}
            </fieldset>

            <fieldset className="border border-[var(--border)] p-2 space-y-2">
              <legend className="px-1 font-semibold">{t('cameraGroups.people')}</legend>
              {selected.users.map((u) => (
                <div key={u.user_id} className="flex flex-wrap items-center gap-3">
                  <span className="w-40 truncate">{u.username}</span>
                  {tierBoxes({ view: u.view, manage: u.manage, hear: u.hear }, (next) => setUserTier(selected, u.user_id, next), `group-user-${u.user_id}`)}
                </div>
              ))}
              {selected.users.length === 0 && <div className="text-[var(--text-dim)]">{t('cameraGroups.noPeople')}</div>}
              {canEdit && (
                <div className="flex items-center gap-2">
                  <select className={input} value={addUserId} onChange={(e) => setAddUserId(e.target.value ? Number(e.target.value) : '')}>
                    <option value="">{t('cameraGroups.pickPerson')}</option>
                    {users.filter((u) => !selected.users.some((x) => x.user_id === u.id)).map((u) => <option key={u.id} value={u.id}>{u.username}</option>)}
                  </select>
                  <button type="button" className="px-2 py-1 border border-[var(--border)] disabled:opacity-50" disabled={addUserId === '' || busy}
                    onClick={() => { if (addUserId !== '') { setUserTier(selected, addUserId, { view: true, manage: false, hear: false }); setAddUserId('') } }}>
                    {t('cameraGroups.addPerson')}
                  </button>
                </div>
              )}
            </fieldset>
          </div>
        )}
      </div>
    </div>
  )
}
