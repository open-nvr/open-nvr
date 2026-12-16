/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
import { api } from '../lib/api'
import { appsService } from './appsService'

/** A feature a separately installed plugin provides (server:
 *  services/pro_features.py), and whether it can run on this server. */
export type FeatureState = 'not_installed' | 'disabled' | 'unlicensed' | 'expired' | 'ready'

export type FeatureView = {
  feature: string
  state: FeatureState
  title: string
  summary: string
  app_id: string
  licence_required?: boolean
  licence?: {
    mode: string
    status: string
    plan: string | null
    expires_at: string | null
    message: string
    /** This server's ID, for a licence sold for one server. */
    server_id?: string
  }
  /** The plugin's trial terms, when it offers one (its manifest). */
  trial?: { days?: number; limits?: Record<string, number> } | null
  trial_used?: boolean
  /** Until when the used trial runs or ran, and whether it can be resumed
   *  (a reinstall forgets the key, not the trial). */
  trial_until?: string | null
  trial_resumable?: boolean
  /** Where an admin asks for a longer trial (core's feature table). */
  trial_request_url?: string | null
  /** Whether the installed plugin answers now (null: not installed). */
  running?: boolean | null
  /** The page the feature lives on, e.g. /sites. */
  page?: string | null
  /** How the plugin installs here (null: the catalog has no entry). */
  install?: PluginInstallInfo | null
}

/** A plugin's install facts (server: pro_features.install_view). */
export type PluginInstallInfo = {
  version: string
  signed_by: string | null
  /** The catalog pins the image's digest: only then does the installer
   *  check its signature before it runs. */
  pinned: boolean
  /** The host command, for when one-click install is off. */
  command: string
  remove_command: string | null
  /** Whether this server runs the one-click installer (APP_INSTALLER). */
  one_click: boolean
  installed_version: string | null
  update: { version: string; kind: string; signature: string } | null
}

/** The installer's progress for one plugin (GET .../install-status). */
export type InstallStatus = {
  desired: 'installed' | 'absent' | null
  status: 'none' | 'pending' | 'applied' | 'failed' | string
  message?: string | null
  /** When the installer last wrote it: moves on every attempt. */
  updated_at?: string | null
}

/** The body of a 402 from a feature's API paths (routers/pro_gateway.py). */
export function proRequired(err: unknown): FeatureView | null {
  const data = (err as { response?: { status?: number; data?: { pro_required?: FeatureView } } })?.response
  return data?.status === 402 ? data.data?.pro_required ?? null : null
}

export const featureService = {
  list: async (): Promise<FeatureView[]> => (await api.get('/api/v1/features')).data,
  /** Start the plugin's trial: a trial licence the plugin itself checks,
   *  then switch it on (the same as an app's, appsService). */
  startTrial: (appId: string) => appsService.startTrial(appId),
  enterLicence: (appId: string, key: string) => appsService.enterLicence(appId, key),
  enable: (appId: string) => appsService.enableApp(appId),
  /** A plugin installs and updates through the same signed installer as an
   *  app (it keeps its catalog entry); only the UI differs. */
  install: (appId: string) => appsService.installApp(appId),
  uninstall: (appId: string) => appsService.uninstallApp(appId),
  installStatus: async (appId: string): Promise<InstallStatus> =>
    (await appsService.getInstallStatus(appId)).data,
}
