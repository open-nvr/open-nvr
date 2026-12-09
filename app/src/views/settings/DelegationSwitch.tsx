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
  const { refresh } = usePermissions()
  const [state, setState] = useState<Delegation | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    apiService.getDelegation()
      .then(({ data }) => setState(data))
      .catch((e) => setError(extractApiError(e, t('delegation.failed'))))
  }, [t])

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

  if (!state) return error ? <div className="text-xs text-[var(--danger)]">{error}</div> : null
  const people = state.all_access_people
  return (
    <div className="border border-[var(--border)] bg-[var(--panel-2)] p-3 space-y-2 text-sm" data-testid="delegation-switch">
      <div className="flex items-center gap-3">
        <span className="font-semibold">{t('delegation.title')}</span>
        <Switch checked={state.enabled} onChange={(on) => void toggle(on)} label={t('delegation.title')} disabled={busy} />
      </div>
      <p className="text-xs text-[var(--text-dim)]">{t('delegation.help')}</p>
      {people.length > 0 ? (
        <div className="text-xs">
          <span className="text-[var(--warn)]">{t('delegation.allAccess')}</span>{' '}
          {people.map((p) => `${p.username}${p.role ? ` (${p.role})` : ''}`).join(', ')}
        </div>
      ) : (
        <div className="text-xs text-[var(--text-dim)]">{t('delegation.noAllAccess')}</div>
      )}
      {(state.administering_people ?? []).length > 0 && (
        <div className="text-xs">
          <span className="text-[var(--warn)]">{t('delegation.administering')}</span>{' '}
          {(state.administering_people ?? [])
            .map((p) => `${p.username}${p.role ? ` (${p.role})` : ''}: ${p.permissions.join(', ')}`)
            .join('; ')}
        </div>
      )}
      {error && <div className="text-xs text-[var(--danger)]">{error}</div>}
    </div>
  )
}
