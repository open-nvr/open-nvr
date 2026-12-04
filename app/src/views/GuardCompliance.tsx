/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

// Entry-screening compliance: how consistently the guard follows the
// scanning procedure, and who was flagged by the wand.
//
// The page answers two different questions for two different people,
// and keeps them apart:
//
//   "is my team doing the procedure?"   — the rate, the trend, per guard
//   "who did the scanner find?"         — the flagged screenings, with photos
//
// The figure is complete scans over ALL screenings, which is why the
// clean ones are recorded too. A period with nothing screened shows a
// dash, never 100%: nobody walked past that camera, and a green tile
// over an empty day is a number someone would act on.

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { AlertTriangle, Download, FileText, Settings2, UserCheck } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { apiService } from '../lib/apiService'
import { extractApiError } from '../lib/apiError'
import { useSnackbar } from '../components/Snackbar'
import { AuthedImage } from '../components/AuthedImage'
import {
  Badge, Button, Card, CardContent, EmptyState, Skeleton,
  type BadgeVariant,
} from '../components/ui'
import { DataTable, type Column } from '../components/ui/DataTable'
import { Pagination } from '../components/ui/Pagination'
import { SegmentedControl } from '../components/ui/SegmentedControl'
import { usePagination } from '../hooks/usePagination'
import { APP_VERTICALS, manifestProvides } from '../lib/appVerticals'
import { AppConfigModal, type RegisteredApp } from './AppCatalog'
import { AppPageHeader } from './apps/AppSetup'
import { AppCamerasCard } from './apps/AppCamerasCard'
import { useDateFormat } from '../i18n'
import { useAppCameras } from './apps/CameraPicker'
import { LiveWall } from './guardscan/LiveWall'
import { ComplianceRing, HourChart, OutcomeBar } from './guardscan/Charts'
import { ScreeningReview } from './guardscan/ScreeningReview'
import {
  complianceStatus, OUTCOME_TEXT, seconds, shortSurface, surfacesOf, VERDICT_COLOUR, VERDICT_ORDER,
} from './guardscan/screeningFormat'
import { ScreeningReport } from './guardscan/ScreeningReport'
import {
  guardScanService, VERDICT_LABEL,
  type ComplianceReport, type Screening, type Tally,
} from '../services/guardScanService'

export const GUARD_SCAN_CAPABILITY = 'guard_scan'

// The same row the nav and the catalog read, so "the app that lights up
// this page" means one thing everywhere — including for installs whose
// manifest predates `provides` and is matched on `requires_tasks`.
const GUARD_VERTICAL = APP_VERTICALS.find(
  (v) => v.capability === GUARD_SCAN_CAPABILITY)!

const VERDICT_BADGE: Record<string, BadgeVariant> = {
  compliant: 'success',
  partial: 'warning',
  incomplete: 'destructive',
  no_scan: 'critical',
}

// The report groups screenings the app could not attribute under this
// exact string (server/routers/guardscan.py). Until a duty roster
// exists it is EVERY row, and a "By guard" table whose only line is
// "unidentified" reads as a broken page rather than as missing setup.
const NO_GUARD = 'unidentified'

// How the list and the live column share the width, remembered per
// browser: whoever audits wants rows, whoever watches the door wants the
// picture, and it is not our place to decide which.
const SPLIT_KEY = 'opennvr.guardscan.split2'

/** Read a remembered setting. Private mode THROWS rather than
 *  returning null, so every read needs the guard. */
function recall(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function remember(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // Not remembering a preference is not an error.
  }
}

function recallNumber(key: string, fallback: number, lo: number, hi: number): number {
  const n = Number(recall(key))
  return Number.isFinite(n) && n >= lo && n <= hi ? n : fallback
}

//: Neither pane may be squeezed to uselessness: a table under about
//: half the row cannot show its columns, and a live column under a
//: quarter is too small to see a wand.
const SPLIT_MIN = 50
const SPLIT_MAX = 78

const PERIODS = [
  { value: 'day', label: 'Daily' },
  { value: 'week', label: 'Weekly' },
  { value: 'month', label: 'Monthly' },
]
const RANGES = [
  { value: '1', label: 'Today' },
  { value: '7', label: '7 days' },
  { value: '30', label: '30 days' },
  { value: '90', label: '90 days' },
]

type CameraRow = { id: number; name: string }

function pct(value: number | null): string {
  return value === null || value === undefined ? '—' : `${value}%`
}

/**
 * The window the whole page covers, as the API wants it. Computed at
 * request time rather than held in state, so the query key stays `days`
 * and a re-render never invents a new range.
 */
function since(days: number): string {
  return new Date(Date.now() - days * 86_400_000).toISOString()
}

