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

import React, { useEffect, useState } from 'react'
import { apiService } from '../lib/apiService'
import { usePermissions } from '../hooks/usePermissions'
import { useSnackbar } from '../components/Snackbar'
import { Modal } from '../components/Modal'
import { Plus, Trash, Settings, Activity, CheckCircle, AlertCircle, Play, Plug } from 'lucide-react'
import { useTranslation, type Translate } from '../i18n'
import { useConfirm } from '../components/ui/ConfirmDialog'
import { PageHeader } from '../components/ui'

type IntegrationType = 'webhook' | 'slack' | 'teams' | 'email' | 'mqtt' | 's3' | 'syslog' | 'prometheus' | 'home_assistant' | 'telegram'

const INTEGRATION_TYPES: { value: IntegrationType; labelKey: string }[] = [
  { value: 'webhook', labelKey: 'integrations.type.webhook' },
  { value: 'slack', labelKey: 'integrations.type.slack' },
  { value: 'teams', labelKey: 'integrations.type.teams' },
  { value: 'email', labelKey: 'integrations.type.email' },
  { value: 'mqtt', labelKey: 'integrations.type.mqtt' },
  { value: 's3', labelKey: 'integrations.type.s3' },
  { value: 'syslog', labelKey: 'integrations.type.syslog' },
  { value: 'prometheus', labelKey: 'integrations.type.prometheus' },
  { value: 'home_assistant', labelKey: 'integrations.type.homeAssistant' },
  { value: 'telegram', labelKey: 'integrations.type.telegram' },
]

/** A random signing secret: 32 bytes from the browser's CSPRNG, base64url. */
function generateSigningSecret(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(32))
  return 'whsec_' + btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

