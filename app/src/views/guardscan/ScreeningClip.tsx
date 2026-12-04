/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

// The footage of one screening.
//
// The four photographs answer "who was this". Only the video answers
// "why was it 75%" — whether the guard rushed the back pass, whether
// the customer turned away, whether the wand never came off the hip.
// That is the question a manager opens a partial scan to ask.
//
// Nothing new is recorded for this. A screening already carries the
// camera and the exact instants it ran between, and the platform
// already serves a recorded time range as HLS, so this is a lookup.
//
// It is deliberately forgiving about having no video. Recordings are
// kept 30 days by default and screenings 90, so a screening outliving
// its footage is NORMAL, not a failure — and an operator who meets a
// red error for an expected state learns to distrust the page.

import { useEffect, useRef, useState } from 'react'
import { clsx } from 'clsx'
import { useQuery } from '@tanstack/react-query'
import { Download, Film } from 'lucide-react'
import { apiService } from '../../lib/apiService'
import { useSnackbar } from '../../components/Snackbar'
import { extractApiError } from '../../lib/apiError'
import { Button, Skeleton } from '../../components/ui'
import { VideoPlayer, type VideoPlayerHandle } from '../../components/VideoPlayer'
import type { Screening } from '../../services/guardScanService'

/** Seconds of run-up and run-out around the screening itself, so the
 *  first and last wand pass are not clipped at their own edges. */
const LEAD_S = 5
const TAIL_S = 5

type Session = {
  session_id?: string
  manifest_url?: string
  browser_mp4_url?: string
  needs_remux?: boolean
}

function windowFor(s: Screening): { start: string; end: string; seconds: number } | null {
  if (!s.ended_at) return null
  const end = new Date(s.ended_at).getTime()
  // started_at is derived server-side from the duration; fall back to
  // the duration directly, and to a minute if even that is missing.
  const start = s.started_at
    ? new Date(s.started_at).getTime()
    : end - (s.duration_s ?? 60) * 1000
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return null
  const from = start - LEAD_S * 1000
  const to = end + TAIL_S * 1000
  return {
    start: new Date(from).toISOString(),
    end: new Date(to).toISOString(),
    seconds: (to - from) / 1000,
  }
}

/** Closer than this (percent of the clip) and two markers share a line
 *  at their peril; about the width of one label on the review screen. */
const MARK_GAP_PCT = 6

/** How long after a screening its footage may still be unsaved. */
const FRESH_MS = 15 * 60_000

/** A request to stop the footage on a moment of the screening. `n`
 *  changes on every request, so asking for the same moment twice (after
 *  the operator played on) still moves the picture. */
export type SeekRequest = { at: number; n: number }

/** One marked moment on the strip under the footage. */
export type ClipMark = { label: string; at: number }

