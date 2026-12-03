import { useState, type ReactNode } from 'react'
import { clsx } from 'clsx'
import { Check, CheckCheck, ImageOff, Tag, Video, X } from 'lucide-react'
import { Button, EmptyState, SeverityBadge } from '../ui'
import { useTranslation, useDateFormat, type DateFormatters } from '../../i18n'
import { DataTable, type Column } from '../ui/DataTable'
import { SegmentedControl, type SegmentOption } from '../ui/SegmentedControl'
import { AuthedImage } from '../AuthedImage'
import { EvidenceViewer } from '../EvidenceViewer'
import { AlertClip } from './AlertClip'
import {
  alarmSeenAt, alarmSeenIso, alarmSeenTitle, alertsInboxService, type InboxAlert,
} from '../../services/alertsInboxService'

/** Which photo best represents an alert in one 32px square: the face if
 *  the producer sent one, then the body, then the whole scene. */
const THUMB_ORDER = ['face', 'body', 'subject', 'scene', 'snapshot']

// Severity ink, for the dot in the filter and the stripe on a row. The
// classes are spelled out in full so Tailwind sees each one.
const SEVERITY_INK: Record<string, string> = {
  critical: 'var(--badge-critical-bg)',
  high: 'var(--danger)',
  medium: 'var(--warn)',
  low: 'var(--text-dim)',
}
const SEVERITY_STRIPE: Record<string, string> = {
  critical: '[&>td:first-child]:shadow-[inset_3px_0_0_var(--badge-critical-bg)]',
  high: '[&>td:first-child]:shadow-[inset_3px_0_0_var(--danger)]',
  medium: '[&>td:first-child]:shadow-[inset_3px_0_0_var(--warn)]',
  low: '[&>td:first-child]:shadow-[inset_3px_0_0_var(--text-dim)]',
}

function agoShort(iso: string | null): string {
  if (!iso) return ''
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000)
  if (!Number.isFinite(s)) return ''
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}

export function bestImageName(images: string[]): string | null {
  if (!images?.length) return null
  return THUMB_ORDER.find((n) => images.includes(n)) ?? images[0]
}

/**
 * The one alarm table. Both surfaces that show alarms render through it.
 *
 * They used to share their data layer and duplicate the entire
 * presentation layer — severity pill, title+description cell, the Seen
 * cell, the Ack button, the unacknowledged toggle — which is how they
 * came to disagree about WHICH timestamp to show until #451 fixed both
 * by hand. Anything genuinely different between them is a prop here;
 * everything else is shared by construction.
 */

/** `cam3` / `cam-3` / `3` -> 3. The handle is a producer-supplied string
 *  with no FK, so this is a parse, not a lookup. */
export function cameraIdFromHandle(handle: string | null): number | null {
  if (!handle) return null
  const n = Number(String(handle).replace(/^cam-?/i, ''))
  return Number.isFinite(n) ? n : null
}

/** A description with the row's own camera handle swapped for its display
 *  name. Producers wrote the raw handle into the text ("read on camera
 *  cam1") while the Camera column resolved it, so one row said both `cam1`
 *  and `Demo IN`. The LPR app now writes the name; rows already stored keep
 *  their text, and this fixes them on display. Only the row's OWN handle,
 *  as a whole word — `cam1` never rewrites part of `cam10`. */
export function withCameraName(
  text: string, handle: string | null, label?: (handle: string | null) => string,
): string {
  if (!handle || !label) return text
  const name = label(handle)
  if (!name || name === handle) return text
  const escaped = handle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return text.replace(new RegExp(`\\b${escaped}\\b`, 'g'), name)
}

export type AlarmsTableProps = {
  rows: InboxAlert[]
  /** Alerts & Incidents shows it; the Vehicles tab is one source already. */
  showSource?: boolean
  /** Resolves a camera handle to its display name. */
  cameraLabel?: (handle: string | null) => string
  onAck: (ids: number[]) => void
  ackPending?: boolean
  /** Ticked row ids. Omit the selection props for a read-only table. */
  selected?: Set<number>
  onToggle?: (id: number) => void
  onToggleAll?: (on: boolean) => void
  emptyTitle: string
  emptyDescription?: string
  emptyAction?: ReactNode
  caption: string
  isPending?: boolean
  isFetching?: boolean
  isError?: boolean
  error?: unknown
  onRetry?: () => void
  footer?: ReactNode
  toolbar?: ReactNode
  fillHeight?: boolean
  /** Fill an already-bounded parent and scroll inside it (DataTable's
   *  `fillParent`), for a table that shares a row with other cards. */
  fillParent?: boolean
}

