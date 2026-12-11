import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { X } from 'lucide-react'

export type ChipOption = { id: number; label: string; hint?: string }

type Props = {
  options: ChipOption[]
  value: number[]
  onChange: (ids: number[]) => void
  placeholder: string
  noMatch: string
  removeLabel: (label: string) => string
  emptyText?: string
  disabled?: boolean
  testId?: string
  /** Extra content inside a chip, after its label (a tag such as "main"). */
  chipTag?: (id: number, index: number) => React.ReactNode
  /** Makes a chip's label a button; ``chipClickLabel`` names what it does. */
  onChipClick?: (id: number, index: number) => void
  chipClickLabel?: (label: string, index: number) => string | undefined
}

/**
 * Selected items as removable chips, plus a search box that adds more.
 * Keyboard: type to filter, arrows to move, Enter to add, Escape to close,
 * Backspace in an empty box removes the last chip.
 */
export function ChipPicker({ options, value, onChange, placeholder, noMatch, removeLabel, emptyText, disabled, testId, chipTag, onChipClick, chipClickLabel }: Props) {
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const boxRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const listId = useId()

  const byId = useMemo(() => new Map(options.map((o) => [o.id, o])), [options])
  const chosen = value.map((id) => byId.get(id)).filter((o): o is ChipOption => !!o)
  const matches = useMemo(() => {
    const q = query.trim().toLowerCase()
    return options.filter((o) => !value.includes(o.id)
      && (!q || o.label.toLowerCase().includes(q) || (o.hint ?? '').toLowerCase().includes(q)))
  }, [options, value, query])

  useEffect(() => { setActive(0) }, [query, open])
  useEffect(() => {
    if (!open) return
    const outside = (e: PointerEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false)
    }
    window.addEventListener('pointerdown', outside, true)
    return () => window.removeEventListener('pointerdown', outside, true)
  }, [open])

  const add = (id: number) => {
    onChange([...value, id])
    setQuery('')
    inputRef.current?.focus()
  }
  const remove = (id: number) => {
    onChange(value.filter((v) => v !== id))
    // Keep focus in the box, so Escape and typing still go to the picker.
    inputRef.current?.focus()
  }

  const onKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); setActive((a) => Math.min(a + 1, Math.max(matches.length - 1, 0))) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((a) => Math.max(a - 1, 0)) }
    else if (e.key === 'Enter') {
      // Never submit the surrounding form from the search box.
      e.preventDefault()
      if (open && matches[active]) add(matches[active].id)
    }
    else if (e.key === 'Escape') { if (open) { e.stopPropagation(); setOpen(false) } }
    else if (e.key === 'Backspace' && !query && value.length) remove(value[value.length - 1])
  }

  return (
    <div ref={boxRef} className="relative" data-testid={testId}>
      <div
        className={`flex flex-wrap items-center gap-1.5 min-h-[40px] px-2 py-1.5 bg-[var(--bg-2)] border border-[var(--border)] ${disabled ? 'opacity-60' : 'cursor-text'}`}
        onClick={() => { if (!disabled) { inputRef.current?.focus(); setOpen(true) } }}
      >
        {chosen.map((o, i) => {
          const clickLabel = onChipClick && !disabled ? chipClickLabel?.(o.label, i) : undefined
          return (
          <span key={o.id} className="inline-flex items-center gap-1 pl-2 pr-1 py-0.5 text-sm bg-[var(--accent)]/15 text-[var(--text)] border border-[var(--accent)]/30" title={o.hint}>
            {clickLabel ? (
              <button
                type="button"
                className="hover:underline cursor-pointer"
                title={clickLabel}
                aria-label={clickLabel}
                onClick={(e) => { e.stopPropagation(); onChipClick?.(o.id, i) }}
              >
                {o.label}
              </button>
            ) : o.label}
            {chipTag?.(o.id, i)}
            {!disabled && (
              <button
                type="button"
                className="p-0.5 hover:bg-[var(--accent)]/25"
                aria-label={removeLabel(o.label)}
                title={removeLabel(o.label)}
                onClick={(e) => { e.stopPropagation(); remove(o.id) }}
              >
                <X size={12} />
              </button>
            )}
          </span>
          )
        })}
        {!chosen.length && emptyText && !open && !query && (
          <span className="text-sm text-[var(--text-dim)] pointer-events-none">{emptyText}</span>
        )}
        {!disabled && (
          <input
            ref={inputRef}
            className="flex-1 min-w-[10rem] bg-transparent outline-none text-sm py-0.5"
            value={query}
            placeholder={chosen.length || open ? placeholder : ''}
            onChange={(e) => { setQuery(e.target.value); setOpen(true) }}
            onFocus={() => setOpen(true)}
            onKeyDown={onKey}
            role="combobox"
            aria-expanded={open}
            aria-controls={listId}
            aria-autocomplete="list"
            aria-label={placeholder}
          />
        )}
      </div>
      {open && !disabled && (
        <ul id={listId} role="listbox" className="absolute z-20 left-0 right-0 mt-1 max-h-56 overflow-auto bg-[var(--panel)] border border-[var(--border)] shadow-lg">
          {matches.length === 0 ? (
            <li className="px-3 py-2 text-sm text-[var(--text-dim)]">{noMatch}</li>
          ) : matches.map((o, i) => (
            <li
              key={o.id}
              role="option"
              aria-selected={i === active}
              className={`px-3 py-1.5 text-sm cursor-pointer ${i === active ? 'bg-[var(--accent)]/15' : ''}`}
              onMouseEnter={() => setActive(i)}
              onMouseDown={(e) => { e.preventDefault(); add(o.id) }}
            >
              <div>{o.label}</div>
              {o.hint && <div className="text-[11px] text-[var(--text-dim)] truncate">{o.hint}</div>}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
