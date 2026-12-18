// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// The cameras a role reaches: camera groups ("All cameras" for every one,
// including cameras added later) and single cameras, each per tier. What
// the role may DO there still comes from its permissions. Superusers change
// it; people who administer access can look.

import { useEffect, useMemo, useState } from 'react'
import { Camera, FolderOpen } from 'lucide-react'
import { Modal } from '../../components/Modal'
import { Button } from '../../components/ui'
import { AccessRows, sameAccess, type AccessItem, type AccessOption } from '../../components/ui/AccessRows'
import { CameraThumb } from '../../components/live/CameraThumb'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useTranslation } from '../../i18n'
import { usePermissions } from '../../hooks/usePermissions'

type GroupRow = { group_id: number; name: string; key?: string | null; camera_count: number; view: boolean; manage: boolean; hear: boolean }
type CamRow = { camera_id: number; name: string; view: boolean; manage: boolean; hear: boolean }
type Group = { id: number; name: string; key?: string | null; camera_count: number }
type Cam = { id: number; name: string; location?: string | null }

export const thumbIcon = (id: number, name: string) => (
  <span className="relative block h-7 w-12 shrink-0 overflow-hidden bg-[var(--bg-2)]">
    <CameraThumb cameraId={id} alt={name} className="absolute inset-0" />
  </span>
)

export function groupOptions(groups: Group[], t: (k: string, v?: Record<string, string | number>) => string): AccessOption[] {
  return groups.map((g) => ({
    id: g.id,
    label: g.name,
    hint: g.key === 'all' ? t('access.everyCamera') : t('cameraGroups.cameraCount', { count: g.camera_count }),
    icon: <FolderOpen size={16} className="shrink-0 text-[var(--text-dim)]" />,
  }))
}

export function RoleCamerasDialog({ role, onClose, onSaved }: {
  role: { id: number; name: string }
  onClose: () => void
  onSaved?: () => void
}) {
  const { t } = useTranslation()
  const { isAdmin } = usePermissions()
  const canEdit = isAdmin
  const [groups, setGroups] = useState<Group[]>([])
  const [cams, setCams] = useState<Cam[]>([])
  const [given, setGiven] = useState<{ groups: AccessItem[]; cameras: AccessItem[] } | null>(null)
  const [draftGroups, setDraftGroups] = useState<AccessItem[]>([])
  const [draftCams, setDraftCams] = useState<AccessItem[]>([])
  const [camNames, setCamNames] = useState<Map<number, string>>(new Map())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    Promise.all([apiService.getCameraGroups(), apiService.getRoleCameraAccess(role.id)])
      .then(([g, a]) => {
        if (!live) return
        setGroups(g.data.groups ?? [])
        setCams(g.data.cameras ?? [])
        const gs = (a.data.groups as GroupRow[]).map((r) => ({ id: r.group_id, view: r.view, manage: r.manage, hear: r.hear }))
        const cs = (a.data.cameras as CamRow[]).map((r) => ({ id: r.camera_id, view: r.view, manage: r.manage, hear: r.hear }))
        setCamNames(new Map((a.data.cameras as CamRow[]).map((r) => [r.camera_id, r.name])))
        setGiven({ groups: gs, cameras: cs })
        setDraftGroups(gs)
        setDraftCams(cs)
      })
      .catch((e) => live && setError(extractApiError(e, t('access.loadFailed'))))
    return () => { live = false }
  }, [role.id, t])

  const camOptions = useMemo<AccessOption[]>(() => {
    const list: Cam[] = cams.length ? cams : Array.from(camNames, ([id, name]) => ({ id, name }))
    return list.map((c) => ({ id: c.id, label: c.name, hint: c.location ?? undefined, icon: thumbIcon(c.id, c.name) }))
  }, [cams, camNames])

  const dirty = !!given && (!sameAccess(draftGroups, given.groups) || !sameAccess(draftCams, given.cameras))
  const hasAll = draftGroups.some((g) => groups.find((x) => x.id === g.id)?.key === 'all' && g.view)

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      await apiService.setRoleCameraAccess(role.id, {
        groups: draftGroups.map((g) => ({ group_id: g.id, view: g.view, manage: g.manage, hear: g.hear })),
        cameras: draftCams.map((c) => ({ camera_id: c.id, view: c.view, manage: c.manage, hear: c.hear })),
      })
      onSaved?.()
      onClose()
    } catch (e) {
      setError(extractApiError(e, t('access.saveFailed')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open
      title={<span className="font-semibold flex items-center gap-2"><Camera size={18} /> {t('access.roleTitle', { role: role.name })}</span>}
      onClose={onClose}
      widthClassName="w-[calc(100vw-2rem)] max-w-2xl"
      closeOnBackdrop={false}
      data-testid="role-cameras-dialog"
      footer={
        <div className="flex items-center justify-end gap-2">
          <Button variant="outline" onClick={onClose}>{canEdit ? t('admin.cancel') : t('userPerms.close')}</Button>
          {canEdit && (
            <Button variant="primary" onClick={save} disabled={busy || !dirty} data-testid="role-cameras-save">
              {busy ? t('userPerms.saving') : t('userPerms.save')}
            </Button>
          )}
        </div>
      }
    >
      <div className="space-y-4 p-1">
        {error && (
          <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">{error}</div>
        )}
        <p className="text-xs text-[var(--text-dim)]">{t('access.roleIntro')}</p>
        {given === null && !error ? (
          <div className="text-sm text-[var(--text-dim)]">{t('userPerms.loading')}</div>
        ) : (
          <>
            <section className="space-y-2">
              <h3 className="text-sm font-semibold">{t('access.groups')}</h3>
              <AccessRows
                items={draftGroups}
                options={groupOptions(groups, t)}
                onChange={setDraftGroups}
                readOnly={!canEdit}
                addPlaceholder={t('access.addGroup')}
                emptyText={t('access.noGroups')}
                testId="role-groups"
              />
            </section>
            <section className="space-y-2">
              <h3 className="text-sm font-semibold">{t('access.cameras')}</h3>
              {hasAll && draftCams.length === 0 ? (
                <p className="text-xs text-[var(--text-dim)]">{t('access.allCoversCameras')}</p>
              ) : null}
              <AccessRows
                items={draftCams}
                options={camOptions}
                onChange={setDraftCams}
                readOnly={!canEdit}
                addPlaceholder={t('access.addCamera')}
                emptyText={t('access.noCameras')}
                testId="role-cams"
              />
            </section>
          </>
        )}
      </div>
    </Modal>
  )
}