export function AlarmsTable({
  rows, showSource = false, cameraLabel, onAck, ackPending = false,
  selected, onToggle, onToggleAll,
  emptyTitle, emptyDescription, emptyAction, caption,
  isPending, isFetching, isError, error, onRetry, footer, toolbar,
  fillHeight = true, fillParent = false,
}: AlarmsTableProps) {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  // The alert whose photos are open full size, if any.
  const [viewing, setViewing] = useState<InboxAlert | null>(null)
  // No photo column at all unless something on this page has one: an
  // empty 46px gutter on every vehicle alarm is worse than no column.
  const anyImages = rows.some((a) => a.images?.length)
  const selectable = !!selected && !!onToggle
  const pageIds = rows.map((a) => a.id)
  const allOnPage = selectable && pageIds.every((id) => selected!.has(id))
  const someOnPage = selectable && pageIds.some((id) => selected!.has(id))

  const columns: Column<InboxAlert>[] = [
    ...(selectable ? [{
      key: 'select',
      // A real checkbox in the header, with indeterminate set through a
      // ref — the attribute does not exist in HTML, only the property.
      header: (
        <input
          type="checkbox"
          className="accent-[var(--accent)] align-middle"
          aria-label="Select all on this page"
          checked={pageIds.length > 0 && allOnPage}
          ref={(el) => { if (el) el.indeterminate = someOnPage && !allOnPage }}
          onChange={(e) => onToggleAll?.(e.target.checked)}
        />
      ),
      width: 'w-10',
      cell: (a: InboxAlert) => (
        <input
          type="checkbox"
          className="accent-[var(--accent)] align-middle"
          aria-label={`Select: ${a.title}`}
          checked={selected!.has(a.id)}
          onChange={() => onToggle?.(a.id)}
          onClick={(e) => e.stopPropagation()}
        />
      ),
    } as Column<InboxAlert>] : []),
    ...(anyImages ? [{
      key: 'photo', header: '', srHeader: 'Evidence photo',
      width: 'w-[52px]',
      cell: (a: InboxAlert) => {
        const name = bestImageName(a.images)
        if (!name) {
          return (
            <span className={clsx('grid place-items-center h-9 w-9 border border-dashed border-[var(--border)] text-[var(--text-dim)]', a.acknowledged_at && 'opacity-60')}
                  title="No photo with this alarm">
              <ImageOff size={14} className="opacity-60" />
            </span>
          )
        }
        return (
          <AuthedImage
            queryKey={['alert-image', a.id, name]}
            fetchBlob={(signal) =>
              alertsInboxService.getAlertImage(a.id, name, signal)}
            alt={`Evidence for: ${a.title}`}
            className={clsx(
              'h-9 w-9 cursor-zoom-in object-cover transition-transform hover:scale-105',
              'border border-[var(--border)]',
              a.acknowledged_at && 'opacity-60',
            )}
            onClick={() => setViewing(a)}
          />
        )
      },
    } as Column<InboxAlert>] : []),
    {
      key: 'severity', header: t('alerts.severity'), width: 'w-[104px]',
      cell: (a) => (
        <SeverityBadge
          severity={a.severity}
          className={clsx('min-w-[72px] justify-center font-semibold', a.acknowledged_at && 'opacity-60')}
        />
      ),
    },
    {
      // The flexible column — no width, so it takes the slack. Its
      // description truncates because under table-fixed a long one wraps
      // and makes the row taller than its neighbours.
      key: 'alarm', header: t('alerts.alarm'),
      // One line, not two. The description was a second row of 11px text
      // under every title, which doubled the row height to show a
      // sentence that mostly restates the title. Inline and dim, it
      // still reads as the detail it is — and twice as many alarms fit.
      cell: (a) => {
        const description = a.description
          && withCameraName(a.description, a.camera_id, cameraLabel)
        return (
          <div
            className="truncate"
            title={description ? `${a.title} — ${description}` : a.title}
          >
            <span className={a.acknowledged_at ? 'font-normal' : 'font-semibold'}>
              {a.title}
            </span>
            {description && (
              <span className="ml-1.5 text-[var(--text-dim)]">
                {/* The description already ends in a full stop, which
                    would read as "(….)" once bracketed. */}
                ({description.replace(/\.\s*$/, '')})
              </span>
            )}
          </div>
        )
      },
    },
    ...(showSource ? [{
      key: 'source', header: 'Source', hideBelow: 'lg' as const,
      width: 'w-[168px]', cellClassName: 'text-[var(--text-dim)] truncate',
      cell: (a: InboxAlert) => (a.source_kind === 'camera' ? `camera · ${a.source_name || ''}` : a.source_name || '—'),
    }] : []),
    {
      key: 'camera', header: 'Camera', hideBelow: 'sm', width: 'w-[140px]',
      className: 'truncate',
      // The reads table resolves a friendly name and this printed the raw
      // handle, so one screen called the same camera `Demo IN` and `cam1`.
      cell: (a) => cameraLabel?.(a.camera_id) ?? (a.camera_id || '—'),
    },
    {
      key: 'seen', header: t('alerts.dateTime'), width: 'w-[150px]',
      className: 'whitespace-nowrap',
      cellClassName: 'tabular-nums',
      cell: (a) => {
        const iso = alarmSeenIso(a)
        const d = iso ? new Date(iso) : null
        if (!d || Number.isNaN(d.getTime())) return <span className="text-[var(--text-dim)]">{alarmSeenAt(a, fmt)}</span>
        return (
          <div title={alarmSeenTitle(a, fmt)} className="leading-tight">
            <div>
              {fmt.time(d, { hour: '2-digit', minute: '2-digit', second: '2-digit' })}
              <span className="ml-1.5 text-xs text-[var(--text-dim)]">{fmt.date(d, { day: '2-digit', month: 'short' })}</span>
            </div>
            <div className="text-[11px] text-[var(--text-dim)]">{agoShort(iso)}</div>
          </div>
        )
      },
    },
    {
      // Row-end action, mail-client style, and always visible: an action
      // an operator performs on most rows should not require discovering
      // it by hovering. It used to be a bare tick in a left gutter, one
      // of four narrow columns before the alarm itself began.
      key: 'ack', header: '', srHeader: 'Acknowledge',
      width: 'w-[84px]', className: 'whitespace-nowrap text-right',
      isAction: true,
      cell: (a) => a.acknowledged_at ? (
        <span className="inline-flex items-center gap-1 text-[11px] text-[var(--badge-success-text)] opacity-80" title="Acknowledged">
          <CheckCheck size={14} /> Acked
        </span>
      ) : (
        <button
          type="button"
          title="Acknowledge this alarm"
          aria-label={`Acknowledge: ${a.title}`}
          className="inline-flex items-center gap-1 h-7 px-2 border border-[var(--border)] bg-[var(--panel)] text-xs text-[var(--text)] transition-colors hover:border-[var(--badge-success-text)] hover:bg-[var(--badge-success-bg)] hover:text-[var(--badge-success-text)] disabled:opacity-50"
          disabled={ackPending}
          onClick={(e) => { e.stopPropagation(); onAck([a.id]) }}
        >
          <Check size={14} /> Ack
        </button>
      ),
    },
  ]

  return (
    <>
    <DataTable<InboxAlert>
      caption={caption}
      columns={columns}
      rows={rows}
      rowKey={(a) => a.id}
      // State lives in the ROW, not a column of words. An acknowledged
      // alarm recedes and an unacknowledged one keeps full contrast —
      // the same read-vs-unread cue a mail list uses, which frees the
      // width a "Status" column was spending to repeat it.
      // ONE VISUAL CHANNEL PER MEANING. That is the whole rule here,
      // and breaking it is what made the earlier attempts look wrong:
      //
      //   text  = state        (acknowledged or not)
      //   bg    = interaction  (hover, selection)
      //
      // Before this, three rules competed for the background — the
      // zebra stripe, the hover, and an accent tint for state. Zebra and
      // tint are both plain classes of equal specificity, so which one
      // painted a given row came down to stylesheet order rather than
      // intent, and the state cue appeared on some rows and not others.
      //
      // Text also survives both themes, which a background tint did not:
      // --bg-2 is a hair off --panel in dark, and in light a grey wash
      // would darken the row that needs the MOST attention.
      striped={false}
      rowClassName={(a) => clsx(
        !a.acknowledged_at && SEVERITY_STRIPE[a.severity],
        a.acknowledged_at
          // Recedes on both grounds: the dim token plus a little
          // transparency, which also takes the severity badge and the
          // description down with it.
          ? 'text-[var(--text-dim)] opacity-70'
          : 'text-[var(--text)]',
        // Selection outranks hover — the row you ticked must stay
        // obviously ticked while the pointer moves over it.
        selectable && selected!.has(a.id) && '!bg-[var(--accent)]/15',
      )}
      isPending={isPending}
      isFetching={isFetching}
      isError={isError}
      error={error}
      errorTitle={t('alerts.failedLoad')}
      errorMessage={t('alerts.tryAgain')}
      onRetry={onRetry}
      empty={<EmptyState title={emptyTitle} description={emptyDescription} action={emptyAction} />}
      footer={footer}
      toolbar={toolbar}
      fillHeight={fillHeight}
      fillParent={fillParent}
      fixed
      dense
      minWidth="min-w-[640px]"
    />
    {viewing && (
      <AlarmEvidenceViewer alert={viewing} onClose={() => setViewing(null)} />
    )}
    </>
  )
}

