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

// Deliveries — the first-class page for the package-delivery app.
//
// A "package detected" alert tells a homeowner a box exists. What they
// actually want to know, glancing at a phone or a front-desk screen, is:
// is anything waiting at the door right now, how long has it been there,
// who brought it, and did the person who just walked off with it live
// here. So this page is a row of doors, each with its live picture and
// the count on top, then a timeline of who brought and took what — not
// a list of alerts. The page stays quiet when nothing is wrong: the only
// thing that turns red is a package leaving with a stranger.

import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle, ArrowRight, BellOff, Camera as CameraIcon, CameraOff, Car, Clock, Eye,
  Package, PackageCheck, PackageOpen, PackageX, PenLine, RefreshCw, ScanSearch, Truck, User, UserX,
} from 'lucide-react'
import { Link } from 'react-router-dom'
import { apiService } from '../lib/apiService'
import { rich, useTranslation, type Translate } from '../i18n'
import {
  Badge, Button, Card, CardContent, CardHeader, CardTitle,
  EmptyState, PageHeader, Skeleton,
} from '../components/ui'
import { AuthedImage } from '../components/AuthedImage'
import { AlarmEvidenceViewer } from '../components/alarms/AlarmsTable'
import { useAlarmsList } from '../components/alarms/useAlarmsList'
import { alarmSeenIso, alertsInboxService, type InboxAlert } from '../services/alertsInboxService'
import type { RegisteredApp } from './AppCatalog'
import { AppCamerasCard } from './apps/AppCamerasCard'
import { AppQueryError } from './apps/AppQueryError'
import { AppPageHeader, AppConfigureButton } from './apps/AppSetup'

export const DELIVERIES_CAPABILITY = 'deliveries'
const SOURCE = 'package-delivery'

export function findDeliveriesApp(apps: RegisteredApp[] | undefined): RegisteredApp | null {
  return (
    (apps ?? []).find(
      (a) => a.enabled && ((a.manifest as any)?.provides ?? []).includes(DELIVERIES_CAPABILITY)
    ) ?? null
  )
}

/* ------------------------- The app's contract ------------------------- */

type WhoKind = 'courier' | 'known' | 'owner' | 'stranger' | 'unknown' | 'operator'
type Who = { kind: WhoKind; name: string | null; reasons: string[] }
type EventKind = 'delivered' | 'picked_up' | 'taken' | 'reminder' | 'cleared' | 'false_alarm'
type Method = 'package_detection' | 'object_detection' | 'vqa' | 'tier0_proxy' | 'operator' | 'none'
type Vehicle = 'truck' | 'car' | 'van' | null
type DeliveryEvent = {
  id: string
  camera: string
  kind: EventKind
  time: number
  severity: 'info' | 'low' | 'high'
  who: Who
  count_before: number
  count_after: number
  method: Method
  confidence: number | null
  vehicle: Vehicle
  dwell_seconds: number | null
  acked: boolean
}
type DoorState = 'clear' | 'waiting' | 'reminder-due' | 'snoozed' | 'acknowledged'
type CheckReason = 'person-left' | 'scheduled' | 'action' | 'vehicle' | 'startup'
type CameraRow = {
  camera: string
  count: number
  present_since: number | null
  state: DoorState
  snoozed_until: number | null
  last_check: number | null
  last_check_reason: CheckReason | null
  next_reminder: number | null
  last_event: DeliveryEvent | null
  zone_drawn: boolean
  people_now: number
  vehicle_now: Vehicle
}
type DeliveriesState = {
  waiting_now?: number
  today?: { delivered: number; picked_up: number; taken: number; reminders: number; checks: number }
  counted_by?: {
    method: Method
    adapter: string | null
    task: string | null
    quality: 'good' | 'fair' | 'proxy' | 'none'
    /** The whole sentence — for the catalog view and the API. */
    note: string
    /** Just the timer clause, which is all this page is missing. */
    cadence?: string
  }
  hours?: { start: string; end: string } | null
  per_camera?: CameraRow[]
  events?: DeliveryEvent[]
  recent?: { message: string; time: number; level: string; camera?: string }[]
  needs_zone?: string[]
}
type Camera = { id: number; name: string }

