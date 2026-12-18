/**
 * Copyright (c) 2026 OpenNVR
 * This file is part of OpenNVR.
 *
 * OpenNVR is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * OpenNVR is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.
 */

// Camera groups: named sets of cameras ("Floor 2", "Entrances"). This page
// only makes and edits them; roles and people are given groups on the Roles
// and Users pages. "All cameras" is built in: it holds every camera,
// including ones added later, and cannot be changed. Superusers edit;
// people who administer access can look.

import { useEffect, useMemo, useState } from 'react'
import { FolderOpen, Lock, Pencil, Plus, Search, Trash2 } from 'lucide-react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { usePermissions } from '../../hooks/usePermissions'
import { useSnackbar } from '../../components/Snackbar'
import { useConfirm } from '../../components/ui/ConfirmDialog'
import { Modal } from '../../components/Modal'
import { Button } from '../../components/ui'
import { CameraThumb } from '../../components/live/CameraThumb'
import { useTranslation } from '../../i18n'
import { Pagination } from '../../components/ui/Pagination'
import { SearchBox } from '../../components/ui/SearchBox'
import { useClientPager } from '../../hooks/useClientPager'

type Group = {
  id: number
  name: string
  description?: string | null
  key?: string | null
  builtin?: boolean
  camera_count: number
  cameras: { id: number; name: string }[]
  roles: { role_id: number; role_name: string }[]
  users: { user_id: number; username: string }[]
}
type Cam = { id: number; name: string; location?: string | null }
type Draft = { id?: number; name: string; description: string; cameraIds: Set<number> }

const iconBtn = 'grid h-8 w-8 place-items-center rounded text-[var(--text-dim)] hover:text-[var(--text)] hover:bg-[var(--panel-2)] transition-colors'
const input = 'w-full bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm'

