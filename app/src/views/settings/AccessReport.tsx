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

// Access report (RBAC P6-2): who can see, watch, play back, hear or manage a
// camera, and what an account can do, each with the source that decided it.
// The server answers from the rules it enforces; CSV comes from the server,
// PDF is this report printed by the browser.

import { useEffect, useRef, useState } from 'react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { usePermissions } from '../../hooks/usePermissions'
import { useTranslation } from '../../i18n'
import { isShownPermission } from '../../lib/hiddenFeatures'

type Right = {
  allowed: boolean
  permission: string
  permission_source: string
  permission_roles: string[]
  camera_tier: string
  camera_source: string
  // The group (or role) that gave the camera tier, when one did.
  camera_via?: string
}
type Rights = Record<string, Right>
type CameraReport = {
  camera: { id: number; name: string }
  actions: string[]
  people: { user_id: number; username: string; is_superuser: boolean; roles: string[]; rights: Rights }[]
}
type UserReport = {
  user: { id: number; username: string; is_active: boolean; is_superuser: boolean; roles: string[] }
  actions: string[]
  permissions: { name: string; group: string; label: string; allowed: boolean; source: string; roles: string[] }[]
  cameras: { camera_id: number; name: string; rights: Rights }[]
}

const cell = 'p-2 border-b border-[var(--border)] align-top'

