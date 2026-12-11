import { useEffect, useState } from 'react'
import { clsx } from 'clsx'
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from 'lucide-react'
import { useTranslation } from '../../i18n'

export type PaginationProps = {
  page: number
  pageSize: number
  /** Rows matching the filters. Undefined when the server did not say. */
  total?: number
  /** Only consulted when `total` is undefined. */
  hasNext?: boolean
  /** Rows on the current page, for an honest range label. */
  rowCount?: number
  pageSizeOptions?: number[]
  onPageChange: (page: number) => void
  onPageSizeChange: (size: number) => void
  isFetching?: boolean
  /** Plural noun for the range label: "1–25 of 312 reads". */
  label?: string
  /** Only one instance on a page should be a live region. */
  announce?: boolean
  className?: string
}

// One height for every piece of the strip, so it reads as one control.
const SEG = 'grid h-7 w-7 place-items-center text-[var(--text-dim)] transition-colors hover:bg-[var(--panel)] hover:text-[var(--text)] disabled:cursor-not-allowed disabled:opacity-35 disabled:hover:bg-transparent disabled:hover:text-[var(--text-dim)]'

export function Pagination({
  page, pageSize, total, hasNext, rowCount,
  pageSizeOptions = [25, 50, 100],
  onPageChange, onPageSizeChange, isFetching = false, label,
  announce = true, className,
}: PaginationProps) {
  const { t } = useTranslation()
  const knownTotal = typeof total === 'number'
  const shown = rowCount ?? 0
  const from = shown ? (page - 1) * pageSize + 1 : 0
  const to = shown ? from + shown - 1 : 0
  const totalPages = knownTotal ? Math.max(1, Math.ceil(total / pageSize)) : undefined
  const noun = label ? ` ${label}` : ''

  // With a total, Next is arithmetic. Without one, only the caller can
  // say — a full page is the hint, never a guess dressed up as a count.
  const canPrev = page > 1 && !isFetching
  const canNext = !isFetching && (totalPages ? page < totalPages : Boolean(hasNext))

  const rangeText = !knownTotal
    ? (shown ? t('shared.rangeOpen', { from, to }) : t('shared.noResults'))
    : total === 0
      ? (label ? t('shared.noneOf', { noun: label }) : t('shared.noResults'))
      : `${t('shared.rangeOf', { from, to, total })}${noun}`

  // The page box is typed into, then committed: jumping on every keystroke
  // would load page 1 on the way to typing 12.
  const [draft, setDraft] = useState(String(page))
  useEffect(() => { setDraft(String(page)) }, [page])
  const commit = () => {
    const n = Math.floor(Number(draft))
    if (!Number.isFinite(n) || n < 1) { setDraft(String(page)); return }
    const target = totalPages ? Math.min(n, totalPages) : n
    if (target !== page) onPageChange(target)
    else setDraft(String(page))
  }

  return (
    // Count on the left, controls on the right; on a phone the two wrap
    // onto their own lines rather than squeezing the buttons.
    <nav
      aria-label={t('shared.pagination')}
      className={clsx('flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 px-3 py-1.5 text-xs', className)}
    >
      {/* Only ONE of the two instances announces, or a screen reader
          hears the same range twice on every page change. */}
      <span
        role={announce ? 'status' : undefined}
        aria-live={announce ? 'polite' : undefined}
        className="tabular-nums text-[var(--text-dim)]"
      >
        {rangeText}
      </span>

      <div className="ml-auto flex items-center gap-3">
        <label className="flex items-center gap-1.5 text-[var(--text-dim)]">
          <span className="hidden sm:inline">{t('shared.rowsPerPage')}</span>
          <select
            className="h-7 cursor-pointer rounded-[var(--radius-input)] border border-[var(--border)] bg-[var(--panel-2)] px-1.5 text-xs text-[var(--text)] hover:border-[color-mix(in_oklab,var(--accent)_50%,var(--border))]"
            value={pageSize}
            aria-label={t('shared.rowsPerPage')}
            onChange={(e) => onPageSizeChange(Number(e.target.value))}
          >
            {pageSizeOptions.map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>

        {/* One bordered group: first, previous, the page, next, last. */}
        <div className="flex h-7 items-stretch divide-x divide-[var(--border)] overflow-hidden rounded-[var(--radius-input)] border border-[var(--border)] bg-[var(--panel-2)]">
          <button type="button" className={SEG} aria-label={t('shared.firstPage')} title={t('shared.firstPage')}
            disabled={!canPrev} onClick={() => onPageChange(1)}>
            <ChevronsLeft size={14} />
          </button>
          <button type="button" className={SEG} aria-label={t('shared.previousPage')} title={t('shared.previousPage')}
            disabled={!canPrev} onClick={() => onPageChange(page - 1)}>
            <ChevronLeft size={14} />
          </button>
          <span className="flex items-center gap-1 px-2 text-[var(--text-dim)] tabular-nums whitespace-nowrap">
            <span className="hidden sm:inline">{t('shared.page')}</span>
            <input
              className="h-5 w-9 rounded-[var(--radius-input)] border border-[var(--border)] bg-[var(--bg-2)] text-center text-xs text-[var(--text)] focus:border-[var(--accent)] focus:outline-none"
              inputMode="numeric"
              aria-label={t('shared.goToPage')}
              value={draft}
              disabled={isFetching || (totalPages === 1)}
              onChange={(e) => setDraft(e.target.value.replace(/[^0-9]/g, ''))}
              onBlur={commit}
              onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); commit() } else if (e.key === 'Escape') setDraft(String(page)) }}
            />
            {totalPages !== undefined && <span>{t('shared.ofPages', { total: totalPages })}</span>}
          </span>
          <button type="button" className={SEG} aria-label={t('shared.nextPage')} title={t('shared.nextPage')}
            disabled={!canNext} onClick={() => onPageChange(page + 1)}>
            <ChevronRight size={14} />
          </button>
          {/* Only when the server told us the total — without it there is
              no last page to jump to, and a control that guesses one would
              be worse than none. */}
          {totalPages !== undefined && (
            <button type="button" className={SEG} aria-label={t('shared.lastPage')} title={`${t('shared.lastPage')} (${totalPages})`}
              disabled={!canNext} onClick={() => onPageChange(totalPages)}>
              <ChevronsRight size={14} />
            </button>
          )}
        </div>
      </div>
    </nav>
  )
}

