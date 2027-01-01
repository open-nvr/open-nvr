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

import { useEffect, useRef, useState } from 'react'
import { apiService } from '../../../lib/apiService'
import { usePermissions } from '../../../hooks/usePermissions'
import { Link } from 'react-router-dom'
import { rich, useTranslation } from '../../../i18n'

export function MoreUplink() {
  const { t } = useTranslation()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [cfg, setCfg] = useState<any>({})

  // settings.view reads, settings.manage saves (RBAC P3); the server checks both.
  const { hasPermission } = usePermissions()
  const canAdmin = hasPermission('settings.view')
  const canSave = hasPermission('settings.manage')

  // Read through a ref: a language change must not reload the form and
  // discard what was typed.
  const tRef = useRef(t)
  tRef.current = t
  useEffect(() => {
    if (!canAdmin) return
    (async () => {
      try {
        setLoading(true)
        setError(null)
        const { data } = await apiService.getMediaSourceSettings()
        setCfg(data)
      } catch (e: any) {
        setError(e?.data?.detail || e?.message || tRef.current('uplink.loadFailed'))
      } finally {
        setLoading(false)
      }
    })()
  }, [canAdmin])

  const save = async () => {
    if (!canSave) return
    try {
      setLoading(true)
      setError(null)
      await apiService.updateMediaSourceSettings({
        cloud_recording_server_ip: cfg.cloud_recording_server_ip || null,
        uplink_streaming_server_ip: cfg.uplink_streaming_server_ip || null,
      })
      const { data } = await apiService.getMediaSourceSettings()
      setCfg(data)
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('uplink.saveFailed'))
    } finally {
      setLoading(false)
    }
  }

  if (!canAdmin) return <div className="text-sm text-[var(--warn)]">{t('uplink.needsPermission')}</div>

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <h2 className="text-base font-semibold">{t('uplink.title')}</h2>
        <button className="ml-auto px-2 py-1 bg-[var(--accent)] text-white" onClick={save} disabled={loading || !canSave}>{t('common.save')}</button>
      </div>
      <p className="text-xs text-[var(--text-dim)]">
        {rich(t('uplink.description'), { link: c => <Link to="/network/uplink" className="text-[var(--accent)] hover:underline">{c}</Link> })}
      </p>
      {error && <div className="text-sm text-[var(--danger)]">{error}</div>}

      <div className="grid grid-cols-2 gap-3 text-sm">
        <div className="border border-[var(--border)] bg-[var(--panel-2)] p-2 space-y-2">
          <div className="text-[var(--text-dim)]">{t('uplink.cloudRecordingServer')}</div>
          <label className="flex items-center justify-between gap-2">
            <span>{t('uplink.ipOrHostname')}</span>
            <input className="w-80 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.cloud_recording_server_ip||''}
              onChange={(e)=>setCfg({...cfg, cloud_recording_server_ip:e.target.value})} placeholder={t('uplink.cloudPlaceholder')} />
          </label>
          <div className="text-[var(--text-dim)] text-xs">{t('uplink.cloudHint')}</div>
        </div>

        <div className="border border-[var(--border)] bg-[var(--panel-2)] p-2 space-y-2">
          <div className="text-[var(--text-dim)]">{t('uplink.streamingServer')}</div>
          <label className="flex items-center justify-between gap-2">
            <span>{t('uplink.ipOrHostname')}</span>
            <input className="w-80 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.uplink_streaming_server_ip||''}
              onChange={(e)=>setCfg({...cfg, uplink_streaming_server_ip:e.target.value})} placeholder={t('uplink.streamingPlaceholder')} />
          </label>
          <div className="text-[var(--text-dim)] text-xs">{t('uplink.streamingHint')}</div>
        </div>
      </div>
    </div>
  )
}


