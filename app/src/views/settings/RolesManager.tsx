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
import { Copy, Lock, Pencil, Shield, ShieldCheck, ShieldPlus, Trash2, Video } from 'lucide-react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { usePermissions } from '../../hooks/usePermissions'
import { useTranslation } from '../../i18n'
import { useConfirm } from '../../components/ui/ConfirmDialog'
import { Modal } from '../../components/Modal'
import { RoleCamerasDialog } from './RoleCamerasDialog'
import { Pagination } from '../../components/ui/Pagination'
import { SearchBox } from '../../components/ui/SearchBox'
import { useClientPager } from '../../hooks/useClientPager'

type Role = {
  id: number
  name: string
  // Set on the built-in roles (admin, operator, viewer): they cannot be deleted.
  key?: string | null
  description?: string
  created_at?: string
  updated_at?: string | null
}

// What a role is given, for the table: groups and single cameras that
// at least let it see. null: not loaded.
type CamSummary = { all: boolean; groups: number; cameras: number }

type RoleForm = {
  name: string
  description?: string
}

export function RolesManager() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  // Open the Permissions tab on this role, to see and assign what it may do.
  const openPermissions = (roleId: number) => navigate(`/rbac/permissions?role=${roleId}`)
  // How many permissions each role holds (null = full access), shown as a link.
  const [permCounts, setPermCounts] = useState<Record<number, number | null>>({})
  const confirm = useConfirm()
  const { isAdmin } = usePermissions()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [roles, setRoles] = useState<Role[]>([])
  const [search, setSearch] = useState('')

  const [showCreateDialog, setShowCreateDialog] = useState(false)
  const [showEditDialog, setShowEditDialog] = useState(false)
  const [editing, setEditing] = useState<Role | null>(null)
  // Duplicating: the role the new one starts from (its permissions).
  const [copyFrom, setCopyFrom] = useState<Role | null>(null)
  const [form, setForm] = useState<RoleForm>({ name: '', description: '' })
  const [camerasFor, setCamerasFor] = useState<Role | null>(null)
  const [camSummary, setCamSummary] = useState<Record<number, CamSummary>>({})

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
      } catch (e: any) {
        setError(extractApiError(e, t('admin.failedLoadRoles')))
      } finally {
        setLoading(false)
      }
    })()
  }, [canAdmin])

  // Every role is loaded; search and paging happen here.
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return q ? roles.filter((r) => `${r.name} ${r.description ?? ''}`.toLowerCase().includes(q)) : roles
  }, [roles, search])
  const pager = useClientPager(filtered, 20)
  const paged = pager.slice

  const resetForm = () => setForm({ name: '', description: '' })

  const startCreate = () => {
    setShowCreateDialog(true)
    setEditing(null)
    setCopyFrom(null)
    resetForm()
    setError(null)
  }

  // Built-in roles cannot be changed; a copy of one can.
  const startDuplicate = (r: Role) => {
    setShowCreateDialog(true)
    setEditing(null)
    setCopyFrom(r)
    setForm({ name: t('admin.duplicateRoleName', { name: r.name }).slice(0, 50), description: r.description || '' })
    setError(null)
  }
  const closeCreate = () => { setShowCreateDialog(false); setCopyFrom(null); resetForm(); setError(null) }

  // The Permissions page links here (?duplicate=<id>) from a built-in role.
  const [params, setParams] = useSearchParams()
  const duplicateId = Number(params.get('duplicate')) || null
  useEffect(() => {
    if (!duplicateId || !canManage) return
    const r = roles.find((x) => x.id === duplicateId)
    if (!r) return
    startDuplicate(r)
    setParams((cur) => { const n = new URLSearchParams(cur); n.delete('duplicate'); return n }, { replace: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [duplicateId, roles, canManage])

  // Count each role's permissions for the table (a role with full_access
  // holds everything, shown as such). Few roles, so one call each is fine.
  useEffect(() => {
    let live = true
    roles.forEach((r) => {
      apiService.getRolePermissions(r.id)
        .then((res) => {
          const list: { name: string }[] = (res.data as any)?.permissions ?? (Array.isArray(res.data) ? res.data : [])
          if (live) setPermCounts((c) => ({ ...c, [r.id]: list.some((p) => p.name === 'full_access') ? null : list.length }))
        })
        .catch(() => { /* the link still works without a count */ })
    })
    return () => { live = false }
  }, [roles])

  // What each role is given in cameras, for the Cameras column.
  const loadCamSummary = (list: Role[]) => {
    list.forEach((r) => {
      apiService.getRoleCameraAccess(r.id)
        .then((res) => {
          const groups = (res.data.groups ?? []) as { key?: string | null; view: boolean }[]
          const cams = (res.data.cameras ?? []) as { view: boolean }[]
          setCamSummary((c) => ({ ...c, [r.id]: {
            all: groups.some((g) => g.key === 'all' && g.view),
            groups: groups.filter((g) => g.key !== 'all').length,
            cameras: cams.length,
          } }))
        })
        .catch(() => { /* the link still opens the dialog */ })
    })
  }
  useEffect(() => { loadCamSummary(roles) }, [roles])
  const camSummaryText = (s?: CamSummary) => {
    if (!s) return '…'
    if (s.all) return t('access.allCameras')
    const parts = [
      s.groups ? t('access.groupCount', { count: s.groups }) : null,
      s.cameras ? t('access.cameraCount', { count: s.cameras }) : null,
    ].filter(Boolean)
    return parts.length ? parts.join(' · ') : t('access.noneGiven')
  }

  const startEdit = (r: Role) => {
    setEditing(r)
    setShowCreateDialog(false)
    setError(null)
    setForm({ name: r.name, description: r.description || '' })
    setShowEditDialog(true)
  }

  const refresh = async () => {
    const res = await apiService.getRoles()
    const list = (res.data && (res.data as any).roles) ? (res.data as any).roles : (Array.isArray(res.data) ? res.data : [])
    setRoles(list)
  }

  const onCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    try {
      setLoading(true)
      setError(null)
      const { data: created } = await apiService.createRole({
        name: form.name.trim(), description: form.description?.trim() || undefined,
        ...(copyFrom ? { copy_from: copyFrom.id } : {}),
      })
      setShowCreateDialog(false)
      setCopyFrom(null)
      resetForm()
      await refresh()
      // Next: giving the new role permissions (or changing the copied ones).
      if ((created as any)?.id) openPermissions((created as any).id)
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

  const iconBtn = 'grid h-8 w-8 place-items-center rounded text-[var(--text-dim)] hover:text-[var(--text)] hover:bg-[var(--panel-2)] transition-colors'

  if (!canAdmin) {
    return <div className="text-sm text-[var(--warn)]">{isAdmin ? t('admin.only') : t('admin.needsPermission', { perm: 'roles.view' })}</div>
  }

  return (
    // Fills the panel like Users: only the table scrolls, the pager stays.
    <div className="flex h-full min-h-0 flex-col gap-2">
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        <h2 className="text-base font-semibold">{t('admin.roles')}</h2>
        {/* Search on the left and actions on the right, on every list page. */}
        <SearchBox className="w-56 max-sm:w-full" value={search} onChange={(v) => { setSearch(v); pager.reset() }}
          placeholder={t('admin.searchRoles')} testId="roles-search" />
        <div className="ml-auto flex flex-wrap items-center gap-2 text-sm">
          {canManage && <button className="h-8 px-3 bg-[var(--accent)] text-white" onClick={startCreate}>{t('admin.addRole')}</button>}
        </div>
      </div>

      {error && <div className="text-sm text-[var(--danger)]">{error}</div>}

      {/* Create Role Dialog */}
      {showCreateDialog && (
        <Modal
          open
          title={copyFrom
            ? <><Copy size={18} /> {t('admin.duplicateRoleTitle', { name: copyFrom.name })}</>
            : <><ShieldPlus size={18} /> {t('admin.addNewRole')}</>}
          onClose={closeCreate}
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
              <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" placeholder={t('rolesManager.namePlaceholder')} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required minLength={1} maxLength={50} />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-[var(--text-dim)]">{t('admin.description')}</span>
              <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" value={form.description || ''} onChange={(e) => setForm({ ...form, description: e.target.value })} />
            </label>
            {copyFrom && <p className="text-xs text-[var(--text-dim)]" data-testid="role-duplicate-note">{t('admin.duplicateRoleNote', { name: copyFrom.name })}</p>}
          </div>
          <div className="flex items-center justify-end gap-2 p-4 border-t border-[var(--border)]">
            <button type="button" className="px-4 py-2 text-sm border border-[var(--border)] hover:bg-[var(--panel-2)]" onClick={closeCreate}>{t('admin.cancel')}</button>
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
          </div>
          <div className="flex items-center justify-end gap-2 p-4 border-t border-[var(--border)]">
            <button type="button" className="mr-auto inline-flex items-center gap-1.5 text-sm text-[var(--accent)] hover:underline" onClick={() => { const id = editing.id; setShowEditDialog(false); setEditing(null); resetForm(); openPermissions(id) }} data-testid="role-edit-permissions">
              <ShieldCheck size={16} /> {t('admin.rolePermissionsLink')}
            </button>
            <button type="button" className="px-4 py-2 text-sm border border-[var(--border)] hover:bg-[var(--panel-2)]" onClick={() => { setShowEditDialog(false); setEditing(null); resetForm(); setError(null) }}>{t('admin.cancel')}</button>
            <button type="submit" className="px-4 py-2 text-sm bg-[var(--accent)] text-white disabled:opacity-50" disabled={loading}>{loading ? `${t('common.loading')}` : t('admin.updateRole')}</button>
          </div>
        </form>
        </Modal>
      )}

      {camerasFor && (
        <RoleCamerasDialog role={camerasFor} onClose={() => setCamerasFor(null)} onSaved={() => loadCamSummary([camerasFor])} />
      )}

      <div className="flex-1 min-h-[200px] overflow-auto thin-scroll border border-[var(--border)]">
        <table className="w-full text-sm">
          <thead className="sticky top-0 z-10 bg-[var(--panel-2)] text-left shadow-[0_1px_0_var(--border)]">
            <tr>
              <th className="p-2">{t('admin.name')}</th>
              <th className="p-2">{t('admin.description')}</th>
              <th className="p-2">{t('admin.permissions')}</th>
              <th className="p-2">{t('access.camerasColumn')}</th>
              <th className="p-2">{t('admin.actions')}</th>
            </tr>
          </thead>
          <tbody>
            {paged.map((r) => (
              <tr key={r.id} className="odd:bg-[var(--bg-2)] even:bg-[var(--panel)]">
                <td className="p-2">{r.name}</td>
                <td className="p-2">{r.description || ''}</td>
                <td className="p-2 whitespace-nowrap">
                  <button type="button" className="text-[var(--accent)] hover:underline" onClick={() => openPermissions(r.id)} title={t('admin.rolePermissionsLink')} data-testid={`role-perms-count-${r.id}`}>
                    {permCounts[r.id] === null
                      ? t('admin.rolePermsEverything')
                      : permCounts[r.id] === undefined ? '…' : t('admin.rolePermsCount', { count: permCounts[r.id] as number })}
                  </button>
                </td>
                <td className="p-2 whitespace-nowrap">
                  <button type="button" className="text-[var(--accent)] hover:underline" onClick={() => setCamerasFor(r)} title={t('access.roleLink')} data-testid={`role-cams-count-${r.id}`}>
                    {camSummaryText(camSummary[r.id])}
                  </button>
                </td>
                <td className="p-2">
                  {/* Fixed slots, so the icons line up from row to row. A built-in
                      role is the same on every site: its permissions can be seen
                      and duplicated, not changed; its cameras are the site's. */}
                  <div className="flex flex-nowrap items-center gap-0.5">
                    {canManage && !r.key ? (
                      <button type="button" className={iconBtn} title={t('admin.edit')} aria-label={t('admin.edit')} onClick={() => startEdit(r)} data-testid={`role-edit-${r.id}`}><Pencil size={16} /></button>
                    ) : <span className="h-8 w-8" aria-hidden />}
                    {(() => {
                      const label = r.key ? t('admin.viewPermissions') : t('admin.rolePermissionsLink')
                      return <button type="button" className={iconBtn} title={label} aria-label={label} onClick={() => openPermissions(r.id)} data-testid={`role-perms-${r.id}`}><ShieldCheck size={16} /></button>
                    })()}
                    <button type="button" className={iconBtn} title={t('access.roleLink')} aria-label={t('access.roleLink')} onClick={() => setCamerasFor(r)} data-testid={`role-cams-${r.id}`}><Video size={16} /></button>
                    {canManage ? (
                      <button type="button" className={iconBtn} title={`${t('admin.duplicateRole')}: ${t('admin.duplicateRoleHelp')}`} aria-label={t('admin.duplicateRole')} onClick={() => startDuplicate(r)} data-testid={`role-duplicate-${r.id}`}><Copy size={16} /></button>
                    ) : <span className="h-8 w-8" aria-hidden />}
                    <span className={`mx-1 h-5 w-px ${r.key || canManage ? 'bg-[var(--border)]' : ''}`} aria-hidden />
                    {r.key
                      ? <span className="inline-flex items-center gap-1 px-1 text-xs text-[var(--text-dim)] whitespace-nowrap" title={t('admin.builtinRoleHint')} data-testid={`role-builtin-${r.id}`}><Lock size={12} aria-hidden /> {t('admin.builtinRole')}</span>
                      : canManage && (
                        <button type="button" className={`${iconBtn} !text-[var(--danger)] hover:!bg-[color-mix(in_oklab,var(--danger)_12%,transparent)]`} title={t('admin.delete')} aria-label={t('admin.delete')} onClick={() => onDelete(r)}><Trash2 size={16} /></button>
                      )}
                  </div>
                </td>
              </tr>
            ))}
            {paged.length === 0 && (
              <tr>
                <td colSpan={5} className="p-3 text-center text-[var(--text-dim)]">{t('admin.noRoles')}</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <Pagination
        className="shrink-0 border border-[var(--border)] bg-[var(--panel-2)]"
        {...pager.props} pageSizeOptions={[10, 20, 50]} isFetching={loading}
        label={t('admin.rolesNoun')}
      />
    </div>
  )
}


