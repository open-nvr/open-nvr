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

import { RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { useSnackbar } from '../../components/Snackbar'
import {
  Badge,
  Button,
  EmptyState,
  ErrorCard,
  Skeleton,
} from '../../components/ui'
import { ReadOnlyField } from '../../components/ui/ReadOnlyField'
import { SegmentedControl } from '../../components/ui/SegmentedControl'
import { Tabs } from '../../components/ui/Tabs'
import { useCameraCapabilities } from '../../hooks/useCameraCapabilities'
import { rich, useTranslation, useDateFormat, type DateFormatters, type Translate } from '../../i18n'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useConfirm } from '../../components/ui/ConfirmDialog'
import { PtzPad } from '../../components/PtzPad'

type CameraLite = { id: number; name: string }

/**
 * Camera settings, grouped. Sixteen flat tabs was too many to scan, so related
 * areas are collected into five groups. Each entry maps to a capability area
 * reported by the camera's driver — a group with no supported members is hidden
 * entirely rather than shown empty, so what you see is what the device can do.
 */
// `label` holds a translation key; the panel passes it through t().
type TabDef = { key: string; label: string; area: string }
type GroupDef = { key: string; label: string; tabs: TabDef[] }

const GROUPS: GroupDef[] = [
  {
    key: 'general',
    label: 'cameraSettings.group.general',
    tabs: [
      { key: 'info', label: 'cameraSettings.tab.info', area: 'info' },
      { key: 'image', label: 'cameraSettings.tab.image', area: 'imaging' },
      { key: 'video', label: 'cameraSettings.tab.video', area: 'encoder' },
      { key: 'osd', label: 'cameraSettings.tab.osd', area: 'osd' },
      { key: 'time', label: 'cameraSettings.tab.time', area: 'time' },
    ],
  },
  {
    key: 'events',
    label: 'cameraSettings.group.events',
    tabs: [
      { key: 'motion', label: 'cameraSettings.tab.motion', area: 'motion' },
      { key: 'smart', label: 'cameraSettings.tab.smart', area: 'smart' },
      { key: 'events', label: 'cameraSettings.tab.events', area: 'events' },
      { key: 'ai', label: 'cameraSettings.tab.ai', area: 'ai' },
      { key: 'ptz', label: 'cameraSettings.tab.ptz', area: 'ptz' },
    ],
  },
  {
    key: 'network',
    label: 'cameraSettings.group.network',
    tabs: [
      { key: 'network', label: 'cameraSettings.tab.network', area: 'network' },
      { key: 'services', label: 'cameraSettings.tab.services', area: 'services' },
    ],
  },
  {
    key: 'security',
    label: 'cameraSettings.group.security',
    tabs: [
      { key: 'security', label: 'cameraSettings.tab.accessControl', area: 'security' },
      { key: 'users', label: 'cameraSettings.tab.cameraUsers', area: 'users' },
    ],
  },
  {
    key: 'maintenance',
    label: 'cameraSettings.group.maintenance',
    tabs: [
      { key: 'storage', label: 'cameraSettings.tab.storage', area: 'storage' },
      { key: 'maintenance', label: 'cameraSettings.tab.maintenance', area: 'maintenance' },
    ],
  },
]

/** 'info' and 'ai' are always offered; everything else must be reported. */
const ALWAYS_ON = new Set(['info', 'ai'])

function Toggle({
  checked,
  onChange,
  label,
}: {
  checked: boolean
  onChange: (v: boolean) => void
  label: string
}) {
  return (
    <label className="flex items-center gap-2 text-sm cursor-pointer">
      <input
        type="checkbox"
        className="accent-[var(--accent)] w-4 h-4"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
      />
      {label}
    </label>
  )
}

const INPUT_CLS =
  'bg-[var(--panel-2)] border border-[var(--border)]  px-2 py-1.5 text-sm'
type EncForm = {
  width?: number
  height?: number
  fps?: number | null
  bitrate?: number | null
  gov_length?: number | null
}
const encFormOf = (c: any): EncForm => ({
  width: c.width,
  height: c.height,
  fps: c.fps,
  bitrate: c.bitrate,
  gov_length: c.gov_length,
})

/**
 * Friendlier names for known image keys. Anything not listed is humanised from
 * its key, so a driver can expose new settings without a frontend change —
 * which vendors do a lot (Secureye alone reports 24).
 */
const IMG_LABELS: Record<string, string> = {
  ir_cut_filter: 'cameraSettings.img.irCutFilter',
  wdr: 'cameraSettings.img.wdr',
  wdr_level: 'cameraSettings.img.wdrLevel',
  backlight: 'cameraSettings.img.backlight',
  noise_reduce_mode: 'cameraSettings.img.noiseReduceMode',
  noise_reduction: 'cameraSettings.img.noiseReduction',
  flip: 'cameraSettings.img.flip',
  white_balance: 'cameraSettings.img.whiteBalance',
  wb_red: 'cameraSettings.img.wbRed',
  wb_blue: 'cameraSettings.img.wbBlue',
  ir_light_mode: 'cameraSettings.img.irLightMode',
  ir_brightness: 'cameraSettings.img.irBrightness',
  ir_night_brightness: 'cameraSettings.img.irNightBrightness',
  light_suppression: 'cameraSettings.img.lightSuppression',
  light_suppression_strength: 'cameraSettings.img.lightSuppressionStrength',
  defog_strength: 'cameraSettings.img.defogStrength',
  image_style: 'cameraSettings.img.imageStyle',
  scene_mode: 'cameraSettings.img.sceneMode',
}
function imgLabel(key: string, t: Translate): string {
  const labelKey = IMG_LABELS[key]
  return labelKey
    ? t(labelKey)
    : key.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase())
}

function probeBadge(result: string | undefined, t: (key: string) => string) {
  if (result === 'ok') return <Badge variant="success">{t('device.reachable')}</Badge>
  if (result === 'unreachable') return <Badge variant="warning">{t('device.unreachable')}</Badge>
  if (result === 'not_probed') return <Badge variant="neutral">{t('device.notProbed')}</Badge>
  return <Badge variant="destructive">{t('device.probeError')}</Badge>
}

/** Friendly label for the selected vendor driver shown in the header badge. */
const DRIVER_LABELS: Record<string, string> = {
  hikvision: 'cameraSettings.driver.hikvision',
  dahua: 'cameraSettings.driver.dahua',
  cpplus: 'cameraSettings.driver.cpplus',
  secureye: 'cameraSettings.driver.secureye',
  onvif: 'cameraSettings.driver.onvif',
}
function driverLabel(name: string, t: Translate): string {
  const labelKey = DRIVER_LABELS[name]
  return labelKey ? t(labelKey) : name
}

/** Small per-tab async loader (each tab reads live from the device). */
function useDeviceRead<T>(fn: () => Promise<{ data: T }>, deps: unknown[]) {
  const { t } = useTranslation()
  const [data, setData] = useState<T | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [nonce, setNonce] = useState(0)
  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    fn()
      .then((res) => alive && setData(res.data))
      .catch((e: any) => alive && setError(extractApiError(e, t('device.readError'))))
      .finally(() => alive && setLoading(false))
    return () => {
      alive = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, nonce])
  return { data, loading, error, reload: () => setNonce((n) => n + 1) }
}

function InfoTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { data, loading, error, reload } = useDeviceRead<any>(
    () => apiService.getCameraDeviceInfo(cameraId),
    [cameraId]
  )
  if (loading) return <Skeleton className="h-24 w-full" />
  if (error) return <ErrorCard message={error} onRetry={reload} />
  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
      <ReadOnlyField label={t('cameraSettings.manufacturer')} value={data?.manufacturer} />
      <ReadOnlyField label={t('common.model')} value={data?.model} />
      <ReadOnlyField label={t('cameraSettings.firmware')} value={data?.firmware_version} />
      <ReadOnlyField label={t('cameraSettings.serialNumber')} value={data?.serial_number} />
      <ReadOnlyField label={t('cameraSettings.hardwareId')} value={data?.hardware_id} />
      <ReadOnlyField label={t('cameraSettings.driver')} value={data?.driver_name} />
    </div>
  )
}

function NetworkTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { data, loading, error, reload } = useDeviceRead<any>(
    () => apiService.getCameraNetwork(cameraId),
    [cameraId]
  )
  if (loading) return <Skeleton className="h-24 w-full" />
  if (error) return <ErrorCard message={error} onRetry={reload} />
  if (!data?.supported)
    return <EmptyState title={t('device.networkUnavailable')} />
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <ReadOnlyField label={t('cameraSettings.ipAddress')} value={data.ip_address} />
        <ReadOnlyField label={t('cameraSettings.subnetMask')} value={data.subnet_mask} />
        <ReadOnlyField label={t('cameraSettings.gateway')} value={data.gateway} />
        <ReadOnlyField label={t('cameraSettings.primaryDns')} value={data.dns_primary} />
        <ReadOnlyField label={t('cameraSettings.secondaryDns')} value={data.dns_secondary} />
        <ReadOnlyField label={t('cameraSettings.macAddress')} value={data.mac_address} />
        <ReadOnlyField
          label={t('cameraSettings.addressing')}
          value={data.dhcp === null ? null : data.dhcp ? 'DHCP' : t('cameraSettings.static')}
        />
        {/* i18n-ignore */}
        <ReadOnlyField label="MTU" value={data.mtu} />
      </div>
      <p className="text-xs text-[var(--text-dim)]">
        {t('cameraSettings.networkReadOnly')}
      </p>
    </div>
  )
}

function UsersTab({ cameraId }: { cameraId: number }) {
  const confirm = useConfirm()
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [data, setData] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [form, setForm] = useState({ username: '', password: '', level: 'Operator' }) // i18n-ignore: the camera's own level name

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await apiService.getCameraUsers(cameraId)
      setData(data)
    } catch (e: any) {
      setError(extractApiError(e, t('device.readUsersError')))
    } finally {
      setLoading(false)
    }
  }, [cameraId])
  useEffect(() => {
    load()
  }, [load])

  const add = async () => {
    if (!form.username || !form.password) return
    setBusy('add')
    try {
      await apiService.createCameraUser(cameraId, form)
      setForm({ username: '', password: '', level: 'Operator' }) // i18n-ignore
      showSuccess(t('cameraSettings.userCreated', { name: form.username }))
      await load()
    } catch (e: any) {
      showError(extractApiError(e, t('device.createUserError')))
    } finally {
      setBusy('')
    }
  }
  const remove = async (name: string) => {
    if (!(await confirm({ title: t('cameraSettings.deleteUserTitle', { name }), message: t('cameraSettings.cannotBeUndone'), confirmLabel: t('common.delete'), danger: true }))) return
    setBusy(name)
    try {
      await apiService.deleteCameraUser(cameraId, name)
      showSuccess(t('cameraSettings.userDeleted', { name }))
      await load()
    } catch (e: any) {
      showError(extractApiError(e, t('device.deleteUserError')))
    } finally {
      setBusy('')
    }
  }
  const reboot = async () => {
    if (
      !(await confirm({
        title: t('cameraSettings.rebootTitle'),
        message: t('cameraSettings.rebootMessage'),
        confirmLabel: t('cameraSettings.rebootConfirm'),
      }))
    )
      return
    setBusy('reboot')
    try {
      await apiService.rebootCamera(cameraId)
      showSuccess(t('cameraSettings.rebootSent'))
    } catch (e: any) {
      showError(extractApiError(e, t('device.rebootError')))
    } finally {
      setBusy('')
    }
  }

  if (loading) return <Skeleton className="h-40 w-full" />
  if (error) return <ErrorCard message={error} onRetry={load} />
  if (!data?.supported)
    return <EmptyState title={t('device.usersUnavailable')} />

  return (
    <div className="space-y-5">
      <div>
        {(data.users || []).map((u: any) => (
          <div
            key={u.id}
            className="flex items-center gap-3 border-b border-[var(--border)] py-2 text-sm"
          >
            <span className="font-medium flex-1">{u.name}</span>
            <Badge variant="neutral">{u.level}</Badge>
            {u.is_current ? (
              <Badge variant="info">{t('cameraSettings.opennvrAccount')}</Badge>
            ) : (
              <Button
                variant="danger"
                onClick={() => remove(u.name)}
                disabled={busy === u.name}
              >
                {busy === u.name ? '…' : t('common.delete')}
              </Button>
            )}
          </div>
        ))}
      </div>

      <div className="border-t border-[var(--border)] pt-4 space-y-2">
        <div className="text-xs text-[var(--text-dim)]">{t('device.addAccount')}</div>
        <div className="grid grid-cols-1 sm:grid-cols-4 gap-2">
          <input
            className={INPUT_CLS}
            placeholder={t('common.username')}
            value={form.username}
            onChange={(e) => setForm({ ...form, username: e.target.value })}
          />
          <input
            className={INPUT_CLS}
            type="password"
            placeholder={t('common.password')}
            value={form.password}
            onChange={(e) => setForm({ ...form, password: e.target.value })}
          />
          <select
            className={INPUT_CLS}
            value={form.level}
            onChange={(e) => setForm({ ...form, level: e.target.value })}
          >
            <option value="Administrator">{t('device.administrator')}</option>
            <option value="Operator">{t('device.operator')}</option>
            <option value="Viewer">{t('device.viewer')}</option>
          </select>
          <Button
            variant="primary"
            onClick={add}
            disabled={busy === 'add' || !form.username || !form.password}
          >
            {busy === 'add' ? t('cameraSettings.adding') : t('cameraSettings.addUser')}
          </Button>
        </div>
      </div>

      <div className="border-t border-[var(--border)] pt-4 flex items-center gap-3">
        <Button variant="danger" onClick={reboot} disabled={busy === 'reboot'}>
          {busy === 'reboot' ? t('cameraSettings.sending') : t('device.reboot')}
        </Button>
        <span className="text-xs text-[var(--text-dim)]">
          {t('cameraSettings.neverChangesIp')}
        </span>
      </div>
    </div>
  )
}

function PtzTab({ cameraId }: { cameraId: number }) {
  return <PtzPad cameraId={cameraId} variant="panel" />
}

type DetectionSource = 'opennvr' | 'camera' | 'both'

type AnalyticsSourceInfo = {
  camera_id: number
  analytics_source: DetectionSource
  native_event_types: string[] | null
  detection_enabled: boolean
  listening: boolean
  native: {
    events: boolean
    driver: string | null
    rules: { key: string; label: string; enabled?: boolean | null; configured?: boolean | null }[]
    error: string | null
  }
  alert_types: { type: string; label: string; severity: string }[]
}

