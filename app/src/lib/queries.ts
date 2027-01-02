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

// Shared react-query hooks. Views that need the same server data must use
// these instead of calling apiService in a useEffect, so concurrent mounts
// share one request and one cache entry.

import { useMemo } from 'react'
import { QueryClient, keepPreviousData, useQueries, useQuery } from '@tanstack/react-query'
import { apiService } from './apiService'
import type { AspectOverride } from './aspect'
import { canHearCamera } from './cameraAudio'
import { todayLocalKey } from './time'
import { alertsInboxService, type InboxAlert } from '../services/alertsInboxService'
import { useAlertsViewDenied, useRecordingsViewDenied } from '../hooks/usePermissions'

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
})

export type CameraItem = {
  id: number
  name: string
  ip_address: string
  is_active: boolean
  /** Provisioning lifecycle ('provisioned' | 'active' | 'error' | ...), NOT liveness. */
  status?: string | null
  mediamtx_provisioned?: boolean | null
  /**
   * Live connectivity from the backend's in-memory tracker.
   * `null`/absent means UNKNOWN, not offline — the recorder restarted and has
   * not re-seeded yet, or the camera is paused. Render it distinctly.
   */
  live_online?: boolean | null
  /**
   * Why OpenNVR stopped connecting to the camera by itself: the camera
   * refuses the RTSP login ('login'), or accepts it on its other stream and
   * refuses this stream address ('address').
   */
  stream_hold?: 'login' | 'address' | null
  /** Observed recording health: 'recording' | 'stalled' | 'never' | 'off'. */
  recording_state?: string | null
  last_recording_at?: string | null
  /** Operator's display-aspect override; null means auto-detect (#354). */
  display_aspect_ratio?: AspectOverride | null
  /** Free-text site or zone ("North", "Branch 12"); tours group cameras by it. */
  location?: string | null
  /** The escalation proposal (weak evidence on the sub stream → detect on
   *  main?) or the decision in force; absent when there is nothing to show. */
  escalation?: { status: 'proposed' | 'accepted' | 'dismissed'; reasons: string[]; review_due: boolean } | null
  /** Can pan/tilt/zoom: false hides PTZ controls; null/absent = not known yet. */
  ptz_supported?: boolean | null
}

/** What a video surface needs to render a camera at the right shape. A named
 *  type so the props can be spread at every call site as one unit. */
export type CameraAspect = {
  displayAspectOverride?: AspectOverride | null
}

export type CameraListResp = {
  cameras: CameraItem[]
  total: number
  /** Active/inactive under the same search and location, whatever `status` picked. */
  counts?: { all: number; active: number; inactive: number }
}

export type CameraListParams = {
  skip?: number
  limit?: number
  active_only?: boolean
  /** All / active / inactive; overrides active_only when given. */
  status?: 'all' | 'active' | 'inactive'
  q?: string
  /** One location (any case), or no_location for cameras without one. */
  location?: string
  no_location?: boolean
  /** The cameras of one camera group. */
  group_id?: number
}

/**
 * The camera list, and the only place the UI learns a camera's live state.
 *
 * Kept fresh two ways. The events socket invalidates this key on every
 * `camera_status` transition (see CameraStatusProvider), which covers
 * connects and disconnects within a second or so. The interval below is the
 * floor under that, and it is not optional:
 *
 * * `recording_state` is TIME-derived — a camera silently crosses the
 *   watchdog's stall threshold with no event on the bus, so push alone can
 *   never keep that badge honest;
 * * a camera already streaming when the backend restarted seeds silently
 *   (handle_signal only emits when the previous state was False), so no
 *   transition is ever published for it.
 */
export function useCameras(
  params: CameraListParams = { active_only: true },
) {
  return useQuery({
    queryKey: ['cameras', params],
    queryFn: async () => {
      const { data } = await apiService.getCameras(params)
      return data as CameraListResp
    },
    refetchInterval: 60_000,
    refetchOnWindowFocus: true,
    // Paginating or typing in the search box swaps the query key; without
    // this the table would blank out and remount on every keystroke pause.
    placeholderData: keepPreviousData,
  })
}

/**
 * Whether this user may hear a camera's sound: `(cameraId) => boolean`.
 * One shared request for every player on the page (lib/cameraAudio.ts).
 */