export default function GuardCompliance() {
  const { showError, showSuccess } = useSnackbar()
  const { user: me } = useAuth()
  const [period, setPeriod] = useState<'day' | 'week' | 'month'>('day')
  const [days, setDays] = useState(7)
  // What the operator is looking for. "Not complete" is the reason this
  // list exists: on a busy door the handful that went wrong sit tens of
  // rows below everything that went right.
  // "To review" is the field's queue: screenings nobody has yet checked
  // against the recording, which is how the rule learns where it is wrong.
  const [show, setShow] = useState<Show>('all')
  const [cameraId, setCameraId] = useState<number | ''>('')
  // The screening under review. Held as the record, not an index: the
  // list re-polls every 15 s and a new screening at the top would shift
  // every index under the reviewer.
  const [viewing, setViewing] = useState<Screening | null>(null)
  // Set when Next/Previous ran off this page: once the neighbouring page
  // arrives, open its first (or last) row.
  const [landing, setLanding] = useState<'first' | 'last' | null>(null)
  const [exporting, setExporting] = useState(false)
  const [configOpen, setConfigOpen] = useState(false)
  const [reportOpen, setReportOpen] = useState(false)
  const [split, setSplit] = useState(() => recallNumber(SPLIT_KEY, 66, SPLIT_MIN, SPLIT_MAX))
  const rowRef = useRef<HTMLDivElement>(null)

  const startDrag = useCallback((down: React.PointerEvent) => {
    const row = rowRef.current
    if (!row) return
    down.preventDefault()
    // Capture on the handle, so a fast drag that outruns the pointer
    // keeps resizing instead of dropping the gesture over the table.
    const handle = down.currentTarget as HTMLElement
    handle.setPointerCapture(down.pointerId)
    const move = (e: PointerEvent) => {
      const box = row.getBoundingClientRect()
      if (box.width <= 0) return
      const at = ((e.clientX - box.left) / box.width) * 100
      setSplit(Math.round(Math.min(SPLIT_MAX, Math.max(SPLIT_MIN, at))))
    }
    const up = () => {
      handle.releasePointerCapture(down.pointerId)
      handle.removeEventListener('pointermove', move)
      handle.removeEventListener('pointerup', up)
      setSplit((at) => { remember(SPLIT_KEY, String(at)); return at })
    }
    handle.addEventListener('pointermove', move)
    handle.addEventListener('pointerup', up)
  }, [])

  const rows = usePagination(25, 'guard-screenings')
  const tz = useMemo(() => -new Date().getTimezoneOffset(), [])

  const camerasQuery = useQuery({
    queryKey: ['cameras'],
    queryFn: async () => {
      const { data } = await apiService.getCameras()
      const list = Array.isArray(data) ? data : (data as any)?.cameras
      return (Array.isArray(list) ? list : []) as CameraRow[]
    },
    retry: 0,
  })
  const cameraName = (id: number | null) =>
    id == null ? '—' : camerasQuery.data?.find((c) => c.id === id)?.name ?? `cam${id}`

  // Which app owns this page, so Configure can open its form here
  // rather than sending the operator to hunt through the App Catalog.
  const appsQuery = useQuery({
    queryKey: ['apps'],
    queryFn: async () => {
      const { data } = await apiService.getApps()
      const list = Array.isArray(data) ? data : (data as any)?.apps
      return (Array.isArray(list) ? list : []) as RegisteredApp[]
    },
    retry: 0,
  })
  const guardApp = (appsQuery.data ?? []).find(
    (a) => manifestProvides(a.manifest, GUARD_VERTICAL))
  const canConfigure = !!me?.is_superuser

  // The cameras this app was picked for. Live video is offered only for
  // those: another camera's picture beside this app's screenings would
  // be a door the app is not watching. The COUNT on the app row is not
  // limited to what this user may see, so "nothing picked" is decided
  // from it and never from a list that is merely hidden from this user.
  const takesPicks = !!guardApp && guardApp.camera_picker !== false
  const picksQuery = useAppCameras(guardApp?.id ?? '', takesPicks)
  const pickedCameras = useMemo(
    () => (picksQuery.data?.cameras ?? []).filter((c) => c.picked)
      .map((c) => ({ id: c.id, name: c.name })),
    [picksQuery.data],
  )
  // The page's camera choice: this app's selected cameras; and a camera
  // still chosen after it was deselected stays listed, so the select
  // never shows a value it has no option for.
  const cameraOptions = useMemo(() => {
    const base = takesPicks && picksQuery.data
      ? [...pickedCameras]
      : (camerasQuery.data ?? []).map((c) => ({ id: c.id, name: c.name }))
    if (cameraId !== '' && !base.some((c) => c.id === cameraId)) {
      base.push({ id: cameraId, name: camerasQuery.data?.find((c) => c.id === cameraId)?.name ?? `Camera #${cameraId}` })
    }
    return base
  }, [takesPicks, picksQuery.data, pickedCameras, camerasQuery.data, cameraId])
  const nothingPicked = takesPicks && (
    guardApp?.picked_cameras !== undefined
      ? guardApp.picked_cameras === 0
      : !!picksQuery.data && pickedCameras.length === 0)
  const liveEmpty = !takesPicks ? undefined
    : nothingPicked ? 'This app is not watching any camera yet.'
    : picksQuery.isLoading ? 'Loading cameras…'
    : pickedCameras.length === 0 ? "None of this app's cameras are visible to you."
    : undefined

  const report = useQuery({
    queryKey: ['guardscan-report', period, days, tz, cameraId],
    queryFn: async () => (await guardScanService.getReport({
      period, days, tz_offset_minutes: tz,
      ...(cameraId === '' ? {} : { camera_id: cameraId }),
    })).data as ComplianceReport,
    refetchInterval: 30_000,
    // Every one of those values is part of the query KEY, so a new
    // choice is a key with no cached answer. Keeping the previous one on
    // screen means the figures change once, from old to new, instead of
    // emptying to dashes and snapping back.
    placeholderData: keepPreviousData,
  })

  const screenings = useQuery({
    queryKey: ['guardscan-screenings', show, days, cameraId, rows.skip, rows.pageSize],
    queryFn: async () => (await guardScanService.listScreenings({
      limit: rows.pageSize,
      skip: rows.skip,
      // The range governs the list too, not just the figures.
      from: since(days),
      ...(cameraId === '' ? {} : { camera_id: cameraId }),
      ...(show === 'flagged' ? { flagged: true } : {}),
      ...(show === 'problems' ? { outcome: 'problems' as const } : {}),
      ...(show === 'unreviewed' ? { reviewed: false } : {}),
    })).data as { screenings: Screening[]; total: number },
    refetchInterval: 15_000,
    placeholderData: keepPreviousData,
  })

  const list = useMemo(() => screenings.data?.screenings ?? [], [screenings.data])
  const total = screenings.data?.total ?? list.length
  // Every screening is attributed to nobody until a duty roster exists,
  // so the per-guard breakdown is only worth showing once a row names a
  // real person.
  const guards = (report.data?.guards ?? []).filter((g) => g.label !== NO_GUARD)

  // Reviewing: where the open screening sits, and its neighbours — on
  // this page, or the next/previous page when it is at an edge.
  const at = viewing ? list.findIndex((x) => x.id === viewing.id) : -1
  const hasNextPage = rows.skip + list.length < total
  const goNext = at < 0 ? undefined
    : at < list.length - 1 ? () => setViewing(list[at + 1])
    : hasNextPage ? () => { setLanding('first'); rows.setPage(rows.page + 1) }
    : undefined
  const goPrev = at < 0 ? undefined
    : at > 0 ? () => setViewing(list[at - 1])
    : rows.page > 1 ? () => { setLanding('last'); rows.setPage(rows.page - 1) }
    : undefined
  useEffect(() => {
    if (!landing || screenings.isPlaceholderData || list.length === 0) return
    setViewing(landing === 'first' ? list[0] : list[list.length - 1])
    setLanding(null)
  }, [landing, screenings.isPlaceholderData, list])

  // The reviews as labels: what the rule is tuned against (replayed
  // under each candidate rule before one goes live).
  const downloadReviews = async () => {
    try {
      const res = await guardScanService.exportReviews(92)
      const url = URL.createObjectURL(res.data as Blob)
      const a = document.createElement('a')
      a.href = url
      a.download = 'screening-reviews.csv'
      a.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      showError(extractApiError(err, 'Could not export the reviews.'))
    }
  }

  const download = async () => {
    setExporting(true)
    try {
      const res = await guardScanService.exportCsv(days, cameraId === '' ? undefined : cameraId)
      const url = URL.createObjectURL(res.data as Blob)
      const a = document.createElement('a')
      a.href = url
      a.download = cameraId === ''
        ? `screenings-${days}d.csv`
        : `screenings-${days}d-${cameraName(cameraId).replace(/[^\w-]+/g, '_')}.csv`
      a.click()
      URL.revokeObjectURL(url)
      showSuccess('Screenings exported.')
    } catch (err) {
      // A download that silently does nothing is indistinguishable from
      // a browser that blocked it, so say which happened.
      showError(extractApiError(err, 'Could not export the screenings.'))
    } finally {
      setExporting(false)
    }
  }

  const resetPage = () => rows.setPage(1)
  const chooseCamera = (id: number | '') => { setCameraId(id); resetPage() }
  const scope = `app:${guardApp?.id ?? 'guard-scan-compliance'}`

  return (
    // Bounded to the window: the list scrolls inside its card, the page
    // never takes an outer scrollbar. 3rem is the top bar, 2rem the
    // shell's own vertical padding.
    <section className="flex min-h-0 flex-col gap-3" style={{ height: 'calc(100vh - 5rem)' }}>
      <AppPageHeader
        app={guardApp}
        title={
'Entry Screening'
        }
        description="Did the guard scan every person, properly?"
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {/* Page-wide: the figures, the list AND the live view follow it. */}
            <select
              value={cameraId}
              onChange={(e) => chooseCamera(e.target.value === '' ? '' : Number(e.target.value))}
              aria-label="Camera"
              title="Show one camera's screenings, figures and live view"
              className="border border-[var(--border)] bg-[var(--bg-2)] px-2 py-1 text-xs"
            >
              <option value="">All cameras</option>
              {cameraOptions.map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
            <SegmentedControl
              label="Range"
              showLabel={false}
              value={String(days)}
              options={RANGES}
              onChange={(v) => { setDays(Number(v)); resetPage() }}
            />
            {guardApp && canConfigure && (
              <Button variant="outline" size="sm" onClick={() => setConfigOpen(true)}>
                <Settings2 size={13} /> Configure
              </Button>
            )}
            <Button variant="outline" size="sm" onClick={() => setReportOpen(true)}>
              <FileText size={13} /> Report
            </Button>
            <Button variant="outline" size="sm" onClick={download} disabled={exporting}>
              <Download size={13} /> {exporting ? 'Exporting…' : 'CSV'}
            </Button>
            {(report.data?.reviews?.reviewed ?? 0) > 0 && (
              <Button variant="outline" size="sm" onClick={downloadReviews}
                      title="Every review, as labels for tuning the rule">
                <UserCheck size={13} /> Reviews
              </Button>
            )}
          </div>
        }
      >
        {/* Its own row, not in the actions: two camera names and the
            skill note are wide enough to push Configure / Report / CSV
            off the edge of a laptop screen. */}
        <AppCamerasCard app={guardApp} embedded />
      </AppPageHeader>

      <StatsBand
        report={report}
        period={period}
        onPeriod={setPeriod}
        scopeLabel={cameraId === '' ? 'All cameras' : cameraName(cameraId)}
        days={days}
        guardApp={!!guardApp}
        onShowProblems={() => { setShow('problems'); resetPage() }}
        onShowFlagged={() => { setShow('flagged'); resetPage() }}
        onShowUnreviewed={() => { setShow('unreviewed'); resetPage() }}
        cameraName={cameraName}
        selectedCamera={cameraId}
        onCamera={(id) => chooseCamera(id === cameraId ? '' : id)}
      />

      <div ref={rowRef} className="flex min-h-0 flex-1">
        <Card className="flex min-h-0 min-w-0 flex-col overflow-hidden" style={{ width: `${split}%` }}>
          <CardContent className="flex min-h-0 flex-1 flex-col p-0">
            <ScreeningTable
              rows={list}
              query={screenings}
              show={show}
              cameraName={cameraName}
              selectedId={viewing?.id ?? null}
              onOpen={setViewing}
              toolbar={
                <div className="flex flex-wrap items-center gap-2 py-1.5 pl-3">
                  <h3 className="mr-1 text-sm font-semibold">Screenings</h3>
                  <SegmentedControl
                    label="Show"
                    showLabel={false}
                    value={show}
                    options={[
                      { value: 'all', label: 'All' },
                      { value: 'problems', label: 'Not complete' },
                      { value: 'flagged', label: 'Scanner flags' },
                      { value: 'unreviewed', label: 'To review' },
                    ]}
                    onChange={(v) => {
                      setShow(v as Show)
                      resetPage()
                    }}
                  />
                  <div className="ml-auto">
                    <Pagination
                      page={rows.page}
                      pageSize={rows.pageSize}
                      total={screenings.data?.total}
                      rowCount={list.length}
                      hasNext={list.length === rows.pageSize}
                      isFetching={screenings.isFetching}
                      label="screenings"
                      onPageChange={rows.setPage}
                      onPageSizeChange={rows.setPageSize}
                    />
                  </div>
                </div>
              }
            />
          </CardContent>
        </Card>

        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize the list and the live view"
          onPointerDown={startDrag}
          className="group flex w-3 shrink-0 cursor-col-resize items-center justify-center"
        >
          <div className="h-10 w-[3px] rounded bg-[var(--border)] group-hover:bg-[var(--accent)]" />
        </div>

        <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-3">
          {/* Outside any dimming: live video is not report data, and
              fading it whenever the range changes reads as a camera
              dropping out. */}
          <LiveWall
            cameras={pickedCameras}
            layerScope={scope}
            overlayEnabled={guardApp?.overlay_enabled}
            emptyMessage={liveEmpty}
            onPickCameras={nothingPicked && canConfigure ? () => setConfigOpen(true) : undefined}
            onlyCameraId={cameraId === '' ? null : cameraId}
          />
          {/* Who screened how well, once a duty roster names the guards;
              until then every row would read "unidentified". */}
          {guards.length > 0 && (
            <Card className="min-h-0 flex-1 overflow-hidden">
              <CardContent className="h-full overflow-auto p-3">
                <h3 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-[var(--text-dim)]">
                  By guard
                </h3>
                <GuardTable guards={guards} />
              </CardContent>
            </Card>
          )}
        </div>
      </div>

      {viewing && (
        <ScreeningReview
          screening={viewing}
          position={at >= 0 ? rows.skip + at + 1 : 0}
          total={total}
          onPrev={goPrev}
          onNext={goNext}
          onClose={() => { setViewing(null); setLanding(null) }}
          // The saved record replaces the one held open: the list may have
          // moved on (a new screening arrives, or the reviewed one leaves
          // "To review"), and the dialog must show the review just made.
          onSaved={setViewing}
          cameraName={cameraName}
        />
      )}

      {configOpen && guardApp && (
        <AppConfigModal app={guardApp} onClose={() => setConfigOpen(false)} />
      )}

      {reportOpen && (
        <ScreeningReport days={days} onClose={() => setReportOpen(false)} />
      )}
    </section>
  )
}

