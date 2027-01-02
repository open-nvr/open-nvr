/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Camera push (a feature a plugin provides; server: services/pro_features.py):
 * cameras at other places that send their own video to this server over
 * RTMP. The plugin serves these paths through core's feature gateway.
 */

import { api } from '../lib/api'

export type PushCamera = {
  id: number
  name: string
  enabled: boolean
  /** The camera in OpenNVR that shows its video. */
  core_camera_id: number
  created_at: number
  key_changed_at: number
  /** The camera is connected and sending. */
  sending: boolean
  sending_since: string | null
  bytes_received: number
  /** Its video is reaching OpenNVR (a moment after it connects). */
  relaying: boolean
}

/** What is typed into the camera. The key is a secret. */
export type PushAddresses = {
  rtmp_address: string
  rtmp_server: string
  stream_key: string
}

export type PushStatus = {
  receiver_running: boolean
  public_host: string
  /** False: the address uses the name this browser reached OpenNVR by. */
  public_host_set: boolean
  rtmp_port: number
  cameras: number
  /** What the licence or trial allows (null: no limit). */
  camera_limit: number | null
}

const P = '/api/v1/camera-push'

export const cameraPushService = {
  status: async (): Promise<PushStatus> => (await api.get(`${P}/status`)).data,
  list: async (): Promise<PushCamera[]> => (await api.get(`${P}/cameras`)).data.cameras,
  add: async (name: string): Promise<{ camera: PushCamera; addresses: PushAddresses }> =>
    (await api.post(`${P}/cameras`, { name })).data,
  addresses: async (id: number): Promise<PushAddresses> => (await api.get(`${P}/cameras/${id}/addresses`)).data,
  rename: async (id: number, name: string): Promise<void> => { await api.post(`${P}/cameras/${id}/rename`, { name }) },
  rotateKey: async (id: number): Promise<{ camera: PushCamera; addresses: PushAddresses }> =>
    (await api.post(`${P}/cameras/${id}/rotate-key`)).data,
  pause: async (id: number): Promise<void> => { await api.post(`${P}/cameras/${id}/pause`) },
  resume: async (id: number): Promise<void> => { await api.post(`${P}/cameras/${id}/resume`) },
  /** keep: the camera stays in OpenNVR with its recordings, with nothing sending to it. */
  remove: async (id: number, keep: boolean): Promise<void> => {
    await api.delete(`${P}/cameras/${id}`, { params: { keep_in_opennvr: keep } })
  },
}