/**
 * The strip that appears once rows are ticked. Mail-client behaviour:
 * selecting every row on the page offers to extend the action to
 * everything the filter matches, because "select all" on page 1 of 46
 * meaning 25 rows is the single most common bulk-action surprise.
 *
 * The escalation is not a bigger list of ids — those rows are not in the
 * browser. It sends the FILTER to the server, which is what the ack
 * endpoint's source_name/severity form is for.
 */
export function AlarmsSelectionBar({
  count, allOnPage, allMatching, matchingTotal, label,
  onSelectAllMatching, onClear, onAck, ackPending,
  canSelectAllMatching = true,
}: {
  count: number
  allOnPage: boolean
  allMatching: boolean
  matchingTotal?: number
  label?: string
  onSelectAllMatching: () => void
  onClear: () => void
  onAck: () => void
  ackPending?: boolean
  /**
   * Whether the CURRENT filter can be expressed to the ack endpoint,
   * which understands only source_name and severity. With a type,
   * camera or text filter active it cannot, and escalating would ack
   * every row the coarser filter matches — including rows the operator
   * filtered away and never saw. Ticking rows by hand still works.
   */
  canSelectAllMatching?: boolean
}) {
  if (!count && !allMatching) return null
  const noun = label ?? 'alarms'
  return (
    // Inline, not a strip of its own. A full-width bar appearing above
    // the filters pushed the whole table down the moment a checkbox was
    // ticked — the rows moving under the pointer that just clicked one.
    // The filter row already had empty space between the chips and the
    // pager, which is where a contextual action belongs.
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border border-[var(--border)] bg-[var(--panel-2)] px-2 py-1 text-xs">
      <span className="font-medium text-[var(--text)]">
        {allMatching
          ? `All ${matchingTotal ?? ''} ${noun} selected`
          : `${count} selected`}
      </span>
      {!allMatching && canSelectAllMatching && allOnPage && typeof matchingTotal === 'number' && matchingTotal > count && (
        <button type="button" onClick={onSelectAllMatching}
                className="underline text-[var(--accent)] hover:brightness-110">
          Select all {matchingTotal} {noun}
        </button>
      )}
      <Button variant="outline" size="sm" disabled={ackPending} onClick={onAck}>
        <Check size={13} /> Acknowledge
      </Button>
      <button type="button" onClick={onClear}
              className="text-[var(--text-dim)] hover:text-[var(--text)]">
        Clear
      </button>
    </div>
  )
}


