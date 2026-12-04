/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

// Every door this app watches, live.
//
// One camera beside the list used to be all the page showed, and the
// operator had to pick which. A site with two screening points wants
// both in view, the way the dashboard's wall shows the fleet: one at a
// time on a timed tour (big enough to see the wand), or all at once.
//
// What is drawn on the picture (the app's boxes, people, the scan zone)
// is chosen per camera with the same layer button every live view
// carries, so a choice made here also holds on the dashboard's tile.
//
// Lifted from the dashboard wall (views/dashboard/widgets/LiveWallWidget)
// on purpose, including its two lessons: the next camera starts playing
// a few seconds before its turn, hidden under the one on screen, so a
// switch never shows "Connecting…"; and the stream info is cached under
// the same key, so this page and the dashboard share one token.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { clsx } from 'clsx'
import {
  CameraOff, ChevronLeft, ChevronRight, LayoutGrid, Pause, Play, Settings2, Square,
} from 'lucide-react'
import { apiService } from '../../lib/apiService'
import { rebaseToCurrentOrigin } from '../../lib/streamUrl'
import { useCameraStatus } from '../../hooks/useCameraStatus'
import { usePageVisible } from '../../hooks/usePageVisible'
import { VideoPlayer } from '../../components/VideoPlayer'
import { OverlayLayersButton } from '../../components/live/OverlayLayersButton'

type Cam = { id: number; name: string }
type StreamInfo = { urls?: { webrtc?: string; webrtc_sub?: string; hls?: string }; token?: string }

const TOUR_OPTIONS = [8, 15, 30] as const
/** How long before its turn the next camera starts, hidden. */
const PRELOAD_LEAD_MS = 4_000
const PREFS_KEY = 'opennvr.guardscan.wall'
type Prefs = { mode: 'tour' | 'grid'; seconds: (typeof TOUR_OPTIONS)[number]; touring: boolean }

