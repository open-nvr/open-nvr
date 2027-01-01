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

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { apiService } from '../lib/apiService'
import { useAuth } from '../auth/AuthContext'
import { setAccountAlarmSound } from '../lib/alarmSound'
import { useTranslation } from '../i18n'

/**
 * Administration permissions act for a non-administrator only while
 * delegated administration is switched on (server/services/delegation.py).
 * With it off the server refuses them, so the dashboard treats them as not
 * held. Administrators (the system administrator, or anyone holding
 * full_access) hold them either way.
 */
export const DELEGATED_PERMISSIONS: ReadonlySet<string> = new Set([
  'users.view', 'users.manage', 'roles.view', 'roles.manage', 'permissions.manage',
])

type PermissionsState = {
  permissions: string[]
  isSuperuser: boolean
  /** The system administrator, or a full_access holder: every
   *  administration page (server/services/owner.is_admin). Cameras still
   *  follow grants: use canManageCamera, not this. */
  isAdmin: boolean
  delegatedAdmin: boolean
  /** Cameras the account may configure; null = every camera. */
  manageableCameraIds: number[] | null
  loading: boolean
  error: string | null
}

type PermissionsContextType = PermissionsState & {
  hasPermission: (permission: string) => boolean
  hasAnyPermission: (...permissions: string[]) => boolean
  hasAllPermissions: (...permissions: string[]) => boolean
  /** Whether the account may configure this camera (the server's per-camera
   *  manage rule, services/camera_scope). */
  canManageCamera: (cameraId: number | null | undefined) => boolean
  /** Whether the account may configure at least one camera. */
  managesAnyCamera: boolean
  refresh: () => Promise<void>
}

const PermissionsContext = createContext<PermissionsContextType | undefined>(undefined)

/** lib/api fires this on a 403 it has no other use for: the account's
 *  rights may have changed under the dashboard (RBAC plan P4a). */
export const PERMISSIONS_STALE_EVENT = 'permissions-stale'

/** At most one background re-read per this many ms, whatever asks. */
const REFRESH_THROTTLE_MS = 10_000
/** Re-read while the tab is visible, so a change made by an administrator
 *  reaches an open dashboard without a reload. */
const REFRESH_INTERVAL_MS = 120_000

