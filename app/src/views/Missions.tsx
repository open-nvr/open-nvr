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


// Missions — a vehicle's flight, live: its camera, a drawing of where it
// has been and what it found there, how it is doing, and (with the Drone
// Dispatch app) the question whether to send it, where it was sent and the
// two buttons that stop it.
//
// Lit up by an app that reports a vehicle's position (`vehicle_telemetry`:
// the MAVLink bridge). Works for an ROV as well as a drone: depth stands in
// for height, and the drawing needs a position fix only.
//
// Honesty rules, as on the Gates page: a position older than a few seconds
// is said to be old, not drawn as if live; a dispatch app in dry run says
// that nothing is being sent; and an app that has lost the drone says so
// above everything else.

import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Battery, Clock, FileText, FlaskConical, Gauge, Hand, Home, MapPin, MoveVertical, Plane, RefreshCw,
  TriangleAlert,
} from 'lucide-react'
import { apiService } from '../lib/apiService'
import { useDateFormat, useTranslation } from '../i18n'
import {
  Badge, Button, Card, CardContent, CardHeader, CardTitle, EmptyState, PageHeader, Skeleton,
  type BadgeVariant,
} from '../components/ui'
import { AuthedImage } from '../components/AuthedImage'
import { LiveCameraPanel } from '../components/live/LiveCameraPanel'
import { DispatchQuestions } from '../components/missions/DispatchQuestions'
import { MissionMap, type MapPoint } from '../components/missions/MissionMap'
import { missionsService, type Finding, type Pose, type TrackedVehicle } from '../services/missionsService'
import { usePermissions } from '../hooks/usePermissions'
import { ageSeconds, labelColour, lastFlight } from '../lib/missionMap'
import type { RegisteredApp } from './AppCatalog'
import { AppQueryError } from './apps/AppQueryError'

export const MISSIONS_CAPABILITY = 'vehicle_telemetry'
export const DISPATCH_APP_ID = 'drone-dispatch'
/** A position older than this is drawn, but said to be old. */
const STALE_S = 5
/** How far back the page reads: a flight longer than this shows its end. */
const WINDOW_MS = 2 * 60 * 60 * 1000

/* ---------------------- The dispatch app's contract ---------------------- */

type DispatchState = {
  vehicle?: { name?: string; contact?: boolean }
  dispatch?: {
    phase?: string
    to?: string | null
    to_at?: { lat: number; lon: number } | null
    by?: string | null
    distance_m?: number | null
    reason?: string | null
    return_not_taken_up?: boolean
    contact_lost?: boolean
    events?: { phase: string; note: string }[]
  }
  points?: { camera: string; name: string; lat?: number; lon?: number }[]
  dry_run?: boolean
}

/** Where the app takes Hold (dispatch/mission.py hold()). */
const HOLDABLE = ['enroute', 'on_scene']

type ActionAnswer = { ok?: boolean; result?: string; error?: string; warning?: string }

const PHASE_TONE: Record<string, BadgeVariant> = {
  // dispatch/mission.py's phases.
  idle: 'neutral', arming: 'info', climbing: 'info', enroute: 'info', on_scene: 'success',
  holding: 'warning', returning: 'warning', pilot: 'critical',
}

export function findDispatchApp(apps: RegisteredApp[] | undefined): RegisteredApp | null {
  return (apps ?? []).find((a) => a.enabled && a.id === DISPATCH_APP_ID) ?? null
}

/* --------------------------------- Page --------------------------------- */

