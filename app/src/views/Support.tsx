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

import React, { useCallback, useMemo, useState } from 'react'
import { useAuth } from '../auth/AuthContext'
import { apiService } from '../lib/apiService'
import { useTranslation, useDateFormat, type DateFormatters } from '../i18n'
import { CommunityCard, TeamCard } from '../components/Community'
import { PageHeader } from '../components/ui'
import { usePermissions } from '../hooks/usePermissions'

type DiagItem = {
  key: string
  label: string
  status: 'idle' | 'ok' | 'warn' | 'error' | 'running'
  message?: string
  details?: any
}

type MediaSnapshot = { global?: unknown; pathdefaults?: unknown; paths?: unknown }

export function Support() {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const { user } = useAuth()
  const { isAdmin } = usePermissions()
  const canAdmin = isAdmin
  const [health, setHealth] = useState<any | null>(null)
  const [diag, setDiag] = useState<Record<string, DiagItem>>({})
  const [mtx, setMtx] = useState<MediaSnapshot | null>(null)
  const [snapshotRefreshing, setSnapshotRefreshing] = useState(false)
  const [settings, setSettings] = useState<{ webrtc?: any; media_source?: any } | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const envApiBase = (import.meta as any)?.env?.VITE_API_BASE_URL as string | undefined
  const browserUa = typeof navigator !== 'undefined' ? navigator.userAgent : 'unknown'
  const appOrigin = typeof window !== 'undefined' ? window.location.origin : 'unknown'

  const resetDiag = useCallback(() => setDiag({}), [])

  const runDiagnostics = useCallback(async () => {
    resetDiag()
    setNotice(null)
    setError(null)
    const upd = (k: string, patch: Partial<DiagItem>) =>
      setDiag((d) => {
        const prev = d[k] || { key: k, label: k, status: 'idle' as DiagItem['status'] }
        const merged: DiagItem = { ...prev, ...patch }
        // Ensure required fields and canonical values
        merged.key = k
        if (!merged.label) merged.label = k
        if (!merged.status) merged.status = 'idle'
        return { ...d, [k]: merged }
      })

    // Health
    const kHealth = 'health'
    upd(kHealth, { label: t('support.diag.health'), status: 'running' })
    try {
      const h = await apiService.getHealth()
      setHealth(h.data)
      upd(kHealth, { status: 'ok', message: t('support.diag.healthOk', { service: h.data?.service || '-', version: h.data?.version || '?' }), details: h.data })
    } catch (e: any) {
      upd(kHealth, { status: 'error', message: e?.data?.detail || e?.message || t('support.diag.healthFailed') })
    }

    // WebRTC client config
    const kRtc = 'rtc'
    upd(kRtc, { label: t('support.diag.rtc'), status: 'running' })
    try {
      const rtc = await apiService.getWebRTCClientConfig()
      setSettings((s) => ({ ...(s || {}), webrtc: rtc.data }))
      upd(kRtc, { status: 'ok', message: t('support.diag.rtcOk'), details: rtc.data })
    } catch (e: any) {
      upd(kRtc, { status: 'warn', message: e?.data?.detail || t('support.diag.rtcUnavailable') })
    }

    // Media Server (admin-only)
    if (canAdmin) {
      const kMtx = 'media_server'
      upd(kMtx, { label: t('support.diag.mediaServer'), status: 'running' })
      try {
        const [g, pd, pl] = await Promise.allSettled([
          apiService.mtxGlobalGet(),
          apiService.mtxPathdefaultsGet(),
          apiService.mtxPathsList(),
        ])
        const snap: any = {}
        if (g.status === 'fulfilled') snap.global = g.value.data?.details ?? g.value.data
        if (pd.status === 'fulfilled') snap.pathdefaults = pd.value.data?.details ?? pd.value.data
        if (pl.status === 'fulfilled') snap.paths = pl.value.data?.details ?? pl.value.data
        setMtx(snap)
        upd(kMtx, { status: 'ok', message: t('support.diag.mediaServerOk'), details: { keys: Object.keys(snap) } })
      } catch (e: any) {
        upd(kMtx, { status: 'warn', message: e?.data?.detail || e?.message || t('support.diag.mediaServerUnreachable') })
      }

      // Admin settings
      const kMs = 'media_source'
      upd(kMs, { label: t('support.diag.mediaSource'), status: 'running' })
      try {
        const ms = await apiService.getMediaSourceSettings()
        setSettings((s) => ({ ...(s || {}), media_source: ms.data }))
        upd(kMs, { status: 'ok', message: t('support.diag.mediaSourceOk'), details: ms.data })
      } catch (e: any) {
        upd(kMs, { status: 'warn', message: e?.data?.detail || t('support.diag.mediaSourceUnavailable') })
      }
    }

    setNotice(t('support.diag.completed'))
  }, [canAdmin, resetDiag, t])

  const refreshMediaSnapshot = useCallback(async () => {
    setSnapshotRefreshing(true)
    setError(null)
    try {
      const results = await Promise.allSettled([
        apiService.mtxGlobalGet(),
        apiService.mtxPathdefaultsGet(),
        apiService.mtxPathsList(),
      ])
      const snapshot: MediaSnapshot = {}
      if (results[0].status === 'fulfilled') snapshot.global = results[0].value.data?.details ?? results[0].value.data
      if (results[1].status === 'fulfilled') snapshot.pathdefaults = results[1].value.data?.details ?? results[1].value.data
      if (results[2].status === 'fulfilled') snapshot.paths = results[2].value.data?.details ?? results[2].value.data
      if (results.every((result) => result.status === 'rejected')) {
        throw results[0].status === 'rejected' ? results[0].reason : new Error(t('support.snapshotUnavailable'))
      }
      setMtx(snapshot)
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : t('support.snapshotUnavailable'))
    } finally {
      setSnapshotRefreshing(false)
    }
  }, [t])

  const supportBundle = useMemo(() => {
    return {
      generated_at: new Date().toISOString(),
      location: typeof window !== 'undefined' ? window.location.href : undefined,
      app_origin: appOrigin,
      env_api_base: envApiBase || undefined,
      browser: browserUa,
      user: user ? { id: user.id, username: user.username, is_superuser: user.is_superuser } : null,
      health,
      diagnostics: Object.values(diag).map((d) => ({ key: d.key, label: d.label, status: d.status, message: d.message })),
      settings: settings || undefined,
      media_server: mtx || undefined,
    }
  }, [appOrigin, envApiBase, browserUa, user, health, diag, settings, mtx])

  const downloadBundle = useCallback(() => {
    try {
      const content = JSON.stringify(supportBundle, null, 2)
      const blob = new Blob([content], { type: 'application/json' })
      const ts = new Date().toISOString().replace(/[:.]/g, '-')
      const name = `opennvr-support-${ts}.json`
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = name
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      setNotice(t('support.downloaded', { name }))
    } catch (e: any) {
      setError(e?.message || t('support.downloadFailed'))
    }
  }, [supportBundle, t])

  const copyLogInstructions = useCallback(async () => {
    const text = [
      t('support.logs.written'),
      t('support.logs.summarize'),
      '  python server/logging_summary.py',
      '',
      t('support.logs.jq'),
      '  jq \'select(.level == "ERROR")\' logs/server.log',
    ].join('\n')
    try {
      await navigator.clipboard.writeText(text)
      setNotice(t('support.logs.copied'))
    } catch {
      setError(t('support.copyFailed'))
    }
  }, [t])

  const statusBadge = (s: DiagItem['status']) => {
    const map: Record<DiagItem['status'], string> = {
      idle: 'bg-[var(--bg)] text-[var(--text-dim)] border-[var(--border)]',
      running: 'bg-[color-mix(in_oklab,var(--accent)_14%,transparent)] text-[var(--accent)] border-[color-mix(in_oklab,var(--accent)_45%,var(--border))]',
      ok: 'bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)] border-[color-mix(in_oklab,var(--ok)_45%,var(--border))]',
      warn: 'bg-[color-mix(in_oklab,var(--warn)_14%,transparent)] text-[var(--warn)] border-[color-mix(in_oklab,var(--warn)_45%,var(--border))]',
      error: 'bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] text-[var(--danger)] border-[color-mix(in_oklab,var(--danger)_45%,var(--border))]', // i18n-ignore
    }
    const label: Record<DiagItem['status'], string> = {
      idle: t('support.status.idle'),
      running: t('support.status.running'),
      ok: t('support.status.ok'),
      warn: t('support.status.warn'),
      error: t('support.status.error'),
    }
    return <span className={`px-2 py-0.5  text-xs border ${map[s]}`}>{label[s]}</span>
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title={t('support.title')}
        description={t('support.description')}
        actions={<div className="text-xs text-[var(--text-dim)]">{health?.version ? <>{t('support.apiVersion', { version: health.version })}</> : '—'}</div>}
      />

      {!canAdmin && (
        <div className="p-2 bg-[color-mix(in_oklab,var(--warn)_14%,transparent)] border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] text-[var(--warn)] text-sm">
          {t('support.limited')}
        </div>
      )}

      {notice && (
        <div className="p-2 bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] border border-[color-mix(in_oklab,var(--ok)_45%,var(--border))] text-[var(--ok)] text-sm">{notice}</div>
      )}
      {error && (
        <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">{error}</div>
      )}

      {/* System info */}
  <div className="card">
        <h2 className="font-medium mb-2">{t('support.systemInfo')}</h2>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-sm">
          <div className="flex items-center justify-between gap-2 p-2 bg-[var(--bg)] border border-[var(--border)]">
            <span className="text-[var(--text-dim)]">{t('support.apiBase')}</span>
            <span className="min-w-0 break-all text-right font-mono text-xs">{envApiBase || appOrigin}</span>
          </div>
          <div className="flex items-center justify-between gap-2 p-2 bg-[var(--bg)] border border-[var(--border)]">
            <span className="text-[var(--text-dim)]">{t('support.service')}</span>
            <span className="font-mono text-xs">{health?.service || '-'}</span>
          </div>
          <div className="flex items-center justify-between gap-2 p-2 bg-[var(--bg)] border border-[var(--border)]">
            <span className="text-[var(--text-dim)]">{t('support.version')}</span>
            <span className="font-mono text-xs">{health?.version || '-'}</span>
          </div>
          <div className="flex items-center justify-between gap-2 p-2 bg-[var(--bg)] border border-[var(--border)]">
            <span className="text-[var(--text-dim)]">{t('support.user')}</span>
            <span className="font-mono text-xs">{user ? `${user.username} (${isAdmin ? t('support.roleAdmin') : t('support.roleUser')})` : '-'}</span>
          </div>
          <div className="flex items-center justify-between gap-2 p-2 bg-[var(--bg)] border border-[var(--border)]">
            <span className="text-[var(--text-dim)]">{t('support.browser')}</span>
            <span className="font-mono text-xs truncate max-w-[60%]" title={browserUa}>{browserUa}</span>
          </div>
          <div className="flex items-center justify-between gap-2 p-2 bg-[var(--bg)] border border-[var(--border)]">
            <span className="text-[var(--text-dim)]">{t('support.time')}</span>
            <span className="font-mono text-xs">{fmt.dateTime(new Date())}</span>
          </div>
        </div>
      </div>

      {/* Diagnostics */}
  <div className="card">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
          <h2 className="font-medium">{t('support.quickDiagnostics')}</h2>
          <div className="flex items-center gap-2">
            <button className="btn" onClick={() => { setHealth(null); resetDiag() }}>{t('common.reset')}</button>
            <button className="btn btn-primary" onClick={runDiagnostics}>{t('support.run')}</button>
          </div>
        </div>
        <div className="space-y-2 text-sm">
          {Object.values(diag).length === 0 && (
            <div className="text-[var(--text-dim)]">{t('support.noTests')}</div>
          )}
          {Object.values(diag).map((d) => (
            <div key={d.key} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 p-2 bg-[var(--bg)] border border-[var(--border)]">
              <div className="flex items-center gap-2">
                {statusBadge(d.status)}
                <span>{d.label}</span>
              </div>
              <div className="text-xs text-[var(--text-dim)]">{d.message || ''}</div>
            </div>
          ))}
        </div>
      </div>

      {/* Media Server snapshot (admin) */}
      {canAdmin && (
        <div className="card">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
            <h2 className="font-medium">{t('support.snapshot')}</h2>
            <button className="btn" onClick={refreshMediaSnapshot} disabled={snapshotRefreshing}>{t('support.refresh')}</button>
          </div>
          <div className="text-xs grid grid-cols-1 md:grid-cols-3 gap-2">
            <div className="p-2 bg-[var(--bg)] border border-[var(--border)]">
              <div className="font-medium mb-1">{t('support.snapshotGlobal')}</div>
              <pre className="overflow-auto max-h-48 whitespace-pre-wrap break-words">{mtx?.global ? JSON.stringify(mtx.global, null, 2) : '—'}</pre>
            </div>
            <div className="p-2 bg-[var(--bg)] border border-[var(--border)]">
              <div className="font-medium mb-1">{t('support.snapshotPathDefaults')}</div>
              <pre className="overflow-auto max-h-48 whitespace-pre-wrap break-words">{mtx?.pathdefaults ? JSON.stringify(mtx.pathdefaults, null, 2) : '—'}</pre>
            </div>
            <div className="p-2 bg-[var(--bg)] border border-[var(--border)]">
              <div className="font-medium mb-1">{t('support.snapshotActivePaths')}</div>
              <pre className="overflow-auto max-h-48 whitespace-pre-wrap break-words">{mtx?.paths ? JSON.stringify(mtx.paths, null, 2) : '—'}</pre>
            </div>
          </div>
        </div>
      )}

      {/* Tools */}
  <div className="card">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
          <h2 className="font-medium">{t('support.tools')}</h2>
          <button className="btn btn-primary" onClick={downloadBundle}>{t('support.exportBundle')}</button>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-sm">
          <div className="p-2 bg-[var(--bg)] border border-[var(--border)]">
            <div className="font-medium mb-1">{t('support.logCollection')}</div>
            <p className="text-[var(--text-dim)]">{t('support.logCollectionHelp')}</p>
            <div className="mt-2 flex gap-2">
              <button className="btn" onClick={copyLogInstructions}>{t('support.copyInstructions')}</button>
            </div>
          </div>
          <div className="p-2 bg-[var(--bg)] border border-[var(--border)]">
            <div className="font-medium mb-1">{t('support.documentation')}</div>
            <ul className="list-disc list-inside text-[var(--text-dim)]">
              <li>{t('support.docUpdates')}</li>
              <li>{t('support.docHealth')}</li>
            </ul>
          </div>
        </div>
      </div>

      {/* Release notices and a pilot are for whoever runs the site, like the
          dashboard's notices line: an operator or a guard doesn't see them. */}
      {isAdmin && <TeamCard />}
      <CommunityCard />
    </div>
  )
}
