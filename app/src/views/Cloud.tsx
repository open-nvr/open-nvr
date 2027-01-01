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
import { apiService } from '../lib/apiService'
import { rich, useTranslation } from '../i18n'
import { Play, Square, Server, Plus, Trash2, AlertCircle, CheckCircle, Loader2, Info, Shield, Pencil } from 'lucide-react'
import { useConfirm } from '../components/ui/ConfirmDialog'
import { Modal } from '../components/Modal'
import { PageHeader } from '../components/ui'
import { usePermissions } from '../hooks/usePermissions'

type CloudSettings = {
  streaming: {
    enabled: boolean
    server_url: string
    auth_token?: string
    protocol: 'webrtc' | 'rtmp' | 'hls'
    video_codec: 'h264' | 'h265' | 'vp9' | 'av1'
    encryption: 'none' | 'dtls-srtp' | 'aes-128' | 'sample-aes'
  }
  recording: {
    enabled: boolean
    use_byok: boolean
    server_url: string
    bucket?: string
    access_key?: string
    secret_key?: string
    region?: string
    storage_class?: string
  }
}

type Camera = {
  id: number
  name: string
  ip_address: string
}

type StreamTarget = {
  target_id: string
  camera_id: number
  camera_name: string | null
  enabled: boolean
  server_url: string
  stream_key_set: boolean
  protocol: string
  use_tls: boolean
  use_custom_ca: boolean
  video_codec: string
  audio_codec: string
  video_bitrate: string | null
  audio_bitrate: string | null
  status: string | null
  running: boolean
}

type ServerPreset = {
  id: string
  name: string
  description: string
  protocol: string
  default_port: number
  video_codec: string
  audio_codec: string
}

const DEFAULT_CLOUD: CloudSettings = {
  streaming: { enabled: false, server_url: '', protocol: 'webrtc', video_codec: 'h264', encryption: 'dtls-srtp' },
  recording: { enabled: false, use_byok: true, server_url: '', bucket: '', access_key: '', secret_key: '', region: '', storage_class: '' },
}

