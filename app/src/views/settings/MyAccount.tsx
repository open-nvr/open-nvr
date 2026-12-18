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

// The signed-in person's own account: name, e-mail address and password.
// A new e-mail address or password is confirmed with the current password
// and, once the account has an authenticator, a current code (X-MFA-Code).
// Single sign-on accounts get both from their identity provider, and the
// username is changed by an administrator.

import { useEffect, useState } from 'react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useAuth } from '../../auth/AuthContext'
import { usePermissions } from '../../hooks/usePermissions'
import { useSnackbar } from '../../components/Snackbar'
import { useConfirm } from '../../components/ui/ConfirmDialog'
import { useTranslation } from '../../i18n'

type Me = {
  id: number
  username: string
  email: string
  first_name?: string | null
  last_name?: string | null
  role_name?: string | null
  is_superuser: boolean
  mfa_enabled: boolean
  auth_provider?: string | null
}

const input = 'bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm'

export function MyAccount() {
  const { t } = useTranslation()
  const { showSuccess } = useSnackbar()
  const { refreshUser, logout } = useAuth()
  const confirm = useConfirm()
  const { refresh: refreshPermissions } = usePermissions()
  const [me, setMe] = useState<Me | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const [firstName, setFirstName] = useState('')
  const [lastName, setLastName] = useState('')
  const [email, setEmail] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [currentPassword, setCurrentPassword] = useState('')
  const [code, setCode] = useState('')

  const load = async () => {
    try {
      const { data } = await apiService.usersMe()
      setMe(data)
      setFirstName(data.first_name || '')
      setLastName(data.last_name || '')
      setEmail(data.email || '')
    } catch (e) {
      setError(extractApiError(e, t('account.failedLoad')))
    }
  }

  useEffect(() => { void load() }, [])

  if (error && !me) return <div className="text-sm text-[var(--danger)]">{error}</div>
  if (!me) return <div className="text-sm text-[var(--text-dim)]">{t('common.loading')}</div>

  const sso = me.auth_provider === 'oidc'
  // The system administrator changes only its password and two-factor
  // sign-in: its e-mail (the recovery address) and names are locked.
  const locked = !!me.is_superuser
  const emailChanged = email.trim().toLowerCase() !== (me.email || '').toLowerCase()
  const namesChanged = firstName !== (me.first_name || '') || lastName !== (me.last_name || '')
  const credentialChange = emailChanged || !!newPassword
  const mismatch = !!newPassword && newPassword !== confirmPassword
  const confirmReady = !credentialChange || (!!currentPassword && (!me.mfa_enabled || /^\d{6}$/.test(code.trim())))
  const canSave = (namesChanged || credentialChange) && !mismatch && confirmReady && !busy

  const save = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!canSave) return
    setBusy(true)
    setError(null)
    const body: Record<string, string> = {}
    if (namesChanged) { body.first_name = firstName; body.last_name = lastName }
    if (emailChanged) body.email = email.trim()
    if (newPassword) body.password = newPassword
    if (credentialChange) body.current_password = currentPassword
    try {
      await apiService.updateUsersMe(body, credentialChange && me.mfa_enabled ? code.trim() : undefined)
      if (newPassword) {
        // A new password ends every session, this one included.
        showSuccess(t('account.passwordChanged'))
        await logout()
        return
      }
      showSuccess(t('account.saved'))
      setCurrentPassword('')
      setCode('')
      await Promise.all([load(), refreshUser(), refreshPermissions()])
    } catch (err) {
      setError(extractApiError(err, t('account.failedSave')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="space-y-4 max-w-xl" onSubmit={save} data-testid="my-account">
      <h2 className="text-base font-semibold">{t('account.title')}</h2>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm">
        <div className="flex flex-col gap-1">
          <span className="text-xs text-[var(--text-dim)]">{t('account.username')}</span>
          <span className="py-2">{me.username}</span>
          <span className="text-xs text-[var(--text-dim)]">{t('account.usernameNote')}</span>
        </div>
        <div className="flex flex-col gap-1">
          <span className="text-xs text-[var(--text-dim)]">{t('account.role')}</span>
          <span className="py-2">{me.is_superuser ? t('account.superuser') : (me.role_name || '')}</span>
        </div>
        <label className="flex flex-col gap-1">
          <span className="text-xs text-[var(--text-dim)]">{t('account.firstName')}</span>
          <input className={input} value={firstName} maxLength={50} readOnly={locked} disabled={locked} onChange={(e) => setFirstName(e.target.value)} />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-xs text-[var(--text-dim)]">{t('account.lastName')}</span>
          <input className={input} value={lastName} maxLength={50} readOnly={locked} disabled={locked} onChange={(e) => setLastName(e.target.value)} />
        </label>
      </div>

      {sso ? (
        <div className="text-sm text-[var(--text-dim)]" data-testid="my-account-sso">
          <div>{t('account.email')}: {me.email}</div>
          <div>{t('account.ssoNote')}</div>
        </div>
      ) : (
        <fieldset className="border border-[var(--border)] p-3 space-y-3 text-sm">
          <legend className="px-1 font-semibold">{t('account.signIn')}</legend>
          <label className="flex flex-col gap-1">
            <span className="text-xs text-[var(--text-dim)]">{t('account.email')}</span>
            <input className={input} type="email" value={email} readOnly={locked} disabled={locked} onChange={(e) => setEmail(e.target.value)} required />
          </label>
          {locked && (
            <div className="text-xs text-[var(--text-dim)]" data-testid="my-account-owner-locked">{t('account.ownerLocked')}</div>
          )}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="flex flex-col gap-1">
              <span className="text-xs text-[var(--text-dim)]">{t('account.newPassword')}</span>
              <input className={input} type="password" autoComplete="new-password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} minLength={8} maxLength={128} />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-[var(--text-dim)]">{t('account.confirmPassword')}</span>
              <input className={input} type="password" autoComplete="new-password" value={confirmPassword} onChange={(e) => setConfirmPassword(e.target.value)} />
            </label>
          </div>
          {mismatch && <div className="text-xs text-[var(--danger)]">{t('account.mismatch')}</div>}
          {credentialChange && (
            <div className="space-y-2 border-t border-[var(--border)] pt-3">
              <div className="text-xs text-[var(--text-dim)]">{me.mfa_enabled ? t('account.confirmWithCode') : t('account.confirmWithPassword')}</div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <label className="flex flex-col gap-1">
                  <span className="text-xs text-[var(--text-dim)]">{t('account.currentPassword')}</span>
                  <input className={input} type="password" autoComplete="current-password" value={currentPassword} onChange={(e) => setCurrentPassword(e.target.value)} required data-testid="my-account-current-password" />
                </label>
                {me.mfa_enabled && (
                  <label className="flex flex-col gap-1">
                    <span className="text-xs text-[var(--text-dim)]">{t('account.code')}</span>
                    <input className={input} inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} required data-testid="my-account-code" />
                  </label>
                )}
              </div>
              {newPassword && <div className="text-xs text-[var(--warn)]">{t('account.signOutNote')}</div>}
            </div>
          )}
        </fieldset>
      )}

      {error && <div className="text-sm text-[var(--danger)]">{error}</div>}
      <button type="submit" className="px-3 py-1.5 bg-[var(--accent)] text-white text-sm disabled:opacity-50" disabled={!canSave}>
        {t('account.save')}
      </button>

      <fieldset className="border border-[var(--border)] p-3 space-y-2 text-sm">
        <legend className="px-1 font-semibold">{t('account.sessions')}</legend>
        <div className="text-xs text-[var(--text-dim)]">{t('account.sessionsNote')}</div>
        <button type="button" className="px-3 py-1.5 border border-[var(--border)] text-sm disabled:opacity-50"
          disabled={busy} data-testid="my-account-sign-out-everywhere"
          onClick={async () => {
            if (await confirm({ title: t('account.signOutEverywhereConfirm'), confirmLabel: t('account.signOutEverywhere'), danger: true })) void logout({ everywhere: true })
          }}>
          {t('account.signOutEverywhere')}
        </button>
      </fieldset>
    </form>
  )
}
