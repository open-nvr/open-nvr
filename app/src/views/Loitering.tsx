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

// Loitering — the first-class page for the loitering-detection app.
// Who is dwelling in a zone right now and how close they are to the
// threshold, each camera's stays / alerts / longest / average today with
// a 24-hour strip and a dwell-length histogram, the last week from the
// platform's footfall history (dwell fields), the recent stays, and the
// app's alarms with their snapshots. The app's live state is read from
// its /state; a dweller can be dismissed through its `dismiss` action.

import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle, Download, Hourglass, MapPin, Moon, PenLine, RefreshCw, Timer, UserCheck, Users,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { apiService } from '../lib/apiService'
import { rich, useTranslation, useDateFormat, type DateFormatters, type Translate } from '../i18n'
import { detectionLabel } from '../lib/detectionLabels'
import {
  Badge, Button, Card, CardContent, CardHeader, CardTitle,
  EmptyState, PageHeader, Skeleton,
} from '../components/ui'
import {
  AlarmsFilters, AlarmsSelectionBar, AlarmsTable,
} from '../components/alarms/AlarmsTable'
import { Pagination } from '../components/ui/Pagination'
import { usePagination } from '../hooks/usePagination'
import { useRowSelection } from '../hooks/useRowSelection'
import { useAckAlarms, useAlarmsList } from '../components/alarms/useAlarmsList'
import type { RegisteredApp } from './AppCatalog'
import { AppCamerasCard } from './apps/AppCamerasCard'
import { AppQueryError } from './apps/AppQueryError'
import { AppPageHeader, AppConfigureButton } from './apps/AppSetup'

export const LOITERING_CAPABILITY = 'loitering'
const SOURCE = 'loitering-detection'

export function findLoiteringApp(apps: RegisteredApp[] | undefined): RegisteredApp | null {
  return (
    (apps ?? []).find(
      (a) => a.enabled && ((a.manifest as any)?.provides ?? []).includes(LOITERING_CAPABILITY)
    ) ?? null
  )
}

type Bucket = { t: number; stays: number; alerts: number }
type CameraRow = {
  camera: string
  zone: string
  drawn: boolean
  dwelling: number
  stays_today: number
  alerts_today: number
  longest_s: number
  avg_s: number
  histogram: { bucket: string; n: number }[]
  total: number
  last?: number | null
}
type Dweller = {
  camera: string
  label: string
  track: string
  dwell_s: number
  stage: 'watching' | 'alerted' | 'escalated' | 'dismissed' | string
  progress: number
}
type Recent = {
  time: number
  message?: string
  level?: string
  camera?: string
  label?: string
  track?: string
  dwell_s?: number
  stage?: string
}
type LoiteringState = {
  dwelling_now?: number
  today?: { stays: number; alerts: number; longest_s: number; since?: string }
  threshold_seconds?: number
  threshold_now?: number
  alerts_active_now?: boolean
  after_hours?: boolean
  escalate_after_seconds?: number
  group_size?: number
  per_camera?: CameraRow[]
  dwelling?: Dweller[]
  hourly?: Record<string, Bucket[]>
  needs_zone?: string[]
  recent?: Recent[]
}
type FootfallResp = {
  hours: number
  cameras: {
    camera_id: number
    dwell_count: number
    dwell_seconds: number
    dwell_max_seconds: number
    dwell_avg_seconds: number | null
    hours: { t: string; dwell_count?: number; dwell_max_seconds?: number; dwell_avg_seconds: number | null }[]
  }[]
}
type Camera = { id: number; name: string }

function idFromHandle(handle: string): number | null {
  const m = /^cam-?(\d+)$/.exec(handle)
  return m ? Number(m[1]) : null
}

function ago(ts: number | null | undefined, t: Translate): string {
  if (!ts) return '—'
  const age = Math.max(0, Date.now() / 1000 - ts)
  if (age < 60) return t('loitering.agoJustNow')
  if (age < 3600) return t('loitering.agoMinutes', { n: Math.floor(age / 60) })
  if (age < 86400) return t('loitering.agoHours', { n: Math.floor(age / 3600) })
  return t('loitering.agoDays', { n: Math.floor(age / 86400) })
}

/** 75 → "1:15", 12 → "12s", 0 → "0s". */
function mmss(s: number | null | undefined): string {
  const v = Math.max(0, Math.floor(s ?? 0))
  if (v < 60) return `${v}s`
  return `${Math.floor(v / 60)}:${String(v % 60).padStart(2, '0')}`
}

