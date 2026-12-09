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
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useAuth } from '../../auth/AuthContext'
import { usePermissions } from '../../hooks/usePermissions'
import { useTranslation } from '../../i18n'
import { useSnackbar } from '../../components/Snackbar'
import { EnforcementChanges } from './EnforcementChanges'

type Role = { id: number; name: string; description?: string }
type Permission = { id: number; name: string; description?: string }

export function PermissionsManager() {
  const { t } = useTranslation()
  const { showSuccess } = useSnackbar()
  const { user: me } = useAuth()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [roles, setRoles] = useState<Role[]>([])
  const [permissions, setPermissions] = useState<Permission[]>([])
  const [selectedRoleId, setSelectedRoleId] = useState<number | null>(null)
  const [assignedIds, setAssignedIds] = useState<number[]>([])
  // Bumped when an undo below changes what roles hold, to read the role again.
  const [reloads, setReloads] = useState(0)

  const { hasPermission, hasAnyPermission } = usePermissions()
  // Reading a role's permissions: roles.view (or neighbours); changing
  // them: permissions.manage. The server refuses giving what you lack.
  const canAdmin = hasAnyPermission('roles.view', 'roles.manage', 'permissions.manage', 'users.manage')
  const canEdit = hasPermission('permissions.manage')

  const selectedRole = useMemo(() => roles.find(r => r.id === selectedRoleId) || null, [roles, selectedRoleId])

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
        if (!selectedRoleId && rolesList.length > 0) {
          setSelectedRoleId(rolesList[0].id)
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
    return <div className="text-sm text-[var(--warn)]">{me?.is_superuser ? t('admin.onlyPermissions') : t('admin.needsPermission', { perm: 'roles.view' })}</div>
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <h2 className="text-base font-semibold">{t('admin.permissions')}</h2>
        <div className="ml-auto text-sm flex items-center gap-2">
          <span className="text-[var(--text-dim)]">{t('admin.role')}</span>
          <select className="bg-[var(--panel-2)] border border-[var(--border)] px-2 py-1" value={selectedRoleId ?? ''} onChange={(e) => setSelectedRoleId(Number(e.target.value))}>
            {roles.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
          </select>
          {canEdit && <button className="px-2 py-1 bg-[var(--accent)] text-white" onClick={save} disabled={loading || !selectedRoleId}>{t('admin.save')}</button>}
        </div>
      </div>

      {error && <div className="text-sm text-[var(--danger)]">{error}</div>}

      <EnforcementChanges onChanged={() => setReloads(n => n + 1)} />

      <div className="grid grid-cols-2 gap-3 text-sm">
        {permissions.map(p => (
          <label key={p.id} className="flex items-center gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2">
            <input type="checkbox" className="accent-[var(--accent)]" checked={assignedIds.includes(p.id)} onChange={() => toggle(p.id)} disabled={!canEdit} />
            <div>
              <div className="font-medium">{p.name}</div>
              <div className="text-[var(--text-dim)]">{p.description || ''}</div>
            </div>
          </label>
        ))}
        {permissions.length === 0 && (
          <div className="text-[var(--text-dim)]">{t('admin.noPermissions')}</div>
        )}
      </div>
    </div>
  )
}


