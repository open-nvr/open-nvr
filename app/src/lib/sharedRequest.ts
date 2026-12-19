// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/**
 * One request shared by every caller for a while. A wall of tiles all asking
 * the server the same question at once (the WebRTC settings, before each
 * tile connects) sends one request instead of one per tile: a 64-tile tour
 * page used to spend ~12 s on 64 identical calls before it could connect.
 */

export type SharedRequest<T> = {
  (): Promise<T>
  /** Forget the answer: the next call asks again (the settings were saved). */
  clear: () => void
}

/** `load` called at most once per `ttlMs`; callers in between, and callers
 *  while it is still in flight, get the same promise. A failure is not
 *  kept: the next call asks again. */
export function sharedFor<T>(
  load: () => Promise<T>,
  ttlMs: number,
  now: () => number = Date.now,
): SharedRequest<T> {
  let cached: { at: number; value: Promise<T> } | null = null
  const get = (() => {
    const t = now()
    if (cached && t - cached.at < ttlMs) return cached.value
    const entry = { at: t, value: load() }
    cached = entry
    entry.value.catch(() => {
      if (cached === entry) cached = null
    })
    return entry.value
  }) as SharedRequest<T>
  get.clear = () => {
    cached = null
  }
  return get
}