export function ScreeningClip({
  screening, videoClassName = 'h-48 w-full', bare = false, fill = false, seek = null, marks, onMark,
  clock,
}: {
  screening: Screening
  /** Size of the picture; the review screen makes it the largest thing on it. */
  videoClassName?: string
  /** No rule and margin above: for a screen where the clip comes first. */
  bare?: boolean
  /** Take the height a flex column leaves over (pair with a
   *  videoClassName of 'min-h-0 flex-1 w-full'). */
  fill?: boolean
  /** Put the footage on this many seconds after the screening started,
   *  and pause there. */
  seek?: SeekRequest | null
  /** Moments to mark under the footage (seconds after the start). */
  marks?: ClipMark[]
  onMark?: (mark: ClipMark) => void
  /** Filled with a reader of where the footage is, in seconds after the
   *  screening started (null while nothing is loaded): what a reviewer's
   *  "the wand is on it now" button records. */
  clock?: { current: (() => number | null) | null }
}) {
  const { showError } = useSnackbar()
  const [exporting, setExporting] = useState(false)
  const range = windowFor(screening)
  const cameraId = screening.camera_id
  const playable = cameraId != null && range != null

  const player = useRef<VideoPlayerHandle>(null)

  useEffect(() => {
    if (!clock) return
    clock.current = () => {
      const el = player.current?.getVideoElement?.()
      return el && el.readyState >= 1 ? Math.max(0, el.currentTime - LEAD_S) : null
    }
    return () => { clock.current = null }
  }, [clock])

  // The clip starts LEAD_S before the screening, so a moment of the
  // screening is LEAD_S further in. The player may still be loading when
  // the request comes (the first click on a freshly opened review), so
  // wait for it to know its duration, for a few seconds at most.
  useEffect(() => {
    if (!seek) return
    let stop = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const attempt = (left: number) => {
      if (stop) return
      const el = player.current?.getVideoElement?.()
      if (el && el.readyState >= 1) {
        const end = Number.isFinite(el.duration) ? el.duration : Infinity
        // Through the handle, so the player knows the pause is meant and
        // does not resume when the seek loads its fragment.
        player.current?.pause()
        el.currentTime = Math.min(Math.max(0, LEAD_S + seek.at), end)
        return
      }
      if (left > 0) timer = setTimeout(() => attempt(left - 1), 250)
    }
    attempt(40)
    return () => { stop = true; clearTimeout(timer) }
  }, [seek])

  const session = useQuery({
    queryKey: ['screening-clip', screening.id],
    queryFn: async () => (await apiService.createHlsPlaybackSession({
      camera_id: cameraId as number,
      start: range!.start,
      end: range!.end,
    })).data as Session,
    enabled: playable,
    // A missing recording is an ANSWER, not a flake — retrying it just
    // delays the honest message.
    retry: 0,
    staleTime: Infinity,
  })

  // Sessions live in the backend's memory, capped per user (24 at the
  // time of writing). Leaking one per screening an operator glances at
  // would lock them out of playback entirely, and the lockout would
  // look like "playback is broken" rather than "you have too many
  // sessions open".
  const sessionIdRef = useRef<string | null>(null)
  sessionIdRef.current = session.data?.session_id ?? sessionIdRef.current
  useEffect(() => () => {
    const id = sessionIdRef.current
    if (id) apiService.deleteHlsPlaybackSession(id).catch(() => {})
  }, [])

  const download = async () => {
    if (!playable) return
    setExporting(true)
    try {
      const stamp = (screening.ended_at ?? '').replace(/[:.]/g, '-').slice(0, 19)
      const { data } = await apiService.createClipExportTicket({
        camera_id: cameraId as number,
        start: range!.start,
        duration: range!.seconds,
        filename: `screening-${screening.id}-${stamp}.mp4`,
      })
      // The backend streams the cut from MediaMTX straight to disk, so
      // an <a> is the whole client side of this.
      const a = document.createElement('a')
      a.href = (data as any).download_url
      a.click()
    } catch (err) {
      showError(extractApiError(err, 'Could not prepare the clip for download.'))
    } finally {
      setExporting(false)
    }
  }

  // Markers seconds apart would print over each other: a marker too
  // close to the last one on its line drops to a second line.
  const placed: { m: ClipMark; pct: number; lane: number }[] = []
  if (marks && range) {
    const last = [-Infinity, -Infinity]
    for (const m of [...marks].sort((a, b) => a.at - b.at)) {
      const pct = Math.min(100, Math.max(0, ((LEAD_S + m.at) / range.seconds) * 100))
      const lane = pct - last[0] >= MARK_GAP_PCT ? 0 : pct - last[1] >= MARK_GAP_PCT ? 1 : 0
      last[lane] = pct
      placed.push({ m, pct, lane })
    }
  }
  const lanes = placed.some((p) => p.lane === 1) ? 2 : 1

  const gone = session.isError
    && (session.error as any)?.response?.status === 404
  // A recording segment is only on disk once it is closed, which can be
  // minutes after the person walked away. "No recordings" for a screening
  // that just ended means "not yet", and saying "not found" would read
  // as lost evidence.
  const ended = screening.ended_at ? Date.parse(screening.ended_at) : NaN
  const tooSoon = session.isError && !gone && Date.now() - ended < FRESH_MS

  return (
    <div className={clsx(!bare && 'mt-4 border-t border-[var(--border)] pt-3',
                         fill && 'flex min-h-0 flex-1 flex-col')}>
      <div className="mb-2 flex items-center gap-2">
        <Film size={13} className="text-[var(--text-dim)]" />
        <span className="text-[11px] font-medium">Footage of this screening</span>
        {playable && !gone && !session.isError && (
          <Button variant="outline" size="sm" className="ml-auto"
                  onClick={download} disabled={exporting}>
            <Download size={13} /> {exporting ? 'Preparing…' : 'Download'}
          </Button>
        )}
      </div>

      {!playable ? (
        <Note>
          {cameraId == null
            ? 'This screening is not tied to a camera core knows, so its footage cannot be found.'
            : 'This screening has no usable time range.'}
        </Note>
      ) : session.isPending ? (
        <Skeleton className={videoClassName} />
      ) : gone ? (
        <Note>
          The video for this screening is no longer kept. Recordings are held for a
          shorter period than the screening record itself.
        </Note>
      ) : tooSoon ? (
        <Note>
          This screening ended moments ago and its video is still being saved.
          <Button variant="outline" size="sm" className="ml-2"
                  onClick={() => session.refetch()} disabled={session.isFetching}>
            {session.isFetching ? 'Checking…' : 'Try again'}
          </Button>
        </Note>
      ) : session.isError ? (
        <Note>{extractApiError(session.error, 'Could not open the footage.')}</Note>
      ) : session.data?.needs_remux && session.data.browser_mp4_url ? (
        <VideoPlayer
          mode="playback"
          ref={player}
          mp4Url={session.data.browser_mp4_url}
          preferredPlaybackType="mp4"
          className={videoClassName}
        />
      ) : session.data?.manifest_url ? (
        <VideoPlayer
          mode="playback"
          ref={player}
          hlsPlaybackUrl={session.data.manifest_url}
          className={videoClassName}
        />
      ) : (
        <Note>No playable footage was returned for this screening.</Note>
      )}

      {/* When each surface was credited, along the clip: the order the
          guard went in at a glance, and a click stops the footage there. */}
      {marks && marks.length > 0 && range && session.isSuccess && (
        <div className={clsx('relative mt-1 shrink-0 rounded bg-[var(--panel)]', lanes > 1 ? 'h-10' : 'h-6')}
             aria-label="When each surface was scanned">
          <div className="absolute inset-x-0 top-1/2 h-px bg-[var(--border)]" aria-hidden="true" />
          {placed.map(({ m, pct, lane }) => {
            const top = lanes > 1 ? (lane === 0 ? '28%' : '72%') : '50%'
            return (
              <button
                key={m.label}
                type="button"
                onClick={() => onMark?.(m)}
                style={{ left: `${pct}%`, top }}
                className="absolute -translate-x-1/2 -translate-y-1/2 whitespace-nowrap rounded
                           border border-[var(--ok)] bg-[var(--panel-2)] px-1 text-[10px] leading-4
                           text-[var(--ok)] hover:bg-[var(--ok)] hover:text-white"
                title={`${m.label} scanned ${m.at.toFixed(1)} s in — show this moment`}
              >
                {m.label}
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}

function Note({ children }: { children: React.ReactNode }) {
  // flex-1: in a review that gives the footage the screen, the message
  // takes the footage's place rather than leaving a blank panel under it.
  return (
    <div className="flex flex-1 items-center justify-center rounded border border-[var(--border)] bg-[var(--panel)]
                    px-3 py-4 text-center text-[11px] text-[var(--text-dim)]">
      {children}
    </div>
  )
}
