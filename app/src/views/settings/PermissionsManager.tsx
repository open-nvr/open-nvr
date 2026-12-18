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

import { useNavigate, useSearchParams } from 'react-router-dom'
import { useEffect, useMemo, useRef, useState } from 'react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { usePermissions } from '../../hooks/usePermissions'
import { useTranslation } from '../../i18n'
import { useSnackbar } from '../../components/Snackbar'
import { SearchBox } from '../../components/ui/SearchBox'
import { EnforcementChanges } from './EnforcementChanges'
import { isShownPermission } from '../../lib/hiddenFeatures'
import { groupPermissions, WILDCARD } from '../../lib/permissionGroups'
import { SegmentedControl } from '../../components/ui/SegmentedControl'

// key: set for the built-in roles (admin, operator, viewer), which cannot be changed.
type Role = { id: number; name: string; description?: string; key?: string | null }
// group, label and kind come from the server's permission catalogue
// (core.permission_catalogue); builtin is false for a row OpenNVR does not use.
type Permission = {
  id: number; name: string; description?: string
  group?: string; label?: string; kind?: string; builtin?: boolean
}


// A checkbox that can also show "some of them" (a group partly given).
function GroupCheckbox({ checked, mixed, onChange, label, testId }: {
  checked: boolean; mixed: boolean; onChange: (on: boolean) => void; label: string; testId?: string
}) {
  const ref = useRef<HTMLInputElement>(null)
  useEffect(() => { if (ref.current) ref.current.indeterminate = mixed }, [mixed])
  return (
    <input ref={ref} type="checkbox" className="accent-[var(--accent)] mr-1.5 align-middle" checked={checked}
      onChange={(e) => onChange(e.target.checked)} aria-label={label} title={label} data-testid={testId} />
  )
}

