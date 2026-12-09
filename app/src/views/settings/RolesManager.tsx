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

import { useEffect, useMemo, useState } from 'react'
import { Shield, ShieldPlus } from 'lucide-react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useAuth } from '../../auth/AuthContext'
import { usePermissions } from '../../hooks/usePermissions'
import { useTranslation } from '../../i18n'
import { useConfirm } from '../../components/ui/ConfirmDialog'
import { Modal } from '../../components/Modal'
import { Checkbox } from '../../components/ui/form'

type Role = {
  id: number
  name: string
  // Set on the built-in roles (admin, operator, viewer): they cannot be deleted.
  key?: string | null
  description?: string
  // Every camera, including ones added later, per tier.
  all_cameras_view?: boolean
  all_cameras_manage?: boolean
  all_cameras_hear?: boolean
  created_at?: string
  updated_at?: string | null
}

type Tiers = { view: boolean; manage: boolean; hear: boolean }
const TIERS: { key: keyof Tiers; label: string }[] = [
  { key: 'view', label: 'admin.allCamerasView' },
  { key: 'manage', label: 'admin.allCamerasManage' },
  { key: 'hear', label: 'admin.allCamerasHear' },
]
const tiersOf = (r: Role): Tiers => ({
  view: !!r.all_cameras_view, manage: !!r.all_cameras_manage, hear: !!r.all_cameras_hear,
})

type RoleForm = {
  name: string
  description?: string
}

