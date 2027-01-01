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
import { apiService } from '../lib/apiService'
import { useAuth } from '../auth/AuthContext'
import { usePermissions } from '../hooks/usePermissions'
import { rich, useTranslation, useDateFormat } from '../i18n'
import { extractApiError } from '../lib/apiError'
import { detectionLabel } from '../lib/detectionLabels'
import { useConfirm } from '../components/ui/ConfirmDialog'
import { Modal } from '../components/Modal'
import { PageHeader } from '../components/ui'
import { Pagination } from '../components/ui/Pagination'
import { useClientPager } from '../hooks/useClientPager'

type DetectionResult = {
  id: number
  model_id: number
  model_name?: string
  camera_id?: number
  camera_name?: string
  task: string
  label?: string
  confidence?: number
  bbox_x?: number
  bbox_y?: number
  bbox_width?: number
  bbox_height?: number
  count?: number
  caption?: string
  latency_ms?: number
  annotated_image_uri?: string
  executed_at?: string
  created_at: string
}

type AIModel = {
  id: number
  name: string
  task: string
}

type Camera = {
  id: number
  name: string
  ip_address?: string
  port?: number
  location?: string
  status?: string
  manufacturer?: string
  model?: string
  is_active?: boolean
}

type CameraStats = {
  camera_id: number
  camera_name: string
  total_detections: number
  latest_detection?: string
}

// Wire-shape of an inference_result event coming off the backend event bus.
// Mirror of the backend's inference_result payload — kept as a structural
// type (not a class) so a shape drift between frontend and backend surfaces
// as a TypeScript error rather than a silent runtime miss.
//
// model_id, task, and camera_id are optional on the wire (the backend could
// emit a malformed event), but the row-construction path treats missing
// model_id / task as "drop this event" rather than papering over with non-
// null assertions that would lie about the runtime type.
type WSInferenceEvent = {
  event_type: 'inference_result'
  camera_id?: number
  model_id?: number
  task?: string
  timestamp?: number
  payload?: {
    label?: string
    confidence?: number
    count?: number
    bbox?: number[]
    caption?: string
    description?: string
    latency_ms?: number
  }
}

