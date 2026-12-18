// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// Time-limited access (RBAC P6-4): an end date on each thing one person was
// given — a permission override, an extra role, a camera grant, a camera
// group. The server removes the item, and audits it, once the date passes.
// Ending access sooner needs only the right to change it; keeping it longer
// needs the right to give it, so the server may refuse a later date.

import { useCallback, useEffect, useState } from 'react'
import { CalendarClock } from 'lucide-react'
import { Modal } from '../../components/Modal'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useDateFormat, useTranslation } from '../../i18n'

type Item = {
  kind: 'role' | 'override' | 'extra_role' | 'camera' | 'camera_group'
  key: string
  label: string
  detail: string
  expires_at: string | null
}

type Props = {
  user: { id: number; username: string }
  onClose: () => void
}

/** The value a datetime-local input shows for an ISO instant, in local time. */
function toLocalInput(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function UserAccessExpiryDialog({ user, onClose }: Props) {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const [items, setItems] = useState<Item[] | null>(null)
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const { data } = await apiService.getUserAccessExpiry(user.id)
      setItems(data.items ?? [])
    } catch (e) {
      setError(extractApiError(e, t('accessExpiry.loadFailed')))
    }
  }, [user.id, t])

  useEffect(() => { void load() }, [load])

  const id = (i: Item) => `${i.kind}:${i.key}`

  const save = async (i: Item, when: string | null) => {
    setBusy(id(i))
    setError(null)
    try {
      await apiService.setUserAccessExpiry(user.id, i.kind, i.key, when ? new Date(when).toISOString() : null)
      setDrafts((all) => { const next = { ...all }; delete next[id(i)]; return next })
      await load()
    } catch (e) {
      setError(extractApiError(e, t('accessExpiry.saveFailed')))
    } finally {
      setBusy(null)
    }
  }

  return (
    <Modal
      open
      title={<span className="font-semibold flex items-center gap-2"><CalendarClock size={18} /> {t('accessExpiry.title', { user: user.username })}</span>}
      onClose={onClose}
      widthClassName="w-[calc(100vw-2rem)] max-w-3xl"
      closeOnBackdrop={false}
      data-testid="user-access-expiry-dialog"
    >
      <div className="space-y-3 p-1">
        {error && (
          <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">{error}</div>
        )}
        <p className="text-xs text-[var(--text-dim)]">{t('accessExpiry.intro')}</p>
        {items === null ? (
          <div className="text-sm text-[var(--text-dim)]">{t('userPerms.loading')}</div>
        ) : items.length === 0 ? (
          <div className="text-sm text-[var(--text-dim)]">{t('accessExpiry.none')}</div>
        ) : (
          <div className="max-h-[55vh] overflow-y-auto border border-[var(--border)]">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-[var(--panel-2)] text-left">
                <tr>
                  <th className="p-2">{t('accessExpiry.item')}</th>
                  <th className="p-2">{t('accessExpiry.ends')}</th>
                  <th className="p-2">{t('accessExpiry.change')}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((i) => {
                  const draft = drafts[id(i)] ?? toLocalInput(i.expires_at)
                  const dirty = drafts[id(i)] !== undefined
                  return (
                    <tr key={id(i)} className="odd:bg-[var(--bg-2)] even:bg-[var(--panel)]" data-testid={`expiry-row-${id(i)}`}>
                      <td className="p-2">
                        <div>{i.label}</div>
                        <div className="text-xs text-[var(--text-dim)]">{t(`accessExpiry.kind.${i.kind}`)} · {i.detail}</div>
                      </td>
                      <td className="p-2 whitespace-nowrap">{i.expires_at ? fmt.dateTime(i.expires_at) : t('accessExpiry.never')}</td>
                      <td className="p-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <input
                            type="datetime-local"
                            value={draft}
                            aria-label={t('accessExpiry.ends')}
                            disabled={busy !== null}
                            onChange={(e) => setDrafts((all) => ({ ...all, [id(i)]: e.target.value }))}
                            className="bg-[var(--bg-2)] border border-[var(--border)] px-2 py-1 text-sm"
                          />
                          <button
                            type="button"
                            className="px-2 py-1 border border-[var(--border)] bg-[var(--panel-2)] disabled:opacity-50"
                            disabled={busy !== null || !dirty || !draft}
                            onClick={() => void save(i, draft)}
                          >{t('accessExpiry.set')}</button>
                          {i.expires_at && (
                            <button
                              type="button"
                              className="px-2 py-1 border border-[var(--border)] bg-[var(--panel-2)] disabled:opacity-50"
                              disabled={busy !== null}
                              onClick={() => void save(i, null)}
                            >{t('accessExpiry.clear')}</button>
                          )}
                        </div>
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
