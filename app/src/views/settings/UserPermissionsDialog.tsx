// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// One user's permissions over their role (#1154): each permission can
// follow the role, be allowed, or be denied, and the dialog shows the
// result and where it comes from. Changes are held here until Save, which
// sends only what changed; the server checks every entry before applying
// any, so a refused save changes nothing.

import { useCallback, useEffect, useMemo, useState } from 'react'
import { ShieldCheck } from 'lucide-react'
import { Modal } from '../../components/Modal'
import { Badge, Button } from '../../components/ui'
import { SegmentedControl } from '../../components/ui/SegmentedControl'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useTranslation } from '../../i18n'
import { pendingChanges, type OverrideWord, type PermissionRow } from '../../lib/permissionOverrides'
import { isShownPermission } from '../../lib/hiddenFeatures'

type Props = {
  user: { id: number; username: string }
  onClose: () => void
  onChanged: () => void
  /** Open showing only the permissions set for this user (from the "+N own" badge). */
  ownOnly?: boolean
}

export function UserPermissionsDialog({ user, onClose, onChanged, ownOnly = false }: Props) {
  const { t } = useTranslation()
  const [rows, setRows] = useState<PermissionRow[] | null>(null)
  const [superuser, setSuperuser] = useState(false)
  const [role, setRole] = useState<string | null>(null)
  const [edits, setEdits] = useState<Record<string, OverrideWord>>({})
  const [filter, setFilter] = useState('')
  const [onlyOwn, setOnlyOwn] = useState(ownOnly)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const take = (data: { permissions?: PermissionRow[]; is_superuser?: boolean; role?: string | null; roles?: string[] }) => {
    setRows(data.permissions ?? [])
    setSuperuser(!!data.is_superuser)
    // Every role the user holds (#1154 step 6), the primary one first.
    setRole(data.roles?.length ? data.roles.join(' + ') : (data.role ?? null))
  }

  const load = useCallback(async () => {
    try {
      const { data } = await apiService.userPermissions(user.id)
      take(data)
    } catch (e) {
      setError(extractApiError(e, t('userPerms.loadFailed')))
    }
  }, [user.id, t])

  useEffect(() => { load() }, [load])

  const changes = useMemo(() => pendingChanges(rows ?? [], edits), [rows, edits])
  const changed = Object.keys(changes).length
  // "Own" = set for this user alone, or being changed now (so a row does
  // not vanish while you switch it back to Role).
  const isOwn = useCallback((r: PermissionRow) => r.override !== 'inherit' || r.name in edits, [edits])
  const ownCount = useMemo(() => (rows ?? []).filter((r) => r.override !== 'inherit').length, [rows])
  const shown = useMemo(() => {
    const q = filter.trim().toLowerCase()
    return (rows ?? []).filter((r) => isShownPermission(r) && (!onlyOwn || isOwn(r)) && (!q || r.name.toLowerCase().includes(q)
      || (r.description ?? '').toLowerCase().includes(q)))
  }, [rows, filter, onlyOwn, isOwn])

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const { data } = await apiService.setUserPermissionOverrides(user.id, changes)
      take(data)
      setEdits({})
      onChanged()
      // Saved: done here, like the other user dialogs.
      onClose()
    } catch (e) {
      setError(extractApiError(e, t('userPerms.saveFailed')))
    } finally {
      setBusy(false)
    }
  }

  const sourceText = (r: PermissionRow) => {
    if (r.source === 'superuser') return t('userPerms.fromSuperuser')
    if (r.source === 'override:allow') return t('userPerms.fromAllow')
    if (r.source === 'override:deny') return t('userPerms.fromDeny')
    if (r.source.startsWith('role:')) return t('userPerms.fromRole', { role: r.source.slice(5) })
    return t('userPerms.fromNone', { role: role ?? '—' })
  }

  return (
    <Modal
      open
      title={<span className="font-semibold flex items-center gap-2"><ShieldCheck size={18} /> {t('userPerms.title', { user: user.username })}</span>}
      onClose={onClose}
      widthClassName="w-[calc(100vw-2rem)] max-w-3xl"
      closeOnBackdrop={false}
      data-testid="user-permissions-dialog"
      // Pinned below the scrolling list, so the buttons are always in view.
      footer={(
        <div className="flex w-full items-center justify-between gap-2">
          <span className="text-xs text-[var(--text-dim)]">{changed ? t('userPerms.pending', { count: changed }) : ''}</span>
          <div className="flex gap-2">
            {changed > 0 && <Button variant="outline" onClick={() => setEdits({})} disabled={busy}>{t('userPerms.discard')}</Button>}
            <Button variant="outline" onClick={onClose}>{t('userPerms.close')}</Button>
            {!superuser && (
              <Button variant="primary" onClick={save} disabled={busy || changed === 0} data-testid="user-permissions-save">
                {busy ? t('userPerms.saving') : t('userPerms.save')}
              </Button>
            )}
          </div>
        </div>
      )}
    >
      <div className="space-y-3 p-1">
        {error && (
          <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">{error}</div>
        )}
        <p className="text-xs text-[var(--text-dim)]">
          {superuser ? t('userPerms.superuserNote') : t('userPerms.intro', { role: role ?? '—' })}
        </p>
        <input
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder={t('userPerms.search')}
          aria-label={t('userPerms.search')}
          className="w-full bg-[var(--bg-2)] border border-[var(--border)] px-3 py-1.5 text-sm"
        />
        {!superuser && (
          <label className="inline-flex items-center gap-2 text-sm" data-testid="user-perms-own-only">
            <input type="checkbox" className="accent-[var(--accent)]" checked={onlyOwn} onChange={(e) => setOnlyOwn(e.target.checked)} />
            {t('userPerms.ownOnly', { count: ownCount })}
          </label>
        )}
        {rows === null ? (
          <div className="text-sm text-[var(--text-dim)]">{t('userPerms.loading')}</div>
        ) : (
          <div className="border border-[var(--border)]">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-[var(--panel-2)] text-left">
                <tr>
                  <th className="p-2">{t('userPerms.permission')}</th>
                  <th className="p-2">{t('userPerms.result')}</th>
                  <th className="p-2">{t('userPerms.setting')}</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((r) => {
                  const value = edits[r.name] ?? r.override
                  const dirty = value !== r.override
                  return (
                    <tr key={r.name} className="odd:bg-[var(--bg-2)] even:bg-[var(--panel)]" data-testid={`perm-row-${r.name}`}>
                      <td className="p-2">
                        <div className="font-mono text-xs">{r.name}</div>
                        {r.description && r.description !== r.name && (
                          <div className="text-[11px] text-[var(--text-dim)]">{r.description}</div>
                        )}
                      </td>
                      <td className="p-2 whitespace-nowrap">
                        <Badge variant={r.effective ? 'success' : 'neutral'}>{r.effective ? t('userPerms.yes') : t('userPerms.no')}</Badge>
                        <div className="text-[11px] text-[var(--text-dim)]">{dirty ? t('userPerms.unsaved') : sourceText(r)}</div>
                      </td>
                      <td className="p-2">
                        {superuser ? (
                          <span className="text-xs text-[var(--text-dim)]">—</span>
                        ) : (
                          <SegmentedControl<OverrideWord>
                            label={t('userPerms.settingFor', { permission: r.name })}
                            value={value}
                            onChange={(v) => setEdits((e) => ({ ...e, [r.name]: v }))}
                            options={[
                              { value: 'inherit', label: t('userPerms.inherit'), title: t('userPerms.inheritHelp') },
                              // Full access is given through a role, never to one user.
                              ...(r.name === 'full_access' ? [] : [{ value: 'allow' as const, label: t('userPerms.allow') }]),
                              { value: 'deny', label: t('userPerms.deny') },
                            ]}
                          />
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </Modal>
  )
}
