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

// Read-only registry of AI adapters known to KAI-C: liveness, advertised
// tasks, model identity, and requested permissions (AI Adapter Contract v1).
// Registration, permission approval, and metrics come later with the KAI-C
// /api/v1/adapters migration.

import { HardwareBadge, type HardwareBar } from '../components/HardwareBadge'
import { DetectorPanel } from '../components/DetectorPanel'
import { Fragment, useState, type ReactNode } from 'react'
import { adapterContract, adapterTasks } from '../lib/kaic'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, Cpu, Database, Globe, HardDrive, Info, Layers, Lock, RefreshCw, ShieldAlert, ShieldCheck, Share2, Server } from 'lucide-react'
import { apiService } from '../lib/apiService'
import { extractApiError } from '../lib/apiError'
import { rich, useTranslation, useDateFormat, type Translate } from '../i18n'
import { detectionLabel } from '../lib/detectionLabels'
import { useConfirm } from '../components/ui/ConfirmDialog'
import { useSnackbar } from '../components/Snackbar'
import { usePermissions } from '../hooks/usePermissions'
import { Badge, Button, Card, CardContent, CardHeader, CardTitle, EmptyState, ErrorCard, PageHeader, Skeleton, type BadgeVariant } from '../components/ui'
import { MetricPanel, Sparkline, SparkRow, StatTile } from '../components/ui/stats'

type AdapterInfo = Record<string, any>

type HealthResp = { kai_c_status?: string; adapters?: Record<string, AdapterInfo>; message?: string | null }
type CapabilitiesResp = { kai_c?: Record<string, any>; adapters?: Record<string, AdapterInfo> }

function useKaiHealth() {
  return useQuery({
    queryKey: ['kai-c-health'],
    queryFn: async () => {
      const { data } = await apiService.checkKAIHealth()
      return data as HealthResp
    },
    retry: 0,
  })
}

function useKaiCapabilities() {
  return useQuery({
    queryKey: ['kai-c-capabilities'],
    queryFn: async () => {
      const { data } = await apiService.getCapabilities()
      return data as CapabilitiesResp
    },
    retry: 0,
  })
}

function statusVariant(status?: string): BadgeVariant {
  switch ((status || '').toLowerCase()) {
    case 'ok':
    case 'healthy':
    case 'online':
      return 'success'
    case 'degraded':
    case 'loading':
      return 'warning'
    case 'error':
    case 'unhealthy':
    case 'offline':
      return 'destructive'
    default:
      return 'neutral'
  }
}

function asStringList(v: unknown): string[] {
  if (Array.isArray(v)) return v.map(String)
  return []
}

/** Pull the interesting contract fields out of whatever shape the adapter reported. */
function summarizeAdapter(name: string, caps: AdapterInfo | undefined, health: AdapterInfo | undefined, t: Translate) {
  const status = (health?.status ?? health?.health ?? (typeof health === 'string' ? health : undefined)) as string | undefined
  const contract = adapterContract(caps)          // {url, capabilities:{…}} or flat
  const model = contract.model ?? {}
  const tasks = adapterTasks(caps)
  const permissions = contract.permissions ?? {}
  const requestedPerms: string[] = []
  if (permissions.gpu) requestedPerms.push('GPU')
  for (const host of asStringList(permissions.network_egress)) requestedPerms.push(t('aIAdapters.permEgress', { host }))
  for (const path of asStringList(permissions.host_filesystem)) requestedPerms.push(`fs: ${path}`)
  for (const path of asStringList(permissions.shared_memory_paths)) requestedPerms.push(`shm: ${path}`)
  if (permissions.host_metadata) requestedPerms.push(t('aIAdapters.permHostMetadata'))
  return {
    name,
    status,
    modelName: model.name ?? contract.adapter?.name,
    modelVersion: model.version,
    framework: model.framework,
    fingerprint: typeof model.fingerprint === 'string' ? model.fingerprint : undefined,
    tasks: Array.from(new Set(tasks)),
    requestedPerms,
    // Derived on the server from the tasks (services/hardware_profile).
    hardware: ((caps as { hardware?: HardwareBar | null } | undefined)?.hardware) ?? null,
    raw: caps ?? health ?? {},
  }
}

/* ------------------------- Adapter metrics ------------------------- */
// Decision-grade metrics panel (design spec: capabilities-observability §06).
// Each panel is captioned with the operator decision it drives, per the
// "metrics grouped by the decision they drive" table.

type SeriesPoint = {
  ts: number
  inflight: number | null
  queue_depth: number | null
  rpm: number | null
  p95_ms: number | null
  cpu_percent: number | null
  memory_bytes: number | null
  gpu_utilization: number | null
  gpu_memory_bytes: number | null
  // SDK ≥1.2: per-interval domain values for the trend keys
  // (counter deltas; `_avg` keys are _sum/_count-derived averages).
  domain?: Record<string, number | null>
}

type AdapterMetricsResp = {
  adapter: string
  window_s: number
  latency_ms: { p50: number | null; p95: number | null; p99: number | null }
  outcomes: Record<string, number>
  inflight: number | null
  max_inflight: number | null
  queue_depth: number | null
  hardware?: {
    cpu_percent: number | null
    memory_bytes: number | null
    gpu_utilization: number | null
    gpu_memory_bytes: number | null
  }
  series?: SeriesPoint[]
  fingerprint_changes: string[]
  samples: number
  // Inferences actually served in the window (scrapes are `samples`).
  requests?: number
  // SDK ≥1.2: model identity labels from adapter_model_info, and the
  // adapter's own domain series (detections by class, audio seconds,
  // realtime factor…) as windowed deltas keyed by series identity.
  model_info?: Record<string, string>
  domain?: Record<string, number>
  domain_trend_keys?: string[]
}

