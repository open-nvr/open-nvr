/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

import { useEffect, useState } from 'react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { usePermissions } from '../../hooks/usePermissions'
import { useTranslation } from '../../i18n'
import { Switch } from '../../components/ui/Switch'
import { useAuth } from '../../auth/AuthContext'
import { UsersRound } from 'lucide-react'
import { Badge } from '../../components/ui'
import { Chip } from '../../components/ui/layout'
import { FormSection } from '../../components/ui/form'
import { SettingsPanel, SwitchRow } from './SettingsPanel'

type Delegation = {
  enabled: boolean
  all_access_people: { id: number; username: string; role: string | null; single_sign_on: boolean }[]
  /** Hold users.*, roles.* or permissions.manage without full access (an
   *  older server leaves it out). */
  administering_people?: { id: number; username: string; role: string | null; permissions: string[] }[]
}

/**
 * The superuser-only switch for delegated administration
 * (PUT /admin/delegation). Lists who holds full access through a role
 * before it is turned on: those people become administrators.
 */
export function DelegationSwitch() {
  const { t } = useTranslation()
  const { user } = useAuth()
  const { refresh } = usePermissions()
  const [state, setState] = useState<Delegation | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const isSuper = !!user?.is_superuser

  useEffect(() => {
    if (!isSuper) return
    apiService.getDelegation()
      .then(({ data }) => setState(data))
      .catch((e) => setError(extractApiError(e, t('delegation.failed'))))
  }, [t, isSuper])

  const toggle = async (on: boolean) => {
    setBusy(true)
    setError(null)
    try {
      const { data } = await apiService.setDelegation(on)
      setState(data)
      await refresh()
    } catch (e) {
      setError(extractApiError(e, t('delegation.failed')))
    } finally {
      setBusy(false)
    }
  }

  // A site policy, set by superusers, next to the other sign-in policies.
  if (!isSuper) return null
  if (!state) return error ? <div className="text-xs text-[var(--danger)]">{error}</div> : null
  const people = state.all_access_people
  const admins = state.administering_people ?? []
  return (
    <SettingsPanel
      title={t('delegation.title')}
      icon={<UsersRound size={14} />}
      status={<Badge variant={state.enabled ? 'success' : 'neutral'}>{state.enabled ? t('settingsUi.on') : t('settingsUi.off')}</Badge>}
      description={t('delegation.help')}
      testId="delegation-switch"
    >
      <SwitchRow title={state.enabled ? t('delegation.on') : t('delegation.off')} help={t('delegation.appliesNow')}>
        <Switch checked={state.enabled} onChange={(on) => void toggle(on)} label={t('delegation.title')} disabled={busy} />
      </SwitchRow>
      <FormSection title={t('delegation.allAccessTitle')} description={people.length ? t('delegation.allAccess') : undefined}>
        {people.length > 0 ? (
          <div className="flex flex-wrap gap-2">
            {people.map((p) => (
              <Chip key={p.id} tone="warn" dot>{p.username}{p.role ? ` · ${p.role}` : ''}</Chip>
            ))}
          </div>
        ) : (
          <p className="text-sm text-[var(--text-dim)]">{t('delegation.noAllAccess')}</p>
        )}
      </FormSection>
      {admins.length > 0 && (
        <FormSection title={t('delegation.administeringTitle')} description={t('delegation.administering')}>
          <ul className="divide-y divide-[var(--border)] border border-[var(--border)] rounded-[var(--radius-card)]">
            {admins.map((p) => (
              <li key={p.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-sm">
                <span className="font-medium">{p.username}</span>
                {p.role && <span className="text-xs text-[var(--text-dim)]">{p.role}</span>}
                <span className="flex flex-wrap gap-1 ml-auto">
                  {p.permissions.map((perm) => <code key={perm} className="text-[11px] px-1.5 py-0.5 bg-[var(--bg-2)] border border-[var(--border)] rounded-[var(--radius)]">{perm}</code>)}
                </span>
              </li>
            ))}
          </ul>
        </FormSection>
      )}
      {error && <div role="alert" className="text-sm text-[var(--danger)]">{error}</div>}
    </SettingsPanel>
  )
}