export function Missions() {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const qc = useQueryClient()
  const { hasPermission } = usePermissions()
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [])

  const vehiclesQuery = useQuery({
    queryKey: ['tracked-vehicles'],
    queryFn: async () => {
      const { data } = await missionsService.getTrackedVehicles()
      return (Array.isArray(data) ? data : []) as TrackedVehicle[]
    },
    retry: 0,
    refetchInterval: 5000,
  })
  const appsQuery = useQuery({
    queryKey: ['apps'],
    queryFn: async () => {
      const { data } = await apiService.getApps()
      return (Array.isArray(data) ? data : []) as RegisteredApp[]
    },
    retry: 0,
  })
  const dispatchApp = findDispatchApp(appsQuery.data)
  const dispatchQuery = useQuery({
    queryKey: ['app-status', dispatchApp?.id],
    queryFn: async () => {
      const { data } = await apiService.getAppStatus(dispatchApp!.id)
      return (data as { state?: DispatchState }).state ?? {}
    },
    enabled: Boolean(dispatchApp),
    retry: 0,
    // Beside a moving drone: at 5 s the distance visibly trails the picture.
    refetchInterval: 2000,
  })
  const ds = dispatchQuery.data

  // The dispatch app's drone first, then the vehicle that reported last.
  const vehicles = vehiclesQuery.data ?? []
  const [picked, setPicked] = useState<number | null>(null)
  const cameraId = picked ?? (
    vehicles.find((v) => ds?.vehicle?.name && v.vehicle === ds.vehicle.name)?.camera_id
    ?? [...vehicles].sort((a, b) => b.last.t.localeCompare(a.last.t))[0]?.camera_id
    ?? null
  )
  const current = vehicles.find((v) => v.camera_id === cameraId) ?? null
  // Fixed per camera, so the queries keep one key while they poll.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const start = useMemo(() => new Date(Date.now() - WINDOW_MS).toISOString(), [cameraId])

  const trackQuery = useQuery({
    queryKey: ['vehicle-track', cameraId, start],
    queryFn: async () => {
      const { data } = await missionsService.getVehicleTrack(cameraId!, start)
      return ((data as { poses?: Pose[] }).poses ?? []) as Pose[]
    },
    enabled: cameraId != null,
    retry: 0,
    refetchInterval: 2000,
  })
  const flight = useMemo(() => lastFlight(trackQuery.data ?? []), [trackQuery.data])
  const flightStart = flight[0]?.t
  const findingsQuery = useQuery({
    queryKey: ['vehicle-findings', cameraId, start],
    queryFn: async () => {
      const { data } = await missionsService.getVehicleFindings(cameraId!, start)
      return ((data as { findings?: Finding[] }).findings ?? []) as Finding[]
    },
    enabled: cameraId != null,
    retry: 0,
    refetchInterval: 4000,
  })
  const findings = useMemo(
    () => (findingsQuery.data ?? []).filter((f) => !flightStart || f.seen_at >= flightStart),
    [findingsQuery.data, flightStart],
  )

  /** The app's phase in words; one this page does not know, as the app said it. */
  const phaseName = (p: string) => (p in PHASE_TONE ? t(`missions.phase.${p}`) : p)

  // The app answers in its own words: a refusal (`ok: false`), a warning
  // (no contact: a recall the drone has not heard), or what it did. All
  // of it is shown; a quiet "done" for a recall nobody heard is a lie.
  const act = useMutation({
    mutationFn: async (action: 'recall' | 'hold') => {
      const { data } = await apiService.invokeAppAction(dispatchApp!.id, action, {})
      return (data ?? {}) as ActionAnswer
    },
    onSettled: () => qc.invalidateQueries({ queryKey: ['app-status', dispatchApp?.id] }),
  })
  const answer = act.data
  // The last answer belongs to the flight it was given in.
  const phaseNow = dispatchQuery.data?.dispatch?.phase
  const { reset } = act
  useEffect(() => {
    if (phaseNow === 'idle') reset()
  }, [phaseNow, reset])

  const openReport = async () => {
    if (cameraId == null) return
    const { data } = await missionsService.getVehicleReportHtml(cameraId)
    const url = URL.createObjectURL(new Blob([data as string], { type: 'text/html' }))
    window.open(url, '_blank', 'noopener')
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
  }

  const last = flight[flight.length - 1] ?? current?.last ?? null
  const age = ageSeconds(last?.t, now)
  const stale = age == null || age > STALE_S
  const d = ds?.dispatch
  const out = Boolean(d?.phase && d.phase !== 'idle')
  // The app's own drone is on the page, not another vehicle (an ROV). Its
  // target and points belong on that map only. Recall stays within reach
  // on every page while the drone is out.
  const dispatchHere = !current || (ds?.vehicle?.name
    ? current.vehicle === ds.vehicle.name
    : current.kind !== 'underwater')           // the app has not said which is its own
  const returning = d?.phase === 'returning'
  // Coming home, the point it was sent to is no longer where it is going.
  const target: MapPoint | null = dispatchHere && out && !returning && d?.to_at ? { ...d.to_at, name: d.to ?? '' } : null
  const points: MapPoint[] = (dispatchHere ? ds?.points ?? [] : [])
    .filter((p) => p.lat != null && p.lon != null)
    .map((p) => ({ lat: p.lat!, lon: p.lon!, name: p.name }))
  const counts = useMemo(() => {
    const c = new Map<string, number>()
    for (const f of findings) c.set(f.label ?? '?', (c.get(f.label ?? '?') ?? 0) + 1)
    return [...c.entries()].sort((a, b) => b[1] - a[1])
  }, [findings])

  const pageHeader = (
    <PageHeader
      title={t('missions.title')}
      description={t('missions.description')}
      actions={
        <>
          {vehicles.length > 1 && (
            <select
              aria-label={t('missions.vehicle')}
              className="h-8 rounded-[var(--radius-button)] border border-[var(--border)] bg-[var(--panel-2)] px-2 text-sm"
              value={cameraId ?? ''}
              onChange={(e) => setPicked(Number(e.target.value))}
            >
              {vehicles.map((v) => (
                <option key={v.camera_id} value={v.camera_id}>
                  {/* i18n-ignore: the stream path id */}
                  {v.vehicle ?? `cam${v.camera_id}`}
                </option>
              ))}
            </select>
          )}
          <Button size="sm" variant="outline" onClick={() => trackQuery.refetch()}>
            <RefreshCw size={14} /> {t('missions.refresh')}
          </Button>
          <Button size="sm" variant="outline" onClick={openReport} disabled={cameraId == null}>
            <FileText size={14} /> {t('missions.report')}
          </Button>
        </>
      }
    />
  )
  // Under the title in every state of the page: a guard is asked even when
  // the drone's position cannot be read just now.
  const header = (
    <>
      {pageHeader}
      {dispatchApp && hasPermission('workflows.approve') && <DispatchQuestions appId={dispatchApp.id} now={now} />}
    </>
  )

  if (vehiclesQuery.isError) {
    return (
      <section className="space-y-4">
        {header}
        <AppQueryError kind="status" error={vehiclesQuery.error} onRetry={() => vehiclesQuery.refetch()} />
      </section>
    )
  }
  if (vehiclesQuery.isPending) {
    return (
      <section className="space-y-4">
        {header}
        <div className="grid gap-3 lg:grid-cols-2"><Skeleton className="h-80" /><Skeleton className="h-80" /></div>
      </section>
    )
  }
  if (!current) {
    return (
      <section className="space-y-4">
        {header}
        <EmptyState icon={<Plane size={28} />} title={t('missions.empty.title')} description={t('missions.empty.body')} />
      </section>
    )
  }

  const height = last?.depth_m != null
    ? t('missions.depthValue', { m: tenths(last.depth_m) })
    : last?.rel_alt_m != null ? `${tenths(last.rel_alt_m)} m` : '—'

  return (
    <section className="space-y-4">
      {header}

      {ds?.dry_run && (
        <Banner tone="warn" icon={<FlaskConical size={15} />} title={t('missions.dryRun.title')} body={t('missions.dryRun.body')} />
      )}
      {(d?.contact_lost || (out && ds?.vehicle?.contact === false)) && (
        <Banner tone="danger" icon={<TriangleAlert size={15} />} title={t('missions.contactLost.title')} body={t('missions.contactLost.body')} />
      )}
      {d?.return_not_taken_up && (
        <Banner tone="danger" icon={<TriangleAlert size={15} />} title={t('missions.returnStuck.title')} body={t('missions.returnStuck.body')} />
      )}

      {/* ── How it is doing ── */}
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
        <Stat icon={<MoveVertical size={16} />} value={height} label={last?.depth_m != null ? t('missions.depth') : t('missions.height')} />
        <Stat icon={<Gauge size={16} />} value={last?.ground_speed_mps != null ? `${last.ground_speed_mps.toFixed(1)} m/s` : '—'} label={t('missions.speed')} />
        <Stat icon={<Battery size={16} />} value={last?.battery_pct != null ? `${Math.round(last.battery_pct)} %` : '—'}
              label={t('missions.battery')} tone={last?.battery_pct != null && last.battery_pct < 30 ? 'danger' : undefined} />
        <Stat icon={<Plane size={16} />} value={last?.mode ?? '—'}
              label={last?.armed ? t('missions.armed') : t('missions.disarmed')} />
        <Stat icon={<Clock size={16} />} value={age == null ? '—' : t('missions.ago', { s: Math.round(age) })}
              label={t('missions.lastPosition')} tone={stale ? 'warn' : undefined}
              title={stale ? t('missions.staleHint') : undefined} />
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        <LiveCameraPanel
          cameraId={current.camera_id}
          cameraName={current.vehicle ?? `cam${current.camera_id}`}
          layerScope="missions"
        />
        <Card>
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle className="flex items-center gap-2"><MapPin size={16} /> {t('missions.map.title')}</CardTitle>
            {stale && <Badge variant="warning">{t('missions.map.old')}</Badge>}
          </CardHeader>
          <CardContent>
            <MissionMap poses={flight} findings={findings} target={target} points={points} />
            {counts.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-2 text-xs">
                {counts.map(([label, n]) => (
                  <span key={label} className="inline-flex items-center gap-1">
                    <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: labelColour(label) }} />
                    {label} {n}
                  </span>
                ))}
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      {dispatchApp && (dispatchHere || out) && (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <CardTitle className="flex items-center gap-2">
              <Home size={16} /> {t('missions.dispatch.title')}
              <Badge variant={PHASE_TONE[d?.phase ?? 'idle'] ?? 'info'}>
                {phaseName(d?.phase ?? 'idle')}
              </Badge>
            </CardTitle>
            <div className="flex gap-2 whitespace-nowrap">
              <Button size="sm" variant="outline" disabled={!HOLDABLE.includes(d?.phase ?? '') || act.isPending}
                      onClick={() => act.mutate('hold')}>
                <Hand size={14} /> {t('missions.dispatch.hold')}
              </Button>
              {/* Never behind a confirmation: stopping must not wait for one. */}
              <Button size="sm" variant="danger" disabled={act.isPending} onClick={() => act.mutate('recall')}>
                <Home size={14} /> {t('missions.dispatch.recall')}
              </Button>
            </div>
          </CardHeader>
          <CardContent className="space-y-2 text-sm">
            {dispatchQuery.isError ? (
              <AppQueryError kind="status" error={dispatchQuery.error} onRetry={() => dispatchQuery.refetch()} />
            ) : returning ? (
              <p>{t('missions.dispatch.returning')}</p>
            ) : out ? (
              <p>
                {t('missions.dispatch.to', { to: d?.to ?? '?', by: d?.by ?? '?' })}
                {d?.distance_m != null && <> · {t('missions.dispatch.distance', { m: Math.round(d.distance_m) })}</>}
              </p>
            ) : (
              <p className="text-[var(--text-dim)]">{t('missions.dispatch.idle')}</p>
            )}
            {act.isError && <p role="alert" className="text-[var(--danger)]">{t('missions.dispatch.failed')}</p>}
            {answer?.ok === false && <p role="alert" className="text-[var(--danger)]">{answer.error}</p>}
            {answer?.warning && <p role="alert" className="text-[var(--warn)]">{answer.warning}</p>}
            {answer?.ok && !answer.warning && answer.result && (
              <p role="status" className="text-[var(--text-dim)]">{answer.result}</p>
            )}
            {(d?.events ?? []).length > 0 && (
              <ol className="text-xs text-[var(--text-dim)] space-y-0.5">
                {[...(d?.events ?? [])].reverse().map((e, i) => (
                  <li key={i}><b>{phaseName(e.phase)}</b> {e.note}</li>
                ))}
              </ol>
            )}
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>{t('missions.findings.title', { count: findings.length })}</CardTitle>
        </CardHeader>
        <CardContent>
          {findings.length === 0 ? (
            <p className="text-sm text-[var(--text-dim)]">{t('missions.findings.none')}</p>
          ) : (
            <ul className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-3">
              {[...findings].reverse().slice(0, 12).map((f) => (
                <li key={f.event_id} className="text-xs space-y-1">
                  {f.evidence && (
                    <AuthedImage
                      fetchBlob={(signal) => missionsService.getFindingPicture(f.evidence!, signal)}
                      queryKey={['finding-picture', f.event_id]}
                      alt={f.label ?? ''}
                      className="aspect-video w-full object-cover rounded"
                    />
                  )}
                  <div className="flex items-center gap-1">
                    <span className="inline-block h-2 w-2 rounded-full" style={{ background: labelColour(f.label) }} />
                    <b>{f.label ?? '?'}</b>
                    {f.score != null && <span className="text-[var(--text-dim)]">{Math.round(f.score * 100)} %</span>}
                  </div>
                  <div className="text-[var(--text-dim)]">
                    {fmt.time(f.seen_at)}
                    {f.where?.depth_m != null && <> · {t('missions.depthValue', { m: tenths(f.where.depth_m) })}</>}
                    {f.where == null && <> · {t('missions.findings.unplaced')}</>}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </section>
  )
}

/** One decimal, without the "-0.0" a drone sitting on the ground reports. */
function tenths(v: number): string {
  return (Math.abs(v) < 0.05 ? 0 : v).toFixed(1)
}

function Banner({ tone, icon, title, body }: { tone: 'warn' | 'danger'; icon: React.ReactNode; title: string; body: string }) {
  const c = tone === 'danger' ? 'var(--danger)' : 'var(--warn)'
  return (
    <div role={tone === 'danger' ? 'alert' : 'status'} className="px-3 py-2 text-sm flex items-start gap-2 border"
         style={{ borderColor: `color-mix(in oklab, ${c} 50%, transparent)`, background: `color-mix(in oklab, ${c} 10%, transparent)` }}>
      <span className="shrink-0 mt-0.5" style={{ color: c }} aria-hidden>{icon}</span>
      <span><b>{title}</b> <span className="text-[var(--text-dim)]">{body}</span></span>
    </div>
  )
}

function Stat({ icon, value, label, tone, title }: {
  icon: React.ReactNode; value: React.ReactNode; label: string; tone?: 'warn' | 'danger'; title?: string
}) {
  const color = tone === 'danger' ? 'text-[var(--danger)]' : tone === 'warn' ? 'text-[var(--warn)]' : ''
  return (
    <Card>
      <CardContent className="flex items-center gap-3 py-3">
        <span className="text-[var(--text-dim)]" title={title}>{icon}</span>
        <div className="min-w-0">
          <div className={`text-xl font-semibold leading-none tabular-nums ${color}`}>{value}</div>
          <div className="text-xs text-[var(--text-dim)] mt-1 truncate" title={title}>{label}</div>
        </div>
      </CardContent>
    </Card>
  )
}
