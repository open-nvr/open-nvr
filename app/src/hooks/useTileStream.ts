// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/** Measures a Live View tile and says which stream suits it (lib/tileStream). */

import { useEffect, useLayoutEffect, useState, type RefObject } from 'react'
import { pictureWidth, tileWantsSub } from '../lib/tileStream'

/** Changes settle first, so dragging a window edge is one change, and a tile
 *  left for a moment (fullscreen closed and opened again) is none. */
const TO_MAIN_MS = 250
const TO_SUB_MS = 3_000

/**
 * true = substream, false = main stream, null = not known yet: the caller
 * starts no player until `ready`, so a wall does not open every main stream
 * only to replace it.
 */
export function useTileStream(tileRef: RefObject<HTMLElement | null>, o: {
  ready: boolean
  cameras: number
  attention: boolean
  fullQuality: boolean
}): boolean | null {
  const { ready, cameras, attention, fullQuality } = o
  const [width, setWidth] = useState<number | null>(null)
  const [onSub, setOnSub] = useState<boolean | null>(null)

  useLayoutEffect(() => {
    const el = tileRef.current
    if (!el) return
    const measure = () => setWidth(pictureWidth(el.clientWidth, el.clientHeight, window.devicePixelRatio))
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [tileRef])

  const want = !ready || width == null ? null : tileWantsSub({
    cameras, pictureWidth: width, onSub: onSub === true, attention, fullQuality,
  })

  useLayoutEffect(() => {
    if (want != null) setOnSub((cur) => cur ?? want)
  }, [want])

  useEffect(() => {
    if (want == null || onSub == null || want === onSub) return
    const timer = window.setTimeout(() => setOnSub(want), want ? TO_SUB_MS : attention || fullQuality ? 0 : TO_MAIN_MS)
    return () => window.clearTimeout(timer)
  }, [want, onSub, attention, fullQuality])

  return onSub
}