export function useCameraAudio(): (cameraId: number | null | undefined) => boolean {
  const { data } = useQuery({
    queryKey: ['camera-audio-access'],
    queryFn: async () => (await apiService.getAudioAccess()).data.camera_ids as number[],
    staleTime: 30_000,
    refetchOnWindowFocus: true,
  })
  return (cameraId) => canHearCamera(data, cameraId)
}

/**
 * Per-camera display-aspect settings, keyed by camera id, for surfaces that
 * show video but only know a camera_id (playback, sync playback).
 *
 * active_only:false because a paused camera's recordings are still played
 * back, and they need the same correction. A missing entry is not a problem:
 * it means "auto", and the known-mode detection in lib/aspect.ts still runs.
 */
export function useCameraAspects(): Record<number, CameraAspect> {
  const { data } = useCameras({ active_only: false })
  return useMemo(() => {
    const out: Record<number, CameraAspect> = {}
    for (const c of data?.cameras ?? []) {
      out[c.id] = { displayAspectOverride: c.display_aspect_ratio ?? null }
    }
    return out
  }, [data])
}

/**
 * Media-server reachability, shared so every caller resolves to one request.
 * When this is down every camera's stream badge is meaningless, so the UI
 * says so once rather than reporting each camera as individually broken.
 */
export function useMediaMtxHealth() {
  return useQuery({
    queryKey: ['mtx-health'],
    queryFn: async () => {
      const { data } = await apiService.mtxHealth()
      return data as { status?: string }
    },
    refetchInterval: 30_000,
    staleTime: 10_000,
  })
}

export function useRecordingsByDate() {
  // The footage summary is recorded history: recordings.view (#1155). The
  // dashboard's footage figures stay empty rather than retrying a 403.
  const denied = useRecordingsViewDenied()
  return useQuery({
    enabled: !denied,
    queryKey: ['recordings-by-date'],
    queryFn: async () => {
      const { data } = await apiService.getRecordingsByDate()
      return data as {
        cameras?: {
          camera_id?: number
          camera_name?: string
          /** Number of local days with footage for this camera. */
          recording_count?: number
          /** This camera's total footage duration in seconds. */
          total_duration?: number
          recordings?: { date: string; total_duration?: number; segment_count?: number }[]
        }[]
        /** Camera-day count (1 per camera per local day) — not a file count. */
        total_recordings?: number
        /** Total footage duration in seconds across all cameras. */
        total_duration?: number
        mediamtx_available?: boolean
      }
    },
  })
}

export type SegmentsResponse = {
  segments?: { start: string; duration: number; playback_url?: string }[]
  live_edge_start?: string | null
  camera_id?: number
}

/**
 * Per-camera timeline segments for one LOCAL day.
 *
 * The RAW response is what's cached: react-query's structural sharing keeps
 * it referentially stable when the server returns identical data, so a poll
 * tick that changes nothing re-renders nothing (this is what killed the old
 * "fresh objects every 15s invalidate the world" cascade). Parse to
 * timeline shapes with useMemo on the consumer side.
 */
export function useCameraSegments(
  cameraId: number,
  date: string | null,
  opts: { poll?: boolean; pollMs?: number } = {}
) {
  const polling = !!opts.poll && date === todayLocalKey()
  return useQuery({
    queryKey: ['segments', cameraId, date],
    enabled: cameraId > 0 && !!date,
    queryFn: async () => {
      const { data } = await apiService.getSegments(cameraId, date || undefined)
      return data as SegmentsResponse
    },
    // Only today's timeline grows; historical days never change.
    refetchInterval: polling ? opts.pollMs ?? 15_000 : false,
    staleTime: polling ? 5_000 : 60_000,
  })
}

export type FootageResponse = {
  camera_id: number
  date: string
  /** Day start, UTC ISO. Bucket i covers start + i * bucket_seconds. */
  start: string
  bucket_seconds: number
  bytes: number[]
  seconds: number[]
}

/** Footage stored per bucket for each camera (the hourly archive grid). */
export function useFootageForCameras(
  cameraIds: number[],
  date: string | null,
  opts: { enabled?: boolean } = {}
) {
  const on = opts.enabled ?? true
  const polling = date === todayLocalKey()
  return useQueries({
    queries: cameraIds.map((id) => ({
      queryKey: ['footage', id, date],
      enabled: on && id > 0 && !!date,
      queryFn: async () => {
        const { data } = await apiService.getFootage(id, date as string)
        return data as FootageResponse
      },
      refetchInterval: on && polling ? 60_000 : (false as const),
      staleTime: polling ? 30_000 : 10 * 60_000,
    })),
  })
}