/* ----------------------------- Helpers ------------------------------ */

function idFromHandle(handle: string): number | null {
  const m = /^cam-?(\d+)$/.exec(handle)
  return m ? Number(m[1]) : null
}

/** Unix seconds → "14:02". Always 24-hour, because the app's expected
 *  delivery hours arrive as "HH:MM" and the two must read the same way
 *  side by side. */
function hhmm(ts: number | null | undefined): string {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

function ago(t: Translate, ts: number | null | undefined): string {
  if (!ts) return t('deliveries.ago.never')
  const age = Math.max(0, Date.now() / 1000 - ts)
  if (age < 60) return t('deliveries.ago.justNow')
  if (age < 3600) return t('deliveries.ago.minutes', { n: Math.floor(age / 60) })
  if (age < 86400) return t('deliveries.ago.hours', { n: Math.floor(age / 3600) })
  return t('deliveries.ago.days', { n: Math.floor(age / 86400) })
}

/** 1320 → "22 min", 5400 → "1 h 30 min", 40 → "40 s". */
function span(t: Translate, s: number | null | undefined): string {
  const v = Math.max(0, Math.floor(s ?? 0))
  if (v < 60) return t('deliveries.span.seconds', { n: v })
  if (v < 3600) return t('deliveries.span.minutes', { n: Math.floor(v / 60) })
  const h = Math.floor(v / 3600)
  const m = Math.floor((v % 3600) / 60)
  return m ? t('deliveries.span.hoursMinutes', { h, m }) : t('deliveries.span.hours', { h })
}

// One table per vocabulary, so the door card, the timeline dot and the
// stat row can never disagree about what "taken" looks like.
const KIND_UI: Record<EventKind, { labelKey: string; color: string }> = {
  delivered:   { labelKey: 'deliveries.kind.delivered',  color: 'var(--accent)' },
  picked_up:   { labelKey: 'deliveries.kind.collected',  color: 'var(--ok)' },
  taken:       { labelKey: 'deliveries.kind.taken',      color: 'var(--danger)' },
  reminder:    { labelKey: 'deliveries.kind.reminder',   color: 'var(--text-dim)' },
  cleared:     { labelKey: 'deliveries.kind.cleared',    color: 'var(--text-dim)' },
  false_alarm: { labelKey: 'deliveries.kind.notAPackage', color: 'var(--text-dim)' },
}

const STATE_UI: Record<DoorState, {
  labelKey: string
  variant: 'destructive' | 'warning' | 'neutral' | 'success' | 'info'
  hintKey: string
}> = {
  clear: {
    labelKey: 'deliveries.state.clear', variant: 'success',
    hintKey: 'deliveries.state.clearHint',
  },
  waiting: {
    labelKey: 'deliveries.state.waiting', variant: 'warning',
    hintKey: 'deliveries.state.waitingHint',
  },
  'reminder-due': {
    labelKey: 'deliveries.state.reminderDue', variant: 'destructive',
    hintKey: 'deliveries.state.reminderDueHint',
  },
  snoozed: {
    labelKey: 'deliveries.state.snoozed', variant: 'neutral',
    hintKey: 'deliveries.state.snoozedHint',
  },
  acknowledged: {
    labelKey: 'deliveries.state.acknowledged', variant: 'info',
    hintKey: 'deliveries.state.acknowledgedHint',
  },
}

// Translation keys, read through t() where shown.
const WHO_LABEL: Record<WhoKind, string> = {
  courier: 'deliveries.who.courier', known: 'deliveries.who.known', owner: 'deliveries.who.owner',
  stranger: 'deliveries.who.stranger', unknown: 'deliveries.who.unknown', operator: 'deliveries.who.operator',
}

const METHOD_LABEL: Record<Method, string> = {
  package_detection: 'deliveries.method.packageDetection',
  object_detection: 'deliveries.method.objectDetection',
  vqa: 'deliveries.method.vqa',
  tier0_proxy: 'deliveries.method.tier0Proxy',
  operator: 'deliveries.method.operator',
  none: 'deliveries.method.none',
}

function methodLabel(t: Translate, method: Method): string {
  return METHOD_LABEL[method] ? t(METHOD_LABEL[method]) : method
}

const CHECK_REASON: Record<CheckReason, string> = {
  'person-left': 'deliveries.checkReason.personLeft',
  scheduled: 'deliveries.checkReason.scheduled',
  action: 'deliveries.checkReason.action',
  vehicle: 'deliveries.checkReason.vehicle',
  startup: 'deliveries.checkReason.startup',
}

const VEHICLE_LABEL: Record<NonNullable<Vehicle>, string> = {
  truck: 'deliveries.vehicle.truck', car: 'deliveries.vehicle.car', van: 'deliveries.vehicle.van',
}
const VEHICLE_OUTSIDE: Record<NonNullable<Vehicle>, string> = {
  truck: 'deliveries.vehicleOutside.truck', car: 'deliveries.vehicleOutside.car', van: 'deliveries.vehicleOutside.van',
}

function vehicleLabel(t: Translate, vehicle: NonNullable<Vehicle>): string {
  return VEHICLE_LABEL[vehicle] ? t(VEHICLE_LABEL[vehicle]) : vehicle
}

function VehicleIcon({ vehicle, size = 13 }: { vehicle: Vehicle; size?: number }) {
  if (!vehicle) return null
  return vehicle === 'car' ? <Car size={size} aria-hidden /> : <Truck size={size} aria-hidden />
}

/** "courier · van" / "Ravi" — the name when we have one, else the kind. */
function whoLabel(t: Translate, who: Who): string {
  return who.name ? who.name : WHO_LABEL[who.kind] ? t(WHO_LABEL[who.kind]) : who.kind
}

/* ------------------------------ Page ------------------------------ */

export function Deliveries() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [viewing, setViewing] = useState<InboxAlert | null>(null)

  const appsQuery = useQuery({
    queryKey: ['apps'],
    queryFn: async () => {
      const { data } = await apiService.getApps()
      return (Array.isArray(data) ? data : []) as RegisteredApp[]
    },
    retry: 0,
  })
  const app = findDeliveriesApp(appsQuery.data)

  const statusQuery = useQuery({
    queryKey: ['app-status', app?.id],
    queryFn: async () => {
      const { data } = await apiService.getAppStatus(app!.id)
      return data as { state?: DeliveriesState }
    },
    enabled: Boolean(app),
    retry: 0,
    // A door check takes a few seconds; an operator who pressed "Check
    // now" should see the count move without reloading.
    refetchInterval: 5000,
  })
  const state: DeliveriesState = statusQuery.data?.state ?? {}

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

  // One mutation, keyed by camera, so only the door being acted on greys
  // its buttons out — the other doors stay usable.
  const act = useMutation({
    mutationFn: async ({ action, params }: { action: string; params: Record<string, unknown> }) =>
      apiService.invokeAppAction(app!.id, action, params),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['app-status', app?.id] }),
  })
  const run = (action: string, params: Record<string, unknown>) => act.mutate({ action, params })
  const busyCamera = act.isPending ? (act.variables?.params.camera as string | undefined) : undefined

  const rows = state.per_camera ?? []
  const events = state.events ?? []
  const needsZone = state.needs_zone ?? []
  const today = state.today ?? { delivered: 0, picked_up: 0, taken: 0, reminders: 0, checks: 0 }
  const waiting = state.waiting_now ?? rows.reduce((n, r) => n + r.count, 0)
  const oldestSince = rows
    .map((r) => r.present_since)
    .filter((v): v is number => typeof v === 'number' && v > 0)
    .sort((a, b) => a - b)[0]

  // The alarms carry the photographs (before / after / person / scene);
  // the app's events carry the story. They are joined loosely — same
  // camera, within 90 s — because the alert is fired after the check
  // that produced the event finishes, and the two clocks are not the
  // same one. Ninety seconds is wider than any check takes and narrower
  // than two deliveries at the same door ever are.
  const alarms = useAlarmsList({
    queryKeyPrefix: 'deliveries-alarms', sourceName: SOURCE,
    unacked: false, severity: null, page: 1, pageSize: 50, skip: 0,
  })
  const alarmFor = useMemo(() => {
    const list = alarms.rows.filter((a) => a.source_name === SOURCE && a.images?.length)
    return (ev: DeliveryEvent): InboxAlert | undefined => {
      let best: InboxAlert | undefined
      let bestGap = 91
      for (const a of list) {
        if (a.camera_id !== ev.camera) continue
        const iso = alarmSeenIso(a)
        if (!iso) continue
        const gap = Math.abs(new Date(iso).getTime() / 1000 - ev.time)
        if (gap < bestGap) { best = a; bestGap = gap }
      }
      return best
    }
  }, [alarms.rows])

  if (appsQuery.isError) {
    return (
      <section className="space-y-4">
        <PageHeader title={t('deliveries.title')} description={t('deliveries.description')} />
        <AppQueryError kind="apps" error={appsQuery.error} onRetry={() => appsQuery.refetch()} />
      </section>
    )
  }

  if (!appsQuery.isPending && !app) {
    return (
      <section className="space-y-4">
        <PageHeader title={t('deliveries.title')} description={t('deliveries.description')} />
        <EmptyState
          icon={<Package size={28} />}
          title={t('deliveries.noApp')}
          description={t('deliveries.noAppDescription')}
        />
      <AppCamerasCard app={app} />
      </section>
    )
  }

  const counted = state.counted_by
  const hours = state.hours

  return (
    <section className="space-y-4">
      <AppPageHeader
        app={app}
        title={t('deliveries.title')}
        description={t('deliveries.description')}
        actions={
          <>
            <Button size="sm" variant="outline" onClick={() => statusQuery.refetch()}>
              <RefreshCw size={14} /> {t('deliveries.refresh')}
            </Button>
            {app && (
              <AppConfigureButton app={app} size="sm" variant="outline" label={t('common.configure')} />
            )}
          </>
        }
      />

      {/* ── Headline ── */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <Stat icon={<Package size={16} />} value={waiting} label={t('deliveries.waitingNow')}
              sub={oldestSince ? t('deliveries.since', { time: hhmm(oldestSince) }) : undefined}
              tone={waiting > 0 ? 'warn' : undefined} />
        <Stat icon={<PackageCheck size={16} />} value={today.delivered} label={t('deliveries.deliveredToday')} />
        <Stat icon={<PackageOpen size={16} />} value={today.picked_up} label={t('deliveries.collectedToday')} />
        <Stat icon={today.taken > 0 ? <UserX size={16} /> : <PackageX size={16} />} value={today.taken}
              label={t('deliveries.taken')} tone={today.taken > 0 ? 'danger' : undefined}
              title={t('deliveries.takenHint')} />
      </div>

      {/* ── How packages are counted ── */}
      {counted && (
        <CountedBy counted={counted} hours={hours ?? null} checks={today.checks} />
      )}

      {needsZone.length > 0 && app && (
        <div className="border border-[var(--warn)]/40 bg-[var(--warn)]/5 px-3 py-2 text-sm flex items-start gap-2">
          <PenLine size={14} className="text-[var(--warn)] shrink-0 mt-1" />
          <span className="flex-1">
            {rich(
              t(needsZone.length === 1 ? 'deliveries.needsZone.one' : 'deliveries.needsZone.other', { count: needsZone.length }),
              { doors: () => <b>{needsZone.map(cameraName).join(', ')}</b> },
            )}
          </span>
          <AppConfigureButton app={app} variant="link" className="shrink-0 text-[var(--accent)] underline" label={t('deliveries.drawIt')} />
        </div>
      )}

      {/* ── Doors ── */}
      {statusQuery.isError ? (
        <AppQueryError kind="status" error={statusQuery.error} onRetry={() => statusQuery.refetch()} />
      ) : statusQuery.isPending ? (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
          <Skeleton className="h-64" /><Skeleton className="h-64" /><Skeleton className="h-64" />
        </div>
      ) : rows.length === 0 ? (
        <EmptyState
          icon={<CameraIcon size={24} />}
          title={t('deliveries.noDoorCameras')}
          description={t('deliveries.noDoorCamerasDescription')}
          action={app ? <AppConfigureButton app={app} variant="primary" label={t('common.configure')} /> : undefined}
        />
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
          {rows.map((r) => (
            <DoorCard key={r.camera} row={r} name={cameraName(r.camera)}
                      busy={busyCamera === r.camera} run={run} />
          ))}
        </div>
      )}

      {/* ── Timeline ── */}
      <Card>
        <CardHeader>
          <Clock size={16} className="text-[var(--text-dim)]" />
          <CardTitle>{t('deliveries.timeline')}</CardTitle>
          <span className="text-xs text-[var(--text-dim)]">{t('deliveries.timelineSub')}</span>
          {statusQuery.isFetching && <span className="ml-auto text-xs text-[var(--text-dim)]">{t('common.updating')}</span>}
        </CardHeader>
        <CardContent>
          {statusQuery.isError ? null : statusQuery.isPending ? (
            <Skeleton className="h-24" />
          ) : events.length === 0 ? (
            <div className="text-sm text-[var(--text-dim)] py-4 text-center">
              {hours
                ? t('deliveries.nothingTodayHours', { start: hours.start, end: hours.end })
                : t('deliveries.nothingToday')}
            </div>
          ) : (
            <ol className="divide-y divide-[var(--border)]">
              {events.map((ev) => (
                <EventRow key={ev.id} ev={ev} name={cameraName(ev.camera)}
                          alert={alarmFor(ev)} onView={setViewing} />
              ))}
            </ol>
          )}
        </CardContent>
      </Card>

      {viewing && <AlarmEvidenceViewer alert={viewing} onClose={() => setViewing(null)} />}
    </section>
  )
}

