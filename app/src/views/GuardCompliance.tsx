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
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle, ChevronDown, ChevronUp, Download, FileText, GripVertical,
  PanelLeftClose, PanelLeftOpen, PanelRightClose, PanelRightOpen, Settings2, UserCheck,
} from 'lucide-react'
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
import { LiveWall, type Room } from './guardscan/LiveWall'
import { ComplianceRing, HourChart, OutcomeBar } from './guardscan/Charts'
import { ScreeningReview } from './guardscan/ScreeningReview'
import {
  complianceStatus, OUTCOME_TEXT, seconds, shortSurface, surfacesOf,
} from './guardscan/screeningFormat'
import { ScreeningReport } from './guardscan/ScreeningReport'
import {
  guardScanService, VERDICT_LABEL,
  type ComplianceReport, type LiveScreening, type ReviewTally, type Screening, type Tally,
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
// Whether the figures band is open. Someone working through screenings
// wants the height for the list; someone reporting wants the charts.
const FIGURES_KEY = 'opennvr.guardscan.figures'
// Which panes are open: both, or one of them across the whole width.
const PANES_KEY = 'opennvr.guardscan.panes'
type Panes = 'both' | 'list' | 'live'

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

//: Neither pane may be squeezed to uselessness: the table scrolls
//: sideways under about a third of the row, and a live column under
//: about a seventh is too small to see a wand. Wanting either one
//: smaller than that is closing it, which each pane offers.
const SPLIT_MIN = 35
const SPLIT_MAX = 85
const SPLIT_DEFAULT = 66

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
  const queryClient = useQueryClient()
  const [days, setDays] = useState(7)
  const [figures, setFigures] = useState(() => recall(FIGURES_KEY) !== 'hidden')
  // The space the live column has, so the pictures are sized to fill it
  // (both cameras stacked in a tall column, side by side in a wide one)
  // instead of one full-width picture over empty space. A callback ref:
  // the column comes and goes as the panes are closed and reopened.
  const [liveRoom, setLiveRoom] = useState<Room | undefined>(undefined)
  const liveObserver = useRef<ResizeObserver | null>(null)
  const liveColumn = useCallback((el: HTMLDivElement | null) => {
    liveObserver.current?.disconnect()
    liveObserver.current = null
    if (!el || typeof ResizeObserver === 'undefined') return
    const measure = () => {
      const { width, height } = el.getBoundingClientRect()
      setLiveRoom((was) => was && Math.abs(was.width - width) < 1 && Math.abs(was.height - height) < 1
        ? was : { width, height })
    }
    measure()
    liveObserver.current = new ResizeObserver(measure)
    liveObserver.current.observe(el)
  }, [])
  const [panes, setPanesState] = useState<Panes>(() => {
    const v = recall(PANES_KEY)
    return v === 'list' || v === 'live' ? v : 'both'
  })
  const setPanes = (v: Panes) => { remember(PANES_KEY, v); setPanesState(v) }
  const toggleFigures = () => setFigures((open) => {
    remember(FIGURES_KEY, open ? 'hidden' : 'open')
    return !open
  })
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
  const [split, setSplit] = useState(() => recallNumber(SPLIT_KEY, SPLIT_DEFAULT, SPLIT_MIN, SPLIT_MAX))
  const setSplitKept = (at: number) => {
    const v = Math.round(Math.min(SPLIT_MAX, Math.max(SPLIT_MIN, at)))
    remember(SPLIT_KEY, String(v))
    setSplit(v)
  }
  const splitKeys = (e: React.KeyboardEvent) => {
    const by = e.shiftKey ? 10 : 2
    const to = e.key === 'ArrowLeft' ? split - by : e.key === 'ArrowRight' ? split + by
      : e.key === 'Home' ? SPLIT_MIN : e.key === 'End' ? SPLIT_MAX : null
    if (to === null) return
    e.preventDefault()
    setSplitKept(to)
  }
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
    queryKey: ['guardscan-report', days, tz, cameraId],
    queryFn: async () => (await guardScanService.getReport({
      period: 'day', days, tz_offset_minutes: tz,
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

  // Screenings under way, every 1.5 s while the page is open. Held in
  // memory by core; a screening leaves this list as it is recorded, and
  // the list is fetched again then, so the finished row replaces the
  // live one instead of appearing up to 15 s later.
  const live = useQuery({
    queryKey: ['guardscan-live'],
    queryFn: async () => (await guardScanService.live()).data as { screenings: LiveScreening[] },
    refetchInterval: 1_500,
  })
  const liveSessions = live.data?.screenings ?? []
  const liveIds = liveSessions.map((x) => x.session).join(',')
  const previousLive = useRef<string>('')
  useEffect(() => {
    const before = previousLive.current.split(',').filter(Boolean)
    const now = new Set(liveIds.split(',').filter(Boolean))
    previousLive.current = liveIds
    if (before.some((id) => !now.has(id))) {
      queryClient.invalidateQueries({ queryKey: ['guardscan-screenings'] })
      queryClient.invalidateQueries({ queryKey: ['guardscan-report'] })
    }
  }, [liveIds, queryClient])
  const liveShown = show === 'all' && rows.skip === 0
    ? liveSessions.filter((x) => cameraId === '' || x.camera_id === cameraId)
    : []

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
        className=""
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
        open={figures}
        onToggle={toggleFigures}
        report={report}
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
        {panes === 'live' ? (
          <PaneRail side="left" label="Screenings" onOpen={() => setPanes('both')} />
        ) : (
        <Card className={`flex min-h-0 min-w-0 flex-col overflow-hidden ${panes === 'list' ? 'flex-1' : ''}`}
              style={panes === 'both' ? { width: `${split}%` } : undefined}>
          <CardContent className="flex min-h-0 flex-1 flex-col p-0">
            <ScreeningTable
              rows={list}
              live={liveShown}
              liveAt={live.dataUpdatedAt}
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
                  <PaneButton
                    title={panes === 'list' ? 'Show the live view beside the list' : 'Hide the list: live view across the page'}
                    onClick={() => setPanes(panes === 'list' ? 'both' : 'live')}
                  >
                    {panes === 'list' ? <PanelRightOpen size={15} /> : <PanelLeftClose size={15} />}
                  </PaneButton>
                </div>
              }
            />
          </CardContent>
        </Card>
        )}

        {panes === 'both' && (
          <div
            role="separator"
            tabIndex={0}
            aria-orientation="vertical"
            aria-label="Resize the list and the live view"
            aria-valuemin={SPLIT_MIN}
            aria-valuemax={SPLIT_MAX}
            aria-valuenow={split}
            title="Drag to resize · double-click to reset"
            onPointerDown={startDrag}
            onDoubleClick={() => setSplitKept(SPLIT_DEFAULT)}
            onKeyDown={splitKeys}
            className="group flex w-4 shrink-0 cursor-col-resize touch-none items-center justify-center
                       focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--accent)]"
          >
            <div className="flex h-full w-[3px] items-center justify-center rounded bg-transparent
                            group-hover:bg-[var(--accent)]/30">
              <span className="flex h-8 w-3.5 shrink-0 items-center justify-center rounded border
                               border-[var(--border)] bg-[var(--panel)] text-[var(--text-dim)]
                               group-hover:border-[var(--accent)] group-hover:text-[var(--accent)]">
                <GripVertical size={12} />
              </span>
            </div>
          </div>
        )}

        {panes === 'list' ? (
          <PaneRail side="right" label="Live" onOpen={() => setPanes('both')} />
        ) : (
        <div ref={liveColumn} className="flex min-h-0 min-w-0 flex-1 flex-col gap-3">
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
            room={guards.length > 0 ? undefined : liveRoom}
            onHide={() => setPanes(panes === 'live' ? 'both' : 'list')}
            hideLabel={panes === 'live' ? 'Show the list beside the live view' : 'Hide the live view: list across the page'}
            hideIcon={panes === 'live' ? <PanelLeftOpen size={14} /> : <PanelRightClose size={14} />}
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
        )}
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
  open, onToggle, report, scopeLabel, days, guardApp, onShowProblems, onShowFlagged,
  onShowUnreviewed, cameraName, selectedCamera, onCamera,
}: {
  /** The charts shown, or folded to one line of figures. */
  open: boolean
  onToggle: () => void
  report: { data?: ComplianceReport; isPending: boolean; isError: boolean; isPlaceholderData: boolean; error: unknown; refetch: () => unknown }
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

  if (!open) {
    return (
      <Card className="shrink-0">
        <CardContent className="flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-1.5 text-[11px]">
          <span className={title}>Figures</span>
          {totals ? (
            <>
              <span>
                <span className="font-semibold tabular-nums" style={{ color: status.tone }}>
                  {totals.compliance === null ? '—' : `${Math.round(totals.compliance)}%`}
                </span>
                <span className="text-[var(--text-dim)]"> complete · {status.text.toLowerCase()}</span>
              </span>
              <span className="text-[var(--text-dim)]">
                <span className="tabular-nums text-[var(--text)]">{totals.screenings}</span> screenings
              </span>
              <button type="button" onClick={notComplete ? onShowProblems : undefined}
                      className="text-[var(--text-dim)] hover:text-[var(--text)]">
                <span className="tabular-nums" style={{ color: notComplete ? 'var(--warn)' : undefined }}>
                  {notComplete}</span> not complete
              </button>
              {totals.flagged > 0 && (
                <button type="button" onClick={onShowFlagged}
                        className="text-[var(--text-dim)] hover:text-[var(--text)]">
                  <span className="tabular-nums text-[var(--danger)]">{totals.flagged}</span> scanner flags
                </button>
              )}
              <button type="button" onClick={onShowUnreviewed}
                      className="text-[var(--text-dim)] hover:text-[var(--text)]">
                {agreement === null ? 'no reviews yet'
                  : <><span className="tabular-nums text-[var(--text)]">{agreement}%</span> agree with reviewers</>}
              </button>
            </>
          ) : <span className="text-[var(--text-dim)]">{scopeLabel} · {rangeLabel}</span>}
          <button type="button" onClick={onToggle} aria-expanded={false}
                  className="ml-auto inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px]
                             text-[var(--accent)] hover:bg-[var(--panel)]">
            <ChevronDown size={13} /> Show charts
          </button>
        </CardContent>
      </Card>
    )
  }

  return (
    <Card className="relative shrink-0">
      <button type="button" onClick={onToggle} aria-expanded
              title="Fold the charts to one line, for more room for the list"
              className="absolute right-2 top-1.5 z-10 inline-flex items-center gap-1 rounded px-1.5 py-0.5
                         text-[11px] text-[var(--text-dim)] hover:bg-[var(--panel)] hover:text-[var(--text)]">
        <ChevronUp size={13} /> Hide charts
      </button>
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

        {/* 3 — is the system right? Compliance measures the guards; this
            measures the rule, from people who watched the recording. */}
        <section className={panel} aria-label="Checked by people">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <h3 className={title}>Checked by people</h3>
            <span className="text-[10px] text-[var(--text-dim)]">is the system right?</span>
          </div>
          {report.isPending || !totals ? <Skeleton className="h-[96px]" /> : (
            <ReviewsPanel reviews={rev} screened={screened} agreement={agreement}
                          decided={decided} onReview={onShowUnreviewed} />
          )}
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

/** Agreement with reviewers, what the disagreements were, and the queue. */
function ReviewsPanel({ reviews, screened, agreement, decided, onReview }: {
  reviews?: ReviewTally
  screened: number
  agreement: number | null
  decided: number
  onReview: () => void
}) {
  const reviewed = reviews?.reviewed ?? 0
  const waiting = Math.max(0, screened - reviewed)
  const queue = (
    <button type="button" onClick={onReview} disabled={waiting === 0}
            className="mt-auto self-start rounded border border-[var(--accent)] px-2 py-0.5 text-[11px]
                       text-[var(--accent)] hover:bg-[var(--accent)] hover:text-white disabled:opacity-40">
      {waiting === 0 ? 'Everything reviewed' : `Review ${waiting} waiting`}
    </button>
  )
  if (!reviews || reviewed === 0) {
    return (
      <>
        <p className="text-[11px] leading-4 text-[var(--text-dim)]">
          Nobody has checked a screening yet. Open one, watch the clip and mark what the guard
          scanned: every answer shows where the system is wrong, and is what it is tuned with.
        </p>
        {queue}
      </>
    )
  }
  const rows: { key: keyof ReviewTally; label: string; tone: string }[] = [
    { key: 'agrees', label: 'Agrees', tone: 'var(--ok)' },
    { key: 'missed_skip', label: 'Missed a skip', tone: 'var(--danger)' },
    { key: 'too_strict', label: 'Too strict', tone: 'var(--warn)' },
    { key: 'not_a_screening', label: 'Not a screening', tone: 'var(--warn)' },
    { key: 'unsure', label: "Couldn't tell", tone: 'var(--text-dim)' },
  ]
  return (
    <>
      <div className="flex items-baseline gap-2">
        <span className="text-2xl font-semibold leading-none tabular-nums">
          {agreement === null ? '—' : `${agreement}%`}
        </span>
        <span className="text-[11px] text-[var(--text-dim)]">
          agree, of {decided} decided · {reviewed} reviewed
        </span>
      </div>
      <ul className="space-y-0.5">
        {rows.filter((r) => r.key === 'agrees' || reviews[r.key] > 0).map((r) => (
          <li key={r.key} className="grid grid-cols-[92px_1fr_24px] items-center gap-2 text-[11px]">
            <span className="truncate">{r.label}</span>
            <div className="h-1.5 rounded bg-[var(--panel)]">
              <div className="h-full rounded" style={{
                width: `${Math.min(100, (100 * reviews[r.key]) / reviewed)}%`, background: r.tone }} />
            </div>
            <span className="text-right tabular-nums text-[var(--text-dim)]">{reviews[r.key]}</span>
          </li>
        ))}
      </ul>
      {queue}
    </>
  )
}

/** Done, being scanned now, still to do: a screening as it happens. */
function LiveSurfaces({ live }: { live: LiveScreening }) {
  const chip = 'shrink-0 whitespace-nowrap rounded border px-1 text-[10px] leading-4'
  const todo = live.missing.filter((m) => m !== live.current)
  return (
    <span className="flex flex-nowrap items-center gap-1 overflow-hidden"
          title={[
            live.done.length ? `Done: ${live.done.join(', ')}` : 'Nothing done yet',
            live.current ? `scanning ${live.current} now` : null,
            todo.length ? `to do: ${todo.join(', ')}` : null,
          ].filter(Boolean).join(' · ')}>
      {live.done.map((x) => (
        <span key={x} className={`${chip} border-[var(--ok)]/50 text-[var(--ok)]`}>✓ {shortSurface(x)}</span>
      ))}
      {live.current && !live.done.includes(live.current) && (
        <span className={`${chip} animate-pulse border-[var(--accent)] bg-[var(--accent)]/15 font-medium text-[var(--accent)]`}>
          ● {shortSurface(live.current)}…
        </span>
      )}
      {todo.map((x) => (
        <span key={x} className={`${chip} border-dashed border-[var(--border)] text-[var(--text-dim)]`}>
          {shortSurface(x)}
        </span>
      ))}
    </span>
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

/** A small icon button that opens or closes a pane. */
function PaneButton({ title, onClick, children }: { title: string; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick} title={title} aria-label={title}
            className="mr-1 rounded p-1 text-[var(--text-dim)] hover:bg-[var(--panel)] hover:text-[var(--text)]">
      {children}
    </button>
  )
}

/** What is left of a closed pane: a strip that opens it again. */
function PaneRail({ side, label, onOpen }: { side: 'left' | 'right'; label: string; onOpen: () => void }) {
  return (
    <button
      type="button"
      onClick={onOpen}
      title={`Show ${label.toLowerCase()}`}
      aria-label={`Show ${label.toLowerCase()}`}
      className={`flex w-8 shrink-0 flex-col items-center gap-2 border border-[var(--border)] bg-[var(--panel-2)]
                  py-2 text-[var(--text-dim)] hover:border-[var(--accent)] hover:text-[var(--accent)]
                  ${side === 'left' ? 'mr-3' : 'ml-3'}`}
    >
      {side === 'left' ? <PanelLeftOpen size={15} /> : <PanelRightOpen size={15} />}
      <span className="text-[11px] font-semibold uppercase tracking-wide [writing-mode:vertical-rl]">{label}</span>
    </button>
  )
}

/** A list row: a recorded screening, or one still under way. */
type Row = Screening & { live?: LiveScreening }

/** A screening under way, shaped as a row so it shares the columns. */
function liveRow(x: LiveScreening, i: number): Row {
  return {
    id: -(i + 1), session_id: x.session, camera_id: x.camera_id,
    started_at: x.started_at, ended_at: null, verdict: 'in_progress', score: 0,
    coverage: null, order_score: null, steps_done: x.done, steps_missing: x.missing,
    flagged: x.flagged, ended_by: null, duration_s: x.elapsed_s, engaged_s: null,
    guard_key: null, guard_name: null, alert_id: null, images: [], live: x,
  }
}

/** Seconds a live screening has run, counting on between updates. */
function Elapsed({ base, since }: { base: number | null; since: number }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(t)
  }, [])
  if (base === null) return <>—</>
  return <>{seconds(base + Math.max(0, (now - since) / 1000))}</>
}

function ScreeningTable({
  rows, live = [], liveAt = 0, query, show, cameraName, selectedId, onOpen, toolbar,
}: {
  rows: Screening[]
  /** Screenings under way, shown first (All, first page only). */
  live?: LiveScreening[]
  /** When the live rows were fetched, to count their time on from. */
  liveAt?: number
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

  const columns: Column<Row>[] = [
    {
      key: 'photo', header: '', srHeader: 'Who was scanned', width: 'w-[56px]',
      cell: (s) => {
        if (s.live) {
          return (
            <span className="flex h-10 w-10 items-center justify-center rounded border border-[var(--accent)]/40">
              <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-[var(--accent)]" aria-hidden="true" />
            </span>
          )
        }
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
      cell: (s) => s.live ? (
        <span className="inline-flex items-center gap-1.5" title="Being screened now; the outcome comes when it ends">
          <Badge variant="info">In progress</Badge>
          {s.flagged && <AlertTriangle size={13} className="text-[var(--danger)]" aria-label="Scanner flagged" />}
        </span>
      ) : (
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
      cell: (s) => s.live ? <span className="text-[var(--text-dim)]">—</span> : (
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
      key: 'surfaces', header: 'Surfaces', width: 'w-[236px]',
      // One line, missed first: a row is as tall as its tallest cell, and
      // wrapped chips doubled every row and halved the list. What was
      // missed is what the eye looks for, so it leads.
      cell: (s) => s.live ? <LiveSurfaces live={s.live} /> : (
        <span className="flex flex-nowrap gap-1 overflow-hidden"
              title={surfacesOf(s).map((x) => `${x.name}: ${x.done ? 'scanned' : 'missed'}`).join(', ')}>
          {[...surfacesOf(s)].sort((a, b) => Number(a.done) - Number(b.done)).map((x) => (
            <span
              key={x.name}
              className={x.done
                ? 'shrink-0 whitespace-nowrap rounded border border-[var(--border)] px-1 text-[10px] leading-4 text-[var(--text-dim)]'
                : 'shrink-0 whitespace-nowrap rounded border border-[var(--danger)] bg-[var(--danger)]/15 px-1 text-[10px] font-medium leading-4 text-[var(--danger)]'}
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
      cell: (s) => s.live ? <Elapsed base={s.live.elapsed_s} since={liveAt} /> : (
        <span title={s.engaged_s ? `Wand on the person ${seconds(s.engaged_s)}` : undefined}>
          {seconds(s.duration_s)}
        </span>
      ) },
    ...(anyGuard ? [{
      key: 'guard', header: 'Guard', width: 'w-[120px]', hideBelow: 'lg' as const,
      cellClassName: 'truncate text-[var(--text-dim)]',
      cell: (s: Row) => s.guard_name || s.guard_key || '—',
    }] : []),
    // Time over date: the time is what tells neighbouring rows apart,
    // and two short lines leave the list no reason to scroll sideways.
    { key: 'when', header: 'When', width: 'w-[96px]',
      cellClassName: 'whitespace-nowrap tabular-nums leading-snug',
      cell: (s) => s.live
        ? <span className="block">
            <span className="block text-[var(--accent)]">Now</span>
            {s.started_at && (
              <span className="block text-[11px] text-[var(--text-dim)]">from {fmt.time(s.started_at)}</span>
            )}
          </span>
        : s.ended_at
        ? <span className="block" title={`Ended ${fmt.dateTime(s.ended_at)}`
            + (s.started_at ? ` · started ${fmt.time(s.started_at, {})}` : '')}>
            <span className="block">{fmt.time(s.ended_at)}</span>
            <span className="block text-[11px] text-[var(--text-dim)]">{fmt.date(s.ended_at)}</span>
          </span>
        : '—' },
  ]
  return (
    <DataTable<Row>
      caption="Screenings"
      columns={columns}
      rows={[...live.map(liveRow), ...rows]}
      rowKey={(s) => s.live ? `live-${s.live.session}` : s.id}
      isPending={query.isPending}
      isFetching={query.isFetching}
      isError={query.isError}
      error={query.error}
      errorTitle="Could not load the screenings"
      onRetry={() => query.refetch()}
      // A screening under way has no clip or record to open yet.
      onRowClick={(s) => { if (!s.live) onOpen(s) }}
      rowClassName={(s) => s.live ? '!bg-[var(--accent)]/5 cursor-default'
        : s.id === selectedId ? '!bg-[var(--accent)]/10' : ''}
      toolbar={toolbar}
      empty={<EmptyState title={emptyTitle} description={emptyHint} />}
      fixed
      fillParent
      minWidth="min-w-[820px]"
    />
  )
}
