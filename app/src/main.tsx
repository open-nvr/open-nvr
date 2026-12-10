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

import React, { Suspense, lazy, type ReactElement } from 'react'
import ReactDOM from 'react-dom/client'
import './index.css'
import { createBrowserRouter, RouterProvider, Navigate, Outlet } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { queryClient } from './lib/queries'
import { AppShell } from './shell/AppShell'
import { AuthProvider, useAuth } from './auth/AuthContext'
import { NAV_PERMISSIONS, PermissionsProvider } from './hooks/usePermissions'
import { RouteGate } from './components/RouteGate'
import { CameraStatusProvider } from './hooks/useCameraStatus'
import { SnackbarProvider } from './components/Snackbar'
import { ConfirmProvider } from './components/ui/ConfirmDialog'
import { ErrorBoundary } from './components/ErrorBoundary'
import { Login } from './views/Login'
import { MFASetup } from './views/MFASetup'
import { MFAVerify } from './views/MFAVerify'
import { ResetPassword } from './views/ResetPassword'
import { SiteSetup } from './views/SiteSetup'
import { I18nProvider } from './i18n'

// Views are lazy-loaded so each route becomes its own chunk instead of one
// monolithic bundle. Auth/MFA stay eager: they gate first paint.
//
// Importers for the heaviest/most-visited routes are hoisted to named consts
// so the warm-up below can start their chunk download in parallel with the
// auth bootstrap (dynamic import is cached: lazy() reuses the in-flight
// fetch, so nothing is downloaded twice).

// A failed chunk fetch usually means this tab's index.html is from a build
// that was since replaced — the content-hashed chunk files it references no
// longer exist on the server ("Failed to fetch dynamically imported
// module"). One forced reload fetches the current index.html and everything
// resolves; NVR tabs stay open across upgrades, so this happens after every
// update. The sessionStorage guard stops a reload loop when the failure is
// something else (server down, offline) — the second failure surfaces to the
// route error boundary as before.
const CHUNK_RELOAD_FLAG = 'opennvr.chunk-reloaded'
function reloadOnStale<T>(importer: () => Promise<T>): () => Promise<T> {
  return () =>
    importer().then(
      (m) => {
        try { sessionStorage.removeItem(CHUNK_RELOAD_FLAG) } catch { /* private mode */ }
        return m
      },
      (err) => {
        let alreadyReloaded = true
        try {
          alreadyReloaded = sessionStorage.getItem(CHUNK_RELOAD_FLAG) === '1'
          if (!alreadyReloaded) sessionStorage.setItem(CHUNK_RELOAD_FLAG, '1')
        } catch { /* private mode: fall through to the error boundary */ }
        if (alreadyReloaded) throw err
        window.location.reload()
        // The page is tearing down — never settle, so no error UI flashes.
        return new Promise<T>(() => {})
      },
    )
}

const importDashboard = reloadOnStale(() => import('./views/Dashboard'))
const importLiveView = reloadOnStale(() => import('./views/LiveView'))
const importSyncPlayback = reloadOnStale(() => import('./views/SyncPlayback'))