/** Multi-camera variant for the sync playback grid (one query per camera). */
export function useSegmentsForCameras(
  cameraIds: number[],
  date: string | null,
  opts: { poll?: boolean; pollMs?: number } = {}
) {
  const polling = !!opts.poll && date === todayLocalKey()
  return useQueries({
    queries: cameraIds.map((id) => ({
      queryKey: ['segments', id, date],
      enabled: id > 0 && !!date,
      queryFn: async () => {
        const { data } = await apiService.getSegments(id, date || undefined)
        return data as SegmentsResponse
      },
      refetchInterval: polling ? opts.pollMs ?? 15_000 : (false as const),
      staleTime: polling ? 5_000 : 60_000,
    })),
  })
}

/** `in_use`: object detection runs on this device. */
export type HardwareDevice = { name: string; count: number; in_use: boolean }

export type SystemResourcesResp = {
  sampled_at?: string
  scope?: string
  /** "host-agent": the machine's own numbers (services/host_agent.py);
   *  "core": core's container — on Docker Desktop, Docker's VM. */
  measured_by?: 'host-agent' | 'core'
  temperatures?: { label: string; celsius: number }[]
  host_disks?: { mount: string; total_bytes: number; free_bytes: number }[]
  monitoring_available?: boolean
  cpu_percent?: number | null
  load_avg?: number[] | null
  memory?: { total: number; used: number; percent: number } | null
  disk?: { path: string; total: number; used: number; free: number; percent: number } | null
  disk_error?: string | null
  /** Background loops (watchdog, retention, status checks…) that stopped.
   *  Empty while all run; the health bar shows a chip only when not. */
  background_tasks?: { stopped: { name: string; label: string; description: string }[] } | null
  /** Accelerators in use (NPU, GPU) and how busy each is: a share of the device's
   *  time spent computing, from the inference time the detector and the adapters
   *  report (no kernel counter on most boards). [] when nothing runs on one. */
  accelerators?: { kind: string; name: string; busy_percent: number | null; users: { name: string; percent: number }[]; source: string; inflight?: number | null }[]
  /** What the machine has, whether or not anything uses it. An empty list means
   *  "not detected": a VM sees only what its hypervisor passes through. */
  hardware?: {
    cpu_model: string | null
    cpu_cores: number | null
    cpu_threads: number | null
    gpus: HardwareDevice[]
    npus: HardwareDevice[]
  }
  active_alerts?: { alert_type: string; severity: string; description: string; since?: string }[]
  /** Disk rotation in force: core deletes the oldest recordings to keep its headroom (null when not). */
  rotation?: {
    active: boolean
    description?: string
    min_free_gb?: number
    free_gb?: number | null
    recordings_gb?: number
    effective_retention_hours?: number | null
    unreachable?: boolean
    /** Deleting every recording would not reach the purge's target: the disk is full of other data. */
    target_unreachable?: boolean
    /** Minutes of footage kept per camera in that state (null otherwise). */
    kept_minutes?: number | null
    /** What takes the space on the recordings volume, in GB (measured at most once an hour). */
    consumers?: { recordings_gb: number; evidence_gb: number; quarantine_gb: number; other_gb: number } | null
  } | null
  thresholds?: {
    enabled?: boolean
    cpu_percent_threshold?: number | null
    memory_percent_threshold?: number | null
    disk_min_free_gb?: number | null
    disk_used_percent_threshold?: number | null
    /** The rotation floor in force and the line a margin below it where the
     *  disk alarm rings when the GB field above is empty (null: rotation off). */
    disk_floor_gb?: number | null
    disk_alarm_gb?: number | null
  }
}

/** Host CPU/RAM/disk snapshot — shared by the Dashboard health card, the
 * disk-critical banner, and RecordingSettings (one cache entry, one poll). */
export function useSystemResources() {
  return useQuery({
    queryKey: ['system-resources'],
    queryFn: async () => {
      const { data } = await apiService.getSystemResources()
      return data as SystemResourcesResp
    },
    refetchInterval: 15_000,
    staleTime: 5_000,
  })
}

export function useSuricataStats(limit = 5000) {
  return useQuery({
    queryKey: ['suricata-stats', limit],
    queryFn: async () => {
      const { data } = await apiService.getSuricataStats({ limit })
      return data as {
        by_severity?: Record<string, number>
        total_alerts?: number
        timeseries?: { ts: string; count: number }[]
      }
    },
  })
}