// ── Domain-series presentation ──────────────────────────────────────
// Keys look like `adapter_detections_total{label="person"}` or
// `adapter_audio_seconds_total`. `_sum`/`_count` pairs (histograms)
// collapse into a windowed average row; everything else shows its
// windowed delta. Top rows by value; model-specific by construction.
function niceDomainKey(raw: string, t: Translate): string {
  const avg = raw.endsWith('_avg')
  const stem = avg ? raw.slice(0, -4) : raw
  const m = stem.match(/^([a-z0-9_]+?)(?:_total)?(?:\{(\w+)="([^"]*)"\})?$/i)
  const base = (m?.[1] ?? stem).replace(/^adapter_/, '').replace(/_/g, ' ')
  const named = m?.[3] ? `${base} · ${m[3]}` : base
  return avg ? t('aIAdapters.avgOf', { name: named }) : named
}

function domainRows(domain: Record<string, number>, t: Translate): { label: string; value: string }[] {
  const entries = Object.entries(domain)
  const counts = new Map<string, number>()
  for (const [k, v] of entries) if (k.endsWith('_count')) counts.set(k.slice(0, -6), v)
  const rows: { label: string; value: string; sort: number }[] = []
  const nice = (k: string) => niceDomainKey(k, t)
  for (const [k, v] of entries) {
    if (k.endsWith('_count')) continue
    if (k.endsWith('_sum')) {
      const stem = k.slice(0, -4)
      const n = counts.get(stem)
      if (n && n > 0) rows.push({ label: t('aIAdapters.avgOf', { name: nice(stem) }), value: (v / n).toFixed(2), sort: 0 })
      continue
    }
    rows.push({ label: nice(k), value: v % 1 === 0 ? String(v) : v.toFixed(1), sort: v })
  }
  return rows.sort((a, b) => b.sort - a.sort).slice(0, 10)
}

type FleetMetricsResp = {
  adapters: Record<string, AdapterMetricsResp & { status?: string }>
}

function formatBytes(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  if (v >= 1 << 30) return `${(v / (1 << 30)).toFixed(1)} GiB`
  if (v >= 1 << 20) return `${Math.round(v / (1 << 20))} MiB`
  return `${Math.round(v / 1024)} KiB`
}

function formatMs(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return `${v < 10 ? v.toFixed(1) : Math.round(v)} ms`
}

function formatWindow(seconds: number | undefined, t: Translate): string {
  if (!seconds || seconds <= 0) return ''
  if (seconds % 3600 === 0) return t('aIAdapters.windowHours', { n: seconds / 3600 })
  if (seconds % 60 === 0) return t('aIAdapters.windowMinutes', { n: seconds / 60 })
  return t('aIAdapters.windowSeconds', { n: seconds })
}

// ok is green; model errors are the model's fault (amber, tune/rollback);
// provider/transport/refused mean the serving path is broken (red).
function outcomeBarClass(outcome: string): string {
  if (outcome === 'ok') return 'bg-[var(--ok)]'
  if (outcome === 'model_error') return 'bg-[var(--warn)]'
  return 'bg-[var(--critical)]'
}

function LatencyBars({ latency, requests }: { latency: AdapterMetricsResp['latency_ms']; requests?: number }) {
  const { t } = useTranslation()
  const scale = latency?.p99 ?? 0
  if (requests === 0 && latency?.p50 == null) {
    // Scraped fine, asked nothing: dashes here read as "broken" — say what it is.
    return (
      <div className="text-xs text-[var(--text-dim)]">
        {t('aIAdapters.noRequestsInWindow')}
      </div>
    )
  }
  const rows = [
    { label: 'p50', value: latency?.p50 ?? null },
    { label: 'p95', value: latency?.p95 ?? null },
    { label: 'p99', value: latency?.p99 ?? null },
  ]
  return (
    <div className="space-y-1.5">
      {rows.map((r) => {
        const width = r.value != null && scale > 0 ? Math.min(100, Math.max(2, (r.value / scale) * 100)) : 0
        return (
          <div key={r.label} className="grid grid-cols-[32px_1fr_56px] items-center gap-2">
            <span className="font-mono text-xs text-[var(--text-dim)]">{r.label}</span>
            <div className="h-2 bg-[var(--panel-2)] overflow-hidden">
              <div
                className={`h-full  ${r.label === 'p99' ? 'bg-[var(--warn)]' : 'bg-[var(--accent)]'}`}
                style={{ width: `${width}%` }}
              />
            </div>
            <span className="font-mono text-xs text-right tabular-nums text-[var(--text)]">{formatMs(r.value)}</span>
          </div>
        )
      })}
    </div>
  )
}

function OutcomesSplit({ outcomes }: { outcomes: Record<string, number> }) {
  const { t } = useTranslation()
  const entries = Object.entries(outcomes ?? {}).filter(([, n]) => n > 0)
  const total = entries.reduce((sum, [, n]) => sum + n, 0)
  if (total === 0) return <div className="text-xs text-[var(--text-dim)]">{t('aIAdapters.noOutcomes')}</div>
  // ok first, then errors — stable, matches the legend order.
  entries.sort(([a], [b]) => (a === 'ok' ? -1 : b === 'ok' ? 1 : a.localeCompare(b)))
  return (
    <div>
      <div className="flex h-2.5 overflow-hidden mb-2">
        {entries.map(([outcome, n]) => (
          <div key={outcome} className={outcomeBarClass(outcome)} style={{ width: `${(n / total) * 100}%` }} title={`${outcome}: ${n}`} />
        ))}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {entries.map(([outcome, n]) => (
          <span key={outcome} className="inline-flex items-center gap-1.5 font-mono text-xs text-[var(--text-dim)]">
            <i className={`w-2 h-2  ${outcomeBarClass(outcome)}`} />
            {outcome} {((n / total) * 100).toFixed(total < 200 ? 0 : 1)}%
          </span>
        ))}
      </div>
    </div>
  )
}

function SaturationGauge({ inflight, maxInflight }: { inflight: number; maxInflight: number }) {
  const { t } = useTranslation()
  const pct = maxInflight > 0 ? Math.round((inflight / maxInflight) * 100) : null
  const warn = pct != null && pct >= 80
  return (
    <div>
      <div className="flex items-baseline gap-2">
        <span className={`font-mono text-lg font-bold tabular-nums ${warn ? 'text-[var(--warn)]' : 'text-[var(--text)]'}`}>
          {inflight} / {maxInflight > 0 ? maxInflight : '—'}
        </span>
        <span className="font-mono text-xs text-[var(--text-dim)]">
          {pct != null ? (warn ? t('aIAdapters.nearCeiling', { pct }) : `${pct}%`) : t('aIAdapters.noDeclaredCeiling')}
        </span>
      </div>
      <div className="h-2 bg-[var(--panel-2)] overflow-hidden mt-2">
        <div className={`h-full ${warn ? 'bg-[var(--warn)]' : 'bg-[var(--ok)]'}`} style={{ width: `${Math.min(100, pct ?? 0)}%` }} />
      </div>
    </div>
  )
}

function FingerprintChanges({ changes }: { changes: string[] }) {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const count = changes?.length ?? 0
  if (count === 0) return <div className="text-xs text-[var(--text-dim)]">{t('aIAdapters.fingerprintStable')}</div>
  const latest = changes.reduce((a, b) => (a > b ? a : b))
  const latestDate = new Date(latest)
  return (
    <div className="flex items-baseline gap-2">
      <span className="font-mono text-lg font-bold tabular-nums text-[var(--text)]">{count}</span>
      <span className="font-mono text-xs text-[var(--text-dim)]">
        {t(count === 1 ? 'aIAdapters.fingerprintChanges.one' : 'aIAdapters.fingerprintChanges.other', {
          when: Number.isNaN(latestDate.getTime()) ? latest : fmt.dateTime(latestDate),
        })}
      </span>
    </div>
  )
}

/* ----------------------- Permission approval ---------------------- */
// The visible proof of the governance story (design spec §06): an adapter
// declares the host resources it wants; nothing is granted until an operator
// approves it, and the gateway fails closed until then.

type PermissionKind = 'gpu' | 'network_egress' | 'host_filesystem' | 'shared_memory' | 'host_metadata'

type DeclaredPermission = {
  key: string
  label: string
  kind: PermissionKind
  sovereignty_conflict: boolean
}

type AdapterPermissionsResp = {
  adapter: string
  approval_status: 'pending' | 'approved'
  declared: DeclaredPermission[]
  granted: string[]
  pending: string[]
  // 'unsaved': KAI-C could not write this registration or its grants to
  // disk, so a restart would lose them. null: no receipt is kept.
  receipt?: 'saved' | 'unsaved' | null
}

const PERMISSION_KIND_ICON: Record<PermissionKind, ReactNode> = {
  gpu: <Cpu size={13} />,
  network_egress: <Globe size={13} />,
  host_filesystem: <HardDrive size={13} />,
  shared_memory: <Share2 size={13} />,
  host_metadata: <Database size={13} />,
}

function permissionKindIcon(kind: PermissionKind): ReactNode {
  return PERMISSION_KIND_ICON[kind] ?? <Lock size={13} />
}

function useAdapterPermissions(name: string) {
  // The approval badge is important enough to fetch on mount for every card —
  // it's the governance status the operator needs to see immediately.
  return useQuery({
    queryKey: ['adapter-permissions', name],
    queryFn: async () => {
      const { data } = await apiService.getAdapterPermissions(name)
      return data as AdapterPermissionsResp
    },
    retry: 0,
  })
}

function AdapterApprovalBadge({ name }: { name: string }) {
  const { t } = useTranslation()
  const query = useAdapterPermissions(name)
  if (query.isPending) return <Skeleton className="h-5 w-28" />
  // Fail loud, not silent: if we can't read approval status, never imply the
  // adapter is fine — surface an explicit unknown state so a pending adapter
  // can't hide behind a failed request.
  if (query.isError) {
    return (
      <Badge variant="neutral">
        <ShieldAlert size={12} /> {t('aIAdapters.approvalUnavailable')}
      </Badge>
    )
  }
  const status = query.data?.approval_status
  const unsaved = query.data?.receipt === 'unsaved' && (
    <Badge variant="warning" title={t('adapters.receiptUnsavedHelp')}>
      <ShieldAlert size={12} /> {t('adapters.receiptUnsaved')}
    </Badge>
  )
  if (status === 'approved') {
    return (
      <>
        <Badge variant="success">
          <ShieldCheck size={12} /> {t('aIAdapters.approved')}
        </Badge>
        {unsaved}
      </>
    )
  }
  if (status === 'pending') {
    return (
      <>
        <Badge variant="warning">
          <ShieldAlert size={12} /> {t('aIAdapters.approvalRequired')}
        </Badge>
        {unsaved}
      </>
    )
  }
  return unsaved || null
}

function AdapterPermissionsSection({ name }: { name: string }) {
  const [open, setOpen] = useState(false)
  const queryClient = useQueryClient()
  const { showSuccess, showError } = useSnackbar()
  const { t } = useTranslation()
  const confirm = useConfirm()
  const query = useAdapterPermissions(name)

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['adapter-permissions', name] })
    queryClient.invalidateQueries({ queryKey: ['kai-c-capabilities'] })
  }

  const grant = useMutation({
    mutationFn: (keys: string[]) => apiService.grantAdapterPermissions(name, keys),
    onSuccess: (_data, keys) => {
      invalidate()
      showSuccess(keys.length === 1
        ? t('aIAdapters.grantedOne', { permission: keys[0], adapter: name })
        : t('aIAdapters.grantedMany', { count: keys.length, adapter: name }))
    },
    onError: (err) => showError(extractApiError(err, t('aIAdapters.grantFailed'))),
  })

  const revoke = useMutation({
    mutationFn: (keys: string[]) => apiService.revokeAdapterPermissions(name, keys),
    onSuccess: (_data, keys) => {
      invalidate()
      showSuccess(keys.length === 1
        ? t('aIAdapters.revokedOne', { permission: keys[0], adapter: name })
        : t('aIAdapters.revokedMany', { count: keys.length, adapter: name }))
    },
    onError: (err) => showError(extractApiError(err, t('aIAdapters.revokeFailed'))),
  })

  const approveAll = useMutation({
    mutationFn: () => apiService.approveAllAdapterPermissions(name),
    onSuccess: () => {
      invalidate()
      showSuccess(t('aIAdapters.approvedAll', { adapter: name }))
    },
    onError: (err) => showError(extractApiError(err, t('aIAdapters.approveFailed'))),
  })

  const busy = grant.isPending || revoke.isPending || approveAll.isPending
  const p = query.data
  const granted = new Set(p?.granted ?? [])
  const pending = new Set(p?.pending ?? [])
  const anyPending = (p?.pending?.length ?? 0) > 0

  return (
    <div>
      <Button variant="ghost" className="text-xs px-2 py-1" onClick={() => setOpen(!open)}>
        <ShieldCheck size={12} /> {open ? t('aIAdapters.hidePermissions') : t('aIAdapters.permissions')}
      </Button>
      {open && (
        <div className="mt-2">
          {query.isPending ? (
            <div className="space-y-2">
              {Array.from({ length: 3 }).map((_, i) => (
                <Skeleton key={i} className="h-10" />
              ))}
            </div>
          ) : query.isError ? (
            <div className="text-sm text-[var(--danger)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] p-3">
              {extractApiError(query.error, t('aIAdapters.loadPermissionsFailed'))}
            </div>
          ) : p ? (
            <div className="space-y-2">
              {p.approval_status === 'pending' && (
                <div className="flex items-start gap-2 text-xs text-[var(--warn)] border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] bg-[color-mix(in_oklab,var(--warn)_14%,transparent)] p-3">
                  <ShieldAlert size={14} className="flex-shrink-0 mt-0.5" />
                  <span>{t('aIAdapters.cannotServeUntilApproved')}</span>
                </div>
              )}

              {p.receipt === 'unsaved' && (
                <div className="flex items-start gap-2 text-xs text-[var(--warn)] border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] bg-[color-mix(in_oklab,var(--warn)_14%,transparent)] p-3">
                  <ShieldAlert size={14} className="flex-shrink-0 mt-0.5" />
                  <span>{t('adapters.receiptUnsavedHelp')}</span>
                </div>
              )}

              {p.declared.length === 0 ? (
                <div className="text-xs text-[var(--text-dim)] border border-[var(--border)] bg-[var(--bg-2)] p-3">
                  {t('aIAdapters.noHostPermissions')}
                </div>
              ) : (
                <div className="space-y-1.5">
                  {p.declared.map((perm) => {
                    const isGranted = granted.has(perm.key)
                    const isPending = pending.has(perm.key)
                    return (
                      <div
                        key={perm.key}
                        className="flex items-center gap-2 border border-[var(--border)] bg-[var(--bg-2)] px-3 py-2"
                      >
                        <span className="text-[var(--text-dim)]">{permissionKindIcon(perm.kind)}</span>
                        <div className="min-w-0 flex-1">
                          <div className="text-sm truncate" title={perm.label}>{perm.label}</div>
                          {perm.sovereignty_conflict && (
                            <div className="flex items-center gap-1 text-[11px] text-[var(--danger)] mt-0.5">
                              <ShieldAlert size={11} /> {t('aIAdapters.conflictsLocalOnly')}
                            </div>
                          )}
                        </div>
                        <Badge variant={isGranted ? 'success' : 'warning'}>{isGranted ? t('aIAdapters.granted') : t('aIAdapters.pending')}</Badge>
                        {isGranted ? (
                          <Button
                            variant="danger"
                            className="text-xs px-2 py-1"
                            disabled={busy}
                            onClick={async () => {
                              const ok = await confirm({
                                title: t('adapters.confirmRevokeTitle'),
                                message: t('adapters.confirmRevokeMessage', { permission: perm.key, adapter: name }),
                                confirmLabel: t('adapters.revoke'),
                                danger: true,
                              })
                              if (ok) revoke.mutate([perm.key])
                            }}
                          >
                            {t('adapters.revoke')}
                          </Button>
                        ) : (
                          <Button
                            variant="primary"
                            className="text-xs px-2 py-1"
                            disabled={busy || !isPending}
                            onClick={() => grant.mutate([perm.key])}
                          >
                            {t('aIAdapters.grant')}
                          </Button>
                        )}
                      </div>
                    )
                  })}
                </div>
              )}

              {anyPending && (
                <div className="flex items-center justify-between gap-2 pt-1">
                  <div className="flex items-center gap-1 text-[11px] text-[var(--text-dim)]">
                    <Info size={11} /> {t(p.pending.length === 1 ? 'aIAdapters.awaitingApproval.one' : 'aIAdapters.awaitingApproval.other', { count: p.pending.length })}
                  </div>
                  <Button variant="primary" className="text-xs px-2 py-1" disabled={busy} onClick={() => approveAll.mutate()}>
                    <ShieldCheck size={12} /> {t('aIAdapters.approveAll')}
                  </Button>
                </div>
              )}
            </div>
          ) : null}
        </div>
      )}
    </div>
  )
}

