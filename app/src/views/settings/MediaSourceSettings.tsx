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

import { useEffect, useState } from 'react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { usePermissions } from '../../hooks/usePermissions'
import { useTranslation } from '../../i18n'

export function MediaSourceSettings() {
  const { t } = useTranslation()
  const { isAdmin } = usePermissions()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Initial state - will be populated by backend API call
  const [cfg, setCfg] = useState<any>({
    mediamtx_base_url: '',
    mediamtx_token: '',
    mediamtx_stream_prefix: 'cam-',
    mediamtx_path_mode: 'id',
    mediamtx_admin_api: '',
    mediamtx_admin_token: '',
    mediamtx_webhook_token: '',
    mediamtx_rtsp_publish_url: '',
    rtsp_proxy_enabled: true,
    ffmpeg_binary_path: 'ffmpeg',
    hls_enabled: true,
    ll_hls_enabled: false,
  })

  // settings.view reads, settings.manage saves (RBAC P3); the server checks both.
  const { hasPermission } = usePermissions()
  const canAdmin = hasPermission('settings.view')
  const canSave = hasPermission('settings.manage')
  // The media server's credentials and the TLS key: a superuser's alone
  // (shown masked to everyone else, refused if changed).
  const isSuper = isAdmin

  useEffect(() => {
    if (!canAdmin) return
    (async () => {
      try {
        setLoading(true)
        setError(null)
        const { data } = await apiService.getMediaSourceSettings()
        setCfg(data)
      } catch (e: any) {
        setError(extractApiError(e, t('settings.failedLoadMediaSource')))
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
      await apiService.updateMediaSourceSettings(cfg)
      const { data } = await apiService.getMediaSourceSettings()
      setCfg(data)
    } catch (e: any) {
      setError(extractApiError(e, t('settings.failedSaveMediaSource')))
    } finally {
      setLoading(false)
    }
  }

  if (!canAdmin) return <div className="text-sm text-[var(--warn)]">{t('admin.needsPermission', { perm: 'settings.view' })}</div>

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
    <h2 className="text-base font-semibold">{t('settings.mediaSourceTitle')}</h2>
      <button className="ml-auto px-2 py-1 bg-[var(--accent)] text-white" onClick={save} disabled={loading || !canSave}>{loading ? t('common.saving') : t('common.save')}</button>
      </div>
      {error && <div className="text-sm text-[var(--danger)]">{error}</div>}

      <div className="grid grid-cols-2 gap-3 text-sm">
        <div className="border border-[var(--border)] bg-[var(--panel-2)] p-2 space-y-2">
          <div className="text-[var(--text-dim)]">{t('settings.playbackBase')}</div>
          <label className="flex items-center justify-between gap-2">
            <span>{t('settings.baseUrl')}</span>
            <input className="w-80 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.mediamtx_base_url}
              onChange={(e)=>setCfg({...cfg, mediamtx_base_url:e.target.value})} />
          </label>
          <label className="flex items-center justify-between gap-2">
            <span>{t('settings.accessToken')}</span>
            <input className="w-80 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.mediamtx_token||''} readOnly={!isSuper}
              onChange={(e)=>setCfg({...cfg, mediamtx_token:e.target.value})} />
          </label>
          <label className="flex items-center justify-between gap-2">
            <span>{t('settings.streamPrefix')}</span>
            <input className="w-40 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.mediamtx_stream_prefix}
              onChange={(e)=>setCfg({...cfg, mediamtx_stream_prefix:e.target.value})} />
          </label>
          <label className="flex items-center justify-between gap-2">
            <span>{t('settings.pathMode')}</span>
            <select className="w-40 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.mediamtx_path_mode}
              onChange={(e)=>setCfg({...cfg, mediamtx_path_mode:e.target.value})}>
              <option value="id">id</option>{/* i18n-ignore */}
              <option value="ip">ip</option>{/* i18n-ignore */}
            </select>
          </label>
        </div>

        <div className="border border-[var(--border)] bg-[var(--panel-2)] p-2 space-y-2">
          <div className="text-[var(--text-dim)]">{t('settings.publishingProxy')}</div>
          <label className="flex items-center justify-between gap-2">
            <span>{t('settings.rtspPublishUrl')}</span>
            <input className="w-80 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.mediamtx_rtsp_publish_url}
              onChange={(e)=>setCfg({...cfg, mediamtx_rtsp_publish_url:e.target.value})} />
          </label>
          <label className="flex items-center justify-between gap-2">
            <span>{t('settings.rtspProxyEnabled')}</span>
            <input type="checkbox" className="accent-[var(--accent)]" checked={!!cfg.rtsp_proxy_enabled}
              onChange={(e)=>setCfg({...cfg, rtsp_proxy_enabled:e.target.checked})} />
          </label>
          <label className="flex items-center justify-between gap-2">
            <span>{t('settings.ffmpegBinary')}</span>
            <input className="w-60 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.ffmpeg_binary_path||''}
              onChange={(e)=>setCfg({...cfg, ffmpeg_binary_path:e.target.value})} />
          </label>
        </div>

        <div className="border border-[var(--border)] bg-[var(--panel-2)] p-2 space-y-2">
          <div className="text-[var(--text-dim)]">{t('settings.mediaServerApi')}</div>
          <label className="flex items-center justify-between gap-2">
            <span>{t('mediaSourceSettings.apiBase')}</span>
            <input className="w-80 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.mediamtx_admin_api||''}
              onChange={(e)=>setCfg({...cfg, mediamtx_admin_api:e.target.value})} />
          </label>
          <label className="flex items-center justify-between gap-2">
            <span>{t('mediaSourceSettings.token')}</span>
            <input className="w-80 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.mediamtx_admin_token||''} readOnly={!isSuper}
              onChange={(e)=>setCfg({...cfg, mediamtx_admin_token:e.target.value})} />
          </label>
          <label className="flex items-center justify-between gap-2">
            <span>{t('mediaSourceSettings.webhookToken')}</span>
            <input className="w-80 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.mediamtx_webhook_token||''}
              onChange={(e)=>setCfg({...cfg, mediamtx_webhook_token:e.target.value})} />
          </label>
          <div className="text-[var(--text-dim)] text-xs">{t('mediaSourceSettings.apiHelp')}</div>
        </div>

        <div className="border border-[var(--border)] bg-[var(--panel-2)] p-2 space-y-2">
          <div className="text-[var(--text-dim)]">{t('settings.playbackProtocols')}</div>
          <label className="flex items-center justify-between gap-2">
            <span>{t('settings.enableHls')}</span>
            <input type="checkbox" className="accent-[var(--accent)]" checked={!!cfg.hls_enabled}
              onChange={(e)=>setCfg({...cfg, hls_enabled:e.target.checked})} />
          </label>
          <label className="flex items-center justify-between gap-2">
            <span>{t('settings.enableLlHls')}</span>
            <input type="checkbox" className="accent-[var(--accent)]" checked={!!cfg.ll_hls_enabled}
              onChange={(e)=>setCfg({...cfg, ll_hls_enabled:e.target.checked})} />
          </label>
        </div>

        {/* Stored only: nothing in recording, playback or the media server reads
            these yet, so the controls stay disabled rather than look like a fix. */}
        <fieldset disabled className="border border-[var(--border)] bg-[var(--panel-2)] p-2 space-y-2">
          <div className="text-[var(--text-dim)]">{t('settings.transcoding')}</div>
          <p className="text-[var(--text-dim)]">{t('settings.transcodingNotWired')}</p>
          <label className="flex items-center justify-between gap-2">
            <span>{t('settings.enableTranscoding')}</span>
            <input type="checkbox" className="accent-[var(--accent)]" checked={!!cfg.transcoding_enabled}
              onChange={(e)=>setCfg({...cfg, transcoding_enabled:e.target.checked})} />
          </label>
          <div className="grid grid-cols-2 gap-2">
            <label className="flex items-center justify-between gap-2">
              <span>{t('mediaSourceSettings.videoCodec')}</span>
              <select className="w-40 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.transcode_video_codec||''}
                onChange={(e)=>setCfg({...cfg, transcode_video_codec:e.target.value||null})}>
                <option value="">{t('mediaSourceSettings.auto')}</option>
                <option value="h264">h264</option>
                <option value="hevc">hevc</option>{/* i18n-ignore */}
              </select>
            </label>
            <label className="flex items-center justify-between gap-2">
              <span>{t('mediaSourceSettings.audioCodec')}</span>
              <select className="w-40 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.transcode_audio_codec||''}
                onChange={(e)=>setCfg({...cfg, transcode_audio_codec:e.target.value||null})}>
                <option value="">{t('mediaSourceSettings.auto')}</option>
                <option value="aac">aac</option>{/* i18n-ignore */}
                <option value="opus">opus</option>{/* i18n-ignore */}
              </select>
            </label>
            <label className="flex items-center justify-between gap-2">
              <span>{t('mediaSourceSettings.videoBitrate')}</span>
              <input type="number" className="w-36 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.video_bitrate_kbps??''}
                onChange={(e)=>setCfg({...cfg, video_bitrate_kbps:e.target.value?Number(e.target.value):null})} />
            </label>
            <label className="flex items-center justify-between gap-2">
              <span>{t('mediaSourceSettings.audioBitrate')}</span>
              <input type="number" className="w-36 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.audio_bitrate_kbps??''}
                onChange={(e)=>setCfg({...cfg, audio_bitrate_kbps:e.target.value?Number(e.target.value):null})} />
            </label>
            <label className="flex items-center justify-between gap-2">
              <span>{t('mediaSourceSettings.maxFps')}</span>
              <input type="number" className="w-28 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.max_fps??''}
                onChange={(e)=>setCfg({...cfg, max_fps:e.target.value?Number(e.target.value):null})} />
            </label>
            <label className="flex items-center justify-between gap-2">
              <span>{t('mediaSourceSettings.scale')}</span>
              <div className="flex items-center gap-2">
                <input type="number" className="w-24 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.scale_width??''}
                  onChange={(e)=>setCfg({...cfg, scale_width:e.target.value?Number(e.target.value):null})} />
                <span>×</span>
                <input type="number" className="w-24 bg-[var(--panel)] border border-[var(--border)] px-2 py-1" value={cfg.scale_height??''}
                  onChange={(e)=>setCfg({...cfg, scale_height:e.target.value?Number(e.target.value):null})} />
              </div>
            </label>
          </div>
        </fieldset>
      </div>
    </div>
  )
}
