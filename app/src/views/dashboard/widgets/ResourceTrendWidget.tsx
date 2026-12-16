// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

import { useMemo, useState } from 'react'
import { Gauge } from 'lucide-react'
import { clsx } from 'clsx'
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { useTranslation, useDateFormat } from '../../../i18n'
import { useSystemResources, useSystemResourcesHistory, type SystemResourcesResp } from '../../../lib/queries'
import { Skeleton } from '../../../components/ui'
import { coresText, deviceText } from '../hardware'
import { WidgetFrame, MiniSegment, CHART_TOOLTIP_STYLE, formatBytes } from '../WidgetFrame'

const RANGES = [60, 360, 1440] as const
type Range = (typeof RANGES)[number]

const DETAILS_KEY = 'opennvr.dashboard.resources.details'

/**
 * What the machine has and how much of it is left: CPU cores, free memory,
 * free recordings disk, and the GPU and NPU whether or not detection uses
 * them. Vitals has the headline sizes, so this shows only when asked for.
 */
function HardwareStrip({ res }: { res: SystemResourcesResp }) {
  const { t } = useTranslation()
  const { hardware: hw, memory, disk } = res
  const free = (freeBytes: number, total: number) =>
    `${formatBytes(freeBytes)} ${t('dashboard.free')} ${t('dashboard.of')} ${formatBytes(total)}`
  const cpu = coresText(hw, t).join(' / ')

  const items: { label: string; value: string; title?: string }[] = []
  if (cpu) items.push({ label: 'CPU', value: cpu, title: hw?.cpu_model ?? undefined })
  if (memory) items.push({ label: t('dashboard.memory'), value: free(memory.total - memory.used, memory.total) })
  if (disk) items.push({ label: t('dashboard.disk'), value: free(disk.free, disk.total), title: disk.path })
  if (hw) {
    for (const [label, devices] of [['GPU', hw.gpus], ['NPU', hw.npus]] as const) {
      items.push({
        label,
        value: devices.length ? deviceText(devices, t('dashboard.hw.idle')) : t('dashboard.hw.notDetected'),
        title: devices.length ? t('dashboard.hw.idleHint') : t('dashboard.hw.notDetectedHint'),
      })
    }
  }
  if (!items.length) return null
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-0.5 px-2.5 pt-1 text-[10.5px] shrink-0">
      {items.map((i) => (
        <span key={i.label} title={i.title} className="text-[var(--text-dim)]">
          {i.label} <span className="font-mono tabular-nums text-[var(--text)]">{i.value}</span>
        </span>
      ))}
    </div>
  )
}

/**
 * CPU, memory and recordings-disk use over time, on one 0–100% axis (all
 * three are percentages, so one scale is honest). The dashed line is the
 * CPU alert threshold. History is the core's in-memory ring buffer, so it
 * starts empty after a restart.
 */