/**
 * Every photo an alert carries, full size.
 *
 * A thin binding over the shared `EvidenceViewer` — the same photographs
 * reach the screening ledger by a differently-scoped route, and the two
 * must not drift into showing them differently. Names come from the row,
 * so an alert with a face, a body and a scene shows three, and one with
 * none never opens.
 */
export function AlarmEvidenceViewer({
  alert, onClose,
}: { alert: InboxAlert; onClose: () => void }) {
  const fmt = useDateFormat()
  return (
    <EvidenceViewer
      title={alert.title}
      subtitle={`${alarmSeenAt(alert, fmt)}${
        alert.alert_type ? ` · ${alert.alert_type.replace(/_/g, ' ')}` : ''}`}
      images={alert.images}
      queryKeyPrefix={['alert-image', alert.id]}
      fetchBlob={(name, signal) =>
        alertsInboxService.getAlertImage(alert.id, name, signal)}
      extra={<>
        {alert.description && (
          <p className="mt-3 text-sm text-[var(--text-dim)]">{alert.description}</p>
        )}
        <AlertClip alert={alert} />
      </>}
      onClose={onClose}
    />
  )
}

/**
 * The filter set both alarm views show, so neither can grow a control
 * the other lacks. It renders INSIDE the table's toolbar, beside the
 * pagination — the same shape the plate-reads table uses — rather than
 * as a separate bar above a separately-bordered table.
 *
 * Status and severity are both segmented controls, like the reads
 * table's time range: each is one choice from a fixed set. Status used
 * to be a lone "Unacknowledged only" toggle whose on-state looked like
 * its hover-state. Both groups are labelled because both start "All".
 */
