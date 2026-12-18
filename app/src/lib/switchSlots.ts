// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/**
 * Tiles changing stream take turns. A tile that changes plays the old stream
 * and connects the new one at once; a whole wall doing that together (a
 * layout change, the HD button) would double the load on the very PC the
 * substreams are there to spare.
 */

/** Tiles that may be connecting their next stream at the same time. */
export const MAX_SWITCHING = 4

let busy = 0
const queue: Array<() => void> = []

/** Calls `start` when there is a free turn, possibly at once. The returned
 *  function gives the turn back, or leaves the queue; call it when the
 *  attempt ends, however it ends. Calling it twice does nothing. */
export function takeTurn(start: () => void): () => void {
  let state: 'waiting' | 'running' | 'done' = 'waiting'
  const run = () => {
    state = 'running'
    busy += 1
    start()
  }
  const release = () => {
    if (state === 'done') return
    const was = state
    state = 'done'
    if (was === 'waiting') {
      queue.splice(queue.indexOf(run), 1)
      return
    }
    busy -= 1
    if (busy < MAX_SWITCHING) queue.shift()?.()
  }
  if (busy < MAX_SWITCHING) run()
  else queue.push(run)
  return release
}