/**
 * The figures, across the top: is the door compliant, when is it busy,
 * how has it gone over time, and where does it go wrong. Four panels in
 * one band, so the list below keeps the height and the answers are all
 * on screen before anyone scrolls.
 */
function StatsBand({
  report, period, onPeriod, scopeLabel, days, guardApp, onShowProblems, onShowFlagged,
  onShowUnreviewed, cameraName, selectedCamera, onCamera,
}: {
  report: { data?: ComplianceReport; isPending: boolean; isError: boolean; isPlaceholderData: boolean; error: unknown; refetch: () => unknown }
  period: 'day' | 'week' | 'month'
  onPeriod: (p: 'day' | 'week' | 'month') => void
  scopeLabel: string
  days: number
  guardApp: boolean
  onShowProblems: () => void
  onShowFlagged: () => void
  onShowUnreviewed: () => void
  cameraName: (id: number | null) => string
  selectedCamera: number | ''
  onCamera: (id: number) => void
}) {
  const data = report.data
  const totals = data?.totals
  const notComplete = totals ? totals.partial + totals.incomplete + totals.no_scan : 0
  const status = complianceStatus(totals?.compliance ?? null)
  const rangeLabel = days === 1 ? 'today' : `last ${days} days`
  const missed = data?.missed ?? []
  const screened = totals?.screenings ?? 0
  const cams = (data?.cameras ?? []).filter((c) => c.camera_id != null)
  const busiest = [...(data?.hours ?? [])].sort((a, b) => b.screenings - a.screenings)[0]
  // How often the field agrees with the system: the measure of the rule,
  // where compliance is the measure of the guards. Unsure reviews count
  // for neither side.
  const rev = data?.reviews
  const decided = rev ? rev.reviewed - rev.unsure : 0
  const agreement = rev && decided > 0 ? Math.round((100 * rev.agrees) / decided) : null

  const panel = 'flex min-w-0 flex-col gap-1.5 px-3 py-2.5'
  const title = 'text-[11px] font-semibold uppercase tracking-wide text-[var(--text-dim)]'
  const plot = 'h-[96px] min-h-0'

  if (report.isError) {
    return (
      <Card>
        <CardContent className="flex items-center gap-2 p-3 text-xs text-[var(--danger)]">
          {extractApiError(report.error, 'Could not load the figures.')}
          <button type="button" className="underline" onClick={() => report.refetch()}>Retry</button>
        </CardContent>
      </Card>
    )
  }
  if (!report.isPending && screened === 0) {
    return (
      <Card>
        <CardContent className="p-4 text-xs text-[var(--text-dim)]">
          {guardApp
            ? `No screenings ${rangeLabel}. Select the entrance camera and draw the scan zone in Configure.`
            : 'Install the Guard Scan Compliance app from the App Catalog.'}
        </CardContent>
      </Card>
    )
  }

  return (
    <Card className="shrink-0">
      <CardContent className={`grid grid-cols-1 divide-y divide-[var(--border)] p-0 md:grid-cols-2 md:divide-y-0
                               xl:grid-cols-[minmax(270px,0.9fr)_minmax(0,1.25fr)_minmax(0,1.15fr)_minmax(0,1fr)]
                               xl:divide-x ${report.isPlaceholderData ? 'opacity-60 transition-opacity' : ''}`}>
        {/* 1 — the verdict */}
        <section className={panel} aria-label="Compliance">
          <div className="flex items-baseline gap-2">
            <h3 className={title}>Compliance</h3>
            <span className="truncate text-[10px] text-[var(--text-dim)]">{scopeLabel} · {rangeLabel}</span>
          </div>
          {report.isPending || !totals ? <Skeleton className="h-[96px]" /> : (
            <>
              <div className="flex items-center gap-3">
                <ComplianceRing value={totals.compliance} size={76} />
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex items-center gap-1 text-xs font-medium" style={{ color: status.tone }}>
                    {totals.compliance !== null && totals.compliance < 95 && <AlertTriangle size={12} />}
                    {status.text}
                  </div>
                  <div className="text-[11px] text-[var(--text-dim)]">
                    <span className="text-sm font-semibold tabular-nums text-[var(--text)]">{totals.screenings}</span>
                    {' '}screenings · mean score{' '}
                    <span className="tabular-nums text-[var(--text)]">{totals.mean_score ?? '—'}</span>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    <Chip n={notComplete} label="not complete" tone="var(--warn)"
                          onClick={notComplete ? onShowProblems : undefined}
                          hint="Partial, incomplete or no scan — click to list them" />
                    <Chip n={totals.flagged} label="scanner flags" tone="var(--danger)"
                          onClick={totals.flagged ? onShowFlagged : undefined}
                          hint="The wand's indicator lit — click to list them" />
                    <Chip n={rev?.reviewed ?? 0}
                          label={agreement === null ? 'reviewed' : `reviewed · ${agreement}% agree`}
                          tone="var(--accent)"
                          onClick={onShowUnreviewed}
                          hint={'Screenings someone checked against the recording, and how often '
                            + 'the system agreed with them. Click to list the ones still to review'} />
                  </div>
                </div>
              </div>
              <OutcomeBar totals={totals} />
            </>
          )}
        </section>

        {/* 2 — through the day */}
        <section className={panel} aria-label="Screenings through the day">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <h3 className={title}>Through the day</h3>
            <span className="text-[10px] text-[var(--text-dim)]">
              per hour{days > 1 ? `, ${rangeLabel} together` : ''}
              {busiest ? ` · busiest ${String(busiest.hour).padStart(2, '0')}:00` : ''}
            </span>
            <span className="ml-auto flex gap-2.5">
              <LineKey colour="var(--accent)" label="Screenings" />
              <LineKey colour="var(--ok)" label="Complete" />
            </span>
          </div>
          <div className={plot}>
            {report.isPending ? <Skeleton className="h-full" /> : <HourChart hours={data?.hours ?? []} />}
          </div>
        </section>

        {/* 3 — over time */}
        <section className={panel} aria-label="History">
          <div className="flex items-center gap-2">
            <h3 className={title}>History</h3>
            <div className="ml-auto">
              <SegmentedControl
                label="Group by"
                showLabel={false}
                value={period}
                options={PERIODS}
                onChange={(v) => onPeriod(v as 'day' | 'week' | 'month')}
              />
            </div>
          </div>
          <div className={plot}>
            {report.isPending ? <Skeleton className="h-full" />
              : <BucketChart buckets={data?.buckets ?? []} />}
          </div>
        </section>

        {/* 4 — where it goes wrong */}
        <section className={panel} aria-label="Where scans fall short">
          <h3 className={title}>Most missed</h3>
          {missed.length === 0 ? (
            <p className="text-[11px] text-[var(--text-dim)]">Every surface was covered {rangeLabel}.</p>
          ) : (
            <ul className="space-y-1">
              {missed.slice(0, 4).map((m) => {
                const share = screened ? Math.round((m.count / screened) * 100) : 0
                return (
                  <li key={m.step} className="grid grid-cols-[64px_1fr_58px] items-center gap-2 text-[11px]">
                    <span className="truncate">{m.step}</span>
                    <div className="h-1.5 rounded bg-[var(--panel)]">
                      <div className="h-full rounded bg-[var(--warn)]" style={{ width: `${Math.min(100, share)}%` }} />
                    </div>
                    <span className="text-right tabular-nums text-[var(--text-dim)]">{m.count} · {share}%</span>
                  </li>
                )
              })}
            </ul>
          )}
          {cams.length > 1 || (cams.length === 1 && selectedCamera === '') ? (
            <div className="mt-auto space-y-0.5 border-t border-[var(--border)] pt-1.5">
              {cams.map((c) => (
                <button
                  key={c.camera_id}
                  type="button"
                  onClick={() => onCamera(c.camera_id as number)}
                  title={selectedCamera === c.camera_id ? 'Show every camera again' : 'Show only this camera'}
                  className={`flex w-full items-center gap-2 rounded px-1 text-left text-[11px] hover:bg-[var(--panel)] ${
                    selectedCamera === c.camera_id ? 'text-[var(--accent)]' : ''}`}
                >
                  <span className="min-w-0 flex-1 truncate">{cameraName(c.camera_id as number)}</span>
                  <span className="tabular-nums text-[var(--text-dim)]">{c.screenings}</span>
                  <span className="w-11 text-right tabular-nums"
                        style={{ color: complianceStatus(c.compliance).tone }}>
                    {pct(c.compliance)}
                  </span>
                </button>
              ))}
            </div>
          ) : null}
        </section>
      </CardContent>
    </Card>
  )
}