export function Cloud() {
  // The page needs cloud.view; every change needs cloud.manage (RBAC P3).
  const canManage = usePermissions().hasPermission('cloud.manage')
  const { t } = useTranslation()
  const confirm = useConfirm()
  const [activeTab, setActiveTab] = useState<'streaming' | 's3'>('streaming')
  const [cfg, setCfg] = useState<CloudSettings>(DEFAULT_CLOUD)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  // Cloud streaming state
  const [cameras, setCameras] = useState<Camera[]>([])
  const [streamTargets, setStreamTargets] = useState<StreamTarget[]>([])
  const [presets, setPresets] = useState<ServerPreset[]>([])
  const [showAddDialog, setShowAddDialog] = useState(false)
  const [editingTarget, setEditingTarget] = useState<{
    target_id?: string
    is_edit?: boolean
    camera_id: number
    server_url: string
    stream_key: string
    protocol: string
    use_tls: boolean
    use_custom_ca: boolean
    video_codec: string
    audio_codec: string
    video_bitrate: string
    audio_bitrate: string
  } | null>(null)
  const [showInfo, setShowInfo] = useState(false)

  useEffect(() => {
    loadData()
    // Load once: a language change must not refetch and discard unsaved edits.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  async function loadData() {
    try {
      setLoading(true)
      setError(null)

      // Load cloud settings
      const { data: cloudData } = await apiService.getCloudSettings()
      setCfg({
        streaming: { ...DEFAULT_CLOUD.streaming, ...(cloudData.streaming || {}) },
        recording: { ...DEFAULT_CLOUD.recording, ...(cloudData.recording || {}) },
      })

      // Load cameras for streaming
      const { data: camerasData } = await apiService.getCameras()
      setCameras(camerasData.cameras || [])

      // Load stream targets
      const { data: targetsData } = await apiService.listStreamTargets()
      setStreamTargets(targetsData.targets || [])

      // Load server presets
      const { data: presetsData } = await apiService.getServerPresets()
      setPresets(presetsData.presets || [])

    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('cloud.loadFailed'))
    } finally {
      setLoading(false)
    }
  }

  async function saveCloudSettings() {
    try {
      setLoading(true)
      setError(null)
      await apiService.updateCloudSettings(cfg)
      setNotice(t('cloud.settingsSaved'))
      setTimeout(() => setNotice(null), 3000)
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('cloud.saveFailed'))
    } finally {
      setLoading(false)
    }
  }

  async function saveStreamTarget() {
    if (!editingTarget) return
    try {
      setLoading(true)
      setError(null)
      await apiService.createOrUpdateStreamTarget({
        target_id: editingTarget.target_id,
        camera_id: editingTarget.camera_id,
        enabled: false,
        server_url: editingTarget.server_url,
        stream_key: editingTarget.stream_key,
        protocol: editingTarget.protocol as any,
        use_tls: editingTarget.use_tls,
        use_custom_ca: editingTarget.use_custom_ca,
        video_codec: editingTarget.video_codec as any,
        audio_codec: editingTarget.audio_codec as any,
        video_bitrate: editingTarget.video_bitrate || null,
        audio_bitrate: editingTarget.audio_bitrate || '128k',
        max_reconnect_attempts: 5,
        reconnect_delay_seconds: 5,
      })
      setShowAddDialog(false)
      setEditingTarget(null)
      setNotice(t('cloud.targetSaved'))
      setTimeout(() => setNotice(null), 3000)
      await loadData()
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('cloud.targetSaveFailed'))
    } finally {
      setLoading(false)
    }
  }

  async function deleteStreamTarget(targetId: string) {
    if (!(await confirm({ title: t('cloud.deleteTargetConfirm'), danger: true }))) return
    try {
      setLoading(true)
      await apiService.deleteStreamTarget(targetId)
      setNotice(t('cloud.targetDeleted'))
      setTimeout(() => setNotice(null), 3000)
      await loadData()
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('cloud.deleteFailed'))
    } finally {
      setLoading(false)
    }
  }

  async function startStream(targetId: string) {
    try {
      setLoading(true)
      await apiService.startStream(targetId)
      setNotice(t('cloud.streamStarted'))
      setTimeout(() => setNotice(null), 3000)
      await loadData()
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('cloud.startFailed'))
    } finally {
      setLoading(false)
    }
  }

  async function stopStream(targetId: string) {
    try {
      setLoading(true)
      await apiService.stopStream(targetId)
      setNotice(t('cloud.streamStopped'))
      setTimeout(() => setNotice(null), 3000)
      await loadData()
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('cloud.stopFailed'))
    } finally {
      setLoading(false)
    }
  }

  function openAddDialog() {
    const preset = presets.find(p => p.id === 'rtmp') || presets[0]
    setEditingTarget({
      is_edit: false,
      camera_id: cameras[0]?.id || 0,
      server_url: '',
      stream_key: '',
      protocol: preset?.protocol || 'rtmp',
      use_tls: false,
      use_custom_ca: false,
      video_codec: preset?.video_codec || 'copy',
      audio_codec: preset?.audio_codec || 'copy',
      video_bitrate: '',
      audio_bitrate: '128k',
    })
    setShowAddDialog(true)
  }

  function openEditDialog(target: StreamTarget) {
    setEditingTarget({
      target_id: target.target_id,
      is_edit: true,
      camera_id: target.camera_id,
      server_url: target.server_url,
      // We don't have the actual key; leave blank to preserve on backend
      stream_key: '',
      protocol: target.protocol,
      use_tls: target.protocol === 'rtmps',
      use_custom_ca: target.use_custom_ca,
      video_codec: target.video_codec,
      audio_codec: target.audio_codec,
      video_bitrate: target.video_bitrate || '',
      audio_bitrate: target.audio_bitrate || '128k',
    })
    setShowAddDialog(true)
  }

  function onProtocolChange(protocol: string) {
    if (!editingTarget) return
    const preset = presets.find(p => p.protocol === protocol)
    setEditingTarget({
      ...editingTarget,
      protocol,
      use_tls: protocol === 'rtmps',
      video_codec: preset?.video_codec || 'copy',
      audio_codec: preset?.audio_codec || 'copy',
    })
  }

  const getCameraName = (target: StreamTarget) => {
    return target.camera_name || t('common.cameraN', { id: target.camera_id })
  }

  return (
    <section className="space-y-4">
      {/* Info Dialog */}
      {showInfo && (
        <Modal
          open
          title={<><Info size={18} className="text-[var(--accent)]" /> {t('cloud.about')}</>}
          onClose={() => setShowInfo(false)}
          widthClassName="w-[calc(100vw-2rem)] max-w-lg"
        >
            <div className="space-y-4 text-sm">
              <div>
                <h4 className="font-medium text-[var(--text)] mb-1">{t('cloud.whatIs')}</h4>
                <p className="text-[var(--text-dim)]">
                  {t('cloud.aboutBody')}
                </p>
              </div>
              <div>
                <h4 className="font-medium text-[var(--text)] mb-1">{t('cloud.supportedTypes')}</h4>
                <ul className="text-[var(--text-dim)] list-disc list-inside space-y-1">
                  <li>{rich(t('cloud.typeRtmp'), { b: c => <strong>{c}</strong> })}</li>
                  <li>{rich(t('cloud.typeRtmps'), { b: c => <strong>{c}</strong> })}</li>
                  <li>{rich(t('cloud.typeSrt'), { b: c => <strong>{c}</strong> })}</li>
                </ul>
              </div>
              <div>
                <h4 className="font-medium text-[var(--text)] mb-1">{t('cloud.useCases')}</h4>
                <ul className="text-[var(--text-dim)] list-disc list-inside space-y-1">
                  <li>{t('cloud.useCaseMobile')}</li>
                  <li>{t('cloud.useCaseDashboards')}</li>
                  <li>{t('cloud.useCaseReplication')}</li>
                  <li>{t('cloud.useCaseMultiSite')}</li>
                </ul>
              </div>
              <div>
                <h4 className="font-medium text-[var(--text)] mb-1">{t('cloud.tlsTitle')}</h4>
                <p className="text-[var(--text-dim)]">
                  {t('cloud.tlsBody')}
                </p>
              </div>
            </div>
            <div className="mt-6 flex justify-end">
              <button onClick={() => setShowInfo(false)} className="px-4 py-2 bg-[var(--accent)] text-white">
                {t('cloud.gotIt')}
              </button>
            </div>
        </Modal>
      )}

      {/* Add/Edit Stream Target Dialog */}
      {showAddDialog && editingTarget && (
        <Modal
          open
          title={editingTarget.is_edit ? t('cloud.editTarget') : t('cloud.configureTarget')}
          onClose={() => { setShowAddDialog(false); setEditingTarget(null) }}
          widthClassName="w-[calc(100vw-2rem)] max-w-md"
          closeOnBackdrop={false}
        >
            <div className="space-y-4">
              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)] text-sm">{t('cloud.camera')}</span>
                <select 
                  className="select" 
                  value={editingTarget.camera_id}
                  onChange={(e) => setEditingTarget({...editingTarget, camera_id: parseInt(e.target.value)})}
                >
                  {cameras.map(cam => (
                    <option key={cam.id} value={cam.id}>{cam.name}</option>
                  ))}
                </select>
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)] text-sm">{t('cloud.protocol')}</span>
                <select 
                  className="select" 
                  value={editingTarget.protocol}
                  onChange={(e) => onProtocolChange(e.target.value)}
                >
                  <option value="rtmp">{t('cloud.protoRtmp')}</option>
                  <option value="rtmps">{t('cloud.protoRtmps')}</option>
                  <option value="srt">{t('cloud.protoSrt')}</option>
                </select>
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)] text-sm">{t('cloud.serverUrl')}</span>
                <input 
                  className="input" 
                  value={editingTarget.server_url}
                  onChange={(e) => setEditingTarget({...editingTarget, server_url: e.target.value})}
                  placeholder={editingTarget.protocol === 'srt' ? 'srt://server:9000' : 'rtmp://server/app'} // i18n-ignore
                />
                <span className="text-xs text-[var(--text-dim)]">
                  {editingTarget.protocol === 'rtmp' && t('cloud.urlExample', { url: 'rtmp://192.168.1.100/live' })}
                  {editingTarget.protocol === 'rtmps' && t('cloud.urlExample', { url: 'rtmps://secure.server.com/live' })}
                  {editingTarget.protocol === 'srt' && t('cloud.urlExample', { url: 'srt://192.168.1.100:9000' })}
                </span>
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)] text-sm">{t('cloud.streamKey')}</span>
                <input 
                  className="input" 
                  value={editingTarget.stream_key}
                  onChange={(e) => setEditingTarget({...editingTarget, stream_key: e.target.value})}
                  placeholder={editingTarget.is_edit ? t('cloud.streamKeyKeep') : t('cloud.streamKeyPlaceholder')}
                />
              </label>

              {editingTarget.protocol === 'rtmps' && (
                <label className="flex items-center gap-2">
                  <input 
                    type="checkbox" 
                    className="accent-[var(--accent)]"
                    checked={editingTarget.use_custom_ca}
                    onChange={(e) => setEditingTarget({...editingTarget, use_custom_ca: e.target.checked})}
                  />
                  <span className="text-sm flex items-center gap-1">
                    <Shield size={14} />
                    {t('cloud.useByokCa')}
                  </span>
                </label>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                <label className="flex flex-col gap-1">
                  <span className="text-[var(--text-dim)] text-sm">{t('cloud.videoCodec')}</span>
                  <select 
                    className="select" 
                    value={editingTarget.video_codec}
                    onChange={(e) => setEditingTarget({...editingTarget, video_codec: e.target.value})}
                  >
                    <option value="copy">{t('cloud.codecCopy')}</option>
                    <option value="libx264">{t('cloud.codecH264')}</option>
                    <option value="libx265">{t('cloud.codecH265')}</option>
                  </select>
                </label>
                <label className="flex flex-col gap-1">
                  <span className="text-[var(--text-dim)] text-sm">{t('cloud.videoBitrate')}</span>
                  <input 
                    className="input" 
                    value={editingTarget.video_bitrate}
                    onChange={(e) => setEditingTarget({...editingTarget, video_bitrate: e.target.value})}
                    placeholder={t('cloud.bitratePlaceholder')}
                    disabled={editingTarget.video_codec === 'copy'}
                  />
                </label>
              </div>
            </div>

            <div className="flex justify-end gap-2 mt-6">
              <button 
                className="px-4 py-2 border border-[var(--border)] text-[var(--text-dim)]"
                onClick={() => { setShowAddDialog(false); setEditingTarget(null) }}
              >
                {t('cloud.cancel')}
              </button>
              <button 
                className="px-4 py-2 bg-[var(--accent)] text-white disabled:opacity-50"
                onClick={saveStreamTarget}
                disabled={loading || !editingTarget.server_url}
              >
                {loading ? <Loader2 className="animate-spin" size={16} /> : t('cloud.save')}
              </button>
            </div>
        </Modal>
      )}

      {/* Header; the tab switch rides in it so it stays in view */}
      <PageHeader
        title={
          <span className="flex items-center gap-2">
            {t('cloud.title')}
            <button 
              onClick={() => setShowInfo(true)} 
              className="text-[var(--text-dim)] hover:text-[var(--accent)] transition-colors"
              title={t('cloud.learnAbout')}
            >
              <Info size={18} />
            </button>
          </span>
        }
        tabs={
          <div className="flex border-b border-[var(--border)]">
            <button
              className={`px-4 py-2 text-sm font-medium border-b-2 -mb-px ${activeTab === 'streaming' ? 'border-[var(--accent)] text-[var(--accent)]' : 'border-transparent text-[var(--text-dim)]'}`}
              onClick={() => setActiveTab('streaming')}
            >
              {t('cloud.streamToServer')}
            </button>
            <button
              className={`px-4 py-2 text-sm font-medium border-b-2 -mb-px ${activeTab === 's3' ? 'border-[var(--accent)] text-[var(--accent)]' : 'border-transparent text-[var(--text-dim)]'}`}
              onClick={() => setActiveTab('s3')}
            >
              {t('cloud.recordingServer')}
            </button>
          </div>
        }
      />

      {notice && (
        <div className="p-2 bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] border border-[color-mix(in_oklab,var(--ok)_45%,var(--border))] text-[var(--ok)] text-sm flex items-center gap-2">
          <CheckCircle size={16} /> {notice}
        </div>
      )}
      {error && (
        <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm flex items-center gap-2">
          <AlertCircle size={16} /> {error}
        </div>
      )}

      {/* Stream to Server Tab */}
      {activeTab === 'streaming' && (
        <div className="space-y-4">
          <div className="flex flex-wrap justify-between items-center gap-2">
            <p className="text-sm text-[var(--text-dim)]">
              {t('cloud.streamingIntro')}
            </p>
            <button
              className="btn btn-primary flex items-center gap-2"
              onClick={openAddDialog}
              disabled={cameras.length === 0 || !canManage}
            >
              <Plus size={16} /> {t('cloud.addStream')}
            </button>
          </div>

          {cameras.length === 0 ? (
            <div className="text-center py-8 text-[var(--text-dim)]">
              {t('cloud.noCameras')}
            </div>
          ) : streamTargets.length === 0 ? (
            <div className="text-center py-8 text-[var(--text-dim)]">
              {t('cloud.noTargets')}
            </div>
          ) : (
            <div className="space-y-2">
              {streamTargets.map(target => (
                <div key={target.target_id} className="bg-[var(--panel-2)] border border-[var(--border)] p-4">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-3">
                      <Server size={20} className="shrink-0 text-[var(--accent)]" />
                      <div className="min-w-0">
                        <div className="font-medium">{getCameraName(target)}</div>
                        <div className="text-sm text-[var(--text-dim)] break-all">
                          {target.protocol.toUpperCase()} • {target.server_url}
                          {target.use_custom_ca && <span className="ml-2 text-xs text-[var(--warn)]">(BYOK CA)</span>}{/* i18n-ignore */}
                        </div>
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      {/* Status indicator */}
                      <span className={`px-2 py-1 text-xs ${
                        target.running 
                          ? 'bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)] border border-[color-mix(in_oklab,var(--ok)_45%,var(--border))]' 
                          : target.status === 'error'
                          ? 'bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] text-[var(--danger)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))]'
                          : 'bg-[var(--badge-neutral-bg)] text-[var(--text-dim)] border border-[var(--border)]'
                      }`}>
                        {target.running ? t('cloud.streaming') : target.status || t('cloud.stopped')}
                      </span>

                      {/* Control buttons */}
                      {target.running ? (
                        <button
                          className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] text-[var(--danger)] hover:bg-[color-mix(in_oklab,var(--danger)_14%,transparent)]"
                          onClick={() => stopStream(target.target_id)}
                          disabled={!canManage}
                          title={t('cloud.stopStream')}
                        >
                          <Square size={16} />
                        </button>
                      ) : (
                        <button
                          className="p-2 bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)] hover:bg-[color-mix(in_oklab,var(--ok)_14%,transparent)]"
                          onClick={() => startStream(target.target_id)}
                          disabled={!canManage}
                          title={t('cloud.startStream')}
                        >
                          <Play size={16} />
                        </button>
                      )}

                      <button
                        className="p-2 bg-[var(--panel)] border border-[var(--border)] text-[var(--text-dim)] hover:text-[var(--text)] hover:border-[var(--border)]"
                        onClick={() => openEditDialog(target)}
                        title={t('cloud.edit')}
                        disabled={loading || !canManage}
                      >
                        <Pencil size={16} />
                      </button>

                      <button
                        className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] text-[var(--danger)] hover:bg-[color-mix(in_oklab,var(--danger)_14%,transparent)]"
                        onClick={() => deleteStreamTarget(target.target_id)}
                        disabled={!canManage}
                        title={t('cloud.delete')}
                      >
                        <Trash2 size={16} />
                      </button>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Cloud Recording Server Tab */}
      {activeTab === 's3' && (
        <div className="space-y-4">
          <div className="flex justify-end">
            <button className="btn btn-primary" onClick={saveCloudSettings} disabled={loading || !canManage}>
              {loading ? <Loader2 className="animate-spin" size={16} /> : t('cloud.saveSettings')}
            </button>
          </div>

          <div className="bg-[var(--panel-2)] border border-[var(--border)] p-4 space-y-4">
            <div className="font-medium">{t('cloud.recordingServer')}</div>
            <p className="text-sm text-[var(--text-dim)]">
              {t('cloud.recordingIntro')}
            </p>
            
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <label className="flex items-center gap-2 md:col-span-2">
                <input 
                  type="checkbox" 
                  className="accent-[var(--accent)]" 
                  checked={cfg.recording.enabled} 
                  onChange={(e) => setCfg(s => ({...s, recording: {...s.recording, enabled: e.target.checked}}))} 
                />
                <span>{t('cloud.enableUpload')}</span>
              </label>

              <label className="flex items-center gap-2 md:col-span-2">
                <input
                  type="checkbox"
                  className="accent-[var(--accent)]"
                  checked={!!cfg.recording.use_byok}
                  onChange={(e) => setCfg(s => ({...s, recording: {...s.recording, use_byok: e.target.checked}}))}
                />
                <span>{t('cloud.useCertificates')}</span>
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)] text-sm">{t('cloud.endpoint')}</span>
                <input 
                  className="input" 
                  value={cfg.recording.server_url} 
                  onChange={(e) => setCfg(s => ({...s, recording: {...s.recording, server_url: e.target.value}}))} 
                  placeholder={t('cloud.endpointPlaceholder')} 
                />
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)] text-sm">{t('cloud.bucket')}</span>
                <input 
                  className="input" 
                  value={cfg.recording.bucket || ''} 
                  onChange={(e) => setCfg(s => ({...s, recording: {...s.recording, bucket: e.target.value}}))} 
                  placeholder="my-recordings-bucket" // i18n-ignore 
                />
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)] text-sm">{t('cloud.accessKey')}</span>
                <input 
                  className="input" 
                  value={cfg.recording.access_key || ''} 
                  onChange={(e) => setCfg(s => ({...s, recording: {...s.recording, access_key: e.target.value}}))} 
                  placeholder="AKIAIOSFODNN7EXAMPLE" // i18n-ignore 
                />
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)] text-sm">{t('cloud.secretKey')}</span>
                <input 
                  className="input" 
                  type="password"
                  value={cfg.recording.secret_key || ''} 
                  onChange={(e) => setCfg(s => ({...s, recording: {...s.recording, secret_key: e.target.value}}))} 
                  placeholder="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY" // i18n-ignore 
                />
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)] text-sm">{t('cloud.region')}</span>
                <input 
                  className="input" 
                  value={cfg.recording.region || ''} 
                  onChange={(e) => setCfg(s => ({...s, recording: {...s.recording, region: e.target.value}}))} 
                  placeholder="us-east-1" // i18n-ignore 
                />
              </label>

              <label className="flex flex-col gap-1">
                <span className="text-[var(--text-dim)] text-sm">{t('cloud.storageClass')}</span>
                <select 
                  className="select" 
                  value={cfg.recording.storage_class || 'STANDARD'}
                  onChange={(e) => setCfg(s => ({...s, recording: {...s.recording, storage_class: e.target.value}}))}
                >
                  <option value="STANDARD">{t('cloud.classStandard')}</option>
                  <option value="STANDARD_IA">{t('cloud.classStandardIa')}</option>
                  <option value="ONEZONE_IA">One Zone-IA</option>{/* i18n-ignore */}
                  <option value="GLACIER">Glacier</option>{/* i18n-ignore */}
                  <option value="DEEP_ARCHIVE">Glacier Deep Archive</option>{/* i18n-ignore */}
                </select>
              </label>
            </div>
          </div>
        </div>
      )}
    </section>
  )
}