export function PermissionsProvider({ children }: { children: React.ReactNode }) {
  const { token, user } = useAuth()
  const { t } = useTranslation()
  const [state, setState] = useState<PermissionsState>({
    permissions: [],
    isSuperuser: false,
    isAdmin: false,
    delegatedAdmin: false,
    manageableCameraIds: [],
    loading: true,
    error: null,
  })

  // The first answer per sign-in shows as loading; later re-reads happen in
  // the background, so screens gated on a permission do not flicker.
  const loadedFor = useRef<string | null>(null)
  const lastFetch = useRef(0)

  const fetchPermissions = useCallback(async () => {
    if (!token) {
      loadedFor.current = null
      setState({ permissions: [], isSuperuser: false, isAdmin: false, delegatedAdmin: false, manageableCameraIds: [], loading: false, error: null })
      return
    }
    lastFetch.current = Date.now()
    try {
      if (loadedFor.current !== token) {
        setState((s) => ({ ...s, loading: true, error: null }))
      }
      const { data } = await apiService.myPermissions()
      loadedFor.current = token
      setState({
        permissions: data.permissions || [],
        isSuperuser: data.is_superuser || false,
        // Absent (an older server): only a superuser administered.
        isAdmin: data.is_admin ?? (data.is_superuser || false),
        delegatedAdmin: data.delegated_admin || false,
        // Absent (an older server): only a superuser counts as managing all.
        manageableCameraIds: data.manageable_camera_ids === undefined
          ? (data.is_superuser ? null : [])
          : data.manageable_camera_ids,
        loading: false,
        error: null,
      })
    } catch (e: any) {
      setState((s) => ({
        ...s,
        loading: false,
        error: e?.message || t('usePermissions.loadFailed'),
      }))
    }
  }, [token, t])

  useEffect(() => {
    fetchPermissions()
  }, [fetchPermissions, user?.id])

  // Background re-reads: after a 403 the dashboard did not expect, when the
  // tab comes back, and every couple of minutes while it is visible.
  useEffect(() => {
    if (!token) return
    const maybeRefresh = () => {
      if (Date.now() - lastFetch.current < REFRESH_THROTTLE_MS) return
      void fetchPermissions()
    }
    const onVisible = () => {
      if (document.visibilityState === 'visible') maybeRefresh()
    }
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') maybeRefresh()
    }, REFRESH_INTERVAL_MS)
    window.addEventListener(PERMISSIONS_STALE_EVENT, maybeRefresh)
    window.addEventListener('focus', maybeRefresh)
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener(PERMISSIONS_STALE_EVENT, maybeRefresh)
      window.removeEventListener('focus', maybeRefresh)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [token, fetchPermissions])

  const hasPermission = useCallback(
    (permission: string) => {
      if (state.isSuperuser) return true
      if (DELEGATED_PERMISSIONS.has(permission)) {
        // Administrators pass user administration on the server even with
        // a deny on one of these (services.delegation.require).
        if (state.isAdmin) return true
        if (!state.delegatedAdmin) return false
      }
      if (state.permissions.includes('full_access')) return true
      return state.permissions.includes(permission)
    },
    [state.permissions, state.isSuperuser, state.isAdmin, state.delegatedAdmin]
  )

  const hasAnyPermission = useCallback(
    (...permissions: string[]) => permissions.some((p) => hasPermission(p)),
    [hasPermission]
  )

  const hasAllPermissions = useCallback(
    (...permissions: string[]) => permissions.every((p) => hasPermission(p)),
    [hasPermission]
  )

  const canManageCamera = useCallback(
    (cameraId: number | null | undefined) => {
      if (state.isSuperuser || state.manageableCameraIds === null) return true
      return cameraId != null && state.manageableCameraIds.includes(Number(cameraId))
    },
    [state.isSuperuser, state.manageableCameraIds]
  )
  const managesAnyCamera = state.isSuperuser || state.manageableCameraIds === null
    || state.manageableCameraIds.length > 0

  // Every alarm sound on every page checks this (lib/alarmSound). Only a
  // known answer changes it: while loading the last one stands.
  useEffect(() => {
    if (state.loading || state.error) return
    setAccountAlarmSound(hasPermission('alerts.sound'))
  }, [state.loading, state.error, hasPermission])

  const value = useMemo<PermissionsContextType>(
    () => ({
      ...state,
      hasPermission,
      hasAnyPermission,
      hasAllPermissions,
      canManageCamera,
      managesAnyCamera,
      refresh: fetchPermissions,
    }),
    [state, hasPermission, hasAnyPermission, hasAllPermissions, canManageCamera, managesAnyCamera, fetchPermissions]
  )

  return <PermissionsContext.Provider value={value}>{children}</PermissionsContext.Provider>
}

export function usePermissions() {
  const ctx = useContext(PermissionsContext)
  if (!ctx) throw new Error('usePermissions must be used within PermissionsProvider')
  return ctx
}

/**
 * True only when the role is known to lack live.view (#1155): the server
 * refuses live streams and snapshots to such a user even on a camera they
 * are granted, so a live surface shows why instead of an endless spinner.
 * While permissions load, or outside the provider, the answer is false and
 * the server stays the judge.
 */
export function useLiveViewDenied(): boolean {
  return useKnownMissing('live.view')
}

/** The same for recorded footage: playback, frames and clip exports need
 *  recordings.view as well as the camera grant (#1155). */
export function useRecordingsViewDenied(): boolean {
  return useKnownMissing('recordings.view')
}

/** Downloading a clip also needs recordings.export: a role can be allowed
 *  to watch footage but not to take a copy away. */
export function useRecordingsExportDenied(): boolean {
  return useKnownMissing('recordings.export')
}

/** True when the account lacks alerts.sound (#1154 step 5): an
 *  administrator silenced it, or its role does not give alarm sounds. The
 *  alerts still show. Unknown (loading, error) reads as allowed. */