function AdapterMetricsSection({ name }: { name: string }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const query = useQuery({
    queryKey: ['adapter-metrics', name],
    queryFn: async () => {
      const { data } = await apiService.getAdapterMetrics(name)
      return data as AdapterMetricsResp
    },
    enabled: open, // lazy: only fetch once the operator opens the panel
    retry: 0,
  })

  const m = query.data
  const noSamples = m != null && (m.samples ?? 0) === 0

  return (
    <div>
      <div className="flex items-center gap-1">
        <Button variant="ghost" className="text-xs px-2 py-1" onClick={() => setOpen(!open)}>
          <Activity size={12} /> {open ? t('aIAdapters.hideMetrics') : t('aIAdapters.metrics')}
        </Button>
        {open && !query.isPending && (
          <Button variant="ghost" className="text-xs px-2 py-1" onClick={() => query.refetch()} disabled={query.isFetching}>
            <RefreshCw size={12} className={query.isFetching ? 'animate-spin' : ''} />
          </Button>
        )}
      </div>
      {open && (
        <div className="mt-2">
          {query.isPending ? (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              {Array.from({ length: 4 }).map((_, i) => (
                <Skeleton key={i} className="h-24" />
              ))}
            </div>
          ) : query.isError ? (
            <div className="text-sm text-[var(--danger)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] p-3">
              {extractApiError(query.error, t('aIAdapters.loadMetricsFailed'))}
            </div>
          ) : noSamples ? (
            <div className="text-xs text-[var(--text-dim)] border border-[var(--border)] bg-[var(--bg-2)] p-3">
              {formatWindow(m?.window_s, t)
                ? t('aIAdapters.noSamplesWindow', { window: formatWindow(m?.window_s, t) })
                : t('aIAdapters.noSamplesCurrent')}
            </div>
          ) : m ? (
            <div className="space-y-2">
              <div className="font-mono text-[11px] text-[var(--text-dim)]">
                {formatWindow(m.window_s, t)}{m.samples != null ? ` · ${t('aIAdapters.scrapes', { count: m.samples })}` : ''}
                {m.requests != null ? ` · ${t(m.requests === 1 ? 'aIAdapters.requests.one' : 'aIAdapters.requests.other', { count: m.requests })}` : ''}
                {m.model_info?.model ? (
                  <span>
                    {' · '}
                    <span className="text-[var(--text)]">{m.model_info.model}</span>
                    {m.model_info.model_version ? `@${m.model_info.model_version}` : ''}
                    {m.model_info.framework ? ` (${m.model_info.framework})` : ''}
                    {m.model_info.fingerprint ? (
                      <span title={m.model_info.fingerprint}>
                        {' · '}{m.model_info.fingerprint.replace('sha256:', '').slice(0, 8)}
                      </span>
                    ) : null}
                  </span>
                ) : null}
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                <MetricPanel title={t('aIAdapters.panelLatency')} decision={t('aIAdapters.panelLatencyDecision')}>
                  <LatencyBars latency={m.latency_ms} requests={m.requests} />
                </MetricPanel>
                <MetricPanel title={t('aIAdapters.panelOutcomes')} decision={t('aIAdapters.panelOutcomesDecision')}>
                  <OutcomesSplit outcomes={m.outcomes} />
                </MetricPanel>
                {m.domain && Object.keys(m.domain).length > 0 && (
                  <MetricPanel title={t('aIAdapters.panelOutput')} decision={t('aIAdapters.panelOutputDecision')}>
                    <div className="grid grid-cols-2 gap-x-4 gap-y-1 font-mono text-xs">
                      {domainRows(m.domain, t).map(r => (
                        <Fragment key={r.label}>
                          <span className="text-[var(--text-dim)] truncate" title={r.label}>{r.label}</span>
                          <span className="tabular-nums">{r.value}</span>
                        </Fragment>
                      ))}
                    </div>
                  </MetricPanel>
                )}
                <MetricPanel title={t('aIAdapters.panelSaturation')} decision={t('aIAdapters.panelSaturationDecision')}>
                  <SaturationGauge inflight={m.inflight ?? 0} maxInflight={m.max_inflight ?? 0} />
                </MetricPanel>
                <MetricPanel title={t('aIAdapters.panelQueue')} decision={t('aIAdapters.panelQueueDecision')}>
                  <div className="flex items-baseline gap-2">
                    <span className={`font-mono text-lg font-bold tabular-nums ${(m.queue_depth ?? 0) > 0 ? 'text-[var(--warn)]' : 'text-[var(--text)]'}`}>
                      {m.queue_depth ?? 0}
                    </span>
                    <span className="font-mono text-xs text-[var(--text-dim)]">{t('aIAdapters.framesWaiting')}</span>
                  </div>
                </MetricPanel>
                <MetricPanel title={t('aIAdapters.panelFingerprint')} decision={t('aIAdapters.panelFingerprintDecision')}>
                  <FingerprintChanges changes={m.fingerprint_changes ?? []} />
                </MetricPanel>
                {(m.series?.length ?? 0) > 1 && (
                  <MetricPanel title={t('aIAdapters.panelTrends')} decision={t('aIAdapters.panelTrendsDecision')}>
                    <div className="space-y-1.5">
                      <SparkRow label="p95" points={(m.series ?? []).map(pt => pt.p95_ms)}
                        latest={formatMs(m.latency_ms?.p95)} />
                      <SparkRow label={t('aIAdapters.reqPerMin')} points={(m.series ?? []).map(pt => pt.rpm)}
                        latest={String((m.series ?? []).filter(pt => pt.rpm != null).slice(-1)[0]?.rpm ?? '—')} />
                      <SparkRow label={t('aIAdapters.inflight')} points={(m.series ?? []).map(pt => pt.inflight)}
                        latest={`${m.inflight ?? '—'}${m.max_inflight ? `/${m.max_inflight}` : ''}`} />
                    </div>
                  </MetricPanel>
                )}
                {(m.domain_trend_keys?.length ?? 0) > 0 && (m.series?.length ?? 0) > 1 && (
                  <MetricPanel title={t('aIAdapters.panelOutputTrends')} decision={t('aIAdapters.panelOutputTrendsDecision')}>
                    <div className="space-y-1.5">
                      {(m.domain_trend_keys ?? []).map(k => {
                        const pts = (m.series ?? []).map(pt => pt.domain?.[k] ?? null)
                        const last = [...pts].reverse().find(v => v != null)
                        const latest = k.endsWith('_avg')
                          ? (last != null ? last.toFixed(2) : '—')
                          : String(m.domain?.[k] ?? last ?? '—')
                        return (
                          <SparkRow key={k} label={niceDomainKey(k, t)} points={pts} latest={latest} labelClass="w-32" />
                        )
                      })}
                    </div>
                  </MetricPanel>
                )}
                {m.hardware && (m.hardware.cpu_percent != null || m.hardware.memory_bytes != null
                  || m.hardware.gpu_utilization != null || m.hardware.gpu_memory_bytes != null) ? (
                  <MetricPanel title={t('aIAdapters.panelHardware')} decision={t('aIAdapters.panelHardwareDecision')}>
                    <div className="grid grid-cols-2 gap-x-4 gap-y-1 font-mono text-xs">
                      {/* i18n-ignore */}
                      <span className="text-[var(--text-dim)]">CPU</span>
                      <span className="tabular-nums">{m.hardware.cpu_percent != null ? `${Math.round(m.hardware.cpu_percent)}%` : '—'}</span>
                      <span className="text-[var(--text-dim)]">{t('aIAdapters.memory')}</span>
                      <span className="tabular-nums">{formatBytes(m.hardware.memory_bytes)}</span>
                      <span className="text-[var(--text-dim)]">{t('aIAdapters.gpuUtil')}</span>
                      <span className="tabular-nums">{m.hardware.gpu_utilization != null ? `${Math.round(m.hardware.gpu_utilization)}%` : '—'}</span>
                      <span className="text-[var(--text-dim)]">{t('aIAdapters.gpuMem')}</span>
                      <span className="tabular-nums">{formatBytes(m.hardware.gpu_memory_bytes)}</span>
                    </div>
                    {(m.series?.length ?? 0) > 1 && (m.series ?? []).some(pt => pt.cpu_percent != null) && (
                      <div className="mt-1.5">
                        <SparkRow label={t('aIAdapters.cpuPct')} points={(m.series ?? []).map(pt => pt.cpu_percent)}
                          latest={m.hardware.cpu_percent != null ? `${Math.round(m.hardware.cpu_percent)}%` : '—'} />
                      </div>
                    )}
                  </MetricPanel>
                ) : (
                  <MetricPanel title={t('aIAdapters.panelHardware')} decision={t('aIAdapters.panelHardwareDecision')}>
                    <div className="text-[11px] text-[var(--text-dim)]">
                      {t('aIAdapters.hardwareNotExported')}
                    </div>
                  </MetricPanel>
                )}
              </div>
            </div>
          ) : null}
        </div>
      )}
    </div>
  )
}