export const ALARM_SEVERITIES = ['critical', 'high', 'medium', 'low'] as const

const SEVERITY_OPTIONS: SegmentOption<string | null>[] = [
  { value: null, label: 'All' },
  ...ALARM_SEVERITIES.map((s) => ({ value: s, label: s[0].toUpperCase() + s.slice(1) })),
]

const STATUS_OPTIONS: SegmentOption<'all' | 'unacked'>[] = [
  { value: 'all', label: 'All' },
  { value: 'unacked', label: 'Unacknowledged', title: 'Only alarms nobody has acknowledged yet' },
]

export function AlarmsFilters({
  onlyUnacked, onUnacked, severity, onSeverity, children,
  alertType, onAlertType, alertTypes = [],
  cameraId, onCameraId, cameras = [], unackedCount,
}: {
  onlyUnacked: boolean
  onUnacked: (only: boolean) => void
  severity: string | null
  onSeverity: (s: string | null) => void
  children?: ReactNode
  /** Producer's kind of alert — `scanner_flag`, `no_scan`, `unknown_plate`. */
  alertType?: string | null
  onAlertType?: (t: string | null) => void
  /** What the installed apps say they can emit; empty hides the control. */
  alertTypes?: string[]
  cameraId?: number | null
  onCameraId?: (id: number | null) => void
  cameras?: { id: number; name: string }[]
  /** Shown on the Unacknowledged option, so the count is visible
   *  without switching to it. */
  unackedCount?: number
}) {
  const { t } = useTranslation()
  const severityOptions: SegmentOption<string | null>[] = [{ value: null, label: t('alerts.all') }, ...ALARM_SEVERITIES.map((s) => ({
    value: s,
    label: (
      <span className="inline-flex items-center gap-1.5">
        <span aria-hidden className="inline-block size-2" style={{ background: SEVERITY_INK[s] }} />
        {s[0].toUpperCase() + s.slice(1)}
      </span>
    ),
  }))]
  const selectLabel = 'select-none text-[11px] uppercase tracking-wider text-[var(--text-dim)] opacity-80'
  const selectBox = 'h-[26px] min-w-[9rem] border border-[var(--border)] bg-[var(--bg-2)] px-2 text-xs text-[var(--text)] hover:border-[var(--text-dim)] focus:outline-none focus:border-[var(--accent)]'
  const divider = <span aria-hidden className="hidden md:block h-5 w-px bg-[var(--border)]" />
  const statusOptions: SegmentOption<'all' | 'unacked'>[] = [
    { value: 'all', label: t('alerts.all') },
    {
      value: 'unacked',
      title: t('alerts.onlyUnacknowledged'),
      label: (
        <span className="inline-flex items-center gap-1.5">
          {t('alerts.unacknowledged')}
          {!!unackedCount && (
            <span className="min-w-[18px] px-1 text-center text-[10px] font-semibold leading-4 bg-[var(--badge-critical-bg)] text-[var(--badge-critical-text)]">
              {unackedCount > 999 ? '999+' : unackedCount}
            </span>
          )}
        </span>
      ),
    },
  ]
  // What is narrowing the list right now, as chips you can take off one
  // at a time — the dropdowns alone made a filtered view look complete.
  const chips: { key: string; label: string; clear: () => void }[] = []
  if (onlyUnacked) chips.push({ key: 'status', label: 'Unacknowledged only', clear: () => onUnacked(false) })
  if (severity) chips.push({ key: 'sev', label: `Severity: ${severity}`, clear: () => onSeverity(null) })
  if (alertType && onAlertType) chips.push({ key: 'type', label: `Type: ${alertType.replace(/_/g, ' ')}`, clear: () => onAlertType(null) })
  if (cameraId != null && onCameraId) {
    chips.push({ key: 'cam', label: `Camera: ${cameras.find((c) => c.id === cameraId)?.name ?? cameraId}`, clear: () => onCameraId(null) })
  }
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <SegmentedControl
          label={t('alerts.status')}
          showLabel
          options={statusOptions}
          value={onlyUnacked ? 'unacked' : 'all'}
          onChange={(v) => onUnacked(v === 'unacked')}
        />
        {divider}
        <SegmentedControl
          label={t('alerts.severity')}
          showLabel
          options={severityOptions}
          value={severity}
          onChange={onSeverity}
        />
        {/* Severity says how loud an alarm is; TYPE says what happened.
            "A guard skipped the back pass" and "the wand went off on
            someone" are both high-or-above and are not the same job, so
            triaging the inbox needs this and not only the volume knob. */}
        {onAlertType && alertTypes.length > 0 && <>{divider}
          <label className="flex items-center gap-2 text-xs text-[var(--text-dim)]">
            <span className={selectLabel}><Tag size={11} className="inline -mt-0.5 mr-1" />Type</span>
            <select
              value={alertType ?? ''}
              onChange={(e) => onAlertType(e.target.value || null)}
              aria-label="Filter by alert type"
              className={selectBox}
            >
              <option value="">All types</option>
              {alertTypes.map((t) => (
                <option key={t} value={t}>{t.replace(/_/g, ' ')}</option>
              ))}
            </select>
          </label>
        </>}
        {onCameraId && cameras.length > 0 && <>{divider}
          <label className="flex items-center gap-2 text-xs text-[var(--text-dim)]">
            <span className={selectLabel}><Video size={11} className="inline -mt-0.5 mr-1" />Camera</span>
            <select
              value={cameraId ?? ''}
              onChange={(e) => onCameraId(e.target.value === '' ? null : Number(e.target.value))}
              aria-label="Filter by camera"
              className={selectBox}
            >
              <option value="">All cameras</option>
              {cameras.map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
          </label>
        </>}
        {chips.length > 0 && <>{divider}
          <div className="flex flex-wrap items-center gap-1.5">
            {chips.map((c) => (
              <button key={c.key} type="button" onClick={c.clear}
                      title="Remove this filter"
                      className="inline-flex items-center gap-1 h-[22px] px-2 text-[11px] capitalize border border-[var(--accent)]/50 bg-[var(--accent)]/10 text-[var(--text)] hover:bg-[var(--accent)]/20">
                {c.label} <X size={11} />
              </button>
            ))}
            {chips.length > 1 && (
              <button type="button" className="text-[11px] text-[var(--accent)] underline px-1"
                      onClick={() => chips.forEach((c) => c.clear())}>
                Clear all
              </button>
            )}
          </div>
        </>}
      </div>
      {children}
    </>
  )
}