export function PermissionsManager() {
  const { t } = useTranslation()
  const { showSuccess } = useSnackbar()
  const { isAdmin } = usePermissions()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [roles, setRoles] = useState<Role[]>([])
  const [permissions, setPermissions] = useState<Permission[]>([])
  // The role is in the URL (?role=id), so the Roles page can link to it.
  const [params, setParams] = useSearchParams()
  const urlRole = Number(params.get('role')) || null
  const [selectedRoleId, setSelectedRoleIdState] = useState<number | null>(urlRole)
  const setSelectedRoleId = (id: number) => {
    setSelectedRoleIdState(id)
    setParams((cur) => { const n = new URLSearchParams(cur); n.set('role', String(id)); return n }, { replace: true })
  }
  const [assignedIds, setAssignedIds] = useState<number[]>([])
  // Bumped when an undo below changes what roles hold, to read the role again.
  const [reloads, setReloads] = useState(0)

  const { hasPermission, hasAnyPermission } = usePermissions()
  // Reading a role's permissions: roles.view (or neighbours); changing
  // them: permissions.manage. The server refuses giving what you lack.
  const canAdmin = hasAnyPermission('roles.view', 'roles.manage', 'permissions.manage', 'users.manage')
  const canEdit = hasPermission('permissions.manage')
  const canDuplicate = hasPermission('roles.manage')
  const navigate = useNavigate()

  const selectedRole = useMemo(() => roles.find(r => r.id === selectedRoleId) || null, [roles, selectedRoleId])
  const grouped = useMemo(() => groupPermissions(permissions.filter(isShownPermission)), [permissions])
  // Search narrows the catalogue to the rows that match by label, name,
  // description or group; "held only" shows what the role has now.
  const [query, setQuery] = useState('')
  // Which rows to show: every permission, only those the role is given, or only the others.
  const [show, setShow] = useState<'all' | 'given' | 'not'>('all')
  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    return grouped
      .map(([group, perms]) => [group, perms.filter((p) =>
        (show === 'all' || (show === 'given') === assignedIds.includes(p.id))
        && (!q || [p.label, p.name, p.description, group].some((v) => (v ?? '').toLowerCase().includes(q))),
      )] as [string, Permission[]])
      .filter(([, perms]) => perms.length > 0)
  }, [grouped, query, show, assignedIds])
  const visibleCount = visible.reduce((n, [, perms]) => n + perms.length, 0)
  // Out of the permissions this page offers (hidden features left out).
  const shownTotal = grouped.reduce((n, [, perms]) => n + perms.length, 0)
  const wildcardId = permissions.find(p => p.name === WILDCARD)?.id
  const holdsEverything = wildcardId !== undefined && assignedIds.includes(wildcardId)
  const isAdminRole = selectedRole?.key === 'admin'
  // A built-in role is the same on every site: shown, never changed.
  const isBuiltin = !!selectedRole?.key
  const canChange = canEdit && !isBuiltin

  useEffect(() => {
    if (!canAdmin) return
    ;(async () => {
      try {
        setLoading(true)
        setError(null)
        const [rolesRes, permsRes] = await Promise.all([
          apiService.getRoles(),
          apiService.getPermissions(),
        ])
        const rolesList = (rolesRes.data && (rolesRes.data as any).roles) ? (rolesRes.data as any).roles : (Array.isArray(rolesRes.data) ? rolesRes.data : [])
        const permsList = (permsRes.data && (permsRes.data as any).permissions) ? (permsRes.data as any).permissions : (Array.isArray(permsRes.data) ? permsRes.data : [])
        setRoles(rolesList)
        setPermissions(permsList)
        if ((!selectedRoleId || !rolesList.some((r: Role) => r.id === selectedRoleId)) && rolesList.length > 0) {
          setSelectedRoleIdState(rolesList[0].id)
        }
      } catch (e: any) {
        setError(extractApiError(e, t('admin.failedLoadPermissions')))
      } finally {
        setLoading(false)
      }
    })()
  }, [canAdmin])

  useEffect(() => {
    if (!canAdmin || !selectedRoleId) return
    ;(async () => {
      try {
        setLoading(true)
        setError(null)
        const res = await apiService.getRolePermissions(selectedRoleId)
        const list = (res.data && (res.data as any).permissions) ? (res.data as any).permissions : (Array.isArray(res.data) ? res.data : [])
        setAssignedIds(list.map((p: Permission) => p.id))
      } catch (e: any) {
        setError(extractApiError(e, t('admin.failedLoadRolePermissions')))
      } finally {
        setLoading(false)
      }
    })()
  }, [canAdmin, selectedRoleId, reloads])

  const setMany = (ids: number[], on: boolean) => {
    setAssignedIds((prev) => on ? [...new Set([...prev, ...ids])] : prev.filter((id) => !ids.includes(id)))
  }

  const toggle = (pid: number) => {
    setAssignedIds((prev) => prev.includes(pid) ? prev.filter(id => id !== pid) : [...prev, pid])
  }

  const save = async () => {
    if (!selectedRoleId) return
    try {
      setLoading(true)
      setError(null)
      await apiService.setRolePermissions(selectedRoleId, assignedIds)
      // Saving used to give no feedback at all on success.
      showSuccess(t('admin.permissionsSaved'))
    } catch (e: any) {
      setError(extractApiError(e, t('admin.failedSavePermissions')))
    } finally {
      setLoading(false)
    }
  }

  if (!canAdmin) {
    return <div className="text-sm text-[var(--warn)]">{isAdmin ? t('admin.onlyPermissions') : t('admin.needsPermission', { perm: 'roles.view' })}</div>
  }

  return (
    <div className="space-y-3">
      {/* Stays at the top of the Access Control panel while the list scrolls:
          which role, the search, and Save are always in reach. */}
      <div className="sticky -top-3 z-10 -mx-0.5 -mt-3 flex flex-wrap items-center gap-2 border-b border-[var(--border)] bg-[var(--panel)] px-0.5 py-2">
        <h2 className="text-base font-semibold">{t('admin.permissions')}</h2>
        <label className="flex items-center gap-2 text-sm">
          <span className="text-[var(--text-dim)]">{t('admin.role')}</span>
          <select className="h-8 max-w-[14rem] bg-[var(--panel-2)] border border-[var(--border)] px-2" value={selectedRoleId ?? ''} onChange={(e) => setSelectedRoleId(Number(e.target.value))}>
            {roles.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
          </select>
        </label>
        <SearchBox className="flex-1 sm:max-w-xs" value={query} onChange={setQuery}
          placeholder={t('admin.perm.search')} testId="permission-search" />
        <SegmentedControl<'all' | 'given' | 'not'> label={t('admin.perm.show')} showLabel value={show} onChange={setShow}
          options={[
            { value: 'all', label: t('admin.perm.show.all') },
            { value: 'given', label: t('admin.perm.show.given') },
            { value: 'not', label: t('admin.perm.show.not') },
          ]} />
        <span className="text-xs text-[var(--text-dim)] tabular-nums">{t('admin.perm.shown', { shown: visibleCount, total: shownTotal })}</span>
        {canChange && (() => {
          // Every permission on the page now, except Everything (full_access),
          // which makes the role an administrator and is ticked on its own.
          const pickable = visible.flatMap(([, ps]) => ps).filter((p) => p.name !== WILDCARD)
          const allOn = pickable.length > 0 && pickable.every((p) => assignedIds.includes(p.id))
          return (
            <button type="button" className="h-8 px-3 border border-[var(--border)] bg-[var(--panel-2)] text-sm disabled:opacity-50"
              disabled={pickable.length === 0} title={t('admin.perm.selectAllHelp')} data-testid="perm-select-all"
              onClick={() => setMany(pickable.map((p) => p.id), !allOn)}>
              {allOn ? t('admin.perm.clearAll') : t('admin.perm.selectAll')}
            </button>
          )
        })()}
        {canChange && <button className="ml-auto h-8 px-3 bg-[var(--accent)] text-white text-sm disabled:opacity-50" onClick={save} disabled={loading || !selectedRoleId}>{t('admin.save')}</button>}
      </div>

      {error && <div className="text-sm text-[var(--danger)]">{error}</div>}

      <EnforcementChanges onChanged={() => setReloads(n => n + 1)}
                          role={roles.find(r => r.id === selectedRoleId)?.name} />

      {isBuiltin && selectedRole && (
        <div className="flex flex-wrap items-center gap-2 text-sm text-[var(--text-dim)]" data-testid="perm-builtin-note">
          <span>{t('admin.perm.builtinNote', { name: selectedRole.name })}</span>
          {canDuplicate && (
            <button type="button" className="text-[var(--accent)] hover:underline" onClick={() => navigate(`/rbac/roles?duplicate=${selectedRole.id}`)} data-testid="perm-duplicate">
              {t('admin.duplicateRole')}
            </button>
          )}
        </div>
      )}
      {isAdminRole && <div className="text-sm text-[var(--text-dim)]">{t('admin.perm.adminRoleNote')}</div>}
      {holdsEverything && !isAdminRole && <div className="text-sm text-[var(--warn)]">{t('admin.perm.holdsEverything')}</div>}

      {visible.map(([group, perms]) => {
        // The count is of the whole group, not of the rows the search left.
        const all = grouped.find(([g]) => g === group)?.[1] ?? perms
        const held = all.filter(p => assignedIds.includes(p.id)).length
        const groupName = group === 'Custom' ? t('admin.perm.customGroup') : group
        // The group's box ticks the rows shown, Everything (full_access) left out.
        const pickable = perms.filter(p => p.name !== WILDCARD)
        const on = pickable.filter(p => assignedIds.includes(p.id)).length
        return (
          <fieldset key={group} className="border border-[var(--border)] p-2">
            <legend className="px-1 text-sm font-semibold">
              {canChange && pickable.length > 0 && (
                <GroupCheckbox checked={on === pickable.length} mixed={on > 0 && on < pickable.length}
                  onChange={(v) => setMany(pickable.map(p => p.id), v)}
                  label={t('admin.perm.selectGroup', { group: groupName })} testId={`perm-group-${group}`} />
              )}
              {groupName}
              <span className="ml-2 font-normal text-xs text-[var(--text-dim)]">{t('admin.perm.heldCount', { held, total: all.length })}</span>
            </legend>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-sm">
              {perms.map(p => {
                return (
                  <label key={p.id} className="flex items-start gap-2 bg-[var(--panel-2)] p-2">
                    <input type="checkbox" className="accent-[var(--accent)] mt-1" checked={assignedIds.includes(p.id)}
                      onChange={() => toggle(p.id)} disabled={!canChange} />
                    <div className="min-w-0">
                      <div className="font-medium flex flex-wrap items-center gap-2">
                        <span>{p.label || p.name}</span>
                        {p.kind === 'wildcard' && <span className="text-xs px-1 border border-[var(--warn)] text-[var(--warn)]">{t('admin.perm.everything')}</span>}
                        {p.kind === 'admin' && <span className="text-xs px-1 border border-[var(--border)] text-[var(--text-dim)]">{t('admin.perm.changes')}</span>}
                        {p.builtin === false && <span className="text-xs px-1 border border-[var(--border)] text-[var(--text-dim)]">{t('admin.perm.unused')}</span>}
                      </div>
                      <div className="font-mono text-xs text-[var(--text-dim)]">{p.name}</div>
                      {p.description && p.description !== p.label && <div className="text-[var(--text-dim)]">{p.description}</div>}
                    </div>
                  </label>
                )
              })}
            </div>
          </fieldset>
        )
      })}
      {permissions.length === 0 && (
        <div className="text-sm text-[var(--text-dim)]">{t('admin.noPermissions')}</div>
      )}
      {permissions.length > 0 && visibleCount === 0 && (
        <div className="text-sm text-[var(--text-dim)]">{t('admin.perm.noMatch')}</div>
      )}
    </div>
  )
}