function EventsTab({ cameraId }: { cameraId: number }) {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const { showError, showSuccess } = useSnackbar()
  const [info, setInfo] = useState<AnalyticsSourceInfo | null>(null)
  const [events, setEvents] = useState<any[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)

  const refresh = useCallback(async () => {
    try {
      const [src, ev] = await Promise.all([
        apiService.getAnalyticsSource(cameraId),
        apiService.getCameraEvents(cameraId, 50),
      ])
      setInfo(src.data)
      setEvents(ev.data || [])
    } catch {
      /* transient — keep last state */
    } finally {
      setLoading(false)
    }
  }, [cameraId])
  useEffect(() => {
    refresh()
    const timer = setInterval(refresh, 5000)
    return () => clearInterval(timer)
  }, [refresh])

  const save = async (payload: { analytics_source?: DetectionSource; native_event_types?: string[] | null }) => {
    setBusy(true)
    try {
      await apiService.updateCamera(cameraId, payload)
      showSuccess(t('device.detectionSourceSaved'))
      await refresh()
    } catch (e: any) {
      showError(extractApiError(e, t('device.detectionSourceError')))
    } finally {
      setBusy(false)
    }
  }

  if (loading || !info) return <Skeleton className="h-32 w-full" />

  const source = info.analytics_source
  const canUseCamera = info.native.events
  const allowlist = info.native_event_types && info.native_event_types.length ? info.native_event_types : null
  const typeOn = (type: string) => !allowlist || allowlist.includes(type)
  const toggleType = (type: string, on: boolean) => {
    const all = info.alert_types.map((a) => a.type)
    const current = allowlist ?? all
    const next = on ? Array.from(new Set([...current, type])) : current.filter((x) => x !== type)
    // Everything ticked is the default: store null rather than the full list.
    save({ native_event_types: next.length === all.length ? null : next })
  }
  const explain: Record<DetectionSource, string> = {
    opennvr: t('device.detectionSourceOpennvrHelp'),
    camera: t('device.detectionSourceCameraHelp'),
    both: t('device.detectionSourceBothHelp'),
  }

  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <SegmentedControl<DetectionSource>
          label={t('device.detectionSource')}
          showLabel
          options={[
            { value: 'opennvr', label: t('device.detectionSourceOpennvr') },
            { value: 'camera', label: t('device.detectionSourceCamera'), title: canUseCamera ? undefined : t('device.detectionSourceNoEvents') },
            { value: 'both', label: t('device.detectionSourceBoth'), title: canUseCamera ? undefined : t('device.detectionSourceNoEvents') },
          ]}
          value={source}
          onChange={(v) => {
            if (busy || v === source) return
            if (v !== 'opennvr' && !canUseCamera) {
              showError(t('device.detectionSourceNoEvents'))
              return
            }
            save({ analytics_source: v })
          }}
        />
        <p className="text-xs text-[var(--text-dim)]">{explain[source]}</p>
        <div className="flex items-center gap-2 text-xs">
          <Badge variant={info.listening ? 'success' : 'neutral'}>
            {info.listening ? t('device.listeningToCamera') : t('device.notListening')}
          </Badge>
          <Badge variant={info.detection_enabled ? 'success' : 'warning'}>
            {info.detection_enabled ? t('device.opennvrDetectionOn') : t('device.opennvrDetectionPaused')}
          </Badge>
          {info.native.driver && <span className="text-[var(--text-dim)]">{info.native.driver}</span>}
        </div>
      </div>

      <div className="space-y-2">
        <div className="text-sm font-medium">{t('device.cameraAdvertises')}</div>
        {!canUseCamera ? (
          <p className="text-xs text-[var(--text-dim)]">{t('device.detectionSourceNoEvents')}</p>
        ) : info.native.rules.length === 0 ? (
          <p className="text-xs text-[var(--text-dim)]">{t('device.noRulesListed')}</p>
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {info.native.rules.map((r) => (
              <Badge key={r.key} variant={r.enabled === false ? 'neutral' : 'success'} title={r.key}>
                {r.label}
                {r.configured === false ? ` · ${t('device.ruleNotDrawn')}` : ''}
              </Badge>
            ))}
          </div>
        )}
        {info.native.error && <p className="text-xs text-[var(--text-dim)]">{info.native.error}</p>}
      </div>

      {source !== 'opennvr' && (
        <div className="space-y-2">
          <div className="text-sm font-medium">{t('device.alertsFromCamera')}</div>
          <p className="text-xs text-[var(--text-dim)]">{t('device.alertsFromCameraHelp')}</p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-6">
            {info.alert_types.map((a) => (
              <Toggle
                key={a.type}
                label={`${a.label} · ${a.severity}`}
                checked={typeOn(a.type)}
                onChange={(v) => toggleType(a.type, v)}
              />
            ))}
          </div>
        </div>
      )}

      <div className="space-y-2">
        <div className="text-sm font-medium">{t('device.recentCameraEvents')}</div>
        {events.length === 0 ? (
          <EmptyState
            title={t('device.noAlarms')}
            description={info.listening ? t('device.waitingForCamera') : t('device.pickSourceToListen')}
          />
        ) : (
          <div className="max-h-72 overflow-auto">
            {events.map((e) => (
              <div
                key={e.id}
                className="flex items-center gap-3 text-sm border-b border-[var(--border)] py-1.5"
              >
                <Badge variant={e.event_state === 'active' ? 'warning' : 'neutral'}>
                  {e.event_type}
                </Badge>
                <span className="text-[var(--text-dim)] flex-1 truncate">{e.description}</span>
                <span className="text-xs font-mono text-[var(--text-dim)]">
                  {e.occurred_at ? fmt.time(e.occurred_at, {}) : ''}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

function AiTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { showError, showSuccess } = useSnackbar()
  const [models, setModels] = useState<any[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(0)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const { data } = await apiService.getAiModels()
      setModels((data || []).filter((m: any) => m.assigned_camera_id === cameraId))
    } catch {
      setModels([])
    } finally {
      setLoading(false)
    }
  }, [cameraId])
  useEffect(() => {
    load()
  }, [load])

  const running = (m: any) => m.is_running ?? m.enabled ?? false
  // Live polling is retired (see docs/CAMERA_ASSIGNMENTS.md): live
  // detection runs continuously through Tier-0 and reaches apps over the
  // event bus. Stop stays available for anything still running from
  // before the upgrade; Start is replaced by the Assignments pointer.
  const stop = async (m: any) => {
    setBusy(m.id)
    try {
      await apiService.stopInference(m.id)
      showSuccess(t('cameraSettings.detectorStopped'))
      await load()
    } catch (e: any) {
      showError(extractApiError(e, t('device.detectorStopError')))
    } finally {
      setBusy(0)
    }
  }

  if (loading) return <Skeleton className="h-32 w-full" />
  if (!models.length)
    return (
      <EmptyState
        title={t('device.noDetectors')}
        description={t('cameraSettings.tier0Description')}
      />
    )
  return (
    <div className="space-y-3">
      {models.map((m) => (
        <div
          key={m.id}
          className="flex items-center gap-3 border border-[var(--border)] p-3"
        >
          <div className="flex-1">
            <div className="font-medium text-sm">{m.name}</div>
            <div className="text-xs text-[var(--text-dim)]">
              {m.model_name} · {m.task}
            </div>
          </div>
          <Badge variant={running(m) ? 'success' : 'neutral'}>
            {running(m) ? t('cameraSettings.running') : t('cameraSettings.stopped')}
          </Badge>
          {running(m) ? (
            <Button variant="danger" onClick={() => stop(m)} disabled={busy === m.id}>
              {busy === m.id ? '…' : t('common.stop')}
            </Button>
          ) : (
            <span
              className="text-xs text-[var(--text-dim)]"
              title={t('cameraSettings.tier0Title')}
            >
              {t('cameraSettings.viaTier0')}
            </span>
          )}
        </div>
      ))}
    </div>
  )
}

function OsdTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [data, setData] = useState<any>(null)
  const [form, setForm] = useState<any>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await apiService.getCameraOsd(cameraId)
      setData(data)
      setForm({
        datetime_enabled: !!data.datetime_enabled,
        channel_name_enabled: !!data.channel_name_enabled,
        text_enabled: !!data.text_enabled,
        text: data.text || '',
      })
    } catch (e: any) {
      setError(extractApiError(e, t('device.osdReadError')))
    } finally {
      setLoading(false)
    }
  }, [cameraId])
  useEffect(() => {
    load()
  }, [load])

  const save = async () => {
    setSaving(true)
    try {
      const { data } = await apiService.setCameraOsd(cameraId, form)
      setData(data)
      showSuccess(t('cameraSettings.osdApplied'))
    } catch (e: any) {
      showError(extractApiError(e, t('device.osdSaveError')))
    } finally {
      setSaving(false)
    }
  }

  if (loading) return <Skeleton className="h-32 w-full" />
  if (error) return <ErrorCard message={error} onRetry={load} />
  if (!data?.supported)
    return <EmptyState title={t('device.overlaysUnavailable')} />

  return (
    <div className="space-y-4">
      <Toggle
        label={t('cameraSettings.osdDateTime')}
        checked={form.datetime_enabled}
        onChange={(v) => setForm({ ...form, datetime_enabled: v })}
      />
      <Toggle
        label={t('cameraSettings.osdCameraName')}
        checked={form.channel_name_enabled}
        onChange={(v) => setForm({ ...form, channel_name_enabled: v })}
      />
      <div className="border-t border-[var(--border)] pt-4 space-y-2">
        <Toggle
          label={t('cameraSettings.osdCustomText')}
          checked={form.text_enabled}
          onChange={(v) => setForm({ ...form, text_enabled: v })}
        />
        <input
          className={`w-full ${INPUT_CLS}`}
          placeholder={t('cameraSettings.customText')}
          value={form.text}
          disabled={!form.text_enabled}
          onChange={(e) => setForm({ ...form, text: e.target.value })}
        />
      </div>
      {(data.slots || []).filter((sl: any) => sl.id !== 1).length > 0 && (
        <div className="border-t border-[var(--border)] pt-4 space-y-2">
          <p className="text-xs text-[var(--text-dim)]">
            {t('cameraSettings.additionalOverlays')}
          </p>
          {(data.slots || [])
            .filter((sl: any) => sl.id !== 1)
            .map((sl: any) => {
              const patched = (form.slots || []).find((x: any) => x.id === sl.id)
              const enabled = patched?.enabled ?? sl.enabled ?? false
              const text = patched?.text ?? sl.text ?? ''
              const upd = (next: any) => {
                const rest = (form.slots || []).filter((x: any) => x.id !== sl.id)
                setForm({
                  ...form,
                  slots: [...rest, { id: sl.id, enabled, text, ...next }],
                })
              }
              return (
                <div key={sl.id} className="flex items-center gap-2">
                  <Toggle
                    label={`#${sl.id}`}
                    checked={!!enabled}
                    onChange={(v) => upd({ enabled: v })}
                  />
                  <input
                    className={`flex-1 ${INPUT_CLS}`}
                    placeholder={t('cameraSettings.overlayNText', { id: sl.id })}
                    value={text}
                    disabled={!enabled}
                    onChange={(e) => upd({ text: e.target.value })}
                  />
                </div>
              )
            })}
        </div>
      )}
      <Button variant="primary" onClick={save} disabled={saving}>
        {saving ? t('common.applying') : t('cameraSettings.applyChanges')}
      </Button>
    </div>
  )
}

function ServicesTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [data, setData] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await apiService.getCameraServices(cameraId)
      setData(data)
    } catch (e: any) {
      setError(extractApiError(e, t('device.servicesReadError')))
    } finally {
      setLoading(false)
    }
  }, [cameraId])
  useEffect(() => {
    load()
  }, [load])

  const toggle = async (key: string, enabled: boolean) => {
    setBusy(key)
    try {
      const { data: res } = await apiService.setCameraService(cameraId, key, enabled)
      setData(res)
      showSuccess(t('cameraSettings.serviceUpdated'))
    } catch (e: any) {
      showError(extractApiError(e, t('device.serviceSaveError')))
    } finally {
      setBusy('')
    }
  }

  if (loading) return <Skeleton className="h-40 w-full" />
  if (error) return <ErrorCard message={error} onRetry={load} />
  if (!data?.supported)
    return <EmptyState title={t('device.servicesUnavailable')} />

  return (
    <div className="space-y-3">
      <p className="text-xs text-[var(--text-dim)]">
        {t('cameraSettings.servicesIntro')}
      </p>
      {(data.services || []).map((s: any) => (
        <div
          key={s.key}
          className="flex items-center justify-between gap-3 border border-[var(--border)] px-3 py-2"
        >
          <div className="min-w-0">
            <div className="text-sm">{s.label}</div>
            {s.detail && (
              <div className="text-xs text-[var(--text-dim)] truncate font-mono">
                {s.detail}
              </div>
            )}
          </div>
          {!s.supported ? (
            <span className="text-xs text-[var(--text-dim)] shrink-0">
              {t('cameraSettings.notSupported')}
            </span>
          ) : s.writable ? (
            <Toggle
              label=""
              checked={!!s.enabled}
              onChange={(v) => !busy && toggle(s.key, v)}
            />
          ) : (
            <Badge variant={s.enabled ? 'info' : 'neutral'}>
              {s.enabled == null ? t('cameraSettings.unknown') : s.enabled ? t('cameraSettings.on') : t('cameraSettings.off')}
            </Badge>
          )}
        </div>
      ))}
    </div>
  )
}

function MaintenanceTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [busy, setBusy] = useState('')
  const [confirmReboot, setConfirmReboot] = useState(false)
  const [secretKey, setSecretKey] = useState('')

  const reboot = async () => {
    setBusy('reboot')
    try {
      await apiService.rebootCamera(cameraId)
      setConfirmReboot(false)
      showSuccess(t('cameraSettings.rebootSentOffline'))
    } catch (e: any) {
      showError(extractApiError(e, t('device.rebootError')))
    } finally {
      setBusy('')
    }
  }

  const backup = async () => {
    setBusy('backup')
    try {
      const res = await apiService.exportCameraConfig(cameraId, secretKey)
      const url = URL.createObjectURL(new Blob([res.data]))
      const a = document.createElement('a')
      a.href = url
      a.download = `camera-${cameraId}-config.bin`
      a.click()
      URL.revokeObjectURL(url)
      showSuccess(t('cameraSettings.configDownloaded'))
    } catch (e: any) {
      showError(extractApiError(e, t('device.exportError')))
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="space-y-4">
      <div className="border border-[var(--border)] p-3 space-y-2">
        <div className="text-sm">{t('device.backup')}</div>
        <p className="text-xs text-[var(--text-dim)]">
          {t('cameraSettings.backupIntro')}
        </p>
        <input
          className={`w-full ${INPUT_CLS}`}
          placeholder={t('cameraSettings.backupKeyPlaceholder')}
          value={secretKey}
          onChange={(e) => setSecretKey(e.target.value)}
        />
        <p className="text-xs text-[var(--warn)]">
          {t('cameraSettings.backupKeyWarning')}
        </p>
        <Button onClick={backup} disabled={busy === 'backup' || !secretKey.trim()}>
          {busy === 'backup' ? t('cameraIo.exporting') : t('cameraSettings.downloadBackup')}
        </Button>
      </div>

      <div className="border border-[var(--border)] p-3 space-y-2">
        <div className="text-sm">{t('device.reboot')}</div>
        <p className="text-xs text-[var(--text-dim)]">
          {t('cameraSettings.rebootHint')}
        </p>
        {!confirmReboot ? (
          <Button onClick={() => setConfirmReboot(true)}>{t('cameraSettings.rebootEllipsis')}</Button>
        ) : (
          <div className="flex gap-2">
            <Button variant="primary" onClick={reboot} disabled={busy === 'reboot'}>
              {busy === 'reboot' ? t('cameraSettings.rebooting') : t('cameraSettings.confirmReboot')}
            </Button>
            <Button onClick={() => setConfirmReboot(false)}>{t('common.cancel')}</Button>
          </div>
        )}
      </div>

      <p className="text-xs text-[var(--text-dim)]">
        {t('cameraSettings.neverFactoryResets')}
      </p>
    </div>
  )
}

function SecurityTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [data, setData] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [extra, setExtra] = useState('')
  const [confirmLock, setConfirmLock] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await apiService.getCameraSecurity(cameraId)
      setData(data)
    } catch (e: any) {
      setError(extractApiError(e, t('device.securityReadError')))
    } finally {
      setLoading(false)
    }
  }, [cameraId])
  useEffect(() => {
    load()
  }, [load])

  const applyFilter = async (enabled: boolean) => {
    setBusy('filter')
    try {
      const entries = enabled
        ? [data.server_ip, ...extra.split(',').map((s: string) => s.trim())].filter(Boolean)
        : []
      const { data: res } = await apiService.setCameraIpFilter(cameraId, {
        enabled,
        mode: 'allow',
        entries,
      })
      setData(res)
      setConfirmLock(false)
      showSuccess(enabled ? t('cameraSettings.lockedToOpennvr') : t('cameraSettings.ipFilterDisabled'))
    } catch (e: any) {
      showError(extractApiError(e, t('device.filterSaveError')))
    } finally {
      setBusy('')
    }
  }

  const applyCloud = async (enabled: boolean) => {
    setBusy('cloud')
    try {
      const { data: res } = await apiService.setCameraCloud(cameraId, enabled)
      setData(res)
      showSuccess(enabled ? t('cameraSettings.cloudEnabled') : t('cameraSettings.cloudDisabled'))
    } catch (e: any) {
      showError(extractApiError(e, t('device.cloudSaveError')))
    } finally {
      setBusy('')
    }
  }

  if (loading) return <Skeleton className="h-40 w-full" />
  if (error) return <ErrorCard message={error} onRetry={load} />
  if (!data?.supported)
    return <EmptyState title={t('device.securityUnavailable')} />

  const locked = data.ip_filter_enabled && data.ip_filter_mode === 'allow'

  return (
    <div className="space-y-5">
      {/* --- IP allowlist (lockout-capable) --- */}
      <div className="border border-[var(--border)] p-3 space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-sm">{t('cameraSettings.restrictAccess')}</span>
          {locked ? (
            <Badge variant="success">{t('cameraSettings.locked')}</Badge>
          ) : (
            <Badge variant="neutral">{t('cameraSettings.open')}</Badge>
          )}
        </div>

        {!data.ip_filter_supported ? (
          <p className="text-xs text-[var(--text-dim)]">
            {t('cameraSettings.ipFilterUnsupported')}
          </p>
        ) : locked ? (
          <>
            <p className="text-xs text-[var(--text-dim)]">
              {rich(t('cameraSettings.onlyTheseAddresses'), {
                list: () => (
                  <span className="font-mono">
                    {(data.ip_filter_entries || []).join(', ')}
                  </span>
                ),
              })}
            </p>
            <Button onClick={() => applyFilter(false)} disabled={busy === 'filter'}>
              {busy === 'filter' ? t('common.working') : t('cameraSettings.removeRestriction')}
            </Button>
          </>
        ) : (
          <>
            <p className="text-xs text-[var(--text-dim)]">
              {rich(t('cameraSettings.lockExplain'), {
                ip: () => <span className="font-mono">{data.server_ip || t('cameraSettings.unknown')}</span>,
              })}
            </p>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-[var(--text-dim)]">
                {t('cameraSettings.additionalAddresses')}
              </span>
              <input
                value={extra}
                onChange={(e) => setExtra(e.target.value)}
                placeholder={t('cameraSettings.additionalAddressesPlaceholder')}
                className="bg-[var(--panel-2)] border border-[var(--border)] px-3 py-2 text-sm font-mono"
              />
            </label>

            {!confirmLock ? (
              <Button
                variant="primary"
                onClick={() => setConfirmLock(true)}
                disabled={!data.server_ip}
              >
                {t('cameraSettings.lockCamera')}
              </Button>
            ) : (
              <div className="space-y-2 border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] bg-[color-mix(in_oklab,var(--warn)_14%,transparent)] p-3">
                <p className="text-xs">
                  {rich(t('cameraSettings.lockWarning'), { b: (c) => <strong>{c}</strong> })}
                </p>
                <div className="flex gap-2">
                  <Button
                    variant="primary"
                    onClick={() => applyFilter(true)}
                    disabled={busy === 'filter'}
                  >
                    {busy === 'filter' ? t('common.applying') : t('cameraSettings.lockConfirm')}
                  </Button>
                  <Button onClick={() => setConfirmLock(false)}>{t('common.cancel')}</Button>
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {/* --- vendor cloud --- */}
      {data.cloud_supported && (
        <div className="border border-[var(--border)] p-3 space-y-2">
          <Toggle
            label={t('cameraSettings.vendorCloud')}
            checked={!!data.cloud_enabled}
            onChange={(v) => applyCloud(v)}
          />
          <p className="text-xs text-[var(--text-dim)]">
            {data.cloud_enabled
              ? data.cloud_host
                ? t('cameraSettings.cloudReachableHost', { host: data.cloud_host })
                : t('cameraSettings.cloudReachable')
              : t('cameraSettings.cloudOff')}
          </p>
        </div>
      )}

      {/* --- read-only posture --- */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <ReadOnlyField
          label={t('cameraSettings.loginLockout')}
          value={
            data.illegal_login_lock == null
              ? undefined
              : data.illegal_login_lock
                ? t('common.enabled')
                : t('common.disabled')
          }
        />
        <ReadOnlyField label={t('cameraSettings.seenAs')} value={data.server_ip} />
      </div>

      {!!(data.protocols || []).length && (
        <div className="space-y-1">
          <p className="text-xs text-[var(--text-dim)]">
            {t('cameraSettings.openServices')}
          </p>
          <div className="flex flex-wrap gap-2">
            {data.protocols.map((p: any) => (
              <Badge
                key={p.protocol}
                variant={p.enabled === false ? 'neutral' : 'info'}
              >
                {p.protocol}:{p.port}{' '}
                {/* Some services (e.g. the SDK port) expose no enable flag at
                    all — reporting that as "off" would understate what is
                    actually listening, so say the state is unknown. */}
                {p.enabled == null ? t('cameraSettings.noToggle') : p.enabled ? t('cameraSettings.on') : t('cameraSettings.off')}
              </Badge>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function SmartTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [data, setData] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await apiService.getCameraSmart(cameraId)
      setData(data)
    } catch (e: any) {
      setError(extractApiError(e, t('device.smartReadError')))
    } finally {
      setLoading(false)
    }
  }, [cameraId])
  useEffect(() => {
    load()
  }, [load])

  const apply = async (key: string, patch: Record<string, any>) => {
    setBusy(key)
    try {
      const { data } = await apiService.setCameraSmart(cameraId, key, patch)
      setData(data)
      showSuccess(t('cameraSettings.detectorUpdated'))
    } catch (e: any) {
      showError(extractApiError(e, t('device.smartSaveError')))
    } finally {
      setBusy('')
    }
  }

  if (loading) return <Skeleton className="h-40 w-full" />
  if (error) return <ErrorCard message={error} onRetry={load} />
  if (!data?.supported)
    return <EmptyState title={t('device.smartUnavailable')} />

  return (
    <div className="space-y-3">
      {(data.detectors || []).map((d: any) => (
        <div
          key={d.key}
          className="border border-[var(--border)] p-3 space-y-3"
        >
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <span className="text-sm">{d.label}</span>
              {d.configured === false && d.enabled && (
                <Badge variant="warning">{t('cameraSettings.noRegion')}</Badge>
              )}
            </div>
            {d.supported ? (
              <Toggle
                label=""
                checked={!!d.enabled}
                onChange={(v) => apply(d.key, { enabled: v })}
              />
            ) : (
              <span className="text-xs text-[var(--text-dim)]">
                {t('cameraSettings.notSupportedModel')}
              </span>
            )}
          </div>

          {d.supported && d.sensitivity != null && (
            <div className="flex items-center gap-3">
              <label className="w-24 text-xs text-[var(--text-dim)]">
                {t('cameraSettings.sensitivity')}
              </label>
              <input
                type="range"
                min={1}
                max={d.sensitivity_max ?? 100}
                defaultValue={d.sensitivity}
                disabled={busy === d.key}
                onMouseUp={(e) =>
                  apply(d.key, {
                    sensitivity: parseInt((e.target as HTMLInputElement).value),
                  })
                }
                className="flex-1 accent-[var(--accent)]"
              />
              <span className="w-14 text-right text-xs font-mono">
                {d.sensitivity} / {d.sensitivity_max}
              </span>
            </div>
          )}

          {d.supported && d.configured === false && (
            <p className="text-xs text-[var(--text-dim)]">
              {t('cameraSettings.noRegionHint')}
            </p>
          )}
        </div>
      ))}
    </div>
  )
}

function MotionTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [data, setData] = useState<any>(null)
  const [form, setForm] = useState<any>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await apiService.getCameraMotion(cameraId)
      setData(data)
      setForm({ enabled: !!data.enabled, sensitivity: data.sensitivity ?? 50 })
    } catch (e: any) {
      setError(extractApiError(e, t('device.motionReadError')))
    } finally {
      setLoading(false)
    }
  }, [cameraId])
  useEffect(() => {
    load()
  }, [load])

  const save = async () => {
    setSaving(true)
    try {
      const { data } = await apiService.setCameraMotion(cameraId, form)
      setData(data)
      setForm({ enabled: !!data.enabled, sensitivity: data.sensitivity ?? 50 })
      showSuccess(t('cameraSettings.motionUpdated'))
    } catch (e: any) {
      showError(extractApiError(e, t('device.motionSaveError')))
    } finally {
      setSaving(false)
    }
  }

  if (loading) return <Skeleton className="h-32 w-full" />
  if (error) return <ErrorCard message={error} onRetry={load} />
  if (!data?.supported)
    return <EmptyState title={t('device.motionUnavailable')} />

  return (
    <div className="space-y-5">
      <Toggle
        label={t('cameraSettings.enableMotion')}
        checked={form.enabled}
        onChange={(v) => setForm({ ...form, enabled: v })}
      />
      <div className="flex items-center gap-3">
        <label className="w-28 text-sm text-[var(--text-dim)]">{t('cameraSettings.sensitivity')}</label>
        <input
          type="range"
          min={0}
          max={data.sensitivity_max ?? 100}
          value={form.sensitivity}
          disabled={!form.enabled}
          onChange={(e) => setForm({ ...form, sensitivity: parseInt(e.target.value) })}
          className="flex-1 accent-[var(--accent)]"
        />
        <span className="w-10 text-right text-sm font-mono">{form.sensitivity}</span>
      </div>
      <Button variant="primary" onClick={save} disabled={saving}>
        {saving ? t('common.applying') : t('cameraSettings.applyChanges')}
      </Button>
    </div>
  )
}

function VideoTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [data, setData] = useState<any>(null)
  const [forms, setForms] = useState<Record<string, EncForm>>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState('')

  const hydrate = (d: any) => {
    setData(d)
    const f: Record<string, EncForm> = {}
    for (const c of d.configs || []) f[c.token] = encFormOf(c)
    setForms(f)
  }
  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await apiService.getCameraEncoder(cameraId)
      hydrate(data)
    } catch (e: any) {
      setError(extractApiError(e, t('device.encoderReadError')))
    } finally {
      setLoading(false)
    }
  }, [cameraId])
  useEffect(() => {
    load()
  }, [load])

  const apply = async (token: string) => {
    setSaving(token)
    try {
      const { data } = await apiService.setCameraEncoder(cameraId, token, forms[token])
      hydrate(data)
      showSuccess(
        data.reconcile?.reconciled
          ? t('cameraSettings.encoderUpdatedReconnected')
          : t('cameraSettings.encoderUpdated')
      )
    } catch (e: any) {
      showError(extractApiError(e, t('device.encoderSaveError')))
    } finally {
      setSaving('')
    }
  }

  if (loading) return <Skeleton className="h-40 w-full" />
  if (error) return <ErrorCard message={error} onRetry={load} />
  if (!data?.supported)
    return <EmptyState title={t('device.encoderUnavailable')} />

  return (
    <div className="space-y-4">
      <p className="text-xs text-[var(--text-dim)]">
        {t('cameraSettings.encoderHint')}
      </p>
      {(data.configs || []).map((c: any) => {
        const f = forms[c.token] || {}
        const opt = c.options || {}
        const resVal = `${f.width}x${f.height}`
        const dirty = JSON.stringify(f) !== JSON.stringify(encFormOf(c))
        return (
          <div key={c.token} className="border border-[var(--border)] p-3 space-y-3">
            <div className="flex items-center gap-2">
              <span className="font-medium text-sm">{c.name || c.token}</span>
              <Badge variant="info">{c.encoding}</Badge>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <label className="flex flex-col gap-1 text-xs text-[var(--text-dim)]">
                {t('cameraSettings.resolution')}
                {opt.resolutions?.length ? (
                  <select
                    className={INPUT_CLS}
                    value={resVal}
                    onChange={(e) => {
                      const [w, h] = e.target.value.split('x').map(Number)
                      setForms({ ...forms, [c.token]: { ...f, width: w, height: h } })
                    }}
                  >
                    {opt.resolutions.map((r: any) => (
                      <option key={`${r.width}x${r.height}`} value={`${r.width}x${r.height}`}>
                        {r.width}×{r.height}
                      </option>
                    ))}
                  </select>
                ) : (
                  <span className="text-sm text-[var(--text)] font-mono">
                    {c.width}×{c.height}
                  </span>
                )}
              </label>
              <label className="flex flex-col gap-1 text-xs text-[var(--text-dim)]">
                {t('cameraSettings.frameRate')}
                <input
                  type="number"
                  className={INPUT_CLS}
                  min={opt.fps_range?.min}
                  max={opt.fps_range?.max}
                  value={f.fps ?? ''}
                  onChange={(e) =>
                    setForms({
                      ...forms,
                      [c.token]: { ...f, fps: parseInt(e.target.value) || null },
                    })
                  }
                />
              </label>
              <label className="flex flex-col gap-1 text-xs text-[var(--text-dim)]">
                {t('cameraSettings.bitrate')}
                <input
                  type="number"
                  className={INPUT_CLS}
                  value={f.bitrate ?? ''}
                  onChange={(e) =>
                    setForms({
                      ...forms,
                      [c.token]: { ...f, bitrate: parseInt(e.target.value) || null },
                    })
                  }
                />
              </label>
              {c.gov_length != null && (
                <label className="flex flex-col gap-1 text-xs text-[var(--text-dim)]">
                  {t('cameraSettings.gopLength')}
                  <input
                    type="number"
                    className={INPUT_CLS}
                    min={opt.gov_range?.min}
                    max={opt.gov_range?.max}
                    value={f.gov_length ?? ''}
                    onChange={(e) =>
                      setForms({
                        ...forms,
                        [c.token]: { ...f, gov_length: parseInt(e.target.value) || null },
                      })
                    }
                  />
                </label>
              )}
            </div>
            <Button
              variant="primary"
              onClick={() => apply(c.token)}
              disabled={saving === c.token || !dirty}
            >
              {saving === c.token ? t('common.applying') : t('common.apply')}
            </Button>
          </div>
        )
      })}
    </div>
  )
}

function ImageTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [data, setData] = useState<any>(null)
  const [form, setForm] = useState<Record<string, any>>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await apiService.getCameraImaging(cameraId)
      setData(data)
      setForm({ ...data.settings })
    } catch (e: any) {
      setError(extractApiError(e, t('device.imageReadError')))
    } finally {
      setLoading(false)
    }
  }, [cameraId])
  useEffect(() => {
    load()
  }, [load])

  const save = async () => {
    setSaving(true)
    try {
      const { data } = await apiService.setCameraImaging(cameraId, form)
      setData(data)
      setForm({ ...data.settings })
      showSuccess(t('cameraSettings.imageApplied'))
    } catch (e: any) {
      showError(extractApiError(e, t('device.imageSaveError')))
    } finally {
      setSaving(false)
    }
  }

  if (loading) return <Skeleton className="h-40 w-full" />
  if (error) return <ErrorCard message={error} onRetry={load} />
  if (!data?.supported)
    return <EmptyState title={t('device.imageUnavailable')} />

  const dirty = JSON.stringify(form) !== JSON.stringify(data.settings)
  return (
    <div className="space-y-5">
      <div className="space-y-3">
        {Object.keys(data.settings)
          .filter((k) => data.ranges?.[k]?.min !== undefined)
          .sort()
          .map((k) => {
          const r = data.ranges?.[k] || { min: 0, max: 100 }
          const label = imgLabel(k, t)
          return (
            <div key={k} className="flex items-center gap-3">
              <label className="w-44 text-sm text-[var(--text-dim)]">{label}</label>
              <input
                type="range"
                min={r.min}
                max={r.max}
                value={form[k] ?? r.min}
                onChange={(e) => setForm({ ...form, [k]: parseInt(e.target.value) })}
                className="flex-1 accent-[var(--accent)]"
              />
              <span className="w-10 text-right text-sm font-mono">{form[k]}</span>
            </div>
          )
        })}
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        {Object.keys(data.settings)
          .filter((k) => data.ranges?.[k]?.min === undefined)
          .sort()
          .map((k) => (
          <label key={k} className="flex flex-col gap-1">
            <span className="text-xs text-[var(--text-dim)]">{imgLabel(k, t)}</span>
            {data.ranges?.[k]?.options ? (
              <select
                value={form[k] ?? ''}
                onChange={(e) => setForm({ ...form, [k]: e.target.value })}
                className="bg-[var(--panel-2)] border border-[var(--border)] px-3 py-2 text-sm"
              >
                {data.ranges[k].options.map((o: string) => (
                  <option key={o} value={o}>
                    {o}
                  </option>
                ))}
              </select>
            ) : (
              /* Device reported a value but no option list (e.g. shutter
                 "1/12") — free text rather than a select with one entry. */
              <input
                value={form[k] ?? ''}
                onChange={(e) => setForm({ ...form, [k]: e.target.value })}
                className="bg-[var(--panel-2)] border border-[var(--border)] px-3 py-2 text-sm font-mono"
              />
            )}
          </label>
        ))}
      </div>

      <div className="flex items-center gap-3 border-t border-[var(--border)] pt-4">
        <Button variant="primary" onClick={save} disabled={saving || !dirty}>
          {saving ? t('common.applying') : t('cameraSettings.applyChanges')}
        </Button>
        <Button onClick={() => setForm({ ...data.settings })} disabled={saving || !dirty}>
          {t('common.reset')}
        </Button>
      </div>
    </div>
  )
}

function TimeTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [data, setData] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [tz, setTz] = useState('')
  const [ntp, setNtp] = useState('')
  const [busy, setBusy] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await apiService.getCameraTime(cameraId)
      setData(data)
      setTz(data.timezone || '')
      setNtp(data.ntp_server || 'pool.ntp.org')
    } catch (e: any) {
      setError(extractApiError(e, t('device.timeReadError')))
    } finally {
      setLoading(false)
    }
  }, [cameraId])
  useEffect(() => {
    load()
  }, [load])

  const syncNow = async () => {
    setBusy('sync')
    try {
      const { data } = await apiService.syncCameraTimeManual(cameraId, {
        timezone: tz.trim() || null,
      })
      setData(data)
      showSuccess(t('cameraSettings.clockSynced'))
    } catch (e: any) {
      showError(extractApiError(e, t('device.clockSyncError')))
    } finally {
      setBusy('')
    }
  }
  const useNtp = async () => {
    setBusy('ntp')
    try {
      const { data } = await apiService.setCameraNtp(cameraId, {
        server: ntp.trim(),
        timezone: tz.trim() || null,
      })
      setData(data)
      showSuccess(t('cameraSettings.ntpSyncing', { server: ntp.trim() }))
    } catch (e: any) {
      showError(extractApiError(e, t('device.ntpError')))
    } finally {
      setBusy('')
    }
  }

  if (loading) return <Skeleton className="h-24 w-full" />
  if (error) return <ErrorCard message={error} onRetry={load} />

  const inputCls =
    'bg-[var(--panel-2)] border border-[var(--border)]  px-3 py-2 text-sm font-mono'
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <ReadOnlyField label={t('cameraSettings.cameraUtcTime')} value={data?.utc_datetime} />
        <ReadOnlyField label={t('cameraSettings.cameraLocalTime')} value={data?.local_datetime} />
        <ReadOnlyField
          label={t('cameraSettings.mode')}
          value={data?.mode === 'ntp' ? t('cameraSettings.modeNtp') : t('cameraSettings.modeManual')}
          mono={false}
        />
        <ReadOnlyField label={t('cameraSettings.timezone')} value={data?.timezone} />
      </div>

      <div className="flex flex-col gap-1 border-t border-[var(--border)] pt-4">
        <label className="text-xs text-[var(--text-dim)]">
          {t('cameraSettings.timezoneHint')}
        </label>
        <input
          className={`w-full ${inputCls}`}
          value={tz}
          onChange={(e) => setTz(e.target.value)}
          placeholder={t('cameraSettings.timezonePlaceholder')}
        />
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <Button variant="primary" onClick={syncNow} disabled={!!busy}>
          {busy === 'sync' ? t('cameraSettings.syncing') : t('cameraSettings.syncClock')}
        </Button>
        <span className="text-xs text-[var(--text-dim)]">
          {t('cameraSettings.syncClockHint')}
        </span>
      </div>

      <div className="flex flex-col gap-2 border-t border-[var(--border)] pt-4">
        <label className="text-xs text-[var(--text-dim)]">
          {t('cameraSettings.ntpLabel')}
        </label>
        <div className="flex flex-wrap gap-2">
          <input
            className={`flex-1 min-w-[200px] ${inputCls}`}
            value={ntp}
            onChange={(e) => setNtp(e.target.value)}
            placeholder="pool.ntp.org"
          />
          <Button onClick={useNtp} disabled={!!busy || !ntp.trim()}>
            {busy === 'ntp' ? t('common.applying') : t('cameraSettings.useNtp')}
          </Button>
        </div>
        <p className="text-xs text-[var(--text-dim)]">
          {t('cameraSettings.ntpHint')}
        </p>
      </div>
    </div>
  )
}

