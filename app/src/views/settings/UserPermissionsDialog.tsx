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
import { groupPermissions, permissionGroupLabel } from '../../lib/permissionGroups'
import { SearchBox } from '../../components/ui/SearchBox'

// The catalogue's group and readable label for each permission (GET
// /permissions/), so this dialog lists them like the role Permissions page.
type CatalogueEntry = { name: string; group?: string | null; label?: string | null; builtin?: boolean }
type Show = 'all' | 'allowed' | 'not' | 'own'

type Props = {
  user: { id: number; username: string }
  onClose: () => void
  onChanged: () => void
  /** Open showing only the permissions set for this user (from the "+N own" badge). */
  ownOnly?: boolean
}

// Permission | Has it | For this user, the same widths in every group.
const ROW = 'grid grid-cols-[minmax(0,1fr)_8rem_13rem] items-center gap-3'

export function UserPermissionsDialog({ user, onClose, onChanged, ownOnly = false }: Props) {
  const { t } = useTranslation()
  const [rows, setRows] = useState<PermissionRow[] | null>(null)
  const [superuser, setSuperuser] = useState(false)
  const [role, setRole] = useState<string | null>(null)
  const [edits, setEdits] = useState<Record<string, OverrideWord>>({})
  const [filter, setFilter] = useState('')
  const [show, setShow] = useState<Show>(ownOnly ? 'own' : 'all')
  const [catalogue, setCatalogue] = useState<Record<string, CatalogueEntry>>({})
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
  useEffect(() => {
    // Only for grouping and labels: without it the rows still list, ungrouped.
    apiService.getPermissions().then(({ data }) => {
      const list: CatalogueEntry[] = (data as { permissions?: CatalogueEntry[] })?.permissions ?? (Array.isArray(data) ? data : [])
      setCatalogue(Object.fromEntries(list.map((p) => [p.name, p])))
    }).catch(() => { /* ungrouped */ })
  }, [])

  const changes = useMemo(() => pendingChanges(rows ?? [], edits), [rows, edits])
  const changed = Object.keys(changes).length
  // "Own" = set for this user alone, or being changed now (so a row does
  // not vanish while you switch it back to Role).
  const isOwn = useCallback((r: PermissionRow) => r.override !== 'inherit' || r.name in edits, [edits])
  const ownCount = useMemo(() => (rows ?? []).filter((r) => r.override !== 'inherit').length, [rows])
  const shownTotal = useMemo(() => (rows ?? []).filter(isShownPermission).length, [rows])
  const shown = useMemo(() => {
    const q = filter.trim().toLowerCase()
    const pass = (r: PermissionRow) => show === 'all' || (show === 'own' ? isOwn(r) : (show === 'allowed') === r.effective)
    return (rows ?? []).filter((r) => isShownPermission(r) && pass(r) && (!q || [r.name, r.description, catalogue[r.name]?.label,
      catalogue[r.name]?.group].some((v) => (v ?? '').toLowerCase().includes(q))))
  }, [rows, filter, show, isOwn, catalogue])
  const grouped = useMemo(() => groupPermissions(shown.map((r) => ({ ...r, group: catalogue[r.name]?.group,
    builtin: catalogue[r.name]?.builtin, label: catalogue[r.name]?.label }))), [shown, catalogue])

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
        {/* The same controls, in the same places, as the role Permissions page. */}
        <div className="flex flex-wrap items-center gap-2">
          <SearchBox className="flex-1 sm:max-w-xs" value={filter} onChange={setFilter}
            placeholder={t('admin.perm.search')} testId="user-perms-search" />
          <SegmentedControl<Show> label={t('admin.perm.show')} showLabel value={show} onChange={setShow}
            options={[
              { value: 'all', label: t('admin.perm.show.all') },
              { value: 'allowed', label: t('admin.perm.show.given') },
              { value: 'not', label: t('admin.perm.show.not') },
              ...(superuser ? [] : [{ value: 'own' as const, label: t('userPerms.showOwn', { count: ownCount }), title: t('userPerms.showOwnHelp') }]),
            ]} />
          <span className="text-xs text-[var(--text-dim)] tabular-nums">{t('admin.perm.shown', { shown: shown.length, total: shownTotal })}</span>
        </div>
        {rows === null ? (
          <div className="text-sm text-[var(--text-dim)]">{t('userPerms.loading')}</div>
        ) : (
          <div className="space-y-3">
            {/* One column header for every group, so the columns line up. */}
            <div className={`${ROW} px-2 text-xs font-semibold text-[var(--text-dim)]`}>
              <span>{t('userPerms.permission')}</span><span>{t('userPerms.result')}</span><span>{t('userPerms.setting')}</span>
            </div>
            {grouped.map(([group, perms]) => {
              const allowed = perms.filter((r) => r.effective).length
              return (
                <fieldset key={group} className="border border-[var(--border)] p-2" data-testid={`user-perms-group-${group}`}>
                  <legend className="px-1 text-sm font-semibold">
                    {group === 'Custom' ? t('admin.perm.customGroup') : permissionGroupLabel(t, group)}
                    <span className="ml-2 font-normal text-xs text-[var(--text-dim)]">{t('admin.perm.heldCount', { held: allowed, total: perms.length })}</span>
                  </legend>
                  <div className="space-y-1">
                    {perms.map((r) => {
                      const value = edits[r.name] ?? r.override
                      const dirty = value !== r.override
                      return (
                        <div key={r.name} className={`${ROW} bg-[var(--panel-2)] p-2 text-sm`} data-testid={`perm-row-${r.name}`}>
                          <div className="min-w-0">
                            <div className="font-medium">{r.label || r.name}</div>
                            <div className="font-mono text-xs text-[var(--text-dim)]">{r.name}</div>
                            {r.description && r.description !== r.name && r.description !== r.label && (
                              <div className="text-xs text-[var(--text-dim)]">{r.description}</div>
                            )}
                          </div>
                          <div className="whitespace-nowrap">
                            <Badge variant={r.effective ? 'success' : 'neutral'}>{r.effective ? t('userPerms.yes') : t('userPerms.no')}</Badge>
                            <div className="text-[11px] text-[var(--text-dim)]">{dirty ? t('userPerms.unsaved') : sourceText(r)}</div>
                          </div>
                          <div>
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
                          </div>
                        </div>
                      )
                    })}
                  </div>
                </fieldset>
              )
            })}
            {shown.length === 0 && <div className="text-sm text-[var(--text-dim)]">{t('admin.perm.noMatch')}</div>}
          </div>
        )}
      </div>
    </Modal>
  )
}