export function RolesManager() {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const { user: me } = useAuth()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [roles, setRoles] = useState<Role[]>([])
  const [total, setTotal] = useState(0)
  const [limit, setLimit] = useState(20)
  const [page, setPage] = useState(1)
  const skip = useMemo(() => (page - 1) * limit, [page, limit])

  const [showCreateDialog, setShowCreateDialog] = useState(false)
  const [showEditDialog, setShowEditDialog] = useState(false)
  const [editing, setEditing] = useState<Role | null>(null)
  const [form, setForm] = useState<RoleForm>({ name: '', description: '' })
  const [tiers, setTiers] = useState<Tiers>({ view: false, manage: false, hear: false })

  const { hasPermission, hasAnyPermission } = usePermissions()
  // Reading roles: roles.view (or the rights that give people roles);
  // creating, renaming, deleting: roles.manage. The server refuses a role a
  // delegated administrator holds or that someone above them holds.
  const canAdmin = hasAnyPermission('roles.view', 'roles.manage', 'permissions.manage', 'users.manage')
  const canManage = hasPermission('roles.manage')

  useEffect(() => {
    if (!canAdmin) return
    ;(async () => {
      try {
        setLoading(true)
        setError(null)
        const res = await apiService.getRoles()
        const list = (res.data && (res.data as any).roles) ? (res.data as any).roles : (Array.isArray(res.data) ? res.data : [])
        setRoles(list)
        setTotal((res.data && (res.data as any).total) ? (res.data as any).total : list.length)
      } catch (e: any) {
        setError(extractApiError(e, t('admin.failedLoadRoles')))
      } finally {
        setLoading(false)
      }
    })()
  }, [canAdmin, skip, limit])

  const totalPages = Math.max(1, Math.ceil(total / limit))
  const paged = roles.slice(skip, skip + limit)

  const resetForm = () => setForm({ name: '', description: '' })

  const startCreate = () => {
    setShowCreateDialog(true)
    setEditing(null)
    resetForm()
    setError(null)
  }

  const startEdit = (r: Role) => {
    setEditing(r)
    setShowCreateDialog(false)
    setError(null)
    setForm({ name: r.name, description: r.description || '' })
    setTiers(tiersOf(r))
    setShowEditDialog(true)
  }

  const refresh = async () => {
    const res = await apiService.getRoles()
    const list = (res.data && (res.data as any).roles) ? (res.data as any).roles : (Array.isArray(res.data) ? res.data : [])
    setRoles(list)
    setTotal((res.data && (res.data as any).total) ? (res.data as any).total : list.length)
  }

  const onCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    try {
      setLoading(true)
      setError(null)
      await apiService.createRole({ name: form.name.trim(), description: form.description?.trim() || undefined })
      setShowCreateDialog(false)
      resetForm()
      await refresh()
    } catch (e: any) {
      setError(extractApiError(e, t('admin.failedCreateRole')))
    } finally {
      setLoading(false)
    }
  }

  const onUpdate = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!editing) return
    try {
      setLoading(true)
      setError(null)
      await apiService.updateRole(editing.id, { name: form.name.trim(), description: form.description?.trim() || undefined })
      const was = tiersOf(editing)
      if (TIERS.some(({ key }) => was[key] !== tiers[key])) {
        await apiService.setRoleCameras(editing.id, tiers)
      }
      setShowEditDialog(false)
      setEditing(null)
      resetForm()
      await refresh()
    } catch (e: any) {
      setError(extractApiError(e, t('admin.failedUpdateRole')))
    } finally {
      setLoading(false)
    }
  }

  const onDelete = async (r: Role) => {
    if (!(await confirm({ title: `${t('admin.confirmDeleteRole')} "${r.name}" ?`, danger: true }))) return
    try {
      setLoading(true)
      setError(null)
      await apiService.deleteRole(r.id)
      await refresh()
    } catch (e: any) {
      setError(extractApiError(e, t('admin.failedDeleteRole')))
    } finally {
      setLoading(false)
    }
  }

  if (!canAdmin) {
    return <div className="text-sm text-[var(--warn)]">{me?.is_superuser ? t('admin.only') : t('admin.needsPermission', { perm: 'roles.view' })}</div>
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <h2 className="text-base font-semibold">{t('admin.roles')}</h2>
        <div className="ml-auto flex items-center gap-2 text-sm">
          <select className="bg-[var(--panel-2)] border border-[var(--border)] px-2 py-1" value={limit} onChange={(e) => { setPage(1); setLimit(Number(e.target.value)) }}>
            {[10, 20, 50].map(n => <option key={n} value={n}>{n}/page</option>)}
          </select>
          {canManage && <button className="px-2 py-1 bg-[var(--accent)] text-white" onClick={startCreate}>{t('admin.addRole')}</button>}
        </div>
      </div>

      {error && <div className="text-sm text-[var(--danger)]">{error}</div>}

      {/* Create Role Dialog */}
      {showCreateDialog && (
        <Modal
          open
          title={<><ShieldPlus size={18} /> {t('admin.addNewRole')}</>}
          onClose={() => { setShowCreateDialog(false); resetForm(); setError(null) }}
          widthClassName="w-[calc(100vw-2rem)] max-w-md"
          bodyClassName="p-0 flex flex-col"
          closeOnBackdrop={false}
        >
        <form onSubmit={onCreate} className="flex flex-col flex-1 min-h-0">
          <div className="p-4 overflow-auto flex-1 space-y-4">
            {error && (
              <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">{error}</div>
            )}
            <label className="flex flex-col gap-1">
              <span className="text-xs text-[var(--text-dim)]">{t('admin.name')} *</span>
              <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" placeholder="e.g., operator" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required minLength={1} maxLength={50} />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-[var(--text-dim)]">{t('admin.description')}</span>
              <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" value={form.description || ''} onChange={(e) => setForm({ ...form, description: e.target.value })} />
            </label>
          </div>
          <div className="flex items-center justify-end gap-2 p-4 border-t border-[var(--border)]">
            <button type="button" className="px-4 py-2 text-sm border border-[var(--border)] hover:bg-[var(--panel-2)]" onClick={() => { setShowCreateDialog(false); resetForm(); setError(null) }}>{t('admin.cancel')}</button>
            <button type="submit" className="px-4 py-2 text-sm bg-[var(--accent)] text-white disabled:opacity-50" disabled={loading}>{loading ? `${t('common.loading')}` : t('admin.createRole')}</button>
          </div>
        </form>
        </Modal>
      )}

      {/* Edit Role Dialog */}
      {showEditDialog && editing && (
        <Modal
          open
          title={<><Shield size={18} /> {t('admin.editRole')}: {editing.name}</>}
          onClose={() => { setShowEditDialog(false); setEditing(null); resetForm(); setError(null) }}
          widthClassName="w-[calc(100vw-2rem)] max-w-md"
          bodyClassName="p-0 flex flex-col"
          closeOnBackdrop={false}
        >
        <form onSubmit={onUpdate} className="flex flex-col flex-1 min-h-0">
          <div className="p-4 overflow-auto flex-1 space-y-4">
            {error && (
              <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">{error}</div>
            )}
            <label className="flex flex-col gap-1">
              <span className="text-xs text-[var(--text-dim)]">{t('admin.name')} *</span>
              <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required minLength={1} maxLength={50} />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-[var(--text-dim)]">{t('admin.description')}</span>
              <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" value={form.description || ''} onChange={(e) => setForm({ ...form, description: e.target.value })} />
            </label>
            <fieldset className="flex flex-col gap-2" data-testid="role-all-cameras">
              <legend className="text-xs text-[var(--text-dim)]">{t('admin.allCameras')}</legend>
              <div className="flex flex-wrap gap-4">
                {TIERS.map(({ key, label }) => (
                  <Checkbox
                    key={key}
                    className="!items-center !text-[13px]"
                    label={t(label)}
                    checked={tiers[key]}
                    disabled={loading}
                    onChange={(e) => setTiers((cur) => ({ ...cur, [key]: e.target.checked }))}
                  />
                ))}
              </div>
              <span className="text-xs text-[var(--text-dim)]">{t('admin.allCamerasHint')}</span>
            </fieldset>
          </div>
          <div className="flex items-center justify-end gap-2 p-4 border-t border-[var(--border)]">
            <button type="button" className="px-4 py-2 text-sm border border-[var(--border)] hover:bg-[var(--panel-2)]" onClick={() => { setShowEditDialog(false); setEditing(null); resetForm(); setError(null) }}>{t('admin.cancel')}</button>
            <button type="submit" className="px-4 py-2 text-sm bg-[var(--accent)] text-white disabled:opacity-50" disabled={loading}>{loading ? `${t('common.loading')}` : t('admin.updateRole')}</button>
          </div>
        </form>
        </Modal>
      )}

      <div className="overflow-auto border border-[var(--border)]">
        <table className="w-full text-sm">
          <thead className="bg-[var(--panel-2)] text-left">
            <tr>
              <th className="p-2">{t('admin.name')}</th>
              <th className="p-2">{t('admin.description')}</th>
              <th className="p-2">{t('admin.allCameras')}</th>
              <th className="p-2">{t('admin.actions')}</th>
            </tr>
          </thead>
          <tbody>
            {paged.map((r) => (
              <tr key={r.id} className="odd:bg-[var(--bg-2)] even:bg-[var(--panel)]">
                <td className="p-2">{r.name}</td>
                <td className="p-2">{r.description || ''}</td>
                <td className="p-2 text-xs">
                  {TIERS.some(({ key }) => tiersOf(r)[key])
                    ? TIERS.filter(({ key }) => tiersOf(r)[key]).map(({ label }) => t(label)).join(', ')
                    : <span className="text-[var(--text-dim)]">{t('admin.allCamerasNone')}</span>}
                </td>
                <td className="p-2 space-x-2">
                  {canManage && <button className="px-2 py-1 border border-[var(--border)] bg-[var(--panel-2)]" onClick={() => startEdit(r)}>{t('admin.edit')}</button>}
                  {r.key
                    ? <span className="text-xs text-[var(--text-dim)]" title={t('admin.builtinRoleHint')}>{t('admin.builtinRole')}</span>
                    : canManage && <button className="px-2 py-1 border border-[var(--border)] bg-[var(--panel-2)]" onClick={() => onDelete(r)}>{t('admin.delete')}</button>}
                </td>
              </tr>
            ))}
            {paged.length === 0 && (
              <tr>
                <td colSpan={4} className="p-3 text-center text-[var(--text-dim)]">{t('admin.noRoles')}</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="flex items-center gap-2 text-sm">
        <button className="px-2 py-1 border border-[var(--border)] bg-[var(--panel-2)]" disabled={page <= 1} onClick={() => setPage((p) => Math.max(1, p - 1))}>{t('admin.previous')}</button>
        <span>{t('admin.page')} {page} / {totalPages}</span>
        <button className="px-2 py-1 border border-[var(--border)] bg-[var(--panel-2)]" disabled={page >= totalPages} onClick={() => setPage((p) => p + 1)}>{t('admin.next')}</button>
      </div>
    </div>
  )
}