function StorageTab({ cameraId }: { cameraId: number }) {
  const { t } = useTranslation()
  const { data, loading, error, reload } = useDeviceRead<any>(
    () => apiService.getCameraStorage(cameraId),
    [cameraId]
  )
  if (loading) return <Skeleton className="h-24 w-full" />
  if (error) return <ErrorCard message={error} onRetry={reload} />
  if (!data?.supported)
    return <EmptyState title={t('device.storageUnavailable')} />
  return (
    <div className="space-y-3">
      {!data.present && (
        <EmptyState
          title={t('device.noDisk')}
          description={t('cameraSettings.noLocalStorage')}
        />
      )}
      {(data.slots || []).map((s: any, i: number) => (
        <div
          key={i}
          className="grid grid-cols-2 sm:grid-cols-4 gap-4 border border-[var(--border)] p-3"
        >
          <ReadOnlyField label={t('common.name')} value={s.name} />
          <ReadOnlyField label={t('common.status')} value={s.status} />
          <ReadOnlyField
            label={t('cameraSettings.capacity')}
            value={s.capacity_mb ? `${(s.capacity_mb / 1024).toFixed(1)} GB` : null}
          />
          <ReadOnlyField
            label={t('cameraSettings.free')}
            value={s.free_mb ? `${(s.free_mb / 1024).toFixed(1)} GB` : null}
          />
        </div>
      ))}

      {data.nas_supported && (
        <div className="border-t border-[var(--border)] pt-3 space-y-2">
          <p className="text-xs text-[var(--text-dim)]">
            {rich(t('cameraSettings.nasMountTypes'), {
              types: () => (
                <span className="font-mono">
                  {(data.nas_mount_types || []).join(', ') || t('cameraSettings.unknown')}
                </span>
              ),
            })}
          </p>
          {(data.nas_mounts || []).length === 0 ? (
            <p className="text-xs text-[var(--text-dim)]">
              {t('cameraSettings.noNasMount')}
            </p>
          ) : (
            data.nas_mounts.map((n: any, i: number) => (
              <div
                key={i}
                className="grid grid-cols-2 sm:grid-cols-4 gap-4 border border-[var(--border)] p-3"
              >
                <ReadOnlyField label={t('cameraSettings.address')} value={n.address} />
                <ReadOnlyField label={t('cameraSettings.path')} value={n.path} />
                <ReadOnlyField label={t('common.type')} value={n.type} />
                <ReadOnlyField label={t('common.status')} value={n.status} />
              </div>
            ))
          )}
        </div>
      )}
    </div>
  )
}

/**
 * The tabbed device-settings panel for one camera. Shared by the modal (opened
 * from a camera row) and the Settings > Camera Configuration page, so both
 * surfaces render exactly the same capability-gated tabs.
 */
export function CameraSettingsPanel({
  camera,
  active: activeProp,
}: {
  camera: CameraLite | null
  active?: boolean
}) {
  const fmt = useDateFormat()
  const enabled = activeProp ?? true
  const { t } = useTranslation()
  const { caps, loading, error, reload } = useCameraCapabilities(
    camera?.id ?? null,
    enabled
  )
  const [active, setActive] = useState('info')
  const [group, setGroup] = useState('general')

  useEffect(() => {
    if (enabled) {
      setActive('info')
      setGroup('general')
    }
  }, [enabled, camera?.id])

  // Keep only what this camera actually supports, then drop groups left empty.
  const groups = GROUPS.map((g) => ({
    ...g,
    label: t(g.label),
    tabs: g.tabs.filter(
      (t) => ALWAYS_ON.has(t.area) || caps?.supported_areas?.[t.area]
    ).map((tab) => ({ ...tab, label: t(tab.label) })),
  })).filter((g) => g.tabs.length > 0)

  const activeGroup =
    groups.find((g) => g.key === group) ?? groups[0] ?? { key: '', label: '', tabs: [] }
  const tabs = activeGroup.tabs
  const activeTab = tabs.some((t) => t.key === active) ? active : (tabs[0]?.key ?? 'info')

  // Areas the driver reports it cannot drive — surfaced once, honestly, rather
  // than as tabs that open onto nothing.
  const unavailable = GROUPS.flatMap((g) => g.tabs)
    .filter((t) => !ALWAYS_ON.has(t.area) && !caps?.supported_areas?.[t.area])
    .map((tab) => t(tab.label))

  return (
    <>
      {!camera ? null : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            {probeBadge(caps?.probe_result, t)}
            {caps?.driver_name && (
              <Badge variant="info">{driverLabel(caps.driver_name, t)}</Badge>
            )}
            {caps?.capabilities?.hardware_verified === false && (
              <span
                className="text-xs text-[var(--warn)]"
                title={t('cameraSettings.notVerifiedTitle')}
              >
                {t('cameraSettings.notVerified')}
              </span>
            )}
            {caps?.probed_at && (
              <span className="text-xs text-[var(--text-dim)]">
                {t('cameraSettings.probedAt', { when: fmt.dateTime(caps.probed_at) })}
              </span>
            )}
            <div className="ml-auto">
              <Button onClick={() => reload(true)} disabled={loading}>
                <RefreshCw size={14} className={loading ? 'animate-spin' : ''} /> {t('device.refresh')}
              </Button>
            </div>
          </div>

          {error ? (
            <ErrorCard message={error} onRetry={() => reload(true)} />
          ) : caps?.probe_result === 'unreachable' ? (
            <ErrorCard
              title={t('device.cameraUnreachable')}
              message={caps.probe_error || t('cameraSettings.onvifUnreachable')}
              onRetry={() => reload(true)}
            />
          ) : (
            <>
              <div className="flex gap-4">
                <nav className="w-48 shrink-0 space-y-1">
                  {groups.map((g) => (
                    <button
                      key={g.key}
                      onClick={() => {
                        setGroup(g.key)
                        setActive(g.tabs[0]?.key ?? 'info')
                      }}
                      className={`w-full text-left px-3 py-2 rounded text-sm transition-colors ${
                        g.key === activeGroup.key
                          ? 'bg-[var(--panel-2)] text-[var(--text)]'
                          : 'text-[var(--text-dim)] hover:bg-[var(--panel-2)]/60'
                      }`}
                    >
                      {g.label}
                      <span className="ml-1 text-xs opacity-60">
                        {g.tabs.length}
                      </span>
                    </button>
                  ))}
                  {unavailable.length > 0 && (
                    <p className="pt-3 text-xs text-[var(--text-dim)] leading-relaxed">
                      {t('cameraSettings.unsupportedAreas', { areas: unavailable.join(', ') })}
                    </p>
                  )}
                </nav>

                <div className="flex-1 min-w-0">
                  {tabs.length > 1 && (
                    <Tabs tabs={tabs} active={activeTab} onChange={setActive} />
                  )}
                  <div className="pt-2">
                {activeTab === 'info' && <InfoTab cameraId={camera.id} />}
                {activeTab === 'image' && <ImageTab cameraId={camera.id} />}
                {activeTab === 'video' && <VideoTab cameraId={camera.id} />}
                {activeTab === 'osd' && <OsdTab cameraId={camera.id} />}
                {activeTab === 'ptz' && <PtzTab cameraId={camera.id} />}
                {activeTab === 'motion' && <MotionTab cameraId={camera.id} />}
                {activeTab === 'smart' && <SmartTab cameraId={camera.id} />}
                {activeTab === 'security' && <SecurityTab cameraId={camera.id} />}
                {activeTab === 'services' && <ServicesTab cameraId={camera.id} />}
                {activeTab === 'maintenance' && (
                  <MaintenanceTab cameraId={camera.id} />
                )}
                {activeTab === 'events' && <EventsTab cameraId={camera.id} />}
                {activeTab === 'ai' && <AiTab cameraId={camera.id} />}
                {activeTab === 'users' && <UsersTab cameraId={camera.id} />}
                {activeTab === 'time' && <TimeTab cameraId={camera.id} />}
                {activeTab === 'network' && <NetworkTab cameraId={camera.id} />}
                {activeTab === 'storage' && <StorageTab cameraId={camera.id} />}
                  </div>
                </div>
              </div>
              <p className="text-xs text-[var(--text-dim)] border-t border-[var(--border)] pt-3">
                {t('cameraSettings.neverChangesFooter')}
              </p>
            </>
          )}
        </div>
      )}
    </>
  )
}