const csvCell = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`

const STAGE_TONE: Record<string, { variant: 'destructive' | 'warning' | 'neutral' | 'success' | 'info'; text: string }> = {
  watching: { variant: 'info', text: 'loitering.stageWatching' },
  alerted: { variant: 'destructive', text: 'loitering.stageAlerted' },
  escalated: { variant: 'destructive', text: 'loitering.stageEscalated' },
  dismissed: { variant: 'success', text: 'loitering.stageDismissed' },
}

/* ----------------------------- Page ----------------------------- */

export function Loitering() {
  const { t } = useTranslation()
  // Counts in the operator's chosen locale, not the browser's.
  const { number: num } = useDateFormat()
  const qc = useQueryClient()
  const [windowDays, setWindowDays] = useState<1 | 7>(1)

  const appsQuery = useQuery({
    queryKey: ['apps'],
    queryFn: async () => {
      const { data } = await apiService.getApps()
      return (Array.isArray(data) ? data : []) as RegisteredApp[]
    },
    retry: 0,
  })
  const app = findLoiteringApp(appsQuery.data)

  const statusQuery = useQuery({
    queryKey: ['app-status', app?.id],
    queryFn: async () => {
      const { data } = await apiService.getAppStatus(app!.id)
      return data as { state?: LoiteringState }
    },
    enabled: Boolean(app),
    retry: 0,
    refetchInterval: 3000,
  })
  const state: LoiteringState = statusQuery.data?.state ?? {}

  const camerasQuery = useQuery({
    queryKey: ['cameras'],
    queryFn: async () => {
      const { data } = await apiService.getCameras()
      const list = Array.isArray(data) ? data : (data as any)?.cameras
      return (Array.isArray(list) ? list : []) as Camera[]
    },
    enabled: Boolean(app),
    retry: 0,
  })
  const cameraName = (handle: string) => {
    const id = idFromHandle(handle)
    return camerasQuery.data?.find((c) => c.id === id)?.name ?? handle
  }

  // Last 7 days of finished stays from the platform's footfall history —
  // the dwell fields this app publishes, summed per camera-hour by core.
  const historyQuery = useQuery({
    queryKey: ['loitering-dwell', 168],
    queryFn: async () => {
      const { data } = await api.get('/api/v1/occupancy/footfall', { params: { hours: 168 } })
      return data as FootfallResp
    },
    enabled: Boolean(app),
    retry: 0,
    refetchInterval: 60_000,
  })

  const dismiss = useMutation({
    mutationFn: async (d: Dweller) =>
      apiService.invokeAppAction(app!.id, 'dismiss', { camera: d.camera, track: d.track }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['app-status', app?.id] }),
  })

  const rows = state.per_camera ?? []
  const dwelling = [...(state.dwelling ?? [])].sort((a, b) => b.dwell_s - a.dwell_s)
  const recent = [...(state.recent ?? [])].reverse().slice(0, 20)
  const needsZone = state.needs_zone ?? []
  const threshold = state.threshold_now ?? state.threshold_seconds ?? 60

  // Per camera, the series the strip shows for the chosen window.
  const seriesFor = (handle: string): Bucket[] => {
    if (windowDays === 1) return state.hourly?.[handle] ?? []
    const id = idFromHandle(handle)
    const cam = historyQuery.data?.cameras.find((c) => c.camera_id === id)
    const byDay = new Map<string, Bucket>()
    for (const h of cam?.hours ?? []) {
      const key = new Date(h.t).toISOString().slice(0, 10)
      const cur = byDay.get(key) ?? { t: new Date(key).getTime() / 1000, stays: 0, alerts: 0 }
      cur.stays += h.dwell_count ?? 0
      byDay.set(key, cur)
    }
    return Array.from(byDay.values()).sort((a, b) => a.t - b.t)
  }

  const week = useMemo(() => {
    const cams = historyQuery.data?.cameras ?? []
    const stays = cams.reduce((s, c) => s + (c.dwell_count ?? 0), 0)
    const seconds = cams.reduce((s, c) => s + (c.dwell_seconds ?? 0), 0)
    const longest = cams.reduce((m, c) => Math.max(m, c.dwell_max_seconds ?? 0), 0)
    return { stays, avg: stays ? seconds / stays : 0, longest }
  }, [historyQuery.data])

  const exportCsv = () => {
    const lines = [['camera', 'hour', 'stays', 'avg_dwell_s', 'longest_s'].map(csvCell).join(',')]
    for (const cam of historyQuery.data?.cameras ?? []) {
      const handle = `cam${cam.camera_id}`
      for (const h of cam.hours) {
        lines.push([cameraName(handle), h.t, h.dwell_count ?? 0, h.dwell_avg_seconds ?? '', h.dwell_max_seconds ?? ''].map(csvCell).join(','))
      }
    }
    const blob = new Blob([lines.join('\n')], { type: 'text/csv' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url; a.download = `loitering-7d-${new Date().toISOString().slice(0, 10)}.csv`
    a.click()
    URL.revokeObjectURL(url)
  }

  // The same filter bar, paging and row selection as Alerts & Incidents,
  // scoped to this app's alarms.
  const [onlyUnacked, setOnlyUnacked] = useState(false)
  const [severityFilter, setSeverityFilter] = useState<string | null>(null)
  const [typeFilter, setTypeFilter] = useState<string | null>(null)
  const [cameraFilter, setCameraFilter] = useState<number | null>(null)
  const pager = usePagination(25, 'loitering-alarms')
  const alarms = useAlarmsList({
    queryKeyPrefix: 'loitering-alarms', sourceName: SOURCE,
    unacked: onlyUnacked, severity: severityFilter,
    alertType: typeFilter, cameraId: cameraFilter,
    page: pager.page, pageSize: pager.pageSize, skip: pager.skip,
  })
  const sel = useRowSelection<number>({
    unacked: onlyUnacked, severity: severityFilter,
    alertType: typeFilter, camera: cameraFilter,
    page: pager.page, size: pager.pageSize,
  })
  const ack = useAckAlarms(() => {
    sel.clear()
    // 'loitering-alarms' is not among the keys an ack invalidates.
    alarms.refetch()
    if (alarms.rows.length <= 1 && pager.page > 1) pager.setPage(pager.page - 1)
  })
  const alarmRows = alarms.rows.filter((a) => a.source_name === SOURCE)
  // The ack endpoint understands source_name and severity only.
  const ackCanMatchFilter = typeFilter === null && cameraFilter === null
  const alarmTypes = ((app?.manifest as { emits?: unknown[] } | null | undefined)?.emits ?? [])
    .map((e) => (typeof e === 'string' ? e : (e as { name?: string })?.name))
    .filter((n): n is string => !!n)
  const alarmCameras = (camerasQuery.data ?? []).filter((c) =>
    rows.some((r) => idFromHandle(r.camera) === c.id))
  const firstPage = (f: () => void) => { f(); pager.setPage(1) }

  if (appsQuery.isError) {
    return (
      <section className="space-y-4">
        <PageHeader title={t('loitering.title')} description={t('loitering.description')} />
        <AppQueryError kind="apps" error={appsQuery.error} onRetry={() => appsQuery.refetch()} />
      </section>
    )
  }

  if (!appsQuery.isPending && !app) {
    return (
      <section className="space-y-4">
        <PageHeader title={t('loitering.title')} description={t('loitering.description')} />
        <EmptyState
          icon={<Hourglass size={28} />}
          title={t('loitering.noApp')}
          description={t('loitering.noAppDescription')}
        />
      <AppCamerasCard app={app} />
      </section>
    )
  }

  const today = state.today ?? { stays: 0, alerts: 0, longest_s: 0 }
  const overCount = dwelling.filter((d) => d.stage !== 'dismissed' && d.dwell_s >= threshold).length
  const staysSum = rows.reduce((s, r) => s + r.stays_today, 0)
  const avgToday = staysSum ? rows.reduce((s, r) => s + r.avg_s * r.stays_today, 0) / staysSum : 0
  // The live bars run to twice the threshold (or the longest stay, if
  // longer), so a stay well past the line still reads longer than one
  // that only just crossed it.
  const barMax = Math.max(threshold * 2, ...dwelling.map((d) => d.dwell_s))
  const quiet = state.alerts_active_now === false
  const policy = quiet
    ? t('loitering.policyQuiet')
    : state.after_hours
      ? t('loitering.policyAfterHours', { time: mmss(threshold) })
      : state.escalate_after_seconds
        ? t('loitering.policyAlertEscalate', { time: mmss(threshold), escalate: mmss(state.escalate_after_seconds) })
        : t('loitering.policyAlert', { time: mmss(threshold) })

  return (
    <section className="space-y-3">
      <AppPageHeader
        app={app}
        title={t('loitering.title')}
        description={t('loitering.description')}
        actions={
          <>
            <div className="flex border border-[var(--border)] overflow-hidden text-xs">
              {([1, 7] as const).map((d) => (
                <button
                  key={d}
                  type="button"
                  className={`px-2.5 py-1.5 ${windowDays === d ? 'bg-[var(--accent)] text-white' : 'bg-[var(--bg-2)] text-[var(--text-dim)] hover:text-[var(--text)]'}`}
                  onClick={() => setWindowDays(d)}
                >
                  {d === 1 ? t('loitering.windowToday') : t('loitering.window7Days')}
                </button>
              ))}
            </div>
            <Button size="sm" variant="outline" onClick={exportCsv} disabled={!historyQuery.data}>
              <Download size={14} /> {/* i18n-ignore: file format */}CSV
            </Button>
            <Button size="sm" variant="outline" onClick={() => { statusQuery.refetch(); historyQuery.refetch() }}>
              <RefreshCw size={14} /> {t('common.refresh')}
            </Button>
            {app && (
              <AppConfigureButton app={app} size="sm" variant="outline" label={t('common.configure')} />
            )}
          </>
        }
      />

      {/* ── Headline ── */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <Stat icon={<Users size={18} />} value={state.dwelling_now ?? 0} label={t('loitering.dwellingNow')}
              sub={overCount > 0 ? t('loitering.overThreshold', { count: overCount }) : t('loitering.thresholdAt', { time: mmss(threshold) })}
              tone={overCount > 0 ? 'danger' : 'accent'} />
        <Stat icon={<Hourglass size={18} />} value={num(today.stays)} label={t('loitering.staysToday')}
              sub={rows.length ? t('loitering.avg', { time: mmss(avgToday) }) : undefined} tone="accent" />
        <Stat
          icon={quiet ? <Moon size={18} /> : <AlertTriangle size={18} />}
          value={today.alerts}
          label={t('loitering.alertsToday')}
          sub={policy}
          tone={today.alerts > 0 ? 'warn' : 'neutral'}
        />
        <Stat icon={<Timer size={18} />} value={mmss(today.longest_s)} label={t('loitering.longestToday')}
              sub={today.longest_s > threshold ? t('loitering.timesThreshold', { times: (today.longest_s / threshold).toFixed(1) }) : undefined}
              tone="neutral" />
      </div>

      {needsZone.length > 0 && app && (
        <div className="border border-[var(--warn)]/40 bg-[var(--warn)]/5 px-3 py-2 text-sm flex flex-wrap items-center gap-2">
          <PenLine size={14} className="text-[var(--warn)]" />
          <span>
            {rich(t(needsZone.length === 1 ? 'loitering.needsZone.one' : 'loitering.needsZone.other', { count: needsZone.length }), {
              names: () => <b>{needsZone.map(cameraName).join(', ')}</b>,
            })}
          </span>
          <AppConfigureButton app={app} variant="link" className="ml-auto text-[var(--accent)] underline" label={t('loitering.drawIt')} />
        </div>
      )}

      {/* ── Dwelling now ── */}
      <Card>
        <CardHeader>
          <Users size={16} className="text-[var(--text-dim)]" />
          <CardTitle>{t('loitering.dwellingNow')}</CardTitle>
          <span className="text-xs text-[var(--text-dim)]">{t('loitering.thresholdAt', { time: mmss(threshold) })}</span>
          {statusQuery.isFetching && <span className="ml-auto text-xs text-[var(--text-dim)]">{t('common.updating')}</span>}
        </CardHeader>
        <CardContent>
          {statusQuery.isError ? (
        <AppQueryError kind="status" error={statusQuery.error} onRetry={() => statusQuery.refetch()} />
      ) : statusQuery.isPending ? (
            <Skeleton className="h-16" />
          ) : dwelling.length === 0 ? (
            <div className="text-sm text-[var(--text-dim)] py-3 text-center">{t('loitering.nobodyInside')}</div>
          ) : (
            <ul className="space-y-1.5">
              {dwelling.map((d) => {
                const tone = STAGE_TONE[d.stage] ?? STAGE_TONE.watching
                const hot = d.stage === 'alerted' || d.stage === 'escalated'
                const barColor = hot ? 'var(--danger)'
                  : d.stage === 'dismissed' ? 'var(--text-dim)' : d.progress >= 0.75 ? 'var(--warn)' : 'var(--accent)'
                const pct = Math.min(100, (d.dwell_s / barMax) * 100)
                const markPct = (threshold / barMax) * 100
                return (
                  <li key={`${d.camera}/${d.track}`}
                      className="grid grid-cols-[minmax(0,13rem)_1fr_auto] sm:grid-cols-[minmax(0,13rem)_1fr_5.5rem_6rem_auto] items-center gap-x-4 gap-y-1 border border-[var(--border)] border-l-4 px-3 py-1.5 text-sm"
                      style={{ borderLeftColor: barColor, background: hot ? 'color-mix(in srgb, var(--danger) 6%, transparent)' : undefined }}>
                    <div className="min-w-0">
                      <div className="font-medium truncate">{cameraName(d.camera)}</div>
                      <div className="text-xs text-[var(--text-dim)] truncate">{t('loitering.labelTrack', { label: detectionLabel(t, d.label), track: d.track })}</div>
                    </div>
                    <div className="relative h-2.5 bg-[var(--bg-2)] border border-[var(--border)]"
                         title={t('loitering.progressOfThreshold', { pct: Math.round(d.progress * 100), time: mmss(threshold) })}>
                      <div className="h-full transition-[width] duration-700" style={{ width: `${pct}%`, background: barColor }} />
                      <div className="absolute -top-1.5 -bottom-1.5 w-0.5 bg-[var(--text)]" style={{ left: `${markPct}%` }} />
                    </div>
                    <div className="text-right tabular-nums">
                      <span className="font-semibold" style={{ color: hot ? 'var(--danger)' : undefined }}>{mmss(d.dwell_s)}</span>
                      <span className="text-xs text-[var(--text-dim)]"> / {mmss(threshold)}</span>
                    </div>
                    <Badge variant={tone.variant} className="hidden sm:inline-flex justify-center uppercase tracking-wide text-[10px] font-semibold">{t(tone.text)}</Badge>
                    {d.stage !== 'dismissed' ? (
                      <Button size="sm" variant="outline" title={t('loitering.dismissHint')}
                              disabled={dismiss.isPending} onClick={() => dismiss.mutate(d)}>
                        <UserCheck size={14} /> {t('common.dismiss')}
                      </Button>
                    ) : <span />}
                  </li>
                )
              })}
            </ul>
          )}
        </CardContent>
      </Card>

      {/* ── Per camera, with the recent stays beside it ── */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-3">
        <div className="xl:col-span-2 min-w-0">
        {/* ── Per camera ── */}
        {statusQuery.isError ? null : statusQuery.isPending ? (
          <Skeleton className="h-72" />
        ) : rows.length === 0 ? (
          <EmptyState
            icon={<Hourglass size={24} />}
            title={t('common.noCamerasSelected')}
            description={t('loitering.noCamerasDescription')}
            action={app ? <AppConfigureButton app={app} variant="primary" label={t('common.configure')} /> : undefined}
          />
        ) : (
          <div className="grid grid-cols-1 gap-3">
            {rows.map((r) => (
              <Card key={r.camera}>
                <CardHeader>
                  <Hourglass size={16} className="text-[var(--text-dim)]" />
                  <CardTitle>{cameraName(r.camera)}</CardTitle>
                  <Badge variant="neutral" title={r.drawn ? t('loitering.zoneWatched') : t('loitering.noZoneDrawn')}>
                    <MapPin size={11} /> {r.drawn ? r.zone : t('loitering.wholeFrame')}
                  </Badge>
                  {r.dwelling > 0 && <Badge variant="warning">{t('loitering.nInside', { count: r.dwelling })}</Badge>}
                  <span className="ml-auto text-xs text-[var(--text-dim)]">{t('loitering.lastSeenAgo', { ago: ago(r.last, t) })}</span>
                </CardHeader>
                <CardContent>
                  <div className="grid grid-cols-3 sm:grid-cols-5 border border-[var(--border)] divide-x divide-[var(--border)] mb-3">
                    <Mini value={num(r.stays_today)} label={t('loitering.miniStaysToday')} />
                    <Mini value={r.alerts_today} label={t('loitering.miniAlerts')} tone={r.alerts_today > 0 ? 'warn' : undefined} />
                    <Mini value={mmss(r.longest_s)} label={t('loitering.miniLongest')} />
                    <Mini value={mmss(r.avg_s)} label={t('loitering.miniAverage')} className="hidden sm:block" />
                    <Mini value={num(r.total)} label={t('loitering.miniSinceStart')} dim className="hidden sm:block" />
                  </div>
                  <div className="grid grid-cols-1 lg:grid-cols-[3fr_2fr] gap-5">
                    <div className="min-w-0">
                      <SectionLabel
                        title={windowDays === 7 ? t('loitering.staysPerDay') : t('loitering.staysPerHour')}
                        legend={windowDays === 1 ? <><Swatch color="var(--accent)" /> {t('loitering.legendStays')} <Swatch color="var(--danger)" /> {t('loitering.legendAlerts')}</> : undefined}
                      />
                      <StayBars series={seriesFor(r.camera)} daily={windowDays === 7} />
                    </div>
                    <div className="min-w-0">
                      <SectionLabel title={t('loitering.howLongToday')}
                                    legend={<><Swatch color="var(--warn)" /> {t('loitering.atOver', { time: mmss(threshold) })}</>} />
                      <Histogram buckets={r.histogram} threshold={threshold} />
                    </div>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        )}
        </div>

        {/* ── Recent stays ── */}
        <Card className={`flex flex-col min-w-0 ${rows.length > 0 ? 'xl:h-0 xl:min-h-full' : ''}`}>
          <CardHeader>
            <Hourglass size={16} className="text-[var(--text-dim)]" />
            <CardTitle>{t('loitering.recentStays')}</CardTitle>
            <span className="ml-auto text-xs text-[var(--text-dim)]">{t('loitering.lastN', { count: recent.length })}</span>
          </CardHeader>
          <div className="flex-1 min-h-0 flex flex-col">
            {recent.length === 0 ? (
              <div className="text-sm text-[var(--text-dim)] py-4 text-center">{t('loitering.noStaysYet')}</div>
            ) : (
              <ul className="divide-y divide-[var(--border)] text-sm max-h-[22rem] xl:max-h-none flex-1 min-h-0 overflow-y-auto thin-scroll">
                {recent.map((c, i) => {
                  const alert = Boolean(c.level && c.level !== 'info')
                  const full = c.message && c.camera ? c.message.replace(c.camera, cameraName(c.camera)) : (c.message ?? t('loitering.objectAt', { label: c.label ? detectionLabel(t, c.label) : t('loitering.object'), camera: c.camera ?? '' }))
                  // The chip beside it shows the stay's length; the
                  // message's own "after 15s" / "for 1:04" only repeated it.
                  const text = c.dwell_s != null ? full.replace(/\s+(after|for)\s+[\d:]+s?\.?$/, '') : full
                  return (
                    <li key={i} className="flex items-center gap-3 px-4 py-1.5"
                        style={alert ? { background: 'color-mix(in srgb, var(--danger) 6%, transparent)' } : undefined}>
                      {alert
                        ? <AlertTriangle size={14} className="text-[var(--danger)] shrink-0" />
                        : <Hourglass size={14} className="text-[var(--text-dim)] shrink-0" />}
                      <span className={`truncate ${alert ? 'font-medium' : ''}`} title={full}>{text}</span>
                      {c.dwell_s != null && (
                        <span className="ml-auto shrink-0 tabular-nums text-xs font-semibold px-1.5 py-0.5 border border-[var(--border)]"
                              style={{ color: c.dwell_s >= threshold ? 'var(--danger)' : 'var(--text-dim)' }}>
                          {mmss(c.dwell_s)}
                        </span>
                      )}
                      <span className={`${c.dwell_s != null ? '' : 'ml-auto'} w-16 text-right text-xs text-[var(--text-dim)] shrink-0`}>{ago(c.time, t)}</span>
                    </li>
                  )
                })}
              </ul>
            )}
          </div>
        </Card>

      </div>

      {/* ── Alarms with evidence, full width ── */}
      {/* The Alerts & Incidents table, 25 a page, in a fixed-height box
          that scrolls. Rows a little tighter here than on that page (less
          padding, a 28px photo), set from this page so the shared table
          is unchanged everywhere else. */}
      <div className="flex flex-col h-[18rem] min-h-0 [&_td]:py-1! [&_th]:py-1! [&_td_img]:h-7! [&_td_img]:w-7!">
        <AlarmsTable
          caption={t('loitering.alarmsCaption')}
          rows={alarmRows}
          cameraLabel={(handle) => (handle ? cameraName(handle) : '—')}
          selected={sel.selected}
          onToggle={sel.toggle}
          onToggleAll={(on) => sel.toggleMany(alarmRows.map((a) => a.id), on)}
          onAck={(ids) => ack.mutate(ids)}
          ackPending={ack.isPending}
          isPending={alarms.isPending}
          isFetching={alarms.isFetching}
          isError={alarms.isError}
          error={alarms.error}
          onRetry={() => alarms.refetch()}
          emptyTitle={onlyUnacked || severityFilter || typeFilter || cameraFilter != null ? t('loitering.noAlarmsMatch') : t('loitering.noAlarms')}
          emptyDescription={t('loitering.noAlarmsDescription')}
          fillHeight={false}
          fillParent
          toolbar={
            <div className="flex flex-wrap items-center gap-2 py-1 px-3">
              <AlarmsFilters
                onlyUnacked={onlyUnacked}
                onUnacked={(only) => firstPage(() => setOnlyUnacked(only))}
                severity={severityFilter}
                onSeverity={(sev) => firstPage(() => setSeverityFilter(sev))}
                alertType={typeFilter}
                onAlertType={(t) => firstPage(() => setTypeFilter(t))}
                alertTypes={alarmTypes}
                cameraId={cameraFilter}
                onCameraId={(id) => firstPage(() => setCameraFilter(id))}
                cameras={alarmCameras}
              />
              <AlarmsSelectionBar
                count={sel.count}
                allOnPage={alarmRows.length > 0 && alarmRows.every((a) => sel.has(a.id))}
                allMatching={sel.allMatching}
                matchingTotal={alarms.total}
                canSelectAllMatching={ackCanMatchFilter}
                label={t('loitering.alarmsLabel')}
                onSelectAllMatching={sel.selectAllMatching}
                onClear={sel.clear}
                onAck={() => ack.mutate(
                  sel.allMatching
                    ? { source_name: SOURCE, ...(severityFilter ? { severity: severityFilter } : {}) }
                    : [...sel.selected],
                )}
              />
            </div>
          }
          // The pager shares the footer line with the week's summary:
          // beside the filters it wrapped onto a toolbar line of its own,
          // most of it empty.
          footer={
            <div className="flex flex-wrap items-center gap-x-4 px-3">
              <div className="text-xs text-[var(--text-dim)]">
                {t('loitering.weekSummary', { stays: num(week.stays), avg: mmss(week.avg), longest: mmss(week.longest) })}
                {' '}<Link to="/alerts-incidents" className="text-[var(--accent)] underline">{t('loitering.allAlarms')}</Link>
              </div>
              <div className="ml-auto">
                <Pagination
                  page={pager.page}
                  pageSize={pager.pageSize}
                  total={alarms.total}
                  rowCount={alarmRows.length}
                  hasNext={alarmRows.length === pager.pageSize}
                  isFetching={alarms.isFetching}
                  label={t('loitering.alarmsPagerLabel')}
                  onPageChange={pager.setPage}
                  onPageSizeChange={pager.setPageSize}
                />
              </div>
            </div>
          }
        />
      </div>
    </section>
  )
}

/* --------------------------- Pieces ----------------------------- */

type Tone = 'accent' | 'warn' | 'danger' | 'neutral'
const TONE_VAR: Record<Tone, string> = {
  accent: 'var(--accent)', warn: 'var(--warn)', danger: 'var(--danger)', neutral: 'var(--text-dim)',
}

function Stat({ icon, value, label, sub, tone = 'neutral' }: {
  icon: React.ReactNode; value: React.ReactNode; label: string; sub?: string; tone?: Tone
}) {
  const c = TONE_VAR[tone]
  const colored = tone === 'warn' || tone === 'danger'
  return (
    <Card className="border-t-2" style={{ borderTopColor: c } as React.CSSProperties}>
      <CardContent className="flex items-center gap-3 py-2.5">
        <span className="grid place-items-center size-9 shrink-0"
              style={{ color: c, background: `color-mix(in srgb, ${c} 12%, transparent)` }}>{icon}</span>
        <div className="min-w-0">
          <div className="text-[11px] uppercase tracking-wide text-[var(--text-dim)] font-medium truncate">{label}</div>
          <div className="text-xl font-semibold leading-tight tabular-nums" style={colored ? { color: c } : undefined}>{value}</div>
          {sub && <div className="text-xs text-[var(--text-dim)] truncate" title={sub}>{sub}</div>}
        </div>
      </CardContent>
    </Card>
  )
}

function Mini({ value, label, tone, dim, className = '' }: { value: React.ReactNode; label: string; tone?: 'warn'; dim?: boolean; className?: string }) {
  const color = tone === 'warn' ? 'text-[var(--warn)]' : dim ? 'text-[var(--text-dim)]' : ''
  return (
    <div className={`px-3 py-1.5 ${className}`}>
      <div className={`text-base font-semibold leading-tight tabular-nums ${color}`}>{value}</div>
      <div className="text-[11px] uppercase tracking-wide text-[var(--text-dim)]">{label}</div>
    </div>
  )
}

function SectionLabel({ title, legend }: { title: string; legend?: React.ReactNode }) {
  return (
    <div className="flex items-center gap-2 mb-2 text-xs">
      <span className="font-medium text-[var(--text)]">{title}</span>
      {legend && <span className="ml-auto flex items-center gap-1.5 text-[var(--text-dim)]">{legend}</span>}
    </div>
  )
}

function Swatch({ color }: { color: string }) {
  return <span className="inline-block size-2.5 ml-1.5" style={{ background: color }} />
}

/** Stays per hour (or per day), the alerts among them stacked in the
 *  danger colour. Plain flex bars so it fills the card at any width. */
function StayBars({ series, daily }: { series: Bucket[]; daily: boolean }) {
  const dfmt = useDateFormat()
  const { t } = useTranslation()
  if (series.length === 0) {
    return <div className="text-xs text-[var(--text-dim)] py-10 text-center border border-dashed border-[var(--border)]">{t('loitering.noHistory')}</div>
  }
  const top = Math.max(1, ...series.map((s) => s.stays))
  const fmt = (ts: number) => {
    const d = new Date(ts * 1000)
    return daily ? dfmt.date(d, { weekday: 'short' }) : dfmt.time(d, { hour: '2-digit' })
  }
  const every = daily ? 1 : Math.max(1, Math.ceil(series.length / 8))
  const peak = series.reduce((m, s) => (s.stays > m.stays ? s : m), series[0])
  return (
    <div role="img" aria-label={daily ? t('loitering.barsAriaDay') : t('loitering.barsAriaHour')}>
      <div className="flex gap-2 pt-4">
        <div className="flex flex-col justify-between text-[10px] text-[var(--text-dim)] tabular-nums text-right h-28 -mt-1 -mb-1">
          <span>{top}</span><span>{Math.round(top / 2)}</span><span>0</span>
        </div>
        <div className="relative flex-1 h-28 flex items-end gap-[3px] border-b border-l border-[var(--border)]">
          <div className="absolute inset-x-0 top-0 border-t border-dashed border-[var(--border)]" />
          <div className="absolute inset-x-0 top-1/2 border-t border-dashed border-[var(--border)]" />
          {series.map((s) => {
            const h = (s.stays / top) * 100
            const a = s.stays ? (s.alerts / s.stays) * 100 : 0
            return (
              <div key={s.t} className="group relative flex-1 h-full flex items-end" title={t('loitering.barTitle', { when: fmt(s.t), stays: s.stays, alerts: s.alerts })}>
                <div className="w-full flex flex-col justify-end transition-[height] duration-500 group-hover:opacity-80"
                     style={{ height: `${h}%`, minHeight: s.stays ? 2 : 0 }}>
                  <div className="w-full flex-1" style={{ background: 'var(--accent)' }} />
                  {s.alerts > 0 && <div className="w-full" style={{ height: `${a}%`, minHeight: 2, background: 'var(--danger)' }} />}
                </div>
                {s === peak && s.stays > 0 && (
                  <span className="absolute left-1/2 -translate-x-1/2 text-[10px] font-semibold tabular-nums whitespace-nowrap"
                        style={{ bottom: `calc(${h}% + 2px)` }}>{s.stays}</span>
                )}
              </div>
            )
          })}
        </div>
      </div>
      <div className="flex gap-[3px] mt-1 pl-8">
        {series.map((s, i) => (
          <div key={s.t} className="flex-1 text-[10px] text-[var(--text-dim)] whitespace-nowrap overflow-visible">
            {i % every === 0 ? fmt(s.t) : ''}
          </div>
        ))}
      </div>
    </div>
  )
}

/** "<30s" → 0, "30s–1m" → 30, "1–2m" → 60, "5m+" → 300: the lower edge of
 *  a histogram bucket in seconds, to mark buckets at or past the threshold. */
function bucketFloor(label: string): number {
  if (label.startsWith('<')) return 0
  const m = /^(\d+(?:\.\d+)?)\s*([smh])?/.exec(label)
  if (!m) return 0
  const unit = m[2] ?? (/[smh]/.exec(label.slice(m[0].length))?.[0] ?? 's')
  return Number(m[1]) * (unit === 'h' ? 3600 : unit === 'm' ? 60 : 1)
}

/** Today's stays by length — the tuning view: if most stays sit just
 *  under the threshold the threshold is right; if most sit far above
 *  it, it is too loose. */
function Histogram({ buckets, threshold }: { buckets: { bucket: string; n: number }[]; threshold: number }) {
  const { number: num } = useDateFormat()
  const { t } = useTranslation()
  const top = Math.max(1, ...buckets.map((b) => b.n))
  const total = buckets.reduce((s, b) => s + b.n, 0)
  if (buckets.length === 0) {
    return <div className="text-xs text-[var(--text-dim)] py-10 text-center border border-dashed border-[var(--border)]">{t('loitering.noStaysToday')}</div>
  }
  return (
    <ul className="space-y-1.5" aria-label={t('loitering.histogramAria')}>
      {buckets.map((b) => {
        const over = bucketFloor(b.bucket) >= threshold
        const pct = total ? Math.round((b.n / total) * 100) : 0
        return (
          <li key={b.bucket} className="grid grid-cols-[3.5rem_1fr_4.5rem] items-center gap-2 text-xs" title={t('loitering.histogramTitle', { count: b.n, bucket: b.bucket, pct })}>
            <span className="text-[var(--text-dim)] tabular-nums">{b.bucket}</span>
            <div className="h-3.5 bg-[var(--bg-2)]">
              <div className="h-full transition-[width] duration-500"
                   style={{ width: `${b.n ? Math.max(1, (b.n / top) * 100) : 0}%`, background: over ? 'var(--warn)' : 'var(--accent)', opacity: over ? 1 : 0.55 }} />
            </div>
            <span className="text-right tabular-nums"><b>{num(b.n)}</b> <span className="text-[var(--text-dim)]">{pct}%</span></span>
          </li>
        )
      })}
    </ul>
  )
}
