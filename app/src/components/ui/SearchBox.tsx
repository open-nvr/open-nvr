import { clsx } from 'clsx'
import { Search, X } from 'lucide-react'
import { useTranslation } from '../../i18n'

/**
 * The search field above a list: magnifier, the text, a clear button once
 * there is something to clear. Escape clears too. Filtering is the caller's;
 * this only holds the box.
 */
export function SearchBox({ value, onChange, placeholder, className, testId }: {
  value: string
  onChange: (value: string) => void
  placeholder: string
  className?: string
  testId?: string
}) {
  const { t } = useTranslation()
  return (
    <div className={clsx('relative min-w-[10rem]', className)}>
      <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--text-dim)]" aria-hidden />
      <input
        type="text"
        role="searchbox"
        className="h-8 w-full border border-[var(--border)] bg-[var(--bg-2)] pl-8 pr-7 text-sm focus:border-[var(--accent)] focus:outline-none"
        placeholder={placeholder}
        aria-label={placeholder}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Escape' && value) { e.stopPropagation(); onChange('') } }}
        data-testid={testId}
      />
      {value && (
        <button
          type="button"
          className="absolute right-1.5 top-1/2 -translate-y-1/2 p-0.5 text-[var(--text-dim)] hover:text-[var(--text)]"
          aria-label={t('shared.clearSearch')}
          title={t('shared.clearSearch')}
          onClick={() => onChange('')}
        >
          <X size={14} />
        </button>
      )}
    </div>
  )
}