const Dashboard = lazy(() => importDashboard().then((m) => ({ default: m.Dashboard })))
const LiveView = lazy(() => importLiveView().then((m) => ({ default: m.LiveView })))
const SyncPlayback = lazy(() => importSyncPlayback().then((m) => ({ default: m.SyncPlayback })))
const TourView = lazy(reloadOnStale(() => import('./views/TourView').then((m) => ({ default: m.TourView }))))
const TourEditor = lazy(reloadOnStale(() => import('./views/TourEditor').then((m) => ({ default: m.TourEditor }))))
const Cameras = lazy(reloadOnStale(() => import('./views/Cameras').then((m) => ({ default: m.Cameras }))))
const WebcamPublisher = lazy(reloadOnStale(() => import('./views/WebcamPublisher').then((m) => ({ default: m.WebcamPublisher }))))
const Vehicles = lazy(reloadOnStale(() => import('./views/Vehicles').then((m) => ({ default: m.Vehicles }))))
const Occupancy = lazy(reloadOnStale(() => import('./views/Occupancy').then((m) => ({ default: m.Occupancy }))))
const People = lazy(reloadOnStale(() => import('./views/People').then((m) => ({ default: m.People }))))
const Tripwires = lazy(reloadOnStale(() => import('./views/Tripwires').then((m) => ({ default: m.Tripwires }))))
const Loitering = lazy(reloadOnStale(() => import('./views/Loitering').then((m) => ({ default: m.Loitering }))))
const Perimeter = lazy(reloadOnStale(() => import('./views/Perimeter').then((m) => ({ default: m.Perimeter }))))
const LeftItems = lazy(reloadOnStale(() => import('./views/LeftItems').then((m) => ({ default: m.LeftItems }))))
const Deliveries = lazy(reloadOnStale(() => import('./views/Deliveries').then((m) => ({ default: m.Deliveries }))))
const Gates = lazy(reloadOnStale(() => import('./views/Gates').then((m) => ({ default: m.Gates }))))
const Notifications = lazy(reloadOnStale(() => import('./views/Notifications').then((m) => ({ default: m.Notifications }))))
const Search =lazy(reloadOnStale(() => import('./views/Search').then((m) => ({ default: m.Search }))))
const GuardCompliance = lazy(reloadOnStale(() => import('./views/GuardCompliance')))
const Settings = lazy(reloadOnStale(() => import('./views/Settings').then((m) => ({ default: m.Settings }))))
const Events = lazy(reloadOnStale(() => import('./views/Events').then((m) => ({ default: m.Events }))))
const Updates = lazy(reloadOnStale(() => import('./views/Updates').then((m) => ({ default: m.Updates }))))
const Logs = lazy(reloadOnStale(() => import('./views/Logs').then((m) => ({ default: m.Logs }))))
const Compliance = lazy(reloadOnStale(() => import('./views/Compliance').then((m) => ({ default: m.Compliance }))))
const AlertsIncidents = lazy(reloadOnStale(() => import('./views/AlertsIncidents').then((m) => ({ default: m.AlertsIncidents }))))
const Sites = lazy(reloadOnStale(() => import('./views/Sites').then((m) => ({ default: m.Sites }))))
const Integrations = lazy(reloadOnStale(() => import('./views/Integrations').then((m) => ({ default: m.Integrations }))))
const Support = lazy(reloadOnStale(() => import('./views/Support').then((m) => ({ default: m.Support }))))
const FootageApprovals = lazy(reloadOnStale(() => import('./views/FootageApprovals').then((m) => ({ default: m.FootageApprovals }))))
const AccessControl = lazy(reloadOnStale(() => import('./views/AccessControl').then((m) => ({ default: m.AccessControl }))))
const BYOK = lazy(reloadOnStale(() => import('./views/BYOK').then((m) => ({ default: m.BYOK }))))
const NetworkView = lazy(reloadOnStale(() => import('./views/NetworkView').then((m) => ({ default: m.NetworkView }))))
const FirmwareView = lazy(reloadOnStale(() => import('./views/FirmwareView').then((m) => ({ default: m.FirmwareView }))))
const AIModelsBYOM = lazy(reloadOnStale(() => import('./views/AIModelsBYOM').then((m) => ({ default: m.AIModelsBYOM }))))
const AIDetectionResults = lazy(reloadOnStale(() => import('./views/AIDetectionResults').then((m) => ({ default: m.AIDetectionResults }))))
const AIAdapters = lazy(reloadOnStale(() => import('./views/AIAdapters').then((m) => ({ default: m.AIAdapters }))))
const AppCatalog = lazy(reloadOnStale(() => import('./views/AppCatalog').then((m) => ({ default: m.AppCatalog }))))
const AppView = lazy(reloadOnStale(() => import('./views/AppView').then((m) => ({ default: m.AppView }))))
const Cloud = lazy(reloadOnStale(() => import('./views/Cloud').then((m) => ({ default: m.Cloud }))))
const Register = lazy(reloadOnStale(() => import('./views/Register').then((m) => ({ default: m.Register }))))
const FirstTimeSetup = lazy(reloadOnStale(() => import('./views/FirstTimeSetup').then((m) => ({ default: m.FirstTimeSetup }))))