/* ----------------------------- Pieces ----------------------------- */

function CountedBy({ counted, hours, checks }: {
  counted: NonNullable<DeliveriesState['counted_by']>
  hours: { start: string; end: string } | null
  checks: number
}) {
  const { t } = useTranslation()
  const method = methodLabel(t, counted.method)
  const engine = counted.adapter ?? counted.task
  const quality = counted.quality
  // The badge explains itself on hover; the text after it only says
  // what the app cannot know about itself (why proxy counting is weak).
  const QUALITY: Record<typeof quality, { label: string; variant: 'success' | 'neutral' | 'warning' | 'destructive'; hint: string }> = {
    good: { label: t('deliveries.quality.good'), variant: 'success', hint: t('deliveries.quality.goodHint') },
    fair: { label: t('deliveries.quality.fair'), variant: 'neutral', hint: t('deliveries.quality.fairHint') },
    proxy: {
      label: t('deliveries.quality.proxy'), variant: 'warning',
      hint: t('deliveries.quality.proxyHint'),
    },
    none: { label: t('deliveries.quality.none'), variant: 'destructive', hint: t('deliveries.noSkill') },
  }
  const q = QUALITY[quality] ?? QUALITY.none

  if (quality === 'none') {
    return (
      <div className="border border-[var(--danger)]/40 bg-[var(--danger)]/5 px-3 py-2 text-sm flex flex-wrap items-center gap-2">
        <AlertTriangle size={14} className="text-[var(--danger)]" />
        <span>
          {rich(t('deliveries.noSkillBanner'), { b: (c) => <b>{c}</b> })}
        </span>
        <Link to="/ai-adapters" className="ml-auto text-[var(--accent)] underline">{t('nav.aiAdapters')}</Link>
      </div>
    )
  }
  return (
    <div className="text-sm text-[var(--text-dim)] flex items-start gap-2 px-1">
      <ScanSearch size={14} className="shrink-0 mt-1" />
      <p className="m-0">
        <Badge variant={q.variant} title={q.hint} className="mr-2 align-middle">{q.label}</Badge>
        {rich(
          t('deliveries.countedBy', {
            detail: engine ? ` (${method})` : '',
            hours: hours ? `, ${hours.start}–${hours.end}` : '',
          }),
          { engine: () => <b className="text-[var(--text)]">{engine ?? method}</b> },
        )}
        {/* The app's own CADENCE, so the page never claims an interval
            the operator has since changed — and not `note`, which is
            the whole sentence and printed this panel twice. */}
        {counted.cadence ? ` ${t('deliveries.checkedCadence', { cadence: counted.cadence })}` : ''}
        {checks > 0 ? ` ${t(checks === 1 ? 'deliveries.checksToday.one' : 'deliveries.checksToday.other', { count: checks })}` : ''}
        {quality === 'proxy' && (
          <span className="text-xs">
            {' '}{t('deliveries.proxyNote')}
          </span>
        )}
      </p>
    </div>
  )
}

