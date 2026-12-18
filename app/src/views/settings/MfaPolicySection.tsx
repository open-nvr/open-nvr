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
import { Badge, Button } from '../../components/ui'
import { Field, FormSection, Input } from '../../components/ui/form'
import { OptionCard, SettingsPanel } from './SettingsPanel'
import { StepUpCode, stepUpReady, usePasswordStepUp } from '../../components/StepUpCode'
import { useTranslation } from '../../i18n'
import { usePermissions } from '../../hooks/usePermissions'

export type MfaPolicy = 'required' | 'admins' | 'optional'
const POLICIES: MfaPolicy[] = ['required', 'admins', 'optional']

const input = 'w-full bg-[var(--panel)] text-[var(--text)] border border-[var(--border)] rounded-[var(--radius-input)] px-2.5 py-1.5 text-sm focus:outline-none focus:border-[var(--accent)]'

export function MfaPolicySection() {
  const { t } = useTranslation()
  const { user, refreshUser } = useAuth()
  const { isAdmin } = usePermissions()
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

  useEffect(() => { if (isAdmin) load() }, [load, isAdmin])

  if (!isAdmin || !user || current === null) return null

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

  const discard = () => { setDraft(current); setPassword(''); setCode(''); setError(null) }

  return (
    <form onSubmit={save}>
      <SettingsPanel
        title={t('mfaPolicy.title')}
        icon={<KeyRound size={14} />}
        status={<Badge variant={current === 'optional' ? 'warning' : 'success'}>{t(`mfaPolicy.${current}`)}</Badge>}
        description={t('mfaPolicy.help')}
        testId="mfa-policy"
        footer={(
          <div className="flex flex-wrap items-center gap-2 px-4 py-2.5 border-t border-[var(--border)] bg-[color-mix(in_oklab,var(--bg-2)_55%,var(--panel-2))]">
            {changed && <span className="text-xs text-[var(--text-dim)]">{t('settingsUi.unsaved')}</span>}
            <div className="ml-auto flex items-center gap-2">
              <Button variant="ghost" disabled={!changed || busy} onClick={discard}>{t('settingsUi.discard')}</Button>
              <Button variant="primary" type="submit" disabled={!changed || busy || !ready} data-testid="mfa-policy-save">
                {busy ? t('mfaPolicy.saving') : t('mfaPolicy.save')}
              </Button>
            </div>
          </div>
        )}
      >
        <fieldset className="grid grid-cols-1 md:grid-cols-3 gap-2">
          <legend className="sr-only">{t('mfaPolicy.title')}</legend>
          {POLICIES.map((p) => (
            <OptionCard
              key={p}
              name="mfa-policy"
              checked={draft === p}
              onChange={() => { setDraft(p); setError(null) }}
              title={t(`mfaPolicy.${p}`)}
              help={t(`mfaPolicy.${p}Help`)}
              note={p === current ? t('mfaPolicy.current') : undefined}
              testId={`mfa-policy-${p}`}
            />
          ))}
        </fieldset>

        {draft !== 'required' && (
          <div
            role="note"
            className="flex items-start gap-2 p-3 text-sm rounded-[var(--radius-card)] border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] bg-[color-mix(in_oklab,var(--warn)_12%,transparent)]"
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
          <FormSection title={t('mfaPolicy.confirmTitle')} description={passwordOnly ? t('mfaPolicy.confirmPassword') : t('mfaPolicy.confirmBoth')}>
            {willWallMe && <p className="text-xs text-[var(--warn)]">{t('mfaPolicy.willWallMe')}</p>}
            {error && <div role="alert" className="text-sm text-[var(--danger)]">{error}</div>}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 max-w-2xl">
              <Field label={t('twoFactor.password')}>
                <Input type="password" autoComplete="current-password" value={password}
                  onChange={(e) => setPassword(e.target.value)} data-testid="mfa-policy-password" />
              </Field>
              {!passwordOnly && (
                <Field label={t('twoFactor.currentCode')}>
                  <StepUpCode value={code} onChange={setCode} className={`${input} tracking-widest`} data-testid="mfa-policy-code" />
                </Field>
              )}
            </div>
          </FormSection>
        )}
      </SettingsPanel>
    </form>
  )
}
