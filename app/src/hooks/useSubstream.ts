// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/**
 * Play a camera's low-res substream, with the main stream as the fallback.
 * Shared by the tour wall (views/TourView) and Live View (views/LiveView).
 *
 * A broken substream puts its camera on the main stream for SUB_RETRY_MS on
 * every surface; then it is tried again. A slow one (an error that is not
 * the server's "no", or no picture within SUB_STALL_MS) does so only while
 * few cameras are on the main stream for being slow (lib/subFallback): a
 * busy server must not push a whole wall onto heavier streams. An expired
 * token is not a broken substream: the caller fetches a new token and the
 * player tries again.
 */

import { useCallback, useEffect, useReducer, useRef, type RefObject } from 'react'
import { classifySubError, maySlowDrop } from '../lib/subFallback'

/** A substream that neither plays nor errors for this long is treated as
 *  slow. Long, because a tile of a big wall first waits its turn: browsers
 *  send about six requests at a time, and an idle substream takes a second or
 *  two to start. Shorter than the player's own wait for a first frame. */
const SUB_STALL_MS = 25_000
/** A refused request is usually an expired token, which the caller replaces;
 *  this many in a row mean the server does not have the path. */
const MAX_REFUSALS = 3
/** While the main stream's picture is still up (the player connects the
 *  substream beside it), wait this many times longer: a slow PC is the last
 *  one to keep on the main stream. */
const PATIENCE = 3
/** How long a camera whose substream failed stays on the main stream before
 *  the substream is tried again: a slow start once must not cost a 20-tile
 *  wall its cheap streams for the rest of the day. */
const SUB_RETRY_MS = 10 * 60_000

/** Cameras whose substream failed, until when they use the main stream,
 *  and whether they were only slow. */
const NO_SUB = new Map<number, { until: number; slow: boolean }>()
const blockedForMs = (cameraId: number | null) =>
  cameraId == null ? 0 : Math.max(0, (NO_SUB.get(cameraId)?.until ?? 0) - Date.now())

/** Put a camera on the main stream; false when a slow one may not go. */
function block(cameraId: number, slow: boolean): boolean {
  const now = Date.now()
  if (slow) {
    const slowUntil = [...NO_SUB.entries()].filter(([id, b]) => b.slow && id !== cameraId).map(([, b]) => b.until)
    if (!maySlowDrop(slowUntil, now)) return false
  }
  NO_SUB.set(cameraId, { until: now + SUB_RETRY_MS, slow })
  return true
}

export function useSubstream({ cameraId, main, sub, want, active, cameraOnline, boxRef }: {
  cameraId: number | null
  main: string | undefined
  /** Absent when the server offers no substream for this camera. */
  sub: string | undefined
  /** The caller would like the substream now. */
  want: boolean
  /** The player is on screen and should be playing. */
  active: boolean
  /** false = known to be offline: its substream failing says nothing. */
  cameraOnline: boolean | null | undefined
  /** An element around the player, where its media events are seen. */
  boxRef: RefObject<HTMLElement | null>
}): { whep: string | undefined; usingSub: boolean; onError: (message: string) => void } {
  const [, refresh] = useReducer((n: number) => n + 1, 0)
  const blockedMs = blockedForMs(cameraId)
  const blocked = blockedMs > 0
  const usingSub = want && !!sub && !blocked

  // Look again when the block ends.
  useEffect(() => {
    if (!blocked) return
    const timer = window.setTimeout(refresh, blockedForMs(cameraId) + 50)
    return () => window.clearTimeout(timer)
  }, [blocked, cameraId])

  /** Move to the main stream; false when a slow substream may not. */
  const dropSub = useCallback((slow: boolean) => {
    if (cameraId == null || !block(cameraId, slow)) return false
    refresh()
    return true
  }, [cameraId])

  // Read through a ref: the player rebuilds its stream when onError changes.
  const now = useRef({ usingSub, cameraOnline, dropSub })
  now.current = { usingSub, cameraOnline, dropSub }
  const refusals = useRef(0)
  const onError = useCallback((message: string) => {
    const s = now.current
    if (!s.usingSub || s.cameraOnline === false) return
    const failure = classifySubError(message)
    if (failure === 'ignore') return
    if (failure === 'refused') {
      refusals.current += 1
      if (refusals.current < MAX_REFUSALS) return
    }
    // Slow and not allowed to move: the player retries the substream.
    s.dropSub(failure === 'slow')
  }, [])

  // Backstop for a substream that neither plays nor errors.
  useEffect(() => {
    refusals.current = 0
    const box = boxRef.current
    if (!usingSub || !active || !box) return
    let timer = 0
    let waited = 0
    const arm = () => {
      timer = window.setTimeout(() => {
        // A hidden tab may not start its video, and an offline camera cannot.
        if (document.visibilityState === 'hidden' || now.current.cameraOnline === false) return arm()
        waited += 1
        if ((box.querySelector('video')?.readyState ?? 0) >= 2 && waited < PATIENCE) return arm()
        // No picture yet is slow, not broken: keep waiting when too many
        // cameras are on the main stream for that already.
        if (!dropSub(true)) arm()
      }, SUB_STALL_MS)
    }
    arm()
    // Media events do not bubble, but they do pass through the capture phase.
    const onPlaying = () => {
      refusals.current = 0
      window.clearTimeout(timer)
    }
    box.addEventListener('playing', onPlaying, true)
    return () => {
      window.clearTimeout(timer)
      box.removeEventListener('playing', onPlaying, true)
    }
  }, [usingSub, active, sub, dropSub, boxRef])

  return { whep: usingSub ? sub : main, usingSub, onError }
}