/** One door: the live picture with the count on it, its state, and the
 *  actions that make sense in that state. */
function DoorCard({ row: r, name, busy, run }: {
  row: CameraRow
  name: string
  busy: boolean
  run: (action: string, params: Record<string, unknown>) => void
}) {
  const { t } = useTranslation()
  const ui = STATE_UI[r.state] ?? STATE_UI.clear
  const camId = idFromHandle(r.camera)
  const hasPackages = r.count > 0
  const remindersOn = r.state === 'waiting' || r.state === 'reminder-due'
  const p = { camera: r.camera }
  const last = r.last_event
  return (
    <Card className={r.state === 'reminder-due' ? 'border-[var(--warn)]/60' : undefined}>
      <div className="relative">
        <Snapshot cameraId={camId} alt={t('deliveries.liveViewOf', { name })} className="aspect-video w-full rounded-t" />
        {hasPackages && (
          <div className="absolute left-2 top-2 rounded-full bg-black/70 px-2.5 py-1 text-xs text-white flex items-center gap-1.5"
               aria-label={t(r.count === 1 ? 'deliveries.packagesWaiting.one' : 'deliveries.packagesWaiting.other', { count: r.count })}>
            <Package size={13} aria-hidden />
            <b className="tabular-nums">{r.count}</b>
            {r.present_since && <span className="opacity-80">{t('deliveries.since', { time: hhmm(r.present_since) })}</span>}
          </div>
        )}
        {(r.people_now > 0 || r.vehicle_now) && (
          <div className="absolute right-2 top-2 flex items-center gap-1.5 rounded-full bg-black/70 px-2 py-1 text-xs text-white">
            {r.people_now > 0 && (
              <span className="flex items-center gap-0.5" title={t('deliveries.atDoorNow', { count: r.people_now })}
                    aria-label={t(r.people_now === 1 ? 'deliveries.peopleAtDoor.one' : 'deliveries.peopleAtDoor.other', { count: r.people_now })}>
                <User size={13} aria-hidden />{r.people_now}
              </span>
            )}
            {r.vehicle_now && (
              <span title={t(VEHICLE_OUTSIDE[r.vehicle_now] ?? 'deliveries.vehicleOutside.other')} aria-label={t(VEHICLE_OUTSIDE[r.vehicle_now] ?? 'deliveries.vehicleOutside.other')}>
                <VehicleIcon vehicle={r.vehicle_now} />
              </span>
            )}
          </div>
        )}
      </div>
      <CardHeader>
        <CardTitle className="truncate">{name}</CardTitle>
        <Badge variant={ui.variant} title={t(ui.hintKey)}>
          {r.state === 'snoozed' && r.snoozed_until
            ? t('deliveries.state.snoozedUntil', { time: hhmm(r.snoozed_until) })
            : t(ui.labelKey)}
        </Badge>
        {!r.zone_drawn && <Badge variant="warning" title={t('deliveries.noZoneHint')}>{t('deliveries.noZone')}</Badge>}
      </CardHeader>
      <CardContent className="space-y-2">
        <div className="text-xs text-[var(--text-dim)]">
          {r.last_check_reason
            ? t('deliveries.lastCheckedReason', {
                when: ago(t, r.last_check),
                reason: CHECK_REASON[r.last_check_reason] ? t(CHECK_REASON[r.last_check_reason]) : r.last_check_reason,
              })
            : t('deliveries.lastChecked', { when: ago(t, r.last_check) })}
          {r.next_reminder && remindersOn ? ` · ${t('deliveries.reminderAt', { time: hhmm(r.next_reminder) })}` : ''}
        </div>
        {last ? (
          <div className="text-sm flex items-center gap-1.5 min-w-0">
            <span className="h-2 w-2 rounded-full shrink-0" style={{ background: KIND_UI[last.kind]?.color }} aria-hidden />
            <span className="truncate">
              {t('deliveries.lastEventLine', {
                kind: KIND_UI[last.kind] ? t(KIND_UI[last.kind].labelKey) : last.kind,
                time: hhmm(last.time),
                who: whoLabel(t, last.who),
              })}
              {last.vehicle ? ` · ${vehicleLabel(t, last.vehicle)}` : ''}
              {last.kind === 'taken' && last.severity === 'high' ? ` · ${t('deliveries.high')}` : ''}
            </span>
          </div>
        ) : (
          <div className="text-sm text-[var(--text-dim)]">{t('deliveries.noDeliveriesYet')}</div>
        )}
        <div className="flex flex-wrap gap-1.5 pt-1">
          {hasPackages && (
            <Button size="sm" variant="primary" disabled={busy} onClick={() => run('picked_up', p)}
                    title={t('deliveries.collectedHint')}>
              <PackageOpen size={14} /> {t('deliveries.kind.collected')}
            </Button>
          )}
          {hasPackages && (
            <Button size="sm" variant="outline" disabled={busy} onClick={() => run('not_a_package', p)}
                    title={t('deliveries.notAPackageHint')}>
              <PackageX size={14} /> {t('deliveries.kind.notAPackage')}
            </Button>
          )}
          {remindersOn && (
            <Button size="sm" variant="outline" disabled={busy} onClick={() => run('snooze', { ...p, minutes: 60 })}
                    title={t('deliveries.snoozeHint')}>
              <BellOff size={14} /> {t('deliveries.snooze1h')}
            </Button>
          )}
          {remindersOn && (
            <Button size="sm" variant="outline" disabled={busy} onClick={() => run('acknowledge', p)}
                    title={t('deliveries.acknowledgeHint')}>
              <Eye size={14} /> {t('common.acknowledge')}
            </Button>
          )}
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => run('check_now', p)}
                  title={t('deliveries.checkNowHint')}>
            <RefreshCw size={14} className={busy ? 'animate-spin' : undefined} /> {t('deliveries.checkNow')}
          </Button>
        </div>
      </CardContent>
    </Card>
  )
}