function useFleetMetrics() {
  return useQuery({
    queryKey: ['adapter-fleet-metrics'],
    queryFn: async () => {
      const { data } = await apiService.getFleetMetrics()
      return data as FleetMetricsResp
    },
    retry: 0,
    refetchInterval: 60_000, // rides KAI-C's own 60s scrape cadence
  })
}

// The 5-second fleet answer before any scrolling: how many healthy, the
// worst p95, total request rate, and whether any model drifted.
function FleetStrip({ fleet }: { fleet: FleetMetricsResp | undefined }) {
  const { t } = useTranslation()
  if (!fleet) return null
  const entries = Object.values(fleet.adapters ?? {})
  const withSamples = entries.filter((m) => (m.samples ?? 0) > 0)
  if (!entries.length) return null
  const ok = entries.filter((m) => (m.status ?? 'ok') === 'ok').length
  const worst = withSamples.reduce<{ name: string; p95: number } | null>((acc, m) => {
    const p95 = m.latency_ms?.p95
    if (p95 == null) return acc
    return !acc || p95 > acc.p95 ? { name: m.adapter, p95 } : acc
  }, null)
  const rpm = withSamples.reduce((sum, m) => {
    const last = (m.series ?? []).filter((pt) => pt.rpm != null).slice(-1)[0]
    return sum + (last?.rpm ?? 0)
  }, 0)
  const drifted = entries.filter((m) => (m.fingerprint_changes?.length ?? 0) > 0).length
  const nearCeiling = entries.filter((m) =>
    m.inflight != null && m.max_inflight ? m.inflight / m.max_inflight >= 0.8 : false).length
  return (
    <Card>
      <CardContent className="flex flex-wrap items-center gap-x-6 gap-y-2 py-3 font-mono text-xs">
        <span>{rich(t('aIAdapters.fleetOk', { ok, total: entries.length }), {
          n: c => <span className="text-[var(--ok)] font-bold tabular-nums">{c}</span>,
          dim: c => <span className="text-[var(--text-dim)]">{c}</span>,
        })}</span>
        <span>{rich(t('aIAdapters.fleetWorstP95', { value: worst ? `${formatMs(worst.p95)}` : '—' }), {
          n: c => <span className="font-bold tabular-nums">{c}</span>,
          dim: c => <span className="text-[var(--text-dim)]">{c}</span>,
        })}
          {worst && <span className="text-[var(--text-dim)]"> ({worst.name})</span>}</span>
        <span>{rich(t('aIAdapters.fleetRpm', { count: Math.round(rpm) }), {
          n: c => <span className="font-bold tabular-nums">{c}</span>,
          dim: c => <span className="text-[var(--text-dim)]">{c}</span>,
        })}</span>
        <span className={nearCeiling ? 'text-[var(--warn)]' : ''}>
          {rich(t('aIAdapters.fleetNearCapacity', { count: nearCeiling }), {
            n: c => <span className="font-bold tabular-nums">{c}</span>,
            dim: c => <span className={nearCeiling ? '' : 'text-[var(--text-dim)]'}>{c}</span>,
          })}</span>
        <span className={drifted ? 'text-[var(--warn)]' : ''}>
          {rich(t('aIAdapters.fleetDrift', { count: drifted }), {
            n: c => <span className="font-bold tabular-nums">{c}</span>,
            dim: c => <span className={drifted ? '' : 'text-[var(--text-dim)]'}>{c}</span>,
          })}</span>
      </CardContent>
    </Card>
  )
}