export function AIDetectionResults() {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const fmt = useDateFormat()
  const { token } = useAuth()
  // Deleting follows the server's rule: results of cameras the account
  // manages (the bulk delete is scoped to those cameras server-side).
  const { canManageCamera, managesAnyCamera } = usePermissions()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [results, setResults] = useState<DetectionResult[]>([])
  const [models, setModels] = useState<AIModel[]>([])
  const [cameras, setCameras] = useState<Camera[]>([])
  const [selectedCameraId, setSelectedCameraId] = useState<number | null>(null)
  const [showCameraDialog, setShowCameraDialog] = useState(false)
  const [dialogCamera, setDialogCamera] = useState<Camera | null>(null)
  
  // Filters
  const [filters, setFilters] = useState({
    model_id: '',
    task: '',
    limit: 100,
  })

  // Buffer for events that arrive over WebSocket BEFORE the initial GET
  // history finishes loading. Without this, the GET response's setResults
  // would clobber any rows the WS handler appended during the race window.
  // Drained (newest-first) into results when loadResults() completes.
  const wsBufferRef = useRef<DetectionResult[]>([])
  const historyLoadedRef = useRef(false)

  // Monotonically-decreasing synthetic IDs for pushed-but-not-yet-persisted
  // rows. Real DB IDs are positive auto-increments; using negatives here
  // guarantees no collision with anything the server will hand back on a
  // manual Refresh, and a counter (vs. a timestamp) means two events in the
  // same millisecond can't collide either.
  const wsSeqRef = useRef(0)

  // Load models for filter
  useEffect(() => {
    loadModels()
    loadCameras()
  }, [])

  // Load results
  useEffect(() => {
    loadResults()
  }, [filters, selectedCameraId])

  // Live push: subscribe to the backend event bus over WebSocket so detections
  // appear the instant the backend produces them, with zero polling. The
  // socket reconnects automatically if it drops, with exponential backoff so
  // a long backend outage doesn't drown the network in retries. Initial
  // history still comes from the one-time GET above; events that arrive
  // during the GET window are buffered and drained when the GET resolves
  // (see loadResults + wsBufferRef) so the GET's setResults can't clobber
  // them.
  useEffect(() => {
    if (!token) return

    let ws: WebSocket | null = null
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null
    let closedByUnmount = false
    // Backoff state for reconnect: 1s, 2s, 4s, ..., capped at 60s. Reset to
    // 0 on successful onopen so the next disconnect starts fresh. Without
    // the cap, a 24h backend outage would mean ~28,800 wasted attempts.
    let reconnectAttempt = 0
    const reconnectDelayMs = () =>
      Math.min(60000, 1000 * Math.pow(2, reconnectAttempt))

    const scheduleReconnect = () => {
      if (closedByUnmount) return
      const delay = reconnectDelayMs()
      reconnectAttempt += 1
      reconnectTimer = setTimeout(connect, delay)
    }

    const connect = async () => {
      // Browsers can't set an Authorization header on a WebSocket handshake,
      // so mint a short-lived, single-use ticket over the authenticated REST
      // API and pass that instead of the long-lived JWT (which would leak into
      // access logs). A fresh ticket is fetched on every (re)connect.
      let ticket: string
      try {
        const res = await apiService.createEventsWsTicket()
        ticket = res.data.ticket
      } catch {
        scheduleReconnect()
        return
      }
      if (closedByUnmount) return

      const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
      const url = `${proto}://${window.location.host}/api/v1/events/ws?ticket=${encodeURIComponent(ticket)}`
      ws = new WebSocket(url)

      ws.onopen = () => {
        // Successful handshake — reset backoff for the next disconnect.
        reconnectAttempt = 0
      }

      ws.onmessage = (msg) => {
        let evt: WSInferenceEvent
        try { evt = JSON.parse(msg.data) as WSInferenceEvent } catch { return }
        if (evt.event_type !== 'inference_result') return

        // Drop events that lack the fields the table is keyed on. Without
        // this, the row construction below would non-null-assert undefined
        // into number/string and downstream rendering would crash on
        // ``.toString()`` etc. Matches the contract: a real detection
        // always names its model and task.
        if (evt.model_id == null || !evt.task) return

        const p = evt.payload ?? {}
        // Mirror the backend DB gate: skip zero-confidence "nothing detected"
        // heartbeats so only real detections land in the table.
        const hasDetection =
          (p.count != null && p.count > 0) ||
          (p.confidence != null && p.confidence > 0) ||
          !!p.label
        if (!hasDetection) return

        // Client-side filter to match the current view.
        if (selectedCameraId && evt.camera_id !== selectedCameraId) return
        if (filters.model_id && evt.model_id !== parseInt(filters.model_id)) return
        if (filters.task && evt.task !== filters.task) return

        const bbox = Array.isArray(p.bbox) ? p.bbox : []
        const ts = evt.timestamp || Date.now()
        // Synthetic id for a pushed row: a strictly-decreasing counter so
        // it can never collide with positive DB IDs, or with another pushed
        // row in the same millisecond. Replaced by the real DB id whenever
        // the operator hits Refresh and the GET returns this row.
        const syntheticId = -(++wsSeqRef.current)
        const row: DetectionResult = {
          id: syntheticId,
          model_id: evt.model_id,
          camera_id: evt.camera_id,
          task: evt.task,
          label: p.label,
          confidence: p.confidence,
          bbox_x: bbox[0],
          bbox_y: bbox[1],
          bbox_width: bbox[2],
          bbox_height: bbox[3],
          count: p.count,
          caption: p.caption || p.description,
          latency_ms: p.latency_ms,
          created_at: new Date(ts).toISOString(),
        }

        if (!historyLoadedRef.current) {
          // Initial GET hasn't resolved yet — buffer rather than setting
          // state so we don't get clobbered when loadResults() runs
          // setResults(res.data). The buffer drains in loadResults' finally.
          wsBufferRef.current.unshift(row)
          // Cap the buffer at filters.limit so a very long initial-GET
          // window can't grow it unboundedly.
          if (wsBufferRef.current.length > filters.limit) {
            wsBufferRef.current.length = filters.limit
          }
          return
        }
        setResults(prev => [row, ...prev].slice(0, filters.limit))
      }

      ws.onerror = () => {
        // Browsers emit onerror BEFORE onclose for handshake failures, but
        // some flaky network paths (proxy reset, captive portal interception)
        // can leave the socket in CLOSING without ever firing onclose. Force
        // a close so the reconnect path runs deterministically.
        try { ws?.close() } catch { /* already closing */ }
      }

      ws.onclose = () => {
        scheduleReconnect()
      }
    }

    connect()

    return () => {
      closedByUnmount = true
      if (reconnectTimer) clearTimeout(reconnectTimer)
      if (ws) ws.close()
    }
  }, [token, filters, selectedCameraId])

  async function loadModels() {
    try {
      const res = await apiService.getAIModels({ limit: 200 })
      setModels(res.data)
    } catch (e) {
      console.error('Failed to load models:', e)
    }
  }

  async function loadCameras() {
    try {
      const res = await apiService.getCameras()
      setCameras(res.data.cameras || res.data || [])
    } catch (e) {
      console.error('Failed to load cameras:', e)
    }
  }

  async function loadResults() {
    // Suspend the WS handler's setState while we're refetching history —
    // any events that arrive between now and the GET resolving land in
    // wsBufferRef and get drained back into results at the end so the GET
    // response can't clobber them.
    historyLoadedRef.current = false
    wsBufferRef.current = []
    let fetchedData: DetectionResult[] | null = null
    try {
      setLoading(true)
      setError(null)
      const params: any = { limit: filters.limit }
      if (filters.model_id) params.model_id = parseInt(filters.model_id)
      if (filters.task) params.task = filters.task
      if (selectedCameraId) params.camera_id = selectedCameraId

      const res = await apiService.getDetectionResults(params)
      fetchedData = res.data
    } catch (e: any) {
      setError(extractApiError(e, t('detection.failedLoad')))
    } finally {
      setLoading(false)
      // Drain any events that arrived during the fetch — done in finally so
      // a failed GET doesn't silently lose pushed events. Three cases:
      //   * GET succeeded: merge buffer (newest-first) into freshly-loaded
      //     history and replace results.
      //   * GET failed but events arrived: prepend the buffer to whatever
      //     was already in results so the operator at least sees the live
      //     activity, while the error banner explains why history is stale.
      //   * GET failed AND no events: leave results untouched; the catch
      //     block already surfaced the error.
      const buffered = wsBufferRef.current
      wsBufferRef.current = []
      if (fetchedData !== null) {
        setResults(buffered.length
          ? [...buffered, ...fetchedData].slice(0, filters.limit)
          : fetchedData
        )
      } else if (buffered.length > 0) {
        setResults(prev => [...buffered, ...prev].slice(0, filters.limit))
      }
      // Re-arm the WS handler's setState path. Any further events skip the
      // buffer and go straight into results via setResults.
      historyLoadedRef.current = true
    }
  }

  // Auto-dismiss notices
  useEffect(() => {
    if (notice) {
      const timer = setTimeout(() => setNotice(null), 5000)
      return () => clearTimeout(timer)
    }
  }, [notice])

  async function handleDelete(id: number) {
    if (!(await confirm({ title: t('aIDetectionResults.confirmDelete'), danger: true }))) return

    try {
      setLoading(true)
      setError(null)
      await apiService.deleteDetectionResult(id)
      setNotice(t('aIDetectionResults.deleted'))
      await loadResults()
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('aIDetectionResults.deleteFailed'))
    } finally {
      setLoading(false)
    }
  }

  async function handleDeleteOld(days: number) {
    if (!(await confirm({ title: t('aIDetectionResults.confirmDeleteOld', { days }), danger: true }))) return

    try {
      setLoading(true)
      setError(null)
      const res = await apiService.deleteOldDetectionResults(days)
      setNotice(res.data.message)
      await loadResults()
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('aIDetectionResults.deleteOldFailed'))
    } finally {
      setLoading(false)
    }
  }

  function formatConfidence(confidence?: number) {
    if (!confidence) return '-'
    const pct = (confidence * 100).toFixed(1)
    const colorClass = 
      confidence >= 0.8 ? 'text-[var(--ok)]' :
      confidence >= 0.6 ? 'text-[var(--warn)]' :
      'text-[var(--warn)]'
    return <span className={`font-medium ${colorClass}`}>{pct}%</span>
  }

  function formatBBox(result: DetectionResult) {
    if (!result.bbox_x || !result.bbox_y) return '-'
    return (
      <div className="text-xs font-mono">
        <div>X: {result.bbox_x}, Y: {result.bbox_y}</div>
        <div className="text-[var(--text-dim)]">
          {result.bbox_width} × {result.bbox_height}
        </div>
      </div>
    )
  }

  function getUniqueTask(results: DetectionResult[]) {
    return Array.from(new Set(results.map(r => r.task)))
  }

  function handleCameraClick(camera: Camera) {
    setDialogCamera(camera)
    setShowCameraDialog(true)
    setSelectedCameraId(camera.id)
  }

  // Calculate camera statistics
  const cameraStats = cameras.map(camera => {
    const cameraResults = results.filter(r => r.camera_id === camera.id)
    return {
      camera_id: camera.id,
      camera_name: camera.name,
      total_detections: cameraResults.length,
      latest_detection: cameraResults.length > 0 ? cameraResults[0]?.created_at : undefined
    }
  }).filter(stat => stat.total_detections > 0 || selectedCameraId === stat.camera_id)

  // Get filtered results for selected camera
  const filteredResults = selectedCameraId 
    ? results.filter(r => r.camera_id === selectedCameraId)
    : results

  // Up to 500 results, live rows prepended: page them so the window, not
  // a fixed-height inner box, scrolls and the sticky header stays put.
  const pager = useClientPager(filteredResults, 25)
  const toFirstPage = pager.props.onPageChange
  useEffect(() => { toFirstPage(1) }, [toFirstPage, filters.model_id, filters.task, filters.limit, selectedCameraId])

  return (
    <section className="space-y-4">
      <PageHeader
        title={
          <>
            {t('detection.title')}
            {selectedCameraId && (
              <span className="ml-2 text-sm text-[var(--text-dim)]">
                - {cameras.find(c => c.id === selectedCameraId)?.name}
              </span>
            )}
          </>
        }
        actions={
          <>
          <button
            onClick={() => loadResults()}
            className="px-3 py-1 bg-[var(--panel)] border border-[var(--border)] text-sm hover:bg-[var(--panel-2)]"
          >
            {t('detection.refresh')}
          </button>
          {managesAnyCamera && (
            <button
              onClick={() => handleDeleteOld(7)}
              className="px-3 py-1 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] hover:bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] text-sm"
            >
              {t('detection.deleteOld')}
            </button>
          )}
          </>
        }
      />

    {/* Results beside the camera list on desktop; stacked on a phone. */}
    <div className="flex flex-col lg:flex-row gap-4">
      {/* Main Content */}
      <div className="flex-1 min-w-0 flex flex-col">

      {/* Notifications */}
      {notice && (
        <div className="p-2 bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] border border-[color-mix(in_oklab,var(--ok)_45%,var(--border))] text-[var(--ok)] text-sm mb-4">
          {notice}
        </div>
      )}
      {error && (
        <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm mb-4">
          {error}
        </div>
      )}

      {/* Fixed Filters */}
      <div className="border border-[var(--border)] bg-[var(--panel-2)] p-3 mb-4">
        <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
          <div>
            <label className="block text-xs text-[var(--text-dim)] mb-1">{t('detection.filterModel')}</label>
            <select
              className="select w-full text-sm"
              value={filters.model_id}
              onChange={(e) => setFilters({ ...filters, model_id: e.target.value })}
            >
              <option value="">{t('detection.allModels')}</option>
              {models.map((model) => (
                <option key={model.id} value={model.id}>
                  {model.name}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-xs text-[var(--text-dim)] mb-1">{t('detection.filterTask')}</label>
            <select
              className="select w-full text-sm"
              value={filters.task}
              onChange={(e) => setFilters({ ...filters, task: e.target.value })}
            >
              <option value="">{t('detection.allTasks')}</option>
              {getUniqueTask(results).map((task) => (
                <option key={task} value={task}>
                  {task}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-xs text-[var(--text-dim)] mb-1">{t('detection.limit')}</label>
            <select
              className="select w-full text-sm"
              value={filters.limit}
              onChange={(e) => setFilters({ ...filters, limit: parseInt(e.target.value) })}
            >
              <option value="50">50</option>
              <option value="100">100</option>
              <option value="200">200</option>
              <option value="500">500</option>
            </select>
          </div>

          <div className="flex items-end">
            <button
              onClick={() => setFilters({ model_id: '', task: '', limit: 100 })}
              className="px-3 py-1 bg-[var(--panel)] border border-[var(--border)] text-sm hover:bg-[var(--panel-2)] w-full"
            >
              {t('detection.clear')}
            </button>
          </div>
        </div>
      </div>

      {/* Results Table */}
      <div className="border border-[var(--border)] bg-[var(--panel-2)]">
        <div className="p-3 border-b border-[var(--border)]">
          <h2 className="text-md font-medium">{t('detection.results')} ({filteredResults.length})</h2>
        </div>

        {loading ? (
          <div className="p-4 text-center text-sm text-[var(--text-dim)]">{t('detection.loading')}</div>
        ) : filteredResults.length === 0 ? (
          <div className="p-4 text-center text-sm text-[var(--text-dim)]">
            {t('detection.empty')}
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm min-w-[900px]">
              <thead className="bg-[var(--panel)] text-[var(--text-dim)]">
                <tr>
                  <th className="text-left p-3">ID</th>{/* i18n-ignore */}
                  <th className="text-left p-3">{t('detection.model')}</th>
                  <th className="text-left p-3">{t('detection.task')}</th>
                  <th className="text-left p-3">{t('detection.label')}</th>
                  <th className="text-left p-3">{t('detection.confidence')}</th>
                  <th className="text-left p-3">{t('aIDetectionResults.bbox')}</th>
                  <th className="text-left p-3">{t('aIDetectionResults.count')}</th>
                  <th className="text-left p-3">{t('detection.latency')}</th>
                  <th className="text-left p-3">{t('detection.timestamp')}</th>
                  <th className="text-center p-3">{t('detection.actions')}</th>
                </tr>
              </thead>
              <tbody>
                {pager.slice.map((result) => (
                  <tr
                    key={result.id}
                    className="border-t border-[var(--border)] hover:bg-[var(--panel)]/50"
                  >
                    <td className="p-3 font-mono text-xs text-[var(--text-dim)]">
                      #{result.id}
                    </td>
                    <td className="p-3">
                      <div className="text-xs">
                        <div className="font-medium">{result.model_name || t('aIDetectionResults.modelN', { id: result.model_id })}</div>
                        <div className="text-[var(--text-dim)]">{t('aIDetectionResults.camN', { id: result.camera_id || t('aIDetectionResults.notAvailable') })}</div>
                      </div>
                    </td>
                    <td className="p-3">
                      <span className="text-xs bg-[color-mix(in_oklab,var(--accent)_14%,transparent)] text-[var(--accent)] px-2 py-1">
                        {result.task}
                      </span>
                    </td>
                    <td className="p-3">
                      {result.label ? (
                        <span className="text-xs bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)] px-2 py-1">
                          {detectionLabel(t, result.label)}
                        </span>
                      ) : result.caption ? (
                        <div className="text-xs italic max-w-xs truncate" title={result.caption}>
                          {result.caption}
                        </div>
                      ) : (
                        <span className="text-[var(--text-dim)]">-</span>
                      )}
                    </td>
                    <td className="p-3">{formatConfidence(result.confidence)}</td>
                    <td className="p-3">{formatBBox(result)}</td>
                    <td className="p-3 text-center">
                      {result.count !== null && result.count !== undefined ? (
                        <span className="font-bold text-[var(--ok)]">{result.count}</span>
                      ) : (
                        <span className="text-[var(--text-dim)]">-</span>
                      )}
                    </td>
                    <td className="p-3">
                      {result.latency_ms ? (
                        <span className={`text-xs ${
                          result.latency_ms < 200 ? 'text-[var(--ok)]' :
                          result.latency_ms < 500 ? 'text-[var(--warn)]' :
                          'text-[var(--warn)]'
                        }`}>
                          {result.latency_ms}ms{/* i18n-ignore */}
                        </span>
                      ) : (
                        <span className="text-[var(--text-dim)]">-</span>
                      )}
                    </td>
                    <td className="p-3 text-xs text-[var(--text-dim)]">
                      {fmt.dateTime(result.created_at)}
                    </td>
                    <td className="p-3 text-center">
                      {canManageCamera(result.camera_id) && (
                        <button
                          onClick={() => handleDelete(result.id)}
                          className="px-2 py-1 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] hover:bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] text-xs"
                        >
                          {t('detection.delete')}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {!loading && filteredResults.length > 0 && (
          <Pagination {...pager.props} label={t('pager.results')} className="border-t border-[var(--border)]" />
        )}
      </div>
    </div>

    {/* Camera list: beside the results on desktop (scrolls on its own),
        below them on a phone. */}
    <aside className="w-full max-h-96 lg:w-80 lg:shrink-0 lg:self-start lg:max-h-[calc(100vh-12rem)] border border-[var(--border)] bg-[var(--panel-2)] overflow-auto">
      <div className="sticky top-0 bg-[var(--panel-2)] border-b border-[var(--border)] p-3 z-10">
        <h2 className="text-md font-medium mb-2">{t('detection.cameras')}</h2>
        <button
          onClick={() => setSelectedCameraId(null)}
          className={`w-full px-3 py-2 text-sm rounded border transition-colors ${
            selectedCameraId === null
              ? 'bg-[var(--accent)] border-[var(--accent)] text-white'
              : 'bg-[var(--panel)] border-[var(--border)] hover:bg-[var(--panel-2)]'
          }`}
        >
          <div className="flex items-center justify-between">
            <span>{t('detection.allCameras')}</span>
            <span className="text-xs opacity-75">{t('aIDetectionResults.resultsCount', { count: results.length })}</span>
          </div>
        </button>
      </div>

      <div className="p-3 space-y-2">
        {cameras.length === 0 ? (
          <div className="text-sm text-[var(--text-dim)] text-center py-4">
            {t('detection.noCameras')}
          </div>
        ) : (
          cameras.map((camera) => {
            const stats = cameraStats.find(s => s.camera_id === camera.id)
            const count = results.filter(r => r.camera_id === camera.id).length
            const isSelected = selectedCameraId === camera.id

            return (
              <button
                key={camera.id}
                onClick={() => handleCameraClick(camera)}
                className={`w-full text-left p-3 rounded border transition-colors ${
                  isSelected
                    ? 'bg-[var(--accent)]/20 border-[var(--accent)] hover:bg-[var(--accent)]/30'
                    : 'bg-[var(--panel)] border-[var(--border)] hover:bg-[var(--bg-2)]'
                }`}
              >
                <div className="flex items-start justify-between mb-1">
                  <div className="font-medium text-sm truncate flex-1">{camera.name}</div>
                  <span className={`ml-2 text-xs px-2 py-0.5 rounded ${
                    count > 0 ? 'bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)]' : 'bg-[var(--badge-neutral-bg)] text-[var(--text-dim)]'
                  }`}>
                    {count}
                  </span>
                </div>
                <div className="text-xs text-[var(--text-dim)]">
                  ID: {camera.id}{/* i18n-ignore */}
                </div>
                {stats?.latest_detection && (
                  <div className="text-[10px] text-[var(--text-dim)] mt-1">
                    {t('aIDetectionResults.latest', { time: fmt.time(stats.latest_detection, {}) })}
                  </div>
                )}
              </button>
            )
          })
        )}
      </div>
    </aside>

    {/* Camera Details Dialog */}
    {showCameraDialog && dialogCamera && (
      <Modal
        open
        title={t('aIDetectionResults.cameraDetails')}
        onClose={() => setShowCameraDialog(false)}
        widthClassName="w-[calc(100vw-2rem)] max-w-2xl"
        bodyClassName="p-0"
      >

          <div className="p-4 space-y-4 max-h-[70vh] overflow-auto">
            {/* Camera Info */}
            <div className="space-y-3">
              <h3 className="text-sm font-medium text-[var(--text-dim)] uppercase tracking-wide">{t('aIDetectionResults.cameraInformation')}</h3>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm">
                <div>
                  <div className="text-xs text-[var(--text-dim)] mb-1">{t('common.name')}</div>
                  <div className="font-medium">{dialogCamera.name}</div>
                </div>
                <div>
                  <div className="text-xs text-[var(--text-dim)] mb-1">ID</div>{/* i18n-ignore */}
                  <div className="font-mono text-xs">{dialogCamera.id}</div>
                </div>
                {dialogCamera.ip_address && (
                  <div>
                    <div className="text-xs text-[var(--text-dim)] mb-1">{t('aIDetectionResults.ipAddress')}</div>
                    <div className="font-mono text-xs">{dialogCamera.ip_address}:{dialogCamera.port || 554}</div>
                  </div>
                )}
                {dialogCamera.status && (
                  <div>
                    <div className="text-xs text-[var(--text-dim)] mb-1">{t('common.status')}</div>
                    <div>
                      <span className={`inline-block px-2 py-0.5 rounded text-xs ${
                        dialogCamera.status === 'active' || dialogCamera.status === 'provisioned' 
                          ? 'bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)]' 
                          : 'bg-[var(--badge-neutral-bg)] text-[var(--text-dim)]'
                      }`}>
                        {dialogCamera.status}
                      </span>
                    </div>
                  </div>
                )}
                {dialogCamera.manufacturer && (
                  <div>
                    <div className="text-xs text-[var(--text-dim)] mb-1">{t('aIDetectionResults.manufacturer')}</div>
                    <div>{dialogCamera.manufacturer}</div>
                  </div>
                )}
                {dialogCamera.model && (
                  <div>
                    <div className="text-xs text-[var(--text-dim)] mb-1">{t('detection.model')}</div>
                    <div>{dialogCamera.model}</div>
                  </div>
                )}
                {dialogCamera.location && (
                  <div>
                    <div className="text-xs text-[var(--text-dim)] mb-1">{t('common.location')}</div>
                    <div>{dialogCamera.location}</div>
                  </div>
                )}
                <div>
                  <div className="text-xs text-[var(--text-dim)] mb-1">{t('aIDetectionResults.active')}</div>
                  <div>{dialogCamera.is_active ? t('common.yes') : t('common.no')}</div>
                </div>
              </div>
            </div>

            {/* Detection Statistics */}
            <div className="space-y-3">
              <h3 className="text-sm font-medium text-[var(--text-dim)] uppercase tracking-wide">{t('aIDetectionResults.detectionStatistics')}</h3>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div className="bg-[var(--panel)] p-3 border border-[var(--border)]">
                  <div className="text-2xl font-bold text-[var(--ok)]">
                    {results.filter(r => r.camera_id === dialogCamera.id).length}
                  </div>
                  <div className="text-xs text-[var(--text-dim)] mt-1">{t('aIDetectionResults.totalDetections')}</div>
                </div>
                <div className="bg-[var(--panel)] p-3 border border-[var(--border)]">
                  <div className="text-2xl font-bold text-[var(--accent)]">
                    {new Set(results.filter(r => r.camera_id === dialogCamera.id).map(r => r.model_id)).size}
                  </div>
                  <div className="text-xs text-[var(--text-dim)] mt-1">{t('aIDetectionResults.modelsUsed')}</div>
                </div>
                <div className="bg-[var(--panel)] p-3 border border-[var(--border)]">
                  <div className="text-2xl font-bold text-[var(--accent)]">
                    {new Set(results.filter(r => r.camera_id === dialogCamera.id).map(r => r.task)).size}
                  </div>
                  <div className="text-xs text-[var(--text-dim)] mt-1">{t('aIDetectionResults.taskTypes')}</div>
                </div>
              </div>
            </div>

            {/* Models Running on Camera */}
            <div className="space-y-3">
              <h3 className="text-sm font-medium text-[var(--text-dim)] uppercase tracking-wide">{t('aIDetectionResults.modelsAndTasks')}</h3>
              <div className="space-y-2">
                {Array.from(new Set(results.filter(r => r.camera_id === dialogCamera.id).map(r => r.model_id))).map(modelId => {
                  const model = models.find(m => m.id === modelId)
                  const modelResults = results.filter(r => r.camera_id === dialogCamera.id && r.model_id === modelId)
                  const tasks = Array.from(new Set(modelResults.map(r => r.task)))
                  const avgLatency = modelResults.reduce((sum, r) => sum + (r.latency_ms || 0), 0) / modelResults.length

                  return (
                    <div key={modelId} className="bg-[var(--panel)] p-3 border border-[var(--border)]">
                      <div className="flex items-start justify-between mb-2">
                        <div>
                          <div className="font-medium text-sm">{model?.name || t('aIDetectionResults.modelN', { id: modelId })}</div>
                          <div className="flex flex-wrap gap-1 mt-1">
                            {tasks.map(task => (
                              <span key={task} className="text-xs bg-[color-mix(in_oklab,var(--accent)_14%,transparent)] text-[var(--accent)] px-2 py-0.5">
                                {task}
                              </span>
                            ))}
                          </div>
                        </div>
                        <span className="text-xs bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)] px-2 py-1">
                          {t('aIDetectionResults.detectionsCount', { count: modelResults.length })}
                        </span>
                      </div>
                      {avgLatency > 0 && (
                        <div className="text-xs text-[var(--text-dim)]">
                          {rich(t('aIDetectionResults.avgLatency'), {
                            v: () => (
                              <span className={avgLatency < 200 ? 'text-[var(--ok)]' : avgLatency < 500 ? 'text-[var(--warn)]' : 'text-[var(--warn)]'}>
                                {avgLatency.toFixed(0)}ms{/* i18n-ignore */}
                              </span>
                            ),
                          })}
                        </div>
                      )}
                    </div>
                  )
                })}
                {results.filter(r => r.camera_id === dialogCamera.id).length === 0 && (
                  <div className="text-sm text-[var(--text-dim)] text-center py-4">
                    {t('aIDetectionResults.noResultsForCamera')}
                  </div>
                )}
              </div>
            </div>

            {/* Recent Detections */}
            {results.filter(r => r.camera_id === dialogCamera.id).length > 0 && (
              <div className="space-y-3">
                <h3 className="text-sm font-medium text-[var(--text-dim)] uppercase tracking-wide">{t('aIDetectionResults.recentDetections')}</h3>
                <div className="space-y-2 max-h-48 overflow-auto">
                  {results.filter(r => r.camera_id === dialogCamera.id).slice(0, 5).map(result => (
                    <div key={result.id} className="bg-[var(--panel)] p-2 border border-[var(--border)] text-xs">
                      <div className="flex items-center justify-between mb-1">
                        <span className="font-medium">{result.model_name || t('aIDetectionResults.modelN', { id: result.model_id })}</span>
                        <span className="text-[var(--text-dim)]">{fmt.dateTime(result.created_at)}</span>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <span className="bg-[color-mix(in_oklab,var(--accent)_14%,transparent)] text-[var(--accent)] px-2 py-0.5">{result.task}</span>
                        {result.label && (
                          <span className="bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)] px-2 py-0.5">{detectionLabel(t, result.label)}</span>
                        )}
                        {result.confidence && (
                          <span className="text-[var(--text-dim)]">{t('aIDetectionResults.confidencePct', { pct: (result.confidence * 100).toFixed(1) })}</span>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>

          <div className="flex justify-end gap-2 p-4 border-t border-[var(--border)]">
            <button
              onClick={() => setShowCameraDialog(false)}
              className="px-4 py-2 bg-[var(--panel)] border border-[var(--border)] hover:bg-[var(--bg-2)] transition-colors text-sm"
            >
              {t('common.close')}
            </button>
          </div>
      </Modal>
    )}
    </div>
  </section>
  )
}