export type ResourceHistoryPoint = {
  /** Unix seconds. */
  ts: number
  cpu_percent: number | null
  memory_percent: number | null
  npu_percent?: number | null
  gpu_percent?: number | null
  disk_percent: number | null
  disk_free: number | null
}

/**
 * Host resource trend from the monitor's in-memory ring buffers (15s grain
 * up to an hour, 5-minute averages beyond). Empty after a core restart —
 * render "collecting" rather than a flat line.
 */
export function useSystemResourcesHistory(minutes = 60) {
  return useQuery({
    queryKey: ['system-resources-history', minutes],
    queryFn: async () => {
      const { data } = await apiService.getSystemResourcesHistory({ minutes })
      return (data?.samples ?? []) as ResourceHistoryPoint[]
    },
    refetchInterval: 30_000,
    staleTime: 10_000,
  })
}

/** Core API liveness, version and uptime. A failure here usually means the
 *  whole backend is unreachable, so every other query is failing with it.
 *  Uses /api/v1/system/info rather than the bare /health route: nginx and
 *  the dev proxy only forward /api to the core, so /health answers with the
 *  SPA (or a 404) and says nothing about the backend. */
export function useCoreHealth() {
  return useQuery({
    queryKey: ['core-health'],
    queryFn: async () => {
      const { data } = await apiService.getSiteInfo()
      return data as {
        version?: string
        uptime_s?: number
        name?: string | null
        server_time?: string
        clock?: {
          /** NTP-disciplined; null when it cannot be known (Docker Desktop, WSL2). */
          synchronized: boolean | null
          last_jump: { delta_seconds: number; at: string; streams_restarted: number; streams_failed: number } | null
        }
      }
    },
    refetchInterval: 30_000,
    staleTime: 10_000,
    retry: 0,
  })
}

/** AI engine (KAI-C) reachability. `kai_c_status` is 'ok' when up; the
 *  core reports 'error' with a message when it cannot reach it. */
export type Tier0HealthResp = {
  available: boolean
  reason?: 'disabled' | 'unreachable' | 'parse_error'
  mode?: 'not_running' | 'off' | 'shadow' | 'enforce'
  health?: { workers_up: number; workers_total: number; frames_dropped_total?: number }
  backend?: {
    backend: string
    requested: string
    effective: string
    accelerated: boolean
    fallback: boolean
  } | null
}

/**
 * The detect-pipeline as the health bar reads it: reachable, decoding,
 * and on the hardware it was asked for. Scraped by core from the
 * pipeline's /metrics; `available: false` with a reason is a normal
 * answer (gate off, not deployed, or — the one that matters — down).
 */
/** ``enabled: false`` for an account that may not read it (ai.view). */
export function useTier0Health(enabled = true) {
  return useQuery({
    queryKey: ['tier0-health'],
    enabled,
    queryFn: async () => {
      const { data } = await apiService.getTier0Metrics()
      return data as Tier0HealthResp
    },
    refetchInterval: 30_000,
    staleTime: 15_000,
    retry: 0,
  })
}

export function useKaiCHealth(enabled = true) {
  return useQuery({
    queryKey: ['kaic-health'],
    enabled,
    queryFn: async () => {
      const { data } = await apiService.checkKaiCHealth()
      return data as { kai_c_status?: string; adapters?: Record<string, unknown>; message?: string | null }
    },
    refetchInterval: 60_000,
    staleTime: 30_000,
    retry: 0,
  })
}

/**
 * Unacknowledged operator alarms — the bell's badge and the dashboard's
 * alarm feed read this one cache entry, so both agree and poll once.
 *
 * Keeps polling in a background tab: react-query otherwise pauses interval
 * refetches while the document is hidden, and an alarm poll that stops when
 * the operator switches tabs cannot ring the siren (see AlertBell).
 */
export function useUnackedAlerts() {
  // Alarms need alerts.view (#1155): without it the bell keeps its system
  // health alerts and the alarm figures stay empty, no 403s every 10 s.
  const denied = useAlertsViewDenied()
  return useQuery({
    enabled: !denied,
    queryKey: ['alerts-inbox-unacked'],
    queryFn: async () => {
      const { data } = await alertsInboxService.listInboxAlerts({ unacked: true, limit: 50 })
      return data as { alerts: InboxAlert[]; unacked_count: number }
    },
    refetchInterval: 10_000,
    refetchIntervalInBackground: true,
  })
}
