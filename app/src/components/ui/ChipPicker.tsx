import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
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
  /** Close the list once an item is added; it opens again on a click, on
   *  typing or on ArrowDown, never on focus alone (which adding gives back). */
  closeOnPick?: boolean
}

/** Where the list goes: under the box, or above it when there is more room
 *  there. Fixed to the viewport, so a dialog's scrolling never clips it. */
type Place = { left: number; width: number; top?: number; bottom?: number; maxHeight: number }

const LIST_MAX = 224 // px, the old max-h-56
const GAP = 4

function placeBelowOrAbove(box: DOMRect): Place {
  const below = window.innerHeight - box.bottom - GAP * 2
  const above = box.top - GAP * 2
  const up = below < Math.min(LIST_MAX, 160) && above > below
  const room = Math.max(up ? above : below, 80)
  return up
    ? { left: box.left, width: box.width, bottom: window.innerHeight - box.top + GAP, maxHeight: Math.min(LIST_MAX, room) }
    : { left: box.left, width: box.width, top: box.bottom + GAP, maxHeight: Math.min(LIST_MAX, room) }
}

/**
 * Selected items as removable chips, plus a search box that adds more.
 * Keyboard: type to filter, arrows to move, Enter to add, Escape to close,
 * Backspace in an empty box removes the last chip.
 */
export function ChipPicker({ options, value, onChange, placeholder, noMatch, removeLabel, emptyText, disabled, testId, chipTag, onChipClick, chipClickLabel, closeOnPick }: Props) {
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const [place, setPlace] = useState<Place | null>(null)
  const boxRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLUListElement>(null)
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
      const t = e.target as Node
      // The list lives in document.body, outside the box: a click on it is inside.
      if (boxRef.current?.contains(t) || listRef.current?.contains(t)) return
      setOpen(false)
    }
    window.addEventListener('pointerdown', outside, true)
    return () => window.removeEventListener('pointerdown', outside, true)
  }, [open])

  // Follow the box while the list is open: a dialog scrolling, the window
  // resizing, chips wrapping onto a new line.
  useLayoutEffect(() => {
    if (!open || disabled) { setPlace(null); return }
    const update = () => { if (boxRef.current) setPlace(placeBelowOrAbove(boxRef.current.getBoundingClientRect())) }
    update()
    window.addEventListener('scroll', update, true)
    window.addEventListener('resize', update)
    const seen = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(update) : null
    if (seen && boxRef.current) seen.observe(boxRef.current)
    return () => {
      window.removeEventListener('scroll', update, true)
      window.removeEventListener('resize', update)
      seen?.disconnect()
    }
  }, [open, disabled, value.length])

  const add = (id: number) => {
    onChange([...value, id])
    setQuery('')
    if (closeOnPick) setOpen(false)
    inputRef.current?.focus()
  }
  const remove = (id: number) => {
    onChange(value.filter((v) => v !== id))
    // Keep focus in the box, so Escape and typing still go to the picker.
    inputRef.current?.focus()
  }

  const onKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      // The first press opens the list on its first item; later ones move down.
      if (!open) { setOpen(true); setActive(0) }
      else setActive((a) => Math.min(a + 1, Math.max(matches.length - 1, 0)))
    }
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
        {!chosen.length && emptyText && !open && !query && !closeOnPick && (
          <span className="text-sm text-[var(--text-dim)] pointer-events-none">{emptyText}</span>
        )}
        {!disabled && (
          <input
            ref={inputRef}
            className="flex-1 min-w-[10rem] bg-transparent outline-none text-sm py-0.5"
            value={query}
            placeholder={chosen.length || open || closeOnPick ? placeholder : ''}
            onChange={(e) => { setQuery(e.target.value); setOpen(true) }}
            onFocus={() => { if (!closeOnPick) setOpen(true) }}
            onKeyDown={onKey}
            role="combobox"
            aria-expanded={open}
            aria-controls={listId}
            aria-autocomplete="list"
            aria-label={placeholder}
          />
        )}
      </div>
      {open && !disabled && place && createPortal(
        <ul
          ref={listRef}
          id={listId}
          role="listbox"
          data-testid={testId ? `${testId}-list` : undefined}
          // Above dialogs (Modal is z-50); fixed, so their scrolling never clips it.
          className="fixed z-[60] overflow-auto bg-[var(--panel)] border border-[var(--border)] shadow-lg"
          style={place}
        >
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
        </ul>,
        document.body,
      )}
    </div>
  )
}
