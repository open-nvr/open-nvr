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
import { CalendarClock, Camera, KeyRound, Lock, Pencil, ShieldCheck, Trash2, UserCheck, UserPlus, UserCog } from 'lucide-react'
import { Link } from 'react-router-dom'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useAuth } from '../../auth/AuthContext'
import { usePermissions } from '../../hooks/usePermissions'
import { useTranslation } from '../../i18n'
import { Modal } from '../../components/Modal'
import { Switch } from '../../components/ui/Switch'
import { InfoTip } from '../../components/ui/InfoTip'
import { UserRolesField } from './UserRolesField'
import { UserMfaDialog } from './UserMfaDialog'
import { UserPermissionsDialog } from './UserPermissionsDialog'
import { UserCamerasDialog } from './UserCamerasDialog'
import { UserAccessExpiryDialog } from './UserAccessExpiryDialog'
import { Pagination } from '../../components/ui/Pagination'
import { SearchBox } from '../../components/ui/SearchBox'
import { StepUpCode, stepUpReady, usePasswordStepUp, useSsoStepUp } from '../../components/StepUpCode'

type User = {
  id: number
  username: string
  email: string
  first_name?: string
  last_name?: string
  is_active: boolean
  is_superuser: boolean
  role_id: number
  mfa_enabled?: boolean
  mfa_factor_count?: number
  /** Per-user permission overrides over the role (#1154). */
  permission_override_count?: number
  /** Roles held besides the primary one (#1154 step 6). */
  extra_role_ids?: number[]
  extra_role_names?: string[]
  // The site's two-step sign-in policy requires this account to have MFA.
  mfa_required?: boolean
  auth_provider?: string | null
  // Signs in through the site's identity provider (linked by subject).
  sso_linked?: boolean
  // The roles single sign-on gave at the last sign-in (#1334).
  sso_role_ids?: number[] | null
  // Holds every permission through a role (or is a superuser).
  full_access?: boolean
  // Alarm sounds on this user's dashboard (absent from an older server: on).
  alarm_sound_enabled?: boolean
}

// A single sign-on account's identity provider owns its MFA: nothing to reset here.
const isSsoOnly = (u: User) => u.auth_provider === 'oidc' && !u.mfa_enabled
// Whether single sign-on may set this account's role: it is linked to the
// identity provider and the site maps provider groups to roles, which
// replaces the role at each sign-in (services/oidc.resolve_user).
const roleFromSso = (u: User, siteMapsRoles: boolean) => siteMapsRoles && (!!u.sso_linked || u.auth_provider === 'oidc')
// The form keeps the main role and the others apart, as the API does; the
// dialogs show them as one plain set (#1334). The main role stays put while
// it is still chosen, so adding or removing others never swaps it; when it
// is removed, the first role left takes its place (its end date with it).
const formRoleIds = (f: UserForm) => (f.role_id ? [Number(f.role_id), ...(f.extra_role_ids ?? []).filter((id) => id !== Number(f.role_id))] : [])
const withRoleIds = (f: UserForm, ids: number[]): UserForm => {
  const main = ids.includes(Number(f.role_id)) ? Number(f.role_id) : (ids[0] ?? 0)
  return { ...f, role_id: main, extra_role_ids: ids.filter((id) => id !== main) }
}

type UserForm = {
  username: string
  email: string
  first_name?: string
  last_name?: string
  password?: string
  role_id: number
  extra_role_ids?: number[]
  is_active?: boolean
}

type Role = {
  id: number
  name: string
  // Set for the built-in roles; a rename keeps it.
  key?: string | null
  description?: string
}

