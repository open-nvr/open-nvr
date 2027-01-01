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

// The bin. Cameras deleted from the Cameras page land here: irreversibly
// soft-deleted (never editable or reactivatable), streams torn down, but
// their recordings stay playable until retention ages them out. A superuser
// can purge one permanently — DB rows + recordings on disk — behind a typed
// confirmation phrase and a current TOTP code.

import { useCallback, useEffect, useState } from 'react'
import { Trash2, Film, ChevronDown, ChevronRight, Loader2 } from 'lucide-react'
import { apiService } from '../../lib/apiService'
import { useSnackbar } from '../../components/Snackbar'
import { Modal } from '../../components/Modal'
import { StepUpCode, stepUpReady, useSsoStepUp } from '../../components/StepUpCode'
import { PlaybackConsole } from '../../components/PlaybackConsole'
import { rich, useDateFormat, useTranslation, type DateFormatters } from '../../i18n'
import { Pagination } from '../../components/ui/Pagination'
import { useClientPager } from '../../hooks/useClientPager'
import { usePermissions } from '../../hooks/usePermissions'

type DeletedCamera = {
  id: number
  name: string
  ip_address: string
  location?: string | null
  owner_id: number
  deleted_at: string
  path: string
}

type DayEntry = { date: string; total_duration?: number; segment_count?: number }