/** One line of the story, with the photographs if an alarm carried them. */
function EventRow({ ev, name, alert, onView }: {
  ev: DeliveryEvent
  name: string
  alert: InboxAlert | undefined
  onView: (a: InboxAlert) => void
}) {
  const { t } = useTranslation()
  const ui = KIND_UI[ev.kind] ?? KIND_UI.cleared
  const isTaken = ev.kind === 'taken'
  const reasons = ev.who.reasons?.length ? ev.who.reasons.join(' · ') : null
  const pair = alert && ['before', 'after'].filter((n) => alert.images.includes(n))
  return (
    <li className="py-2 flex items-start gap-3 text-sm">
      <span className="mt-1.5 h-2.5 w-2.5 rounded-full shrink-0" style={{ background: ui.color }}
            role="img" aria-label={t(ui.labelKey)} />
      <span className="tabular-nums text-[var(--text-dim)] shrink-0 w-11 whitespace-nowrap">{hhmm(ev.time)}</span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
          {/* One sentence, so a translator can reorder "what, where, who". */}
          {rich(
            t(ev.kind !== 'reminder' && ev.kind !== 'cleared' ? 'deliveries.eventLineBy' : 'deliveries.eventLine'),
            {
              kind: () => <span className={`font-medium ${isTaken ? 'text-[var(--danger)]' : ''}`}>{t(ui.labelKey)}</span>,
              dim: (c) => <span className="text-[var(--text-dim)]">{c}</span>,
              name: () => <span className="truncate max-w-[12rem]">{name}</span>,
              who: () => <span className={ev.who.kind === 'stranger' ? 'text-[var(--danger)]' : ''}>{whoLabel(t, ev.who)}</span>,
            },
          )}
          {ev.vehicle && (
            <span className="text-[var(--text-dim)] flex items-center gap-1"><VehicleIcon vehicle={ev.vehicle} /> {vehicleLabel(t, ev.vehicle)}</span>
          )}
          {isTaken && ev.severity === 'high' && <Badge variant="destructive">{t('deliveries.high')}</Badge>}
          <span className="text-xs text-[var(--text-dim)] tabular-nums flex items-center gap-1"
                title={t('deliveries.countBeforeAfter')}>
            {ev.count_before} <ArrowRight size={11} aria-label={t('deliveries.countTo')} /> {ev.count_after}
          </span>
          {ev.kind === 'picked_up' && ev.dwell_seconds != null && (
            <span className="text-xs text-[var(--text-dim)]">{t('deliveries.waited', { span: span(t, ev.dwell_seconds) })}</span>
          )}
          <Badge variant="neutral" className="ml-auto"
                 title={ev.confidence != null
                   ? t('deliveries.countedByMethodConfidence', { method: methodLabel(t, ev.method), percent: Math.round(ev.confidence * 100) })
                   : t('deliveries.countedByMethod', { method: methodLabel(t, ev.method) })}>
            {methodLabel(t, ev.method)}
          </Badge>
        </div>
        {reasons && <div className="text-xs text-[var(--text-dim)] mt-0.5">{reasons}</div>}
      </div>
      {alert && pair && pair.length > 0 && (
        <button
          type="button"
          onClick={() => onView(alert)}
          aria-label={t(pair.length === 2 ? 'deliveries.openPhotos' : 'deliveries.openPhoto')}
          title={t('deliveries.openPhotographs')}
          className="flex items-center gap-1 shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
        >
          {pair.map((n, i) => (
            <span key={n} className="flex items-center gap-1">
              {i > 0 && <ArrowRight size={11} className="text-[var(--text-dim)]" aria-hidden />}
              <AuthedImage
                queryKey={['alert-image', alert.id, n]}
                fetchBlob={(signal) => alertsInboxService.getAlertImage(alert.id, n, signal)}
                alt={t(n === 'before' ? 'deliveries.photoBefore' : 'deliveries.photoAfter')}
                className="h-10 w-16 object-cover border border-[var(--border)]"
              />
            </span>
          ))}
        </button>
      )}
    </li>
  )
}

