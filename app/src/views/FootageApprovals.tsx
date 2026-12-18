// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// Footage approvals (RBAC P6-5). When the site's two-person policy is on,
// an export or a deletion is sent here for a second person instead of
// happening. Approvers see what waits for them; requesters see their own
// requests and, once one is approved, do the action from here within its
// window. Superusers turn the policy on and off.

import { useCallback, useEffect, useState } from 'react'
import { apiService } from '../lib/apiService'
import { extractApiError } from '../lib/apiError'
import { useSnackbar } from '../components/Snackbar'
import { Switch } from '../components/ui/Switch'
import { EmptyState, PageHeader, Table, THead, TBody, TR, TH, TD } from '../components/ui'
import { Pagination } from '../components/ui/Pagination'
import { useClientPager } from '../hooks/useClientPager'
import { useDateFormat, useTranslation } from '../i18n'
import { usePermissions } from '../hooks/usePermissions'

type Req = {
  id: number
  kind: 'export' | 'delete_segment' | 'delete_orphan'
  camera_id: number | null
  camera_name: string | null
  params: { start?: string; duration?: number; segment?: string; orphan_id?: string }
  requested_by: string | null
  state: 'pending' | 'approved' | 'denied' | 'used' | 'expired'
  decided_by: string | null
  note: string | null
  created_at: string | null
  use_by: string | null
}

type Listing = {
  policy: { export: boolean; delete: boolean }
  may_approve: boolean
  mine: Req[]
  to_decide: Req[]
}

