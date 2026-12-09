/**
 * Copyright (c) 2026 OpenNVR
 * Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
 */

// What an upgrade gave or took when OpenNVR started enforcing a permission
// (server services/enforcement_migrations.py), with an undo per change.
// Shown on the Permissions screen only when there is something to show.

import { useCallback, useEffect, useState } from 'react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useDateFormat, useTranslation } from '../../i18n'
import { useSnackbar } from '../../components/Snackbar'

type Change = {
  n: number
  kind: 'role_grant' | 'user_allow' | 'role_strip' | 'role_holds' | 'user_holds'
  role?: string
  user?: string
  permission: string
  reverted_at?: string
  revert_skipped?: string
}
type Migration = { id: string; permission: string; ran_at: string; changes: Change[] }

export function EnforcementChanges({ onChanged }: { onChanged?: () => void }) {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const { showSuccess } = useSnackbar()
  const [rows, setRows] = useState<Migration[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      const res = await apiService.getEnforcementMigrations()
      setRows(((res.data as any)?.migrations ?? []).filter((m: Migration) => m.changes?.length))
    } catch (e: any) {
      setError(extractApiError(e, t('admin.enforcement.failedLoad')))
    }
  }, [t])

  useEffect(() => { load() }, [load])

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

  const label = (c: Change) => {
    if (c.kind === 'role_grant') return t('admin.enforcement.roleGrant', { role: c.role ?? '', permission: c.permission })
    if (c.kind === 'user_allow') return t('admin.enforcement.userAllow', { user: c.user ?? '', permission: c.permission })
    if (c.kind === 'role_holds') return t('admin.enforcement.roleHolds', { role: c.role ?? '', permission: c.permission })
    if (c.kind === 'user_holds') return t('admin.enforcement.userHolds', { user: c.user ?? '', permission: c.permission })
    return t('admin.enforcement.roleStrip', { role: c.role ?? '', permission: c.permission })
  }

  return (
    <div className="space-y-2 border border-[var(--border)] bg-[var(--panel-2)] p-3 text-sm">
      <h3 className="font-semibold">{t('admin.enforcement.title')}</h3>
      <p className="text-[var(--text-dim)]">{t('admin.enforcement.intro')}</p>
      {error && <div className="text-[var(--danger)]">{error}</div>}
      {rows.map(m => {
        const open = m.changes.some(c => !c.reverted_at)
        return (
          <div key={m.id} className="space-y-1">
            <div className="flex items-center gap-2">
              <span className="font-medium">{m.permission}</span>
              <span className="text-[var(--text-dim)]">{fmt.dateTime(m.ran_at)}</span>
              {open && (
                <button className="ml-auto px-2 py-0.5 border border-[var(--border)]" disabled={busy}
                        onClick={() => undo(m.id)}>{t('admin.enforcement.undoAll')}</button>
              )}
            </div>
            <ul className="space-y-1">
              {m.changes.map(c => (
                <li key={c.n} className="flex items-center gap-2">
                  <span className={c.reverted_at ? 'line-through text-[var(--text-dim)]' : ''}>{label(c)}</span>
                  {c.reverted_at && c.revert_skipped && (
                    <span className="text-[var(--text-dim)]">{t('admin.enforcement.changedSince')}</span>
                  )}
                  {!c.reverted_at && (
                    <button className="ml-auto px-2 py-0.5 border border-[var(--border)]" disabled={busy}
                            onClick={() => undo(m.id, c.n)}>{t('admin.enforcement.undo')}</button>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )
      })}
    </div>
  )
}