/** The camera's current frame, refreshed every 30 s. The endpoint needs
 *  the JWT header, so it goes through the api client and an objectURL
 *  like every other snapshot on the site; the query key is shared with
 *  the App Catalog editors so the same still is not fetched twice. */
function Snapshot({ cameraId, alt, className }: { cameraId: number | null; alt: string; className?: string }) {
  const query = useQuery({
    queryKey: ['camera-snapshot', cameraId],
    queryFn: async () => (await apiService.getCameraSnapshot(cameraId!)).data as Blob,
    enabled: cameraId != null,
    retry: 0,
    staleTime: 30_000,
    refetchInterval: 30_000,
  })
  const { t } = useTranslation()
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    const blob = query.data
    if (!(blob instanceof Blob)) { setUrl(null); return }
    const next = URL.createObjectURL(blob)
    setUrl(next)
    return () => URL.revokeObjectURL(next)
  }, [query.data])
  return (
    <div className={`flex items-center justify-center overflow-hidden bg-black ${className ?? ''}`}>
      {url
        ? <img src={url} alt={alt} className="h-full w-full object-cover" />
        : query.isError || cameraId == null
          ? <CameraOff size={20} className="text-[var(--text-dim)]" aria-label={t('deliveries.noPicture')} />
          : <CameraIcon size={20} className="text-[var(--text-dim)] opacity-50 animate-pulse" aria-label={t('deliveries.loadingPicture')} />}
    </div>
  )
}

function Stat({ icon, value, label, sub, tone, title }: {
  icon: React.ReactNode; value: React.ReactNode; label: string; sub?: string; tone?: 'warn' | 'danger'; title?: string
}) {
  const color = tone === 'danger' ? 'text-[var(--danger)]' : tone === 'warn' ? 'text-[var(--warn)]' : ''
  return (
    <Card>
      <CardContent className="flex items-center gap-3 py-3">
        <span className="text-[var(--text-dim)]" title={title}>{icon}</span>
        <div className="min-w-0">
          <div className={`text-xl font-semibold leading-none tabular-nums ${color}`}>{value}</div>
          <div className="text-xs text-[var(--text-dim)] mt-1 truncate" title={title}>{label}</div>
          {/* Its own line, so "since 14:02" survives a narrow tile — it is
              the one number a homeowner reads off this row. */}
          {sub && <div className="text-[11px] text-[var(--text-dim)] opacity-80 truncate">{sub}</div>}
        </div>
      </CardContent>
    </Card>
  )
}
