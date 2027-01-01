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

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { Search } from 'lucide-react'
import { apiService } from '../lib/apiService'
import { useSystemAlerts, type SystemAlertEvent } from '../hooks/useCameraStatus'
import { useTranslation, useDateFormat, type DateFormatters } from '../i18n'
import { Alarms } from './Alarms'
import { PageHeader } from '../components/ui'
import { Tabs } from '../components/ui/Tabs'
import { SegmentedControl, type SegmentOption } from '../components/ui/SegmentedControl'
import {
  NO_FILTERS, anyFilter, cameraLabel, filterChoices, filterSystemAlerts, humanAlertType, titleAlertType,
  type SystemAlertFilters, type SystemStatus,
} from '../lib/systemAlertFilter'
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

const SYSTEM_SEVERITIES = ['critical', 'warning', 'info'] as const

const selectClass = 'w-36 border border-[var(--border)] bg-[var(--bg-2)] px-1.5 py-1 text-xs text-[var(--text)]'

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

  // The same filter row as the Alarms tab, plus a text search. Applied in
  // the browser to the rows already loaded (system alerts are written
  // only when something changes, so this is a short list): no extra
  // request, nothing added on the server.
  const [filters, setFilters] = useState<SystemAlertFilters>(NO_FILTERS)
  const set = <K extends keyof SystemAlertFilters>(key: K, value: SystemAlertFilters[K]) =>
    setFilters((f) => ({ ...f, [key]: value }))
  // A camera with no name is "Camera 7" in the reader's language: in the
  // column, in the dropdown and for the search alike.
  const cameraN = useCallback((id: number) => t('common.cameraN', { id }), [t])
  const { types, cameras } = useMemo(() => filterChoices(all, cameraN), [all, cameraN])
  const shown = useMemo(() => filterSystemAlerts(all, filters, cameraN), [all, filters, cameraN])
  const filtered = anyFilter(filters)

  // Up to 500 rows of history: page them so the page stays short.
  const pager = useClientPager(shown, 50)
  // A new filter starts back on page 1.
  const resetPage = pager.reset
  useEffect(() => { resetPage() }, [filters]) // eslint-disable-line react-hooks/exhaustive-deps

  // The table takes the room left on screen and scrolls inside itself, so
  // the page has no scrollbar of its own and the filters and the pager
  // stay in view. Measured on load and on every window resize.
  const boxRef = useRef<HTMLDivElement>(null)
  const pagerRef = useRef<HTMLDivElement>(null)
  const [boxHeight, setBoxHeight] = useState<number | null>(null)
  const hasPager = shown.length > 0
  useLayoutEffect(() => {
    const fit = () => {
      const box = boxRef.current
      if (!box) return
      const top = box.getBoundingClientRect().top + window.scrollY
      // Below the table: the gap and the pager, then the page's bottom
      // padding (1 rem) and its border.
      const below = (pagerRef.current ? pagerRef.current.offsetHeight + 8 : 0) + 16 + 2
      setBoxHeight(Math.max(200, Math.floor(window.innerHeight - top - below)))
    }
    fit()
    window.addEventListener('resize', fit)
    return () => window.removeEventListener('resize', fit)
  }, [hasPager, loading, error])

  const statusOptions: SegmentOption<SystemStatus>[] = [
    { value: 'all', label: t('alerts.all') },
    { value: 'active', label: t('alerts.raised') },
    { value: 'resolved', label: t('alerts.resolved') },
  ]
  const severityOptions: SegmentOption<string | null>[] = [
    { value: null, label: t('alerts.all') },
    ...SYSTEM_SEVERITIES.map((s) => ({ value: s, label: t(SEVERITY_LABEL[s].textKey) })),
  ]

  return (
    <div className="space-y-2">
      {/* One line on a normal screen; wraps only when the window is narrow. */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <div className="relative flex-1 min-w-[9rem] max-w-[15rem]">
          <Search size={13} className="absolute left-2 top-1/2 -translate-y-1/2 text-[var(--text-dim)] pointer-events-none" />
          <input
            type="search"
            value={filters.search}
            onChange={(e) => set('search', e.target.value)}
            placeholder={t('alerts.searchSystem')}
            aria-label={t('alerts.searchSystem')}
            className="w-full pl-7 pr-2 py-1 text-xs border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)] focus:border-[var(--accent)] focus:outline-none"
          />
        </div>
        <SegmentedControl label={t('alerts.status')} showLabel options={statusOptions} value={filters.status} onChange={(v) => set('status', v)} />
        <SegmentedControl label={t('alerts.severity')} showLabel options={severityOptions} value={filters.severity} onChange={(v) => set('severity', v)} />
        {types.length > 0 && (
          <label className="flex items-center gap-1.5 text-xs text-[var(--text-dim)]">
            {t('alerts.type')}
            <select value={filters.type ?? ''} onChange={(e) => set('type', e.target.value || null)}
              aria-label={t('alerts.filterType')} className={selectClass}>
              <option value="">{t('alerts.allTypes')}</option>
              {types.map((v) => <option key={v} value={v}>{titleAlertType(v)}</option>)}
            </select>
          </label>
        )}
        {cameras.length > 0 && (
          <label className="flex items-center gap-1.5 text-xs text-[var(--text-dim)]">
            {t('alerts.camera')}
            <select value={filters.camera ?? ''} onChange={(e) => set('camera', e.target.value || null)}
              aria-label={t('alerts.filterCamera')} className={selectClass}>
              <option value="">{t('alerts.allCameras')}</option>
              {cameras.map((v) => <option key={v} value={v}>{v}</option>)}
            </select>
          </label>
        )}
        <div className="ml-auto flex items-center gap-3 whitespace-nowrap text-xs text-[var(--text-dim)]">
          {loading ? t('alerts.loading') : error ? <span className="text-[var(--danger)]">{error}</span> : t('alerts.showingSystem', { count: shown.length, suffix: shown.length === 1 ? '' : 's' })}
          {filtered && (
            <button type="button" className="underline hover:opacity-80" onClick={() => setFilters(NO_FILTERS)}>{t('events.clearFilters')}</button>
          )}
        </div>
      </div>
      {/* Scrolls inside its own box with the header pinned, so the filters
          and the pager stay on screen. */}
      <div ref={boxRef} style={{ maxHeight: boxHeight ?? '60vh' }}
        className="overflow-auto border border-[var(--border)] bg-[var(--panel-2)]">
        <table className="w-full text-xs leading-snug min-w-[760px]">
          <thead className="sticky top-0 z-10">
            <tr className="text-left text-[var(--text-dim)] bg-[var(--bg-2)] border-b border-[var(--border)]">
              <th className="px-2 py-1.5 font-medium">{t('alerts.time')}</th>
              <th className="px-2 py-1.5 font-medium">{t('alerts.severity')}</th>
              <th className="px-2 py-1.5 font-medium">{t('alerts.type')}</th>
              <th className="px-2 py-1.5 font-medium">{t('alerts.message')}</th>
              <th className="px-2 py-1.5 font-medium">{t('alerts.camera')}</th>
            </tr>
          </thead>
          <tbody>
            {shown.length === 0 && !loading ? (
              <tr><td colSpan={5} className="text-center text-[var(--text-dim)] py-6">{all.length > 0 ? t('alerts.noSystemMatch') : t('alerts.noSystemAlerts')}</td></tr>
            ) : pager.slice.map((r, i) => {
              const sev = SEVERITY_LABEL[r.severity] || SEVERITY_LABEL.info
              return (
                <tr key={r.id} className={i % 2 === 0 ? 'bg-[var(--bg-2)]' : 'bg-[var(--panel)]'}>
                  <td className="px-2 py-1 whitespace-nowrap">{r.occurred_at ? fmt.dateTime(r.occurred_at) : '—'}</td>
                  <td className={`px-2 py-1 ${sev.className}`}>{t(sev.textKey)}</td>
                  <td className="px-2 py-1 whitespace-nowrap capitalize">
                    {humanAlertType(r.event_type)}
                    {r.event_state ? <span className="text-[var(--text-dim)]"> · {r.event_state === 'active' ? t('alertsIncidents.raised') : t('alertsIncidents.resolved')}</span> : null}
                  </td>
                  <td className="px-2 py-1">{r.description || '—'}</td>
                  <td className="px-2 py-1 whitespace-nowrap">{cameraLabel(r, cameraN) || '—'}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {hasPager && (
        <div ref={pagerRef}>
          <Pagination {...pager.props} pageSizeOptions={[25, 50, 100]} label={t('pager.events')} />
        </div>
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
