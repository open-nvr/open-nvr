import { Children, useEffect, useRef, useState, type ReactNode } from 'react'
import { clsx } from 'clsx'
import { SearchBox } from './SearchBox'

/**
 * A long settings page with a search box that hides the sections whose text
 * does not contain the words typed. It reads each section's rendered text,
 * titles, help and field labels alike, so nothing keeps a separate keyword
 * list that drifts from the page. Hidden sections stay mounted: an unsaved
 * edit in one survives a search.
 */
export function SearchableSections({ placeholder, noMatch, children, className, barClassName, testId }: {
  placeholder: string
  noMatch: ReactNode
  children: ReactNode
  className?: string
  /** Classes for the bar holding the box (e.g. to make it sticky). */
  barClassName?: string
  testId?: string
}) {
  const [query, setQuery] = useState('')
  const [shown, setShown] = useState<number | null>(null)
  const listRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const root = listRef.current
    if (!root) return
    const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean)
    const apply = () => {
      let n = 0
      for (const el of Array.from(root.children) as HTMLElement[]) {
        const text = (el.textContent ?? '').toLowerCase()
        const hit = words.every((w) => text.includes(w))
        el.hidden = !hit
        if (hit && text.trim()) n += 1
      }
      setShown(n)
    }
    apply()
    // Sections load their settings on their own and render late; filter
    // them as they arrive. Only content changes are watched, not the
    // `hidden` this writes, so it cannot feed itself.
    const mo = new MutationObserver(apply)
    mo.observe(root, { childList: true, subtree: true, characterData: true })
    return () => mo.disconnect()
  }, [query])

  return (
    <div className={className} data-testid={testId}>
      <div className={clsx('flex flex-wrap items-center gap-2', barClassName)}>
        <SearchBox className="w-full sm:w-80" value={query} onChange={setQuery} placeholder={placeholder} />
      </div>
      <div ref={listRef} className="space-y-4">
        {Children.map(children, (child) => (child ? <div>{child}</div> : null))}
      </div>
      {query.trim() && shown === 0 && <div className="py-6 text-center text-sm text-[var(--text-dim)]">{noMatch}</div>}
    </div>
  )
}