function loadPrefs(): Prefs {
  try {
    const p = JSON.parse(window.localStorage.getItem(PREFS_KEY) || 'null')
    if (p && (p.mode === 'tour' || p.mode === 'grid')
        && TOUR_OPTIONS.includes(p.seconds) && typeof p.touring === 'boolean') return p
  } catch { /* private mode: defaults */ }
  return { mode: 'tour', seconds: 15, touring: true }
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
  cameras, layerScope, overlayEnabled, emptyMessage, onPickCameras, onlyCameraId, fitRows = 1,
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
  /** How many full-width 16:9 pictures the space given to this fits,
   *  one above the other. When every camera fits, they are all shown
   *  stacked: a tour exists for want of room, and a tall column beside
   *  the list otherwise sat empty under one picture. */
  fitRows?: number
}) {
  const visible = usePageVisible()
  const [prefs, setPrefs] = useState<Prefs>(loadPrefs)
  const [index, setIndex] = useState(0)
  const [hover, setHover] = useState(false)
  useEffect(() => {
    try { window.localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)) } catch { /* ignore */ }
  }, [prefs])

  const shown = useMemo(() => {
    if (onlyCameraId == null) return cameras
    const one = cameras.find((c) => c.id === onlyCameraId)
    return one ? [one] : cameras
  }, [cameras, onlyCameraId])
  const count = shown.length
  const current = count ? Math.min(index, count - 1) : 0
  const cam = shown[current]
  const stacked = count > 1 && fitRows >= count
  const grid = stacked || (prefs.mode === 'grid' && count > 1)
  const touring = !grid && prefs.touring && count > 1
  const held = hover || !visible
  const tourMs = prefs.seconds * 1000

  const [upNext, setUpNext] = useState<number | null>(null)
  useEffect(() => {
    if (!touring || held) return
    const next = (current + 1) % count
    const warm = window.setTimeout(() => setUpNext(next), Math.max(0, tourMs - PRELOAD_LEAD_MS))
    const flip = window.setTimeout(() => setIndex(next), tourMs)
    return () => {
      window.clearTimeout(warm)
      window.clearTimeout(flip)
      setUpNext(null)
    }
  }, [touring, held, current, count, tourMs])

  const step = (d: number) => setIndex((i) => (Math.min(i, count - 1) + d + count) % count)
  const iconBtn = 'rounded p-1 text-[var(--text-dim)] hover:bg-[var(--panel)] hover:text-[var(--text)]'
  const cols = stacked ? 1 : count <= 1 ? 1 : count <= 4 ? 2 : 3
  // The grid is as tall as its tiles need, so two cameras sit side by
  // side at 16:9 instead of in black bands inside one 16:9 frame.
  const rows = grid ? Math.max(1, Math.ceil(count / cols)) : 1
  const ratio = grid ? `${cols * 16} / ${rows * 9}` : '16 / 9'

  return (
    <div className="flex min-h-0 flex-col overflow-hidden border border-[var(--border)] bg-[var(--panel-2)]">
      <div className="flex shrink-0 items-center gap-1 border-b border-[var(--border)] px-2 py-1">
        <span className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide">
          <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-[var(--danger)]" aria-hidden="true" />
          Live
        </span>
        {!grid && cam && (
          count > 1 ? (
            <select
              value={cam.id}
              onChange={(e) => setIndex(Math.max(0, shown.findIndex((c) => c.id === Number(e.target.value))))}
              aria-label="Camera on screen"
              className="ml-1 min-w-0 max-w-[45%] truncate rounded border border-[var(--border)]
                         bg-[var(--bg-2)] px-1.5 py-0.5 text-xs"
            >
              {shown.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          ) : (
            <span className="ml-1 min-w-0 truncate text-xs" title={cam.name}>{cam.name}</span>
          )
        )}
        {grid && <span className="ml-1 text-xs text-[var(--text-dim)]">{count} cameras</span>}
        <div className="ml-auto flex items-center gap-0.5">
          {!grid && count > 1 && (
            <>
              <span className="mr-1 font-mono text-[10px] tabular-nums text-[var(--text-dim)]">
                {current + 1}/{count}
              </span>
              <button type="button" className={iconBtn} onClick={() => step(-1)}
                      aria-label="Previous camera" title="Previous camera">
                <ChevronLeft size={14} />
              </button>
              <button type="button" className={iconBtn} onClick={() => step(1)}
                      aria-label="Next camera" title="Next camera">
                <ChevronRight size={14} />
              </button>
              <button
                type="button"
                className={clsx(iconBtn, prefs.touring && 'text-[var(--accent)]')}
                onClick={() => setPrefs((p) => ({ ...p, touring: !p.touring }))}
                aria-pressed={prefs.touring}
                title={prefs.touring
                  ? `Touring every ${prefs.seconds} s — click to stay on this camera`
                  : 'Tour the cameras one by one'}
                aria-label="Tour the cameras"
              >
                {prefs.touring ? <Pause size={13} /> : <Play size={13} />}
              </button>
              {prefs.touring && (
                <select
                  value={prefs.seconds}
                  onChange={(e) => setPrefs((p) => ({ ...p, seconds: Number(e.target.value) as Prefs['seconds'] }))}
                  aria-label="Seconds per camera"
                  title="Seconds on each camera"
                  className="rounded border border-[var(--border)] bg-[var(--bg-2)] px-1 py-0.5 text-[10px]"
                >
                  {TOUR_OPTIONS.map((s) => <option key={s} value={s}>{s}s</option>)}
                </select>
              )}
            </>
          )}
          {!grid && cam && <OverlayLayersButton cameraId={cam.id} scope={layerScope} />}
          {count > 1 && !stacked && (
            <button
              type="button"
              className={iconBtn}
              onClick={() => setPrefs((p) => ({ ...p, mode: p.mode === 'grid' ? 'tour' : 'grid' }))}
              aria-label={grid ? 'One camera at a time' : 'All cameras at once'}
              title={grid ? 'One camera at a time' : 'All cameras at once'}
            >
              {grid ? <Square size={13} /> : <LayoutGrid size={13} />}
            </button>
          )}
        </div>
      </div>

      <div
        className="relative w-full shrink-0 bg-black"
        style={{ aspectRatio: ratio }}
        onMouseEnter={() => setHover(true)}
        onMouseLeave={() => setHover(false)}
      >
        {touring && (
          <div className="absolute inset-x-0 top-0 z-10 h-[2px] bg-white/5">
            <div
              key={`${current}-${prefs.seconds}`}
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
        ) : grid ? (
          <div className="absolute inset-0 grid gap-px bg-[#1a1f29]"
               style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}>
            {shown.map((c, i) => (
              <div key={c.id} className="group relative min-h-0 min-w-0">
                <Feed cam={c} layerScope={layerScope} playing={visible} controls={false}
                      onDoubleClick={() => { setIndex(i); setPrefs((p) => ({ ...p, mode: 'tour', touring: false })) }} />
                <div className="pointer-events-none absolute inset-x-0 top-0 h-7 bg-gradient-to-b from-black/70 to-transparent" />
                <span className="pointer-events-none absolute left-1.5 top-1 max-w-[80%] truncate text-[10px]
                                 font-medium text-white [text-shadow:0_1px_2px_rgba(0,0,0,0.9)]">
                  {c.name}
                </span>
                <div className="absolute bottom-1 right-1 opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100">
                  <OverlayLayersButton cameraId={c.id} scope={layerScope} variant="video" />
                </div>
              </div>
            ))}
          </div>
        ) : cam ? (
          <>
            {/* The camera on screen, keyed by camera so the one that was
                preloaded IS this element when its turn comes. */}
            <div key={cam.id} className="absolute inset-0 z-[1]">
              <Feed cam={cam} layerScope={layerScope} playing={visible} controls />
            </div>
            {/* Under it, not opacity 0: Chrome does not start a video it
                is told is invisible. */}
            {upNext != null && upNext !== current && shown[upNext] && (
              <div key={shown[upNext].id} className="pointer-events-none absolute inset-0 z-0" aria-hidden="true" inert>
                <Feed cam={shown[upNext]} layerScope={layerScope} playing={visible} controls />
              </div>
            )}
          </>
        ) : null}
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
