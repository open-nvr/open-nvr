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

import React, { useEffect, useMemo, useRef, useState } from 'react'
import { apiService } from '../lib/apiService'
import { rich, useTranslation } from '../i18n'
import { durationFieldError } from '../utils/mediamtxDuration'
import { Link } from 'react-router-dom'
import { Check, X, RotateCcw, AlertTriangle, FileText, Settings } from 'lucide-react'
import { PageHeader } from '../components/ui'
import { Pagination } from '../components/ui/Pagination'
import { useClientPager } from '../hooks/useClientPager'
import { usePermissions } from '../hooks/usePermissions'

type Jsonish = any
type ConfigSection = 'global' | 'defaults' | 'streams'

function TextAreaJson({ value, onChange, disabled }: { value: string; onChange: (v: string) => void; disabled?: boolean }) {
  return (
    <textarea
      className="w-full h-96 font-mono text-xs p-3 border border-[var(--border)] bg-[var(--bg)] focus:border-[var(--accent)] focus:ring-1 focus:ring-[var(--accent)] outline-none transition-colors"
      value={value}
      onChange={(e) => onChange(e.target.value)}
      disabled={disabled}
      spellCheck={false}
    />
  )
}

function Switch({ label, checked, onChange, disabled }: { label: string; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <div className="flex items-center justify-between py-2">
      <span className="text-sm font-medium">{label}</span>
      <button
        type="button"
        className={`relative inline-flex h-6 w-11 items-center rounded-full transition-colors focus:outline-none focus:ring-2 focus:ring-[var(--accent)] focus:ring-offset-2 ${checked ? 'bg-[var(--accent)]' : 'bg-[var(--panel-2)]'} ${disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer'}`}
        onClick={() => !disabled && onChange(!checked)}
        disabled={disabled}
      >
        <span
          className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${checked ? 'translate-x-6' : 'translate-x-1'}`}
        />
      </button>
    </div>
  )
}

function Input({ label, value, onChange, disabled, placeholder = '', error }: { label: string; value: string; onChange: (v: string) => void; disabled?: boolean; placeholder?: string; error?: string }) {
  return (
    <div className="py-2">
      <label className="block text-sm font-medium mb-1">{label}</label>
      <input
        type="text"
        className={`w-full border ${error ? 'border-[var(--danger)]' : 'border-[var(--border)]'} bg-[var(--bg)] px-3 py-2 text-sm focus:border-[var(--accent)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)] disabled:opacity-50`}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        placeholder={placeholder}
        aria-invalid={!!error}
      />
      {error && <div role="alert" className="mt-1 text-xs text-[var(--danger)]">{error}</div>}
    </div>
  )
}

function Select({ label, value, onChange, options, disabled }: { label: string; value: string; onChange: (v: string) => void; options: { value: string; label: string }[]; disabled?: boolean }) {
  return (
    <div className="py-2">
      <label className="block text-sm font-medium mb-1">{label}</label>
      <div className="relative">
        <select
          className="w-full border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-sm focus:border-[var(--accent)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)] disabled:opacity-50"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          disabled={disabled}
        >
          {options.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      </div>
    </div>
  )
}

function PathDefaultsForm({ config, onChange, disabled, durationErrors }: { config: any; onChange: (newConfig: any) => void; disabled?: boolean; durationErrors: Record<string, string | undefined> }) {
  const { t } = useTranslation()
  const handleChange = (key: string, value: any) => {
    onChange({ ...config, [key]: value })
  }

  const transportOptions = [
    { value: 'tcp', label: t('updates.transportTcp') },
    { value: 'udp', label: t('updates.transportUdp') },
    { value: 'udpMulticast', label: t('updates.transportUdpMulticast') },
    { value: 'http', label: t('updates.transportHttp') },
  ]

  const formatOptions = [
    { value: 'fmp4', label: t('updates.formatFmp4') },
    { value: 'mpegts', label: 'MPEG-TS' }, // i18n-ignore
    { value: 'mkv', label: 'Matroska (MKV)' }, // i18n-ignore
  ]

  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-x-8 gap-y-2">
      <div className="col-span-1 md:col-span-2 pb-2 mb-2 border-b border-[var(--border)] text-xs text-[var(--text-dim)] uppercase tracking-wider font-semibold">
        {t('updates.recordingSettings')}
      </div>

      <Switch 
        label={t('updates.enableRecording')} 
        checked={config.record ?? false} 
        onChange={(v) => handleChange('record', v)} 
        disabled={disabled} 
      />
      <Select 
        label={t('updates.containerFormat')} 
        value={config.recordFormat ?? ''} 
        onChange={(v) => handleChange('recordFormat', v)} 
        options={formatOptions} 
        disabled={disabled} 
      />
      <Input 
        label={t('updates.storagePathPattern')} 
        value={config.recordPath ?? ''} 
        onChange={(v) => handleChange('recordPath', v)} 
        disabled={disabled} 
        placeholder="/data/recordings/%path/%Y/%m/%d/..."
      />
      <Input 
        label={t('updates.segmentDuration')} 
        value={config.recordSegmentDuration ?? ''} 
        onChange={(v) => handleChange('recordSegmentDuration', v)} 
        disabled={disabled} 
        placeholder="1h0m0s"
        error={durationErrors.recordSegmentDuration}
      />
      <Input 
        label={t('updates.partDuration')} 
        value={config.recordPartDuration ?? ''} 
        onChange={(v) => handleChange('recordPartDuration', v)} 
        disabled={disabled} 
        placeholder="1s"
        error={durationErrors.recordPartDuration}
      />
      <Input 
        label={t('updates.retention')} 
        value={config.recordDeleteAfter ?? ''} 
        onChange={(v) => handleChange('recordDeleteAfter', v)} 
        disabled={disabled} 
        placeholder={t('updates.retentionPlaceholder')}
      />

      <div className="col-span-1 md:col-span-2 pt-4 pb-2 mb-2 border-b border-[var(--border)] text-xs text-[var(--text-dim)] uppercase tracking-wider font-semibold">
        {t('updates.streamSettings')}
      </div>

      <Select 
        label={t('updates.rtspTransport')} 
        value={config.rtspTransport ?? 'tcp'} 
        onChange={(v) => handleChange('rtspTransport', v)} 
        options={transportOptions} 
        disabled={disabled} 
      />
      <Switch 
        label={t('updates.sourceOnDemand')} 
        checked={config.sourceOnDemand ?? false} 
        onChange={(v) => handleChange('sourceOnDemand', v)} 
        disabled={disabled} 
      />
       <Input 
        label={t('updates.sourceOnDemandStartTimeout')} 
        value={config.sourceOnDemandStartTimeout ?? '10s'} 
        onChange={(v) => handleChange('sourceOnDemandStartTimeout', v)} 
        disabled={disabled} 
        error={durationErrors.sourceOnDemandStartTimeout}
      />
       <Input 
        label={t('updates.sourceOnDemandCloseAfter')} 
        value={config.sourceOnDemandCloseAfter ?? '10s'} 
        onChange={(v) => handleChange('sourceOnDemandCloseAfter', v)} 
        disabled={disabled} 
        error={durationErrors.sourceOnDemandCloseAfter}
      />
      <Input 
        label={t('updates.maxViewers')} 
        value={String(config.maxReaders ?? 0)} 
        onChange={(v) => handleChange('maxReaders', Number(v) || 0)} 
        disabled={disabled} 
      />
    </div>
  )
}

function GlobalForm({ config, onChange, disabled }: { config: any; onChange: (newConfig: any) => void; disabled?: boolean }) {
  const { t } = useTranslation()
  const handleChange = (key: string, value: any) => {
    onChange({ ...config, [key]: value })
  }

  const logLevelOptions = [
    { value: 'error', label: t('updates.logError') },
    { value: 'warn', label: t('updates.logWarning') },
    { value: 'info', label: t('updates.logInfo') },
    { value: 'debug', label: t('updates.logDebug') },
  ]

  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-x-8 gap-y-2">
       <div className="col-span-1 md:col-span-2 pb-2 mb-2 border-b border-[var(--border)] text-xs text-[var(--text-dim)] uppercase tracking-wider font-semibold">
        {t('updates.protocols')}
      </div>
      <Switch label={t('updates.enableProtocol', { protocol: 'RTSP' })} checked={config.rtsp ?? false} onChange={(v) => handleChange('rtsp', v)} disabled={disabled} />
      <Switch label={t('updates.enableProtocol', { protocol: 'HLS' })} checked={config.hls ?? false} onChange={(v) => handleChange('hls', v)} disabled={disabled} />
      <Switch label={t('updates.enableProtocol', { protocol: 'WebRTC' })} checked={config.webrtc ?? false} onChange={(v) => handleChange('webrtc', v)} disabled={disabled} />
      <Switch label={t('updates.enableProtocol', { protocol: 'RTMP' })} checked={config.rtmp ?? false} onChange={(v) => handleChange('rtmp', v)} disabled={disabled} />

      <div className="col-span-1 md:col-span-2 pt-4 pb-2 mb-2 border-b border-[var(--border)] text-xs text-[var(--text-dim)] uppercase tracking-wider font-semibold">
        {t('updates.systemLogging')}
      </div>

      <Select label={t('updates.logLevel')} value={config.logLevel ?? 'info'} onChange={(v) => handleChange('logLevel', v)} options={logLevelOptions} disabled={disabled} />
      <Input label={t('updates.readTimeout')} value={config.readTimeout ?? ''} onChange={(v) => handleChange('readTimeout', v)} disabled={disabled} placeholder="10s" />
      <Input label={t('updates.writeTimeout')} value={config.writeTimeout ?? ''} onChange={(v) => handleChange('writeTimeout', v)} disabled={disabled} placeholder="10s" />
    </div>
  )
}

export function Updates() {
  const { t } = useTranslation()
  // Read by the load effect: a change of language must not reload the page's drafts.
  const tRef = useRef(t)
  tRef.current = t
  const { isAdmin } = usePermissions()
  const canAdmin = isAdmin
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  
  const [activeSection, setActiveSection] = useState<ConfigSection>('defaults')
  const [viewMode, setViewMode] = useState<'form' | 'json'>('form')

  const [health, setHealth] = useState<{ status?: string; version?: string } | null>(null)

  const [globalCfg, setGlobalCfg] = useState<Jsonish | null>(null)
  const [globalDraft, setGlobalDraft] = useState('')
  const [globalSaving, setGlobalSaving] = useState(false)

  const [pdCfg, setPdCfg] = useState<Jsonish | null>(null)
  const [pdDraft, setPdDraft] = useState('')
  const [pdSaving, setPdSaving] = useState(false)

  const [paths, setPaths] = useState<any[]>([])
  const [pathsLoading, setPathsLoading] = useState(false)
  // Two paths (main + sub) per camera: a 40-camera site lists 80+.
  const pathsPager = useClientPager(paths)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    let mounted = true
    ;(async () => {
      try {
        setLoading(true)
        setError(null)
        const [h, g, pd, pl] = await Promise.allSettled([
          apiService.getHealth(),
          apiService.mtxGlobalGet(),
          apiService.mtxPathdefaultsGet(),
          apiService.mtxPathsList(),
        ])
        if (!mounted) return
        if (h.status === 'fulfilled') setHealth(h.value.data)
        if (g.status === 'fulfilled') {
          const details = g.value.data?.details ?? g.value.data
          setGlobalCfg(details)
          try { setGlobalDraft(JSON.stringify(details, null, 2)) } catch { setGlobalDraft('') }
        }
        if (pd.status === 'fulfilled') {
          const details = pd.value.data?.details ?? pd.value.data
          setPdCfg(details)
          try { setPdDraft(JSON.stringify(details, null, 2)) } catch { setPdDraft('') }
        }
        if (pl.status === 'fulfilled') {
          const details = pl.value.data?.details ?? pl.value.data
          const items = Array.isArray(details?.items) ? details.items : []
          setPaths(items)
        }
      } catch (e: any) {
        setError(e?.data?.detail || e?.message || tRef.current('updates.failedLoad'))
      } finally {
        setLoading(false)
      }
    })()
    return () => {
      mounted = false
    }
  }, [])

  const globalValid = useMemo(() => {
    try { JSON.parse(globalDraft || '{}'); return true } catch { return false }
  }, [globalDraft])
  const pdValid = useMemo(() => {
    try { JSON.parse(pdDraft || '{}'); return true } catch { return false }
  }, [pdDraft])

  // Sync draft back to object for Form view
  const currentGlobalObj = useMemo(() => {
     try { return JSON.parse(globalDraft || '{}') } catch { return globalCfg || {} }
  }, [globalDraft, globalCfg])

  const currentPdObj = useMemo(() => {
     try { return JSON.parse(pdDraft || '{}') } catch { return pdCfg || {} }
  }, [pdDraft, pdCfg])

  const pathDefaultsDurationErrors = useMemo(() => ({
    recordSegmentDuration: durationFieldError('recordSegmentDuration', currentPdObj.recordSegmentDuration, t),
    recordPartDuration: durationFieldError('recordPartDuration', currentPdObj.recordPartDuration, t),
    sourceOnDemandStartTimeout: durationFieldError('sourceOnDemandStartTimeout', currentPdObj.sourceOnDemandStartTimeout, t),
    sourceOnDemandCloseAfter: durationFieldError('sourceOnDemandCloseAfter', currentPdObj.sourceOnDemandCloseAfter, t),
  }), [currentPdObj, t])
  const pathDefaultsDurationsValid = Object.values(pathDefaultsDurationErrors).every((error) => !error)


  async function saveGlobal() {
    try {
      setGlobalSaving(true)
      const payload = JSON.parse(globalDraft || '{}')
      const res = await apiService.mtxGlobalPatch(payload)
      const details = res.data?.details ?? res.data
      setGlobalCfg(details)
      setNotice(t('updates.globalSaved'))
      setTimeout(() => setNotice(null), 3000)
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('updates.failedSaveGlobal'))
    } finally { setGlobalSaving(false) }
  }

  async function savePathDefaults() {
    try {
      setPdSaving(true)
      const payload = JSON.parse(pdDraft || '{}')
      const res = await apiService.mtxPathdefaultsPatch(payload)
      const details = res.data?.details ?? res.data
      setPdCfg(details)
      setNotice(t('updates.pathDefaultsSaved'))
      setTimeout(() => setNotice(null), 3000)
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('updates.failedSavePathDefaults'))
    } finally { setPdSaving(false) }
  }

  // Handle Form Updates
  const handleGlobalFormChange = (newCfg: any) => {
    setGlobalDraft(JSON.stringify(newCfg, null, 2))
  }
  const handlePdFormChange = (newCfg: any) => {
    setPdDraft(JSON.stringify(newCfg, null, 2))
  }

  async function refreshPaths() {
    try {
      setPathsLoading(true)
      const res = await apiService.mtxPathsList()
      const details = res.data?.details ?? res.data
      const items = Array.isArray(details?.items) ? details.items : []
      setPaths(items)
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('updates.failedLoadPaths'))
    } finally { setPathsLoading(false) }
  }

  async function toggleRecording(cameraId: number, enabled: boolean) {
    try {
      if (enabled) await apiService.mtxEnableRecording(cameraId)
      else await apiService.mtxDisableRecording(cameraId)
      await refreshPaths()
      setNotice(t(enabled ? 'updates.recordingEnabledFor' : 'updates.recordingDisabledFor', { id: cameraId }))
      setTimeout(() => setNotice(null), 3000)
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('updates.failedToggleRecording'))
    }
  }

  return (
    <div className="space-y-4 pb-10">
      {/* The header spans the page like every other; the body keeps its
          centred reading width. */}
      <PageHeader
        title={t('updates.title')}
        description={
          <>
            {t('updates.description')}
            <span className="block text-xs mt-1">
              {rich(t('updates.movedHint'), { link: c => <Link to="/settings/media-source/media-server-manager" className="text-[var(--accent)] hover:underline">{c}</Link> })}
            </span>
          </>
        }
        actions={
          <div className="text-xs text-[var(--text-dim)] bg-white/5 px-3 py-1.5 rounded-full border border-white/10 flex items-center gap-2">
            <span className={`w-2 h-2 rounded-full ${health ? 'bg-[var(--ok)]' : 'bg-[var(--warn)]'}`}></span>
            {health?.version ? t('updates.serverVersion', { version: health.version }) : t('updates.connecting')}
          </div>
        }
      />
      <div className="space-y-6 max-w-5xl mx-auto">

      {!canAdmin && (
        <div className="p-3 bg-[color-mix(in_oklab,var(--warn)_14%,transparent)] border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] text-[var(--warn)] text-sm flex items-center gap-2">
           <AlertTriangle size={16} />
          {t('updates.readOnly')}
        </div>
      )}

      {notice && (
        <div className="p-3 bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] border border-[color-mix(in_oklab,var(--ok)_45%,var(--border))] text-[var(--ok)] text-sm flex items-center gap-2 animate-pulse">
           <Check size={16} />
          {notice}
        </div>
      )}
      {error && (
        <div className="p-3 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm flex items-center gap-2">
           <X size={16} />
          {error}
        </div>
      )}

      {/* Control Bar */}
      <div className="flex items-center gap-4 bg-[var(--panel-2)] p-4 border border-[var(--border)] shadow-sm flex-wrap">
        <div className="flex-1 min-w-0 sm:min-w-[200px]">
        <label className="text-xs font-semibold text-[var(--text-dim)] uppercase tracking-wider mb-1 block">{t('updates.section')}</label>
        <div className="relative">
          <select 
            className="w-full bg-[var(--bg)] border border-[var(--border)] py-2 pl-3 text-sm focus:outline-none focus:ring-2 focus:ring-[color-mix(in_oklab,var(--accent)_45%,var(--border))]"
            value={activeSection}
            onChange={(e) => setActiveSection(e.target.value as ConfigSection)}
          >
            <option value="defaults">{t('updates.defaults')}</option>
            <option value="global">{t('updates.global')}</option>
            <option value="streams">{t('updates.streams')}</option>
          </select>
        </div>
        </div>

        {activeSection !== 'streams' && (
             <div className="w-full sm:w-auto sm:min-w-[150px]">
                <label className="text-xs font-semibold text-[var(--text-dim)] uppercase tracking-wider mb-1 block">{t('updates.editMode')}</label>
                 <div className="flex bg-[var(--bg)] p-1 border border-[var(--border)]">
                    <button 
                        className={`flex-1 flex items-center justify-center py-1 px-3 text-xs  transition-colors ${viewMode === 'form' ? 'bg-[var(--panel-2)] text-[var(--text)] shadow-sm' : 'text-[var(--text-dim)] hover:text-[var(--text)]'}`}
                        onClick={() => setViewMode('form')}
                    >
                        <Settings size={12} className="mr-1" /> {t('updates.easy')}
                    </button>
                    <button 
                        className={`flex-1 flex items-center justify-center py-1 px-3 text-xs  transition-colors ${viewMode === 'json' ? 'bg-[var(--panel-2)] text-[var(--text)] shadow-sm' : 'text-[var(--text-dim)] hover:text-[var(--text)]'}`}
                        onClick={() => setViewMode('json')}
                    >
                         <FileText size={12} className="mr-1" /> {t('updates.json')}
                    </button>
                 </div>
             </div>
        )}
      </div>

      <div className="min-h-[400px]">
        {/* Global config */}
        {activeSection === 'global' && (
          <div className="card p-4 sm:p-6 animate-in fade-in slide-in-from-bottom-2 duration-300">
            <div className="flex flex-wrap items-center justify-between gap-3 mb-6 pb-4 border-b border-[var(--border)]">
              <div>
                <h2 className="text-lg font-medium">{t('updates.globalTitle')}</h2>
                <p className="text-xs text-[var(--text-dim)]">{t('updates.globalHint')}</p>
              </div>
              <div className="flex items-center gap-3">
                <button
                  className="btn bg-[var(--bg)] hover:bg-[var(--panel-2)] border border-[var(--border)]"
                  onClick={() => setGlobalDraft(JSON.stringify(globalCfg ?? {}, null, 2))}
                  disabled={loading}
                ><RotateCcw size={14} className="mr-2" /> {t('updates.revert')}</button>
                <button
                  className="btn btn-primary min-w-[100px]"
                  disabled={!canAdmin || !globalValid || globalSaving}
                  onClick={saveGlobal}
                >{globalSaving ? t('common.saving') : t('updates.save')}</button>
              </div>
            </div>
            
            {viewMode === 'form' ? (
                 <GlobalForm config={currentGlobalObj} onChange={handleGlobalFormChange} disabled={loading || !canAdmin} />
            ) : (
                <>
                    <TextAreaJson value={globalDraft} onChange={setGlobalDraft} disabled={loading || !canAdmin} />
                    {!globalValid && <div className="mt-2 text-xs text-[var(--danger)] font-medium">{t('updates.invalidJson')}</div>}
                </>
            )}
            
            <div className="mt-6 text-xs text-[var(--text-dim)] bg-[var(--bg)] p-3 border border-[var(--border)]">
              <span className="font-semibold text-[var(--warn)] mr-1">{t('updates.noteLabel')}</span> 
              {t('updates.restartNote')}
            </div>
          </div>
        )}

        {/* Path defaults */}
        {activeSection === 'defaults' && (
          <div className="card p-4 sm:p-6 animate-in fade-in slide-in-from-bottom-2 duration-300">
             <div className="flex flex-wrap items-center justify-between gap-3 mb-6 pb-4 border-b border-[var(--border)]">
              <div>
                <h2 className="text-lg font-medium">{t('updates.pathTitle')}</h2>
                <p className="text-xs text-[var(--text-dim)]">{t('updates.pathHint')}</p>
              </div>
              <div className="flex items-center gap-3">
                <button
                  className="btn bg-[var(--bg)] hover:bg-[var(--panel-2)] border border-[var(--border)]"
                  onClick={() => setPdDraft(JSON.stringify(pdCfg ?? {}, null, 2))}
                  disabled={loading}
                ><RotateCcw size={14} className="mr-2" /> {t('updates.revert')}</button>
                <button
                  className="btn btn-primary min-w-[100px]"
                  disabled={!canAdmin || !pdValid || !pathDefaultsDurationsValid || pdSaving}
                  onClick={savePathDefaults}
                >{pdSaving ? t('common.saving') : t('updates.save')}</button>
              </div>
            </div>

            {viewMode === 'form' ? (
                <PathDefaultsForm config={currentPdObj} onChange={handlePdFormChange} disabled={loading || !canAdmin} durationErrors={pathDefaultsDurationErrors} />
            ) : (
                <>
                    <TextAreaJson value={pdDraft} onChange={setPdDraft} disabled={loading || !canAdmin} />
                    {!pdValid && <div className="mt-2 text-xs text-[var(--danger)] font-medium">{t('updates.invalidJson')}</div>}
                    {Object.values(pathDefaultsDurationErrors).filter(Boolean).map((message) => (
                      <div key={message} role="alert" className="mt-2 text-xs text-[var(--danger)] font-medium">{message}</div>
                    ))}
                </>
            )}
             <div className="mt-6 text-xs text-[var(--text-dim)] bg-[var(--bg)] p-3 border border-[var(--border)]">
              <span className="font-semibold text-[var(--accent)] mr-1">{t('updates.infoLabel')}</span> 
              {t('updates.recordingInfo')}
            </div>
          </div>
        )}

        {/* Active paths */}
        {activeSection === 'streams' && (
          <div className="card p-0 overflow-hidden animate-in fade-in slide-in-from-bottom-2 duration-300">
            <div className="flex flex-wrap items-center justify-between gap-3 p-4 border-b border-[var(--border)] bg-[var(--bg-sub)]">
              <div>
                <h2 className="text-lg font-medium">{t('updates.activeTitle')}</h2>
                <p className="text-xs text-[var(--text-dim)]">{t('updates.activeHint')}</p>
              </div>
              <button 
                className="btn bg-white/5 hover:bg-white/10 border border-white/10" 
                onClick={refreshPaths} 
                disabled={pathsLoading}
              >
                <RotateCcw className={`w-3.5 h-3.5 mr-2 ${pathsLoading ? 'animate-spin' : ''}`} />
                {pathsLoading ? t('updates.refreshing') : t('updates.refresh')}
              </button>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-[var(--text-dim)] bg-[var(--bg)] border-b border-[var(--border)]">
                    <th className="py-3 pl-4 pr-2 font-medium">{t('updates.pathName')}</th>
                    <th className="py-3 px-2 font-medium">{t('updates.activeReaders')}</th>
                    <th className="py-3 px-2 font-medium">{t('updates.recordingStatus')}</th>
                    <th className="py-3 px-2 font-medium text-right pr-4">{t('updates.actions')}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border)]/50">
                  {paths.length === 0 && (
                    <tr><td className="py-8 text-center text-[var(--text-dim)]" colSpan={4}>{t('updates.noStreams')}</td></tr>
                  )}
                  {pathsPager.slice.map((p: any) => {
                    const name = p?.name || p?.path || '-'
                    const conf = p?.conf || {}
                    const readers = (p?.readers && Array.isArray(p.readers) ? p.readers.length : (p?.readers ?? 0)) as number
                    const rec = !!conf.record
                    // try extract camera id from name: prefix like cam-<id> or <prefix>-<id>
                    let camId: number | null = null
                    const m = String(name).match(/-(\d+)$/)
                    if (m) camId = Number(m[1])
                    return (
                      <tr key={name} className="hover:bg-[var(--panel-2)] transition-colors">
                        <td className="py-3 pl-4 pr-2 font-mono text-xs text-[var(--accent)]">{name}</td>
                        <td className="py-3 px-2">
                          <span className="inline-flex items-center px-2 py-0.5 text-xs font-medium bg-[color-mix(in_oklab,var(--accent)_14%,transparent)] text-[var(--accent)] border border-[color-mix(in_oklab,var(--accent)_45%,var(--border))]">
                            {t('updates.clients', { count: readers })}
                          </span>
                        </td>
                        <td className="py-3 px-2">
                           <span className={`inline-flex items-center px-2 py-0.5  text-xs font-medium border ${rec ? 'bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)] border-[color-mix(in_oklab,var(--ok)_45%,var(--border))]' : 'bg-[var(--badge-neutral-bg)] text-[var(--text-dim)] border-[var(--border)]'}`}>
                            {rec ? `● ${t('updates.recording')}` : `○ ${t('updates.idle')}`}
                          </span>
                        </td>
                        <td className="py-3 px-2 text-right pr-4">
                          {camId ? (
                            <button 
                              className={`btn text-xs py-1 px-3 ${rec ? 'bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] text-[var(--danger)] hover:bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border-[color-mix(in_oklab,var(--danger)_45%,var(--border))]' : 'bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)] hover:bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] border-[color-mix(in_oklab,var(--ok)_45%,var(--border))]'}`} 
                              disabled={!canAdmin} 
                              onClick={() => toggleRecording(camId!, !rec)}
                            >
                              {rec ? t('updates.stopRecording') : t('updates.startRecording')}
                            </button>
                          ) : (
                            <span className="text-[var(--text-dim)] text-xs italic">{t('updates.systemPath')}</span>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
            {paths.length > 0 && <Pagination {...pathsPager.props} className="border-t border-[var(--border)]" />}
          </div>
        )}
      </div>
      </div>
    </div>
  )
}
