// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

import { useLayoutEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { clsx } from 'clsx'
import {
  Activity,
  Brain,
  CircleDot,
  Clock,
  Cog,
  GripVertical,
  HardDrive,
  ScanEye,
  Server,
  Video,
  X,
  type LucideIcon,
} from 'lucide-react'
import { useDateFormat, useTranslation } from '../../i18n'
import { useCameraStatusConnected } from '../../hooks/useCameraStatus'
import { useCan } from '../../hooks/usePermissions'
import {
  useCameras,
  useCoreHealth,
  useKaiCHealth,
  useMediaMtxHealth,
  useSystemResources,
  useTier0Health,
} from '../../lib/queries'
import { DRAG_HANDLE_CLASS, NO_DRAG_CLASS, formatBytes } from './WidgetFrame'

type Level = 'ok' | 'warn' | 'crit' | 'unknown'

const LEVEL_INK: Record<Level, string> = {
  ok: 'var(--ok)',
  warn: 'var(--warn)',
  crit: 'var(--danger)',
  unknown: 'var(--text-dim)',
}

function Dot({ level, pulse }: { level: Level; pulse?: boolean }) {
  return (
    <span className="relative inline-flex w-2 h-2 shrink-0" aria-hidden="true">
      {pulse && (
        <span className="absolute inset-0 rounded-full animate-ping opacity-60" style={{ background: LEVEL_INK[level] }} />
      )}
      <span className="relative inline-block w-2 h-2 rounded-full" style={{ background: LEVEL_INK[level] }} />
    </span>
  )
}

/** How the chips are drawn. Tall: two lines (icon and label over the
 *  value), when the widget is tall enough. Flat: one line. Full or short
 *  label, whichever fits; "wrap" is short flat chips flowing over lines. */
type ChipMode = { tall: boolean; label: 'full' | 'short'; wrap: boolean }

/** One health signal, as the strip renders it. */
type ChipSpec = { key: string; level: Level; icon: LucideIcon; label: string; short: string; value: string; title?: string; to?: string }

/**
 * A health chip: status dot, icon, a label, the value. The label is the
 * full one ("MEDIA SERVER") where it fits and a short word ("Media")
 * otherwise, with the full one in the tooltip and the accessible name, so
 * a narrow widget still shows every chip rather than clipping the last
 * ones (#1224). Icon and word together: an icon alone beside "Up" or "4/4"
 * did not say what was up.
 */
function Chip({ spec, mode, measure }: { spec: ChipSpec; mode: ChipMode; measure?: boolean }) {
  const { level, label, short, value, title, to, icon: Icon } = spec
  const full = mode.label === 'full'
  const ink = level === 'ok' || level === 'unknown' ? 'var(--text)' : LEVEL_INK[level]
  const name = (
    <span className={clsx('text-[var(--text-dim)]', full ? 'uppercase tracking-wider text-[10px]' : 'text-[11px]')} aria-hidden={!full || undefined}>
      {full ? label : short}
    </span>
  )
  const body = mode.tall ? (
    <span className="flex flex-col justify-center gap-0.5 min-w-0">
      <span className="flex items-center gap-1.5">
        <Dot level={level} />
        <Icon size={13} className="shrink-0 text-[var(--text-dim)]" aria-hidden="true" />
        {name}
      </span>
      <span className="font-mono tabular-nums text-[13px] pl-3.5" style={{ color: ink }}>{value}</span>
    </span>
  ) : (
    <>
      <Dot level={level} />
      <Icon size={13} className="shrink-0 text-[var(--text-dim)]" aria-hidden="true" />
      {name}
      <span className="font-mono tabular-nums text-[11px]" style={{ color: ink }}>{value}</span>
    </>
  )
  const cls = clsx(
    'flex items-center gap-1.5 border-l border-[var(--border)] whitespace-nowrap',
    mode.wrap ? 'h-6 px-2' : 'h-full',
    !mode.wrap && (mode.tall ? 'px-3' : full ? 'px-2.5' : 'px-2'),
  )
  // The measuring copies are never links: they are invisible and inert.
  if (measure) return <div className={cls}>{body}</div>
  const tip = full ? title : [`${label}: ${value}`, title].filter(Boolean).join('\n')
  const content = (
    <>
      {body}
      {!full && <span className="sr-only">{label}</span>}
    </>
  )
  return to ? (
    <Link to={to} title={tip} className={clsx(cls, NO_DRAG_CLASS, 'hover:bg-[var(--panel)]')}>{content}</Link>
  ) : (
    <div title={tip} className={cls}>{content}</div>
  )
}

/** The accelerator a provider list names, in the word an operator uses. */
function acceleratorWord(effective: string): string {
  const first = effective.split(',')[0].trim()
  if (first.startsWith('QNN')) return 'NPU'
  if (first.startsWith('OpenVINO')) return /NPU/.test(effective) ? 'NPU' : 'iGPU'
  if (first.startsWith('CUDA') || first.startsWith('Tensorrt') || first.startsWith('TensorRT')) return 'GPU'
  if (first.startsWith('CPU') || !first) return 'CPU'
  return first.replace('ExecutionProvider', '')
}

/** How long the Clock chip warns after the server's clock was stepped. */
const CLOCK_JUMP_WARN_MS = 60 * 60 * 1000

/** A clock step as an operator reads it: "+10 min", "−45 s", "+2 h 5 min". */
function formatClockStep(deltaSeconds: number): string {
  const sign = deltaSeconds < 0 ? '−' : '+'
  const s = Math.round(Math.abs(deltaSeconds))
  if (s < 60) return `${sign}${s} s`
  const m = Math.round(s / 60)
  if (m < 60) return `${sign}${m} min`
  const h = Math.floor(m / 60)
  const rest = m % 60
  return `${sign}${h} h${rest ? ` ${rest} min` : ''}`
}

function formatUptime(s: number): string {
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`
}

/**
 * Every service-health signal the dashboard shows, and the verdict over
 * them. Shared by the strip and by the compact alert that stands in for it
 * when an operator has hidden the strip, so both always agree.
 */
/** The server refused the read: the account lacks the permission. */
function isForbidden(error: unknown): boolean {
  return (error as { response?: { status?: number } } | null)?.response?.status === 403
}

function useServiceHealth() {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const core = useCoreHealth()
  const mtx = useMediaMtxHealth()
  // The AI engine and the detect-pipeline are read with ai.view. An account
  // without it (a Viewer) got 403 on both, which read as "AI Unavailable"
  // and a Degraded site on a healthy one. Such an account is not asked and
  // gets no chips for them: what it cannot see is not a fault. A 403 counts
  // the same way, for when the permissions are not known yet.
  const canAi = useCan('ai.view')
  const kaic = useKaiCHealth(canAi !== false)
  const cams = useCameras()
  const res = useSystemResources()
  const tier0 = useTier0Health(canAi !== false)
  const aiHidden = canAi === false || isForbidden(kaic.error) || isForbidden(tier0.error)
  const socketUp = useCameraStatusConnected()

  const coreLevel: Level = core.isError ? 'crit' : core.data ? 'ok' : 'unknown'
  const mtxLevel: Level = mtx.isError || (mtx.data && mtx.data.status !== 'ok') ? 'crit' : mtx.data ? 'ok' : 'unknown'
  // The AI engine is optional to recording and live view, so its outage is
  // a warning, and it does not pull the overall verdict down on its own.
  const aiLevel: Level = aiHidden ? 'unknown' : kaic.isError || kaic.data?.kai_c_status === 'error' ? 'warn' : kaic.data ? 'ok' : 'unknown'
  const eventsLevel: Level = socketUp ? 'ok' : 'warn'

  const list = cams.data?.cameras ?? []
  const recording = list.filter((c) => c.recording_state === 'recording').length
  const stalled = list.filter((c) => c.recording_state === 'stalled' || c.recording_state === 'degraded').length
  const recLevel: Level = !cams.data ? 'unknown' : stalled > 0 ? 'warn' : 'ok'

  const disk = res.data?.disk
  const thr = res.data?.thresholds
  // Disk rotation: core is deleting the oldest recordings to keep its
  // headroom. That is the normal state of a recorder, not a degradation:
  // recording continues and the tile says "rotating" with the effective
  // retention in its tooltip. The disk is a WARNING when free space is a
  // margin under the floor (rotation not keeping up — the same line the
  // server's disk_low alert uses), when the floor cannot be reached because
  // the disk is full of other data, or past a threshold the operator set.
  const rotation = res.data?.rotation ?? null
  // Full of other data: deleting recordings cannot make room, so core keeps
  // only the last minutes of footage. The operator has to free space.
  const fullOfOtherData = !!(rotation?.unreachable || rotation?.target_unreachable)
  const freeGb = disk ? disk.free / 1024 ** 3 : null
  const alarmGb = thr?.disk_min_free_gb ?? thr?.disk_alarm_gb ?? null
  const diskAlert = (res.data?.active_alerts ?? []).some((a) => a.alert_type === 'disk_low')
  const diskLevel: Level = !disk || freeGb == null
    ? (res.data?.disk_error ? 'crit' : 'unknown')
    : disk.percent >= 98 || freeGb < 2 ? 'crit'
      : diskAlert || fullOfOtherData
        || (alarmGb != null && freeGb < alarmGb)
        || (thr?.disk_used_percent_threshold != null && disk.percent >= thr.disk_used_percent_threshold) ? 'warn'
        : 'ok'
  // CPU / memory alerts; the disk ones are the Storage tile's.
  const resourceAlerts = (res.data?.active_alerts ?? []).filter((a) => !a.alert_type.startsWith('disk_')).length
  const rotationText = rotation
    ? fullOfOtherData
      ? rotation.kept_minutes != null
        ? t('dashboard.health.rotationKeptMinutes', { minutes: rotation.kept_minutes })
        : t('dashboard.health.rotationUnreachable', { gb: rotation.min_free_gb ?? '' })
      : rotation.effective_retention_hours != null
        ? t('dashboard.health.rotating', { hours: Math.round(rotation.effective_retention_hours) })
        : t('dashboard.health.rotatingShort')
    : null

  // The detect-pipeline: a stack whose detector is down, idle, or on CPU
  // after asking for an accelerator looked healthy everywhere on this bar
  // for an hour (Ventuno Q, 2026-11-01). It is its own chip, and a dead
  // pipeline is an outage: every alarm, app and search rides on it.
  const t0 = tier0.data
  const t0Backend = t0?.backend ?? null
  const detLevel: Level = aiHidden ? 'unknown' : tier0.isError
    ? 'warn'
    : !t0 ? 'unknown'
      : !t0.available ? (t0.reason === 'disabled' ? 'unknown' : 'crit')
        : t0.mode === 'not_running' || t0Backend?.fallback ? 'warn'
          : (t0.health && t0.health.workers_total > 0 && t0.health.workers_up < t0.health.workers_total) ? 'warn' : 'ok'
  const detValue =
    !t0 ? '…'
      : !t0.available ? (t0.reason === 'disabled' ? t('dashboard.health.off') : t('dashboard.health.down'))
        : t0Backend?.fallback ? t('dashboard.health.cpuFallback')
          : t0.mode === 'not_running' ? t('dashboard.health.noFrames')
            : [t0.health ? `${t0.health.workers_up}/${t0.health.workers_total}` : '', t0Backend ? acceleratorWord(t0Backend.effective) : '']
              .filter(Boolean).join(' · ')
  const detTitle = t0Backend
    ? (t0Backend.requested
        ? t('healthBar.backendRequestedInUse', { requested: t0Backend.requested, effective: t0Backend.effective || 'CPUExecutionProvider' })
        : t('healthBar.backendInUse', { effective: t0Backend.effective || 'CPUExecutionProvider' }))
    : t0?.reason === 'unreachable' ? t('dashboard.health.detectionDownHint') : undefined

  // The server's clock (#1023). Recording times, MFA codes and certificates
  // all ride on it: unsynchronised is a standing warning, a step is one for
  // an hour after it (streams were reconnected, but footage from just before
  // carries the old time). No chip when sync cannot be known (Docker
  // Desktop / WSL2, whose host sets the clock) and nothing has stepped it.
  const clock = core.data?.clock
  const jump = clock?.last_jump ?? null
  const serverNow = core.data?.server_time ? Date.parse(core.data.server_time) : NaN
  const jumpRecent = jump != null && Number.isFinite(serverNow)
    && Math.abs(serverNow - Date.parse(jump.at)) < CLOCK_JUMP_WARN_MS
  const clockLevel: Level = !clock ? 'unknown'
    : clock.synchronized === false || jumpRecent ? 'warn'
      : clock.synchronized ? 'ok' : 'unknown'
  const showClock = clock != null && (clock.synchronized != null || jump != null)
  const clockValue = jumpRecent && jump
    ? t('dashboard.health.clockChanged', { delta: formatClockStep(jump.delta_seconds) })
    : clock?.synchronized === false ? t('dashboard.health.clockNotSynced')
      : clock?.synchronized ? t('dashboard.health.clockSynced') : '…'
  const clockTitle = [
    clock?.synchronized === false ? t('dashboard.health.clockNotSyncedHint') : null,
    jump
      ? t('dashboard.health.clockChangedHint', {
          delta: formatClockStep(jump.delta_seconds),
          time: fmt.dateTime(jump.at),
          n: jump.streams_restarted,
        })
      : null,
  ].filter(Boolean).join('\n\n') || undefined

  const problems: string[] = []
  if (coreLevel === 'crit') problems.push(t('dashboard.health.coreApi'))
  if (mtxLevel === 'crit') problems.push(t('dashboard.health.mediaServer'))
  if (diskLevel === 'crit') problems.push(t('dashboard.health.storage'))
  if (detLevel === 'crit') problems.push(t('dashboard.health.detection'))
  const warnings: string[] = []
  if (detLevel === 'warn') warnings.push(`${t('dashboard.health.detection')}: ${detValue}`)
  if (stalled > 0) warnings.push(t('dashboard.health.recording'))
  if (diskLevel === 'warn') warnings.push(rotationText && fullOfOtherData ? rotationText : t('dashboard.health.storage'))
  if (resourceAlerts > 0) warnings.push(t('dashboard.health.resources'))
  if (!socketUp) warnings.push(t('dashboard.health.liveEvents'))
  if (clockLevel === 'warn') warnings.push(`${t('dashboard.health.clock')}: ${clockValue}`)
  // A background loop (recording watchdog, retention, status checks…) that
  // stopped. Nothing is drawn while all run, as with the clock.
  const stoppedTasks = res.data?.background_tasks?.stopped ?? []
  if (stoppedTasks.length) warnings.push(t('dashboard.health.background'))

  const overall: Level = problems.length ? 'crit' : warnings.length ? 'warn' : coreLevel === 'unknown' ? 'unknown' : 'ok'
  const verdict =
    overall === 'crit' ? t('dashboard.health.outage')
      : overall === 'warn' ? t('dashboard.health.degraded')
        : overall === 'ok' ? t('dashboard.health.operational')
          : t('dashboard.health.checking')
  const detail = (problems.length ? problems : warnings).join(' · ')


  const chips: ChipSpec[] = [
    {
      key: 'core',
      level: coreLevel,
      short: t('dashboard.health.short.core'),
      icon: Server,
      label: t('dashboard.health.coreApi'),
      value: coreLevel === 'crit' ? t('dashboard.health.unreachable') : core.data?.version ? `v${core.data.version}` : '…',
      title: core.data?.uptime_s != null ? `${t('dashboard.health.uptime')} ${formatUptime(core.data.uptime_s)}` : undefined,
    },
    {
      key: 'media',
      level: mtxLevel,
      short: t('dashboard.health.short.media'),
      icon: Video,
      label: t('dashboard.health.mediaServer'),
      value: mtxLevel === 'crit' ? t('dashboard.health.down') : mtxLevel === 'ok' ? t('dashboard.health.up') : '…',
      to: '/settings',
    },
    {
      key: 'ai',
      level: aiLevel,
      short: t('dashboard.health.short.ai'),
      icon: Brain,
      label: t('dashboard.health.aiEngine'),
      value: aiLevel === 'warn' ? t('dashboard.health.unavailable') : aiLevel === 'ok' ? t('dashboard.health.up') : '…',
      title: kaic.data?.message ?? undefined,
      to: '/ai-adapters',
    },
    {
      key: 'detection',
      level: detLevel,
      short: t('dashboard.health.short.detection'),
      icon: ScanEye,
      label: t('dashboard.health.detection'),
      value: detValue,
      title: detTitle,
      to: '/ai-adapters',
    },
    {
      key: 'events',
      level: eventsLevel,
      short: t('dashboard.health.short.events'),
      icon: Activity,
      label: t('dashboard.health.liveEvents'),
      value: socketUp ? t('dashboard.health.streaming') : t('dashboard.health.reconnecting'),
      title: socketUp ? undefined : t('dashboard.reconnectingHint'),
    },
    {
      key: 'recording',
      level: recLevel,
      short: t('dashboard.health.short.recording'),
      icon: CircleDot,
      label: t('dashboard.health.recording'),
      value: cams.data ? `${recording}/${list.length}${stalled ? ` · ${stalled} ${t('dashboard.stalled')}` : ''}` : '…',
      to: '/cameras',
    },
    {
      key: 'storage',
      level: diskLevel,
      short: t('dashboard.health.short.storage'),
      icon: HardDrive,
      label: t('dashboard.health.storage'),
      value: disk ? `${formatBytes(disk.free)} ${t('dashboard.free')}${rotation ? ` · ${t('dashboard.health.rotatingShort')}` : ''}` : diskLevel === 'crit' ? t('dashboard.health.error') : '…',
      title: rotation?.description ?? (disk ? `${disk.path} · ${Math.round(disk.percent)}% ${t('dashboard.used')}` : res.data?.disk_error ?? undefined),
    },
  ]
  const shown = aiHidden ? chips.filter((c) => c.key !== 'ai' && c.key !== 'detection') : chips
  if (showClock) {
    shown.push({ key: 'clock', level: clockLevel, icon: Clock, short: t('dashboard.health.short.clock'), label: t('dashboard.health.clock'), value: clockValue, title: clockTitle })
  }
  if (stoppedTasks.length) {
    shown.push({
      key: 'background',
      level: 'warn',
      icon: Cog,
      short: t('dashboard.health.short.background'),
      label: t('dashboard.health.background'),
      value: t('dashboard.health.tasksStopped', { n: stoppedTasks.length }),
      title: stoppedTasks.map((s) => s.description).join('\n\n'),
      to: '/alerts-incidents?source=system',
    })
  }

  return { overall, verdict, detail, chips: shown }
}

/** Below this height the widget draws flat, one-line chips. */
const TALL_MIN_PX = 52

/**
 * Pick how the chips are laid out from what fits: full labels if they fit,
 * short words if those do, and otherwise short chips wrapping onto more
 * lines; two-line tiles when the widget is tall enough. Measured, not
 * breakpoints, because what fits depends on the language and the values
 * (a stalled count, a clock warning). Invisible copies of each rendering
 * are measured, so the choice never depends on the mode it is in and
 * cannot flip-flop.
 */
function useChipMode(allowTall: boolean) {
  const rowRef = useRef<HTMLDivElement>(null)
  const refs = {
    tallFull: useRef<HTMLDivElement>(null),
    tallShort: useRef<HTMLDivElement>(null),
    flatFull: useRef<HTMLDivElement>(null),
    flatShort: useRef<HTMLDivElement>(null),
  }
  const [mode, setMode] = useState<ChipMode>({ tall: false, label: 'full', wrap: false }) // i18n-ignore: layout mode, not text
  useLayoutEffect(() => {
    const row = rowRef.current
    const els = [refs.tallFull.current, refs.tallShort.current, refs.flatFull.current, refs.flatShort.current]
    if (!row || els.some((e) => !e)) return
    const [tf, ts, ff, fs] = els as HTMLDivElement[]
    const decide = () => {
      const w = row.clientWidth
      const tall = allowTall && row.clientHeight >= TALL_MIN_PX
      const next: ChipMode = tall
        ? tf.offsetWidth <= w ? { tall, label: 'full', wrap: false } // i18n-ignore: layout modes, not text
          : ts.offsetWidth <= w ? { tall, label: 'short', wrap: false }
            : { tall: false, label: 'short', wrap: true } // i18n-ignore
        : ff.offsetWidth <= w ? { tall, label: 'full', wrap: false }
          : fs.offsetWidth <= w ? { tall, label: 'short', wrap: false } // i18n-ignore
            : { tall: false, label: 'short', wrap: true }
      setMode((p) => (p.tall === next.tall && p.label === next.label && p.wrap === next.wrap ? p : next))
    }
    decide()
    const ro = new ResizeObserver(decide)
    ro.observe(row)
    els.forEach((e) => ro.observe(e!))
    return () => ro.disconnect()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [allowTall])
  return { rowRef, refs, mode }
}

/**
 * Service health, as a dashboard widget: whether the core, the media
 * server and the AI engine answer, whether live status is flowing, and how
 * recording and storage are doing. It starts on top of the grid because it
 * is the one thing an operator must see first, but like any widget it can
 * be moved, resized or removed (#1226); HealthAlert keeps a problem on
 * screen when it is gone. No title bar: in Customise mode a grip on its
 * left edge drags it and a cross on its right removes it.
 *
 * autoHeight: the stacked (phone) dashboard, where the widget takes the
 * height of its content instead of a grid cell's.
 */
export function HealthBar({ editing, onRemove, autoHeight }: { editing?: boolean; onRemove?: () => void; autoHeight?: boolean }) {
  const { t } = useTranslation()
  const { overall, verdict, detail, chips } = useServiceHealth()
  const { rowRef, refs, mode } = useChipMode(!autoHeight)

  return (
    // A container, so a narrow widget (phone, split screen) moves the chips
    // onto a line of their own. Framed like the other widgets.
    <div
      className={clsx(
        '@container border bg-[var(--panel-2)] relative overflow-hidden',
        autoHeight ? '' : 'h-full',
        editing ? 'border-[color-mix(in_oklab,var(--accent)_55%,var(--border))]' : 'border-[var(--border)]',
      )}
    >
      <div className={clsx('flex items-stretch @max-[640px]:flex-wrap', autoHeight ? 'min-h-11' : 'h-full')}>
        {editing && (
          <div
            className={clsx(DRAG_HANDLE_CLASS, 'shrink-0 flex items-center px-1 cursor-move select-none border-r border-[var(--border)] bg-[color-mix(in_oklab,var(--bg-2)_55%,var(--panel-2))]')}
            title={t('dashboard.w.health')}
          >
            <GripVertical size={13} className="text-[var(--text-dim)]" aria-hidden="true" />
          </div>
        )}
        <div
          className="flex items-center gap-2.5 pl-3 pr-4 py-1 min-w-0 shrink-0 @max-[640px]:flex-1 @max-[640px]:shrink"
          style={{ boxShadow: editing ? undefined : `inset 3px 0 0 ${LEVEL_INK[overall]}` }}
          role="status"
          aria-live="polite"
        >
          <Dot level={overall} pulse={overall === 'crit'} />
          <div className="leading-tight min-w-0">
            <div className={clsx('font-semibold text-[var(--text)] whitespace-nowrap truncate', mode.tall ? 'text-[15px]' : 'text-[13px]')}>{verdict}</div>
            <div className="text-[10.5px] text-[var(--text-dim)] truncate max-w-[18rem]">
              {detail || t('dashboard.health.allServices')}
            </div>
          </div>
        </div>

        <div
          ref={rowRef}
          className={clsx(
            'flex-1 min-w-0 flex items-stretch',
            mode.wrap ? 'flex-wrap content-center overflow-y-auto' : 'overflow-hidden',
            '@max-[640px]:order-last @max-[640px]:basis-full @max-[640px]:border-t @max-[640px]:border-[var(--border)]',
          )}
        >
          {chips.map((c) => <Chip key={c.key} spec={c} mode={mode} />)}
        </div>

        {editing && onRemove && (
          <div className={clsx(NO_DRAG_CLASS, 'ml-auto shrink-0 flex items-center px-1.5 border-l border-[var(--border)]')}>
            <button
              type="button"
              onClick={onRemove}
              className="p-1 text-[var(--text-dim)] hover:text-[var(--danger)] hover:bg-[var(--panel)]"
              title={t('dashboard.removeWidget')}
              aria-label={t('dashboard.removeWidget')}
            >
              <X size={13} />
            </button>
          </div>
        )}
      </div>

      {/* The renderings, measured off-screen to pick the mode. */}
      <div className="absolute left-0 top-0 h-0 overflow-hidden invisible pointer-events-none" aria-hidden="true" inert>
        <div ref={refs.tallFull} className="flex w-max h-14">
          {chips.map((c) => <Chip key={c.key} spec={c} mode={{ tall: true, label: 'full', wrap: false }} measure />) /* i18n-ignore: layout mode */}
        </div>
        <div ref={refs.tallShort} className="flex w-max h-14">
          {chips.map((c) => <Chip key={c.key} spec={c} mode={{ tall: true, label: 'short', wrap: false }} measure />) /* i18n-ignore */}
        </div>
        <div ref={refs.flatFull} className="flex w-max h-11">
          {chips.map((c) => <Chip key={c.key} spec={c} mode={{ tall: false, label: 'full', wrap: false }} measure />) /* i18n-ignore */}
        </div>
        <div ref={refs.flatShort} className="flex w-max h-11">
          {chips.map((c) => <Chip key={c.key} spec={c} mode={{ tall: false, label: 'short', wrap: false }} measure />) /* i18n-ignore */}
        </div>
      </div>
    </div>
  )
}

/**
 * What stands in for the health widget when an operator has removed it:
 * nothing while all is well, and a one-line verdict naming what is wrong
 * otherwise, so taking the widget off never hides an outage (#1226).
 */
export function HealthAlert({ className }: { className?: string }) {
  const { verdict, detail, overall } = useServiceHealth()
  if (overall !== 'warn' && overall !== 'crit') return null
  return (
    <div
      className={clsx('flex items-center gap-2.5 pl-3 pr-3 py-1.5 min-w-0 border border-[var(--border)] bg-[var(--panel-2)]', className)}
      style={{ boxShadow: `inset 3px 0 0 ${LEVEL_INK[overall]}` }}
      role="status"
      aria-live="polite"
    >
      <Dot level={overall} pulse={overall === 'crit'} />
      <span className="text-[12px] font-semibold text-[var(--text)] whitespace-nowrap">{verdict}</span>
      {detail && <span className="text-[11px] min-w-0 truncate" style={{ color: LEVEL_INK[overall] }} title={detail}>{detail}</span>}
    </div>
  )
}
