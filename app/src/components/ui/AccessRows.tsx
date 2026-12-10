// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// A list of things given to a role or a person (camera groups, cameras),
// each with its tiers (See, Manage, Hear), and a search box to add more.
// Turning See off turns Hear off too: hearing a camera needs seeing it.

import { useMemo, useRef, useState, type ReactNode } from 'react'
import { Search, X } from 'lucide-react'
import { Checkbox } from './form'
import { useTranslation } from '../../i18n'

export type Tiers = { view: boolean; manage: boolean; hear: boolean }
export type AccessItem = Tiers & { id: number }
export type AccessOption = { id: number; label: string; hint?: string; icon?: ReactNode }

const TIER_KEYS: (keyof Tiers)[] = ['view', 'manage', 'hear']

type Props = {
  items: AccessItem[]
  options: AccessOption[]
  onChange?: (items: AccessItem[]) => void
  /** No changes: the tiers show, the add box and remove buttons do not. */
  readOnly?: boolean
  addPlaceholder: string
  emptyText: string
  testId?: string
}

export function AccessRows({ items, options, onChange, readOnly, addPlaceholder, emptyText, testId }: Props) {
  const { t } = useTranslation()
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(false)
  const [hi, setHi] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const byId = useMemo(() => new Map(options.map((o) => [o.id, o])), [options])
  const given = useMemo(() => new Set(items.map((i) => i.id)), [items])
  const matches = useMemo(() => {
    const s = q.trim().toLowerCase()
    return options
      .filter((o) => !given.has(o.id))
      .filter((o) => !s || o.label.toLowerCase().includes(s) || (o.hint ?? '').toLowerCase().includes(s))
      .slice(0, 50)
  }, [options, given, q])

  const add = (id: number) => {
    onChange?.([...items, { id, view: true, manage: false, hear: false }])
    setQ('')
    setHi(0)
    inputRef.current?.focus()
  }
  const set = (id: number, key: keyof Tiers, on: boolean) => {
    onChange?.(items.map((i) => {
      if (i.id !== id) return i
      const next = { ...i, [key]: on }
      if (key === 'view' && !on) next.hear = false
      if (key === 'hear' && on) next.view = true
      return next
    }))
  }
  const remove = (id: number) => onChange?.(items.filter((i) => i.id !== id))

  return (
    <div className="space-y-2" data-testid={testId}>
      {!readOnly && (
        <div className="relative">
          <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--text-dim)]" />
          <input
            ref={inputRef}
            value={q}
            onChange={(e) => { setQ(e.target.value); setOpen(true); setHi(0) }}
            onFocus={() => setOpen(true)}
            onBlur={() => setTimeout(() => setOpen(false), 150)}
            onKeyDown={(e) => {
              if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); setHi((h) => Math.min(h + 1, matches.length - 1)) }
              else if (e.key === 'ArrowUp') { e.preventDefault(); setHi((h) => Math.max(h - 1, 0)) }
              else if (e.key === 'Enter' && open && matches[hi]) { e.preventDefault(); add(matches[hi].id) }
              else if (e.key === 'Escape' && open) { e.stopPropagation(); setOpen(false) }
            }}
            placeholder={addPlaceholder}
            aria-label={addPlaceholder}
            className="w-full bg-[var(--bg-2)] border border-[var(--border)] py-1.5 pl-8 pr-3 text-sm"
            data-testid={testId ? `${testId}-search` : undefined}
          />
          {open && (
            <div className="absolute z-20 mt-1 max-h-64 w-full overflow-auto border border-[var(--border)] bg-[var(--panel)] shadow-lg" role="listbox">
              {matches.length === 0 ? (
                <div className="px-3 py-2 text-sm text-[var(--text-dim)]">{t('access.noMatch')}</div>
              ) : matches.map((o, i) => (
                <button
                  key={o.id}
                  type="button"
                  role="option"
                  aria-selected={i === hi}
                  onMouseDown={(e) => e.preventDefault()}
                  onMouseEnter={() => setHi(i)}
                  onClick={() => add(o.id)}
                  className={`flex w-full items-center gap-2 px-3 py-1.5 text-left text-sm ${i === hi ? 'bg-[var(--panel-2)]' : ''}`}
                  data-testid={testId ? `${testId}-option-${o.id}` : undefined}
                >
                  {o.icon}
                  <span className="min-w-0 flex-1 truncate">{o.label}</span>
                  {o.hint && <span className="shrink-0 text-xs text-[var(--text-dim)]">{o.hint}</span>}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
      {items.length === 0 ? (
        <div className="border border-dashed border-[var(--border)] px-3 py-3 text-sm text-[var(--text-dim)]">{emptyText}</div>
      ) : (
        <ul className="divide-y divide-[var(--border)] border border-[var(--border)]">
          {items.map((i) => {
            const o = byId.get(i.id)
            return (
              <li key={i.id} className="flex items-center gap-3 px-3 py-1.5" data-testid={testId ? `${testId}-row-${i.id}` : undefined}>
                {o?.icon}
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm">{o?.label ?? `#${i.id}`}</div>
                  {o?.hint && <div className="truncate text-xs text-[var(--text-dim)]">{o.hint}</div>}
                </div>
                <div className="flex shrink-0 items-center gap-3">
                  {TIER_KEYS.map((k) => (
                    <Checkbox
                      key={k}
                      className="!items-center !text-[13px]"
                      label={t(`cameraGroups.tier.${k}`)}
                      checked={i[k]}
                      disabled={readOnly}
                      onChange={(e) => set(i.id, k, e.target.checked)}
                    />
                  ))}
                </div>
                {!readOnly && (
                  <button
                    type="button"
                    onClick={() => remove(i.id)}
                    className="grid h-7 w-7 shrink-0 place-items-center rounded text-[var(--text-dim)] hover:bg-[var(--panel-2)] hover:text-[var(--danger)]"
                    title={t('access.remove')}
                    aria-label={t('access.remove')}
                  >
                    <X size={15} />
                  </button>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}

/** Whether two lists give the same things at the same tiers. */
export function sameAccess(a: AccessItem[], b: AccessItem[]): boolean {
  if (a.length !== b.length) return false
  const m = new Map(b.map((i) => [i.id, i]))
  return a.every((i) => {
    const o = m.get(i.id)
    return !!o && o.view === i.view && o.manage === i.manage && o.hear === i.hear
  })
}
