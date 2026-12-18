/**
 * Copyright (c) 2026 OpenNVR
 * Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
 */

// What an upgrade gave or took when OpenNVR started enforcing a permission
// (server services/enforcement_migrations.py), with an undo per change.
// Shown on the Permissions screen only when the upgrade gave or took
// something (lib/enforcementChanges: "holds" records stay in the system
// events log); folded to one line once every change is undone, and the
// changes that concern the role being edited are marked.

import { useCallback, useEffect, useMemo, useState } from 'react'
import { ChevronDown, ChevronRight, ShieldAlert } from 'lucide-react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useDateFormat, useTranslation } from '../../i18n'
import { useSnackbar } from '../../components/Snackbar'
import { concernsRole, isFolded, reviewable } from '../../lib/enforcementChanges'

type Change = {
  n: number
  kind: 'role_grant' | 'user_allow' | 'role_strip' | 'role_holds' | 'user_holds'
  role?: string
  user?: string
  permission: string
  reverted_at?: string
  revert_skipped?: string
  // A change to a built-in role: built-in roles cannot be changed, so it is not undone.
  built_in?: boolean
}
type Migration = { id: string; permission: string; what?: string | null; ran_at: string; changes: Change[] }

// Folded per browser until a new upgrade adds changes.
const HIDDEN_KEY = 'opennvr.enforcementChanges.hidden'

export function EnforcementChanges({ onChanged, role }: { onChanged?: () => void; role?: string | null }) {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const { showSuccess } = useSnackbar()
  const [rows, setRows] = useState<Migration[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [hiddenSig, setHiddenSig] = useState(() => localStorage.getItem(HIDDEN_KEY) ?? '')
  // Opened on this visit although nothing is left to decide (not stored).
  const [openedSig, setOpenedSig] = useState('')

  const load = useCallback(async () => {
    try {
      const res = await apiService.getEnforcementMigrations()
      setRows(((res.data as any)?.migrations ?? [])
        .map((m: Migration) => ({ ...m, changes: reviewable(m.changes) }))
        .filter((m: Migration) => m.changes.length))
    } catch (e: any) {
      setError(extractApiError(e, t('admin.enforcement.failedLoad')))
    }
  }, [t])

  useEffect(() => { load() }, [load])

  const sig = useMemo(() => rows.map((m) => m.id).sort().join(','), [rows])
  const undoable = (c: Change) => !c.reverted_at && !c.built_in
  const open = rows.reduce((n, m) => n + m.changes.filter(undoable).length, 0)
  const newest = rows.reduce((d, m) => (m.ran_at > d ? m.ran_at : d), '')
  const collapsed = isFolded(sig, hiddenSig, open, openedSig)

  const toggle = () => {
    if (collapsed) {
      localStorage.removeItem(HIDDEN_KEY)
      setHiddenSig('')
      setOpenedSig(sig)
    } else {
      localStorage.setItem(HIDDEN_KEY, sig)
      setHiddenSig(sig)
      setOpenedSig('')
    }
  }

  const undo = async (id: string, n?: number) => {
    setBusy(true)
    setError(null)
    try {
      await apiService.revertEnforcementMigration(id, n)
      showSuccess(t('admin.enforcement.undone'))
      await load()
      onChanged?.()
    } catch (e: any) {
      setError(extractApiError(e, t('admin.enforcement.failedUndo')))
    } finally {
      setBusy(false)
    }
  }

  if (!rows.length && !error) return null

  const who = (c: Change) => c.role ?? c.user ?? ''
  const label = (c: Change) => {
    if (c.kind === 'role_grant') return t('admin.enforcement.roleGrant', { role: c.role ?? '' })
    if (c.kind === 'user_allow') return t('admin.enforcement.userAllow', { user: c.user ?? '' })
    if (c.kind === 'role_holds') return t('admin.enforcement.roleHolds', { role: c.role ?? '' })
    if (c.kind === 'user_holds') return t('admin.enforcement.userHolds', { user: c.user ?? '' })
    return t('admin.enforcement.roleStrip', { role: c.role ?? '' })
  }
  // The button says what undo does: a strip is undone by giving it back.
  const undoLabel = (c: Change) => c.kind === 'role_strip'
    ? t('admin.enforcement.giveBack', { who: who(c) })
    : t('admin.enforcement.takeFrom', { who: who(c) })

  return (
    <div className="border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] bg-[color-mix(in_oklab,var(--warn)_8%,var(--panel-2))] text-sm" data-testid="enforcement-changes">
      <button type="button" className="flex w-full items-center gap-2 px-3 py-2 text-left" onClick={toggle} aria-expanded={!collapsed}>
        <ShieldAlert size={16} className="shrink-0 text-[var(--warn)]" />
        <span className="font-semibold">{t('admin.enforcement.title', { date: fmt.date(newest) })}</span>
        <span className="text-[var(--text-dim)]">
          · {open ? t('admin.enforcement.summary', { count: open }) : t('admin.enforcement.allUndone')}
        </span>
        <span className="ml-auto inline-flex items-center gap-1 text-[var(--text-dim)]">
          {collapsed ? t('admin.enforcement.show') : t('admin.enforcement.hide')}
          {collapsed ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
        </span>
      </button>
      {!collapsed && (
        <div className="space-y-2 px-3 pb-3">
          <p className="text-[var(--text-dim)]">{t('admin.enforcement.intro')}</p>
          {error && <div className="text-[var(--danger)]">{error}</div>}
          {rows.map((m) => {
            const pending = m.changes.filter(undoable)
            return (
              <div key={m.id} className="border border-[var(--border)] bg-[var(--panel)] p-2.5" title={fmt.dateTime(m.ran_at)}>
                <div className="flex items-start gap-2">
                  <div className="min-w-0">
                    <div className="font-mono text-xs font-semibold">{m.permission}</div>
                    {m.what && <div>{t('admin.enforcement.needed', { what: m.what })}</div>}
                  </div>
                  {pending.length > 1 && (
                    <button className="ml-auto shrink-0 px-2 py-0.5 border border-[var(--border)] bg-[var(--panel-2)]" disabled={busy}
                            onClick={() => undo(m.id)}>{t('admin.enforcement.undoAll', { count: pending.length })}</button>
                  )}
                </div>
                <ul className="mt-1.5 space-y-1">
                  {m.changes.map((c) => (
                    <li key={c.n} className="flex items-center gap-2">
                      <span className="text-[var(--text-dim)]">•</span>
                      <span className={c.reverted_at ? 'line-through text-[var(--text-dim)]' : ''}>{label(c)}</span>
                      {concernsRole(c, role) && (
                        <span className="shrink-0 text-xs px-1 border border-[var(--accent)] text-[var(--accent)]">{t('admin.enforcement.thisRole')}</span>
                      )}
                      {c.reverted_at && (
                        <span className="text-xs text-[var(--text-dim)]">
                          {c.revert_skipped ? t('admin.enforcement.changedSince') : `(${t('admin.enforcement.undoneTag')})`}
                        </span>
                      )}
                      {c.built_in && !c.reverted_at && (
                        <span className="ml-auto shrink-0 text-xs text-[var(--text-dim)]" title={t('admin.builtinRoleHint')}>{t('admin.enforcement.builtinKept')}</span>
                      )}
                      {undoable(c) && (
                        <button className="ml-auto shrink-0 px-2 py-0.5 border border-[var(--border)] bg-[var(--panel-2)] whitespace-nowrap" disabled={busy}
                                onClick={() => undo(m.id, c.n)}>{undoLabel(c)}</button>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