function Chip({ n, label, tone, hint, onClick }: {
  n: number; label: string; tone: string; hint: string; onClick?: () => void
}) {
  const body = (
    <>
      <span className="font-semibold tabular-nums" style={{ color: n ? tone : undefined }}>{n}</span> {label}
    </>
  )
  const cls = 'rounded border border-[var(--border)] px-1.5 py-0.5 text-[11px] text-[var(--text-dim)]'
  return onClick
    ? <button type="button" className={`${cls} hover:bg-[var(--panel)]`} title={hint} onClick={onClick}>{body}</button>
    : <span className={cls} title={hint}>{body}</span>
}

function LineKey({ colour, label }: { colour: string; label: string }) {
  return (
    <span className="flex items-center gap-1 text-[10px] text-[var(--text-dim)]">
      <span className="inline-block h-[2px] w-3 rounded" style={{ background: colour }} /> {label}
    </span>
  )
}

/**
 * One stacked bar per period: how many screenings, and how they went.
 *
 * Laid out, not drawn. An SVG with a viewBox has a FIXED aspect ratio,
 * so the plot could only ever be as tall as its width allowed — in a
 * card half the page wide that left the bars at a third of the height
 * available to them. Boxes with percentage heights take whatever the
 * card gives them, at any size, with no second copy of the geometry to
 * keep in step.
 *
 * Columns are capped and start at the LEFT: a bar's width carries no
 * quantity — only its height does — so two days must not draw as two
 * slabs half the card wide; and time reads left to right, so a series
 * that grows should extend rightwards rather than creep out from the
 * middle.
 */
