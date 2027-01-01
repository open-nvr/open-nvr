// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

import { useMemo, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { Activity, Bell, Camera, Cpu, HardDrive, MemoryStick, Video } from 'lucide-react'
import { clsx } from 'clsx'
import { useTranslation } from '../../../i18n'
import {
  useCameras,
  useSystemResources,
  useSystemResourcesHistory,
  useUnackedAlerts,
  type HardwareDevice,
  type SystemResourcesResp,
} from '../../../lib/queries'
import { Sparkline } from '../../../components/ui/stats'
import { coresText, deviceText, shortSizes } from '../hardware'
import { WidgetFrame, cameraState, formatBytes, type CamState, STATE_INK } from '../WidgetFrame'

type Tone = 'ok' | 'warn' | 'crit' | 'neutral'
const TONE_INK: Record<Tone, string> = {
  ok: 'var(--text)',
  neutral: 'var(--text)',
  warn: 'var(--warn)',
  crit: 'var(--danger)',
}

function Tile({
  icon,
  label,
  value,
  unit,
  detail,
  detailTitle,
  sub,
  tone = 'neutral',
  onClick,
  children,
  className,
}: {
  icon: ReactNode
  label: string
  value: ReactNode
  unit?: string
  /** How big the thing is ("14 cores"). Beside the figure, not under it: the
   *  `sub` line is dropped on a short screen and this must not be. */
  detail?: string
  detailTitle?: string
  sub?: ReactNode
  tone?: Tone
  onClick?: () => void
  children?: ReactNode
  className?: string
}) {
  const Comp = onClick ? 'button' : 'div'
  return (
    <Comp
      type={onClick ? 'button' : undefined}
      onClick={onClick}
      className={clsx(
        'vital-tile relative flex flex-col min-w-0 min-h-0 text-left px-3 py-1.5 bg-[var(--panel-2)] overflow-hidden',
        onClick && 'hover:bg-[color-mix(in_oklab,var(--panel)_60%,var(--panel-2))] transition-colors',
        className,
      )}
      style={tone === 'warn' || tone === 'crit' ? { boxShadow: `inset 0 2px 0 ${TONE_INK[tone]}` } : undefined}
    >
      <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-[0.12em] text-[var(--text-dim)]">
        <span className="shrink-0 flex">{icon}</span>
        <span className="truncate">{label}</span>
      </div>
      <div className="flex items-baseline gap-1 mt-0.5" title={detailTitle ?? detail}>
        <span className="vital-value font-mono tabular-nums text-[22px] @3xl:text-[26px] leading-none font-semibold" style={{ color: TONE_INK[tone] }}>
          {value}
        </span>
        {unit && <span className="font-mono text-[11px] text-[var(--text-dim)] whitespace-nowrap">{unit}</span>}
        {detail && (
          <span className="ml-auto pl-1 min-w-0 truncate font-mono tabular-nums text-[10.5px] text-[var(--text-dim)]">
            {detail}
          </span>
        )}
      </div>
      {sub && <div className="vital-sub text-[10.5px] text-[var(--text-dim)] mt-1 truncate">{sub}</div>}
      {children && <div className="vital-extra mt-auto pt-1 min-h-0">{children}</div>}
    </Comp>
  )
}

/** Stacked segment bar: one fill per state, a 2px gap between fills. */
function SegmentBar({ parts }: { parts: { key: string; value: number; ink: string; label: string }[] }) {
  const total = parts.reduce((s, p) => s + p.value, 0)
  if (!total) return <div className="h-1.5 bg-[var(--bg-2)]" />
  return (
    <div className="flex h-1.5 gap-[2px]" role="img" aria-label={parts.map((p) => `${p.value} ${p.label}`).join(', ')}>
      {parts.filter((p) => p.value > 0).map((p) => (
        <div key={p.key} title={`${p.value} ${p.label}`} style={{ flexGrow: p.value, background: p.ink }} />
      ))}
    </div>
  )
}

function Meter({ percent, warnAt, critAt = 98 }: { percent: number | null | undefined; warnAt?: number | null; critAt?: number }) {
  const p = percent == null || !Number.isFinite(percent) ? 0 : Math.max(0, Math.min(100, percent))
  const ink = p >= critAt ? 'var(--danger)' : warnAt != null && p >= warnAt ? 'var(--warn)' : 'var(--accent)'
  return (
    <div className="relative h-1.5 bg-[var(--bg-2)]">
      <div className="absolute inset-y-0 left-0" style={{ width: `${Math.max(1.5, p)}%`, background: ink }} />
      {warnAt != null && (
        <div className="absolute -top-0.5 -bottom-0.5 w-px bg-[var(--text-dim)] opacity-70" style={{ left: `${warnAt}%` }} title={`${warnAt}%`} />
      )}
    </div>
  )
}

/** A tile's sparkline. Until there are two samples (just after a restart) it
 *  is a dashed baseline: the sparkline's own sentence wraps out of the tile. */
function Trend({ points }: { points: (number | null)[] }) {
  const { t } = useTranslation()
  if (points.filter((v) => v != null && Number.isFinite(v)).length < 2) {
    return (
      <div className="h-4 flex items-center" title={t('shared.notEnoughSamples')}>
        <div className="w-full border-t border-dashed border-[var(--text-dim)] opacity-50" />
      </div>
    )
  }
  return <div className="text-[var(--accent)]"><Sparkline points={points} height={16} /></div>
}

type Accelerator = NonNullable<SystemResourcesResp['accelerators']>[number]
type AccelTileProps = { kind: 'gpu' | 'npu'; live?: Accelerator; devices: HardwareDevice[]; points: (number | null)[] }

const pct = (v: number | null | undefined) => (v == null || !Number.isFinite(v) ? '—' : String(Math.round(v)))
const level = (v: number | null | undefined, warn?: number | null): Tone =>
  v == null ? 'neutral' : v >= 95 ? 'crit' : warn != null && v >= warn ? 'warn' : 'neutral'

/** A GPU or NPU the machine has: how busy it is, or that detection leaves it idle. */
function AccelTile({ kind, live, devices, points }: AccelTileProps) {
  const { t } = useTranslation()
  const names = deviceText(devices, t('dashboard.hw.idle')) || live?.name
  const queued = (live?.inflight ?? 0) > 1.05
  return (
    <Tile
      icon={<Cpu size={12} />}
      label={kind.toUpperCase()}
      value={live ? pct(live.busy_percent) : t('dashboard.hw.idle')}
      unit={live ? '%' : undefined}
      detail={devices.map((d) => d.name).join(', ') || live?.name}
      detailTitle={live ? names : `${names}. ${t('dashboard.hw.idleHint')}`}
      tone={queued ? 'crit' : level(live?.busy_percent, 90)}
      sub={live && [
        // The share is inference time over wall time and caps at 100.
        // Above one request in flight the producers are queued behind
        // each other, which the capped number cannot show.
        ...(queued ? [t('dashboard.npuQueued', { n: live.inflight!.toFixed(1) })] : []),
        ...live.users.map((u) => `${u.name} ${Math.round(Math.min(u.percent, 100))}%`),
      ].join(' · ')}
    >
      {live && <Trend points={points} />}
    </Tile>
  )
}

/**
 * The headline numbers, one tile each, sized to read from across a room:
 * camera fleet, recording, CPU, GPU and NPU where the machine has one,
 * memory, storage, open alarms. The hardware tiles say how much there is as
 * well as how much is used: a percentage alone hides the size. Every tile
 * leads to the page where the operator can act on it.
 */
export function VitalsWidget({ editing, onRemove }: { editing?: boolean; onRemove?: () => void }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const cams = useCameras()
  const res = useSystemResources()
  const hist = useSystemResourcesHistory(60)
  const alarms = useUnackedAlerts()

  const list = cams.data?.cameras ?? []
  const byState = useMemo(() => {
    const agg: Record<CamState, number> = { online: 0, degraded: 0, offline: 0, error: 0 }
    for (const c of list) agg[cameraState(c)]++
    return agg
  }, [list])
  const recording = list.filter((c) => c.recording_state === 'recording').length
  const stalled = list.filter((c) => c.recording_state === 'stalled' || c.recording_state === 'degraded').length
  const recOff = list.length - recording - stalled

  const cpu = res.data?.cpu_percent
  const mem = res.data?.memory
  const disk = res.data?.disk
  const thr = res.data?.thresholds
  const cpuPts = (hist.data ?? []).map((p) => p.cpu_percent)
  const accel = res.data?.accelerators ?? []
  const hw = res.data?.hardware
  const accelTiles = ([
    { kind: 'gpu', live: accel.find((a) => a.kind === 'gpu'), devices: hw?.gpus ?? [], points: (hist.data ?? []).map((p) => p.gpu_percent ?? null) },
    { kind: 'npu', live: accel.find((a) => a.kind === 'npu'), devices: hw?.npus ?? [], points: (hist.data ?? []).map((p) => p.npu_percent ?? null) },
  ] satisfies AccelTileProps[]).filter((a) => a.live || a.devices.length)
  const cores = coresText(hw, t)
  const freeOf = (free: number, total: number) =>
    `${formatBytes(free)} ${t('dashboard.free')} ${t('dashboard.of')} ${formatBytes(total)}`
  const memPts = (hist.data ?? []).map((p) => p.memory_percent)

  const alarmList = alarms.data?.alerts ?? []
  const critical = alarmList.filter((a) => a.severity === 'critical').length
  const high = alarmList.filter((a) => a.severity === 'high').length
  const unacked = alarms.data?.unacked_count ?? 0

  return (
    <WidgetFrame icon={<Activity size={13} />} title={t('dashboard.w.vitals')} editing={editing} onRemove={onRemove}>
      {/* Six tiles, plus one each for a GPU and an NPU: one row when wide,
          and when narrow 3+3, 4+3 with the last tile spanning the gap, or
          4+4, so no empty cell shows the border colour. */}
      <div
        className={clsx(
          'absolute inset-0 grid auto-rows-fr gap-px bg-[var(--border)]',
          accelTiles.length === 2 ? 'grid-cols-4 @4xl:grid-cols-8'
            : accelTiles.length === 1 ? 'grid-cols-4 @4xl:grid-cols-7'
              : 'grid-cols-3 @4xl:grid-cols-6',
        )}
      >
        <Tile
          icon={<Camera size={12} />}
          label={t('dashboard.camerasOnline')}
          value={cams.data ? byState.online : '—'}
          unit={cams.data ? `/ ${list.length}` : undefined}
          tone={byState.error || byState.offline ? 'warn' : 'neutral'}
          sub={cams.data
            ? [
                byState.degraded ? `${byState.degraded} ${t('dashboard.statusDegraded').toLowerCase()}` : null,
                byState.offline ? `${byState.offline} ${t('dashboard.statusOffline').toLowerCase()}` : null,
                byState.error ? `${byState.error} ${t('dashboard.statusError').toLowerCase()}` : null,
              ].filter(Boolean).join(' · ') || t('dashboard.allOnline')
            : undefined}
          onClick={() => navigate('/cameras')}
        >
          <SegmentBar parts={[
            { key: 'online', value: byState.online, ink: STATE_INK.online, label: t('dashboard.statusOnline') },
            { key: 'degraded', value: byState.degraded, ink: STATE_INK.degraded, label: t('dashboard.statusDegraded') },
            { key: 'offline', value: byState.offline, ink: STATE_INK.offline, label: t('dashboard.statusOffline') },
            { key: 'error', value: byState.error, ink: STATE_INK.error, label: t('dashboard.statusError') },
          ]} />
        </Tile>

        <Tile
          icon={<Video size={12} />}
          label={t('dashboard.recordingNow')}
          value={cams.data ? recording : '—'}
          unit={cams.data ? `/ ${list.length}` : undefined}
          tone={stalled ? 'warn' : 'neutral'}
          sub={stalled ? `${stalled} ${t('dashboard.stalled')}` : recOff ? `${recOff} ${t('dashboard.notRecording')}` : t('dashboard.allRecording')}
          onClick={() => navigate('/playback/sync')}
        >
          <SegmentBar parts={[
            { key: 'rec', value: recording, ink: 'var(--ok)', label: t('dashboard.recordingNow') },
            { key: 'stalled', value: stalled, ink: 'var(--warn)', label: t('dashboard.stalled') },
            { key: 'off', value: recOff, ink: 'var(--text-dim)', label: t('dashboard.notRecording') },
          ]} />
        </Tile>

        <Tile
          icon={<Cpu size={12} />}
          label="CPU" // i18n-ignore
          value={pct(cpu)}
          unit="%"
          detail={cores[0]}
          detailTitle={[hw?.cpu_model, cores.join(' / ')].filter(Boolean).join(' · ')}
          tone={level(cpu, thr?.cpu_percent_threshold)}
          sub={res.data?.load_avg ? `${t('dashboard.load')} ${res.data.load_avg.map((v) => v.toFixed(1)).join(' ')}` : res.data?.monitoring_available === false ? t('dashboard.monitoringOff') : undefined}
        >
          <Trend points={cpuPts} />
        </Tile>

        {accelTiles.map((a) => <AccelTile key={a.kind} {...a} />)}

        <Tile
          icon={<MemoryStick size={12} />}
          label={t('dashboard.memory')}
          value={pct(mem?.percent)}
          unit="%"
          tone={level(mem?.percent, thr?.memory_percent_threshold)}
          detail={mem ? `${shortSizes(mem.total, mem.total - mem.used).join(' / ')} ${t('dashboard.free')}` : undefined}
          detailTitle={mem ? freeOf(mem.total - mem.used, mem.total) : undefined}
        >
          <Trend points={memPts} />
        </Tile>

        <Tile
          icon={<HardDrive size={12} />}
          label={t('dashboard.recordingsDisk')}
          value={disk ? formatBytes(disk.free).split(' ')[0] : '—'}
          unit={disk ? `${formatBytes(disk.free).split(' ')[1]} ${t('dashboard.free')}` : undefined}
          tone={disk ? (disk.percent >= 98 ? 'crit' : thr?.disk_used_percent_threshold != null && disk.percent >= thr.disk_used_percent_threshold ? 'warn' : 'neutral') : res.data?.disk_error ? 'crit' : 'neutral'}
          detail={disk ? `/ ${shortSizes(disk.total)[0]}` : undefined}
          detailTitle={disk ? freeOf(disk.free, disk.total) : undefined}
          sub={disk ? `${Math.round(disk.percent)}% ${t('dashboard.used')}` : res.data?.disk_error ?? undefined}
        >
          <Meter percent={disk?.percent} warnAt={thr?.disk_used_percent_threshold} />
        </Tile>

        <Tile
          icon={<Bell size={12} />}
          label={t('dashboard.openAlarms')}
          value={alarms.data ? unacked : '—'}
          tone={critical ? 'crit' : high ? 'warn' : 'neutral'}
          sub={alarms.data
            ? (critical || high
              ? [critical ? `${critical} ${t('dashboard.sevCritical')}` : null, high ? `${high} ${t('dashboard.sevHigh')}` : null].filter(Boolean).join(' · ')
              : unacked ? t('dashboard.lowSeverityOnly') : t('dashboard.allClear'))
            : undefined}
          onClick={() => navigate('/alerts-incidents')}
          className={accelTiles.length === 1 ? 'col-span-2 @4xl:col-span-1' : undefined}
        />
      </div>
    </WidgetFrame>
  )
}
