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

import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { apiService } from '../../lib/apiService'
import { useSnackbar } from '../../components/Snackbar'
import { useTranslation } from '../../i18n'
import { extractApiError } from '../../lib/apiError'
import { SearchBox } from '../../components/ui/SearchBox'

type Camera = {
  id: number
  name: string
  rtsp_url?: string | null
}

type CameraConfig = {
  id: number
  camera_id: number
  stream_protocol: 'rtsp' | 'rtmp' | 'webrtc'
  source_url?: string | null
  recording_enabled: boolean
  recording_path?: string | null
  recording_segment_seconds: number
  webrtc_publisher: boolean
  rtmp_publisher: boolean
  rtsp_transport?: 'udp' | 'tcp' | 'auto' | null
  extra_options?: string | null
  // Proxy fields removed
}

export function CameraConfigManager() {
  const navigate = useNavigate()
  const { showError } = useSnackbar()
  const { t } = useTranslation()
  const [cameras, setCameras] = useState<Camera[]>([])
  const [selectedCamId, setSelectedCamId] = useState<number | ''>('')
  // Recording is mandatory on an NVR — always on, never operator-toggled.
  const [cfg, setCfg] = useState<Partial<CameraConfig>>({ stream_protocol: 'rtsp', recording_enabled: true })
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const [limit, setLimit] = useState(20)
  const skip = useMemo(() => (page - 1) * limit, [page, limit])
  const [total, setTotal] = useState(0)

  useEffect(() => {
    ;(async () => {
      try {
        setLoading(true)
        setError(null)
        const { data } = await apiService.getCameras({ skip, limit, active_only: true, q: q || undefined })
        setCameras(data.cameras.map((c: any) => ({ id: c.id, name: c.name, rtsp_url: c.rtsp_url })))
        setTotal(data.total ?? 0)
      } catch (e: any) {
        setError(extractApiError(e, t('settings.failedLoadCameras')))
      } finally {
        setLoading(false)
      }
    })()
  }, [skip, limit, q])

  const loadConfig = async (camId: number) => {
    try {
      setLoading(true)
      setError(null)
      setNotice(null)
      const { data } = await apiService.getCameraConfig(camId)
      
      // Auto-populate source URL if it's empty and camera has RTSP URL
      const selectedCamera = cameras.find(c => c.id === camId)
      if (!data.source_url && selectedCamera?.rtsp_url) {
        data.source_url = selectedCamera.rtsp_url
      }

      // Recording is always on for an NVR — never surface it as off.
      setCfg({ ...data, recording_enabled: true })
    } catch (e: any) {
      if (e?.status === 404) {
        // config not found: reset to defaults but keep camera_id
        // Auto-populate source URL if camera has RTSP URL
        const selectedCamera = cameras.find(c => c.id === camId)
        setCfg({
          camera_id: camId,
          stream_protocol: 'rtsp',
          recording_enabled: true,
          source_url: selectedCamera?.rtsp_url || null
        })
      } else {
        setError(extractApiError(e, t('settings.failedLoadCameraConfig')))
      }
    } finally {
      setLoading(false)
    }
  }

  const onSelectCamera = async (id: number) => {
    setSelectedCamId(id)
    await loadConfig(id)
  }

  const onCreateOrUpdate = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!selectedCamId) return
    try {
      setLoading(true)
      setError(null)
      setNotice(null)
      if ((cfg as any).id) {
        await apiService.updateCameraConfig(selectedCamId, {
          stream_protocol: cfg.stream_protocol,
          source_url: cfg.source_url || null,
          recording_enabled: true, // NVR: recording is mandatory, never disabled here
          recording_path: cfg.recording_path || null,
          webrtc_publisher: !!cfg.webrtc_publisher,
          rtmp_publisher: !!cfg.rtmp_publisher,
          rtsp_transport: cfg.rtsp_transport || null,
          extra_options: cfg.extra_options || null,
          // proxy fields removed
        })
        setNotice(t('cameraConfigManager.updated'))
      } else {
        await apiService.createCameraConfig({
          camera_id: selectedCamId,
          stream_protocol: (cfg.stream_protocol as any) || 'rtsp',
          source_url: cfg.source_url || null,
          recording_enabled: true, // NVR: recording is mandatory, never disabled here
          recording_path: cfg.recording_path || null,
          webrtc_publisher: !!cfg.webrtc_publisher,
          rtmp_publisher: !!cfg.rtmp_publisher,
          rtsp_transport: cfg.rtsp_transport || null,
          extra_options: cfg.extra_options || null,
          // proxy fields removed
        })
        setNotice(t('cameraConfigManager.created'))
      }
      await loadConfig(selectedCamId)
    } catch (e: any) {
      setError(extractApiError(e, t('settings.failedSaveCameraConfig')))
    } finally {
      setLoading(false)
    }
  }

  const onProvision = async () => {
    if (!selectedCamId) return
    try {
      setLoading(true)
      setError(null)
      setNotice(null)
      const { data } = await apiService.provisionCameraPath(selectedCamId)
      setNotice(t('cameraConfigManager.provisioned', { status: data?.status || '' }))
    } catch (e: any) {
      setError(extractApiError(e, t('settings.provisionFailed')))
    } finally {
      setLoading(false)
    }
  }

  const onUnprovision = async () => {
    if (!selectedCamId) return
    try {
      setLoading(true)
      setError(null)
      setNotice(null)
      const { data } = await apiService.unprovisionCameraPath(selectedCamId)
      setNotice(t('cameraConfigManager.unprovisioned', { status: data?.status || '' }))
    } catch (e: any) {
      setError(extractApiError(e, t('settings.unprovisionFailed')))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <h2 className="text-base font-semibold">{t('nav.configuration')}</h2>
        {/* Search on the left, like every list page, with the same search box. */}
        <SearchBox className="w-56 max-sm:w-full" value={q} onChange={(v) => { setPage(1); setQ(v) }}
          placeholder={t('camera.search')} testId="camera-config-search" />
        <div className="ml-auto flex items-center gap-2 text-sm">
          <select className="bg-[var(--panel-2)] border border-[var(--border)] px-2 py-1" value={limit} onChange={(e) => { setPage(1); setLimit(Number(e.target.value)) }}>
            {[10, 20, 50].map(n => <option key={n} value={n}>{t('cameraConfigManager.perPage', { n })}</option>)}
          </select>
        </div>
      </div>

      {error && <div className="text-sm text-[var(--danger)]">{error}</div>}
      {notice && <div className="text-sm text-[var(--ok)]">{notice}</div>}

      <div className="grid grid-cols-3 gap-4">
        <div className="col-span-1 border border-[var(--border)]">
          <table className="w-full text-sm">
            <thead className="bg-[var(--panel-2)] text-left">
              <tr>
                <th className="p-2">{t('nav.cameras')}</th>
              </tr>
            </thead>
            <tbody>
              {cameras.map(c => (
                <tr key={c.id} className={`odd:bg-[var(--bg-2)] even:bg-[var(--panel)] ${selectedCamId === c.id ? 'outline outline-1 outline-[var(--accent)]' : ''}`}>
                  <td className="p-2">
                    <button className="text-left w-full" onClick={() => onSelectCamera(c.id)}>{c.name}</button>
                  </td>
                </tr>
              ))}
              {cameras.length === 0 && (
                <tr>
                  <td className="p-2 text-[var(--text-dim)]">{t('camera.noCameras')}</td>
                </tr>
              )}
            </tbody>
          </table>
          <div className="flex items-center gap-2 p-2 text-sm border-t border-[var(--border)]">
            <button className="px-2 py-1 border border-[var(--border)] bg-[var(--panel-2)]" disabled={page <= 1} onClick={() => setPage(p => Math.max(1, p - 1))}>{t('camera.prev')}</button>
            <span>{t('cameraConfigManager.pageN', { page })}</span>
            <button className="px-2 py-1 border border-[var(--border)] bg-[var(--panel-2)]" disabled={cameras.length < limit} onClick={() => setPage(p => p + 1)}>{t('camera.next')}</button>
          </div>
        </div>

        <div className="col-span-2 border border-[var(--border)] p-3 text-sm">
          {!selectedCamId ? (
            <div className="text-[var(--text-dim)]">{t('camera.noCameras')}</div>
          ) : (
            <form className="grid grid-cols-2 gap-3" onSubmit={onCreateOrUpdate}>
              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)]">{t('settings.streamProtocol')}</span>
                <select className="bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.stream_protocol as any} onChange={(e) => setCfg({ ...cfg, stream_protocol: e.target.value as any })}>
                  <option value="rtsp">RTSP</option>{/* i18n-ignore */}
                  <option value="rtmp">RTMP</option>{/* i18n-ignore */}
                  <option value="webrtc">WebRTC</option>{/* i18n-ignore */}
                </select>
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)]">{t('cameraConfigManager.rtspTransport')}</span>
                <select className="bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={(cfg.rtsp_transport as any) || ''} onChange={(e) => setCfg({ ...cfg, rtsp_transport: (e.target.value || null) as any })}>
                  <option value="">{t('cameraConfigManager.autoDefault')}</option>
                  <option value="udp">udp</option>{/* i18n-ignore */}
                  <option value="tcp">tcp</option>{/* i18n-ignore */}
                  <option value="auto">auto</option>{/* i18n-ignore */}
                </select>
              </label>
              <label className="flex flex-col gap-1 col-span-2">
                <span className="text-[var(--text-dim)]">{t('cameraConfigManager.sourceUrl')}</span>
                <input className="bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.source_url || ''} onChange={(e) => setCfg({ ...cfg, source_url: e.target.value })} placeholder={t('cameraConfigManager.sourceUrlPlaceholder')} />
              </label>
              
              {/* Recording Configuration */}
              <div className="col-span-2 border-t border-[var(--border)] pt-3 mt-2">
                <h4 className="text-[var(--text-dim)] font-medium mb-2">{t('cameraConfigManager.recordingSettings')}</h4>
                <div className="grid grid-cols-2 gap-3">
                  <label className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      className="accent-[var(--accent)]"
                      checked={true}
                      onChange={(e) => {
                        // NVR: recording can't be turned off from the UI.
                        if (!e.target.checked) {
                          showError(t('cameraConfigManager.restricted'))
                        }
                      }}
                    />
                    <span>{t('dashboard.recordings')}</span>
                  </label>
                  
                  {cfg.recording_enabled && (
                    <>
                      <label className="flex flex-col gap-1 col-span-2">
                        <span className="text-[var(--text-dim)]">{t('cameraConfigManager.recordingPath')}</span>
                        <input 
                          className="bg-[var(--panel)] border border-[var(--border)] px-2 py-1" 
                          value={cfg.recording_path || ''} 
                          onChange={(e) => setCfg({ ...cfg, recording_path: e.target.value || null })} 
                          placeholder={t('cameraConfigManager.recordingPathPlaceholder')}
                        />
                      </label>
                    </>
                  )}
                </div>
              </div>
              
              {/* Publisher Settings */}
              <div className="col-span-2 border-t border-[var(--border)] pt-3 mt-2">
                <h4 className="text-[var(--text-dim)] font-medium mb-2">{t('settings.publisherSettings')}</h4>
                <div className="grid grid-cols-2 gap-3">
                  <label className="flex items-center gap-2">
                    <input type="checkbox" className="accent-[var(--accent)]" checked={!!cfg.webrtc_publisher} onChange={(e) => setCfg({ ...cfg, webrtc_publisher: e.target.checked })} /> 
                    <span>{t('cameraConfigManager.webrtcPublisher')}</span>
                  </label>
                  <label className="flex items-center gap-2">
                    <input type="checkbox" className="accent-[var(--accent)]" checked={!!cfg.rtmp_publisher} onChange={(e) => setCfg({ ...cfg, rtmp_publisher: e.target.checked })} /> 
                    <span>{t('cameraConfigManager.rtmpPublisher')}</span>
                  </label>
                </div>
              </div>

              {/* RTSP Proxy controls removed */}

              <div className="col-span-2 flex items-center gap-2 mt-2">
                <button className="px-3 py-1 bg-[var(--accent)] text-white" disabled={loading}>{(cfg as any).id ? t('common.update') : t('common.create')}</button>
                <button type="button" className="px-3 py-1 bg-[var(--panel)] border border-[var(--border)]" onClick={onProvision} disabled={loading}>{t('cameraConfigManager.provision')}</button>
                <button type="button" className="px-3 py-1 bg-[var(--panel)] border border-[var(--border)]" onClick={onUnprovision} disabled={loading}>{t('cameraConfigManager.unprovision')}</button>
              </div>
            </form>
          )}
        </div>
      </div>
    </div>
  )
}

// ProxyControls removed