function BucketChart({ buckets }: { buckets: Tally[] }) {
  const ordered = [...buckets].reverse()          // oldest left, like a calendar
  const top = Math.max(...ordered.map((b) => b.screenings), 1)
  const every = Math.ceil(ordered.length / 8)     // keep the axis readable
  // Bottom-up, because a flex column stacks its first child at the TOP
  // and the baseline of a bar chart is the bottom.
  const stack = [...VERDICT_ORDER].reverse()
  const [hover, setHover] = useState<number | null>(null)

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex min-h-0 flex-1 items-end gap-1.5"
           role="img" aria-label="Screenings per period, by outcome">
        {ordered.map((bucket, i) => (
          <div
            key={bucket.key ?? i}
            // The whole column is the target, not just the coloured
            // part. A native `title` on the segments answered only if
            // you found the bar itself — and on a quiet day that is a
            // three-pixel stripe at the bottom of an empty column.
            className="relative flex h-full max-w-[46px] flex-1 flex-col justify-end gap-[2px]"
            onMouseEnter={() => setHover(i)}
            onMouseLeave={() => setHover((h) => (h === i ? null : h))}
          >
            {hover === i && (
              // Anchored to whichever side keeps it on the card: a
              // centred tooltip on the first column hangs off the left
              // edge, which is where the series now starts.
              <BucketTip bucket={bucket}
                         align={i < ordered.length / 2 ? 'left' : 'right'} />
            )}
            {bucket.screenings === 0 ? (
              // A period nobody walked through is not a gap in the
              // chart: it is a fact, and it reads as one.
              <div className="h-[2px] bg-[var(--border)]" />
            ) : stack.map((verdict) => {
              const n = (bucket as unknown as Record<string, number>)[verdict] ?? 0
              if (!n) return null
              return (
                <div
                  key={verdict}
                  className="rounded-sm"
                  // A single screening in a busy period still has to be
                  // visible, hence the floor.
                  style={{
                    height: `${(n / top) * 100}%`,
                    minHeight: 3,
                    background: VERDICT_COLOUR[verdict],
                  }}
                />
              )
            })}
          </div>
        ))}
      </div>
      {/* The axis mirrors the bars' own widths, so a label always sits
          under the bar it names however many there are. */}
      <div className="mt-1 flex shrink-0 gap-1.5">
        {ordered.map((bucket, i) => (
          <div key={bucket.key ?? i}
               className="max-w-[46px] flex-1 truncate text-center text-[9px] leading-none text-[var(--text-dim)]">
            {/* The server sends an axis-sized label. The fallback is
                for a core older than that field, and is the crude thing
                this replaced: taking two words turned "Week 37, 2026"
                into "Week 37," and "September 2026" into an ellipsis. */}
            {i % every === 0
              ? bucket.short ?? (bucket.label ?? '').split(' ').slice(0, 2).join(' ')
              : ''}
          </div>
        ))}
      </div>
    </div>
  )
}