export function CameraGroupsManager() {
  const { t } = useTranslation()
  const { showSuccess } = useSnackbar()
  const confirm = useConfirm()
  const { isAdmin } = usePermissions()
  const { hasAnyPermission } = usePermissions()
  const canRead = hasAnyPermission('roles.view', 'users.view', 'cameras.assign')
  const canEdit = isAdmin
  const [groups, setGroups] = useState<Group[] | null>(null)
  const [cams, setCams] = useState<Cam[]>([])
  const [error, setError] = useState<string | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  // Search matches a group by its name, description or any camera in it.
  const [search, setSearch] = useState('')
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    const all = groups ?? []
    return q ? all.filter((g) => [g.name, g.description ?? '', ...g.cameras.map((c) => c.name)]
      .some((v) => v.toLowerCase().includes(q))) : all
  }, [groups, search])
  const pager = useClientPager(filtered, 20)

  const load = async () => {
    try {
      const { data } = await apiService.getCameraGroups()
      setGroups(data.groups ?? [])
      setCams(data.cameras ?? [])
      setError(null)
    } catch (e) {
      setError(extractApiError(e, t('cameraGroups.failedLoad')))
    }
  }
  useEffect(() => { if (canRead) void load() }, [canRead]) // eslint-disable-line react-hooks/exhaustive-deps

  const onDelete = async (g: Group) => {
    if (!(await confirm({ title: t('cameraGroups.confirmDelete', { name: g.name }), confirmLabel: t('cameraGroups.delete'), danger: true }))) return
    try {
      await apiService.deleteCameraGroup(g.id)
      showSuccess(t('cameraGroups.deleted'))
      await load()
    } catch (e) {
      setError(extractApiError(e, t('cameraGroups.failedSave')))
    }
  }

  if (!canRead) return <div className="text-sm text-[var(--warn)]">{t('admin.needsPermission', { perm: 'roles.view' })}</div>

  const givenTo = (g: Group) => {
    const parts = [
      g.roles.length ? t('cameraGroups.givenRoles', { count: g.roles.length }) : null,
      g.users.length ? t('cameraGroups.givenPeople', { count: g.users.length }) : null,
    ].filter(Boolean)
    return parts.length ? parts.join(' · ') : '—'
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-2 text-sm" data-testid="camera-groups">
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        {/* Search on the left and actions on the right, on every list page;
            the explanation sits between them. */}
        <SearchBox className="w-56 max-sm:w-full" value={search} onChange={(v) => { setSearch(v); pager.reset() }}
          placeholder={t('cameraGroups.searchGroups')} testId="camera-group-list-search" />
        <p className="min-w-0 flex-1 basis-64 text-xs text-[var(--text-dim)]">{t('cameraGroups.intro')}</p>
        {canEdit && (
          <Button variant="primary" className="shrink-0" onClick={() => setDraft({ name: '', description: '', cameraIds: new Set() })} data-testid="camera-group-add">
            <Plus size={16} /> {t('cameraGroups.add')}
          </Button>
        )}
      </div>
      {error && <div className="shrink-0 p-2 border border-[var(--danger)] text-[var(--danger)]">{error}</div>}
      <div className="min-h-[200px] flex-1 overflow-auto border border-[var(--border)]">
        <table className="w-full min-w-[36rem]">
          <thead className="sticky top-0 z-10 bg-[var(--panel-2)] text-left">
            <tr>
              <th className="p-2">{t('cameraGroups.name')}</th>
              <th className="p-2">{t('cameraGroups.description')}</th>
              <th className="p-2 whitespace-nowrap">{t('cameraGroups.camerasColumn')}</th>
              <th className="p-2 whitespace-nowrap">{t('cameraGroups.givenTo')}</th>
              <th className="p-2">{t('admin.actions')}</th>
            </tr>
          </thead>
          <tbody>
            {groups === null ? (
              <tr><td colSpan={5} className="p-3 text-[var(--text-dim)]">{t('userPerms.loading')}</td></tr>
            ) : pager.slice.map((g) => (
              <tr key={g.id} className="odd:bg-[var(--bg-2)] even:bg-[var(--panel)]" data-testid={`camera-group-${g.id}`}>
                <td className="p-2">
                  <span className="inline-flex items-center gap-2 font-medium">
                    <FolderOpen size={16} className="text-[var(--text-dim)]" /> {g.name}
                  </span>
                </td>
                <td className="p-2 text-[var(--text-dim)]">{g.description || ''}</td>
                <td className="p-2 whitespace-nowrap">
                  {g.builtin ? t('access.everyCamera') : t('cameraGroups.cameraCount', { count: g.camera_count })}
                </td>
                <td className="p-2 whitespace-nowrap text-[var(--text-dim)]" title={[...g.roles.map((r) => r.role_name), ...g.users.map((u) => u.username)].join(', ')}>{givenTo(g)}</td>
                <td className="p-2">
                  {g.builtin ? (
                    <span className="inline-flex items-center gap-1 px-1 text-xs text-[var(--text-dim)]" title={t('cameraGroups.builtinHint')}>
                      <Lock size={13} /> {t('admin.builtinRole')}
                    </span>
                  ) : canEdit ? (
                    <div className="flex items-center gap-0.5">
                      <button type="button" className={iconBtn} title={t('cameraGroups.edit')} aria-label={t('cameraGroups.edit')} data-testid={`camera-group-edit-${g.id}`}
                        onClick={() => setDraft({ id: g.id, name: g.name, description: g.description ?? '', cameraIds: new Set(g.cameras.map((c) => c.id)) })}>
                        <Pencil size={16} />
                      </button>
                      <button type="button" className={`${iconBtn} !text-[var(--danger)]`} title={t('cameraGroups.delete')} aria-label={t('cameraGroups.delete')} onClick={() => onDelete(g)}>
                        <Trash2 size={16} />
                      </button>
                    </div>
                  ) : null}
                </td>
              </tr>
            ))}
            {groups !== null && filtered.length === 0 && (
              <tr><td colSpan={5} className="p-3 text-center text-[var(--text-dim)]">{t('access.noMatch')}</td></tr>
            )}
          </tbody>
        </table>
      </div>
      <Pagination
        className="shrink-0 border border-[var(--border)] bg-[var(--panel-2)]"
        {...pager.props} pageSizeOptions={[10, 20, 50]}
        label={t('cameraGroups.groupsNoun')}
      />
      {draft && (
        <GroupEditor
          draft={draft}
          cameras={cams}
          onClose={() => setDraft(null)}
          onSaved={async (msg) => { setDraft(null); showSuccess(msg); await load() }}
        />
      )}
    </div>
  )
}