/* --------------------- Compute-gated (Tier-0) --------------------- */
// The detect-pipeline's compute-gated inference, surfaced beside the AI
// adapters: process CPU/RAM (same shape the adapters export), how well the
// motion gate is skipping idle frames, escalate-vs-suppress, and the
// expensive-model (Tier-1) call count/latency. Read-only; scrapes the
// pipeline's :9109/metrics via the backend on the same 60s cadence.

type Tier0MetricsResp = {
  available: boolean
  reason?: 'disabled' | 'unreachable'
  mode?: 'not_running' | 'off' | 'shadow' | 'enforce'
  model?: string | null
  health?: {
    workers_up: number
    workers_total: number
    min_fps_ratio: number | null
    worst_camera: string | null
    restarts_total: number
    frames_dropped_total?: number
  }
  detector?: {
    latency_avg_ms: number | null
    latency_p95_ms: number | null
    detections_total: number
    detections_by_class: Record<string, number>
    stage_latency_ms: Record<string, number>
  }
  process?: { cpu_percent: number | null; memory_bytes: number | null }
  frames?: {
    total: number
    detector_runs: number
    skipped_no_motion: number
    skipped_calibrating: number
    skipped_stationary?: number
    motion_gate_ratio: number | null
    motion_latched_cameras?: string[]
  }
  cameras?: Array<{
    camera: string
    up: boolean
    fps: number | null
    target_fps: number | null
    frame_age_s: number | null
    regions_budget: number | null
    regions_configured: number | null
    shedding: boolean
    regions_capped_total: number
    tracks_active: number
    visits_posted: number
    visits_dropped: number
    frames_dropped?: number
    mainstream_fallback: boolean
    /** Which stream the worker detects on and why it is the main (per-camera setting, no sub, sub unreachable, sub too small). */
    detect_stream?: { stream: 'sub' | 'main'; reason: string } | null
    evidence?: {
      main: number
      detect: number
      /** Crops fetched from the recording: full-resolution, like main. Absent on an older core. */
      playback?: number
      mismatch: number
      low_res_ratio: number | null
      gop_s: number | null
      keyframes_only: boolean | null
    } | null
    motion_latched_open?: boolean
    motion_forced_exits?: number
  }>
  events_flow?: {
    bus_events_published: number
    visits_posted: number
    visits_dropped: number
    sink_errors: number
  }
  gate?: { escalations: number; suppressions: number; shadow_would_suppress: number }
  tier1?: {
    dispatched: number
    errors: number
    dropped: number
    inflight: number
    latency_avg_ms: number | null
    latency_p95_ms: number | null
  }
  promotion?: {
    override: 'off' | 'shadow' | 'enforce' | null
    shadow_since: string | null
    shadow_days: number | null
    would_save_ratio: number | null
    ready: boolean
  }
}

function useTier0Metrics() {
  return useQuery({
    queryKey: ['tier0-metrics'],
    queryFn: async () => {
      const { data } = await apiService.getTier0Metrics()
      return data as Tier0MetricsResp
    },
    retry: 0,
    refetchInterval: 60_000, // rides the pipeline's own scrape cadence
  })
}

const TIER0_MODE_LABEL: Record<NonNullable<Tier0MetricsResp['mode']>, { textKey: string; variant: BadgeVariant }> = {
  not_running: { textKey: 'aIAdapters.modeNotRunning', variant: 'neutral' },
  off: { textKey: 'aIAdapters.modeOff', variant: 'neutral' },
  shadow: { textKey: 'aIAdapters.modeShadow', variant: 'info' },
  enforce: { textKey: 'aIAdapters.modeEnforce', variant: 'success' },
}

function formatPct(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return `${Math.round(v * 100)}%`
}

/**
 * Guided promotion — shadow's evidence becomes a one-click decision.
 *
 * Three states: collecting (shadow, < 7 days — doubles as the in-product
 * explainer of what Tier-0 is doing), ready (evidence + Enable button),
 * enforcing (live savings + always-visible revert). The server owns the
 * thresholds (promotion_evidence); this renders them. Enforcement is a
 * product decision, so Enable needs ai.manage (RBAC P3) — other users see
 * the evidence with the buttons disabled.
 */
