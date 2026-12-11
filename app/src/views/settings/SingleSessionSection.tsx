// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// Single sign-in (superusers): one open session per account, for everyone
// or for chosen roles. "Newest sign-in wins" signs the other session out;
// "Ask first" stops the new sign-in and offers to sign the other one out.

import { useCallback, useEffect, useState } from 'react'
import { MonitorSmartphone } from 'lucide-react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useAuth } from '../../auth/AuthContext'
import { useSnackbar } from '../../components/Snackbar'
import { useTranslation } from '../../i18n'
import { Badge } from '../../components/ui'
import { Chip } from '../../components/ui/layout'
import { FormSection } from '../../components/ui/form'
import { OptionCard, SettingsFooter, SettingsPanel } from './SettingsPanel'

type Mode = 'off' | 'newest_wins' | 'ask'
const MODES: Mode[] = ['off', 'newest_wins', 'ask']
type Policy = { mode: Mode; role_ids: number[] }

export function SingleSessionSection() {
  const { t } = useTranslation()
  const { user } = useAuth()
  const { showError, showSuccess } = useSnackbar()
  const [saved, setSaved] = useState<Policy | null>(null)
  const [draft, setDraft] = useState<Policy>({ mode: 'off', role_ids: [] })
  const [roles, setRoles] = useState<Array<{ id: number; name: string }>>([])
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      const [{ data: p }, { data: r }] = await Promise.all([
        apiService.getSingleSessionPolicy(),
        apiService.getRoles(),
      ])
      setSaved(p as Policy)
      setDraft(p as Policy)
      setRoles(((r as any).roles ?? r ?? []) as Array<{ id: number; name: string }>)
    } catch (e) {
      showError(extractApiError(e, t('singleSession.loadFailed')))
    }
  }, [showError, t])

  useEffect(() => { if (user?.is_superuser) void load() }, [load, user?.is_superuser])

  if (!user?.is_superuser || saved === null) return null

  const everyone = draft.role_ids.length === 0
  const changed = JSON.stringify(draft) !== JSON.stringify(saved)

  const pickMode = (mode: Mode) => setDraft((d) => ({ ...d, mode }))
  const toggleRole = (id: number, on: boolean) => setDraft((d) => ({
    ...d,
    role_ids: on ? [...d.role_ids, id].sort((a, b) => a - b) : d.role_ids.filter((x) => x !== id),
  }))

  const save = async () => {
    setBusy(true)
    try {
      const { data } = await apiService.setSingleSessionPolicy(draft)
      setSaved(data as Policy)
      setDraft(data as Policy)
      showSuccess(t('singleSession.saved'))
    } catch (e) {
      showError(extractApiError(e, t('singleSession.saveFailed')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <SettingsPanel
      title={t('singleSession.title')}
      icon={<MonitorSmartphone size={14} />}
      status={<Badge variant={saved.mode === 'off' ? 'neutral' : 'success'}>{t(`singleSession.mode.${saved.mode}`)}</Badge>}
      description={t('singleSession.help')}
      testId="single-session"
      footer={(
        <SettingsFooter dirty={changed} busy={busy} onSave={() => void save()} onDiscard={() => setDraft(saved)} />
      )}
    >
      <fieldset className="grid grid-cols-1 md:grid-cols-3 gap-2">
        <legend className="sr-only">{t('singleSession.title')}</legend>
        {MODES.map((m) => (
          <OptionCard
            key={m}
            name="single-session-mode"
            checked={draft.mode === m}
            onChange={() => pickMode(m)}
            title={t(`singleSession.mode.${m}`)}
            help={t(`singleSession.modeHelp.${m}`)}
            testId={`single-session-${m}`}
          />
        ))}
      </fieldset>
      {draft.mode !== 'off' && (
        <FormSection title={t('singleSession.who')} description={t('singleSession.idleNote')}>
          <div className="flex flex-wrap gap-x-6 gap-y-2">
            <label className="flex items-center gap-2 text-sm">
              <input type="radio" name="single-session-who" className="accent-[var(--accent)]" checked={everyone}
                onChange={() => setDraft((d) => ({ ...d, role_ids: [] }))} />
              {t('singleSession.everyone')}
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input type="radio" name="single-session-who" className="accent-[var(--accent)]" checked={!everyone}
                onChange={() => { if (everyone && roles[0]) toggleRole(roles[0].id, true) }} />
              {t('singleSession.onlyRoles')}
            </label>
          </div>
          {!everyone && (
            <div className="flex flex-wrap gap-2">
              {roles.map((r) => (
                <Chip key={r.id} selected={draft.role_ids.includes(r.id)} onClick={() => toggleRole(r.id, !draft.role_ids.includes(r.id))}>
                  {r.name}
                </Chip>
              ))}
            </div>
          )}
        </FormSection>
      )}
    </SettingsPanel>
  )
}