/**
 * What one period actually held, on hover.
 *
 * Every outcome with a count, not just the one under the pointer: the
 * question a stacked bar raises is "what is that period made of", and
 * answering it one band at a time makes the reader do the assembling.
 */
function BucketTip({ bucket, align }: { bucket: Tally; align: 'left' | 'right' }) {
  const rows = VERDICT_ORDER
    .map((v) => [v, (bucket as unknown as Record<string, number>)[v] ?? 0] as const)
    .filter(([, n]) => n > 0)
  return (
    <div
      // pointer-events-none so the tooltip can never sit between the
      // pointer and the column that spawned it, which is how a hover
      // tooltip ends up flickering.
      className={`pointer-events-none absolute bottom-full z-20 mb-1
                  whitespace-nowrap rounded border border-[var(--border)]
                  bg-[var(--bg-2)] px-2 py-1.5 shadow-lg ${
        align === 'left' ? 'left-0' : 'right-0'}`}
    >
      <div className="mb-0.5 text-[11px] font-medium text-[var(--text)]">
        {bucket.label}
      </div>
      <div className="text-[10px] text-[var(--text-dim)]">
        {bucket.screenings} screening{bucket.screenings === 1 ? '' : 's'}
        {bucket.compliance !== null && ` · ${bucket.compliance}% complete`}
      </div>
      {rows.map(([verdict, n]) => (
        <div key={verdict} className="mt-0.5 flex items-center gap-1.5 text-[10px]">
          <span className="inline-block h-2 w-2"
                style={{ background: VERDICT_COLOUR[verdict] }} />
          <span className="text-[var(--text-dim)]">{VERDICT_LABEL[verdict]}</span>
          <span className="ml-auto pl-2 tabular-nums text-[var(--text)]">{n}</span>
        </div>
      ))}
    </div>
  )
}

