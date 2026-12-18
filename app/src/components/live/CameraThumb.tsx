// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { CameraOff } from 'lucide-react'
import { clsx } from 'clsx'
import { apiService } from '../../lib/apiService'

/**
 * At most this many thumbnails are fetched at once. A grab takes seconds
 * (it waits for a keyframe), and over HTTP/1.1 the browser opens only six
 * connections to a site: a page of 64 preview tiles left every one of them
 * waiting on a grab, and Save queued behind some sixty stills (15 s and
 * more on an 800-camera site). The server grabs four at a time, so four in
 * flight fill tiles just as fast and leave two connections for the app.
 */
const MAX_IN_FLIGHT = 4
let inFlight = 0
const waiting: Array<() => void> = []

function release() {
  inFlight--
  waiting.shift()?.()
}

/** Runs *fetch* when a slot is free. A request cancelled while it waits
 * (its tile scrolled away, the page changed, the editor closed) never goes
 * out; one cancelled in flight is aborted and frees its slot. */
function queued<T>(signal: AbortSignal | undefined, fetch: () => Promise<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const run = () => {
      signal?.removeEventListener('abort', drop)
      if (signal?.aborted) { reject(signal.reason); return }
      inFlight++
      fetch().then(resolve, reject).finally(release)
    }
    const drop = () => {
      const i = waiting.indexOf(next)
      if (i >= 0) { waiting.splice(i, 1); reject(signal?.reason) }
    }
    // A slot handed to a request cancelled meanwhile passes straight on.
    const next = () => { run(); if (signal?.aborted) waiting.shift()?.() }
    if (inFlight < MAX_IN_FLIGHT) { run(); return }
    signal?.addEventListener('abort', drop, { once: true })
    waiting.push(next)
  })
}

/**
 * A camera's still for a picker (GET /tours/thumbnails/:id). Loads only once
 * it scrolls into view, so a list of 1000 cameras asks for the dozen on
 * screen. A grab waits for the camera's next keyframe, so the first look
 * costs seconds; the server and the browser then keep the still five minutes.
 */
export function CameraThumb({ cameraId, className, alt }: { cameraId: number; className?: string; alt: string }) {
  const ref = useRef<HTMLDivElement>(null)
  const [seen, setSeen] = useState(false)
  useEffect(() => {
    const el = ref.current
    if (!el || seen) return
    if (typeof IntersectionObserver === 'undefined') { setSeen(true); return }
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) { setSeen(true); io.disconnect() }
    }, { rootMargin: '120px' })
    io.observe(el)
    return () => io.disconnect()
  }, [seen])

  const still = useQuery({
    queryKey: ['camera-thumb', cameraId],
    enabled: seen,
    queryFn: async ({ signal }) =>
      (await queued(signal, () => apiService.getCameraThumbnail(cameraId, signal))).data as Blob,
    staleTime: 5 * 60_000,
    gcTime: 10 * 60_000,
    // One more try a little later: right after a restart, or while the grab
    // queue is long, the first grab of a live camera can time out.
    retry: 1,
    retryDelay: 3_000,
  })
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    if (!(still.data instanceof Blob)) { setUrl(null); return }
    const u = URL.createObjectURL(still.data)
    setUrl(u)
    return () => URL.revokeObjectURL(u)
  }, [still.data])

  return (
    // No position class here: callers place it (`absolute inset-0` in a
    // preview tile), and a base `relative` would win over theirs in the
    // stylesheet, leaving the still at its natural height, spilling out.
    <div ref={ref} className={clsx('overflow-hidden bg-[#0b0f16] flex items-center justify-center', className)}>
      {url ? (
        <img src={url} alt={alt} className="block w-full h-full object-cover" draggable={false} />
      ) : still.isError ? (
        <CameraOff size={14} className="text-white/35" aria-label={alt} />
      ) : (
        <div className="w-full h-full animate-pulse bg-white/5" aria-hidden="true" />
      )}
    </div>
  )
}
