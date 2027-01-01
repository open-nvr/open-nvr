/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Installing a plugin from the feature's own page (and Settings → Plugins).
 * A plugin is part of OpenNVR, not an app, so it is not in the App Catalog;
 * it still installs through the same signed installer: one click when this
 * server runs it, otherwise the command to run on the host.
 */

import { useEffect, useRef, useState } from 'react'
import { Copy, Download } from 'lucide-react'
import { Button } from './ui'
import { useSnackbar } from './Snackbar'
import { extractApiError } from '../lib/apiError'
import { copyText } from '../lib/copyText'
import { featureService, type FeatureView, type InstallStatus } from '../services/featureService'
import { INSTALL_RETRY_NOTE, RETRY_WATCH_ENDED_NOTE, lastAttemptText, nextInstallPoll } from '../lib/installRetry'
import { useDateFormat, useTranslation } from '../i18n'

/** How long to wait for the plugin to register once its container runs.
 *  The installer's own budgets (pending, failed and retrying) are
 *  lib/installRetry's, shared with the App Catalog. */
const REGISTER_MAX_MS = 90_000

function forbidden(e: unknown): boolean {
  return (e as { response?: { status?: number } })?.response?.status === 403
}

export function HostCommand({ command, note }: { command: string; note: string }) {
  const { showSuccess } = useSnackbar()
  const { t } = useTranslation()
  return (
    <div className="space-y-1">
      <p className="text-sm text-[var(--text-dim)]">{note}</p>
      <div className="flex items-center gap-2">
        <code className="flex-1 bg-[var(--bg-2)] border border-[var(--border)] px-2 py-1 text-xs font-mono break-all">
          {command}
        </code>
        <Button size="sm" variant="ghost" title={t('common.copy')}
          onClick={async () => { await copyText(command); showSuccess(t('common.copied')) }}>
          <Copy size={14} />
        </Button>
      </div>
    </div>
  )
}

/** The Install button (or the host command), and the install's progress.
 *  ``onChanged`` refreshes the feature view; it is called until the plugin
 *  has registered, which follows the container start by a few seconds. */
export function PluginInstall({ view, onChanged, again = false }: {
  view: FeatureView
  onChanged?: () => void
  /** It is installed but not running: installing starts it again. */
  again?: boolean
}) {
  const { showError } = useSnackbar()
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const info = view.install
  // installing: waiting for the installer. retrying: its last attempt
  // failed and it tries again by itself (#1102), so keep following it.
  // retry_ended: stopped following a request that is still failing.
  const [phase, setPhase] = useState<'idle' | 'installing' | 'retrying' | 'starting' | 'retry_ended' | 'timeout'>('idle')
  const [status, setStatus] = useState<InstallStatus | null>(null)
  const [refused, setRefused] = useState<string | null>(null)
  const started = useRef(0)
  const onChangedRef = useRef(onChanged)
  onChangedRef.current = onChanged

  // Follow the installer (through its retries), then the plugin's own
  // registration.
  useEffect(() => {
    if (phase !== 'installing' && phase !== 'retrying' && phase !== 'starting') return
    let stop = false
    const tick = async () => {
      if (stop) return
      const age = Date.now() - started.current
      let delay: number | null = 3000
      if (phase === 'starting') {
        onChangedRef.current?.()
        if (age > REGISTER_MAX_MS) { setPhase('timeout'); return }
      } else {
        let s: InstallStatus | null = null
        try {
          s = await featureService.installStatus(view.app_id)
        } catch { /* a missed poll: try again on the same schedule */ }
        if (stop) return
        if (s) {
          setStatus(s)
          if (s.status === 'applied') { started.current = Date.now(); setPhase('starting'); return }
          if (s.status === 'failed' && phase !== 'retrying') { setPhase('retrying'); return }
        }
        delay = nextInstallPoll(s?.status ?? (phase === 'retrying' ? 'failed' : 'pending'), age)
        if (delay === null) { setPhase(phase === 'retrying' ? 'retry_ended' : 'timeout'); return }
      }
      timer = window.setTimeout(tick, delay)
    }
    let timer = window.setTimeout(tick, 1000)
    return () => { stop = true; window.clearTimeout(timer) }
  }, [phase, view.app_id])

  if (!info) {
    return <p className="text-sm text-[var(--danger)]">{t('pluginInstall.noCatalogEntry')}</p>
  }

  const install = async () => {
    setRefused(null)
    setStatus(null)
    try {
      await featureService.install(view.app_id)
      started.current = Date.now()
      setPhase('installing')
    } catch (e) {
      if (forbidden(e)) setRefused(extractApiError(e, t('pluginInstall.oneClickOff')))
      else showError(extractApiError(e, t('pluginInstall.requestFailed')))
    }
  }

  const busy = phase === 'installing' || phase === 'retrying' || phase === 'starting'
  const failing = phase === 'retrying' || phase === 'retry_ended'
  const name = view.title || view.feature
  return (
    <div className="space-y-3">
      {info.one_click && !refused && (
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="primary" disabled={busy} onClick={install}>
            <Download size={14} /> {busy ? t('pluginInstall.installing') : again ? t('pluginInstall.installAgain', { name }) : t('pluginInstall.install', { name })}
          </Button>
          <span className="text-xs text-[var(--text-dim)]">
            {info.signed_by && info.pinned
              ? t('pluginInstall.versionSigned', { version: info.version })
              : t('pluginInstall.version', { version: info.version })}
          </span>
        </div>
      )}
      {phase === 'installing' && <p className="text-sm text-[var(--text-dim)]">{t('pluginInstall.downloading')}</p>}
      {phase === 'starting' && <p className="text-sm text-[var(--text-dim)]">{t('pluginInstall.starting')}</p>}
      {failing && (
        <div className="space-y-1 text-sm" data-testid="plugin-install-retrying">
          <p className="text-[var(--danger)]">
            {status?.message ? t('pluginInstall.lastFailedWith', { message: status.message }) : t('pluginInstall.lastFailed')}
          </p>
          <p className="text-[var(--text-dim)]">
            {t(phase === 'retrying' ? INSTALL_RETRY_NOTE : RETRY_WATCH_ENDED_NOTE)}
            {lastAttemptText(status?.updated_at, fmt, t) && ` ${lastAttemptText(status?.updated_at, fmt, t)}.`}
          </p>
        </div>
      )}
      {phase === 'timeout' && (
        <p className="text-sm text-[var(--warn)]">
          {t('pluginInstall.timeout')}
        </p>
      )}
      {(!info.one_click || refused || failing || phase === 'timeout') && (
        <HostCommand command={info.command}
          note={refused ?? (info.one_click
            ? t('pluginInstall.orRun')
            : t('pluginInstall.oneClickOffRun'))} />
      )}
    </div>
  )
}