export function Integrations() {
  const { t } = useTranslation()
  const confirm = useConfirm()
  // Changing integrations needs integrations.manage (RBAC P3); an MQTT one
  // acting as another user's API token stays theirs or a superuser's.
  const canAdmin = usePermissions().hasPermission('integrations.manage')
  const { showSuccess, showError } = useSnackbar()
  const [integrations, setIntegrations] = useState<any[]>([])
  const [loading, setLoading] = useState(false)
  const [testingId, setTestingId] = useState<number | null>(null)

  // Modal State
  const [showModal, setShowModal] = useState(false)
  const [editingId, setEditingId] = useState<number | null>(null)

  // Form State
  const [name, setName] = useState('')
  const [type, setType] = useState<IntegrationType>('webhook')
  const [enabled, setEnabled] = useState(true)
  const [config, setConfig] = useState<any>({})
  // API tokens an MQTT integration can act as (Home Assistant discovery).
  const [tokens, setTokens] = useState<any[]>([])

  const fetchIntegrations = async () => {
    try {
      setLoading(true)
      const { data } = await apiService.getIntegrations()
      // API returns snake_case, but JS prefers it too usually if API does.
      // Based on schema, pydantic models return snake_case.
      setIntegrations(data || [])
    } catch (e: any) {
      console.error(e)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    fetchIntegrations()
    apiService.listApiTokens()
      .then(({ data }: any) => setTokens(
        // Address-limited tokens can't be bound: MQTT commands come from the broker.
        (data?.tokens || []).filter((tk: any) => !tk.revoked_at && !tk.allowed_cidrs?.length)))
      .catch(() => setTokens([]))
  }, [])

  const resetForm = () => {
    setName('')
    setType('webhook')
    setEnabled(true)
    setConfig({})
    setEditingId(null)
  }

  const openCreate = () => {
    resetForm()
    setShowModal(true)
  }

  const openEdit = (integration: any) => {
    setEditingId(integration.id)
    setName(integration.name)
    setType(integration.type)
    setEnabled(integration.enabled)
    setConfig(integration.config || {})
    setShowModal(true)
  }

  const handleDelete = async (id: number) => {
    if (!(await confirm({ title: t('integrations.confirmDelete'), danger: true }))) return
    try {
      await apiService.deleteIntegration(id)
      showSuccess(t('integrations.deleted'))
      fetchIntegrations()
    } catch (e: any) {
      showError(e.response?.data?.detail || t('integrations.failedDelete'))
    }
  }

  const handleTest = async (id: number) => {
    try {
      setTestingId(id)
      const { data } = await apiService.testIntegration(id)
      showSuccess(data.message || t('integrations.testOk'))
    } catch (e: any) {
      showError(e.response?.data?.detail || t('integrations.testFailed'))
    } finally {
      setTestingId(null)
    }
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    try {
      setLoading(true)
      const payload = {
        name,
        type,
        enabled,
        config
      }

      if (editingId) {
        await apiService.updateIntegration(editingId, payload)
        showSuccess(t('integrations.updated'))
      } else {
        await apiService.createIntegration(payload)
        showSuccess(t('integrations.created'))
      }
      setShowModal(false)
      fetchIntegrations()
    } catch (e: any) {
      showError(e.response?.data?.detail || t('integrations.failedSave'))
    } finally {
      setLoading(false)
    }
  }

  // Define dynamic form fields based on type
  const renderConfigFields = () => {
    switch (type) {
      case 'webhook':
        return (
          <>
            <Field label={t('integrations.targetUrl')}>
              <input className="input" value={config.url || ''} onChange={e => setConfig({...config, url: e.target.value})} placeholder="https://api.example.com/hook" required />
            </Field>
            <Field label={t('integrations.secretToken')}>
              <input className="input" value={config.secret || ''} onChange={e => setConfig({...config, secret: e.target.value})} placeholder="x-auth-token" /* i18n-ignore */ />
            </Field>
            <Field label={t('integrations.signingSecret')}>
              <div className="flex gap-2">
                <input type="password" className="input flex-1" value={config.webhook_secret || ''} onChange={e => setConfig({...config, webhook_secret: e.target.value})} placeholder={t('integrations.signingSecretPlaceholder')} autoComplete="off" />
                <button type="button" className="btn" onClick={() => setConfig({...config, webhook_secret: generateSigningSecret()})}>{t('integrations.generate')}</button>
              </div>
            </Field>
            <p className="text-xs text-[var(--text-dim)]">
              {t('integrations.signingSecretHelp')}
            </p>
            <Field label={t('common.events')}>
              <EventsMatrix value={config.events || {}} onChange={v => setConfig({...config, events: v})} />
            </Field>
          </>
        )
      case 'home_assistant':
        return (
          <>
            <Field label={t('integrations.haUrl')}>
              <input className="input" value={config.url || ''} onChange={e => setConfig({...config, url: e.target.value})} placeholder="http://homeassistant.local:8123" required />
            </Field>
            <Field label={t('integrations.haToken')}>
              <input type="password" className="input" value={config.token || ''} onChange={e => setConfig({...config, token: e.target.value})} placeholder={t('integrations.haTokenPlaceholder')} required />
            </Field>
            <p className="text-xs text-[var(--text-dim)]">
              {t('integrations.haHelp')}
            </p>
          </>
        )
      case 'telegram':
        return (
          <>
            <Field label={t('integrations.botToken')}>
              <input type="password" className="input" value={config.token || ''} onChange={e => setConfig({...config, token: e.target.value})} placeholder={t('integrations.botTokenPlaceholder')} required />
            </Field>
            <Field label={t('integrations.chatId')}>
              <input className="input" value={config.chat_id || ''} onChange={e => setConfig({...config, chat_id: e.target.value})} placeholder={t('integrations.chatIdPlaceholder')} required />
            </Field>
            <p className="text-xs text-[var(--text-dim)]">
              {t('integrations.telegramHelp')}
            </p>
            <label className="flex items-center gap-2">
              <input type="checkbox" className="accent-[var(--accent)]" checked={!!config.approvals} onChange={e => setConfig({...config, approvals: e.target.checked})} />
              {t('integrations.telegramApprovals')}
            </label>
            {config.approvals && (
              <Field label={t('integrations.telegramApprovers')}>
                <textarea className="input" rows={3} value={typeof config.approvers === 'string' ? config.approvers : Object.entries(config.approvers || {}).map(([k, v]) => `${k} = ${v}`).join('\n')} onChange={e => setConfig({...config, approvers: e.target.value})} placeholder={'123456789 = guard1' /* i18n-ignore */} />
              </Field>
            )}
          </>
        )
      case 'slack':
        return (
          <>
            <Field label={t('integrations.webhookUrl')}>
              <input className="input" value={config.webhook_url || ''} onChange={e => setConfig({...config, webhook_url: e.target.value})} placeholder="https://hooks.slack.com/services/..." required />
            </Field>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              <Field label={t('integrations.channel')}>
                <input className="input" value={config.channel || ''} onChange={e => setConfig({...config, channel: e.target.value})} placeholder="#alerts" />
              </Field>
              <Field label={t('integrations.mention')}>
                <input className="input" value={config.mention || ''} onChange={e => setConfig({...config, mention: e.target.value})} placeholder={t('integrations.mentionPlaceholder')} />
              </Field>
            </div>
            <Field label={t('common.events')}>
              <EventsMatrix value={config.events || {}} onChange={v => setConfig({...config, events: v})} />
            </Field>
          </>
        )
      case 'teams':
        return (
          <>
            <Field label={t('integrations.webhookUrl')}>
              <input className="input" value={config.webhook_url || ''} onChange={e => setConfig({...config, webhook_url: e.target.value})} placeholder="https://outlook.office.com/webhook/..." required />
            </Field>
            <Field label={t('common.events')}>
              <EventsMatrix value={config.events || {}} onChange={v => setConfig({...config, events: v})} />
            </Field>
          </>
        )
      case 'email':
        return (
          <div className="space-y-3">
             <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <Field label={t('integrations.smtpHost')}>
                  <input className="input" value={config.smtp_host || ''} onChange={e => setConfig({...config, smtp_host: e.target.value})} placeholder="smtp.gmail.com" required />
                </Field>
                <Field label={t('integrations.port')}>
                  <input type="number" className="input" value={config.smtp_port || 587} onChange={e => setConfig({...config, smtp_port: parseInt(e.target.value)})} />
                </Field>
                <Field label={t('common.username')}>
                  <input className="input" value={config.username || ''} onChange={e => setConfig({...config, username: e.target.value})} />
                </Field>
                <Field label={t('common.password')}>
                  <input type="password" className="input" value={config.password || ''} onChange={e => setConfig({...config, password: e.target.value})} />
                </Field>
             </div>
             <label className="flex items-center gap-2">
               <input type="checkbox" className="accent-[var(--accent)]" checked={config.use_tls !== false} onChange={e => setConfig({...config, use_tls: e.target.checked})} />
               {t('integrations.useTls')}
             </label>
             <Field label={t('integrations.fromAddress')}>
               <input className="input" value={config.from_addr || ''} onChange={e => setConfig({...config, from_addr: e.target.value})} placeholder="nvr@example.com" /* i18n-ignore */ required />
             </Field>
             <Field label={t('integrations.recipients')}>
               <input className="input" value={config.to_addrs || ''} onChange={e => setConfig({...config, to_addrs: e.target.value})} placeholder="admin@example.com, security@example.com" /* i18n-ignore */ required />
             </Field>
          </div>
        )
      case 'mqtt':
        return (
          <div className="space-y-3">
            <Field label={t('integrations.brokerUrl')}>
              <input className="input" value={config.broker_url || ''} onChange={e => setConfig({...config, broker_url: e.target.value})} placeholder="mqtt://localhost:1883" /* i18n-ignore */ required />
            </Field>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <Field label={t('common.username')}>
                <input className="input" value={config.username || ''} onChange={e => setConfig({...config, username: e.target.value})} />
              </Field>
              <Field label={t('common.password')}>
                 <input type="password" className="input" value={config.password || ''} onChange={e => setConfig({...config, password: e.target.value})} />
              </Field>
            </div>
            <Field label={t('integrations.topicPrefix')}>
              <input className="input" value={config.topic_prefix || 'opennvr'} onChange={e => setConfig({...config, topic_prefix: e.target.value})} />
            </Field>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={config.ha_discovery !== false}
                onChange={e => setConfig({...config, ha_discovery: e.target.checked})} />
              {t('integrations.haDiscovery')}
            </label>
            {config.ha_discovery !== false && (
              <>
                <Field label={t('integrations.actAsToken')}>
                  <select className="input" value={config.api_token_id ?? ''} required
                    onChange={e => setConfig({...config, api_token_id: e.target.value ? Number(e.target.value) : undefined})}>
                    <option value="">{t('integrations.chooseToken')}</option>
                    {tokens.map(tk => <option key={tk.id} value={tk.id}>{tk.name} ({tk.prefix})</option>)}
                  </select>
                  <p className="text-xs text-[var(--text-dim)] mt-1">
                    {t('integrations.actAsTokenHelp')}
                  </p>
                </Field>
                <Field label={t('integrations.discoveryPrefix')}>
                  <input className="input" value={config.discovery_prefix || 'homeassistant'} onChange={e => setConfig({...config, discovery_prefix: e.target.value})} />
                </Field>
                <p className="text-xs text-[var(--text-dim)]">
                  {t('integrations.discoveryWarning')}
                </p>
              </>
            )}
            <Field label={t('common.events')}>
              <EventsMatrix value={config.events || {}} onChange={v => setConfig({...config, events: v})} />
            </Field>
          </div>
        )
       case 's3':
        return (
          <div className="space-y-3">
             <Field label={t('integrations.endpoint')}>
                <input className="input" value={config.endpoint || ''} onChange={e => setConfig({...config, endpoint: e.target.value})} placeholder="https://s3.amazonaws.com" required />
             </Field>
             <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
               <Field label={t('integrations.accessKey')}>
                 <input className="input" value={config.access_key || ''} onChange={e => setConfig({...config, access_key: e.target.value})} required />
               </Field>
               <Field label={t('integrations.secretKey')}>
                 <input type="password" className="input" value={config.secret_key || ''} onChange={e => setConfig({...config, secret_key: e.target.value})} required />
               </Field>
               <Field label={t('integrations.bucketName')}>
                 <input className="input" value={config.bucket || ''} onChange={e => setConfig({...config, bucket: e.target.value})} required />
               </Field>
               <Field label={t('integrations.region')}>
                 <input className="input" value={config.region || 'auto'} onChange={e => setConfig({...config, region: e.target.value})} />
               </Field>
             </div>
             <label className="flex items-center gap-2">
               <input type="checkbox" className="accent-[var(--accent)]" checked={!!config.upload_recordings} onChange={e => setConfig({...config, upload_recordings: e.target.checked})} />
               {t('integrations.uploadRecordings')}
             </label>
             <label className="flex items-center gap-2">
               <input type="checkbox" className="accent-[var(--accent)]" checked={!!config.upload_snapshots} onChange={e => setConfig({...config, upload_snapshots: e.target.checked})} />
               {t('integrations.uploadSnapshots')}
             </label>
          </div>
        )
      default:
        return <div className="text-[var(--text-dim)] italic p-2">{t('integrations.noConfig')}</div>
    }
  }

  return (
    <div className="space-y-4 animate-in fade-in duration-300">
      <PageHeader
        title={<span className="flex items-center gap-2"><Plug /> {t('integrations.title')}</span>}
        description={t('integrations.description')}
        actions={canAdmin && (
          <button className="btn btn-primary flex items-center gap-2" onClick={openCreate}>
            <Plus size={16} /> {t('integrations.add')}
          </button>
        )}
      />

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
        {integrations.map((item) => (
           <div key={item.id} className="card relative group hover:border-[var(--accent)] transition-colors">
              <div className="flex items-start justify-between mb-2">
                 <div className="flex min-w-0 items-center gap-2">
                    <StatusIcon enabled={item.enabled} />
                    <span className="font-medium text-lg truncate" title={item.name}>{item.name}</span>
                 </div>
                 <div className="flex shrink-0 items-center gap-1 transition-opacity md:opacity-0 md:group-hover:opacity-100 md:group-focus-within:opacity-100">
                    {canAdmin && (
                       <>
                         <button className="p-1.5 hover:bg-[var(--panel-2)]" onClick={() => handleTest(item.id)} title={t('integrations.testConnection')} disabled={testingId === item.id}>
                           {testingId === item.id ? <Activity size={16} className="animate-pulse" /> : <Play size={16} />}
                         </button>
                         <button className="p-1.5 hover:bg-[var(--panel-2)]" onClick={() => openEdit(item)} title={t('integrations.configure')}>
                           <Settings size={16} />
                         </button>
                         <button className="p-1.5 hover:bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] text-[var(--danger)]" onClick={() => handleDelete(item.id)} title={t('integrations.delete')}>
                           <Trash size={16} />
                         </button>
                       </>
                    )}
                 </div>
              </div>
              <div className="text-sm text-[var(--text-dim)] capitalize mb-4">
                 {(key => key ? t(key) : item.type)(INTEGRATION_TYPES.find(it => it.value === item.type)?.labelKey)}
              </div>
              {/* Mini status indicator configuration summary */}
              <div className="text-xs text-[var(--text-dim)] bg-[var(--bg)] p-2 truncate font-mono h-8 flex items-center">
                {getSummary(item, t)}
              </div>
           </div>
        ))}
        
        {integrations.length === 0 && !loading && (
           <div className="col-span-full py-12 text-center border-2 border-dashed border-[var(--border)] text-[var(--text-dim)]">
             <div className="flex justify-center mb-2"><Plug size={32} /></div>
             <p>{t('integrations.empty')}</p>
             {canAdmin && <button className="text-[var(--accent)] hover:underline mt-2" onClick={openCreate}>{t('integrations.addFirst')}</button>}
           </div>
        )}
      </div>

      {/* Configuration Modal */}
      {showModal && (
        <Modal open={showModal} title={editingId ? t('integrations.edit') : t('integrations.add')} onClose={() => setShowModal(false)}>
           <form onSubmit={handleSubmit} className="space-y-4">
              <Field label={t('integrations.typeLabel')}>
                 <select className="input" value={type} onChange={e => {setType(e.target.value as IntegrationType); setConfig({})}} disabled={!!editingId} >
                    {INTEGRATION_TYPES.map(it => (
                      <option key={it.value} value={it.value}>{t(it.labelKey)}</option>
                    ))}
                 </select>
              </Field>
              
              <Field label={t('common.name')}>
                 <input className="input" value={name} onChange={e => setName(e.target.value)} placeholder={t('integrations.namePlaceholder')} required />
              </Field>
              
              <div className="p-4 bg-[var(--bg)] border border-[var(--border)] max-h-[50vh] overflow-y-auto">
                 {renderConfigFields()}
              </div>
              
              <label className="flex items-center gap-2">
                 <input type="checkbox" className="accent-[var(--accent)]" checked={enabled} onChange={e => setEnabled(e.target.checked)} />
                 <span className={enabled ? 'text-[var(--ok)]' : 'text-[var(--text-dim)]'}>{enabled ? t('integrations.enabled') : t('integrations.disabled')}</span>
              </label>

              <div className="flex justify-end gap-2 mt-6">
                <button type="button" className="btn" onClick={() => setShowModal(false)}>{t('integrations.cancel')}</button>
                <button type="submit" className="btn btn-primary" disabled={loading}>
                  {loading ? t('integrations.saving') : (editingId ? t('integrations.save') : t('integrations.create'))}
                </button>
              </div>
           </form>
        </Modal>
      )}
    </div>
  )
}

