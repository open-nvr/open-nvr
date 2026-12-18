// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/**
 * When a camera's substream should give way to its main stream (issue #1371).
 * Pure, so the node tests cover it; hooks/useSubstream keeps the state.
 *
 * A substream can be broken: the server says the path does not exist, keeps
 * refusing it, or the browser cannot play its codec. Then the main stream is
 * the only picture there is, and the camera moves to it at once.
 *
 * A substream can also just be slow, because the whole server or network is
 * busy: every tile of a big wall waits its turn. Moving those cameras to the
 * main stream makes the server and network busier still, so the next tiles
 * are slower, and over a few pages the whole wall ends up on main streams
 * that do not connect at all. So only a few cameras at a time move to the
 * main stream for being slow: enough for one camera with a bad substream,
 * never a whole wall.
 */

/** broken: move to the main stream. refused: count it (often an expired
 *  token the caller replaces). slow: move only while maySlowDrop() says so.
 *  ignore: says nothing about the substream. */
export type SubFailure = 'broken' | 'refused' | 'slow' | 'ignore'

/** At most this many cameras at a time on the main stream for being slow. */
export const SLOW_DROP_LIMIT = 3

/** What a player error says about the substream it was playing. */
export function classifySubError(message: string): SubFailure {
  if (message.startsWith('HLS')) return 'ignore' // HLS always plays the main stream
  if (/WHEP connection failed: 40[013]\b/.test(message)) return 'refused'
  if (message === 'Camera offline') return 'broken' // WHEP 404: no such path
  if (/codec/i.test(message)) return 'broken'
  return 'slow' // 5xx from a busy proxy, a network error, a failed setup
}

/** May one more camera move to the main stream for being slow? `slowUntil`:
 *  until when each camera already moved for being slow stays there. */
export function maySlowDrop(slowUntil: Iterable<number>, now: number): boolean {
  let active = 0
  for (const until of slowUntil) if (until > now) active += 1
  return active < SLOW_DROP_LIMIT
}