// Warm the chunk for the route the user is actually loading, immediately at
// module evaluation — long before auth resolves and the router mounts. Then
// idle-prefetch the other top routes so in-app navigation is instant.
const routeWarmups: Array<[RegExp, () => Promise<unknown>]> = [
  [/^\/playback\/sync/, importSyncPlayback],
  [/^\/live/, importLiveView],
  [/^\/$/, importDashboard],
]
try {
  const path = window.location.pathname
  const match = routeWarmups.find(([re]) => re.test(path))
  if (match) match[1]().catch(() => {})
  const idle = (window as any).requestIdleCallback ?? ((fn: () => void) => setTimeout(fn, 2000))
  idle(() => {
    for (const [, importer] of routeWarmups) importer().catch(() => {})
  })
} catch {
  /* warm-up is best-effort */
}

function RouteFallback() {
  return <div className="p-4 text-sm text-[var(--text-dim)]">Loading…</div>
}

// For lazy routes outside the protected tree (which get SuspenseOutlet).
function lazyRoute(element: React.ReactNode) {
  return <Suspense fallback={<RouteFallback />}>{element}</Suspense>
}

// The same sign-in and MFA gate for every protected page; `children` stand in
// for the app shell (the bare display route below).
function ProtectedShell({ children }: { children?: React.ReactNode }) {
  const { user, checking } = useAuth()
  // Only the start-up check: a sign-in also sets loading, and unmounting the
  // form below would lose what it shows next (a session conflict, a lockout).
  if (checking) return <div className="p-4 text-sm">Loading…</div>
  if (!user) return <Login />
  // The enrolment screen, for an account the site requires MFA of (an older
  // server sends no mfa_required: required). The provider owns MFA for SSO.
  if (!user.mfa_enabled && user.mfa_required !== false && user.auth_provider !== 'oidc') return <MFASetup />
  return children ?? <AppShell />
}

/** A page behind the same permission as its menu item (NAV_PERMISSIONS). */
function gated(path: keyof typeof NAV_PERMISSIONS, element: ReactElement) {
  const permission = NAV_PERMISSIONS[path]
  return permission ? <RouteGate permission={permission}>{element}</RouteGate> : element
}

function SuspenseOutlet() {
  return (
    <Suspense fallback={<RouteFallback />}>
      <Outlet />
    </Suspense>
  )
}

