// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/**
 * Settings › OpenNVR Updates: updates to OpenNVR itself (the host's
 * operating system is the Firmware page).
 *
 * The host does the work (scripts/update-host.*, run by a timer each
 * minute); this page shows what the host found and what it is doing, sets
 * the policy, and asks for an update. While one runs, core itself is
 * replaced, so the page keeps polling through the restart, says it is
 * reconnecting, and offers a reload once the new version answers.
 */

import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, Download, ExternalLink, RefreshCw, RotateCcw } from 'lucide-react'
import { useTranslation, useDateFormat } from '../../i18n'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { usePermissions } from '../../hooks/usePermissions'
import { useSnackbar } from '../../components/Snackbar'
import { useConfirm } from '../../components/ui/ConfirmDialog'
import { Badge, Button, ErrorCard, Skeleton } from '../../components/ui'
import { Field, Input, Select } from '../../components/ui/form'
import { NoticesButton } from '../../components/Community'
import type { UpdatePolicy, UpdateStatus } from '../../services/updateService'

const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] as const
const RESULT_BADGE: Record<string, 'success' | 'warning' | 'destructive' | 'neutral'> = {
  succeeded: 'success', rolled_back: 'warning', failed: 'destructive',
}

export function OpenNvrUpdates() {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const { showSuccess, showError } = useSnackbar()
  const { hasPermission } = usePermissions()
  const canUpdate = hasPermission('system.update')

  // Failed polls in a row: while core is being replaced, the API is away.
  const [misses, setMisses] = useState(0)
  // When this browser last asked for a Check now: the page polls quickly
  // for a while after, so what the host finds shows up without a reload.
  const [checkAskedAt, setCheckAskedAt] = useState(0)
  const status = useQuery({
    queryKey: ['opennvr-update'],
    queryFn: async () => {
      try {
        const data = (await apiService.getUpdateStatus()).data as UpdateStatus
        setMisses(0)
        return data
      } catch (e) {
        setMisses((m) => m + 1)
        throw e
      }
    },
    // Busy: every 3 s, through the restart. Idle: once a minute.
    refetchInterval: (q) => {
      const s = q.state.data
      const appBusy = s?.apps?.run?.in_progress || s?.apps?.pending_request
      const checking = !!s?.pending_check || Date.now() - checkAskedAt < 3 * 60_000
      return misses > 0 || s?.run?.in_progress || s?.pending_request || appBusy || checking ? 3_000 : 60_000
    },
    retry: false,
  })
  const s = status.data

  // The version this page was loaded with: a new one answering means the
  // browser is running the old app and should reload.
  const loadedWith = useRef<string | null>(null)
  if (s && loadedWith.current == null) loadedWith.current = s.installed.version
  const newerRunning = !!s && !!loadedWith.current && s.installed.version !== loadedWith.current

  const [policy, setPolicy] = useState<UpdatePolicy | null>(null)
  useEffect(() => { if (s && !policy) setPolicy(s.policy) }, [s, policy])
  const [busy, setBusy] = useState(false)

  if (status.isPending) return <Skeleton className="h-64 w-full" />
  if (!s) {
    return misses > 0 && loadedWith.current
      ? <Reconnecting />
      : <ErrorCard message={extractApiError(status.error, t('upd.loadFailed'))} onRetry={() => status.refetch()} />
  }

  const inProgress = !!s.run?.in_progress
  const offer = s.available
  const mayRequest = canUpdate && s.policy.mode !== 'off' && !!offer && !offer.manual_steps.length
    && !inProgress && !s.pending_request && s.connected

  const requestUpdate = async () => {
    if (!offer) return
    // Update anyway: the site is not on a release, so the release replaces
    // what was set up by hand. Said in full before anything is asked for.
    const adopt = offer.adopt ?? null
    const ok = await confirm(adopt ? {
      title: t('upd.anywayConfirmTitle', { version: offer.version }),
      message: (
        <div className="space-y-2">
          <p>{t('upd.anywayConfirmMessage', { version: offer.version })}</p>
          {adopt.replaces.length > 0 && (
            <ul className="list-disc pl-5 space-y-0.5 text-xs font-mono">{adopt.replaces.map((r) => <li key={r}>{r}</li>)}</ul>
          )}
          <p>{t('upd.anywayConfirmRollback', { version: offer.version })}</p>
        </div>
      ),
      confirmLabel: t('upd.updateAnyway'),
      danger: true,
    } : {
      title: t('upd.confirmTitle', { version: offer.version }),
      message: t('upd.confirmMessage', { from: s.installed.version, to: offer.version }),
      confirmLabel: t('upd.updateNow'),
    })
    if (!ok) return
    setBusy(true)
    try {
      await apiService.requestUpdate(offer.version, !!adopt)
      showSuccess(t('upd.requested', { version: offer.version }))
      qc.invalidateQueries({ queryKey: ['opennvr-update'] })
    } catch (e) {
      showError(extractApiError(e, t('upd.requestFailed')))
    } finally {
      setBusy(false)
    }
  }
  const cancel = async () => {
    setBusy(true)
    try {
      await apiService.cancelUpdateRequest()
      qc.invalidateQueries({ queryKey: ['opennvr-update'] })
    } catch (e) {
      showError(extractApiError(e, t('upd.requestFailed')))
    } finally {
      setBusy(false)
    }
  }
  // Check now: the host looks for new releases on its next tick (within a
  // minute) instead of at the next six-hourly check. Installs nothing.
  const checkPending = !!s.pending_check
  const mayCheck = canUpdate && s.connected && s.runner.running && !checkPending && !inProgress
  const checkNow = async () => {
    setBusy(true)
    try {
      await apiService.requestUpdateCheck()
      setCheckAskedAt(Date.now())
      showSuccess(t('upd.checkRequested'))
      qc.invalidateQueries({ queryKey: ['opennvr-update'] })
    } catch (e) {
      showError(extractApiError(e, t('upd.checkFailed')))
    } finally {
      setBusy(false)
    }
  }
  const checkButton = canUpdate && (
    <Button size="sm" variant="ghost" onClick={checkNow} disabled={busy || !mayCheck}
      title={!s.runner.running ? t('upd.noRunner') : t('upd.checkHint')} data-testid="upd-check-now">
      <RefreshCw size={13} className={checkPending ? 'animate-spin' : undefined} /> {t('upd.checkNow')}
    </Button>
  )

  // Apps released from the registry (docs/design/app-updates-from-registry.md).
  const apps = s.apps ??{ apps: [], problems: [], last_check: null, run: null, history: [], pending_request: null }
  const appMode = (id: string) => s.policy.app_modes?.[id] || s.policy.apps_mode || s.policy.mode
  const appBusy = inProgress || !!s.pending_request || !!apps.run?.in_progress || !!apps.pending_request
  const requestAppUpdate = async (id: string, version: string) => {
    const ok = await confirm({
      title: t('upd.apps.confirmTitle', { app: id, version }),
      message: t('upd.apps.confirmMessage', { app: id, version }),
      confirmLabel: t('upd.updateNow'),
    })
    if (!ok) return
    setBusy(true)
    try {
      await apiService.requestAppUpdate(id)
      showSuccess(t('upd.apps.requested', { app: id, version }))
      qc.invalidateQueries({ queryKey: ['opennvr-update'] })
    } catch (e) {
      showError(extractApiError(e, t('upd.requestFailed')))
    } finally {
      setBusy(false)
    }
  }
  const cancelApp = async () => {
    setBusy(true)
    try {
      await apiService.cancelAppUpdateRequest()
      qc.invalidateQueries({ queryKey: ['opennvr-update'] })
    } catch (e) {
      showError(extractApiError(e, t('upd.requestFailed')))
    } finally {
      setBusy(false)
    }
  }
  const setAppMode = (id: string, mode: string) => {
    if (!policy) return
    const modes = { ...(policy.app_modes ?? {}) }
    if (mode) modes[id] = mode as UpdatePolicy['mode']
    else delete modes[id]
    setPolicy({ ...policy, app_modes: modes })
  }

  // The warning on a site that is not on a release carries its own switch:
  // saved at once, over the saved policy, not with the unsaved form below.
  const setOffRelease = async (value: UpdatePolicy['off_release']) => {
    setBusy(true)
    try {
      await apiService.setUpdatePolicy({ ...s.policy, off_release: value })
      if (policy) setPolicy({ ...policy, off_release: value })
      showSuccess(t(value === 'ask' ? 'upd.offReleaseKept' : 'upd.offReleaseAutoOn'))
      qc.invalidateQueries({ queryKey: ['opennvr-update'] })
    } catch (e) {
      showError(extractApiError(e, t('upd.policyFailed')))
    } finally {
      setBusy(false)
    }
  }

  const savePolicy = async () => {
    if (!policy) return
    setBusy(true)
    try {
      await apiService.setUpdatePolicy(policy)
      showSuccess(t('upd.policySaved'))
      qc.invalidateQueries({ queryKey: ['opennvr-update'] })
    } catch (e) {
      showError(extractApiError(e, t('upd.policyFailed')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-4 max-w-4xl" data-testid="opennvr-updates">
      <div>
        <h2 className="text-base font-semibold flex items-center gap-2"><Download size={18} /> {t('upd.title')}</h2>
        <p className="mt-1 text-xs text-[var(--text-dim)]">{t('upd.description')}</p>
      </div>

      {misses > 0 && <Reconnecting inline />}
      {newerRunning && (
        <Notice tone="success" icon={<CheckCircle2 size={15} />}>
          <span className="flex-1">{t('upd.newerRunning', { version: s.installed.version })}</span>
          <Button size="sm" variant="primary" onClick={() => window.location.reload()}><RefreshCw size={13} /> {t('upd.reload')}</Button>
        </Notice>
      )}
      {!s.connected && <Notice tone="warning" icon={<AlertTriangle size={15} />}>{t('upd.notConnected')}</Notice>}
      {s.connected && s.policy.mode !== 'off' && !s.runner.running && (
        <Notice tone="warning" icon={<AlertTriangle size={15} />}>
          <span>
            {t('upd.noRunner')}{' '}
            {/* not sudo: start.sh refuses it, and asks for sudo itself for the timer */}
            <code className="font-mono text-[11px]">./start.sh auto-update enable</code>{' · '}
            {/* i18n-ignore */}
            <code className="font-mono text-[11px]">.\start.ps1 auto-update enable</code>
            {s.runner.last_seen && <> {t('upd.runnerLastSeen', { at: fmt.dateTime(s.runner.last_seen) })}</>}
          </span>
        </Notice>
      )}

      {/* Installed, and what the host found */}
      <section className="border border-[var(--border)] bg-[var(--panel-2)] p-3 space-y-3">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-[var(--text-dim)]">{t('upd.installed')}</span>
          <span className="font-semibold font-mono" data-testid="upd-installed">{s.installed.version}</span>
          {s.installed.commit && <span className="text-[11px] font-mono text-[var(--text-dim)]">{s.installed.commit.slice(0, 12)}</span>}
          <span className="ml-auto flex items-center gap-2">
            {s.last_check?.at && (
              <span className="text-[11px] text-[var(--text-dim)]">{t('upd.lastChecked', { at: fmt.dateTime(s.last_check.at) })}</span>
            )}
            {checkButton}
          </span>
        </div>
        {checkPending && (
          <Notice tone="info" icon={<RefreshCw size={15} className="animate-spin" />}>
            <span data-testid="upd-checking">{t('upd.checking')}</span>
          </Notice>
        )}

        {inProgress && s.run ? (
          <Notice tone="info" icon={<RefreshCw size={15} className="animate-spin" />}>
            <span data-testid="upd-progress">{t(`upd.step.${s.run.step}`, { from: s.run.from ?? '', to: s.run.to ?? '' })}</span>
          </Notice>
        ) : s.pending_request ? (
          <Notice tone="info" icon={<RefreshCw size={15} />}>
            <span className="flex-1">{t('upd.pending', { version: s.pending_request.to, who: s.pending_request.requested_by })}</span>
            {canUpdate && <Button size="sm" variant="ghost" onClick={cancel} disabled={busy}>{t('upd.cancel')}</Button>}
          </Notice>
        ) : offer ? (
          <div className="space-y-2" data-testid="upd-available">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-semibold">{t('upd.available', { version: offer.version })}</span>
              {offer.urgent && <Badge variant="destructive">{t('upd.urgent')}</Badge>}
              {offer.notes_url && (
                <a href={offer.notes_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-xs text-[var(--accent)] hover:underline">
                  {t('upd.notes')} <ExternalLink size={11} />
                </a>
              )}
              <span className="ml-auto">
                <Button variant={offer.adopt ? 'outline' : 'primary'} size="sm" onClick={requestUpdate} disabled={!mayRequest || busy}
                  data-testid={offer.adopt ? 'upd-update-anyway' : 'upd-update-now'}
                  title={!canUpdate ? t('upd.noPermission') : s.policy.mode === 'off' ? t('upd.turnedOff') : undefined}>
                  <Download size={13} /> {t(offer.adopt ? 'upd.updateAnyway' : 'upd.updateNow')}
                </Button>
              </span>
            </div>
            {offer.manual_steps.length > 0 && (
              <div className="text-xs space-y-1">
                <p className="font-medium text-[var(--warn)]">{t('upd.manualSteps')}</p>
                <ul className="list-disc pl-5 space-y-0.5">{offer.manual_steps.map((m) => <li key={m}>{m}</li>)}</ul>
              </div>
            )}
            {offer.adopt && offer.adopt.auto && offer.adopt.auto_after ? (
              <Notice tone="warning" icon={<AlertTriangle size={15} />}>
                <div className="text-xs space-y-1 flex-1" data-testid="upd-off-release-auto">
                  <p className="font-medium">{t('upd.offReleaseAuto', { version: offer.version, at: fmt.dateTime(offer.adopt.auto_after) })}</p>
                  <p>{offer.adopt.reason}</p>
                  {offer.adopt.replaces.length > 0 && (
                    <ul className="list-disc pl-5 space-y-0.5 font-mono text-[11px]">{offer.adopt.replaces.map((r) => <li key={r}>{r}</li>)}</ul>
                  )}
                  <p>{t('upd.offReleaseAutoHint')}</p>
                </div>
                {canUpdate && (
                  <Button size="sm" variant="outline" onClick={() => setOffRelease('ask')} disabled={busy} data-testid="upd-off-release-keep">
                    {t('upd.offReleaseKeep')}
                  </Button>
                )}
              </Notice>
            ) : offer.adopt && (
              <div className="text-xs space-y-1" data-testid="upd-off-release">
                <p className="font-medium text-[var(--warn)]">{t('upd.offRelease')}</p>
                <p>{offer.adopt.reason}</p>
                <p className="text-[var(--text-dim)]">{t('upd.offReleaseHint')}</p>
                {s.policy.mode === 'auto' && s.policy.off_release === 'ask' && (
                  <p className="flex flex-wrap items-center gap-2">
                    <span>{t('upd.offReleaseAsk')}</span>
                    {canUpdate && (
                      <Button size="sm" variant="ghost" onClick={() => setOffRelease('auto')} disabled={busy} data-testid="upd-off-release-auto-on">
                        {t('upd.offReleaseLetItUpdate')}
                      </Button>
                    )}
                  </p>
                )}
              </div>
            )}
            {offer.state_migrations && <p className="text-xs text-[var(--warn)]">{t('upd.noAutoRollback')}</p>}
            <p className="text-[11px] text-[var(--text-dim)]">{t('upd.whatHappens')}</p>
          </div>
        ) : (
          <p className="text-sm text-[var(--text-dim)]">
            {s.policy.mode === 'off' ? t('upd.offNothingChecked') : !s.last_check ? t('upd.notCheckedYet') : s.last_check.result === 'error' ? t('upd.couldNotCheck') : t('upd.upToDate')}
          </p>
        )}

        {s.last_check?.message && s.last_check.result !== 'available' && s.last_check.result !== 'up_to_date' && (
          <details className="text-xs">
            <summary className="cursor-pointer text-[var(--text-dim)]">{t(`upd.result.${s.last_check.result}`)}</summary>
            <pre className="mt-1 whitespace-pre-wrap font-mono text-[11px] bg-[var(--panel)] p-2 border border-[var(--border)]">{s.last_check.message}</pre>
          </details>
        )}
        {s.run && !s.run.in_progress && s.run.step !== 'succeeded' && (
          <Notice tone="warning" icon={<RotateCcw size={15} />}>
            {t(`upd.lastRun.${s.run.step}`, { from: s.run.from ?? '', to: s.run.to ?? '' })}
            {s.run.message && (
              <pre className="mt-1 whitespace-pre-wrap font-mono text-[11px] bg-[var(--panel)] p-2 border border-[var(--border)]" data-testid="upd-last-run-verdict">{s.run.message}</pre>
            )}
          </Notice>
        )}
      </section>

      {/* Apps released from the registry */}
      {apps.apps.length > 0 && (
        <section className="border border-[var(--border)] bg-[var(--panel-2)] p-3 space-y-3" data-testid="upd-apps">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold">{t('upd.apps.title')}</h3>
            <span className="ml-auto flex items-center gap-2">
              {apps.last_check?.at && (
                <span className="text-[11px] text-[var(--text-dim)]">{t('upd.lastChecked', { at: fmt.dateTime(apps.last_check.at) })}</span>
              )}
              {checkButton}
            </span>
          </div>
          <p className="text-xs text-[var(--text-dim)]">{t('upd.apps.description')}</p>

          {apps.run?.in_progress ? (
            <Notice tone="info" icon={<RefreshCw size={15} className="animate-spin" />}>
              <span data-testid="upd-app-progress">{t(`upd.apps.step.${apps.run.step}`, { app: apps.run.app ?? '', from: apps.run.from ?? '', to: apps.run.to ?? '' })}</span>
            </Notice>
          ) : apps.pending_request ? (
            <Notice tone="info" icon={<RefreshCw size={15} />}>
              <span className="flex-1">{t('upd.apps.pending', { app: apps.pending_request.app, who: apps.pending_request.requested_by })}</span>
              {canUpdate && <Button size="sm" variant="ghost" onClick={cancelApp} disabled={busy}>{t('upd.cancel')}</Button>}
            </Notice>
          ) : null}

          <ul className="divide-y divide-[var(--border)]">
            {apps.apps.map((a) => {
              const offer = a.available
              const mode = appMode(a.id)
              const mayUpdate = canUpdate && s.connected && !!offer && offer.signature !== 'failed'
                && (mode === 'manual' || mode === 'auto') && !appBusy
              return (
                <li key={a.id} className="py-2 space-y-1" data-testid={`upd-app-${a.id}`}>
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <span className="font-semibold">{a.id}</span>
                    {a.plugin && <Badge variant="neutral" data-testid={`upd-app-plugin-${a.id}`}>{t('upd.apps.plugin')}</Badge>}
                    {a.installed_version && <span className="font-mono text-xs">{a.installed_version}</span>}
                    {offer ? (
                      <>
                        <span className="text-xs">→ <span className="font-mono font-semibold">{offer.version}</span></span>
                        <Badge variant={offer.kind === 'major' ? 'warning' : 'neutral'}>{t(`upd.apps.kind.${offer.kind}`)}</Badge>
                        {offer.signature === 'ok' && <Badge variant="success">{t('upd.apps.signed')}</Badge>}
                        {offer.signature === 'failed' && <Badge variant="destructive" title={offer.signature_message}>{t('upd.apps.signatureFailed')}</Badge>}
                        {offer.signature === 'unchecked' && <Badge variant="neutral">{t('upd.apps.signatureUnchecked')}</Badge>}
                        <span className="ml-auto">
                          <Button variant="primary" size="sm" disabled={!mayUpdate || busy} data-testid={`upd-app-update-${a.id}`}
                            onClick={() => requestAppUpdate(a.id, offer.version)}
                            title={!canUpdate ? t('upd.noPermission') : mode === 'off' || mode === 'notify' ? t('upd.apps.modeBlocks', { mode: t(`upd.modeName.${mode}`) }) : undefined}>
                            <Download size={13} /> {t('upd.updateNow')}
                          </Button>
                        </span>
                      </>
                    ) : (
                      <span className="text-xs text-[var(--text-dim)]">{t(`upd.apps.state.${a.state}`, { reason: a.reason })}</span>
                    )}
                  </div>
                  {offer?.signature === 'failed' && (
                    <p className="text-xs text-[var(--danger)]">{t('upd.apps.signatureFailedLong', { message: offer.signature_message })}</p>
                  )}
                  {offer?.failed_before && <p className="text-xs text-[var(--warn)]">{t('upd.apps.failedBefore', { version: offer.version })}</p>}
                  {offer?.rollback === 'manual' && <p className="text-xs text-[var(--warn)]">{t('upd.apps.noAutoRollback')}</p>}
                  {offer?.kind === 'major' && <p className="text-[11px] text-[var(--text-dim)]">{t('upd.apps.majorByHand')}</p>}
                  {a.installed_revoked && <p className="text-xs text-[var(--danger)]">{t('upd.apps.revoked', { reason: a.installed_revoked })}</p>}
                  {a.skipped.length > 0 && (
                    <details className="text-[11px] text-[var(--text-dim)]">
                      <summary className="cursor-pointer">{t('upd.apps.skipped', { count: String(a.skipped.length) })}</summary>
                      <ul className="list-disc pl-5">{a.skipped.map((x) => <li key={x}>{x}</li>)}</ul>
                    </details>
                  )}
                </li>
              )
            })}
          </ul>

          {apps.run && !apps.run.in_progress && apps.run.step !== 'succeeded' && (
            <Notice tone="warning" icon={<RotateCcw size={15} />}>
              <span className="flex-1">
                {t(`upd.apps.lastRun.${apps.run.step}`, { app: apps.run.app ?? '', from: apps.run.from ?? '', to: apps.run.to ?? '' })}
                {apps.run.message && (
                  <pre className="mt-1 whitespace-pre-wrap font-mono text-[11px] bg-[var(--panel)] p-2 border border-[var(--border)]">{apps.run.message}</pre>
                )}
              </span>
            </Notice>
          )}
          {apps.last_check && !apps.last_check.ok && (
            <details className="text-xs">
              <summary className="cursor-pointer text-[var(--text-dim)]">{t('upd.apps.checkFailed')}</summary>
              <pre className="mt-1 whitespace-pre-wrap font-mono text-[11px] bg-[var(--panel)] p-2 border border-[var(--border)]">{apps.last_check.message}</pre>
            </details>
          )}
          {apps.problems.length > 0 && (
            <ul className="text-xs text-[var(--warn)] list-disc pl-5">{apps.problems.map((p) => <li key={p}>{p}</li>)}</ul>
          )}
          {apps.history.length > 0 && (
            <ul className="divide-y divide-[var(--border)] text-xs" data-testid="upd-apps-history">
              {apps.history.slice(0, 5).map((h) => (
                <li key={`${h.finished}-${h.app}-${h.to}`} className="flex items-center gap-2 py-1.5">
                  <span className="w-40 text-[var(--text-dim)] tabular-nums">{fmt.dateTime(h.finished)}</span>
                  <span className="font-mono">{h.app} {h.from} → {h.to}</span>
                  <Badge variant={RESULT_BADGE[h.result] ?? 'neutral'} className="ml-auto">{t(`upd.outcome.${h.result}`)}</Badge>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {/* Policy */}
      {policy && (
        <section className="border border-[var(--border)] bg-[var(--panel-2)] p-3 space-y-3" data-testid="upd-policy">
          <h3 className="text-sm font-semibold">{t('upd.policy')}</h3>
          <Field label={t('upd.mode')} hint={t(`upd.modeHint.${policy.mode}`)}>
            <Select value={policy.mode} disabled={!canUpdate} onChange={(e) => setPolicy({ ...policy, mode: e.target.value as UpdatePolicy['mode'] })}>
              {(['off', 'notify', 'manual', 'auto'] as const).map((m) => <option key={m} value={m}>{t(`upd.modeName.${m}`)}</option>)}
            </Select>
          </Field>
          {policy.mode === 'auto' && (
            <>
              <Field label={t('upd.scope')}>
                <Select value={policy.auto_scope} disabled={!canUpdate} onChange={(e) => setPolicy({ ...policy, auto_scope: e.target.value as UpdatePolicy['auto_scope'] })}>
                  <option value="patch">{t('upd.scopePatch')}</option>
                  <option value="minor">{t('upd.scopeMinor')}</option>
                </Select>
              </Field>
              <Field label={t('upd.offReleasePolicy')}
                hint={t(`upd.offReleasePolicyHint.${policy.off_release ?? 'auto'}`, { days: policy.off_release_days ?? 7 })}>
                <Select value={policy.off_release ?? 'auto'} disabled={!canUpdate} data-testid="upd-off-release-policy"
                  onChange={(e) => setPolicy({ ...policy, off_release: e.target.value as UpdatePolicy['off_release'] })}>
                  <option value="auto">{t('upd.offReleasePolicyAuto')}</option>
                  <option value="ask">{t('upd.offReleasePolicyAsk')}</option>
                </Select>
              </Field>
              {(policy.off_release ?? 'auto') === 'auto' && (
                <Field label={t('upd.offReleaseDays')} hint={t('upd.offReleaseDaysHint')}>
                  <div className="w-24">
                    <Input type="number" min={0} max={90} step={1} value={policy.off_release_days ?? 7} disabled={!canUpdate}
                      data-testid="upd-off-release-days"
                      onChange={(e) => {
                        const n = Math.round(Number(e.target.value))
                        if (Number.isFinite(n)) setPolicy({ ...policy, off_release_days: Math.min(90, Math.max(0, n)) })
                      }} />
                  </div>
                </Field>
              )}
              <fieldset className="space-y-1">
                <legend className="text-xs font-medium mb-1">{t('upd.window')}</legend>
                <div className="flex flex-wrap gap-2">
                  {DAYS.map((d) => {
                    const on = policy.window_days.split(',').includes(d)
                    return (
                      <label key={d} className="flex items-center gap-1 text-xs">
                        <input type="checkbox" checked={on} disabled={!canUpdate}
                          onChange={() => {
                            const days = DAYS.filter((x) => (x === d ? !on : policy.window_days.split(',').includes(x)))
                            if (days.length) setPolicy({ ...policy, window_days: days.join(',') })
                          }} />
                        {t(`upd.day.${d}`)}
                      </label>
                    )
                  })}
                </div>
                <div className="flex items-center gap-2 text-xs">
                  <div className="w-24"><Input type="time" value={policy.window_start} disabled={!canUpdate} aria-label={t('upd.windowStart')}
                    onChange={(e) => setPolicy({ ...policy, window_start: e.target.value })} /></div>
                  <span>–</span>
                  <div className="w-24"><Input type="time" value={policy.window_end} disabled={!canUpdate} aria-label={t('upd.windowEnd')}
                    onChange={(e) => setPolicy({ ...policy, window_end: e.target.value })} /></div>
                  <span className="text-[var(--text-dim)]">{t('upd.windowHint')}</span>
                </div>
              </fieldset>
            </>
          )}
          {apps.apps.length > 0 && (
            <fieldset className="space-y-2 pt-3 border-t border-[var(--border)]" data-testid="upd-apps-policy">
              <legend className="text-xs font-medium pt-3">{t('upd.apps.policy')}</legend>
              <Field label={t('upd.apps.mode')} hint={t('upd.apps.modeHint')}>
                <Select value={policy.apps_mode ?? ''} disabled={!canUpdate}
                  onChange={(e) => setPolicy({ ...policy, apps_mode: e.target.value as UpdatePolicy['apps_mode'] })}>
                  <option value="">{t('upd.apps.same', { mode: t(`upd.modeName.${policy.mode}`) })}</option>
                  {(['off', 'notify', 'manual', 'auto'] as const).map((m) => <option key={m} value={m}>{t(`upd.modeName.${m}`)}</option>)}
                </Select>
              </Field>
              {(policy.apps_mode || policy.mode) === 'auto' && (
                <Field label={t('upd.scope')}>
                  <Select value={policy.apps_auto_scope ?? ''} disabled={!canUpdate}
                    onChange={(e) => setPolicy({ ...policy, apps_auto_scope: e.target.value as UpdatePolicy['apps_auto_scope'] })}>
                    <option value="">{t('upd.apps.same', { mode: policy.auto_scope === 'patch' ? t('upd.scopePatch') : t('upd.scopeMinor') })}</option>
                    <option value="patch">{t('upd.scopePatch')}</option>
                    <option value="minor">{t('upd.scopeMinor')}</option>
                  </Select>
                </Field>
              )}
              {apps.apps.map((a) => (
                <div key={a.id} className="flex items-center gap-2 text-xs">
                  <span className="w-32 font-medium">{a.id}</span>
                  <div className="flex-1">
                    <Select value={policy.app_modes?.[a.id] ?? ''} disabled={!canUpdate} aria-label={t('upd.apps.oneApp', { app: a.id })}
                      onChange={(e) => setAppMode(a.id, e.target.value)}>
                      <option value="">{t('upd.apps.sameAsApps')}</option>
                      {(['off', 'notify', 'manual', 'auto'] as const).map((m) => <option key={m} value={m}>{t(`upd.modeName.${m}`)}</option>)}
                    </Select>
                  </div>
                </div>
              ))}
            </fieldset>
          )}
          {canUpdate && (
            <Button variant="primary" size="sm" onClick={savePolicy}
              disabled={busy || JSON.stringify(policy) === JSON.stringify(s.policy)}>{t('upd.savePolicy')}</Button>
          )}
        </section>
      )}

      {/* History */}
      {s.history.length > 0 && (
        <section className="border border-[var(--border)] bg-[var(--panel-2)] p-3" data-testid="upd-history">
          <h3 className="text-sm font-semibold mb-2">{t('upd.history')}</h3>
          <ul className="divide-y divide-[var(--border)] text-xs">
            {s.history.map((h) => (
              <li key={`${h.finished}-${h.to}`} className="flex items-center gap-2 py-1.5">
                <span className="w-40 text-[var(--text-dim)] tabular-nums">{fmt.dateTime(h.finished)}</span>
                <span className="font-mono">{h.from} → {h.to}</span>
                <Badge variant={RESULT_BADGE[h.result] ?? 'neutral'} className="ml-auto">{t(`upd.outcome.${h.result}`)}</Badge>
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* Release notices: a link to the sign-up on opennvr.org. The update
          check itself never sends an address (docs/WHAT_OPENNVR_SENDS.md). */}
      <section className="border border-[var(--border)] bg-[var(--panel-2)] p-3 space-y-2" data-testid="upd-notices">
        <h3 className="text-sm font-semibold">{t('notices.title')}</h3>
        <p className="text-xs text-[var(--text-dim)]">{t('notices.body')}</p>
        <NoticesButton />
      </section>
    </div>
  )
}

function Notice({ tone, icon, children }: { tone: 'info' | 'warning' | 'success'; icon: React.ReactNode; children: React.ReactNode }) {
  const color = tone === 'warning' ? 'var(--warn)' : tone === 'success' ? 'var(--success, #16a34a)' : 'var(--accent)'
  return (
    <div className="flex items-center gap-2 p-2 text-sm border"
      style={{ borderColor: `color-mix(in oklab, ${color} 45%, var(--border))`, background: `color-mix(in oklab, ${color} 10%, transparent)` }}>
      <span className="shrink-0" style={{ color }}>{icon}</span>
      {children}
    </div>
  )
}

function Reconnecting({ inline = false }: { inline?: boolean }) {
  const { t } = useTranslation()
  return (
    <div className={inline ? '' : 'p-6'} data-testid="upd-reconnecting">
      <Notice tone="info" icon={<RefreshCw size={15} className="animate-spin" />}>{t('upd.reconnecting')}</Notice>
    </div>
  )
}
