// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/**
 * Play a camera's low-res substream, with the main stream as the fallback.
 * Shared by the tour wall (views/TourView) and Live View (views/LiveView).
 *
 * A substream that fails, or that does not play within SUB_STALL_MS, puts
 * its camera on the main stream for SUB_RETRY_MS on every surface; then it
 * is tried again. An expired token is not a broken substream: the caller
 * fetches a new token and the player tries again.
 */

import { useCallback, useEffect, useReducer, useRef, type RefObject } from 'react'

/** A substream that neither plays nor errors for this long is treated as
 *  broken. Long, because a tile of a big wall first waits its turn: browsers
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

/** Cameras whose substream failed, and until when they use the main stream. */
const NO_SUB = new Map<number, number>()
const blockedForMs = (cameraId: number | null) =>
  cameraId == null ? 0 : Math.max(0, (NO_SUB.get(cameraId) ?? 0) - Date.now())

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

  const dropSub = useCallback(() => {
    if (cameraId == null) return
    NO_SUB.set(cameraId, Date.now() + SUB_RETRY_MS)
    refresh()
  }, [cameraId])

  // Read through a ref: the player rebuilds its stream when onError changes.
  const now = useRef({ usingSub, cameraOnline, dropSub })
  now.current = { usingSub, cameraOnline, dropSub }
  const refusals = useRef(0)
  const onError = useCallback((message: string) => {
    const s = now.current
    if (!s.usingSub || s.cameraOnline === false) return
    if (/WHEP connection failed: 40[013]\b/.test(message)) {
      refusals.current += 1
      if (refusals.current < MAX_REFUSALS) return
    }
    if (message.startsWith('HLS')) return // HLS always plays the main stream
    s.dropSub()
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
        dropSub()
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
