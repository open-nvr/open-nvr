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

// Vehicles that report where they are (a drone or an ROV, through the
// MAVLink or ROS 2 bridge): server/routers/vehicles.py. Not the number-plate
// register, which is vehiclesService.

export type Pose = {
  t: string
  lat: number | null
  lon: number | null
  alt_m: number | null
  rel_alt_m: number | null
  depth_m: number | null
  heading_deg: number | null
  ground_speed_mps: number | null
  // A word from the bridge: none, 2d, 3d, dgps or rtk.
  fix: string | null
  armed: boolean | null
  mode: string | null
  battery_pct: number | null
}

export type TrackedVehicle = { camera_id: number; vehicle: string | null; kind: string | null; last: Pose }

export type Finding = {
  event_id: number
  label: string | null
  score: number | null
  seen_at: string
  evidence: string | null
  where: { lat: number | null; lon: number | null; rel_alt_m: number | null; depth_m: number | null } | null
}

export const missionsService = {
  /** Every camera that has reported a pose, with its last one. */
  getTrackedVehicles: () => api.get('/api/v1/vehicles'),
  /** The camera's poses since ``start`` (ISO), oldest first. */
  getVehicleTrack: (cameraId: number, start: string) =>
    api.get(`/api/v1/vehicles/${cameraId}/track`, { params: { start } }),
  /** What the camera found since ``start``, each placed by the nearest pose. */
  getVehicleFindings: (cameraId: number, start: string) =>
    api.get(`/api/v1/vehicles/${cameraId}/findings`, {
      params: { start },
    }),
  /** One finding's picture (needs the sign-in, so not a bare <img src>). */
  getFindingPicture: (path: string, signal?: AbortSignal) =>
    api.get(path, { responseType: 'blob', signal }),
  /** The questions workflows are asking now (needs workflows.approve). */
  getApprovals: () => api.get('/api/v1/approvals'),
  getApproval: (id: number) => api.get(`/api/v1/approvals/${id}`),
  answerApproval: (id: number, reply: string) => api.post(`/api/v1/approvals/${id}`, { reply }),
  /** The last flight as one page that opens offline. */
  getVehicleReportHtml: (cameraId: number) =>
    api.get(`/api/v1/vehicles/${cameraId}/report`, { params: { format: 'html' }, responseType: 'text' }),
}
