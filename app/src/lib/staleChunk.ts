/**
 * Copyright (c) 2026 OpenNVR
 * This file is part of OpenNVR.
 *
 * OpenNVR is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * OpenNVR is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.
 */

// A failed chunk fetch usually means this tab's index.html is from a build
// that was since replaced: the content-hashed chunk files it references no
// longer exist on the server. One forced reload fetches the current
// index.html and everything resolves. NVR tabs stay open across upgrades, so
// this happens after every update.
//
// The guard is a timestamp, not a sticky flag: a flag left set by an earlier
// failure (a second deploy later the same day, a reload that landed while core
// was restarting) used to suppress the reload for the rest of the tab's life,
// leaving the user on the error box. A timestamp only stops a reload loop: a
// failure again within RELOAD_WINDOW_MS of our own reload surfaces to the
// route error boundary.

const RELOAD_AT_KEY = 'opennvr.chunk-reloaded-at'
const RELOAD_WINDOW_MS = 20_000

/** True for the errors browsers raise when a dynamic import or its CSS can't load. */
export function isChunkLoadError(err: unknown): boolean {
  const msg = err instanceof Error ? err.message : String(err ?? '')
  return (
    /Failed to fetch dynamically imported module/i.test(msg) || // Chromium
    /error loading dynamically imported module/i.test(msg) || // Firefox
    /Importing a module script failed/i.test(msg) || // Safari
    /Unable to preload CSS/i.test(msg) // Vite preload helper
  )
}

/**
 * Reload the page unless we already did so within the last few seconds.
 * Returns true when a reload was started.
 */
export function reloadForStaleChunk(): boolean {
  let recent = false
  try {
    const last = Number(sessionStorage.getItem(RELOAD_AT_KEY) || 0)
    recent = Date.now() - last < RELOAD_WINDOW_MS
    if (!recent) sessionStorage.setItem(RELOAD_AT_KEY, String(Date.now()))
  } catch {
    // Private mode: no storage, so no loop guard. Don't auto-reload.
    return false
  }
  if (recent) return false
  window.location.reload()
  return true
}

/** Wrap a dynamic importer so a stale-chunk failure reloads the page once. */
export function reloadOnStale<T>(importer: () => Promise<T>): () => Promise<T> {
  return () =>
    importer().catch((err) => {
      if (!isChunkLoadError(err) || !reloadForStaleChunk()) throw err
      // The page is tearing down: never settle, so no error UI flashes.
      return new Promise<T>(() => {})
    })
}
