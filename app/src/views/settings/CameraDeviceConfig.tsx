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

import { ChevronLeft, ExternalLink, Eye } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useAuth } from '../../auth/AuthContext'
import { usePermissions } from '../../hooks/usePermissions'
import { Badge, EmptyState, ErrorCard, Skeleton } from '../../components/ui'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useTranslation } from '../../i18n'
import { CameraSettingsPanel } from './CameraSettings'

type Cam = {
  id: number
  name: string
  ip_address: string
  is_active?: boolean
  manufacturer?: string | null
  model?: string | null
}

/**
 * Settings > Camera-Config > Device Settings.
 *
 * Two steps by design: pick a camera, then configure it. Camera settings are
 * per-device and capability-dependent — a single flat page can't represent
 * "these settings, for this camera", and a dropdown hides the fleet. So the
 * list is the landing view and selecting one drills in.
 *
 * Everything shown for a camera is detected from the device itself: a Hikvision
 * exposes its native ISAPI areas, a Secureye its CGI areas, and any other ONVIF
 * camera the common baseline. Mixed-vendor fleets are the normal case.
 */
export function CameraDeviceConfig() {
  const { t } = useTranslation()
  const { user } = useAuth()
  // Device settings are write-gated server-side (camera_device.write; superusers
  // implicitly). For everyone else this console is READ-ONLY and the direct
  // camera-portal link (full vendor admin UI) is not offered at all.
  const { hasPermission } = usePermissions()
  const canWrite = hasPermission('camera_device.write')
  // The camera's own web portal is its full admin surface: superusers only.
  const canOpenPortal = !!user?.is_superuser
  const [cameras, setCameras] = useState<Cam[]>([])
  const [selected, setSelected] = useState<Cam | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    let alive = true
    setLoading(true)
    apiService
      // active_only=false so a temporarily-offline camera can still be
      // configured; the list endpoint answers {cameras: [...], total: n}.
      .getCameras({ active_only: false })
      .then((res: any) => {
        if (!alive) return
        const list: Cam[] = Array.isArray(res.data?.cameras)
          ? res.data.cameras
          : Array.isArray(res.data)
            ? res.data
            : []
        setCameras(list)
      })
      .catch(
        (e: any) =>
          alive && setError(extractApiError(e, t('settings.failedLoadCameras')))
      )
      .finally(() => alive && setLoading(false))
    return () => {
      alive = false
    }
  }, [])

  if (loading) return <Skeleton className="h-40 w-full" />
  if (error) return <ErrorCard message={error} />
  if (!cameras.length)
    return (
      <EmptyState
        title={t('camera.noCameras')}
        description={t('settings.addCameraFirst')}
      />
    )

  // --- step 2: one camera selected ---
  if (selected) {
    return (
      <div className="space-y-4">
        <button
          onClick={() => setSelected(null)}
          className="flex items-center gap-1 text-sm text-[var(--text-dim)] hover:text-[var(--text)] transition-colors"
        >
          <ChevronLeft size={16} /> {t('nav.cameras')}
        </button>
        <div className="flex items-start justify-between gap-4">
          <div>
            <h3 className="text-lg font-medium">{selected.name}</h3>
            <p className="text-xs text-[var(--text-dim)] font-mono">
              {selected.ip_address}
              {selected.manufacturer ? ` · ${selected.manufacturer}` : ''}
              {selected.model ? ` ${selected.model}` : ''}
            </p>
          </div>
          {/* Direct link to the camera's own web portal — the universal way to
              reach every vendor setting OpenNVR can't (or shouldn't) drive:
              deep network config, SNMP/QoS/802.1x, storage, etc. Opens in a new
              tab; http:// lets the camera redirect to https if it forces TLS.
              Admin-only: the portal is the camera's full admin surface. */}
          {canOpenPortal && selected.ip_address && (
            <a
              href={`http://${selected.ip_address}`}
              target="_blank"
              rel="noopener noreferrer"
              title={t('settings.openCameraPortal')}
              className="flex shrink-0 items-center gap-1 text-sm text-[var(--accent)] hover:underline"
            >
              <ExternalLink size={14} /> {t('camera.viewLive')}
            </a>
          )}
        </div>
        {!canWrite && (
          <div className="flex items-center gap-2 border border-[var(--border)] bg-[var(--panel-2)]/40 px-3 py-2 text-xs text-[var(--text-dim)]">
            <Eye size={14} className="shrink-0" />
            {t('settings.readOnlyDevice')}
          </div>
        )}
        {/* fieldset[disabled] blankets every input/button in the panel; the
            server enforces the same rule (403) on all write endpoints. */}
        <fieldset disabled={!canWrite} className={canWrite ? '' : 'opacity-90'}>
          <CameraSettingsPanel key={selected.id} camera={selected} />
        </fieldset>
      </div>
    )
  }

  // --- step 1: pick a camera ---
  return (
    <div className="space-y-3">
      <p className="text-xs text-[var(--text-dim)]">
        {t('settings.selectCameraDevice')}
      </p>
      <div className="space-y-2">
        {cameras.map((c) => (
          <button
            key={c.id}
            onClick={() => setSelected(c)}
            className="w-full flex items-center justify-between gap-4 border border-[var(--border)] bg-[var(--panel-2)]/40 px-4 py-3 text-left hover:bg-[var(--panel-2)] transition-colors"
          >
            <div className="min-w-0">
              <div className="text-sm">{c.name}</div>
              <div className="text-xs text-[var(--text-dim)] font-mono truncate">
                {c.ip_address}
                {c.manufacturer ? ` · ${c.manufacturer}` : ''}
                {c.model ? ` ${c.model}` : ''}
              </div>
            </div>
            <div className="shrink-0">
              {c.is_active === false ? (
                <Badge variant="neutral">{t('common.inactive')}</Badge>
              ) : (
                <Badge variant="success">{t('common.online')}</Badge>
              )}
            </div>
          </button>
        ))}
      </div>
    </div>
  )
}