export function UsersManager() {
  const { t } = useTranslation()
  const { user: me } = useAuth()
  // SSO accounts and password-only accounts confirm without a code.
  const ssoOnly = useSsoStepUp()
  const passwordOnly = usePasswordStepUp()
  const ssoStepUp = ssoOnly || passwordOnly
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [users, setUsers] = useState<User[]>([])
  const [total, setTotal] = useState(0)
  const [userView, setUserView] = useState<'active' | 'deactivated'>('active')
  const [limit, setLimit] = useState(20)
  const [page, setPage] = useState(1)
  const skip = useMemo(() => (page - 1) * limit, [page, limit])
  // The box updates at once; the server is asked a moment after typing stops.
  const [search, setSearch] = useState('')
  const [q, setQ] = useState('')
  useEffect(() => {
    const id = window.setTimeout(() => { setQ(search.trim()); setPage(1) }, 300)
    return () => window.clearTimeout(id)
  }, [search])

  const [editing, setEditing] = useState<User | null>(null)
  const [showCreateDialog, setShowCreateDialog] = useState(false)
  const [showEditDialog, setShowEditDialog] = useState(false)
  // Permanent deletion and reactivation require the admin's TOTP code.
  const [confirmAction, setConfirmAction] = useState<{ kind: 'delete' | 'permanent-delete' | 'activate' | 'reset-mfa'; user: User } | null>(null)
  const [mfaCode, setMfaCode] = useState('')
  // Another user's authenticator apps (admin view).
  const [mfaUser, setMfaUser] = useState<User | null>(null)
  const [permsUser, setPermsUser] = useState<User | null>(null)
  const [permsOwnOnly, setPermsOwnOnly] = useState(false)
  const [camsUser, setCamsUser] = useState<User | null>(null)
  const [expiryUser, setExpiryUser] = useState<User | null>(null)

  // A new account starts on the built-in read-only role. Role ids are not
  // fixed (id 1 is the admin role on every install), so look it up by its
  // built-in key (a rename keeps the key), by name on a site without keys.
  const blankForm = (list: Role[]): UserForm => ({
    username: '', email: '', password: '',
    role_id: (list.find((r) => r.key === 'viewer') ?? list.find((r) => r.name === 'viewer'))?.id ?? 0,
    first_name: '', last_name: '',
  })
  const [form, setForm] = useState<UserForm>(() => blankForm([]))
  // TOTP code for the MFA-gated writes inside the create/edit dialogs
  // (creating a superuser, promoting or demoting one).
  const [formMfaCode, setFormMfaCode] = useState('')
  const [roles, setRoles] = useState<Role[]>([])
  // The site maps identity-provider groups to roles (users list answer).
  const [ssoRoleMap, setSsoRoleMap] = useState(false)

  const { hasPermission, isAdmin } = usePermissions()
  // An administrator, or (with delegated administration on) users.view to
  // see people and users.manage to change those below you. The server
  // decides who is below; these only hide what it would refuse anyway.
  const canAdmin = hasPermission('users.view')
  const canManage = hasPermission('users.manage')
  // A superuser's account is nobody's to change here, its own included: the
  // system administrator changes its password from My account. Nobody
  // changes their own account here either; administrators manage each other.
  const canTouch = (u: User) => !u.is_superuser && u.id !== me?.id && (isAdmin || canManage)
  const isActiveView = userView === 'active'

  useEffect(() => {
    if (!canAdmin) return
    ;(async () => {
      try {
        setLoading(true)
        setError(null)
  const { data } = await apiService.getUsers({ skip, limit, active_only: false, is_active: isActiveView, q: q || undefined })
  setUsers(data.users); setSsoRoleMap(!!data.sso_role_map)
  setTotal(data.total ?? 0)
  // Load roles for dropdown
  const rolesRes = await apiService.getRoles()
  const loadedRoles = (rolesRes.data && (rolesRes.data as any).roles) ? (rolesRes.data as any).roles : (Array.isArray(rolesRes.data) ? rolesRes.data : [])
  setRoles(loadedRoles)
  setForm((f) => (f.role_id ? f : { ...f, role_id: blankForm(loadedRoles).role_id }))
      } catch (e: any) {
        setError(extractApiError(e, 'Failed to load users'))
      } finally {
        setLoading(false)
      }
    })()
  }, [canAdmin, skip, limit, isActiveView, q])

  const resetForm = () => { setForm(blankForm(roles)); setFormMfaCode('') }

  const onCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    try {
      setLoading(true)
      setError(null)
      const payload: any = {
        username: form.username,
        email: form.email,
        password: form.password,
        role_id: Number(form.role_id),
        first_name: form.first_name || null,
        last_name: form.last_name || null,
        is_active: true,
      }
      const { data: created } = await apiService.createUser(payload)
      // Roles besides the main one have their own call.
      const extra = (form.extra_role_ids ?? []).filter((id) => id !== Number(form.role_id))
      if (extra.length && created?.id) await apiService.setUserExtraRoles(created.id, extra)
      setShowCreateDialog(false)
      resetForm()
      // refresh
  const { data } = await apiService.getUsers({ skip, limit, active_only: false, is_active: isActiveView, q: q || undefined })
  setUsers(data.users); setSsoRoleMap(!!data.sso_role_map)
  setTotal(data.total ?? 0)
    } catch (e: any) {
      setError(extractApiError(e, 'Failed to create user'))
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
      const payload: any = {
        username: form.username,
        // Only when changed: an old address the checks now refuse (for
        // example a reserved test domain) must not block a role change.
        email: form.email !== editing.email ? form.email : undefined,
        first_name: form.first_name || null,
        last_name: form.last_name || null,
        role_id: Number(form.role_id),
        is_active: form.is_active,
      }
      // An admin password reset rides the same update; MFA-gated.
      const passwordReset = !!(form.password && form.password.length > 0)
      if (passwordReset) payload.password = form.password
      // Remove undefined fields
      Object.keys(payload).forEach((k) => payload[k] === undefined && delete payload[k])
      await apiService.updateUser(editing.id, payload, passwordReset ? formMfaCode.trim() : undefined)
      // Extra roles have their own call; only sent when they changed.
      const wantExtra = (form.extra_role_ids ?? []).filter((id) => id !== Number(form.role_id)).sort((a, b) => a - b)
      const hadExtra = [...(editing.extra_role_ids ?? [])].sort((a, b) => a - b)
      if (wantExtra.join(',') !== hadExtra.join(',')) await apiService.setUserExtraRoles(editing.id, wantExtra)
      setShowEditDialog(false)
      setEditing(null)
      resetForm()
  const { data } = await apiService.getUsers({ skip, limit, active_only: false, is_active: isActiveView, q: q || undefined })
  setUsers(data.users); setSsoRoleMap(!!data.sso_role_map)
  setTotal(data.total ?? 0)
    } catch (e: any) {
      setError(extractApiError(e, 'Failed to update user'))
    } finally {
      setLoading(false)
    }
  }

  const onConfirmAction = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!confirmAction) return
    try {
      setLoading(true)
      setError(null)
      if (confirmAction.kind === 'delete') {
        await apiService.deleteUser(confirmAction.user.id)
      } else if (confirmAction.kind === 'permanent-delete') {
        await apiService.permanentlyDeleteUser(confirmAction.user.id, mfaCode.trim())
      } else if (confirmAction.kind === 'reset-mfa') {
        await apiService.resetUserMfa(confirmAction.user.id, mfaCode.trim())
      } else {
        await apiService.activateUser(confirmAction.user.id, mfaCode.trim())
      }
      setConfirmAction(null)
      setMfaCode('')
      const { data } = await apiService.getUsers({ skip, limit, active_only: false, is_active: isActiveView, q: q || undefined })
      setUsers(data.users); setSsoRoleMap(!!data.sso_role_map)
      setTotal(data.total ?? 0)
    } catch (e: any) {
      const fallback = confirmAction.kind === 'delete'
        ? 'Failed to delete user'
        : confirmAction.kind === 'permanent-delete'
          ? 'Failed to permanently delete user'
          : confirmAction.kind === 'reset-mfa'
            ? 'Failed to reset two-factor sign-in'
            : 'Failed to activate user'
      setError(extractApiError(e, fallback))
    } finally {
      setLoading(false)
    }
  }

  // One click, no dialog: it only changes what this user hears.
  const setAlarmSound = async (u: User, on: boolean) => {
    setError(null)
    setUsers((list) => list.map((x) => (x.id === u.id ? { ...x, alarm_sound_enabled: on } : x)))
    try {
      // A shortcut over the alerts.sound permission: the server writes or
      // clears the override, so the row's own-permissions badge changes too.
      const { data } = await apiService.updateUser(u.id, { alarm_sound_enabled: on })
      setUsers((list) => list.map((x) => (x.id === u.id ? { ...x, ...data } : x)))
    } catch (e: unknown) {
      setUsers((list) => list.map((x) => (x.id === u.id ? { ...x, alarm_sound_enabled: u.alarm_sound_enabled } : x)))
      setError(extractApiError(e, 'Failed to change the alarm sound'))
    }
  }

  const startEdit = (u: User) => {
    setEditing(u)
    setShowCreateDialog(false)
    setError(null)
    setForm({
      username: u.username,
      email: u.email,
      first_name: u.first_name || '',
      last_name: u.last_name || '',
      role_id: u.role_id,
      extra_role_ids: u.extra_role_ids ?? [],
      is_active: u.is_active,
    })
    setFormMfaCode('')
    setShowEditDialog(true)
  }

  if (!canAdmin) {
    return <div className="text-sm text-[var(--warn)]">{isAdmin ? t('admin.only') : t('admin.needsPermission', { perm: 'users.view' })}</div>
  }

  // One action in the users table: an icon button with its name as tooltip
  // and accessible name, or an empty slot of the same size when it does not apply.
  const act = (
    show: boolean, icon: React.ReactNode, label: string, onClick: () => void,
    o: { testId?: string; title?: string; tone?: 'danger' | 'ok' } = {},
  ) => show ? (
    <button
      type="button"
      className={`grid h-8 w-8 place-items-center rounded transition-colors ${o.tone === 'danger'
        ? 'text-[var(--danger)] hover:bg-[color-mix(in_oklab,var(--danger)_12%,transparent)]'
        : o.tone === 'ok'
          ? 'text-[var(--ok)] hover:bg-[color-mix(in_oklab,var(--ok)_12%,transparent)]'
          : 'text-[var(--text-dim)] hover:text-[var(--text)] hover:bg-[var(--panel-2)]'}`}
      title={o.title ? `${label}: ${o.title}` : label}
      aria-label={label}
      onClick={onClick}
      data-testid={o.testId}
    >
      {icon}
    </button>
  ) : <span className="h-8 w-8" aria-hidden />

  return (
    // Fills the panel; only the table scrolls, under a sticky header row.
    <div className="flex h-full min-h-0 flex-col gap-2">
      {/* One toolbar: which users, the delegation switch, paging, add. */}
      <div className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2 border-b border-[var(--border)]">
        <div className="flex gap-1" role="tablist" aria-label="User status">
          {(['active', 'deactivated'] as const).map((view) => (
            <button
              key={view}
              type="button"
              role="tab"
              aria-selected={userView === view}
              className={`px-3 py-2 text-sm border-b-2 -mb-px ${userView === view ? 'border-[var(--accent)] text-[var(--accent)] font-semibold' : 'border-transparent text-[var(--text-dim)] hover:text-[var(--text)]'}`}
              onClick={() => { setPage(1); setUserView(view); setError(null) }}
            >
              {view === 'active' ? 'Active users' : 'Deactivated users'}
            </button>
          ))}
        </div>
        {/* Search on the left and actions on the right, on every list page. */}
        <SearchBox className="w-56 max-sm:w-full pb-1" value={search} onChange={setSearch}
          placeholder={t('admin.searchUsers')} testId="users-search" />
        <div className="ml-auto flex flex-wrap items-center gap-2 pb-1 text-sm">
          {canManage && <button className="h-8 px-3 bg-[var(--accent)] text-white whitespace-nowrap" onClick={() => { setShowCreateDialog(true); setEditing(null); resetForm(); setError(null) }}>{t('admin.addUser')}</button>}
        </div>
      </div>

      {error && <div className="text-sm text-[var(--danger)]">{error}</div>}

      {/* Create User Dialog */}
      {showCreateDialog && (
        <Modal
          open
          title={<><UserPlus size={18} /> {t('admin.addUser')}</>}
          onClose={() => { setShowCreateDialog(false); resetForm(); setError(null) }}
          widthClassName="w-[calc(100vw-2rem)] max-w-lg"
          bodyClassName="p-0 flex flex-col"
          closeOnBackdrop={false}
        >
        <form onSubmit={onCreate} className="flex flex-col flex-1 min-h-0">
          <div className="p-4 overflow-auto flex-1 space-y-4">
            {error && (
              <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">{error}</div>
            )}
            <div className="grid grid-cols-2 gap-3">
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">Username *</span>
                <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" placeholder="e.g., jsmith" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} required minLength={3} />
                <span className="text-[10px] text-[var(--text-dim)]">At least 3 characters.</span>
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">Email *</span>
                <input type="email" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" placeholder="user@example.com" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} required />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">First Name</span>
                <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" value={form.first_name || ''} onChange={(e) => setForm({ ...form, first_name: e.target.value })} />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">Last Name</span>
                <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" value={form.last_name || ''} onChange={(e) => setForm({ ...form, last_name: e.target.value })} />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">Password *</span>
                <input type="password" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" value={form.password || ''} onChange={(e) => setForm({ ...form, password: e.target.value })} required minLength={8} />
                <span className="text-[10px] text-[var(--text-dim)]">At least 8 characters, with an uppercase letter, a lowercase letter, and a number.</span>
              </label>
              <UserRolesField roles={roles} value={formRoleIds(form)} onChange={(ids) => setForm(withRoleIds(form, ids))} checkOverlap />
            </div>
          </div>
          <div className="flex items-center justify-end gap-2 p-4 border-t border-[var(--border)]">
            <button type="button" className="px-4 py-2 text-sm border border-[var(--border)] hover:bg-[var(--panel-2)]" onClick={() => { setShowCreateDialog(false); resetForm(); setError(null) }}>{t('admin.cancel')}</button>
            <button type="submit" className="px-4 py-2 text-sm bg-[var(--accent)] text-white disabled:opacity-50" disabled={loading || !form.role_id}>{loading ? t('common.loading') : t('admin.createUser')}</button>
          </div>
        </form>
        </Modal>
      )}

      {/* Edit User Dialog */}
      {showEditDialog && editing && (
        <Modal
          open
          title={<><UserCog size={18} /> {t('admin.editUser')}: {editing.username}</>}
          onClose={() => { setShowEditDialog(false); setEditing(null); resetForm(); setError(null) }}
          widthClassName="w-[calc(100vw-2rem)] max-w-lg"
          bodyClassName="p-0 flex flex-col"
          closeOnBackdrop={false}
        >
        <form onSubmit={onUpdate} className="flex flex-col flex-1 min-h-0">
          <div className="p-4 overflow-auto flex-1 space-y-4">
            {error && (
              <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">{error}</div>
            )}
            <div className="grid grid-cols-2 gap-3">
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">Username</span>
                <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm opacity-50" value={form.username} disabled />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">Email *</span>
                <input type="email" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} required />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">First Name</span>
                <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" value={form.first_name || ''} onChange={(e) => setForm({ ...form, first_name: e.target.value })} />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">Last Name</span>
                <input type="text" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" value={form.last_name || ''} onChange={(e) => setForm({ ...form, last_name: e.target.value })} />
              </label>
              <UserRolesField
                roles={roles}
                value={formRoleIds(form)}
                onChange={(ids) => setForm(withRoleIds(form, ids))}
                ssoLinked={roleFromSso(editing, ssoRoleMap)}
                ssoRoleIds={roleFromSso(editing, ssoRoleMap) ? (editing.sso_role_ids ?? []) : []}
                checkOverlap
              />
              <label className="flex items-center gap-2 mt-5 text-sm" title={me?.id === editing.id ? 'You cannot deactivate your own account' : !editing.is_active ? 'Use the Activate button to reactivate (requires MFA code)' : undefined}>
                <input type="checkbox" className="accent-[var(--accent)]" checked={!!form.is_active} onChange={(e) => setForm({ ...form, is_active: e.target.checked })} disabled={me?.id === editing.id || !editing.is_active} /> Active
              </label>
              <label className="flex flex-col gap-1 col-span-2">
                <span className="text-xs text-[var(--text-dim)]">{t('admin.newPassword')}</span>
                <input type="password" autoComplete="new-password" className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm" placeholder={t('admin.newPasswordHint')} value={form.password || ''} onChange={(e) => setForm({ ...form, password: e.target.value })} minLength={8} />
              </label>
              {!!form.password && (
                <label className="flex flex-col gap-1">
                  <span className="text-xs text-[var(--text-dim)]">{ssoStepUp ? 'Confirm it is you' : 'Your MFA code'} * (required to reset the password)</span>
                  <StepUpCode className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm font-mono" value={formMfaCode} onChange={setFormMfaCode} required />
                </label>
              )}
            </div>
          </div>
          <div className="flex items-center justify-end gap-2 p-4 border-t border-[var(--border)]">
            <button type="button" className="px-4 py-2 text-sm border border-[var(--border)] hover:bg-[var(--panel-2)]" onClick={() => { setShowEditDialog(false); setEditing(null); resetForm(); setError(null) }}>{t('admin.cancel')}</button>
            <button type="submit" className="px-4 py-2 text-sm bg-[var(--accent)] text-white disabled:opacity-50" disabled={loading || !form.role_id || (!!form.password && !stepUpReady(formMfaCode))}>{loading ? t('common.loading') : t('admin.updateUser')}</button>
          </div>
        </form>
        </Modal>
      )}

      {/* Permanent deletion and reactivation are MFA-gated; soft deletion is reversible. */}
      {confirmAction && (
        <Modal
          open
          title={<span className={`font-semibold flex items-center gap-2 ${confirmAction.kind === 'activate' ? 'text-[var(--ok)]' : 'text-[var(--danger)]'}`}>{confirmAction.kind === 'activate' ? <UserCheck size={18} /> : confirmAction.kind === 'reset-mfa' ? <KeyRound size={18} /> : <Trash2 size={18} />} {confirmAction.kind === 'activate' ? 'Reactivate user?' : confirmAction.kind === 'reset-mfa' ? 'Reset two-factor sign-in?' : confirmAction.kind === 'delete' ? 'Delete user?' : 'Delete permanently?'}</span>}
          onClose={() => { setConfirmAction(null); setMfaCode(''); setError(null) }}
          widthClassName="w-[calc(100vw-2rem)] max-w-md"
          bodyClassName="p-0 flex flex-col"
          closeOnBackdrop={false}
        >
        <form onSubmit={onConfirmAction} className="flex flex-col flex-1 min-h-0">
          <div className="p-4 overflow-auto flex-1 space-y-4">
            {error && (
              <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">{error}</div>
            )}
            <div className="p-3 bg-[var(--bg-2)] border border-[var(--border)] text-sm">
              {confirmAction.kind === 'delete' ? (
                <>Delete <span className="font-semibold">{confirmAction.user.username}</span> ({confirmAction.user.email})? This will deactivate their account, so they can no longer sign in. You can reactivate them later or permanently delete them from Deactivated users.</>
              ) : confirmAction.kind === 'permanent-delete' ? (
                <>Permanently delete <span className="font-semibold">{confirmAction.user.username}</span> ({confirmAction.user.email})? This cannot be undone. Required records must be resolved first, and historical audit records will be retained.</>
              ) : confirmAction.kind === 'reset-mfa' ? (
                <>Reset two-factor sign-in for <span className="font-semibold">{confirmAction.user.username}</span> ({confirmAction.user.email})? They are signed out everywhere. {confirmAction.user.mfa_required === false
                  ? 'This site does not require two-step sign-in for them, so from now on they sign in with their password alone (they can add an authenticator app again in their settings).'
                  : 'At their next sign-in they set up a new authenticator app. Until they do, their password alone gets them to that setup screen, so do this when they are ready to sign in.'} API tokens they created keep working; revoke those under API Tokens if needed.</>
              ) : (
                <>You are about to reactivate <span className="font-semibold">{confirmAction.user.username}</span> ({confirmAction.user.email}). They will be able to log in again.</>
              )}
            </div>
            {confirmAction.kind !== 'delete' && (
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">{ssoStepUp ? 'Confirm it is you *' : 'Your MFA code *'}</span>
                <StepUpCode
                  className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm tracking-widest"
                  value={mfaCode}
                  onChange={setMfaCode}
                  autoFocus
                  required
                />
                {!ssoStepUp && <span className="text-[10px] text-[var(--text-dim)]">Enter the 6-digit code from your authenticator app to confirm this action.</span>}
              </label>
            )}
          </div>
          <div className="flex items-center justify-end gap-2 p-4 border-t border-[var(--border)]">
            <button type="button" className="px-4 py-2 text-sm border border-[var(--border)] hover:bg-[var(--panel-2)]" onClick={() => { setConfirmAction(null); setMfaCode(''); setError(null) }}>Cancel</button>
            <button type="submit" className={`px-4 py-2 text-sm text-white disabled:opacity-50 ${confirmAction.kind === 'activate' ? 'bg-[var(--ok)] hover:bg-[color-mix(in_oklab,var(--ok)_14%,transparent)]' : 'bg-[var(--critical)] hover:bg-[var(--critical)]'}`} disabled={loading || (confirmAction.kind !== 'delete' && !stepUpReady(mfaCode))}>
              {confirmAction.kind === 'activate'
                ? (loading ? 'Reactivating...' : 'Reactivate user')
                : confirmAction.kind === 'delete'
                  ? (loading ? 'Deleting...' : 'Delete user')
                  : confirmAction.kind === 'reset-mfa'
                    ? (loading ? 'Resetting...' : 'Reset 2FA')
                    : (loading ? 'Deleting...' : 'Permanently Delete User')}
            </button>
          </div>
        </form>
        </Modal>
      )}

      {camsUser && <UserCamerasDialog user={camsUser} onClose={() => setCamsUser(null)} />}
      {expiryUser && <UserAccessExpiryDialog user={expiryUser} onClose={() => setExpiryUser(null)} />}
      {permsUser && (
        <UserPermissionsDialog
          user={permsUser}
          ownOnly={permsOwnOnly}
          onClose={() => setPermsUser(null)}
          onChanged={async () => {
            const { data } = await apiService.getUsers({ skip, limit, active_only: false, is_active: isActiveView, q: q || undefined })
            setUsers(data.users); setSsoRoleMap(!!data.sso_role_map)
            setTotal(data.total ?? 0)
          }}
        />
      )}
      {mfaUser && (
        <UserMfaDialog
          user={mfaUser}
          onClose={() => setMfaUser(null)}
          onReset={() => { const u = mfaUser; setMfaUser(null); setConfirmAction({ kind: 'reset-mfa', user: u }); setMfaCode(''); setError(null) }}
          onChanged={async () => {
            const { data } = await apiService.getUsers({ skip, limit, active_only: false, is_active: isActiveView, q: q || undefined })
            setUsers(data.users); setSsoRoleMap(!!data.sso_role_map)
            setTotal(data.total ?? 0)
          }}
        />
      )}

      <div className="flex-1 min-h-[200px] overflow-auto thin-scroll border border-[var(--border)]">
        <table className="w-full text-sm">
          <thead className="sticky top-0 z-10 bg-[var(--panel-2)] text-left whitespace-nowrap shadow-[0_1px_0_var(--border)]">
            <tr>
              <th className="p-2">{t('admin.username')}</th>
              <th className="p-2">{t('admin.email')}</th>
              <th className="p-2">{t('admin.role')}</th>
              <th className="p-2">{t('admin.active')}</th>
              <th className="p-2">2FA</th>
              <th className="p-2">
                <span className="inline-flex items-center gap-1">
                  {t('admin.alarmSound')}
                  <InfoTip>{t('admin.alarmSoundHelp')}</InfoTip>
                </span>
              </th>
              <th className="p-2">{t('admin.actions')}</th>
            </tr>
          </thead>
          <tbody>
            {users.map((u) => (
              <tr key={u.id} className="odd:bg-[var(--bg-2)] even:bg-[var(--panel)]">
                <td className="p-2 whitespace-nowrap">{u.username}</td>
                <td className="p-2 whitespace-nowrap">{u.email}</td>
                <td className="p-2">
                  {/* The system owner (only it sees its own row) can do everything
                      whatever its roles, and nobody changes them: say so. */}
                  {u.is_superuser ? (
                    <span className="inline-flex items-center gap-1 whitespace-nowrap" title={t('admin.ownerRoleHelp')} data-testid={`user-owner-role-${u.id}`}>
                      <Lock size={12} className="text-[var(--text-dim)]" aria-hidden /> {t('admin.ownerRole')}
                    </span>
                  ) : null}
                  {/* Every role the user holds reads the same: plain names, comma-separated,
                      each one opening the user's roles editor when this admin may edit them. */}
                  {!u.is_superuser && [
                    { id: u.role_id, name: roles.find(r => r.id === u.role_id)?.name ?? String(u.role_id), extra: false },
                    ...(u.extra_role_ids ?? []).map((id, i) => ({
                      id,
                      name: roles.find(r => r.id === id)?.name ?? u.extra_role_names?.[i] ?? String(id),
                      extra: true,
                    })),
                  ].map((role, i) => (
                    <span key={role.id} data-testid={role.extra ? `user-extra-role-${u.id}-${role.id}` : undefined}>
                      {i > 0 && ', '}
                      {canTouch(u) ? (
                        <button
                          type="button"
                          className="text-[var(--accent)] underline decoration-dotted underline-offset-2 hover:decoration-solid cursor-pointer"
                          title={t('userRoles.roleHelp')}
                          onClick={() => startEdit(u)}
                        >
                          {role.name}
                        </button>
                      ) : role.name}
                    </span>
                  ))}
                  {/* Only when the names don't already say it: full access from a role
                      other than the built-in admin one, such as a custom "Shift lead". */}
                  {u.full_access && !u.is_superuser
                    && ![u.role_id, ...(u.extra_role_ids ?? [])].some((id) => roles.find((r) => r.id === id)?.key === 'admin') && (
                    <span
                      className="ml-1.5 inline-flex items-center text-[10px] px-1.5 py-0.5 bg-[var(--warn)]/15 text-[var(--text)] border border-[var(--warn)]/40"
                      title={t('userRoles.adminBadgeHelp')}
                      data-testid={`user-admin-${u.id}`}
                    >
                      {t('userRoles.adminBadge')}
                    </span>
                  )}
                  {roleFromSso(u, ssoRoleMap) && (
                    <span
                      className="ml-1.5 inline-flex items-center text-[10px] px-1.5 py-0.5 border border-[var(--border)] text-[var(--text-dim)]"
                      title={t('admin.sso.roleNote')}
                      data-testid={`user-role-sso-${u.id}`}
                    >
                      {t('admin.sso.badge')}
                    </span>
                  )}
                  {(u.permission_override_count ?? 0) > 0 && (
                    <button
                      type="button"
                      className="ml-1.5 inline-flex items-center text-[10px] px-1.5 py-0.5 bg-[var(--accent)]/15 text-[var(--text)] border border-transparent hover:border-[var(--accent)] cursor-pointer"
                      title={t('userPerms.badgeHelp')}
                      onClick={() => { setPermsOwnOnly(true); setPermsUser(u); setError(null) }}
                      data-testid={`user-overrides-${u.id}`}
                    >
                      {t('userPerms.badge', { count: u.permission_override_count ?? 0 })}
                    </button>
                  )}
                </td>
                <td className="p-2">
                  <span className={`inline-flex items-center text-xs px-2 py-0.5  ${u.is_active ? 'bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)]' : 'bg-[var(--panel-2)] text-[var(--text-dim)]'}`}>
                    {u.is_active ? t('admin.active') : t('admin.inactive')}
                  </span>
                </td>
                <td className="p-2 text-xs whitespace-nowrap">{isSsoOnly(u) ? <span className="text-[var(--text-dim)]">SSO</span> : u.mfa_enabled ? `Enrolled${(u.mfa_factor_count ?? 0) > 1 ? ` · ${u.mfa_factor_count} apps` : ''}` : <span className="text-[var(--text-dim)]">Not set up</span>}</td>
                <td className="p-2">
                  {u.is_superuser ? (
                    <span className="inline-flex items-center gap-1 text-xs text-[var(--text-dim)] whitespace-nowrap" title={t('admin.alarmSoundSuperuser')}>
                      <Lock size={12} aria-hidden /> {t('admin.alarmAlwaysOn')}
                    </span>
                  ) : (
                    <Switch
                      checked={u.alarm_sound_enabled !== false}
                      onChange={(on) => void setAlarmSound(u, on)}
                      label={t('admin.alarmSoundFor', { user: u.username })}
                      disabled={!canTouch(u)}
                    />
                  )}
                </td>
                <td className="p-2">
                  {/* The owner changes only its own password and two-factor sign-in,
                      on My account; nothing here applies to it. */}
                  {u.is_superuser ? (
                    me?.id === u.id && (
                      <Link to="/settings/account" className="text-sm text-[var(--accent)] hover:underline whitespace-nowrap" data-testid={`user-owner-account-${u.id}`}>
                        {t('admin.ownerAccountLink')}
                      </Link>
                    )
                  ) : (
                  /* Icon actions in fixed slots, so they line up from row to row; the name is in the tooltip. */
                  <div className="flex flex-nowrap items-center gap-0.5">
                    {act(canTouch(u), <Pencil size={16} />, t('admin.edit'), () => startEdit(u))}
                    {act(!u.is_superuser, <ShieldCheck size={16} />, t('userPerms.open').replace('…', ''), () => { setPermsOwnOnly(false); setPermsUser(u); setError(null) }, { testId: `user-perms-${u.id}`, title: t('userPerms.openHelp') })}
                    {act(!u.is_superuser, <Camera size={16} />, t('userCams.open').replace('…', ''), () => { setCamsUser(u); setError(null) }, { testId: `user-cams-${u.id}`, title: t('userCams.openHelp') })}
                    {act(!u.is_superuser, <CalendarClock size={16} />, t('accessExpiry.open'), () => { setExpiryUser(u); setError(null) }, { testId: `user-expiry-${u.id}`, title: t('accessExpiry.openHelp') })}
                    {act(canTouch(u) && me?.id !== u.id && !!u.mfa_enabled && !isSsoOnly(u), <KeyRound size={16} />, t('admin.twoFactor'), () => { setMfaUser(u); setError(null) }, { title: t('admin.twoFactorHelp') })}
                    {/* The divider sets the delete/restore buttons apart; with none of them
                        in the row (your own row, the owner's) it keeps its place but not its line. */}
                    <span
                      className={`mx-1 h-5 w-px ${(isActiveView ? canTouch(u) && me?.id !== u.id : canTouch(u) || (isAdmin && me?.id !== u.id && !u.is_superuser)) ? 'bg-[var(--border)]' : ''}`}
                      aria-hidden
                    />
                    {isActiveView
                      ? act(canTouch(u) && me?.id !== u.id, <Trash2 size={16} />, t('admin.delete'), () => { setConfirmAction({ kind: 'delete', user: u }); setMfaCode(''); setError(null) }, { tone: 'danger' })
                      : act(canTouch(u), <UserCheck size={16} />, t('admin.activateUser'), () => { setConfirmAction({ kind: 'activate', user: u }); setMfaCode(''); setError(null) }, { tone: 'ok' })}
                    {!isActiveView && act(isAdmin && me?.id !== u.id && !u.is_superuser, <Trash2 size={16} />, t('admin.deletePermanently'), () => { setConfirmAction({ kind: 'permanent-delete', user: u }); setMfaCode(''); setError(null) }, { tone: 'danger' })}
                  </div>
                  )}
                </td>
              </tr>
            ))}
            {users.length === 0 && (
              <tr>
                <td colSpan={7} className="p-3 text-center text-[var(--text-dim)]">{t('admin.noUsers')}</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <Pagination
        className="shrink-0 border border-[var(--border)] bg-[var(--panel-2)]"
        page={page} pageSize={limit} total={total} rowCount={users.length}
        pageSizeOptions={[10, 20, 50, 100]} isFetching={loading}
        onPageChange={setPage} onPageSizeChange={(n) => { setLimit(n); setPage(1) }}
        label={t('admin.usersNoun')}
      />
    </div>
  )
}