export function useAlarmSoundDenied(): boolean {
  return useKnownMissing('alerts.sound')
}

/** Alarms and their photos need alerts.view (#1155). */
export function useAlertsViewDenied(): boolean {
  return useKnownMissing('alerts.view')
}

/**
 * Whether the account holds ``permission``: true, false, or undefined while
 * that is not known (loading, or the permissions could not be read). Use
 * undefined to show a placeholder rather than a refusal; the server stays
 * the judge.
 */
export function useCan(permission: string | null): boolean | undefined {
  const ctx = useContext(PermissionsContext)
  if (permission === null) return true
  if (!ctx || ctx.loading || ctx.error) return undefined
  return ctx.hasPermission(permission)
}

function useKnownMissing(permission: string): boolean {
  const ctx = useContext(PermissionsContext)
  if (!ctx || ctx.loading || ctx.error) return false
  return !ctx.hasPermission(permission)
}

// Navigation items with their required permissions
export const NAV_PERMISSIONS = {
  '/': null, // Dashboard - always visible
  '/live': 'live.view',
  // Visits and plate reads are recorded history: the API asks for
  // recordings.view, as it does of API tokens (#1155).
  '/vehicles': 'recordings.view',
  '/occupancy': 'live.view', // live head-counts — same tier as live view
  // Screening records carry photographs of customers, so they sit
  // behind the same permission as the alert inbox — and the API is
  // gated on the same name, so the two cannot drift apart.
  // The face directory holds photographs of named people, so it sits
  // with the alert inbox, like screening records do.
  '/people': 'alerts.view',
  '/tripwires': 'live.view', // counts are camera history — same tier as live view
  '/loitering': 'alerts.view', // dwellers now + alarms with snapshots — the alerts tier
  // Arming a site is an alarm-desk action, and the page shows alarm
  // snapshots, so it sits in the same tier as the inbox.
  '/perimeter': 'alerts.view',
  // The unattended-item queue: live items plus alarms with their
  // snapshots — the alerts tier, like the other incident pages.
  '/left-items': 'alerts.view',
  // Doorstep photographs of couriers, residents and strangers — the
  // same tier as the alert inbox that carries them.
  '/deliveries': 'alerts.view',
  // Opening a barrier is an alarm-desk action, and the page shows the
  // plate reads and refusals behind each decision — the alerts tier,
  // like the other pages that let an operator act on what they see.
  '/gates': 'alerts.view',
  // A vehicle's track and findings: the API asks for cameras.view.
  '/missions': 'cameras.view',
  // Pausing alert delivery is an alarm-desk action, and the page shows
  // the alerts that were delivered or held back — the alerts tier, like
  // the inbox they came from.
  '/notifications': 'alerts.view',
  // Search answers with evidence photos and opens recordings — it is
  // the recordings workflow, and carries its tier.
  '/search': 'recordings.view',
  '/playback/sync': 'recordings.view',
  '/cameras': 'cameras.view',
  '/rbac': 'users.view',
  '/byok': 'byok.manage',
  '/network': 'network.view',
  '/audit-logs': 'audit.view',
  '/updates': 'firmware.view',
  '/logs': 'audit.view',
  '/ai-engine': 'ai.view',
  // Browsing the catalog is its own right: most apps are not AI, and
  // looking is far weaker than apps.install, which still gates install.
  '/app-catalog': 'apps.view',
  '/byom': 'byom.manage',
  '/compliance': 'compliance.view',
  // Footage approvals (RBAC P6-5): requesters see their own requests,
  // approvers what waits for them; both work with recorded footage.
  '/footage-approvals': 'recordings.view',
  '/alerts-incidents': 'alerts.view',
  '/alarms': 'alerts.view',
  '/integrations': 'integrations.view',
  // Remote sites (cloud ingest): cameras are what they relay.
  '/sites': 'cameras.manage',
  // Camera push: cameras that send their own video here.
  '/camera-push': 'cameras.manage',
  '/cloud': 'cloud.view',
  '/support': null, // Always visible
  '/settings': 'settings.view',
  '/firmware': 'firmware.view',
} as const
