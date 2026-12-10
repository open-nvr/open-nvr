// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// Single sign-in, "ask" mode: the account is already signed in somewhere
// else, so the sign-in stopped after the password (and code) passed. Shows
// where the other sessions are and offers to sign them out and carry on,
// with the short-lived ticket the server gave (no password or code again).

import { useState } from 'react'
import { AlertTriangle, Loader2, LogIn, Monitor } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { apiService } from '../lib/apiService'
import { extractApiError } from '../lib/apiError'
import { useAuth } from '../auth/AuthContext'
import { useDateFormat, useTranslation } from '../i18n'
import { AuthAlert, authButton, authLink } from './AuthLayout'

export type OpenSession = {
  device: string
  ip: string | null
  method: string | null
  started_at: string | null
  last_seen_at: string | null
}

export type SessionConflictInfo = {
  message?: string
  sessions: OpenSession[]
  takeover_token: string
}

/** The 409 "signed in somewhere else" answer of a sign-in, or null. */
export function sessionConflictOf(err: any): SessionConflictInfo | null {
  const detail = err?.data?.detail
  if (err?.status === 409 && detail && typeof detail === 'object' && detail.error === 'session_conflict') {
    return detail as SessionConflictInfo
  }
  return null
}

export function SessionConflict({ conflict, onCancel }: { conflict: SessionConflictInfo; onCancel: () => void }) {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const { loginWithTokens } = useAuth()
  const navigate = useNavigate()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const takeOver = async () => {
    setBusy(true)
    setError(null)
    try {
      const { data } = await apiService.sessionTakeover(conflict.takeover_token)
      await loginWithTokens(data)
      navigate('/', { replace: true })
    } catch (e) {
      setError(extractApiError(e, t('session.takeoverFailed')))
      setBusy(false)
    }
  }

  return (
    <div className="space-y-4" data-testid="session-conflict">
      <AuthAlert tone="warn" icon={<AlertTriangle size={16} />}>{t('session.conflict')}</AuthAlert>
      <ul className="space-y-2">
        {conflict.sessions.map((s, i) => (
          <li key={i} className="flex items-start gap-3 border border-[#2a3a4f] p-3 text-sm">
            <Monitor size={16} className="mt-0.5 shrink-0 text-[var(--text-dim)]" />
            <div className="space-y-0.5">
              <div className="font-medium">{s.device}{s.ip ? ` · ${s.ip}` : ''}</div>
              <div className="text-xs text-[var(--text-dim)]">
                {t('session.started', { time: fmt.dateTime(s.started_at) })} · {t('session.lastActive', { time: fmt.dateTime(s.last_seen_at) })}
              </div>
            </div>
          </li>
        ))}
      </ul>
      {error && <AuthAlert tone="error" icon={<AlertTriangle size={16} />}>{error}</AuthAlert>}
      <button type="button" className={authButton} disabled={busy} onClick={() => void takeOver()}>
        {busy ? <Loader2 size={16} className="animate-spin" /> : <LogIn size={16} />}
        {t('session.signOutOtherAndContinue')}
      </button>
      <div className="text-center text-sm">
        <button type="button" className={authLink} disabled={busy} onClick={onCancel}>{t('session.cancel')}</button>
      </div>
    </div>
  )
}