export function FootageApprovals() {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const { isAdmin } = usePermissions()
  const { showError, showSuccess } = useSnackbar()
  const [data, setData] = useState<Listing | null>(null)
  const [notes, setNotes] = useState<Record<number, string>>({})
  const [busy, setBusy] = useState(false)
  // "Mine" keeps every past request; page both lists so neither grows unbounded.
  const decidePager = useClientPager(data?.to_decide ?? [], 25)
  const minePager = useClientPager(data?.mine ?? [], 25)

  const load = useCallback(async () => {
    try {
      const { data } = await apiService.getFootageRequests()
      setData(data as Listing)
    } catch (e) {
      showError(extractApiError(e, t('footage.loadFailed')))
    }
  }, [showError, t])

  useEffect(() => { void load() }, [load])

  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true)
    try {
      await fn()
      showSuccess(done)
    } catch (e) {
      showError(extractApiError(e, t('footage.actionFailed')))
    } finally {
      setBusy(false)
      void load()
    }
  }

  const what = (r: Req) => {
    if (r.kind === 'export') {
      return t('footage.whatExport', {
        camera: r.camera_name ?? `#${r.camera_id}`,
        start: fmt.dateTime(r.params.start ?? null),
        seconds: Math.round(r.params.duration ?? 0),
      })
    }
    if (r.kind === 'delete_segment') {
      return t('footage.whatDeleteSegment', { camera: r.camera_name ?? `#${r.camera_id}`, segment: r.params.segment ?? '' })
    }
    return t('footage.whatDeleteOrphan', { folder: r.params.orphan_id ?? '' })
  }

  // The approved action, done exactly as it was asked for.
  const carryOut = (r: Req) => act(async () => {
    if (r.kind === 'export') {
      const { data } = await apiService.createClipExportTicket({
        camera_id: r.camera_id as number,
        start: r.params.start as string,
        duration: r.params.duration as number,
        filename: `${(r.camera_name ?? 'clip').replace(/\s+/g, '-')}_request-${r.id}.mp4`,
      })
      const a = document.createElement('a')
      a.href = (data as { download_url: string }).download_url
      document.body.appendChild(a)
      a.click()
      a.remove()
    } else if (r.kind === 'delete_segment') {
      await apiService.deleteRecordingSegment(r.camera_id as number, r.params.segment as string)
    } else {
      await apiService.deleteRecordingOrphan(r.params.orphan_id as string)
    }
  }, r.kind === 'export' ? t('footage.exportStarted') : t('footage.deleted'))

  const setPolicy = (next: { export: boolean; delete: boolean }) =>
    act(() => apiService.setFootagePolicy(next), t('footage.policySaved'))

  const state = (r: Req) => {
    const base = t(`footage.state.${r.state}`)
    if (r.state === 'approved' && r.use_by) return `${base} · ${t('footage.useBy', { time: fmt.time(r.use_by) })}`
    if ((r.state === 'approved' || r.state === 'denied') && r.decided_by) return `${base} · ${r.decided_by}`
    return base
  }

  return (
    <div className="space-y-4" data-testid="footage-approvals">
      <PageHeader title={t('footage.title')} description={t('footage.description')} />

      {data && (
        <section className="space-y-2 border border-[var(--border)] bg-[var(--panel)] p-3 text-sm">
          <h2 className="font-semibold">{t('footage.policy')}</h2>
          {isAdmin ? (
            <div className="flex flex-wrap gap-6">
              <div className="flex items-center gap-2">
                <Switch checked={data.policy.export} disabled={busy} label={t('footage.policyExport')}
                  onChange={(on) => void setPolicy({ ...data.policy, export: on })} />
                <span>{t('footage.policyExport')}</span>
              </div>
              <div className="flex items-center gap-2">
                <Switch checked={data.policy.delete} disabled={busy} label={t('footage.policyDelete')}
                  onChange={(on) => void setPolicy({ ...data.policy, delete: on })} />
                <span>{t('footage.policyDelete')}</span>
              </div>
            </div>
          ) : (
            <p>{t('footage.policyState', {
              export: data.policy.export ? t('footage.on') : t('footage.off'),
              delete: data.policy.delete ? t('footage.on') : t('footage.off'),
            })}</p>
          )}
          <p className="text-xs text-[var(--text-dim)]">{t('footage.policyHelp')}</p>
        </section>
      )}

      {data?.may_approve && (
        <section className="space-y-2">
          <h2 className="font-semibold">{t('footage.toDecide')}</h2>
          {data.to_decide.length === 0 ? (
            <EmptyState title={t('footage.nothingToDecide')} />
          ) : (
            <Table>
              <THead><TR><TH>{t('footage.request')}</TH><TH>{t('footage.who')}</TH><TH>{t('footage.when')}</TH><TH>{t('footage.decide')}</TH></TR></THead>
              <TBody>
                {decidePager.slice.map((r) => (
                  <TR key={r.id} data-testid={`decide-${r.id}`}>
                    <TD>{what(r)}</TD>
                    <TD>{r.requested_by}</TD>
                    <TD>{fmt.dateTime(r.created_at)}</TD>
                    <TD>
                      <div className="flex flex-wrap items-center gap-2">
                        <input
                          value={notes[r.id] ?? ''}
                          onChange={(e) => setNotes((all) => ({ ...all, [r.id]: e.target.value }))}
                          placeholder={t('footage.note')}
                          aria-label={t('footage.note')}
                          maxLength={300}
                          className="bg-[var(--bg-2)] border border-[var(--border)] px-2 py-1 text-sm"
                        />
                        <button type="button" disabled={busy} className="px-2 py-1 border border-[var(--border)] bg-[var(--panel-2)]"
                          onClick={() => void act(() => apiService.approveFootageRequest(r.id, notes[r.id]), t('footage.approved'))}>
                          {t('footage.approve')}
                        </button>
                        <button type="button" disabled={busy} className="px-2 py-1 border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)]"
                          onClick={() => void act(() => apiService.denyFootageRequest(r.id, notes[r.id]), t('footage.denied'))}>
                          {t('footage.deny')}
                        </button>
                      </div>
                    </TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          )}
          {data.to_decide.length > 25 && (
            <Pagination {...decidePager.props} announce={false} label={t('pager.requests')} />
          )}
        </section>
      )}

      {data && (
        <section className="space-y-2">
          <h2 className="font-semibold">{t('footage.mine')}</h2>
          {data.mine.length === 0 ? (
            <EmptyState title={t('footage.noneMine')} />
          ) : (
            <Table>
              <THead><TR><TH>{t('footage.request')}</TH><TH>{t('footage.when')}</TH><TH>{t('footage.status')}</TH><TH /></TR></THead>
              <TBody>
                {minePager.slice.map((r) => (
                  <TR key={r.id} data-testid={`mine-${r.id}`}>
                    <TD>{what(r)}{r.note ? <div className="text-xs text-[var(--text-dim)]">{r.note}</div> : null}</TD>
                    <TD>{fmt.dateTime(r.created_at)}</TD>
                    <TD>{state(r)}</TD>
                    <TD>
                      {r.state === 'approved' && (
                        <button type="button" disabled={busy} className="px-2 py-1 border border-[var(--border)] bg-[var(--panel-2)]"
                          onClick={() => void carryOut(r)}>
                          {r.kind === 'export' ? t('footage.download') : t('footage.deleteNow')}
                        </button>
                      )}
                    </TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          )}
          {data.mine.length > 25 && (
            <Pagination {...minePager.props} label={t('pager.requests')} />
          )}
        </section>
      )}
    </div>
  )
}
