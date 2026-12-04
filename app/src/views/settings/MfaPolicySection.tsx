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

// Access control > Authentication: who must use two-step sign-in. Saving
// asks for the admin's password and a current code (just the password for
// an admin who has no authenticator, where the site already allows that).

import { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, KeyRound } from 'lucide-react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useAuth } from '../../auth/AuthContext'
import { useSnackbar } from '../../components/Snackbar'
import { Button } from '../../components/ui'
import { StepUpCode, stepUpReady, usePasswordStepUp } from '../../components/StepUpCode'
import { useTranslation } from '../../i18n'

export type MfaPolicy = 'required' | 'admins' | 'optional'
const POLICIES: MfaPolicy[] = ['required', 'admins', 'optional']

const input = 'bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm w-full'

export function MfaPolicySection() {
  const { t } = useTranslation()
  const { user, refreshUser } = useAuth()
  const { showError, showSuccess } = useSnackbar()
  const passwordOnly = usePasswordStepUp()
  const [current, setCurrent] = useState<MfaPolicy | null>(null)
  const [withoutMfa, setWithoutMfa] = useState(0)
  const [draft, setDraft] = useState<MfaPolicy>('required')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const { data } = await apiService.getMfaPolicy()
      setCurrent(data.policy)
      setDraft(data.policy)
      setWithoutMfa(data.accounts_without_mfa ?? 0)
    } catch (e) {
      showError(extractApiError(e, t('mfaPolicy.loadFailed')))
    }
  }, [showError, t])

  useEffect(() => { if (user?.is_superuser) load() }, [load, user?.is_superuser])

  if (!user?.is_superuser || current === null) return null

  const changed = draft !== current
  // An admin without MFA, on a site that lets them, confirms with the password alone.
  const ready = !!password && (passwordOnly || stepUpReady(code))
  // Saving a stricter policy walls an admin who has no authenticator yet.
  const willWallMe = !user.mfa_enabled && (draft === 'required' || draft === 'admins')

  const save = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const { data } = await apiService.updateMfaPolicy(draft, password, passwordOnly ? undefined : code.trim())
      setCurrent(data.policy)
      setWithoutMfa(data.accounts_without_mfa ?? 0)
      setPassword('')
      setCode('')
      showSuccess(t('mfaPolicy.saved'))
      // Whether this account itself must now enrol.
      await refreshUser()
    } catch (err) {
      setError(extractApiError(err, t('mfaPolicy.saveFailed')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="space-y-4" data-testid="mfa-policy">
      <div className="flex items-center gap-2 text-base font-semibold"><KeyRound size={18} /> {t('mfaPolicy.title')}</div>
      <p className="text-sm text-[var(--text-dim)]">{t('mfaPolicy.help')}</p>

      <form onSubmit={save} className="space-y-3 max-w-2xl">
        <fieldset className="space-y-2">
          <legend className="sr-only">{t('mfaPolicy.title')}</legend>
          {POLICIES.map((p) => (
            <label
              key={p}
              className={`flex items-start gap-3 p-3 border cursor-pointer ${
                draft === p ? 'border-[var(--accent)] bg-[var(--accent)]/5' : 'border-[var(--border)] hover:bg-[var(--panel-2)]'
              }`}
            >
              <input
                type="radio"
                name="mfa-policy"
                value={p}
                checked={draft === p}
                onChange={() => { setDraft(p); setError(null) }}
                className="mt-1 accent-[var(--accent)]"
                data-testid={`mfa-policy-${p}`}
              />
              <span className="space-y-0.5">
                <span className="block text-sm font-medium">
                  {t(`mfaPolicy.${p}`)}
                  {p === current && <span className="ml-2 text-xs font-normal text-[var(--text-dim)]">{t('mfaPolicy.current')}</span>}
                </span>
                <span className="block text-xs text-[var(--text-dim)]">{t(`mfaPolicy.${p}Help`)}</span>
              </span>
            </label>
          ))}
        </fieldset>

        {draft !== 'required' && (
          <div
            role="note"
            className="flex items-start gap-2 p-3 text-sm border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] bg-[color-mix(in_oklab,var(--warn)_12%,transparent)]"
            data-testid="mfa-policy-warning"
          >
            <AlertTriangle size={16} className="mt-0.5 shrink-0 text-[var(--warn)]" />
            <span>
              {t('mfaPolicy.warning')}
              {current !== 'required' && withoutMfa > 0 && (
                <> {t('mfaPolicy.withoutCount', { count: withoutMfa })}</>
              )}
            </span>
          </div>
        )}

        {changed && (
          <div className="space-y-3 p-3 border border-[var(--border)] bg-[var(--bg-2)]">
            <p className="text-xs text-[var(--text-dim)]">
              {passwordOnly ? t('mfaPolicy.confirmPassword') : t('mfaPolicy.confirmBoth')}
            </p>
            {willWallMe && <p className="text-xs text-[var(--warn)]">{t('mfaPolicy.willWallMe')}</p>}
            {error && <div role="alert" className="text-sm text-[var(--danger)]">{error}</div>}
            <label className="block">
              <span className="text-xs text-[var(--text-dim)]">{t('twoFactor.password')}</span>
              <input className={input} type="password" autoComplete="current-password" value={password}
                onChange={(e) => setPassword(e.target.value)} data-testid="mfa-policy-password" />
            </label>
            {!passwordOnly && (
              <label className="block">
                <span className="text-xs text-[var(--text-dim)]">{t('twoFactor.currentCode')}</span>
                <StepUpCode value={code} onChange={setCode} className={`${input} tracking-widest`} data-testid="mfa-policy-code" />
              </label>
            )}
            <div className="flex gap-2">
              <Button variant="outline" onClick={() => { setDraft(current); setPassword(''); setCode(''); setError(null) }}>
                {t('twoFactor.cancel')}
              </Button>
              <Button variant="primary" type="submit" disabled={busy || !ready} data-testid="mfa-policy-save">
                {busy ? t('mfaPolicy.saving') : t('mfaPolicy.save')}
              </Button>
            </div>
          </div>
        )}
      </form>
    </section>
  )
}