function GuardTable({ guards }: { guards: Tally[] }) {
  const columns: Column<Tally>[] = [
    { key: 'guard', header: 'Guard', cell: (g) => g.label ?? '—' },
    {
      key: 'compliance', header: 'Compliance', width: 'w-[140px]',
      cellClassName: 'tabular-nums',
      cell: (g) => (
        <span style={{ color: g.compliance !== null && g.compliance < 80
          ? 'var(--danger)' : undefined }}>
          {pct(g.compliance)}
        </span>
      ),
    },
    { key: 'screenings', header: 'Screenings', width: 'w-[110px]',
      cellClassName: 'tabular-nums', cell: (g) => g.screenings },
    { key: 'missed', header: 'Not complete', width: 'w-[120px]',
      cellClassName: 'tabular-nums',
      cell: (g) => g.partial + g.incomplete + g.no_scan },
    { key: 'flagged', header: 'Scanner flags', width: 'w-[120px]',
      cellClassName: 'tabular-nums', cell: (g) => g.flagged },
  ]
  return (
    <DataTable<Tally>
      caption="Compliance by guard"
      columns={columns}
      rows={guards}
      rowKey={(g) => g.label ?? 'unknown'}
      empty={<EmptyState title="No screenings in this period" />}
      dense
      fillHeight={false}
    />
  )
}

type Show = 'all' | 'problems' | 'flagged' | 'unreviewed'