function StatusIcon({ enabled }: { enabled: boolean }) {
  return enabled ? 
    <CheckCircle size={18} className="text-[var(--ok)]" /> : 
    <AlertCircle size={18} className="text-[var(--text-dim)]" />
}

function Field({ label, children }: { label: string, children: React.ReactNode }) {
  return (
    <label className="block mb-3">
      <div className="text-sm font-medium mb-1 text-[var(--text-dim)]">{label}</div>
      {children}
    </label>
  )
}

// Helper for generating readable summary for the card
function getSummary(item: any, t: Translate) {
  const c = item.config
  switch (item.type) {
    case 'webhook': return c.url
    case 'slack': return c.webhook_url ? '.../' + c.webhook_url.split('/').slice(-2).join('/') : ''
    case 'teams': return c.webhook_url ? '.../' + c.webhook_url.split('/').slice(-1)[0].substring(0, 10) + '...' : ''
    case 'email': return c.smtp_host ? `${c.username}@${c.smtp_host}` : ''
    case 'mqtt': return `${c.broker_url} (${c.topic_prefix})`
    case 's3': return `s3://${c.bucket}`
    case 'home_assistant': return c.url
    case 'telegram': return c.chat_id ? t('integrations.chatSummary', { id: c.chat_id }) : ''
    default: return item.type
  }
}

function EventsMatrix({ value, onChange }: { value: any, onChange: (v: any) => void }) {
  const events = [
    'camera.online', 'camera.offline', 
    'motion.detected', 'object.detected',
    'recording.started', 'incident.created'
  ]
  return (
    <div className="grid grid-cols-2 gap-2 text-xs">
      {events.map(evt => (
        <label key={evt} className="flex items-center gap-2 cursor-pointer hover:bg-[var(--panel-2)] p-1 select-none">
          <input type="checkbox" className="accent-[var(--accent)]" checked={!!value[evt]} onChange={e => onChange({...value, [evt]: e.target.checked})} />
          {evt}
        </label>
      ))}
    </div>
  )
}
