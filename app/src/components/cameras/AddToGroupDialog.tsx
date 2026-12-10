// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Cameras page's "Add to camera group": put the selected cameras in a
// group that exists, or make a new group of them. Superusers only (the
// server says so too).

import { useEffect, useState } from 'react'
import { FolderPlus } from 'lucide-react'
import { Modal } from '../Modal'
import { Button } from '../ui'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useTranslation } from '../../i18n'

type Group = { id: number; name: string; key?: string | null; camera_count: number }

export function AddToGroupDialog({ cameraIds, onClose, onDone }: {
  cameraIds: number[]
  onClose: () => void
  onDone: (message: string) => void
}) {
  const { t } = useTranslation()
  const [groups, setGroups] = useState<Group[] | null>(null)
  const [mode, setMode] = useState<'new' | 'existing'>('new')
  const [groupId, setGroupId] = useState<number | ''>('')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    apiService.getCameraGroups()
      .then(({ data }) => {
        const editable = ((data.groups ?? []) as Group[]).filter((g) => g.key !== 'all')
        setGroups(editable)
        if (editable.length) { setMode('existing'); setGroupId(editable[0].id) }
      })
      .catch((e) => setError(extractApiError(e, t('cameraGroups.failedLoad'))))
  }, [t])

  const submit = async () => {
    setBusy(true)
    setError(null)
    try {
      if (mode === 'new') {
        await apiService.createCameraGroup({ name: name.trim(), camera_ids: cameraIds })
        onDone(t('cameraGroups.createdFrom', { name: name.trim(), count: cameraIds.length }))
      } else if (groupId !== '') {
        await apiService.addCamerasToGroup(groupId, cameraIds)
        const g = groups?.find((x) => x.id === groupId)
        onDone(t('cameraGroups.addedTo', { name: g?.name ?? '', count: cameraIds.length }))
      }
    } catch (e) {
      setError(extractApiError(e, t('cameraGroups.failedSave')))
    } finally {
      setBusy(false)
    }
  }

  const ready = mode === 'new' ? !!name.trim() : groupId !== ''
  const radio = 'inline-flex items-center gap-2 text-sm'
  return (
    <Modal
      open
      title={<span className="font-semibold flex items-center gap-2"><FolderPlus size={18} /> {t('cameraGroups.addSelected', { count: cameraIds.length })}</span>}
      onClose={onClose}
      widthClassName="w-[460px] max-w-[calc(100vw-2rem)]"
      data-testid="camera-add-to-group-dialog"
    >
      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); if (ready) void submit() }}>
        {error && <div className="p-2 border border-[var(--danger)] text-[var(--danger)] text-sm">{error}</div>}
        {groups === null && !error ? (
          <div className="text-sm text-[var(--text-dim)]">{t('userPerms.loading')}</div>
        ) : (
          <div className="space-y-3">
            {(groups?.length ?? 0) > 0 && (
              <div className="space-y-1.5">
                <label className={radio}>
                  <input type="radio" checked={mode === 'existing'} onChange={() => setMode('existing')} />
                  {t('cameraGroups.toExisting')}
                </label>
                <select
                  value={groupId}
                  onChange={(e) => { setGroupId(Number(e.target.value)); setMode('existing') }}
                  className="ml-6 w-[calc(100%-1.5rem)] bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm"
                  data-testid="camera-add-to-group-select"
                >
                  {groups!.map((g) => (
                    <option key={g.id} value={g.id}>{g.name} ({t('cameraGroups.cameraCount', { count: g.camera_count })})</option>
                  ))}
                </select>
              </div>
            )}
            <div className="space-y-1.5">
              <label className={radio}>
                <input type="radio" checked={mode === 'new'} onChange={() => setMode('new')} />
                {t('cameraGroups.toNew')}
              </label>
              <input
                value={name}
                onChange={(e) => { setName(e.target.value); setMode('new') }}
                onFocus={() => setMode('new')}
                maxLength={100}
                placeholder={t('cameraGroups.newNamePlaceholder')}
                className="ml-6 w-[calc(100%-1.5rem)] bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm"
                data-testid="camera-add-to-group-name"
              />
            </div>
          </div>
        )}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>{t('common.cancel')}</Button>
          <Button type="submit" variant="primary" disabled={busy || !ready} data-testid="camera-add-to-group-submit">
            {mode === 'new' ? t('cameraGroups.createGroup') : t('cameraGroups.addToGroup')}
          </Button>
        </div>
      </form>
    </Modal>
  )
}
