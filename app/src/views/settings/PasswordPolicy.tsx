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

import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useAuth } from '../../auth/AuthContext'
import { useTranslation } from '../../i18n'

type Policy = {
  min_length: number
  min_classes: number
  disallow_username_email: boolean
  passphrase_enabled: boolean
  passphrase_min_length: number
  history_count: number
  expiration_days?: number | null
  max_failed_attempts: number
  lockout_minutes: number
  reset_token_ttl_minutes: number
  require_mfa_for_privileged: boolean
}

const defaultPolicy: Policy = {
  min_length: 12,
  min_classes: 3,
  disallow_username_email: true,
  passphrase_enabled: true,
  passphrase_min_length: 16,
  history_count: 5,
  expiration_days: null,
  max_failed_attempts: 5,
  lockout_minutes: 15,
  reset_token_ttl_minutes: 15,
  require_mfa_for_privileged: true,
}

export function PasswordPolicy() {
  const { t } = useTranslation()
  const { user: me } = useAuth()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [policy, setPolicy] = useState<Policy>(defaultPolicy)

  const canAdmin = !!me?.is_superuser

  useEffect(() => {
    if (!canAdmin) return
    ;(async () => {
      try {
        setLoading(true)
        setError(null)
        const res = await apiService.getPasswordPolicy()
        const data = res.data as any
        setPolicy({
          min_length: data.min_length,
          min_classes: data.min_classes,
          disallow_username_email: data.disallow_username_email,
          passphrase_enabled: data.passphrase_enabled,
          passphrase_min_length: data.passphrase_min_length,
          history_count: data.history_count,
          expiration_days: data.expiration_days ?? null,
          max_failed_attempts: data.max_failed_attempts,
          lockout_minutes: data.lockout_minutes,
          reset_token_ttl_minutes: data.reset_token_ttl_minutes,
          require_mfa_for_privileged: data.require_mfa_for_privileged,
        })
      } catch (e: any) {
        setError(extractApiError(e, t('admin.failedLoadPolicy')))
      } finally {
        setLoading(false)
      }
    })()
  }, [canAdmin])

  const save = async () => {
    try {
      setLoading(true)
      setError(null)
      await apiService.updatePasswordPolicy({
        ...policy,
        expiration_days: policy.expiration_days ?? null,
      })
    } catch (e: any) {
      setError(extractApiError(e, t('admin.failedSavePolicy')))
    } finally {
      setLoading(false)
    }
  }

  if (!canAdmin) {
    return <div className="text-sm text-[var(--warn)]">{t('admin.only')}</div>
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <h2 className="text-base font-semibold">{t('admin.passwordPolicy')}</h2>
        <button className="ml-auto px-2 py-1 bg-[var(--accent)] text-white" onClick={save} disabled={loading}>{t('admin.save')}</button>
      </div>
      {error && <div className="text-sm text-[var(--danger)]">{error}</div>}
      <div className="grid grid-cols-2 gap-3 text-sm">
        <label className="flex items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2">
          <span>{t('admin.minimumLength')}</span>
          <input type="number" min={4} max={128} className="w-24 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={policy.min_length} onChange={(e) => setPolicy({ ...policy, min_length: Number(e.target.value) })} />
        </label>
        <label className="flex items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2">
          <span>{t('admin.characterClasses')}</span>
          <select className="w-24 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={policy.min_classes} onChange={(e) => setPolicy({ ...policy, min_classes: Number(e.target.value) })}>
            {[1,2,3,4].map(n => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
        <label className="flex items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2">
          <span>{t('admin.disallowIdentity')}</span>
          <input type="checkbox" className="accent-[var(--accent)]" checked={policy.disallow_username_email} onChange={(e) => setPolicy({ ...policy, disallow_username_email: e.target.checked })} />
        </label>
        <label className="flex items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2">
          <span>{t('admin.enablePassphrase')}</span>
          <input type="checkbox" className="accent-[var(--accent)]" checked={policy.passphrase_enabled} onChange={(e) => setPolicy({ ...policy, passphrase_enabled: e.target.checked })} />
        </label>
        <label className="flex items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2">
          <span>{t('admin.passphraseMinLength')}</span>
          <input type="number" min={8} max={256} className="w-24 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={policy.passphrase_min_length} onChange={(e) => setPolicy({ ...policy, passphrase_min_length: Number(e.target.value) })} />
        </label>
        <label className="flex items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2">
          <span>{t('admin.passwordHistory')}</span>
          <input type="number" min={0} max={50} className="w-24 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={policy.history_count} onChange={(e) => setPolicy({ ...policy, history_count: Number(e.target.value) })} />
        </label>
        <label className="flex items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2">
          <span>{t('admin.expirationDays')}</span>
          <input type="number" min={0} max={3650} className="w-24 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={policy.expiration_days ?? 0} onChange={(e) => setPolicy({ ...policy, expiration_days: Number(e.target.value) })} />
        </label>
        <label className="flex items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2">
          <span>{t('admin.maxFailedAttempts')}</span>
          <input type="number" min={0} max={50} className="w-24 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={policy.max_failed_attempts} onChange={(e) => setPolicy({ ...policy, max_failed_attempts: Number(e.target.value) })} />
        </label>
        <label className="flex items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2">
          <span>{t('admin.lockoutMinutes')}</span>
          <input type="number" min={0} max={1440} className="w-24 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={policy.lockout_minutes} onChange={(e) => setPolicy({ ...policy, lockout_minutes: Number(e.target.value) })} />
        </label>
        <label className="flex items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2">
          <span>{t('admin.resetTokenTtl')}</span>
          <input type="number" min={1} max={1440} className="w-24 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={policy.reset_token_ttl_minutes} onChange={(e) => setPolicy({ ...policy, reset_token_ttl_minutes: Number(e.target.value) })} />
        </label>
        {/* Two-step sign-in is set under Access control > Authentication. */}
        <Link to="/rbac/authentication" className="flex items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2 hover:bg-[var(--panel)]">
          <span>{t('mfaPolicy.title')}</span>
          <span className="text-[var(--accent)] underline">{t('mfaPolicy.whereLink')}</span>
        </Link>
      </div>
    </div>
  )
}