function PromotionCard({ d }: { d: Tier0MetricsResp }) {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const queryClient = useQueryClient()
  const promo = d.promotion
  const canSetGate = usePermissions().hasPermission('ai.manage')
  const setGate = useMutation({
    mutationFn: async (mode: 'shadow' | 'enforce') => {
      await apiService.setTier0Gate(mode)
      return mode
    },
    onSuccess: (mode) => {
      showSuccess(
        mode === 'enforce'
          ? t('aIAdapters.enforcementEnabled')
          : t('aIAdapters.revertedToShadow')
      )
      queryClient.invalidateQueries({ queryKey: ['tier0-metrics'] })
    },
    onError: (e) => showError(extractApiError(e, t('aIAdapters.gateModeFailed'))),
  })

  if (!promo) return null

  // enforcing (by override or by env) — show live savings + the way back
  if (d.mode === 'enforce') {
    const g = d.gate
    return (
      <div className="border border-[color-mix(in_oklab,var(--ok)_45%,var(--border))] bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] p-3 text-sm">
        <div className="flex items-center justify-between gap-3">
          <span>
            <ShieldCheck size={14} className="inline mr-1.5 text-[var(--ok)]" />
            {t('aIAdapters.enforcementOn', { count: fmt.number(g?.suppressions ?? 0) })}
          </span>
          <Button variant="ghost" className="text-xs shrink-0"
            disabled={!canSetGate || setGate.isPending}
            onClick={() => setGate.mutate('shadow')}>
            {t('aIAdapters.revertToShadow')}
          </Button>
        </div>
      </div>
    )
  }

  if (d.mode !== 'shadow') return null

  // ready — the recommendation with evidence
  if (promo.ready) {
    return (
      <div className="border border-[var(--accent,#5eb3f6)]/60 bg-[var(--accent,#5eb3f6)]/10 p-3 text-sm space-y-2">
        <div>
          <Info size={14} className="inline mr-1.5" />
          {rich(t('aIAdapters.shadowReady', { days: promo.shadow_days?.toFixed(0) ?? '', pct: formatPct(promo.would_save_ratio) }), {
            b: c => <strong>{c}</strong>,
          })}
        </div>
        <Button variant="primary" disabled={!canSetGate || setGate.isPending}
          onClick={() => setGate.mutate('enforce')}>
          {setGate.isPending ? t('aIAdapters.enabling') : t('aIAdapters.enableEnforcement')}
        </Button>
      </div>
    )
  }

  // collecting — progress doubles as the in-product Tier-0 explainer
  const days = promo.shadow_days ?? 0
  return (
    <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3 text-xs text-[var(--text-dim)]">
      {t('aIAdapters.shadowCollecting', { day: Math.max(1, Math.ceil(days)) })}
      {promo.would_save_ratio != null && (
        <>{' '}{rich(t('aIAdapters.shadowSoFar', { pct: formatPct(promo.would_save_ratio) }), {
          b: c => <strong className="text-[var(--text)]">{c}</strong>,
        })}</>
      )}
    </div>
  )
}

