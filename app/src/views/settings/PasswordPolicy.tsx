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
import { LockKeyhole } from 'lucide-react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useSnackbar } from '../../components/Snackbar'
import { useTranslation } from '../../i18n'
import { Field, FormSection, Input, Select } from '../../components/ui/form'
import { Switch } from '../../components/ui/Switch'
import { SettingsFooter, SettingsPanel, SwitchRow } from './SettingsPanel'
import { usePermissions } from '../../hooks/usePermissions'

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

const KEYS: (keyof Policy)[] = [
  'min_length', 'min_classes', 'disallow_username_email', 'passphrase_enabled', 'passphrase_min_length',
  'history_count', 'expiration_days', 'max_failed_attempts', 'lockout_minutes', 'reset_token_ttl_minutes',
  'require_mfa_for_privileged',
]

const pick = (data: any): Policy => {
  const p = Object.fromEntries(KEYS.map((k) => [k, data[k]])) as Policy
  return { ...p, expiration_days: p.expiration_days ?? null }
}

/** A number field with its unit after it. */
function NumberField({ label, hint, value, min, max, unit, disabled, onChange }: {
  label: string
  hint?: string
  value: number
  min: number
  max: number
  unit?: string
  disabled?: boolean
  onChange: (n: number) => void
}) {
  return (
    <Field label={label} hint={hint}>
      {(id, describedBy) => (
        <div className="flex items-center gap-2">
          <Input id={id} aria-describedby={describedBy} type="number" min={min} max={max} className="w-28"
            value={value} disabled={disabled} onChange={(e) => onChange(Number(e.target.value))} />
          {unit && <span className="text-xs text-[var(--text-dim)]">{unit}</span>}
        </div>
      )}
    </Field>
  )
}

/**
 * The password rules: strength, passphrases, lockout, and reuse and expiry
 * (history, maximum age, reset-link lifetime; enforced since #1253).
 */
export function PasswordPolicySection() {
  const { t } = useTranslation()
  const { isAdmin } = usePermissions()
  const { showError, showSuccess } = useSnackbar()
  const [saved, setSaved] = useState<Policy | null>(null)
  const [policy, setPolicy] = useState<Policy | null>(null)
  const [busy, setBusy] = useState(false)
  const isSuper = isAdmin

  useEffect(() => {
    if (!isSuper) return
    apiService.getPasswordPolicy()
      .then(({ data }) => { const p = pick(data); setSaved(p); setPolicy(p) })
      .catch((e) => showError(extractApiError(e, t('admin.failedLoadPolicy'))))
  }, [isSuper, showError, t])

  if (!isSuper || !policy || !saved) return null

  const dirty = JSON.stringify(policy) !== JSON.stringify(saved)
  const set = (patch: Partial<Policy>) => setPolicy({ ...policy, ...patch })

  const save = async () => {
    setBusy(true)
    try {
      const { data } = await apiService.updatePasswordPolicy({ ...policy, expiration_days: policy.expiration_days || null })
      const p = data ? pick({ ...policy, ...(data as any) }) : policy
      setSaved(p)
      setPolicy(p)
      showSuccess(t('authSettings.saved'))
    } catch (e) {
      showError(extractApiError(e, t('admin.failedSavePolicy')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <SettingsPanel
      title={t('passwordRules.title')}
      icon={<LockKeyhole size={14} />}
      description={t('passwordRules.help')}
      testId="password-policy"
      footer={<SettingsFooter dirty={dirty} busy={busy} onSave={() => void save()} onDiscard={() => setPolicy(saved)} />}
    >
      <FormSection title={t('passwordRules.strength')}>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          <NumberField label={t('admin.minimumLength')} unit={t('passwordRules.characters')} min={4} max={128}
            value={policy.min_length} onChange={(n) => set({ min_length: n })} />
          <Field label={t('admin.characterClasses')} hint={t('passwordRules.classesHint')}>
            <Select className="w-28" value={policy.min_classes} onChange={(e) => set({ min_classes: Number(e.target.value) })}>
              {[1, 2, 3, 4].map((n) => <option key={n} value={n}>{n}</option>)}
            </Select>
          </Field>
        </div>
        <SwitchRow title={t('admin.disallowIdentity')}>
          <Switch checked={policy.disallow_username_email} onChange={(on) => set({ disallow_username_email: on })} label={t('admin.disallowIdentity')} />
        </SwitchRow>
      </FormSection>

      <FormSection title={t('passwordRules.passphrases')}>
        <SwitchRow title={t('admin.enablePassphrase')} help={t('passwordRules.passphraseHint')}>
          <Switch checked={policy.passphrase_enabled} onChange={(on) => set({ passphrase_enabled: on })} label={t('admin.enablePassphrase')} />
        </SwitchRow>
        {policy.passphrase_enabled && (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
            <NumberField label={t('admin.passphraseMinLength')} unit={t('passwordRules.characters')} min={8} max={256}
              value={policy.passphrase_min_length} onChange={(n) => set({ passphrase_min_length: n })} />
          </div>
        )}
      </FormSection>

      <FormSection title={t('passwordRules.lockout')}>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {/* At least 1: the server locks once failures reach this number, so 0 locks at the first one. */}
          <NumberField label={t('admin.maxFailedAttempts')} hint={t('passwordRules.attemptsHint')} min={1} max={50}
            value={policy.max_failed_attempts} onChange={(n) => set({ max_failed_attempts: n })} />
          <NumberField label={t('passwordRules.lockFor')} hint={t('passwordRules.lockForHint')} unit={t('passwordRules.minutes')} min={0} max={1440}
            value={policy.lockout_minutes} onChange={(n) => set({ lockout_minutes: n })} />
        </div>
      </FormSection>

      <FormSection title={t('passwordRules.reuse')}>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          <NumberField label={t('passwordRules.history')} hint={t('passwordRules.historyHint')} unit={t('passwordRules.passwords')} min={0} max={50}
            value={policy.history_count} onChange={(n) => set({ history_count: n })} />
          <NumberField label={t('passwordRules.expiry')} hint={t('passwordRules.expiryHint')} unit={t('passwordRules.days')} min={0} max={3650}
            value={policy.expiration_days ?? 0} onChange={(n) => set({ expiration_days: n || null })} />
          <NumberField label={t('passwordRules.resetLink')} hint={t('passwordRules.resetLinkHint')} unit={t('passwordRules.minutes')} min={1} max={1440}
            value={policy.reset_token_ttl_minutes} onChange={(n) => set({ reset_token_ttl_minutes: n })} />
        </div>
      </FormSection>
    </SettingsPanel>
  )
}
