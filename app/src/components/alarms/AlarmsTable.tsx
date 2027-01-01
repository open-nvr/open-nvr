import { useState, type ReactNode } from 'react'
import { clsx } from 'clsx'
import { Check } from 'lucide-react'
import { Button, EmptyState, SeverityBadge } from '../ui'
import { useTranslation, useDateFormat, type DateFormatters } from '../../i18n'
import { DataTable, type Column } from '../ui/DataTable'
import { SegmentedControl, type SegmentOption } from '../ui/SegmentedControl'
import { AuthedImage } from '../AuthedImage'
import { EvidenceViewer } from '../EvidenceViewer'
import { AlertClip } from './AlertClip'
import {
  alarmSeenAt, alarmSeenTitle, alertsInboxService, type InboxAlert,
} from '../../services/alertsInboxService'

/** Which photo best represents an alert in one 32px square: the face if
 *  the producer sent one, then the body, then the whole scene. */
const THUMB_ORDER = ['face', 'body', 'subject', 'scene', 'snapshot']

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
   *  `fillParent`), for a table below other content on a page. */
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
          aria-label={t('alarmsTable.selectAllOnPage')}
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
          aria-label={t('alarmsTable.selectRow', { title: a.title })}
          checked={selected!.has(a.id)}
          onChange={() => onToggle?.(a.id)}
          onClick={(e) => e.stopPropagation()}
        />
      ),
    } as Column<InboxAlert>] : []),
    {
      // Left gutter, like the reads table, and always visible: an action
      // an operator performs on most rows should not require discovering
      // it by hovering. It is a dim icon until you approach it, so it
      // stays quiet without hiding.
      key: 'ack', header: '', srHeader: t('common.acknowledge'),
      width: 'w-10', className: 'whitespace-nowrap',
      isAction: true,
      cell: (a) => a.acknowledged_at ? null : (
        <button
          type="button"
          title={t('alarmsTable.ackThis')}
          aria-label={t('alarmsTable.ackRow', { title: a.title })}
          className="p-1 text-[var(--text-dim)] hover:bg-[var(--panel-2)] hover:text-[var(--text)]"
          disabled={ackPending}
          onClick={() => onAck([a.id])}
        >
          <Check size={15} />
        </button>
      ),
    },
    ...(anyImages ? [{
      key: 'photo', header: '', srHeader: t('alarmsTable.evidencePhoto'),
      width: 'w-[46px]',
      cell: (a: InboxAlert) => {
        const name = bestImageName(a.images)
        if (!name) return null
        return (
          <AuthedImage
            queryKey={['alert-image', a.id, name]}
            fetchBlob={(signal) =>
              alertsInboxService.getAlertImage(a.id, name, signal)}
            alt={t('alarmsTable.evidenceFor', { title: a.title })}
            className={clsx(
              'h-8 w-8 cursor-zoom-in  object-cover',
              'border border-[var(--border)]',
              a.acknowledged_at && 'opacity-60',
            )}
            onClick={() => setViewing(a)}
          />
        )
      },
    } as Column<InboxAlert>] : []),
    {
      key: 'severity', header: t('alerts.severity'), width: 'w-[92px]',
      cell: (a) => (
        <SeverityBadge
          severity={a.severity}
          className={a.acknowledged_at ? 'opacity-60' : undefined}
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
      key: 'source', header: t('alarmsTable.source'), hideBelow: 'lg' as const,
      width: 'w-[168px]', cellClassName: 'text-[var(--text-dim)] truncate',
      cell: (a: InboxAlert) => (a.source_kind === 'camera' ? t('alarmsTable.sourceCamera', { name: a.source_name || '' }) : a.source_name || '—'),
    }] : []),
    {
      key: 'camera', header: t('common.camera'), hideBelow: 'sm', width: 'w-[140px]',
      className: 'truncate',
      // The reads table resolves a friendly name and this printed the raw
      // handle, so one screen called the same camera `Demo IN` and `cam1`.
      cell: (a) => cameraLabel?.(a.camera_id) ?? (a.camera_id || '—'),
    },
    {
      key: 'seen', header: t('alerts.dateTime'), width: 'w-[164px]',
      className: 'whitespace-nowrap',
      cellClassName: 'text-[var(--text-dim)] tabular-nums',
      cell: (a) => <span title={alarmSeenTitle(a, fmt)}>{alarmSeenAt(a, fmt)}</span>,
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
  const { t } = useTranslation()
  if (!count && !allMatching) return null
  const noun = label ?? t('alarmsTable.nounAlarms')
  return (
    // Inline, not a strip of its own. A full-width bar appearing above
    // the filters pushed the whole table down the moment a checkbox was
    // ticked — the rows moving under the pointer that just clicked one.
    // The filter row already had empty space between the chips and the
    // pager, which is where a contextual action belongs.
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border border-[var(--border)] bg-[var(--panel-2)] px-2 py-1 text-xs">
      <span className="font-medium text-[var(--text)]">
        {allMatching
          ? t('alarmsTable.allSelected', { total: matchingTotal ?? '', noun })
          : t('alarmsTable.nSelected', { count })}
      </span>
      {!allMatching && canSelectAllMatching && allOnPage && typeof matchingTotal === 'number' && matchingTotal > count && (
        <button type="button" onClick={onSelectAllMatching}
                className="underline text-[var(--accent)] hover:brightness-110">
          {t('alarmsTable.selectAllMatching', { total: matchingTotal, noun })}
        </button>
      )}
      <Button variant="outline" size="sm" disabled={ackPending} onClick={onAck}>
        <Check size={13} /> {t('common.acknowledge')}
      </Button>
      <button type="button" onClick={onClear}
              className="text-[var(--text-dim)] hover:text-[var(--text)]">
        {t('common.clear')}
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
  { value: null, label: 'All' }, // i18n-ignore
  ...ALARM_SEVERITIES.map((s) => ({ value: s, label: s[0].toUpperCase() + s.slice(1) })),
]

const STATUS_OPTIONS: SegmentOption<'all' | 'unacked'>[] = [
  { value: 'all', label: 'All' }, // i18n-ignore
  { value: 'unacked', label: 'Unacknowledged', title: 'Only alarms nobody has acknowledged yet' }, // i18n-ignore
]

export function AlarmsFilters({
  onlyUnacked, onUnacked, severity, onSeverity, children,
  alertType, onAlertType, alertTypes = [],
  cameraId, onCameraId, cameras = [],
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
}) {
  const { t } = useTranslation()
  const severityOptions: SegmentOption<string | null>[] = [{ value: null, label: t('alerts.all') }, ...ALARM_SEVERITIES.map((s) => ({ value: s, label: t(`alarmsTable.severity.${s}`) }))]
  const statusOptions: SegmentOption<'all' | 'unacked'>[] = [{ value: 'all', label: t('alerts.all') }, { value: 'unacked', label: t('alerts.unacknowledged'), title: t('alerts.onlyUnacknowledged') }]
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
        {onAlertType && alertTypes.length > 0 && (
          <label className="flex items-center gap-1.5 text-xs text-[var(--text-dim)]">
            {t('common.type')}
            <select
              value={alertType ?? ''}
              onChange={(e) => onAlertType(e.target.value || null)}
              aria-label={t('alarmsTable.filterByType')}
              className="border border-[var(--border)] bg-[var(--bg-2)] px-2 py-1 text-xs text-[var(--text)]"
            >
              <option value="">{t('alarmsTable.allTypes')}</option>
              {alertTypes.map((t) => (
                <option key={t} value={t}>{t.replace(/_/g, ' ')}</option>
              ))}
            </select>
          </label>
        )}
        {onCameraId && cameras.length > 0 && (
          <label className="flex items-center gap-1.5 text-xs text-[var(--text-dim)]">
            {t('common.camera')}
            <select
              value={cameraId ?? ''}
              onChange={(e) => onCameraId(e.target.value === '' ? null : Number(e.target.value))}
              aria-label={t('alarmsTable.filterByCamera')}
              className="border border-[var(--border)] bg-[var(--bg-2)] px-2 py-1 text-xs text-[var(--text)]"
            >
              <option value="">{t('alarmsTable.allCameras')}</option>
              {cameras.map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
          </label>
        )}
      </div>
      {children}
    </>
  )
}
