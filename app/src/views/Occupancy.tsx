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

// Occupancy — the second first-class vertical, proving the pattern
// generalizes: capability-keyed on manifest `provides` ("occupancy"),
// so a community-built replacement app lights the same page. Live
// data comes from the providing app's /state through core's proxy;
// thresholds write through the same live config path as everything
// else. Zones are drawn in the catalog's geometry editor — this page
// links there rather than duplicating it.

import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FileText, Flame, RefreshCw, Settings2, Users } from 'lucide-react'
import { api } from '../lib/api'
import { apiService } from '../lib/apiService'
import { extractApiError } from '../lib/apiError'
import { useSnackbar } from '../components/Snackbar'
import { useTranslation, useDateFormat } from '../i18n'
import {
  Badge, Button, Card, CardContent,
  EmptyState, ErrorCard, PageHeader, Skeleton,
} from '../components/ui'
import { Modal } from '../components/Modal'
import { AppConfigModal, type RegisteredApp } from './AppCatalog'
import { AppCamerasCard } from './apps/AppCamerasCard'
import { AppPageHeader } from './apps/AppSetup'
import { usePermissions } from '../hooks/usePermissions'

export const OCCUPANCY_CAPABILITY = 'occupancy'

type CameraRow = { id: number; name: string; assignments?: { skill?: string }[] | null }

type OccupancyCameraState = {
  level?: string        // over | under | normal | …
  last_count?: number
  pending?: number
  // Footfall + dwell (since the app started; the platform keeps history)
  has_entry_line?: boolean
  entry_direction?: 'both' | 'a_to_b' | 'b_to_a' | null
  entries?: number
  exits?: number
  dwell_avg_s?: number | null
  dwell_max_s?: number
  inside_now?: number
  longest_current_dwell_s?: number
}

type OccupancyReport = {
  days: number
  start: string
  end: string
  generated_at: string
  cameras: {
    camera_id: number
    samples: number
    avg_occupancy: number | null
    peak_occupancy: number
    peak_at: string | null
    over_transitions: number
    busiest_hour: { hour: number; avg: number } | null
    entries: number
    exits: number
    dwell_count: number
    dwell_avg_seconds: number | null
    dwell_max_seconds: number
    daily: { day: string; entries: number; exits: number }[]
  }[]
  daily: { day: string; entries: number; exits: number }[]
  totals: {
    entries: number
    exits: number
    dwell_count: number
    dwell_avg_seconds: number | null
    dwell_max_seconds: number
    peak_occupancy: number
    peak_camera_id: number | null
    peak_at: string | null
    over_transitions: number
  }
}

type FootfallResp = {
  hours: number
  cameras: {
    camera_id: number
    entries: number
    exits: number
    dwell_count: number
    dwell_avg_seconds: number | null
    dwell_max_seconds: number
    hours: { t: string; entries: number; exits: number; dwell_avg_seconds: number | null }[]
  }[]
  totals: {
    entries: number
    exits: number
    dwell_count: number
    dwell_avg_seconds: number | null
    dwell_max_seconds: number
  }
}

type HistoryResp = {
  hours: number
  bucket_minutes: number
  cameras: { camera_id: number; samples: { t: string; avg: number; max: number }[] }[]
  busiest_hours: { hour: number; avg: number }[]
}

type OccupancyState = {
  total_people?: number
  zones_over?: number
  heatmap_enabled?: boolean
  heatmaps_published?: number
  cameras?: Record<string, OccupancyCameraState>
}

/** GET /occupancy/heatmap — a unit-space grid of where watched entities
 *  stood (foot points), summed over the window. */
type HeatmapResp = {
  camera_id: number
  hours: number
  cols: number
  rows: number
  cells: number[]
  max: number
  frames: number
  hours_covered: number
  updated_at: string | null
}

/** The enabled app providing occupancy — capability-keyed. */
export function findOccupancyApp(apps: RegisteredApp[] | undefined): RegisteredApp | null {
  return (
    (apps ?? []).find(
      (a) => a.enabled && ((a.manifest as any)?.provides ?? []).includes(OCCUPANCY_CAPABILITY)
    ) ?? null
  )
}

function levelBadge(level: string | undefined) {
  if (level === 'over') return <Badge variant="destructive">over limit</Badge>
  if (level === 'under') return <Badge variant="warning">under minimum</Badge>
  if (level === 'normal') return <Badge variant="success">normal</Badge>
  return <Badge variant="neutral">{level || 'counting…'}</Badge>
}