function ComputeGatedPanel() {
  const { t: translate } = useTranslation()
  const fmt = useDateFormat()
  const query = useTier0Metrics()
  const d = query.data

  // Absent / unreachable pipeline is a normal state (gate off / not deployed).
  if (query.isError || (d && !d.available)) {
    const reason = d?.reason === 'disabled'
      ? translate('adapters.pipelineDisabled')
      : translate('adapters.pipelineUnreachable')
    return (
      <Card>
        <CardHeader className="flex-wrap">
          <Activity size={16} className="text-[var(--text-dim)]" />
          <CardTitle>{translate('adapters.computeGated')}</CardTitle>
          <div className="ml-auto"><Badge variant="neutral">{translate('adapters.unavailable')}</Badge></div>
        </CardHeader>
        <CardContent><div className="text-sm text-[var(--text-dim)]">{reason}</div></CardContent>
      </Card>
    )
  }

  if (query.isPending || !d) {
    return <Skeleton className="h-40" />
  }

  const mode = TIER0_MODE_LABEL[d.mode ?? 'not_running'] ?? TIER0_MODE_LABEL.not_running
  const f = d.frames
  const g = d.gate
  const t = d.tier1
  const p = d.process
  const shadow = d.mode === 'shadow'
  // In shadow the gate acts on nothing, so the "would-suppress" count is the risk-free
  // preview of what enforce would save; in enforce, suppressions are real.
  const suppressN = shadow ? (g?.shadow_would_suppress ?? 0) : (g?.suppressions ?? 0)
  const escN = g?.escalations ?? 0
  const decisionTotal = suppressN + escN

  return (
    <Card>
      <CardHeader className="flex-wrap">
        <Activity size={16} className="text-[var(--text-dim)]" />
        <CardTitle>{translate('adapters.computeGated')}</CardTitle>
        <div className="ml-auto flex items-center gap-2">
          {d.model && <Badge variant="info"><Cpu size={12} /> {d.model}</Badge>}
          <Badge variant={mode.variant}>{translate(mode.textKey)}</Badge>
          {query.isFetching && <RefreshCw size={13} className="animate-spin text-[var(--text-dim)]" />}
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <PromotionCard d={d} />
        {/* Operator health — is it running, and is the box keeping up with the cameras? */}
        {d.health && (d.health.workers_total > 0 || d.health.restarts_total > 0) && (
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            <StatTile label={translate('aIAdapters.workersUp')} value={`${d.health.workers_up} / ${d.health.workers_total}`}
              sub={translate('aIAdapters.workersUpSub')} warn={d.health.workers_up < d.health.workers_total} />
            <StatTile label={translate('aIAdapters.keepingUp')}
              value={d.health.min_fps_ratio != null ? formatPct(d.health.min_fps_ratio) : '—'}
              sub={d.health.worst_camera ? translate('aIAdapters.worstCamera', { camera: d.health.worst_camera }) : translate('aIAdapters.keepingUpSub')}
              warn={d.health.min_fps_ratio != null && d.health.min_fps_ratio < 0.9} />
            <StatTile label={translate('aIAdapters.restarts')} value={fmt.number(d.health.restarts_total ?? 0)}
              sub={translate('aIAdapters.restartsSub')} warn={(d.health.restarts_total ?? 0) > 0} />
            {/* Decoded frames detection never reached (#507): the box cannot
                serve that camera at its detector budget. Used to surface as
                restarts, because the session died instead. */}
            <StatTile label={translate('aIAdapters.framesDropped')} value={fmt.number(d.health.frames_dropped_total ?? 0)}
              sub={translate('aIAdapters.framesDroppedSub')} warn={(d.health.frames_dropped_total ?? 0) > 0} />
          </div>
        )}

        {/* Process resource use — same signals the adapter cards show, side by side */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
          {/* i18n-ignore */}
          <StatTile label="CPU" value={p?.cpu_percent != null ? `${Math.round(p.cpu_percent)}%` : '—'} sub={translate('aIAdapters.cpuSub')} />
          <StatTile label={translate('aIAdapters.memory')} value={formatBytes(p?.memory_bytes)} sub={translate('aIAdapters.memorySub')} />
          {/* 0% here is honest but useless without the reason: a scene the gate
              could not model (dashcam, a road that never empties) is latched
              open and skips nothing by design. Say so instead of showing a
              zero the operator cannot act on. */}
          <StatTile label={translate('aIAdapters.motionGate')} value={formatPct(f?.motion_gate_ratio)}
            sub={(f?.motion_latched_cameras?.length ?? 0) > 0
              ? translate('aIAdapters.gateLatchedOn', { cameras: f!.motion_latched_cameras!.join(', ') })
              : translate('aIAdapters.idleFramesSkipped', { count: fmt.number(f?.skipped_no_motion ?? 0) })} />
          <StatTile label={translate('aIAdapters.frames')} value={fmt.number(f?.total ?? 0)}
            sub={translate('aIAdapters.ranDetector', { count: fmt.number(f?.detector_runs ?? 0) })} />
        </div>

        {/* Per-camera detail — the fleet aggregate hides exactly the camera
            that is struggling. "Regions 3/8 · shedding" is the load-shedder
            protecting the stream by detecting less; "main stream" flags the
            5x-decode-cost misconfiguration the operator can actually fix. */}
        {(d.cameras?.length ?? 0) > 0 && (
          <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3 overflow-x-auto">
            <div className="text-[11px] uppercase tracking-wider text-[var(--text-dim)] mb-2 font-mono">
              {translate('common.cameras')}
            </div>
            <table className="w-full font-mono text-xs">
              <thead>
                <tr className="text-[var(--text-dim)] text-left">
                  <th className="pr-4 pb-1 font-normal">{translate('aIAdapters.colCamera')}</th>
                  <th className="pr-4 pb-1 font-normal">{translate('aIAdapters.colFps')}</th>
                  <th className="pr-4 pb-1 font-normal">{translate('aIAdapters.colFrameAge')}</th>
                  <th className="pr-4 pb-1 font-normal">{translate('aIAdapters.colRegions')}</th>
                  <th className="pr-4 pb-1 font-normal">{translate('aIAdapters.colTracks')}</th>
                  <th className="pr-4 pb-1 font-normal">{translate('aIAdapters.colVisits')}</th>
                  <th className="pb-1 font-normal">{translate('aIAdapters.colFlags')}</th>
                </tr>
              </thead>
              <tbody>
                {d.cameras!.map((c) => {
                  const fpsLow = c.fps != null && c.target_fps != null && c.target_fps > 0 && c.fps / c.target_fps < 0.9
                  return (
                    <tr key={c.camera} className="border-t border-[var(--border)]">
                      <td className="pr-4 py-1">
                        <span className={c.up ? '' : 'text-[var(--danger)]'}>{c.up ? c.camera : translate('aIAdapters.cameraDown', { camera: c.camera })}</span>
                      </td>
                      <td className={`pr-4 py-1 tabular-nums ${fpsLow ? 'text-[var(--warn)]' : ''}`}>
                        {c.fps ?? '—'}{c.target_fps != null ? ` / ${c.target_fps}` : ''}
                      </td>
                      <td className="pr-4 py-1 tabular-nums">
                        {c.frame_age_s != null ? `${c.frame_age_s}s` : '—'}
                      </td>
                      <td className={`pr-4 py-1 tabular-nums ${c.shedding ? 'text-[var(--warn)]' : ''}`}>
                        {c.regions_budget ?? '—'}{c.regions_configured != null ? ` / ${c.regions_configured}` : ''}
                        {c.shedding ? ` · ${translate('aIAdapters.shedding')}` : ''}
                        {c.motion_latched_open ? ` · ${translate('aIAdapters.gateOpen')}` : ''}
                      </td>
                      <td className="pr-4 py-1 tabular-nums">{c.tracks_active}</td>
                      <td className={`pr-4 py-1 tabular-nums ${c.visits_dropped > 0 ? 'text-[var(--warn)]' : ''}`}>
                        {fmt.number(c.visits_posted)}
                        {c.visits_dropped > 0 ? ` ${translate('aIAdapters.visitsDroppedExtra', { count: c.visits_dropped })}` : ''}
                      </td>
                      <td className="py-1">
                        {c.detect_stream?.stream === 'main' ? (
                          <Badge variant="warning">
                            {translate({ policy: 'aIAdapters.detectMainChosen', no_substream: 'aIAdapters.detectMainNoSub',
                               sub_unreachable: 'aIAdapters.detectMainSubUnreachable',
                               sub_too_small: 'aIAdapters.detectMainSubTooSmall' }[c.detect_stream.reason] ?? 'aIAdapters.detectMain')}
                          </Badge>
                        ) : c.mainstream_fallback && <Badge variant="warning">{translate('aIAdapters.mainStream')}</Badge>}
                        {/* Substream detection with main-stream evidence: warn when a
                            meaningful share of the best crops fell back to the low-res
                            detect frame, and say why when the main frame was refused for
                            not matching (keyframe too old, or a second stream with a
                            different field of view). */}
                        {c.evidence && c.evidence.low_res_ratio != null
                          && c.evidence.main + c.evidence.detect + (c.evidence.playback ?? 0) >= 10
                          && c.evidence.low_res_ratio >= 0.25 && (
                          <Badge variant="warning">
                            {translate('aIAdapters.evidenceLowRes', { pct: Math.round(c.evidence.low_res_ratio * 100) })}
                            {c.evidence.mismatch > 0 ? ` ${translate('aIAdapters.evidenceMismatched', { count: c.evidence.mismatch })}` : ''}
                          </Badge>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}

        {/* Outputs leaving the pipeline — detections becoming NATS events (what
            alarms and apps consume) and finished visits becoming history rows.
            Zero here while detections climb is "detected but nobody was told". */}
        {d.events_flow && (
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            <StatTile label={translate('aIAdapters.busEvents')} value={fmt.number(d.events_flow.bus_events_published)}
              sub={translate('aIAdapters.busEventsSub')} />
            <StatTile label={translate('aIAdapters.visitsPosted')} value={fmt.number(d.events_flow.visits_posted)}
              sub={translate('aIAdapters.visitsPostedSub')} />
            <StatTile label={translate('aIAdapters.visitsDropped')} value={fmt.number(d.events_flow.visits_dropped)}
              sub={translate('aIAdapters.visitsDroppedSub')} warn={d.events_flow.visits_dropped > 0} />
            <StatTile label={translate('aIAdapters.sinkErrors')} value={fmt.number(d.events_flow.sink_errors)}
              sub={translate('aIAdapters.sinkErrorsSub')} warn={d.events_flow.sink_errors > 0} />
          </div>
        )}

        {/* Detector model — speed + output volume, the aspects you A/B two models on */}
        {d.detector && (
          <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3">
            <div className="text-[11px] uppercase tracking-wider text-[var(--text-dim)] mb-2 font-mono">
              {d.model ? translate('aIAdapters.detectorModelNamed', { model: d.model }) : translate('aIAdapters.detectorModel')}
            </div>
            <div className="flex flex-wrap items-center gap-x-6 gap-y-2 font-mono text-xs">
              <span>
                {rich(translate('aIAdapters.detectorInference', { value: formatMs(d.detector.latency_avg_ms) }), {
                  n: c => <span className="font-bold tabular-nums">{c}</span>,
                  dim: c => <span className="text-[var(--text-dim)]">{c}</span>,
                })}
                {d.detector.latency_p95_ms != null && (
                  <span className="text-[var(--text-dim)]"> · p95 {formatMs(d.detector.latency_p95_ms)}</span>
                )}
              </span>
              <span>
                {rich(translate('aIAdapters.detectorDetections', { count: fmt.number(d.detector.detections_total ?? 0) }), {
                  n: c => <span className="font-bold tabular-nums">{c}</span>,
                  dim: c => <span className="text-[var(--text-dim)]">{c}</span>,
                })}
              </span>
              {Object.entries(d.detector.detections_by_class ?? {})
                .sort((a, b) => b[1] - a[1]).slice(0, 6)
                .map(([label, n]) => (
                  <span key={label} className="inline-flex items-center gap-1.5 text-[var(--text-dim)]">
                    <i className="w-1.5 h-1.5 bg-[var(--accent,#5eb3f6)]" />
                    {detectionLabel(translate, label)} <span className="tabular-nums text-[var(--text)]">{fmt.number(n)}</span>
                  </span>
                ))}
            </div>
            {d.detector.stage_latency_ms && Object.keys(d.detector.stage_latency_ms).length > 0 && (
              <div className="mt-2 pt-2 border-t border-[var(--border)] flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px] text-[var(--text-dim)]">
                <span className="uppercase tracking-wider">{translate('aIAdapters.perStageAvg')}</span>
                {['decode', 'motion', 'region', 'detect', 'track']
                  .filter((st) => d.detector!.stage_latency_ms[st] != null)
                  .map((st) => (
                    <span key={st}>{translate(`aIAdapters.stage.${st}`)} <span className="tabular-nums text-[var(--text)]">{formatMs(d.detector!.stage_latency_ms[st])}</span></span>
                  ))}
              </div>
            )}
          </div>
        )}

        {/* Gate decisions: what got suppressed (the saving) vs escalated (the cost) */}
        <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3">
          <div className="text-[11px] uppercase tracking-wider text-[var(--text-dim)] mb-2 font-mono">
            {shadow ? translate('aIAdapters.gateDecisionsShadow') : translate('aIAdapters.gateDecisions')}
          </div>
          {decisionTotal === 0 ? (
            <div className="text-xs text-[var(--text-dim)]">{translate('aIAdapters.noGateDecisions')}</div>
          ) : (
            <>
              <div className="flex h-2.5 overflow-hidden mb-2">
                <div className="bg-[var(--ok)]" style={{ width: `${(suppressN / decisionTotal) * 100}%` }}
                  title={translate(shadow ? 'aIAdapters.wouldSuppressN' : 'aIAdapters.suppressedN', { count: suppressN })} />
                <div className="bg-[var(--warn)]" style={{ width: `${(escN / decisionTotal) * 100}%` }}
                  title={translate('aIAdapters.escalatedN', { count: escN })} />
              </div>
              <div className="flex flex-wrap gap-x-4 gap-y-1 font-mono text-xs text-[var(--text-dim)]">
                <span className="inline-flex items-center gap-1.5">
                  <i className="w-2 h-2 bg-[var(--ok)]" />
                  {translate(shadow ? 'aIAdapters.wouldSuppressLegend' : 'aIAdapters.suppressedLegend', { count: fmt.number(suppressN), pct: formatPct(suppressN / decisionTotal) })}
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <i className="w-2 h-2 bg-[var(--warn)]" />
                  {translate('aIAdapters.escalatedLegend', { count: fmt.number(escN), pct: formatPct(escN / decisionTotal) })}
                </span>
              </div>
            </>
          )}
        </div>

        {/* Expensive-model (Tier-1) calls — how often the costly path runs + its cost */}
        <div>
          <div className="text-[11px] uppercase tracking-wider text-[var(--text-dim)] mb-2 font-mono">
            {translate('aIAdapters.tier1Calls')}
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            <StatTile label={translate('aIAdapters.dispatched')} value={fmt.number(t?.dispatched ?? 0)} sub={translate('aIAdapters.dispatchedSub')} />
            <StatTile label={translate('aIAdapters.latency')} value={formatMs(t?.latency_avg_ms)}
              sub={t?.latency_p95_ms != null ? `p95 ${formatMs(t.latency_p95_ms)}` : translate('aIAdapters.latencySub')} />
            <StatTile label={translate('aIAdapters.inFlight')} value={`${t?.inflight ?? 0}`} sub={translate('aIAdapters.inFlightSub')} />
            <StatTile label={translate('aIAdapters.errorsDropped')} value={`${t?.errors ?? 0} / ${t?.dropped ?? 0}`}
              sub={translate('aIAdapters.errorsDroppedSub')} warn={(t?.errors ?? 0) > 0 || (t?.dropped ?? 0) > 0} />
          </div>
          {shadow && (
            <div className="mt-2 text-[11px] text-[var(--text-dim)]">
              {rich(translate('aIAdapters.shadowDispatchesNothing'), { code: c => <span className="font-mono">{c}</span> })}
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  )
}

export function AIAdapters() {
  const { t } = useTranslation()
  const healthQuery = useKaiHealth()
  const capsQuery = useKaiCapabilities()
  const fleetQuery = useFleetMetrics()
  const [expanded, setExpanded] = useState<string | null>(null)

  const loading = healthQuery.isPending || capsQuery.isPending
  const bothFailed = healthQuery.isError && capsQuery.isError

  const adapterNames = new Set<string>([
    ...Object.keys(capsQuery.data?.adapters ?? {}),
    ...Object.keys(healthQuery.data?.adapters ?? {}),
  ])
  const adapters = Array.from(adapterNames)
    .sort()
    .map((name) => summarizeAdapter(name, capsQuery.data?.adapters?.[name], healthQuery.data?.adapters?.[name], t))

  const refresh = () => {
    healthQuery.refetch()
    capsQuery.refetch()
  }

  return (
    <section className="space-y-4">
      <PageHeader
        title={t('adapters.title')}
        description={t('adapters.description')}
        actions={
          <Button onClick={refresh} disabled={loading}>
            <RefreshCw size={14} className={healthQuery.isFetching || capsQuery.isFetching ? 'animate-spin' : ''} /> {t('adapters.refresh')}
          </Button>
        }
      />

      <FleetStrip fleet={fleetQuery.data} />

      <DetectorPanel />

      <ComputeGatedPanel />

      {/* KAI-C gateway status */}
      <Card>
        <CardHeader className="flex-wrap">
          <Server size={16} className="text-[var(--text-dim)]" />
          <CardTitle>{t('adapters.gateway')}</CardTitle>
          <div className="ml-auto">
            {healthQuery.isPending ? (
              <Skeleton className="h-5 w-16" />
            ) : (
              <Badge variant={statusVariant(healthQuery.data?.kai_c_status ?? (healthQuery.isError ? 'error' : undefined))}>
                {healthQuery.data?.kai_c_status ?? (healthQuery.isError ? t('aIAdapters.unreachable') : t('aIAdapters.unknown'))}
              </Badge>
            )}
          </div>
        </CardHeader>
        {(healthQuery.data?.message || healthQuery.isError) && (
          <CardContent>
            <div className="text-sm text-[var(--text-dim)]">
              {healthQuery.data?.message ?? extractApiError(healthQuery.error, t('adapters.notReachable'))}
            </div>
          </CardContent>
        )}
      </Card>

      {/* Adapters */}
      {loading ? (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-40" />
          ))}
        </div>
      ) : bothFailed ? (
        <ErrorCard
          title={t('adapters.registryUnavailable')}
          message={extractApiError(capsQuery.error, t('adapters.loadCapabilities'))}
          onRetry={refresh}
        />
      ) : adapters.length === 0 ? (
        <EmptyState
          icon={<Layers size={28} />}
          title={t('adapters.noRegistered')}
          description={t('aIAdapters.noRegisteredHint')}
        />
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          {adapters.map((a) => (
            <Card key={a.name}>
              <CardHeader className="flex-wrap">
                <Layers size={16} className="text-[var(--text-dim)]" />
                <CardTitle>{a.name}</CardTitle>
                <div className="ml-auto flex items-center gap-2">
                  <HardwareBadge hardware={a.hardware} />
                  <AdapterApprovalBadge name={a.name} />
                  {a.status && <Badge variant={statusVariant(a.status)}>{a.status}</Badge>}
                </div>
              </CardHeader>
              <CardContent className="space-y-3 text-sm">
                <div className="grid grid-cols-2 gap-x-4 gap-y-1">
                  <div className="text-[var(--text-dim)]">{t('common.model')}</div>
                  <div>{a.modelName ?? '—'}{a.modelVersion ? ` · v${a.modelVersion}` : ''}</div>
                  {a.framework && (
                    <>
                      <div className="text-[var(--text-dim)]">{t('aIAdapters.framework')}</div>
                      <div>{a.framework}</div>
                    </>
                  )}
                  {a.fingerprint && (
                    <>
                      <div className="text-[var(--text-dim)]">{t('aIAdapters.fingerprint')}</div>
                      <div className="font-mono text-xs truncate" title={a.fingerprint}>{a.fingerprint}</div>
                    </>
                  )}
                </div>

                {a.tasks.length > 0 && (
                  <div>
                    <div className="text-[var(--text-dim)] mb-1">{t('aIAdapters.tasks')}</div>
                    <div className="flex flex-wrap gap-1">
                      {a.tasks.map((t) => (
                        <Badge key={t} variant="info">{t}</Badge>
                      ))}
                    </div>
                  </div>
                )}

                {a.requestedPerms.length > 0 && (
                  <div>
                    <div className="text-[var(--text-dim)] mb-1 flex items-center gap-1">
                      <ShieldAlert size={12} /> {t('aIAdapters.requestedPermissions')}
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {a.requestedPerms.map((p) => (
                        <Badge key={p} variant="warning">{p}</Badge>
                      ))}
                    </div>
                  </div>
                )}

                <AdapterPermissionsSection name={a.name} />

                <AdapterMetricsSection name={a.name} />

                <div>
                  <Button variant="ghost" className="text-xs px-2 py-1" onClick={() => setExpanded(expanded === a.name ? null : a.name)}>
                    {expanded === a.name ? t('aIAdapters.hideRawCapabilities') : t('aIAdapters.showRawCapabilities')}
                  </Button>
                  {expanded === a.name && (
                    <pre className="mt-2 p-3 text-xs leading-snug overflow-auto max-h-64 border border-[var(--border)] bg-[var(--bg-2)]">
                      {JSON.stringify(a.raw, null, 2)}
                    </pre>
                  )}
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </section>
  )
}