export function AccessReport() {
  const { t } = useTranslation()
  const { hasPermission } = usePermissions()
  const canRead = hasPermission('audit.view')
  const [mode, setMode] = useState<'camera' | 'user'>('camera')
  const [subjects, setSubjects] = useState<{ users: { id: number; username: string }[]; cameras: { id: number; name: string }[] }>({ users: [], cameras: [] })
  const [subjectId, setSubjectId] = useState<number | null>(null)
  const [cameraReport, setCameraReport] = useState<CameraReport | null>(null)
  const [userReport, setUserReport] = useState<UserReport | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const printable = useRef<HTMLDivElement>(null)

  // Readable names for the sources the server reports.
  const SOURCES: Record<string, string> = {
    superuser: t('accessReport.src.superuser'), role: t('accessReport.src.role'),
    wildcard: t('accessReport.src.wildcard'), wildcard_denied: t('accessReport.src.wildcardDenied'),
    override: t('accessReport.src.override'), owner: t('accessReport.src.owner'),
    grant: t('accessReport.src.grant'), group: t('accessReport.src.group'), audio_off_for_user: t('accessReport.src.audioOff'),
    none: t('accessReport.src.none'),
  }
  const ACTIONS: Record<string, string> = {
    see: t('accessReport.action.see'), watch_live: t('accessReport.action.watchLive'),
    play_back: t('accessReport.action.playBack'), hear: t('accessReport.action.hear'),
    manage: t('accessReport.action.manage'),
  }
  const src = (s: string, roles: string[] = []) =>
    `${SOURCES[s] ?? s}${roles.length ? ` (${roles.join(', ')})` : ''}`
  const why = (r: Right) =>
    `${r.permission}: ${src(r.permission_source, r.permission_roles)} · ${t('accessReport.cameraTier', { tier: r.camera_tier })}: ${src(r.camera_source, r.camera_via ? [r.camera_via] : [])}`

  useEffect(() => {
    if (!canRead) return
    apiService.getAccessReportSubjects()
      .then(({ data }) => setSubjects(data))
      .catch((e) => setError(extractApiError(e, t('accessReport.failedLoad'))))
  }, [canRead])

  useEffect(() => {
    setCameraReport(null)
    setUserReport(null)
    if (subjectId == null) return
    setBusy(true)
    setError(null)
    const load = mode === 'camera'
      ? apiService.getCameraAccessReport(subjectId).then(({ data }) => setCameraReport(data))
      : apiService.getUserAccessReport(subjectId).then(({ data }) => setUserReport(data))
    load.catch((e) => setError(extractApiError(e, t('accessReport.failedLoad'))))
      .finally(() => setBusy(false))
  }, [mode, subjectId])

  const exportCsv = async () => {
    if (subjectId == null) return
    try {
      const res = await apiService.exportAccessReport(mode === 'camera' ? 'cameras' : 'users', subjectId)
      const url = window.URL.createObjectURL(new Blob([res.data], { type: 'text/csv' }))
      const link = document.createElement('a')
      link.href = url
      link.download = `access_${mode}_${subjectId}.csv`
      document.body.appendChild(link)
      link.click()
      document.body.removeChild(link)
      window.URL.revokeObjectURL(url)
    } catch (e) {
      setError(extractApiError(e, t('accessReport.failedExport')))
    }
  }

  // PDF: the report alone in a plain window, printed (the browser saves PDF).
  const print = () => {
    const html = printable.current?.innerHTML
    const w = html ? window.open('', '_blank') : null
    if (!w || !html) return
    w.document.title = t('accessReport.title')
    const style = w.document.createElement('style')
    style.textContent = 'body{font:12px system-ui,sans-serif;margin:24px;color:#000}table{border-collapse:collapse;width:100%}td,th{border:1px solid #999;padding:4px;text-align:left;vertical-align:top}h3{margin:16px 0 6px}'
    w.document.head.appendChild(style)
    w.document.body.innerHTML = html
    w.focus()
    w.print()
  }

  if (!canRead) return <div className="text-sm text-[var(--warn)]">{t('admin.needsPermission', { perm: 'audit.view' })}</div>

  const options = mode === 'camera'
    ? subjects.cameras.map((c) => ({ id: c.id, label: `${c.name} (#${c.id})` }))
    : subjects.users.map((u) => ({ id: u.id, label: u.username }))

  return (
    <div className="space-y-3 text-sm" data-testid="access-report">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-base font-semibold mr-2">{t('accessReport.title')}</h2>
        <select className="bg-[var(--panel-2)] border border-[var(--border)] px-2 py-1" value={mode}
          onChange={(e) => { setMode(e.target.value as 'camera' | 'user'); setSubjectId(null) }}>
          <option value="camera">{t('accessReport.byCamera')}</option>
          <option value="user">{t('accessReport.byUser')}</option>
        </select>
        <select className="bg-[var(--panel-2)] border border-[var(--border)] px-2 py-1" value={subjectId ?? ''}
          onChange={(e) => setSubjectId(e.target.value ? Number(e.target.value) : null)}>
          <option value="">{mode === 'camera' ? t('accessReport.pickCamera') : t('accessReport.pickUser')}</option>
          {options.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
        </select>
        <div className="ml-auto flex gap-2">
          <button type="button" className="px-2 py-1 border border-[var(--border)] disabled:opacity-50" disabled={subjectId == null} onClick={exportCsv}>{t('accessReport.exportCsv')}</button>
          <button type="button" className="px-2 py-1 border border-[var(--border)] disabled:opacity-50" disabled={!cameraReport && !userReport} onClick={print}>{t('accessReport.printPdf')}</button>
        </div>
      </div>
      <div className="text-xs text-[var(--text-dim)]">{t('accessReport.intro')}</div>
      {error && <div className="text-[var(--danger)]">{error}</div>}
      {busy && <div className="text-[var(--text-dim)]">{t('common.loading')}</div>}

      <div ref={printable}>
        {cameraReport && (
          <div className="overflow-x-auto">
            <h3 className="font-semibold mb-2">{t('accessReport.cameraHeading', { name: cameraReport.camera.name })}</h3>
            <table className="w-full">
              <thead className="text-left bg-[var(--panel-2)]">
                <tr>
                  <th className={cell}>{t('accessReport.person')}</th>
                  {cameraReport.actions.map((a) => <th key={a} className={cell}>{ACTIONS[a] ?? a}</th>)}
                </tr>
              </thead>
              <tbody>
                {cameraReport.people.map((p) => (
                  <tr key={p.user_id}>
                    <td className={cell}>
                      <div className="font-medium">{p.username}</div>
                      <div className="text-xs text-[var(--text-dim)]">{p.is_superuser ? SOURCES.superuser : p.roles.join(', ')}</div>
                    </td>
                    {cameraReport.actions.map((a) => {
                      const r = p.rights[a]
                      return (
                        <td key={a} className={cell} title={why(r)}>
                          <div className={r.allowed ? 'text-[var(--ok)]' : 'text-[var(--text-dim)]'}>{r.allowed ? t('common.yes') : t('common.no')}</div>
                          <div className="text-xs text-[var(--text-dim)]">{why(r)}</div>
                        </td>
                      )
                    })}
                  </tr>
                ))}
                {cameraReport.people.length === 0 && (
                  <tr><td className={cell} colSpan={cameraReport.actions.length + 1}>{t('accessReport.nobody')}</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}

        {userReport && (
          <div className="space-y-3">
            <h3 className="font-semibold">
              {t('accessReport.userHeading', { name: userReport.user.username })}
              <span className="ml-2 font-normal text-xs text-[var(--text-dim)]">
                {userReport.user.is_superuser ? SOURCES.superuser : userReport.user.roles.join(', ')}
                {!userReport.user.is_active && ` · ${t('admin.inactive')}`}
              </span>
            </h3>
            <table className="w-full">
              <thead className="text-left bg-[var(--panel-2)]">
                <tr>
                  <th className={cell}>{t('accessReport.permission')}</th>
                  <th className={cell}>{t('accessReport.allowed')}</th>
                  <th className={cell}>{t('accessReport.why')}</th>
                </tr>
              </thead>
              <tbody>
                {userReport.permissions.filter(isShownPermission).map((p) => (
                  <tr key={p.name}>
                    <td className={cell}>
                      <div>{p.label}</div>
                      <div className="font-mono text-xs text-[var(--text-dim)]">{p.group} · {p.name}</div>
                    </td>
                    <td className={`${cell} ${p.allowed ? 'text-[var(--ok)]' : 'text-[var(--text-dim)]'}`}>{p.allowed ? t('common.yes') : t('common.no')}</td>
                    <td className={cell}>{src(p.source, p.roles)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <h3 className="font-semibold">{t('accessReport.camerasReached')}</h3>
            <table className="w-full">
              <thead className="text-left bg-[var(--panel-2)]">
                <tr>
                  <th className={cell}>{t('accessReport.camera')}</th>
                  {userReport.actions.map((a) => <th key={a} className={cell}>{ACTIONS[a] ?? a}</th>)}
                </tr>
              </thead>
              <tbody>
                {userReport.cameras.map((c) => (
                  <tr key={c.camera_id}>
                    <td className={cell}>{c.name} (#{c.camera_id})</td>
                    {userReport.actions.map((a) => {
                      const r = c.rights[a]
                      return (
                        <td key={a} className={cell}>
                          <div className={r.allowed ? 'text-[var(--ok)]' : 'text-[var(--text-dim)]'}>{r.allowed ? t('common.yes') : t('common.no')}</div>
                          <div className="text-xs text-[var(--text-dim)]">{why(r)}</div>
                        </td>
                      )
                    })}
                  </tr>
                ))}
                {userReport.cameras.length === 0 && (
                  <tr><td className={cell} colSpan={userReport.actions.length + 1}>{t('accessReport.noCameras')}</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}