export function DeletedCameras() {
  const fmt = useDateFormat()
  const { isAdmin } = usePermissions()
  const { showError, showSuccess } = useSnackbar()
  const isSuperuser = isAdmin

  const [loading, setLoading] = useState(true)
  const [cameras, setCameras] = useState<DeletedCamera[]>([])
  const { t } = useTranslation()
  // The bin keeps every deleted camera until it is purged; page it.
  const pager = useClientPager(cameras, 25)

  // Per-camera recorded-day listings, loaded on expand.
  const [expanded, setExpanded] = useState<Set<number>>(new Set())
  const [daysByCamera, setDaysByCamera] = useState<Record<number, DayEntry[] | 'loading'>>({})

  // DVR console target (reuses the normal playback console; the backend
  // resolves binned cameras on the history endpoints).
  const [consoleTarget, setConsoleTarget] = useState<{ cameraId: number; cameraName: string; date: string } | null>(null)

  // Hard-delete dialog state
  const [purging, setPurging] = useState<DeletedCamera | null>(null)
  const [phrase, setPhrase] = useState('')
  const [mfaCode, setMfaCode] = useState('')
  const ssoStepUp = useSsoStepUp()
  const [purgeBusy, setPurgeBusy] = useState(false)

  const refresh = useCallback(async () => {
    setLoading(true)
    try {
      const { data } = await apiService.getDeletedCameras()
      setCameras(data?.cameras || [])
    } catch (e: any) {
      showError(e?.message || t('deletedCameras.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [showError, t])

  useEffect(() => { refresh() }, [refresh])

  const toggleExpand = async (cam: DeletedCamera) => {
    const next = new Set(expanded)
    if (next.has(cam.id)) {
      next.delete(cam.id)
      setExpanded(next)
      return
    }
    next.add(cam.id)
    setExpanded(next)
    if (daysByCamera[cam.id]) return
    setDaysByCamera((m) => ({ ...m, [cam.id]: 'loading' }))
    try {
      const { data } = await apiService.getRecordingsByDate(cam.id, { deletedOnly: true })
      const entry = (data?.cameras || []).find((c: any) => c.camera_id === cam.id)
      setDaysByCamera((m) => ({ ...m, [cam.id]: entry?.recordings || [] }))
    } catch (e: any) {
      setDaysByCamera((m) => ({ ...m, [cam.id]: [] }))
      showError(e?.message || t('deletedCameras.recordingsLoadFailed'))
    }
  }

  const expectedPhrase = purging ? `hard delete ${purging.name} and it's recording` : ''
  const phraseOk = phrase === expectedPhrase

  const closePurgeDialog = () => {
    setPurging(null)
    setPhrase('')
    setMfaCode('')
  }

  const onPurge = async () => {
    if (!purging || !phraseOk || !stepUpReady(mfaCode)) return
    setPurgeBusy(true)
    try {
      const { data } = await apiService.hardDeleteCamera(purging.id, phrase, mfaCode.trim())
      showSuccess(
        t(data?.files === 'deleted' ? 'deletedCameras.purgedWithRecordings' : 'deletedCameras.purged', { name: data?.camera_name ?? purging.name })
      )
      closePurgeDialog()
      await refresh()
    } catch (e: any) {
      showError(e?.message || t('deletedCameras.purgeFailed'))
    } finally {
      setPurgeBusy(false)
    }
  }

  const fmtWhen = (iso: string) => {
    return fmt.dateTime(iso)
  }
  const fmtHours = (secs?: number) =>
    secs ? `${(secs / 3600).toFixed(1)} h` : ''

  return (
    <div className="space-y-4 text-sm">
      <div>
        <div className="font-medium text-[var(--text)] mb-1">{t('deletedCameras.title')}</div>
        <div className="text-[var(--text-dim)]">
          {isSuperuser ? t('deletedCameras.descriptionSuperuser') : t('deletedCameras.description')}
        </div>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 text-[var(--text-dim)]"><Loader2 size={16} className="animate-spin" /> {t('common.loading')}</div>
      ) : cameras.length === 0 ? (
        <div className="text-[var(--text-dim)]">{t('deletedCameras.empty')}</div>
      ) : (
        <div className="space-y-2">
        <div className="overflow-x-auto border border-[var(--border)]">
          <table className="w-full min-w-[720px]">
            <thead className="bg-[var(--panel-2)] text-left">
              <tr>
                <th className="p-2 w-8"></th>
                <th className="p-2">{t('common.name')}</th>
                <th className="p-2">{t('deletedCameras.ipAddress')}</th>
                <th className="p-2">{t('common.location')}</th>
                <th className="p-2">{t('deletedCameras.deletedAt')}</th>
                <th className="p-2 text-right">{t('common.actions')}</th>
              </tr>
            </thead>
            <tbody>
              {pager.slice.map((c) => (
                <>
                  <tr key={c.id} className="border-t border-[var(--border)]">
                    <td className="p-2 align-top">
                      <button
                        className="text-[var(--text-dim)] hover:text-[var(--text)]"
                        title={t('deletedCameras.showRecordings')}
                        onClick={() => toggleExpand(c)}
                      >
                        {expanded.has(c.id) ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                      </button>
                    </td>
                    <td className="p-2 align-top">{c.name}</td>
                    <td className="p-2 align-top">{c.ip_address}</td>
                    <td className="p-2 align-top">{c.location || '—'}</td>
                    <td className="p-2 align-top">{fmtWhen(c.deleted_at)}</td>
                    <td className="p-2 align-top text-right">
                      <div className="inline-flex items-center gap-2">
                        <button
                          className="px-2 py-1 border border-[var(--border)] hover:bg-[var(--panel-2)] inline-flex items-center gap-1"
                          onClick={() => toggleExpand(c)}
                        >
                          <Film size={14} /> {t('deletedCameras.recordings')}
                        </button>
                        {isSuperuser && (
                          <button
                            className="px-2 py-1 border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] hover:bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] inline-flex items-center gap-1"
                            onClick={() => setPurging(c)}
                          >
                            <Trash2 size={14} /> {t('deletedCameras.deletePermanently')}
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                  {expanded.has(c.id) && (
                    <tr key={`${c.id}-days`} className="border-t border-[var(--border)] bg-[var(--panel-2)]/50">
                      <td></td>
                      <td colSpan={5} className="p-2">
                        {daysByCamera[c.id] === 'loading' ? (
                          <div className="flex items-center gap-2 text-[var(--text-dim)]"><Loader2 size={14} className="animate-spin" /> {t('deletedCameras.loadingRecordings')}</div>
                        ) : !daysByCamera[c.id] || (daysByCamera[c.id] as DayEntry[]).length === 0 ? (
                          <div className="text-[var(--text-dim)]">{t('deletedCameras.noRecordings')}</div>
                        ) : (
                          <div className="flex flex-wrap gap-2">
                            {(daysByCamera[c.id] as DayEntry[]).map((d) => (
                              <button
                                key={d.date}
                                className="px-2 py-1 border border-[var(--border)] hover:bg-[var(--panel)] inline-flex items-center gap-1"
                                title={t('deletedCameras.playRecordingsOf', { date: d.date })}
                                onClick={() => setConsoleTarget({ cameraId: c.id, cameraName: c.name, date: d.date })}
                              >
                                <Film size={13} /> {d.date}
                                {d.total_duration ? <span className="text-[var(--text-dim)]">· {fmtHours(d.total_duration)}</span> : null}
                              </button>
                            ))}
                          </div>
                        )}
                      </td>
                    </tr>
                  )}
                </>
              ))}
            </tbody>
          </table>
        </div>
        {cameras.length > 25 && <Pagination {...pager.props} label={t('pager.cameras')} />}
        </div>
      )}

      {/* DVR playback console for a binned camera's day */}
      {consoleTarget && (
        <PlaybackConsole
          cameraId={consoleTarget.cameraId}
          cameraName={consoleTarget.cameraName}
          date={consoleTarget.date}
          onClose={() => setConsoleTarget(null)}
        />
      )}

      {/* Hard-delete confirmation */}
      <Modal
        open={!!purging}
        title={t('deletedCameras.purgeTitle')}
        onClose={() => { if (!purgeBusy) closePurgeDialog() }}
      >
        {purging && (
          <div className="space-y-3 text-sm">
            <div>
              {rich(t('deletedCameras.purgeBody'), {
                name: () => <span className="font-medium">{purging.name}</span>,
                b: (c) => <span className="font-medium">{c}</span>,
              })}
            </div>
            <div>
              <div className="mb-1 text-[var(--text-dim)]">
                {rich(t('deletedCameras.typeToConfirm'), {
                  phrase: () => <span className="font-mono text-[var(--text)]">{expectedPhrase}</span>,
                })}
              </div>
              <input
                className="w-full bg-[var(--panel-2)] border border-[var(--border)] px-2 py-1 font-mono"
                value={phrase}
                onChange={(e) => setPhrase(e.target.value)}
                placeholder={expectedPhrase}
                autoFocus
              />
            </div>
            <div>
              <div className="mb-1 text-[var(--text-dim)]">{ssoStepUp ? t('deletedCameras.confirmYou') : t('deletedCameras.mfaCode')}</div>
              <StepUpCode
                className="w-40 max-w-full bg-[var(--panel-2)] border border-[var(--border)] px-2 py-1"
                value={mfaCode}
                onChange={setMfaCode}
              />
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <button
                className="px-3 py-1 border border-[var(--border)] hover:bg-[var(--panel-2)]"
                onClick={closePurgeDialog}
                disabled={purgeBusy}
              >
                {t('common.cancel')}
              </button>
              <button
                className="px-3 py-1 bg-[var(--critical)] text-white disabled:opacity-50"
                onClick={onPurge}
                disabled={purgeBusy || !phraseOk || !stepUpReady(mfaCode)}
              >
                {purgeBusy ? t('common.deleting') : t('deletedCameras.deletePermanently')}
              </button>
            </div>
          </div>
        )}
      </Modal>
    </div>
  )
}
