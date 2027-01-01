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

import { useEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { apiService } from '../lib/apiService'
import { useSystemAlerts, type SystemAlertEvent } from '../hooks/useCameraStatus'
import { useTranslation, useDateFormat, type DateFormatters } from '../i18n'
import { Alarms } from './Alarms'
import { PageHeader } from '../components/ui'
import { Tabs } from '../components/ui/Tabs'
import { Pagination } from '../components/ui/Pagination'
import { useClientPager } from '../hooks/useClientPager'
import { extractApiError } from '../lib/apiError'
import { usePermissions } from '../hooks/usePermissions'

type EveAlert = any

function useQuery() {
  const { search } = useLocation()
  return useMemo(() => new URLSearchParams(search), [search])
}

export function AlertsIncidents() {
  const query = useQuery()
  const navigate = useNavigate()
  const { t } = useTranslation()
  // The intrusion-detection tab needs network.view (RBAC P3).
  const { hasPermission } = usePermissions()
  const canSeeNetwork = hasPermission('network.view')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [items, setItems] = useState<EveAlert[]>([])

  // 'network' (Suricata IDS, the original view — default so existing deep
  // links keep working) or 'system' (host/recording alerts).
  const raw = query.get('source')
  // Alarms is the default view — operational alarms are what most
  // operators mean by "alerts"; the IDS and system streams keep their
  // tabs.
  const source: 'alarms' | 'network' | 'system' =
    raw === 'system' ? 'system' : raw === 'network' && canSeeNetwork ? 'network' : 'alarms'
  const onlyAlerts = query.get('only_alerts') === '1' || query.get('only_alerts') === 'true'
  const severity = query.get('severity') // Suricata: 1=high, 2=med, 3=low
  const category = query.get('category')

  useEffect(() => {
    if (source !== 'network') return
    let cancelled = false
    async function load() {
      setLoading(true)
      setError(null)
      try {
        const { data } = await apiService.getSuricataEveLogs({ limit: 5000, only_alerts: true })
        const all = (data?.items || []) as EveAlert[]
        let filtered = all
        if (onlyAlerts) {
          filtered = filtered.filter((e: any) => e?.event_type === 'alert')
        }
        if (severity) {
          filtered = filtered.filter((e: any) => String(e?.alert?.severity) === String(severity))
        }
        if (category) {
          filtered = filtered.filter((e: any) => (e?.alert?.category || '').toLowerCase() === String(category).toLowerCase())
        }
        // sort by timestamp desc if present
        filtered = filtered.slice().sort((a: any, b: any) => {
          const ta = a?.timestamp ? Date.parse(String(a.timestamp).replace('+0000', '+00:00').replace('Z', '+00:00')) : 0
          const tb = b?.timestamp ? Date.parse(String(b.timestamp).replace('+0000', '+00:00').replace('Z', '+00:00')) : 0
          return tb - ta
        })
        if (!cancelled && filtered.length > 0) {
          setItems(filtered)
          setLoading(false)
          return
        }
        // Fallback to fast.log if eve alerts empty
        const fast = await apiService.getSuricataFastLogs({ limit: 5000 })
        const mapped = (fast?.data?.items || []).map((it: any) => ({
          timestamp: it?.timestamp || it?.ts || '',
          alert: {
            severity: it?.priority,
            category: it?.classification,
            signature: it?.signature,
          },
          src_ip: it?.src_ip,
          src_port: it?.src_port,
          dest_ip: it?.dst_ip,
          dest_port: it?.dst_port,
          event_type: 'alert',
        }))
        let f = mapped as any[]
        if (severity) f = f.filter((e: any) => String(e?.alert?.severity) === String(severity))
        if (category) f = f.filter((e: any) => (e?.alert?.category || '').toLowerCase() === String(category).toLowerCase())
        f = f.slice().sort((a: any, b: any) => Date.parse(a.timestamp || '0') - Date.parse(b.timestamp || '0')).reverse()
        if (!cancelled) setItems(f)
      } catch (e: any) {
        if (!cancelled) setError(extractApiError(e, t('alerts.failedLoad')))
      } finally {
        if (!cancelled) setLoading(false)
      }
    }
    load()
    return () => { cancelled = true }
  }, [source, onlyAlerts, severity, category])

  const setParam = (key: string, value: string | null) => {
    const p = new URLSearchParams(query as any)
    if (value === null) p.delete(key)
    else p.set(key, value)
    navigate({ search: p.toString() })
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title={t('alerts.title')}
        actions={
          <>
            {loading && <span className="text-xs text-[var(--text-dim)]">{t('alerts.loading')}</span>}
            {error && <span className="text-xs text-[var(--danger)]">{error}</span>}
          </>
        }
        tabs={
          // The source is a query parameter (?source=), so links from the
          // dashboard and the bell land on the right tab; Alarms is the
          // default and needs no parameter.
          <Tabs
            tabs={[
              { key: 'alarms', label: t('alerts.alarms') },
              ...(canSeeNetwork ? [{ key: 'network', label: t('alerts.network') }] : []),
              { key: 'system', label: t('alerts.system') },
            ]}
            active={source}
            onChange={(key) => setParam('source', key === 'alarms' ? null : key)}
          />
        }
      />

      {source === 'alarms' ? (
        <Alarms embedded />
      ) : source === 'system' ? (
        <SystemAlertsView />
      ) : (
      <>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="text-[var(--text-dim)]">{t('alerts.filters')}:</span>
        <button
          className={`px-2 py-1  border ${onlyAlerts ? 'bg-[var(--panel-2)] border-[var(--border)]' : 'border-[var(--border)]'}`}
          onClick={() => setParam('only_alerts', onlyAlerts ? null : '1')}
        >
          {t('alerts.onlyAlerts')}
        </button>
        <button
          className={`px-2 py-1  border ${severity === '1' ? 'bg-[var(--panel-2)] border-[var(--border)]' : 'border-[var(--border)]'}`}
          onClick={() => setParam('severity', severity === '1' ? null : '1')}
        >
          {t('alerts.high')}
        </button>
        <button
          className={`px-2 py-1  border ${severity === '2' ? 'bg-[var(--panel-2)] border-[var(--border)]' : 'border-[var(--border)]'}`}
          onClick={() => setParam('severity', severity === '2' ? null : '2')}
        >
          {t('alerts.medium')}
        </button>
        <button
          className={`px-2 py-1  border ${severity === '3' ? 'bg-[var(--panel-2)] border-[var(--border)]' : 'border-[var(--border)]'}`}
          onClick={() => setParam('severity', severity === '3' ? null : '3')}
        >
          {t('alerts.low')}
        </button>
        {category && (
          <button
            className="px-2 py-1 border border-[var(--border)]"
            onClick={() => setParam('category', null)}
          >
            {t('alerts.category')}: {category} ×
          </button>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 text-xs text-[var(--text-dim)]">
        <span>{t('alerts.showing', { count: items.length, suffix: items.length === 1 ? '' : 's' })}</span>
        {/* i18n-ignore: the filters are shown as the query parameters they are */}
        {(severity || category) && <span>{t('alertsIncidents.activeFilters', { filters: `${severity ? `severity=${severity}` : ''} ${category ? `category=${category}` : ''}` })}</span>}
      </div>

      {/* Keyed on the filters so a new filter starts back on page 1. */}
      <AlertTable
        key={`${onlyAlerts}|${severity ?? ''}|${category ?? ''}`}
        items={items}
        loading={loading}
        onCategoryClick={(c) => setParam('category', c)}
      />
      </>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- system view

type SystemEventRow = {
  id: string
  event_type: string
  event_state: string | null
  severity: string
  description: string | null
  camera_id: number | null
  camera_name: string | null
  occurred_at: string | null
}

const SEVERITY_LABEL: Record<string, { textKey: string; className: string }> = {
  critical: { textKey: 'alertsIncidents.severity.critical', className: 'text-[var(--danger)]' },
  warning: { textKey: 'alertsIncidents.severity.warning', className: 'text-[var(--warn)]' },
  info: { textKey: 'alertsIncidents.severity.info', className: 'text-[var(--text-dim)]' },
}

function humanAlertType(t: string): string {
  return t.replace(/_/g, ' ')
}

/**
 * Host + recording alert history (disk pressure, purge outcomes, CPU/RAM,
 * recording stalls) from /system/events, with live rows prepended from the
 * shared events socket. Low-volume — a plain table, no virtualization.
 */
function SystemAlertsView() {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const [rows, setRows] = useState<SystemEventRow[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const { recentAlerts } = useSystemAlerts()
  // Live alerts that arrived after the history load (the load already
  // contains everything persisted before it).
  const loadedAtRef = useRef<string>(new Date().toISOString())

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    apiService.getSystemEvents({ limit: 500 })
      .then(({ data }) => {
        if (cancelled) return
        loadedAtRef.current = new Date().toISOString()
        setRows((data?.events || []) as SystemEventRow[])
        setError(null)
      })
      .catch((e: any) => { if (!cancelled) setError(extractApiError(e, t('alerts.failedLoad'))) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [])

  const liveRows: SystemEventRow[] = useMemo(() =>
    recentAlerts
      .filter((a: SystemAlertEvent) => a.received_at > loadedAtRef.current)
      .map((a: SystemAlertEvent) => ({
        id: a.id,
        event_type: a.alert_type,
        event_state: a.state,
        severity: a.state === 'inactive' ? 'info' : a.severity,
        description: a.description,
        camera_id: a.camera_id ?? null,
        camera_name: a.camera_name ?? null,
        occurred_at: a.received_at,
      })),
    [recentAlerts])

  const all = useMemo(() => [...liveRows, ...rows], [liveRows, rows])
  // Up to 500 rows of history: page them so the page stays short.
  const pager = useClientPager(all, 50)

  return (
    <div className="space-y-2">
      <div className="text-xs text-[var(--text-dim)]">
        {loading ? t('alerts.loading') : error ? <span className="text-[var(--danger)]">{error}</span> : t('alerts.showingSystem', { count: all.length, suffix: all.length === 1 ? '' : 's' })}
      </div>
      <div className="overflow-x-auto border border-[var(--border)] bg-[var(--panel-2)]">
        <table className="w-full text-xs min-w-[760px]">
          <thead>
            <tr className="text-left text-[var(--text-dim)] bg-[var(--bg-2)] border-b border-[var(--border)]">
              <th className="p-2 font-medium">{t('alerts.time')}</th>
              <th className="p-2 font-medium">{t('alerts.severity')}</th>
              <th className="p-2 font-medium">{t('alerts.type')}</th>
              <th className="p-2 font-medium">{t('alerts.message')}</th>
              <th className="p-2 font-medium">{t('alerts.camera')}</th>
            </tr>
          </thead>
          <tbody>
            {all.length === 0 && !loading ? (
              <tr><td colSpan={5} className="text-center text-[var(--text-dim)] py-6">{t('alerts.noSystemAlerts')}</td></tr>
            ) : pager.slice.map((r, i) => {
              const sev = SEVERITY_LABEL[r.severity] || SEVERITY_LABEL.info
              return (
                <tr key={r.id} className={i % 2 === 0 ? 'bg-[var(--bg-2)]' : 'bg-[var(--panel)]'}>
                  <td className="p-2 whitespace-nowrap">{r.occurred_at ? fmt.dateTime(r.occurred_at) : '—'}</td>
                  <td className={`p-2 ${sev.className}`}>{t(sev.textKey)}</td>
                  <td className="p-2 whitespace-nowrap capitalize">
                    {humanAlertType(r.event_type)}
                    {r.event_state ? <span className="text-[var(--text-dim)]"> · {r.event_state === 'active' ? t('alertsIncidents.raised') : t('alertsIncidents.resolved')}</span> : null}
                  </td>
                  <td className="p-2">{r.description || '—'}</td>
                  <td className="p-2 whitespace-nowrap">{r.camera_name || (r.camera_id != null ? t('common.cameraN', { id: r.camera_id }) : '—')}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {all.length > 0 && (
        <Pagination {...pager.props} pageSizeOptions={[25, 50, 100]} label={t('pager.events')} />
      )}
    </div>
  )
}

// Up to 5000 Suricata rows: render one page at a time rather than all.
const GRID_COLS = 'grid grid-cols-[170px_90px_200px_minmax(240px,1fr)_160px_160px]'

function AlertTable({ items, loading, onCategoryClick }: { items: EveAlert[]; loading: boolean; onCategoryClick: (category: string) => void }) {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const pager = useClientPager(items, 50)

  return (
    <div className="space-y-2">
    <div className="overflow-x-auto border border-[var(--border)] bg-[var(--panel-2)]">
      <div className="min-w-[1020px] text-xs">
        <div className={`${GRID_COLS} bg-[var(--bg-2)] text-[var(--text-dim)] border-b border-[var(--border)]`}>
          <div className="p-2 font-medium">{t('alerts.time')}</div>
          <div className="p-2 font-medium">{t('alerts.severity')}</div>
          <div className="p-2 font-medium">{t('alerts.category')}</div>
          <div className="p-2 font-medium">{t('alerts.signature')}</div>
          <div className="p-2 font-medium">{t('alerts.sourceName')}</div>
          <div className="p-2 font-medium">{t('alerts.destination')}</div>
        </div>
        {items.length === 0 && !loading ? (
          <div className="text-center text-[var(--text-dim)] py-6">{t('alerts.noFilteredAlerts')}</div>
        ) : (
          pager.slice.map((e: any, i: number) => (
                <div
                  key={`${pager.props.page}-${i}`}
                  className={`${GRID_COLS} ${i % 2 === 0 ? 'bg-[var(--bg-2)]' : 'bg-[var(--panel)]'}`}
                >
                  <div className="p-2 whitespace-nowrap truncate">{e?.timestamp ? fmt.dateTime(String(e.timestamp).replace('+0000', '+00:00')) : '-'}</div>
                  <div className="p-2">
                    {typeof e?.alert?.severity !== 'undefined' ? (
                      e.alert.severity === 1 ? t('alerts.high') : e.alert.severity === 2 ? t('alerts.medium') : e.alert.severity === 3 ? t('alerts.low') : String(e.alert.severity)
                    ) : '-'}
                  </div>
                  <div className="p-2 truncate" title={e?.alert?.category || ''}>
                    <button
                      className="underline hover:opacity-80"
                      onClick={() => e?.alert?.category && onCategoryClick(e.alert.category)}
                    >
                      {e?.alert?.category || '-'}
                    </button>
                  </div>
                  <div className="p-2 truncate" title={e?.alert?.signature || ''}>{e?.alert?.signature || '-'}</div>
                  <div className="p-2 truncate" title={`${e?.src_ip || ''}${e?.src_port ? ':' + e.src_port : ''}`}>{e?.src_ip}{e?.src_port ? `:${e.src_port}` : ''}</div>
                  <div className="p-2 truncate" title={`${e?.dest_ip || e?.dst_ip || ''}${e?.dest_port ? ':' + e.dest_port : (e?.dst_port ? ':' + e.dst_port : '')}`}>{e?.dest_ip || e?.dst_ip}{e?.dest_port ? `:${e.dest_port}` : (e?.dst_port ? `:${e.dst_port}` : '')}</div>
                </div>
          ))
        )}
      </div>
    </div>
    {items.length > 0 && (
      <Pagination {...pager.props} pageSizeOptions={[25, 50, 100]} label={t('pager.alerts')} />
    )}
    </div>
  )
}
