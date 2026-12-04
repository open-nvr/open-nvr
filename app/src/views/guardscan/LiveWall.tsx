/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

// Every door this app watches, live.
//
// It works like the dashboard's wall: cameras in pages of 1, 2, 4, 6 or 9,
// toured page by page, any tile spotlit to fill the wall with a double
// click. "Auto" picks as many per page as the space shows at a size where
// a wand can still be seen, so two doors sit stacked beside the list,
// side by side when the list is closed, and a site with twenty doors
// tours them a few at a time instead of shrinking twenty to stamps.
//
// The pictures are sized to the space the page gives the wall (every
// column count is tried and the widest 16:9 picture wins), so a tall
// column stacks them and a wide one lines them up.
//
// What is drawn on the picture (the app's boxes, people, the scan zone)
// is chosen per camera with the same layer button every live view
// carries, so a choice made here also holds on the dashboard's tile.
//
// Lifted from the dashboard wall (views/dashboard/widgets/LiveWallWidget)
// on purpose, including its two lessons: the next page starts playing a
// few seconds before its turn, hidden under the one on screen, so a flip
// never shows "Connecting…"; and the stream info is cached under the same
// key, so this page and the dashboard share one token.

import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { clsx } from 'clsx'
import { CameraOff, ChevronLeft, ChevronRight, Minimize2, Pause, Play, Settings2 } from 'lucide-react'
import { apiService } from '../../lib/apiService'
import { rebaseToCurrentOrigin } from '../../lib/streamUrl'
import { useCameraStatus } from '../../hooks/useCameraStatus'
import { usePageVisible } from '../../hooks/usePageVisible'
import { VideoPlayer } from '../../components/VideoPlayer'
import { OverlayLayersButton } from '../../components/live/OverlayLayersButton'
import { MiniSegment } from '../dashboard/WidgetFrame'

type Cam = { id: number; name: string }
type StreamInfo = { urls?: { webrtc?: string; webrtc_sub?: string; hls?: string }; token?: string }

const TOUR_OPTIONS = [8, 15, 30] as const
const SLOT_OPTIONS = [1, 2, 4, 6, 9] as const
type Slots = (typeof SLOT_OPTIONS)[number]
/** How long before its turn the next page starts, hidden. */
const PRELOAD_LEAD_MS = 4_000
const PREFS_KEY = 'opennvr.guardscan.wall2'
/** slots 'auto': as many per page as the space shows at a useful size. */
type Prefs = { slots: 'auto' | Slots; seconds: (typeof TOUR_OPTIONS)[number]; touring: boolean }

/** The wall's title strip, above the pictures. */
const HEADER_PX = 34
/** Auto never makes a picture narrower than this: a wand is hard to see
 *  below it. Choosing more per page is the operator's call. */
const AUTO_MIN_TILE_PX = 360
/** Nor more than this many: each tile is a live decode in the browser. */
const AUTO_MAX = 6

export type Room = { width: number; height: number }

type Layout = { cols: number; rows: number; tileW: number | null }

/** The widest 16:9 pictures n tiles can have in the room: every column
 *  count is tried. Without a room, the dashboard's fixed grids. */
function layoutFor(n: number, room: Room | undefined): Layout {
  const h = room ? room.height - HEADER_PX : 0
  if (room && room.width > 0 && h > 0 && n > 0) {
    let best: Layout | null = null
    for (let cols = 1; cols <= n; cols++) {
      const rows = Math.ceil(n / cols)
      const tileW = Math.floor(Math.min(room.width / cols, (h / rows) * 16 / 9))
      if (!best || tileW > (best.tileW ?? 0)) best = { cols, rows, tileW }
    }
    if (best) return best
  }
  const [cols, rows] = n <= 1 ? [1, 1] : n === 2 ? [2, 1] : n <= 4 ? [2, 2] : n <= 6 ? [3, 2] : [3, 3]
  return { cols, rows, tileW: null }
}

/** Auto: the most cameras per page that still get AUTO_MIN_TILE_PX. */
function autoSlots(count: number, room: Room | undefined): Slots {
  if (!room) return 1
  let pick: Slots = 1
  for (const s of SLOT_OPTIONS) {
    if (s > AUTO_MAX) break
    const n = Math.min(s, count)
    if ((layoutFor(n, room).tileW ?? 0) < AUTO_MIN_TILE_PX) break
    pick = s
    if (s >= count) break
  }
  return pick
}

function loadPrefs(): Prefs {
  try {
    const p = JSON.parse(window.localStorage.getItem(PREFS_KEY) || 'null')
    if (p && (p.slots === 'auto' || SLOT_OPTIONS.includes(p.slots))
        && TOUR_OPTIONS.includes(p.seconds) && typeof p.touring === 'boolean') return p
  } catch { /* private mode: defaults */ }
  return { slots: 'auto', seconds: 15, touring: true }
}

