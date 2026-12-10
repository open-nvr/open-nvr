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

import { api } from '../lib/api'

// App registry: detector apps built on the OpenNVR App SDK self-register on
// boot; the catalog enables/disables them and pushes manifest-driven config.
export const appsService = {
  getApps: () => api.get('/api/v1/apps'),
  getAppIndex: () => api.get('/api/v1/apps/index'),
  // RFC-0002 Phase 1: the platform skills registry — one derivation over
  // adapters, apps, assignments and health. The catalog reads it to show
  // the skill each installed app provides (status + published events).
  getSkills: () => api.get('/api/v1/skills'),
  enableApp: (id: string) => api.post(`/api/v1/apps/${id}/enable`),
  // Licensed apps (manifest entitlement: license_key): store a key and
  // have the app verify it; re-check; forget it. Superuser only.
  setAppLicense: (id: string, licenseKey: string) =>
    api.put(`/api/v1/apps/${id}/license`, { license_key: licenseKey }),
  verifyAppLicense: (id: string) => api.post(`/api/v1/apps/${id}/license/verify`),
  clearAppLicense: (id: string) => api.delete(`/api/v1/apps/${id}/license`),
  // Start a licensed app's (or plugin's) built-in trial: the licence key
  // "trial", which the app itself checks against its own terms; then
  // switch it on. Entering a key the same way.
  startTrial: async (id: string) => {
    await api.put(`/api/v1/apps/${id}/license`, { license_key: 'trial' })
    await api.post(`/api/v1/apps/${id}/enable`)
  },
  enterLicence: async (id: string, licenseKey: string) => {
    await api.put(`/api/v1/apps/${id}/license`, { license_key: licenseKey })
    await api.post(`/api/v1/apps/${id}/enable`)
  },
  // Network egress: what the listing declared, what the operator allowed,
  // what the proxy refused; replace the operator's allow list (superuser).
  getAppEgress: (id: string) => api.get(`/api/v1/apps/${id}/egress`),
  setAppEgress: (id: string, allow: string[]) =>
    api.put(`/api/v1/apps/${id}/egress`, { allow }),
  // May this app's overlay.boxes.v1 be drawn over the live video? (superuser)
  setAppOverlay: (id: string, enabled: boolean) =>
    api.put(`/api/v1/apps/${id}/overlay`, { enabled }),
  disableApp: (id: string) => api.post(`/api/v1/apps/${id}/disable`),
  // Approve what a newer manifest asks for on the apps bus (superuser).
  approveAppScopes: (id: string) => api.post(`/api/v1/apps/${id}/scopes/approve`),
  updateAppConfig: (id: string, config: Record<string, any>) =>
    api.put(`/api/v1/apps/${id}/config`, config),
  // The camera picker: every camera the user can see, whether this app
  // picked it, and the skill/consumer a pick is written under (picks go
  // through cameraService.declareSkillCamera / releaseSkillCamera).
  getAppCameras: (id: string) => api.get(`/api/v1/apps/${id}/cameras`),
  getAppStatus: (id: string) => api.get(`/api/v1/apps/${id}/status`),
  // RFC-0002 Phase 4 app-surface convention: the app's self-contained
  // HTML dashboard, proxied off its contract port. Rendered in a
  // sandboxed iframe by AppView; refetched on an interval (the page is
  // a static snapshot, not an app).
  getAppUi: (id: string) => api.get(`/api/v1/apps/${id}/ui`, { responseType: 'text' }),

  // Opt-in one-click install: the agent GUIDES the operator, the backend
  // enforces opt-in + RBAC. install/uninstall 403 when APPS_INSTALL_ENABLED is
  // off OR the caller lacks apps.install — the UI degrades to command-display.
  // install-status is readable by any authed user regardless of that gating.
  installApp: (id: string) => api.post(`/api/v1/apps/index/${id}/install`),
  uninstallApp: (id: string) => api.post(`/api/v1/apps/index/${id}/uninstall`),
  getInstallStatus: (id: string) => api.get(`/api/v1/apps/index/${id}/install-status`),

  // Manifest-declared operator actions (search footage, enroll a face, …),
  // proxied through the server's user-JWT-only endpoint to the app's
  // contract surface. The service key can never invoke these.
  invokeAppAction: (id: string, action: string, params: Record<string, any>) =>
    api.post(`/api/v1/apps/${id}/actions/${action}`, params),
}