export function Occupancy() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { showSuccess, showError } = useSnackbar()

  const appsQuery = useQuery({
    queryKey: ['apps'],
    queryFn: async () => {
      const { data } = await apiService.getApps()
      return (Array.isArray(data) ? data : []) as RegisteredApp[]
    },
    retry: 0,
  })
  const camerasQuery = useQuery({
    queryKey: ['cameras'],
    queryFn: async () => {
      const { data } = await apiService.getCameras()
      const list = Array.isArray(data) ? data : (data as any)?.cameras
      return (Array.isArray(list) ? list : []) as CameraRow[]
    },
    retry: 0,
  })

  const occApp = findOccupancyApp(appsQuery.data)

  // ONE time window for the page: the tiles, the flow chart, the
  // per-zone sparklines and the heatmap's default all read the same
  // range, so "Today" means the same thing everywhere (the pattern
  // every occupancy product settles on — a page-level range, not one
  // per widget).
  const [windowHours, setWindowHours] = useState<number>(24)
  const windowLabel = WINDOWS.find((w) => w.hours === windowHours)?.short ?? `${windowHours} h`

  // History charts (occupancy.changed.v1 samples persisted by core).
  const historyQuery = useQuery({
    queryKey: ['occupancy-history', windowHours],
    queryFn: async () => {
      const { data } = await api.get('/api/v1/occupancy/history', { params: { hours: windowHours } })
      return data as HistoryResp
    },
    enabled: Boolean(occApp),
    retry: 0,
    refetchInterval: 60_000,
  })
  const history = historyQuery.data

  // Footfall + dwell over the last 24 h (occupancy.footfall.v1 rows).
  const footfallQuery = useQuery({
    queryKey: ['occupancy-footfall', windowHours],
    queryFn: async () => {
      const { data } = await api.get('/api/v1/occupancy/footfall', { params: { hours: windowHours } })
      return data as FootfallResp
    },
    enabled: Boolean(occApp),
    retry: 0,
    refetchInterval: 60_000,
  })
  const footfall = footfallQuery.data
  const footfallFor = (key: string) =>
    footfall?.cameras.find((c) => c.camera_id === cameraIdOf(key))

  const statusQuery = useQuery({
    queryKey: ['app-status', occApp?.id],
    queryFn: async () => {
      const { data } = await apiService.getAppStatus(occApp!.id)
      return data as { state?: OccupancyState }
    },
    enabled: Boolean(occApp),
    retry: 0,
    refetchInterval: 5000,
  })
  const state = statusQuery.data?.state

  // The app's zone states are keyed by the platform camera handle
  // ("cam3") — resolve to the operator's camera names, tolerantly.
  const cameraIdOf = (key: string) => {
    const m = /^cam(\d+)$/.exec(key)
    return m ? Number(m[1]) : Number(key)
  }
  const cameraName = (key: string) => {
    const id = cameraIdOf(key)
    return camerasQuery.data?.find((c) => c.id === id)?.name ?? key
  }
  const [heatmapFor, setHeatmapFor] = useState<string | null>(null)
  // The app's config form (zones, entry lines, limits, watch labels)
  // opens HERE, over the live page, so an operator draws a zone and
  // watches the counts move without leaving for the catalog. The same
  // form is still reachable from this page's Configure and the app's own page.
  const [configOpen, setConfigOpen] = useState(false)
  const [reportOpen, setReportOpen] = useState(false)
  const watchLabels: string[] = Array.isArray((occApp?.config as any)?.watch_labels)
    ? (occApp!.config as any).watch_labels.map(String)
    : ['person']

  const maxOccupancy = Number((occApp?.config as any)?.max_occupancy ?? 0) || 0
  const minOccupancy = Number((occApp?.config as any)?.min_occupancy ?? 0) || 0
  const [draftMax, setDraftMax] = useState<string | null>(null)
  const [draftMin, setDraftMin] = useState<string | null>(null)
  // Thresholds are the app's SITE-WIDE config — superuser-only on the
  // server; other users see them, and their own cameras' occupancy.
  const { isAdmin } = usePermissions()
  const canConfigure = isAdmin

  const saveThresholds = useMutation({
    mutationFn: async () => {
      if (!occApp) throw new Error('No enabled occupancy app.')
      const cfg = { ...((occApp.config ?? {}) as Record<string, any>) }
      const nextMax = Number(draftMax ?? maxOccupancy)
      if (!Number.isFinite(nextMax) || nextMax < 1) {
        throw new Error('Max occupancy must be at least 1.')
      }
      cfg.max_occupancy = Math.floor(nextMax)
      const nextMin = Number(draftMin ?? minOccupancy)
      if (Number.isFinite(nextMin) && nextMin > 0) cfg.min_occupancy = Math.floor(nextMin)
      else delete cfg.min_occupancy
      await apiService.updateAppConfig(occApp.id, cfg)
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['apps'] })
      setDraftMax(null)
      setDraftMin(null)
      showSuccess('Thresholds saved — applied live')
    },
    onError: (e) => showError(extractApiError(e, 'Could not save thresholds.')),
  })

  const seriesFor = (key: string) => {
    const m = /^cam(\d+)$/.exec(key)
    const id = m ? Number(m[1]) : Number(key)
    return history?.cameras.find((c) => c.camera_id === id)?.samples ?? []
  }

  const zones = useMemo(
    () => Object.entries(state?.cameras ?? {}).sort(([a], [b]) => a.localeCompare(b)),
    [state]
  )

  // Headline numbers. "Peak" is the highest single-zone count seen in
  // the window (what a fire-code or capacity conversation asks for);
  // capacity is now/limit against the site-wide max, per zone.
  const peakInWindow = useMemo(() => {
    let peak = 0
    for (const c of history?.cameras ?? []) for (const smp of c.samples) if (smp.max > peak) peak = smp.max
    return peak
  }, [history])
  const nowCount = typeof state?.total_people === 'number' ? state.total_people : null
  const zonesOver = typeof state?.zones_over === 'number' ? state.zones_over : null
  const worstPct = useMemo(() => {
    if (maxOccupancy <= 0) return null
    let worst = 0
    for (const [, z] of zones) worst = Math.max(worst, Math.round((Number(z.last_count ?? 0) / maxOccupancy) * 100))
    return worst
  }, [zones, maxOccupancy])
  const capacityState: 'over' | 'near' | 'ok' | null =
    worstPct === null ? null : worstPct > 100 ? 'over' : worstPct >= 80 ? 'near' : 'ok'

  // Setup hint: the app watches `person`; if the operator's cameras are
  // assigned a vehicle skill and no vehicle label is watched, the page
  // would count nothing and the heatmap would be noise — say so up front.
  const vehicleCams = (camerasQuery.data ?? []).filter((c) =>
    (c.assignments ?? []).some((a) => /plate|vehicle|car/i.test(String(a?.skill ?? ''))))
  const watchesVehicles = watchLabels.some((l) => /^(car|truck|bus|motorcycle|vehicle)$/i.test(l))
  const vehicleHint = vehicleCams.length > 0 && !watchesVehicles

  if (!appsQuery.isPending && !occApp) {
    return (
      <section className="space-y-4">
        <PageHeader
          title={t('occupancy.title')}
          description={t('occupancy.description')}
        />
      <AppCamerasCard app={occApp} />
        <EmptyState
          icon={<Users size={28} />}
          title={t('occupancy.noApp')}
          description="Install and enable Occupancy Counting from the App Catalog — it rides the detection stream the platform already produces, so it adds zero inference cost."
        />
      </section>
    )
  }

  return (
    <section className="space-y-4">
      <AppPageHeader
        app={occApp}
        title="Occupancy"
        description="Live head-counts per watched zone — riding the platform's detection stream, zero extra inference. Thresholds apply live."
        actions={
          <div className="flex items-center gap-2">
            <div className="flex border border-[var(--border)] overflow-hidden" role="group" aria-label="Time window">
              {WINDOWS.map((w) => (
                <button
                  key={w.hours}
                  type="button"
                  onClick={() => setWindowHours(w.hours)}
                  className={`px-3 py-1.5 text-sm ${windowHours === w.hours
                    ? 'bg-[var(--accent)] text-white'
                    : 'text-[var(--text-dim)] hover:text-[var(--text)]'}`}
                  aria-pressed={windowHours === w.hours}
                >
                  {w.label}
                </button>
              ))}
            </div>
            {occApp && canConfigure && (
              <Button variant="outline" onClick={() => setConfigOpen(true)}>
                <Settings2 size={14} /> Configure
              </Button>
            )}
            {occApp && (
              <Button variant="outline" onClick={() => setReportOpen(true)}>
                <FileText size={14} /> Report
              </Button>
            )}
            <Button onClick={() => statusQuery.refetch()} disabled={statusQuery.isFetching}>
              <RefreshCw size={14} className={statusQuery.isFetching ? 'animate-spin' : ''} /> Refresh
            </Button>
          </div>
        }
      />

      {/* ── Live tiles ────────────────────────────────────────────── */}
      {vehicleHint && canConfigure && (
        <Card>
          <CardContent className="py-3 text-sm flex flex-wrap items-center gap-2">
            <span>
              {vehicleCams.map((c) => c.name).join(', ')} {vehicleCams.length === 1 ? 'is' : 'are'} assigned a
              vehicle skill, but Occupancy only watches <code>{watchLabels.join(', ')}</code> — it will count
              nothing there.
            </span>
            <Button variant="outline" onClick={() => setConfigOpen(true)}>
              Add car / truck to watch labels
            </Button>
          </CardContent>
        </Card>
      )}
      {!canConfigure && (
        <div className="text-xs text-[var(--text-dim)]">Showing the cameras you have access to.</div>
      )}

      {/* Headline: capacity first — the number an operator acts on. */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <Card>
          <CardContent className="py-3">
            <div className="flex items-baseline gap-2">
              <div className="text-2xl font-semibold" style={{ fontVariantNumeric: 'tabular-nums' }}>
                {nowCount ?? '—'}
              </div>
              {capacityState && (
                <Badge variant={capacityState === 'over' ? 'destructive' : capacityState === 'near' ? 'warning' : 'success'}>
                  {capacityState === 'over' ? 'over limit' : capacityState === 'near' ? `${worstPct}% of limit` : 'within limit'}
                </Badge>
              )}
            </div>
            <div className="text-xs text-[var(--text-dim)]">
              {nowCount === null
                ? (statusQuery.isError ? 'People now — app unreachable' : 'People now — waiting for the app')
                : maxOccupancy > 0 ? `People now · limit ${maxOccupancy} per zone` : 'People now · no limit set'}
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="py-3">
            <div className="text-2xl font-semibold" style={{ fontVariantNumeric: 'tabular-nums' }}>
              {history ? peakInWindow : '—'}
            </div>
            <div className="text-xs text-[var(--text-dim)]">
              {history ? `Peak in a zone (${windowLabel})` : 'Peak — loading'}
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="py-3">
            <div className="text-2xl font-semibold" style={{ fontVariantNumeric: 'tabular-nums' }}>
              {zonesOver ?? '—'}
            </div>
            <div className="text-xs text-[var(--text-dim)]">
              {zonesOver === null ? 'Zones over limit — waiting for the app'
                : maxOccupancy > 0 ? 'Zones over limit' : 'Zones over limit — no limit set'}
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="py-3">
            <div className="text-2xl font-semibold" style={{ fontVariantNumeric: 'tabular-nums' }}>
              {zones.length}
            </div>
            <div className="text-xs text-[var(--text-dim)]">
              {zones.length === 0 ? 'Zones watched — select cameras for Occupancy in the App Catalog' : 'Zones watched'}
            </div>
          </CardContent>
        </Card>
      </div>

      {/* ── Footfall + dwell, last 24 h ───────────────────────────── */}
      {footfall && (footfall.totals.entries > 0 || footfall.totals.exits > 0
        || footfall.totals.dwell_count > 0) && (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
          {[
            { label: `Entered (${windowLabel})`, value: footfall.totals.entries },
            { label: `Exited (${windowLabel})`, value: footfall.totals.exits },
            { label: `Average stay (${windowLabel})`, value: fmtDuration(footfall.totals.dwell_avg_seconds) },
            { label: `Longest stay (${windowLabel})`, value: fmtDuration(footfall.totals.dwell_max_seconds) },
          ].map((t) => (
            <Card key={t.label}>
              <CardContent className="py-3">
                <div className="text-2xl font-semibold" style={{ fontVariantNumeric: 'tabular-nums' }}>{t.value ?? '—'}</div>
                <div className="text-xs text-[var(--text-dim)]">{t.label}</div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      {/* ── Thresholds (applied live) ─────────────────────────────── */}
      {canConfigure && (
      <Card>
        <CardContent className="py-3 flex flex-wrap items-end gap-3">
          <label className="text-xs text-[var(--text-dim)]">
            Max occupancy (alert when over)
            <input
              type="number"
              min={1}
              value={draftMax ?? String(maxOccupancy || '')}
              onChange={(e) => setDraftMax(e.target.value)}
              className="block mt-0.5 py-1.5 px-2 border border-[var(--border)] bg-[var(--bg-2)] text-sm text-[var(--text)] w-40"
            />
          </label>
          <label className="text-xs text-[var(--text-dim)]">
            Min occupancy (0 = off)
            <input
              type="number"
              min={0}
              value={draftMin ?? String(minOccupancy || 0)}
              onChange={(e) => setDraftMin(e.target.value)}
              className="block mt-0.5 py-1.5 px-2 border border-[var(--border)] bg-[var(--bg-2)] text-sm text-[var(--text)] w-40"
            />
          </label>
          <Button
            onClick={() => saveThresholds.mutate()}
            disabled={saveThresholds.isPending || !occApp || (draftMax === null && draftMin === null)}
          >
            Save thresholds
          </Button>
          <span className="text-xs text-[var(--text-dim)] ml-auto">
            Zones, entry lines and watch labels are per camera — use Configure (top right).
          </span>
        </CardContent>
      </Card>
      )}

      {/* ── Busiest hours (7 days of occupancy.changed.v1 samples) ── */}
      {(history?.busiest_hours?.length ?? 0) > 0 && (
        <Card>
          <CardContent className="py-3">
            <div className="text-sm font-medium mb-0.5">Busiest hours</div>
            <div className="text-xs text-[var(--text-dim)] mb-2">
              Average head-count by hour of day, last 7 days — staff the peaks.
            </div>
            <BusiestHoursChart hours={history!.busiest_hours} />
          </CardContent>
        </Card>
      )}

      {/* ── Flow: entries vs exits by hour (24 h) ─────────────────── */}
      {footfall && footfall.cameras.some((c) => c.entries + c.exits > 0) && (
        <Card>
          <CardContent className="py-3">
            <div className="text-sm font-medium mb-0.5">Flow, {WINDOWS.find((w) => w.hours === windowHours)?.label.toLowerCase() ?? windowLabel}</div>
            <div className="text-xs text-[var(--text-dim)] mb-2">
              Entries and exits across every camera with an entry line, by hour.
            </div>
            <FlowChart cameras={footfall.cameras} />
          </CardContent>
        </Card>
      )}

      {/* ── Per-zone live board ───────────────────────────────────── */}
      {statusQuery.isError ? (
        // The app is enabled but core cannot reach its /state: say so,
        // with the reason, instead of an empty board that looks like
        // "nothing is happening".
        <ErrorCard
          title="Occupancy app not reachable"
          message={extractApiError(statusQuery.error, 'Core could not fetch the app\'s live state. Is the occupancy-counting container running and registered?')}
          onRetry={() => statusQuery.refetch()}
        />
      ) : statusQuery.isPending && Boolean(occApp) ? (
        <Skeleton className="h-40" />
      ) : zones.length === 0 ? (
        <EmptyState
          icon={<Users size={28} />}
          title="No zones counting yet"
          description={`The app is watching for: ${watchLabels.join(', ')}. It counts every camera assigned the occupancy skill (whole frame until you draw a zone) — if your cameras show vehicles rather than people, add "car" to the watch labels in Configure.`}
        />
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {zones.map(([key, z]) => {
            const count = Number(z.last_count ?? 0)
            const pct = maxOccupancy > 0
              ? Math.min(100, Math.round((count / maxOccupancy) * 100))
              : 0
            return (
              <Card key={key}>
                <CardContent className="py-4">
                  <div className="flex items-start justify-between">
                    <div>
                      <div className="text-sm font-medium">{cameraName(key)}</div>
                      <div className="text-3xl font-semibold mt-1">
                        {count}
                        {maxOccupancy > 0 && (
                          <span className="text-sm font-normal text-[var(--text-dim)]"> / {maxOccupancy}</span>
                        )}
                      </div>
                    </div>
                    <div className="flex flex-col items-end gap-1">
                      {levelBadge(z.level)}
                      {state?.heatmap_enabled !== false && (
                        <Button
                          variant="ghost"
                          onClick={() => setHeatmapFor(key)}
                          title="Where watched entities stand on this camera — foot-point heatmap"
                        >
                          <Flame size={14} /> Heatmap
                        </Button>
                      )}
                    </div>
                  </div>
                  {maxOccupancy > 0 && (
                    <div className="mt-3 h-1.5 bg-[var(--bg-2)] overflow-hidden">
                      <div
                        className={`h-full rounded ${z.level === 'over'
                          ? 'bg-[var(--danger,#e5484d)]'
                          : pct >= 80 ? 'bg-[var(--warning,#b7791f)]'
                          : 'bg-[var(--success,#46a758)]'}`}
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  )}
                  {(z.has_entry_line || (z.dwell_avg_s ?? null) !== null || (z.inside_now ?? 0) > 0) && (
                    <dl className="mt-3 grid grid-cols-3 gap-2 text-[11px]"
                        style={{ fontVariantNumeric: 'tabular-nums' }}>
                      {z.has_entry_line && (
                        <div>
                          <dt className="text-[var(--text-dim)]">
                            In / out ({windowLabel})
                            {z.entry_direction && z.entry_direction !== 'both' && (
                              <span title="Which crossings count as entries — change it in Configure"> · entries {z.entry_direction === 'a_to_b' ? 'A→B' : 'B→A'}</span>
                            )}
                          </dt>
                          <dd className="font-medium">
                            {footfallFor(key)?.entries ?? z.entries ?? 0} / {footfallFor(key)?.exits ?? z.exits ?? 0}
                          </dd>
                        </div>
                      )}
                      <div>
                        <dt className="text-[var(--text-dim)]">Avg stay ({windowLabel})</dt>
                        <dd className="font-medium">{fmtDuration(footfallFor(key)?.dwell_avg_seconds ?? z.dwell_avg_s)}</dd>
                      </div>
                      <div>
                        <dt className="text-[var(--text-dim)]">Inside now</dt>
                        <dd className="font-medium">
                          {z.inside_now ?? 0}
                          {(z.longest_current_dwell_s ?? 0) >= 60 && (
                            <span className="text-[var(--text-dim)]"> · longest {fmtDuration(z.longest_current_dwell_s)}</span>
                          )}
                        </dd>
                      </div>
                    </dl>
                  )}
                  <OccupancySparkline
                    samples={seriesFor(key)}
                    ceiling={maxOccupancy}
                  />
                </CardContent>
              </Card>
            )
          })}
        </div>
      )}

      {configOpen && occApp && (
        <AppConfigModal
          key={occApp.id}
          app={occApp}
          onClose={() => {
            setConfigOpen(false)
            // A new zone, entry line or watch label changes both the
            // app's config and what the status board reports — refetch
            // each so the page reflects the edit without a reload.
            queryClient.invalidateQueries({ queryKey: ['apps'] })
            queryClient.invalidateQueries({ queryKey: ['app-status', occApp.id] })
          }}
        />
      )}

      {reportOpen && (
        <OccupancyReportOverlay
          cameraName={(id) => cameraName(`cam${id}`)}
          maxOccupancy={maxOccupancy}
          onClose={() => setReportOpen(false)}
        />
      )}

      {heatmapFor !== null && (
        <HeatmapDialog
          cameraId={cameraIdOf(heatmapFor)}
          cameraLabel={cameraName(heatmapFor)}
          watchLabels={watchLabels}
          initialHours={windowHours}
          onClose={() => setHeatmapFor(null)}
        />
      )}
    </section>
  )
}

/** "1m 20s" / "45s" / "2h 05m"; null → '—'. */
function fmtDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return '—'
  const s = Math.round(seconds)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ${String(s % 60).padStart(2, '0')}s`
  const h = Math.floor(m / 60)
  return `${h}h ${String(m % 60).padStart(2, '0')}m`
}

/** Entries (up, accent) and exits (down, muted) per hour, summed
 * across cameras — a mirrored bar pair per hour, one axis, the two
 * series told apart by side AND legend, never colour alone. */
function FlowChart({ cameras }: { cameras: FootfallResp['cameras'] }) {
  const dfmt = useDateFormat()
  const byHour = new Map<string, { entries: number; exits: number }>()
  for (const c of cameras) {
    for (const h of c.hours) {
      const cur = byHour.get(h.t) ?? { entries: 0, exits: 0 }
      cur.entries += h.entries
      cur.exits += h.exits
      byHour.set(h.t, cur)
    }
  }
  const slots = Array.from(byHour.entries())
    .map(([t, v]) => ({ t: new Date(t), ...v }))
    .sort((a, b) => a.t.getTime() - b.t.getTime())
  if (slots.length === 0) return null
  const top = Math.max(1, ...slots.map((sl) => Math.max(sl.entries, sl.exits)))
  const W = 720, H = 120, PAD = 4, LABEL_H = 14, MID = (H - LABEL_H) / 2
  const bw = (W - 2 * PAD) / slots.length
  const scale = (v: number) => (v / top) * (MID - PAD)
  const label = (d: Date) => dfmt.time(d)
  return (
    <div className="overflow-x-auto">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" style={{ minWidth: 480, height: H }}
           role="img" aria-label="Entries above the line and exits below it, per hour">
        <line x1={PAD} x2={W - PAD} y1={MID} y2={MID}
              stroke="var(--border,#333)" strokeWidth="1" />
        {slots.map((sl, i) => {
          const x = PAD + i * bw + 1
          const up = scale(sl.entries)
          const down = scale(sl.exits)
          return (
            <g key={sl.t.toISOString()}>
              {up > 0 && (
                <rect x={x} y={MID - up} width={Math.max(1, bw - 2)} height={up} rx="3"
                      fill="var(--accent,#3b82f6)" fillOpacity="0.85" />
              )}
              {down > 0 && (
                <rect x={x} y={MID + 1} width={Math.max(1, bw - 2)} height={down} rx="3"
                      fill="var(--text-dim,#6b7280)" fillOpacity="0.55" />
              )}
              <rect x={x} y={0} width={bw} height={H - LABEL_H} fill="transparent">
                <title>{`${label(sl.t)} · in ${sl.entries} · out ${sl.exits}`}</title>
              </rect>
              {(i % Math.max(1, Math.round(slots.length / 6)) === 0) && (
                <text x={x + bw / 2} y={H - 3} textAnchor="middle" fontSize="9"
                      fill="var(--text-dim,#6b7280)">{label(sl.t)}</text>
              )}
            </g>
          )
        })}
      </svg>
      <div className="flex gap-4 text-[10px] text-[var(--text-dim)] mt-1">
        <span className="inline-flex items-center gap-1">
          <span className="inline-block h-2 w-3" style={{ background: 'var(--accent,#3b82f6)' }} /> entries (above)
        </span>
        <span className="inline-flex items-center gap-1">
          <span className="inline-block h-2 w-3" style={{ background: 'var(--text-dim,#6b7280)', opacity: 0.55 }} /> exits (below)
        </span>
      </div>
    </div>
  )
}

// ── The period report (printable) ───────────────────────────────────
// Same shape as the vehicle movement report: a white sheet in an
// overlay, a period picker and a print button on screen only, and a
// print stylesheet that hides everything else. The browser's print
// dialog is the PDF exporter — no server-side renderer to maintain.

const REPORT_PERIODS: { label: string; days: number }[] = [
  { label: 'Last 7 days', days: 7 },
  { label: 'Last 14 days', days: 14 },
  { label: 'Last 30 days', days: 30 },
]

/* eslint-disable no-restricted-syntax -- a paper print sheet: black on white in every theme */
function OccupancyReportOverlay({
  cameraName, maxOccupancy, onClose,
}: {
  cameraName: (id: number) => string
  maxOccupancy: number
  onClose: () => void
}) {
  const dfmt = useDateFormat()
  const [days, setDays] = useState(7)
  const reportQuery = useQuery({
    queryKey: ['occupancy-report', days],
    queryFn: async () => {
      // JS reports minutes WEST of UTC; the API wants east.
      const tz_offset_minutes = -new Date().getTimezoneOffset()
      const { data } = await api.get('/api/v1/occupancy/report', { params: { days, tz_offset_minutes } })
      return data as OccupancyReport
    },
    retry: 0,
    staleTime: 60_000,
  })
  const report = reportQuery.data
  const dt = (v: string | null | undefined) =>
    v ? dfmt.dateTime(v, {
      day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit',
    }) : '—'
  const dateOnly = (v: string) => dfmt.date(v, {
    day: '2-digit', month: 'short',
  })
  const hourLabel = (h: number) => `${String(h).padStart(2, '0')}:00–${String((h + 1) % 24).padStart(2, '0')}:00`
  const num = { fontVariantNumeric: 'tabular-nums' } as const
  const dailyTop = Math.max(1, ...(report?.daily ?? []).map((d) => Math.max(d.entries, d.exits)))

  return (
    <div className="fixed inset-0 z-50 bg-black/50 overflow-y-auto print:overflow-visible">
      <style>{`
        @media print {
          body * { visibility: hidden !important; }
          .print-report, .print-report * { visibility: visible !important; }
          .print-report { position: absolute !important; inset: 0 !important;
            margin: 0 !important; box-shadow: none !important;
            border-radius: 0 !important; }
          .no-print { display: none !important; }
        }
      `}</style>
      <div className="print-report bg-white text-neutral-900 max-w-3xl mx-auto my-6 rounded-lg shadow-xl p-8 print:p-0">
        <div className="no-print flex items-center gap-2 mb-6 pb-4 border-b border-neutral-200">
          <select
            value={days}
            onChange={(e) => setDays(Number(e.target.value))}
            className="py-1.5 px-2 rounded border border-neutral-300 bg-white text-sm"
          >
            {REPORT_PERIODS.map((p) => (
              <option key={p.days} value={p.days}>{p.label}</option>
            ))}
          </select>
          <Button onClick={() => window.print()} disabled={!report}>
            <FileText size={14} /> Print / Save as PDF
          </Button>
          <button
            className="ml-auto text-neutral-500 hover:text-neutral-900 text-sm"
            onClick={onClose}
          >
            ✕ Close
          </button>
        </div>

        {reportQuery.isPending ? (
          <Skeleton className="h-64" />
        ) : reportQuery.isError ? (
          <div className="text-sm text-neutral-500">
            {extractApiError(reportQuery.error, 'Could not build the report.')}
          </div>
        ) : report && (
          <div className="text-sm leading-relaxed">
            <div className="mb-6">
              <div className="text-2xl font-semibold">Occupancy Report</div>
              <div className="text-neutral-500">
                {dateOnly(report.start)} – {dateOnly(report.end)} ({report.days} days) · generated {dfmt.date(report.generated_at)} · OpenNVR
              </div>
            </div>

            {report.cameras.length === 0 ? (
              <div className="text-neutral-500">No occupancy history in this period.</div>
            ) : (
              <>
                <div className="grid grid-cols-4 gap-3 mb-6">
                  {[
                    ['Peak occupancy', report.totals.peak_occupancy,
                      report.totals.peak_camera_id != null
                        ? `${cameraName(report.totals.peak_camera_id)} · ${dt(report.totals.peak_at)}` : ''],
                    ['Entries', report.totals.entries, `${report.totals.exits} exits`],
                    ['Average stay', fmtDuration(report.totals.dwell_avg_seconds),
                      `${report.totals.dwell_count} stays`],
                    ['Longest stay', fmtDuration(report.totals.dwell_max_seconds), ''],
                  ].map(([label, value, note]) => (
                    <div key={String(label)} className="border border-neutral-200 rounded p-3">
                      <div className="text-xl font-semibold" style={num}>{value}</div>
                      <div className="text-xs text-neutral-500">{label}</div>
                      {note ? <div className="text-[11px] text-neutral-400 mt-0.5">{note}</div> : null}
                    </div>
                  ))}
                </div>
                {maxOccupancy > 0 && (
                  <div className="mb-6 text-neutral-600">
                    Configured limit {maxOccupancy}; the limit was exceeded {report.totals.over_transitions} time{report.totals.over_transitions === 1 ? '' : 's'} in the period.
                  </div>
                )}

                {report.daily.length > 0 && (
                  <div className="mb-6">
                    <div className="font-medium mb-1">Footfall by day</div>
                    <table className="w-full text-xs border-collapse">
                      <thead>
                        <tr className="text-left text-neutral-500 border-b border-neutral-200">
                          <th className="py-1 pr-2">Day</th>
                          <th className="py-1 pr-2 text-right">Entries</th>
                          <th className="py-1 pr-2 text-right">Exits</th>
                          <th className="py-1 w-1/2"></th>
                        </tr>
                      </thead>
                      <tbody>
                        {report.daily.map((d) => (
                          <tr key={d.day} className="border-b border-neutral-100">
                            <td className="py-1 pr-2">{dfmt.date(d.day + 'T12:00:00', { weekday: 'short', day: '2-digit', month: 'short' })}</td>
                            <td className="py-1 pr-2 text-right" style={num}>{d.entries}</td>
                            <td className="py-1 pr-2 text-right" style={num}>{d.exits}</td>
                            <td className="py-1">
                              <div className="h-2 bg-neutral-100 rounded overflow-hidden">
                                <div className="h-full bg-neutral-700 rounded" style={{ width: `${(d.entries / dailyTop) * 100}%` }} />
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                <div className="font-medium mb-1">Per camera</div>
                <table className="w-full text-xs border-collapse">
                  <thead>
                    <tr className="text-left text-neutral-500 border-b border-neutral-200">
                      <th className="py-1 pr-2">Camera</th>
                      <th className="py-1 pr-2 text-right">Avg</th>
                      <th className="py-1 pr-2 text-right">Peak</th>
                      <th className="py-1 pr-2">Peak at</th>
                      <th className="py-1 pr-2">Busiest hour</th>
                      <th className="py-1 pr-2 text-right">In</th>
                      <th className="py-1 pr-2 text-right">Out</th>
                      <th className="py-1 pr-2 text-right">Avg stay</th>
                      <th className="py-1 text-right">Longest</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.cameras.map((c) => (
                      <tr key={c.camera_id} className="border-b border-neutral-100">
                        <td className="py-1 pr-2">{cameraName(c.camera_id)}</td>
                        <td className="py-1 pr-2 text-right" style={num}>{c.avg_occupancy ?? '—'}</td>
                        <td className="py-1 pr-2 text-right" style={num}>{c.peak_occupancy}</td>
                        <td className="py-1 pr-2">{dt(c.peak_at)}</td>
                        <td className="py-1 pr-2">
                          {c.busiest_hour ? `${hourLabel(c.busiest_hour.hour)} (avg ${c.busiest_hour.avg})` : '—'}
                        </td>
                        <td className="py-1 pr-2 text-right" style={num}>{c.entries}</td>
                        <td className="py-1 pr-2 text-right" style={num}>{c.exits}</td>
                        <td className="py-1 pr-2 text-right" style={num}>{fmtDuration(c.dwell_avg_seconds)}</td>
                        <td className="py-1 text-right" style={num}>{fmtDuration(c.dwell_max_seconds)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div className="mt-6 text-[11px] text-neutral-400">
                  Occupancy is sampled on change from the app's zone counts; footfall counts crossings of each camera's entry line (in = a→b); stays are timed per tracked visitor inside the zone. Busiest hour and days are in this browser's local time.
                </div>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

// ── Spatial heatmap ─────────────────────────────────────────────────
// Sequential magnitude → ONE hue, light→dark, painted over a still of
// the camera so the operator reads the scene, not a grid. The grid is
// unit-space (the app bins normalised boxes), so it lines up with any
// still regardless of resolution. Colour carries magnitude only; the
// legend and the stats line carry the numbers.

const HEAT_RANGES: { label: string; hours: number }[] = [
  { label: 'Last hour', hours: 1 },
  { label: 'Today', hours: 24 },
  { label: '7 days', hours: 24 * 7 },
]

/** The page's time windows (history is capped at 7 days server-side). */
const WINDOWS: { label: string; short: string; hours: number }[] = [
  { label: 'Last hour', short: '1 h', hours: 1 },
  { label: 'Today', short: '24 h', hours: 24 },
  { label: '7 days', short: '7 d', hours: 24 * 7 },
]

/** One hue (the app accent, blue) from light+transparent to dark+opaque.
 *  Alpha starts at ZERO: a cell that saw one stray detection in a day
 *  must fade into the still, not sit on it as a square. */
function heatColor(t: number): [number, number, number, number] {
  const lo = [147, 197, 253]   // light blue
  const hi = [30, 64, 175]     // deep blue
  const k = Math.max(0, Math.min(1, t))
  return [
    Math.round(lo[0] + (hi[0] - lo[0]) * k),
    Math.round(lo[1] + (hi[1] - lo[1]) * k),
    Math.round(lo[2] + (hi[2] - lo[2]) * k),
    Math.round(255 * 0.85 * k),
  ]
}

/** Separable 5-tap Gaussian over the grid, edge-clamped. Turns a bin
 *  count field into a density field: neighbouring hits reinforce into
 *  a warm area, an isolated hit spreads thin and disappears. Cheap —
 *  the grid is 48×27 — and independent of canvas ``filter`` support. */
export function blurGrid(cells: number[], cols: number, rows: number, passes = 1): number[] {
  const k = [1, 4, 6, 4, 1]
  const norm = 16
  let src = cells.map((v) => (v > 0 ? v : 0))
  for (let p = 0; p < passes; p++) {
    const tmp = new Array<number>(cols * rows).fill(0)
    for (let y = 0; y < rows; y++) {
      for (let x = 0; x < cols; x++) {
        let acc = 0
        for (let d = -2; d <= 2; d++) {
          const xx = Math.min(cols - 1, Math.max(0, x + d))
          acc += src[y * cols + xx] * k[d + 2]
        }
        tmp[y * cols + x] = acc / norm
      }
    }
    const out = new Array<number>(cols * rows).fill(0)
    for (let y = 0; y < rows; y++) {
      for (let x = 0; x < cols; x++) {
        let acc = 0
        for (let d = -2; d <= 2; d++) {
          const yy = Math.min(rows - 1, Math.max(0, y + d))
          acc += tmp[yy * cols + x] * k[d + 2]
        }
        out[y * cols + x] = acc / norm
      }
    }
    src = out
  }
  return src
}

function useCameraStill(cameraId: number) {
  const query = useQuery({
    queryKey: ['camera-snapshot', cameraId],
    // The Blob, not an object URL — the same key the zone editors use,
    // and a cached URL is revoked by whichever component closes first,
    // leaving the next one a broken image. Each caller mints its own.
    queryFn: async () => {
      const { data } = await apiService.getCameraSnapshot(cameraId)
      return data as Blob
    },
    retry: 0,
    staleTime: 30_000,
  })
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    const blob = query.data
    if (!blob) { setUrl(null); return }
    const next = URL.createObjectURL(blob)
    setUrl(next)
    return () => URL.revokeObjectURL(next)
  }, [query.data])
  return { data: url, isPending: query.isPending }
}

/* eslint-enable no-restricted-syntax */

function HeatmapCanvas({ heat }: { heat: HeatmapResp }) {
  const ref = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const canvas = ref.current
    if (!canvas || !heat.cols || !heat.rows) return
    const { cols, rows } = heat
    // Density, not raw bins: blur first so a stray single detection
    // (a false positive on the grass, one pedestrian walking through)
    // spreads thin and fades, while real dwell areas reinforce.
    const field = blurGrid(heat.cells ?? [], cols, rows)
    // Square-root scaling against the BLURRED peak: a hot corner (a
    // queue, a doorway) would otherwise crush every walkway into the
    // lightest step.
    const peak = field.reduce((m, v) => (v > m ? v : m), 0)
    const top = Math.sqrt(Math.max(peak, 1e-6))
    const small = document.createElement('canvas')
    small.width = cols
    small.height = rows
    const sctx = small.getContext('2d')!
    const img = sctx.createImageData(cols, rows)
    for (let i = 0; i < cols * rows; i++) {
      const v = field[i] ?? 0
      if (v <= 0) continue
      const [r, g, b, a] = heatColor(Math.sqrt(v) / top)
      if (a < 8) continue                    // below what the eye reads
      img.data[i * 4] = r
      img.data[i * 4 + 1] = g
      img.data[i * 4 + 2] = b
      img.data[i * 4 + 3] = a
    }
    sctx.putImageData(img, 0, 0)
    // Two smoothed upscales blur cell edges into a continuous field.
    const mid = document.createElement('canvas')
    mid.width = cols * 4
    mid.height = rows * 4
    const mctx = mid.getContext('2d')!
    mctx.imageSmoothingEnabled = true
    mctx.drawImage(small, 0, 0, mid.width, mid.height)
    const ctx = canvas.getContext('2d')!
    canvas.width = cols * 20
    canvas.height = rows * 20
    ctx.imageSmoothingEnabled = true
    ctx.imageSmoothingQuality = 'high'
    ctx.clearRect(0, 0, canvas.width, canvas.height)
    ctx.drawImage(mid, 0, 0, canvas.width, canvas.height)
  }, [heat])
  return (
    <canvas
      ref={ref}
      className="absolute inset-0 h-full w-full pointer-events-none"
      aria-hidden="true"
    />
  )
}

function HeatmapDialog({
  cameraId, cameraLabel, watchLabels, initialHours = 24, onClose,
}: {
  cameraId: number
  cameraLabel: string
  watchLabels: string[]
  initialHours?: number
  onClose: () => void
}) {
  const dfmt = useDateFormat()
  const [hours, setHours] = useState(initialHours)
  const heatQuery = useQuery({
    queryKey: ['occupancy-heatmap', cameraId, hours],
    queryFn: async () => {
      const { data } = await api.get('/api/v1/occupancy/heatmap', {
        params: { camera_id: cameraId, hours },
      })
      return data as HeatmapResp
    },
    retry: 0,
    refetchInterval: 60_000,
  })
  const still = useCameraStill(cameraId)
  const heat = heatQuery.data
  const hasHeat = !!heat && heat.max > 0
  const perFrame = heat && heat.frames > 0 ? (heat.max / heat.frames) : 0
  return (
    <Modal
      open
      onClose={onClose}
      title={`Heatmap — ${cameraLabel}`}
      widthClassName="w-full max-w-[960px] mx-4"
    >
      <div className="flex flex-wrap items-center gap-2 mb-3">
        {HEAT_RANGES.map((r) => (
          <Button
            key={r.hours}
            variant={r.hours === hours ? 'primary' : 'outline'}
            onClick={() => setHours(r.hours)}
          >
            {r.label}
          </Button>
        ))}
        <span className="text-xs text-[var(--text-dim)] ml-auto">
          Where {watchLabels.join(' / ')} stood (foot point), summed over the window.
        </span>
      </div>

      <div className="relative border border-[var(--border)] bg-black overflow-hidden aspect-[16/9] max-h-[calc(85vh_-_200px)]">
        {still.data ? (
          <img
            src={still.data}
            alt={`current view of ${cameraLabel}`}
            className="absolute inset-0 h-full w-full object-fill opacity-90"
          />
        ) : (
          <div className="absolute inset-0 grid place-items-center text-xs text-[var(--text-dim)]">
            {still.isPending ? 'Fetching a still of the camera…' : 'No camera still available — heat is drawn on a blank frame.'}
          </div>
        )}
        {hasHeat && <HeatmapCanvas heat={heat!} />}
        {heatQuery.isPending && (
          <div className="absolute inset-0 grid place-items-center text-xs text-white/80 bg-black/30">
            Loading heat…
          </div>
        )}
        {!heatQuery.isPending && !hasHeat && (
          <div className="absolute inset-x-0 bottom-0 px-3 py-2 text-xs text-white/85 bg-black/60">
            No heat in this window yet — the app ships its grid about once a minute while it sees {watchLabels.join(' / ')}.
          </div>
        )}
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-3 text-[11px] text-[var(--text-dim)]"
           style={{ fontVariantNumeric: 'tabular-nums' }}>
        <span className="inline-flex items-center gap-1.5">
          quiet
          <span
            className="inline-block h-2.5 w-28"
            style={{ background: 'linear-gradient(90deg, rgba(147,197,253,0.25), rgba(30,64,175,0.9))' }}
            aria-hidden="true"
          />
          busy
        </span>
        {heat && hasHeat && (
          <>
            <span>· peak cell {heat.max} hits{perFrame > 0 ? ` (${perFrame.toFixed(2)}/frame)` : ''}</span>
            <span>· {heat.frames} frames over {heat.hours_covered} h</span>
            {heat.updated_at && (
              <span>· updated {dfmt.time(heat.updated_at)}</span>
            )}
          </>
        )}
        {heatQuery.isError && (
          <span className="text-[var(--danger)]">{extractApiError(heatQuery.error, 'Could not load the heatmap.')}</span>
        )}
      </div>
    </Modal>
  )
}

// ── Charts ──────────────────────────────────────────────────────────
// Single-series marks styled to the dataviz method: 2px line, soft
// area fill, emphasized endpoint, recessive dashed ceiling gridline,
// text in text tokens (never the series color), tabular numerals,
// native hover titles per sample. One hue (the app accent) — identity
// is carried by the card, so no legend is needed.

/** 24h trend inside a zone card. */
function OccupancySparkline({
  samples,
  ceiling,
}: {
  samples: { t: string; avg: number; max: number }[]
  ceiling: number
}) {
  const dfmt = useDateFormat()
  if (samples.length < 2) {
    return (
      <div className="mt-2 text-[11px] text-[var(--text-dim)]">
        Trend appears as history accrues.
      </div>
    )
  }
  const W = 220, H = 44, PAD = 3
  const t0 = new Date(samples[0].t).getTime()
  const t1 = new Date(samples[samples.length - 1].t).getTime()
  const span = Math.max(1, t1 - t0)
  const top = Math.max(ceiling, ...samples.map((s) => s.max), 1)
  const x = (t: string) => PAD + ((new Date(t).getTime() - t0) / span) * (W - 2 * PAD)
  const y = (v: number) => H - PAD - (v / top) * (H - 2 * PAD)
  const line = samples.map((s, i) => `${i ? 'L' : 'M'}${x(s.t).toFixed(1)},${y(s.avg).toFixed(1)}`).join(' ')
  const area = `${line} L${x(samples[samples.length - 1].t).toFixed(1)},${H - PAD} L${x(samples[0].t).toFixed(1)},${H - PAD} Z`
  const last = samples[samples.length - 1]
  return (
    <div className="mt-2">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" style={{ height: H }} role="img"
           aria-label={`Occupancy over the last 24 hours, currently ${last.avg}`}>
        {ceiling > 0 && (
          <line x1={PAD} x2={W - PAD} y1={y(ceiling)} y2={y(ceiling)}
                stroke="var(--danger,#e5484d)" strokeOpacity="0.35"
                strokeWidth="1" strokeDasharray="3 3" />
        )}
        <path d={area} fill="var(--accent,#3b82f6)" fillOpacity="0.14" />
        <path d={line} fill="none" stroke="var(--accent,#3b82f6)" strokeWidth="2"
              strokeLinejoin="round" strokeLinecap="round" />
        {samples.map((sm) => (
          <circle key={sm.t} cx={x(sm.t)} cy={y(sm.avg)} r="5"
                  fill="transparent">
            <title>{`${dfmt.time(sm.t)} · avg ${sm.avg} · peak ${sm.max}`}</title>
          </circle>
        ))}
        <circle cx={x(last.t)} cy={y(last.avg)} r="3.5"
                fill="var(--accent,#3b82f6)" stroke="var(--bg-1,#fff)" strokeWidth="2" />
      </svg>
      <div className="flex justify-between text-[10px] text-[var(--text-dim)]" style={{ fontVariantNumeric: 'tabular-nums' }}>
        <span>24h ago</span>
        <span>avg {last.avg} now</span>
      </div>
    </div>
  )
}

/** Average head-count by hour of day (7d) — one sequential hue, the
 * peak bar direct-labeled, everything else on hover. */
function BusiestHoursChart({ hours }: { hours: { hour: number; avg: number }[] }) {
  const byHour = new Map(hours.map((h) => [h.hour, h.avg]))
  const slots = Array.from({ length: 24 }, (_, h) => ({ hour: h, avg: byHour.get(h) ?? 0 }))
  const top = Math.max(...slots.map((s) => s.avg), 1)
  const peak = slots.reduce((a, b) => (b.avg > a.avg ? b : a))
  const W = 720, H = 96, PAD = 4, LABEL_H = 14
  const bw = (W - 2 * PAD) / 24
  const y = (v: number) => (H - LABEL_H - PAD) * (1 - v / top) + PAD
  const fmtHour = (h: number) => `${String(h).padStart(2, '0')}:00`
  return (
    <div className="overflow-x-auto">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" style={{ minWidth: 480, height: H }}
           role="img" aria-label={`Busiest hour is ${fmtHour(peak.hour)} with an average of ${peak.avg}`}>
        {slots.map((sl) => {
          const barTop = y(sl.avg)
          const barH = Math.max(H - LABEL_H - PAD - barTop, sl.avg > 0 ? 2 : 0)
          const isPeak = sl.hour === peak.hour && sl.avg > 0
          return (
            <g key={sl.hour}>
              {barH > 0 && (
                <rect
                  x={PAD + sl.hour * bw + 1}
                  y={barTop}
                  width={bw - 2}
                  height={barH}
                  rx="3"
                  fill="var(--accent,#3b82f6)"
                  fillOpacity={isPeak ? 1 : 0.55}
                />
              )}
              <rect x={PAD + sl.hour * bw} y={0} width={bw} height={H - LABEL_H}
                    fill="transparent">
                <title>{`${fmtHour(sl.hour)} · avg ${sl.avg}`}</title>
              </rect>
              {isPeak && (
                <text x={PAD + sl.hour * bw + bw / 2} y={Math.max(barTop - 4, 10)}
                      textAnchor="middle" fontSize="10"
                      style={{ fontVariantNumeric: 'tabular-nums' }}
                      fill="var(--text,#1a1a1a)">{sl.avg}</text>
              )}
              {sl.hour % 6 === 0 && (
                <text x={PAD + sl.hour * bw + bw / 2} y={H - 3}
                      textAnchor="middle" fontSize="9"
                      fill="var(--text-dim,#6b7280)">{fmtHour(sl.hour)}</text>
              )}
            </g>
          )
        })}
      </svg>
    </div>
  )
}