export function ResourceTrendWidget({ editing, onRemove }: { editing?: boolean; onRemove?: () => void }) {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const [range, setRange] = useState<Range>(60)
  const [details, setDetails] = useState(() => {
    try { return localStorage.getItem(DETAILS_KEY) === '1' } catch { return false }
  })
  const toggleDetails = () => {
    const next = !details
    setDetails(next)
    try { localStorage.setItem(DETAILS_KEY, next ? '1' : '0') } catch { /* storage off: lasts until reload */ }
  }
  const hist = useSystemResourcesHistory(range)
  const res = useSystemResources()
  const cpuThr = res.data?.thresholds?.cpu_percent_threshold
  const temps = res.data?.temperatures ?? []
  const hottest = temps.length ? Math.max(...temps.map((x) => x.celsius)) : null

  const data = useMemo(
    () => (hist.data ?? []).map((p) => ({
      ts: p.ts * 1000,
      cpu: p.cpu_percent != null ? Math.round(p.cpu_percent * 10) / 10 : null,
      mem: p.memory_percent != null ? Math.round(p.memory_percent * 10) / 10 : null,
      disk: p.disk_percent != null ? Math.round(p.disk_percent * 10) / 10 : null,
      npu: p.npu_percent != null ? Math.round(p.npu_percent * 10) / 10 : null,
      gpu: p.gpu_percent != null ? Math.round(p.gpu_percent * 10) / 10 : null,
    })),
    [hist.data],
  )
  const last = data[data.length - 1]

  // The NPU and GPU lines appear only on a box that has one in use: a share
  // of the device's time spent computing, from the inference time the
  // detector and the adapters report (no kernel counter on most boards).
  const hasNpu = (hist.data ?? []).some((p) => p.npu_percent != null)
  const hasGpu = (hist.data ?? []).some((p) => p.gpu_percent != null)
  const series: { key: 'cpu' | 'mem' | 'disk' | 'npu' | 'gpu'; label: string; ink: string }[] = [
    { key: 'cpu', label: 'CPU', ink: 'var(--series-1)' },
    { key: 'mem', label: t('dashboard.memory'), ink: 'var(--series-2)' },
    { key: 'disk', label: t('dashboard.disk'), ink: 'var(--series-3)' },
    ...(hasNpu ? [{ key: 'npu' as const, label: 'NPU', ink: 'var(--series-4)' }] : []),
    ...(hasGpu ? [{ key: 'gpu' as const, label: 'GPU', ink: 'var(--series-5)' }] : []),
  ] as const

  const tick = (v: number) =>
    range <= 360 ? fmt.time(v, { hour: '2-digit', minute: '2-digit' }) : fmt.time(v, { hour: '2-digit' })

  return (
    <WidgetFrame
      icon={<Gauge size={13} />}
      title={t('dashboard.w.resources')}
      editing={editing}
      onRemove={onRemove}
      actions={
        <>
        <button
          type="button"
          onClick={toggleDetails}
          aria-pressed={details}
          title={t('dashboard.hw.detailsHint')}
          className={clsx('px-1.5 py-0.5 text-[10.5px] hover:text-[var(--text)]', details ? 'text-[var(--accent)]' : 'text-[var(--text-dim)]')}
        >
          {t('dashboard.hw.details')}
        </button>
        <MiniSegment
          label={t('dashboard.timeRange')}
          value={range}
          onChange={setRange}
          options={[
            { value: 60, label: '1h' },
            { value: 360, label: '6h' },
            { value: 1440, label: '24h' },
          ]}
        />
        </>
      }
      bodyClassName="flex flex-col"
    >
      {/* Legend doubles as the live readout. */}
      <div className="flex items-center gap-3 px-2.5 pt-1.5 text-[10.5px] shrink-0">
        {series.map((s) => (
          <span key={s.key} className="inline-flex items-center gap-1.5 text-[var(--text-dim)]">
            <span className="w-2.5 h-[2px]" style={{ background: s.ink }} aria-hidden="true" />
            {s.label}
            <span className="font-mono tabular-nums text-[var(--text)]">{last?.[s.key] != null ? `${Math.round(last[s.key] as number)}%` : '—'}</span>
          </span>
        ))}
        {/* Who measured: the host agent sees the machine; without it, core
            sees its container — on Windows/macOS that is Docker's VM. */}
        {res.data?.measured_by && (
          <span
            className="ml-auto inline-flex items-center gap-1.5 text-[var(--text-dim)]"
            title={res.data.measured_by === 'host-agent'
              ? 'Measured on the OpenNVR machine by the host agent'
              : 'Measured inside OpenNVR’s container. On Windows and macOS this is Docker’s VM, not the whole machine; install the host agent for the machine’s own numbers.'}
          >
            {hottest != null && <span className="font-mono tabular-nums text-[var(--text)]">{Math.round(hottest)}°C</span>}
            {res.data.measured_by === 'host-agent' ? 'host' : 'container'}
          </span>
        )}
      </div>
      {details && res.data && <HardwareStrip res={res.data} />}
      <div className="flex-1 min-h-0 px-1 pb-1">
        {hist.isPending ? (
          <Skeleton className="h-full m-1" />
        ) : data.length < 2 ? (
          <div className="h-full flex items-center justify-center text-[11px] text-[var(--text-dim)]">{t('dashboard.collectingSamples')}</div>
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={data} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
              <CartesianGrid stroke="var(--border)" strokeOpacity={0.6} vertical={false} />
              <XAxis
                dataKey="ts"
                type="number"
                scale="time"
                domain={['dataMin', 'dataMax']}
                tickFormatter={tick}
                stroke="var(--text-dim)"
                tick={{ fontSize: 10 }}
                tickLine={false}
                axisLine={{ stroke: 'var(--border)' }}
                minTickGap={40}
              />
              <YAxis domain={[0, 100]} ticks={[0, 50, 100]} unit="%" stroke="var(--text-dim)" tick={{ fontSize: 10 }} tickLine={false} axisLine={false} />
              {cpuThr != null && <ReferenceLine y={cpuThr} stroke="var(--text-dim)" strokeDasharray="3 3" strokeOpacity={0.7} />}
              <Tooltip
                {...CHART_TOOLTIP_STYLE}
                cursor={{ stroke: 'var(--text-dim)', strokeWidth: 1 }}
                labelFormatter={(v) => fmt.dateTime(Number(v))}
                formatter={(v, name) => [`${v}%`, series.find((s) => s.key === name)?.label ?? name]}
              />
              {series.map((s) => (
                <Line key={s.key} dataKey={s.key} name={s.key} stroke={s.ink} strokeWidth={2} dot={false} isAnimationActive={false} connectNulls={false} />
              ))}
            </LineChart>
          </ResponsiveContainer>
        )}
      </div>
    </WidgetFrame>
  )
}