/** One camera's live picture, with the app's boxes. */
function Feed({ cam, layerScope, playing, controls, onDoubleClick }: {
  cam: Cam
  layerScope: string
  playing: boolean
  /** The player's own controls (fullscreen and the like): on for the big
   *  single picture, off on grid tiles where they would cover it. */
  controls: boolean
  onDoubleClick?: () => void
}) {
  const qc = useQueryClient()
  const { status, version } = useCameraStatus(cam.id)
  const offline = status === 'offline'
  const [preferSub, setPreferSub] = useState(true)
  const info = useQuery({
    queryKey: ['stream-info', cam.id, version],
    enabled: playing && !offline,
    queryFn: async () => (await apiService.getStreamUrls(cam.id)).data as StreamInfo,
    staleTime: 45 * 60_000,
    gcTime: 50 * 60_000,
  })
  // Held in a ref-stable callback: the player rebuilds its WebRTC session
  // when these change identity, and this page re-renders on its polls.
  const lastRefresh = useRef(0)
  const onAuthExpired = useCallback(() => {
    const now = Date.now()
    if (now - lastRefresh.current < 10_000) return
    lastRefresh.current = now
    qc.invalidateQueries({ queryKey: ['stream-info', cam.id] })
  }, [qc, cam.id])
  const sub = info.data?.urls?.webrtc_sub
  const usingSub = preferSub && !!sub
  const onError = useCallback((msg: string) => {
    // No substream on this camera: the main stream it is.
    if (usingSub && msg === 'Camera offline') setPreferSub(false)
  }, [usingSub])
  const whep = rebaseToCurrentOrigin(usingSub ? sub : info.data?.urls?.webrtc)
  const hls = rebaseToCurrentOrigin(info.data?.urls?.hls)

  return (
    <div className="relative h-full w-full bg-black" onDoubleClick={onDoubleClick}>
      {offline ? (
        <Placeholder><CameraOff size={18} />This camera is offline.</Placeholder>
      ) : playing && (whep || hls) ? (
        <VideoPlayer
          key={`${cam.id}-${version}-${usingSub ? 's' : 'm'}`}
          mode="live"
          keepWarm
          warmKey={version}
          chrome={controls ? undefined : 'none'}
          whepUrl={whep}
          hlsUrl={hls}
          mediamtxToken={info.data?.token}
          onAuthExpired={onAuthExpired}
          onError={onError}
          preferredStreamType="webrtc"
          autoPlay
          muted
          cameraId={cam.id}
          showDetections
          overlayScope={layerScope}
          className="h-full w-full !bg-black"
        />
      ) : info.isError ? (
        <Placeholder><CameraOff size={18} />No stream from this camera.</Placeholder>
      ) : (
        <Placeholder>
          <div className="h-5 w-5 animate-spin rounded-full border-2 border-white/20 border-t-white/70" />
        </Placeholder>
      )}
    </div>
  )
}

function Placeholder({ children }: { children: React.ReactNode }) {
  return (
    <div className="absolute inset-0 flex flex-col items-center justify-center gap-1.5
                    text-[11px] text-white/50">
      {children}
    </div>
  )
}