const router = createBrowserRouter([
  {
    path: '/',
    element: <ProtectedShell />,
    children: [
      {
        element: <SuspenseOutlet />,
        children: [
          { index: true, element: <Dashboard /> },
          { path: 'live', element: gated('/live', <LiveView />) },
          { path: 'live/tour/:tourId', element: <TourView /> },
          { path: 'tours/new', element: <TourEditor /> },
          { path: 'tours/:tourId/edit', element: <TourEditor /> },
          // The old per-camera list; recordings live on the multi-camera page.
          { path: 'playback', element: <Navigate to="/playback/sync" replace /> },
          { path: 'playback/sync', element: gated('/playback/sync', <SyncPlayback />) },
          // The recordings tier, and search.view for the search API (RBAC P3).
          { path: 'search', element: gated('/search', <RouteGate permission="search.view"><Search /></RouteGate>) },
          { path: 'cameras', element: gated('/cameras', <Cameras />) },
          { path: 'cameras/:cameraId/publish', element: <WebcamPublisher /> },
          { path: 'vehicles', element: gated('/vehicles', <Vehicles />) },
          { path: 'occupancy', element: gated('/occupancy', <Occupancy />) },
          { path: 'people', element: gated('/people', <People />) },
          { path: 'tripwires', element: gated('/tripwires', <Tripwires />) },
          { path: 'loitering', element: gated('/loitering', <Loitering />) },
          { path: 'perimeter', element: gated('/perimeter', <Perimeter />) },
          { path: 'left-items', element: gated('/left-items', <LeftItems />) },
          { path: 'deliveries', element: gated('/deliveries', <Deliveries />) },
          { path: 'gates', element: gated('/gates', <Gates />) },
          { path: 'notifications', element: gated('/notifications', <Notifications />) },
          { path: 'guard-compliance', element: gated('/guard-compliance', <GuardCompliance />) },
          { path: 'rbac/*', element: <AccessControl /> },
          { path: 'footage-approvals', element: gated('/footage-approvals', <FootageApprovals />) },
          { path: 'byok', element: gated('/byok', <BYOK />) },
          { path: 'network/*', element: gated('/network', <NetworkView />) },
          { path: 'firmware', element: gated('/firmware', <FirmwareView />) },
          { path: 'updates', element: gated('/updates', <Updates />) },
          { path: 'logs', element: gated('/logs', <Logs />) },
          { path: 'ai-engine', element: <Navigate to="/ai-adapters" replace /> },
          { path: 'byom', element: gated('/byom', <AIModelsBYOM />) },
          { path: 'ai-detection-results', element: <AIDetectionResults /> },
          { path: 'ai-adapters', element: <AIAdapters /> },
          { path: 'app-catalog', element: gated('/app-catalog', <AppCatalog />) },
          { path: 'app-catalog/:appId', element: <AppView /> },
          // The same page under Applications: an app with no first-class
          // vertical (Footage Search, the Agent) is still an application, not
          // a catalog entry, and is configured here like every other one.
          { path: 'apps/:appId', element: <AppView /> },
          { path: 'compliance', element: gated('/compliance', <Compliance />) },
          { path: 'alerts-incidents', element: gated('/alerts-incidents', <AlertsIncidents />) },
          // One alarms page: Alerts & Incidents opens on its Alarms tab, which
          // renders this same view. /alarms stays valid for old links.
          { path: 'alarms', element: <Navigate to="/alerts-incidents" replace /> },
          { path: 'integrations', element: gated('/integrations', <Integrations />) },
          { path: 'sites', element: gated('/sites', <Sites />) },
          { path: 'cloud', element: gated('/cloud', <Cloud />) },
          { path: 'support', element: <Support /> },
          { path: 'settings/*', element: <Settings /> },
          { path: 'audit-logs', element: gated('/audit-logs', <Events />) },
          { path: 'events', element: <Navigate to="/audit-logs" replace /> },
        ],
      },
    ],
  },
  // A tour on a display board: the whole window, no app shell, so a kiosk
  // browser shows nothing but the wall. AppShell normally provides the
  // camera-status socket, so it is provided here.
  {
    path: '/display/tour/:tourId',
    element: (
      <ProtectedShell>
        <CameraStatusProvider>{lazyRoute(<TourView display />)}</CameraStatusProvider>
      </ProtectedShell>
    ),
  },
  { path: '/login', element: <Login /> },
  { path: '/first-time-setup', element: lazyRoute(<FirstTimeSetup />) },
  { path: '/register', element: lazyRoute(<Register />) },
  { path: '/mfa-setup', element: <MFASetup /> },
  { path: '/mfa-verify', element: <MFAVerify /> },
  { path: '/reset-password', element: lazyRoute(<ResetPassword />) },
  // A remote site's setup link (no login): views/SiteSetup.tsx.
  { path: '/site-setup', element: lazyRoute(<SiteSetup />) },
])

ReactDOM.createRoot(document.getElementById('root')!).render(
  <ErrorBoundary title="OpenNVR hit an unexpected error">
    <I18nProvider>
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <PermissionsProvider>
            <SnackbarProvider>
              <ConfirmProvider>
                <RouterProvider router={router} />
              </ConfirmProvider>
            </SnackbarProvider>
          </PermissionsProvider>
        </AuthProvider>
      </QueryClientProvider>
    </I18nProvider>
  </ErrorBoundary>
)

// Service worker: registered manually AFTER window 'load' so registration
// (and Workbox's precache pass) never competes with first-paint requests.
window.addEventListener('load', () => {
  import('virtual:pwa-register')
    .then(({ registerSW }) => registerSW({ immediate: true }))
    .catch(() => {
      /* PWA support unavailable (e.g. dev without plugin) — app works without it */
    })
})

  // Expose a simple navigate function for non-routed components (menu overlay)
  ; (window as any).routerNavigate = (path: string) => {
    try {
      router.navigate(path)
    } catch { }
  }