/** Make or edit a group: its name, and its cameras picked from stills. */
function GroupEditor({ draft, cameras, onClose, onSaved }: {
  draft: Draft
  cameras: Cam[]
  onClose: () => void
  onSaved: (message: string) => void
}) {
  const { t } = useTranslation()
  const [name, setName] = useState(draft.name)
  const [description, setDescription] = useState(draft.description)
  const [picked, setPicked] = useState<Set<number>>(new Set(draft.cameraIds))
  const [q, setQ] = useState('')
  const [onlyPicked, setOnlyPicked] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const shown = useMemo(() => {
    const s = q.trim().toLowerCase()
    return cameras.filter((c) => (!onlyPicked || picked.has(c.id))
      && (!s || c.name.toLowerCase().includes(s) || (c.location ?? '').toLowerCase().includes(s)))
  }, [cameras, q, onlyPicked, picked])

  const toggle = (id: number) => setPicked((cur) => {
    const next = new Set(cur)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    return next
  })
  const allShownPicked = shown.length > 0 && shown.every((c) => picked.has(c.id))
  const toggleShown = () => setPicked((cur) => {
    const next = new Set(cur)
    shown.forEach((c) => { if (allShownPicked) next.delete(c.id); else next.add(c.id) })
    return next
  })

  const save = async () => {
    if (!name.trim()) return
    setBusy(true)
    setError(null)
    const body = { name: name.trim(), description: description.trim(), camera_ids: Array.from(picked) }
    try {
      if (draft.id) await apiService.updateCameraGroup(draft.id, body)
      else await apiService.createCameraGroup(body)
      onSaved(t('cameraGroups.saved'))
    } catch (e) {
      setError(extractApiError(e, t('cameraGroups.failedSave')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open
      title={<span className="font-semibold flex items-center gap-2"><FolderOpen size={18} /> {draft.id ? t('cameraGroups.edit') : t('cameraGroups.add')}</span>}
      onClose={onClose}
      widthClassName="w-[calc(100vw-2rem)] max-w-4xl"
      closeOnBackdrop={false}
      data-testid="camera-group-editor"
      footer={
        <div className="flex items-center gap-2">
          <span className="text-xs text-[var(--text-dim)]" data-testid="camera-group-picked">{t('cameraGroups.picked', { count: picked.size })}</span>
          <Button variant="outline" className="ml-auto" onClick={onClose}>{t('admin.cancel')}</Button>
          <Button variant="primary" onClick={save} disabled={busy || !name.trim()} data-testid="camera-group-save">
            {busy ? t('userPerms.saving') : t('userPerms.save')}
          </Button>
        </div>
      }
    >
      <div className="space-y-3 p-1">
        {error && <div className="p-2 border border-[var(--danger)] text-[var(--danger)] text-sm">{error}</div>}
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="flex flex-col gap-1">
            <span className="text-xs text-[var(--text-dim)]">{t('cameraGroups.name')} *</span>
            <input className={input} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} autoFocus data-testid="camera-group-name" />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs text-[var(--text-dim)]">{t('cameraGroups.description')}</span>
            <input className={input} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={255} />
          </label>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <div className="relative min-w-[220px] flex-1">
            <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--text-dim)]" />
            <input className={`${input} pl-8`} value={q} onChange={(e) => setQ(e.target.value)} placeholder={t('cameraGroups.searchCameras')} aria-label={t('cameraGroups.searchCameras')} data-testid="camera-group-search" />
          </div>
          <label className="inline-flex items-center gap-1.5 text-[13px]">
            <input type="checkbox" checked={onlyPicked} onChange={(e) => setOnlyPicked(e.target.checked)} />
            {t('cameraGroups.onlyPicked')}
          </label>
          <button type="button" className="text-[13px] text-[var(--accent)] hover:underline disabled:opacity-50" onClick={toggleShown} disabled={shown.length === 0}>
            {allShownPicked ? t('cameraGroups.clearShown') : t('cameraGroups.pickShown', { count: shown.length })}
          </button>
        </div>
        {cameras.length === 0 ? (
          <div className="text-sm text-[var(--text-dim)]">{t('cameraGroups.noCamerasAtAll')}</div>
        ) : shown.length === 0 ? (
          <div className="text-sm text-[var(--text-dim)]">{t('access.noMatch')}</div>
        ) : (
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 md:grid-cols-4">
            {shown.map((c) => {
              const on = picked.has(c.id)
              return (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => toggle(c.id)}
                  aria-pressed={on}
                  className={`group relative overflow-hidden border text-left transition-colors ${on ? 'border-[var(--accent)] ring-2 ring-[var(--accent)]' : 'border-[var(--border)] hover:border-[var(--text-dim)]'}`}
                  data-testid={`camera-group-cam-${c.id}`}
                >
                  <span className="relative block aspect-video bg-[var(--bg-2)]">
                    <CameraThumb cameraId={c.id} alt={c.name} className="pointer-events-none absolute inset-0" />
                    <span className={`absolute left-1.5 top-1.5 grid h-5 w-5 place-items-center border text-[12px] font-bold ${on ? 'border-[var(--accent)] bg-[var(--accent)] text-white' : 'border-white/80 bg-black/30 text-transparent'}`}>✓</span>
                  </span>
                  <span className="block px-2 py-1">
                    <span className="block truncate text-[13px] font-medium">{c.name}</span>
                    <span className="block truncate text-xs text-[var(--text-dim)]">{c.location?.trim() || '—'}</span>
                  </span>
                </button>
              )
            })}
          </div>
        )}
      </div>
    </Modal>
  )
}