function ScreeningTable({ rows, query, show, cameraName, selectedId, onOpen, toolbar }: {
  rows: Screening[]
  query: {
    isPending: boolean; isFetching: boolean; isError: boolean
    error: unknown; refetch: () => unknown
  }
  show: Show
  cameraName: (id: number | null) => string
  /** The screening open in review, highlighted so the reviewer keeps
   *  their place when they close it. */
  selectedId: number | null
  onOpen: (row: Screening) => void
  toolbar: ReactNode
}) {
  const fmt = useDateFormat()
  const emptyTitle = show === 'problems' ? 'Every scan was complete'
    : show === 'flagged' ? 'The scanner flagged nobody'
    : show === 'unreviewed' ? 'Every screening has been reviewed'
    : 'Nothing screened yet'
  const emptyHint = show === 'all'
    ? 'Screenings appear here as people are scanned at the entrance.'
    : 'Over the screenings in this range.'
  // Until a duty roster exists every row would read "—": the column
  // earns its width only once one row names somebody.
  const anyGuard = rows.some((s) => s.guard_name || s.guard_key)

  const columns: Column<Screening>[] = [
    {
      key: 'photo', header: '', srHeader: 'Who was scanned', width: 'w-[56px]',
      cell: (s) => {
        const name = s.images.includes('face') ? 'face'
          : s.images.includes('body') ? 'body' : s.images[0]
        if (!name) return null
        return (
          <AuthedImage
            queryKey={['screening-image', s.id, name]}
            fetchBlob={(signal) => guardScanService.screeningImage(s.id, name, signal)}
            alt={`Person screened at ${s.ended_at ?? ''}`}
            className="h-10 w-10 rounded border border-[var(--border)] object-cover"
          />
        )
      },
    },
    {
      key: 'verdict', header: 'Outcome', width: 'w-[150px]',
      cell: (s) => (
        <span className="inline-flex items-center gap-1.5">
          <Badge variant={VERDICT_BADGE[s.verdict] ?? 'neutral'}>
            {VERDICT_LABEL[s.verdict] ?? s.verdict}
          </Badge>
          {s.flagged && (
            <span title="The wand's indicator lit on this person"
                  className="inline-flex items-center text-[var(--danger)]">
              <AlertTriangle size={13} aria-label="Scanner flagged" />
            </span>
          )}
          {s.review_outcome && (
            <span title={`Reviewed: ${OUTCOME_TEXT[s.review_outcome].text.toLowerCase()}`}
                  className="inline-flex items-center"
                  style={{ color: OUTCOME_TEXT[s.review_outcome].tone }}>
              <UserCheck size={13} aria-label="Reviewed" />
            </span>
          )}
        </span>
      ),
    },
    { key: 'score', header: 'Score', width: 'w-[64px]',
      cellClassName: 'tabular-nums',
      cell: (s) => (
        <span title={[
          `Score ${s.score}%`,
          s.coverage === null ? null : `surfaces covered ${s.coverage}%`,
          s.order_score === null ? null : `order ${s.order_score}%`,
        ].filter(Boolean).join(' · ')}>
          {Math.round(s.score)}%
        </span>
      ) },
    {
      // Every surface at a glance, scanned or not — a list of only what
      // was missed said nothing about what the guard DID cover.
      key: 'surfaces', header: 'Surfaces', width: 'w-[200px]',
      cell: (s) => (
        <span className="flex flex-wrap gap-1">
          {surfacesOf(s).map((x) => (
            <span
              key={x.name}
              title={`${x.name}: ${x.done ? 'scanned' : 'missed'}`}
              className={x.done
                ? 'rounded border border-[var(--border)] px-1 text-[10px] leading-4 text-[var(--text-dim)]'
                : 'rounded border border-[var(--danger)] bg-[var(--danger)]/15 px-1 text-[10px] font-medium leading-4 text-[var(--danger)]'}
            >
              {x.done ? '✓' : '✕'} {shortSurface(x.name)}
            </span>
          ))}
        </span>
      ),
    },
    // The requirement names "camera location" on every record, and on a
    // multi-camera site a screening without its door is unattributable.
    { key: 'camera', header: 'Camera', hideBelow: 'sm',
      // Two lines rather than an ellipsis: door names share a prefix
      // ("REFINERY FRISKING", "REFINERY GATE"), so the end is the part
      // that tells them apart.
      cellClassName: 'text-[var(--text-dim)]',
      cell: (s) => (
        <span className="line-clamp-2 break-words leading-snug" title={cameraName(s.camera_id)}>
          {cameraName(s.camera_id)}
        </span>
      ) },
    { key: 'lasted', header: 'Lasted', width: 'w-[72px]', hideBelow: 'md',
      cellClassName: 'tabular-nums text-[var(--text-dim)]',
      cell: (s) => (
        <span title={s.engaged_s ? `Wand on the person ${seconds(s.engaged_s)}` : undefined}>
          {seconds(s.duration_s)}
        </span>
      ) },
    ...(anyGuard ? [{
      key: 'guard', header: 'Guard', width: 'w-[120px]', hideBelow: 'lg' as const,
      cellClassName: 'truncate text-[var(--text-dim)]',
      cell: (s: Screening) => s.guard_name || s.guard_key || '—',
    }] : []),
    // Time over date: the time is what tells neighbouring rows apart,
    // and two short lines leave the list no reason to scroll sideways.
    { key: 'when', header: 'When', width: 'w-[96px]',
      cellClassName: 'whitespace-nowrap tabular-nums leading-snug',
      cell: (s) => s.ended_at
        ? <span className="block" title={`Ended ${fmt.dateTime(s.ended_at)}`
            + (s.started_at ? ` · started ${fmt.time(s.started_at, {})}` : '')}>
            <span className="block">{fmt.time(s.ended_at)}</span>
            <span className="block text-[11px] text-[var(--text-dim)]">{fmt.date(s.ended_at)}</span>
          </span>
        : '—' },
  ]
  return (
    <DataTable<Screening>
      caption="Screenings"
      columns={columns}
      rows={rows}
      rowKey={(s) => s.id}
      isPending={query.isPending}
      isFetching={query.isFetching}
      isError={query.isError}
      error={query.error}
      errorTitle="Could not load the screenings"
      onRetry={() => query.refetch()}
      onRowClick={onOpen}
      rowClassName={(s) => s.id === selectedId ? '!bg-[var(--accent)]/10' : ''}
      toolbar={toolbar}
      empty={<EmptyState title={emptyTitle} description={emptyHint} />}
      fixed
      fillParent
      minWidth="min-w-[820px]"
    />
  )
}