export function LiveWall({
  cameras, layerScope, overlayEnabled, emptyMessage, onPickCameras, onlyCameraId, room,
  onHide, hideLabel = 'Hide the live view', hideIcon,
}: {
  /** The app's picked cameras, in the order the tour visits them. */
  cameras: Cam[]
  layerScope: string
  overlayEnabled?: boolean
  /** Why there is nothing to show, in place of the generic prompt. */
  emptyMessage?: string
  onPickCameras?: () => void
  /** The page is filtered to this camera: show it alone, no tour. */
  onlyCameraId?: number | null
  /** The space given to the wall, so the pictures fill it and "Auto"
   *  knows how many fit. Without it pictures are full width and Auto
   *  shows one camera at a time. */
  room?: Room
  /** Close (or give back) the pane the wall sits in. */
  onHide?: () => void
  hideLabel?: string
  hideIcon?: ReactNode
}) {
  const visible = usePageVisible()
  const [prefs, setPrefs] = useState<Prefs>(loadPrefs)
  const [page, setPage] = useState(0)
  const [hover, setHover] = useState(false)
  const [spotlight, setSpotlight] = useState<number | null>(null)
  useEffect(() => {
    try { window.localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)) } catch { /* ignore */ }
  }, [prefs])

  const shown = useMemo(() => {
    if (onlyCameraId == null) return cameras
    const one = cameras.find((c) => c.id === onlyCameraId)
    return one ? [one] : cameras
  }, [cameras, onlyCameraId])
  const count = shown.length
  const slots = prefs.slots === 'auto' ? autoSlots(count, room) : prefs.slots
  const pages = Math.max(1, Math.ceil(count / slots))
  const current = Math.min(page, pages - 1)
  const pageCams = (p: number) => shown.slice(p * slots, p * slots + slots)
  const spotCam = spotlight != null ? shown.find((c) => c.id === spotlight) : undefined
  const tiles = spotCam ? [spotCam] : pageCams(current)
  const one = tiles.length === 1 ? tiles[0] : undefined
  const touring = prefs.touring && pages > 1 && !spotCam
  const held = hover || !visible
  const tourMs = prefs.seconds * 1000

  // The next page starts early, hidden under the one showing.
  const [upNext, setUpNext] = useState<number | null>(null)
  useEffect(() => {
    if (!touring || held) return
    const next = (current + 1) % pages
    const warm = window.setTimeout(() => setUpNext(next), Math.max(0, tourMs - PRELOAD_LEAD_MS))
    const flip = window.setTimeout(() => setPage(next), tourMs)
    return () => {
      window.clearTimeout(warm)
      window.clearTimeout(flip)
      setUpNext(null)
    }
  }, [touring, held, current, pages, tourMs])
  const preload = upNext != null && upNext !== current && upNext < pages ? pageCams(upNext) : null

  const step = (d: number) => setPage((p) => (Math.min(p, pages - 1) + d + pages) % pages)
  const iconBtn = 'rounded p-1 text-[var(--text-dim)] hover:bg-[var(--panel)] hover:text-[var(--text)]'
  const lay = layoutFor(Math.max(1, tiles.length), room)
  const boxStyle: CSSProperties = lay.tileW
    ? { width: lay.tileW * lay.cols, height: Math.round(lay.tileW * 9 / 16) * lay.rows }
    : { aspectRatio: `${lay.cols * 16} / ${lay.rows * 9}` }
  const gridStyle = (n: number): CSSProperties => {
    const l = n === tiles.length ? lay : layoutFor(n, room)
    return { gridTemplateColumns: `repeat(${l.cols}, minmax(0, 1fr))`, gridTemplateRows: `repeat(${l.rows}, minmax(0, 1fr))` }
  }
  // Per-page choices up to the first that holds every camera.
  const slotChoices = SLOT_OPTIONS.filter((s, i) => i === 0 || SLOT_OPTIONS[i - 1] < count)
  const toggleSpot = (id: number) => setSpotlight((s) => (s === id ? null : id))

  const tile = (c: Cam, solo: boolean) => (
    <div key={c.id} className="group relative min-h-0 min-w-0">
      <Feed cam={c} layerScope={layerScope} playing={visible} controls={solo}
            onDoubleClick={count > 1 ? () => toggleSpot(c.id) : undefined} />
      {!solo && (
        <>
          <div className="pointer-events-none absolute inset-x-0 top-0 h-7 bg-gradient-to-b from-black/70 to-transparent" />
          <span className="pointer-events-none absolute left-1.5 top-1 max-w-[80%] truncate text-[10px]
                           font-medium text-white [text-shadow:0_1px_2px_rgba(0,0,0,0.9)]">
            {c.name}
          </span>
          <div className="absolute bottom-1 right-1 opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100">
            <OverlayLayersButton cameraId={c.id} scope={layerScope} variant="video" />
          </div>
        </>
      )}
    </div>
  )

  return (
    <div className="flex min-h-0 flex-col overflow-hidden border border-[var(--border)] bg-[var(--panel-2)]">
      <div className="flex shrink-0 items-center gap-1 border-b border-[var(--border)] px-2 py-1">
        <span className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide">
          <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-[var(--danger)]" aria-hidden="true" />
          Live
        </span>
        {one && slots === 1 && count > 1 && !spotCam ? (
          <select
            value={one.id}
            onChange={(e) => setPage(Math.max(0, shown.findIndex((c) => c.id === Number(e.target.value))))}
            aria-label="Camera on screen"
            className="ml-1 min-w-0 max-w-[40%] truncate rounded border border-[var(--border)]
                       bg-[var(--bg-2)] px-1.5 py-0.5 text-xs"
          >
            {shown.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        ) : one ? (
          <span className="ml-1 min-w-0 truncate text-xs" title={one.name}>{one.name}</span>
        ) : count > 0 ? (
          <span className="ml-1 text-xs text-[var(--text-dim)]">{count} cameras</span>
        ) : null}
        <div className="ml-auto flex items-center gap-0.5">
          {spotCam && (
            <button type="button" className={iconBtn} onClick={() => setSpotlight(null)}
                    aria-label="Back to every camera" title="Back to every camera">
              <Minimize2 size={13} />
            </button>
          )}
          {pages > 1 && !spotCam && (
            <>
              <span className="mr-1 font-mono text-[10px] tabular-nums text-[var(--text-dim)]">
                {current + 1}/{pages}
              </span>
              <button type="button" className={iconBtn} onClick={() => step(-1)}
                      aria-label="Previous page" title="Previous page">
                <ChevronLeft size={14} />
              </button>
              <button type="button" className={iconBtn} onClick={() => step(1)}
                      aria-label="Next page" title="Next page">
                <ChevronRight size={14} />
              </button>
              <button
                type="button"
                className={clsx(iconBtn, prefs.touring && 'text-[var(--accent)]')}
                onClick={() => setPrefs((p) => ({ ...p, touring: !p.touring }))}
                aria-pressed={prefs.touring}
                title={prefs.touring
                  ? `Touring every ${prefs.seconds} s — click to stay on this page`
                  : 'Tour the pages one by one'}
                aria-label="Tour the pages"
              >
                {prefs.touring ? <Pause size={13} /> : <Play size={13} />}
              </button>
              {prefs.touring && (
                <select
                  value={prefs.seconds}
                  onChange={(e) => setPrefs((p) => ({ ...p, seconds: Number(e.target.value) as Prefs['seconds'] }))}
                  aria-label="Seconds per page"
                  title="Seconds on each page"
                  className="mr-1 rounded border border-[var(--border)] bg-[var(--bg-2)] px-1 py-0.5 text-[10px]"
                >
                  {TOUR_OPTIONS.map((s) => <option key={s} value={s}>{s}s</option>)}
                </select>
              )}
            </>
          )}
          {one && <OverlayLayersButton cameraId={one.id} scope={layerScope} />}
          {count > 1 && !spotCam && (
            <MiniSegment<'auto' | Slots>
              label="Cameras per page"
              value={prefs.slots}
              options={[
                { value: 'auto', label: 'Auto', title: `As many as fit at a useful size (now ${slots})` },
                ...slotChoices.map((s) => ({ value: s, label: String(s), title: `${s} per page` })),
              ]}
              onChange={(v) => { setPrefs((p) => ({ ...p, slots: v })); setPage(0) }}
            />
          )}
          {onHide && (
            <button type="button" className={iconBtn} onClick={onHide} aria-label={hideLabel} title={hideLabel}>
              {hideIcon}
            </button>
          )}
        </div>
      </div>

      <div
        className={clsx('relative shrink-0 bg-black', lay.tileW ? 'mx-auto max-w-full' : 'w-full')}
        style={boxStyle}
        onMouseEnter={() => setHover(true)}
        onMouseLeave={() => setHover(false)}
      >
        {touring && (
          <div className="absolute inset-x-0 top-0 z-10 h-[2px] bg-white/5">
            <div
              key={`${current}-${prefs.seconds}-${slots}`}
              className="dash-tour-progress h-full bg-[var(--accent)]"
              style={{ animationDuration: `${tourMs}ms`, animationPlayState: held ? 'paused' : 'running' }}
            />
          </div>
        )}
        {count === 0 ? (
          <Placeholder>
            <CameraOff size={18} />
            {emptyMessage ?? 'This app is not watching any camera yet.'}
            {onPickCameras && (
              <button
                type="button"
                onClick={onPickCameras}
                className="mt-1 inline-flex items-center gap-1 rounded border border-[var(--accent)]
                           px-2 py-1 text-[11px] text-[var(--accent)] hover:bg-[var(--accent)]/10"
              >
                <Settings2 size={12} /> Select cameras
              </button>
            )}
          </Placeholder>
        ) : (
          <>
            {/* The page on screen. Keyed by page, so the page started early
                IS this element when its turn comes; tiles are keyed by
                camera, so a spotlit camera keeps its stream. */}
            <div key={spotCam ? 'spot' : `page-${current}-${slots}`}
                 className="absolute inset-0 z-[1] grid gap-px bg-[#1a1f29]" style={gridStyle(tiles.length)}>
              {tiles.map((c) => tile(c, tiles.length === 1))}
            </div>
            {/* Under it, not opacity 0: Chrome does not start a video it
                is told is invisible. */}
            {preload && !spotCam && (
              <div key={`page-${upNext}-${slots}`} aria-hidden="true" inert
                   className="pointer-events-none absolute inset-0 z-0 grid gap-px bg-[#1a1f29]"
                   style={gridStyle(preload.length)}>
                {preload.map((c) => tile(c, preload.length === 1))}
              </div>
            )}
          </>
        )}
      </div>

      {overlayEnabled === false && (
        <p className="px-2 py-1 text-[10px] leading-tight text-[var(--text-dim)]">
          Boxes are off: an administrator has not allowed this app to draw on live video,
          in the App Catalog.
        </p>
      )}
    </div>
  )
}
