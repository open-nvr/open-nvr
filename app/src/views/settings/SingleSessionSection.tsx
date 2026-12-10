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
    <section className="space-y-4" data-testid="single-session">
      <div className="flex items-center gap-2 text-base font-semibold"><MonitorSmartphone size={18} /> {t('singleSession.title')}</div>
      <p className="text-sm text-[var(--text-dim)]">{t('singleSession.help')}</p>
      <div className="space-y-2">
        {MODES.map((m) => (
          <label key={m} className="flex items-start gap-2 text-sm">
            <input type="radio" name="single-session-mode" className="mt-1 accent-[var(--accent)]"
              checked={draft.mode === m} onChange={() => pickMode(m)} data-testid={`single-session-${m}`} />
            <span>
              <span className="font-medium">{t(`singleSession.mode.${m}`)}</span>
              <span className="block text-xs text-[var(--text-dim)]">{t(`singleSession.modeHelp.${m}`)}</span>
            </span>
          </label>
        ))}
      </div>
      {draft.mode !== 'off' && (
        <div className="space-y-2">
          <div className="text-sm font-medium">{t('singleSession.who')}</div>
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
          {!everyone && (
            <div className="flex flex-wrap gap-3 pl-6">
              {roles.map((r) => (
                <label key={r.id} className="flex items-center gap-1.5 text-sm">
                  <input type="checkbox" className="accent-[var(--accent)]" checked={draft.role_ids.includes(r.id)}
                    onChange={(e) => toggleRole(r.id, e.target.checked)} />
                  {r.name}
                </label>
              ))}
            </div>
          )}
          <p className="text-xs text-[var(--text-dim)]">{t('singleSession.idleNote')}</p>
        </div>
      )}
      <button type="button" className="px-4 py-2 text-sm bg-[var(--accent)] text-white disabled:opacity-50"
        disabled={busy || !changed} onClick={() => void save()} data-testid="single-session-save">
        {t('singleSession.save')}
      </button>
    </section>
  )
}
