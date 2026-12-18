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

import { useEffect, useMemo, useRef, useState } from 'react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { usePermissions } from '../../hooks/usePermissions'
import { useTranslation } from '../../i18n'
import { ChipPicker } from '../../components/ui/ChipPicker'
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
  // user_id is null on the system administrator's row: it is shown, unnamed.
  people: { user_id: number | null; username: string; is_superuser: boolean; roles: string[]; rights: Rights }[]
}
type UserReport = {
  user: { id: number; username: string; is_active: boolean; is_superuser: boolean; roles: string[] }
  actions: string[]
  permissions: { name: string; group: string; label: string; allowed: boolean; source: string; roles: string[] }[]
  cameras: { camera_id: number; name: string; rights: Rights }[]
}
type Mode = 'camera' | 'user'

const cell = 'p-2 border-b border-[var(--border)] align-top'
// The report's tables scroll inside one box under the controls, and each
// table's header sticks to its top while that table passes. The heading
// ("Who reaches Back Office") is the header's first row, so it sticks too:
// with a dozen cameras selected you always know whose rows you are in.
// Printed, a thead repeats on every page, heading included.
// Two things keep the stuck header solid: the table's borders are separate
// (collapsed borders belong to the table, stay behind while the header
// moves, and leave a see-through seam between its rows), and every header
// cell paints its own background instead of relying on the thead's.
const table = 'w-full min-w-[36rem] border-separate border-spacing-0'
const stickyHead = 'sticky top-0 z-10 text-left'
const headingCell = `${cell} bg-[var(--panel)] text-[var(--text)] font-semibold`
const colHead = `${cell} bg-[var(--panel-2)]`
// Each subject is one request (and one audited export); past this many the
// report is a wall nobody reads, and the server does the work for nothing.
const MAX_SUBJECTS = 20

/** One CSV from several: the server's own files, each row led by its subject. */
async function mergeCsv(parts: { subject: string; blob: Blob }[], subjectHeader: string): Promise<string> {
  const quote = (v: string) => `"${v.replace(/"/g, '""')}"`
  let header = ''
  const rows: string[] = []
  for (const { subject, blob } of parts) {
    const text = (await blob.text()).replace(/^\uFEFF/, '')
    const lines = text.split(/\r?\n/)
    if (!header) header = `${quote(subjectHeader)},${lines[0]}`
    for (const line of lines.slice(1)) if (line) rows.push(`${quote(subject)},${line}`)
  }
  return [header, ...rows].join('\r\n') + '\r\n'
}

export function AccessReport() {
  const { t } = useTranslation()
  const { hasPermission } = usePermissions()
  const canRead = hasPermission('audit.view')
  const [mode, setMode] = useState<Mode>('camera')
  const [subjects, setSubjects] = useState<{ users: { id: number; username: string; is_active?: boolean }[]; cameras: { id: number; name: string }[] }>({ users: [], cameras: [] })
  // Several people or cameras at once, in the order they were picked.
  const [selected, setSelected] = useState<number[]>([])
  const [cameraReports, setCameraReports] = useState<Record<number, CameraReport>>({})
  const [userReports, setUserReports] = useState<Record<number, UserReport>>({})
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState(0)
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

  // Load what was just picked; what is already loaded is kept, so adding a
  // fifth camera does not fetch the other four again.
  useEffect(() => {
    const have = mode === 'camera' ? cameraReports : userReports
    const missing = selected.filter((id) => !(id in have))
    if (!missing.length) return
    setError(null)
    setPending((n) => n + missing.length)
    for (const id of missing) {
      const load = mode === 'camera'
        ? apiService.getCameraAccessReport(id).then(({ data }) => setCameraReports((m) => ({ ...m, [id]: data })))
        : apiService.getUserAccessReport(id).then(({ data }) => setUserReports((m) => ({ ...m, [id]: data })))
      load.catch((e) => setError(extractApiError(e, t('accessReport.failedLoad'))))
        .finally(() => setPending((n) => n - 1))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, selected])

  const switchMode = (m: Mode) => {
    setMode(m)
    setSelected([])
    setCameraReports({})
    setUserReports({})
    setError(null)
  }

  const options = useMemo(() => (mode === 'camera'
    ? subjects.cameras.map((c) => ({ id: c.id, label: c.name, hint: `#${c.id}` }))
    : subjects.users.map((u) => ({ id: u.id, label: u.username, hint: u.is_active === false ? t('admin.inactive') : undefined }))),
  [mode, subjects, t])
  const nameOf = (id: number) => options.find((o) => o.id === id)?.label ?? `#${id}`

  const loadedCameras = selected.map((id) => cameraReports[id]).filter((r): r is CameraReport => !!r)
  const loadedUsers = selected.map((id) => userReports[id]).filter((r): r is UserReport => !!r)
  const anyLoaded = mode === 'camera' ? loadedCameras.length > 0 : loadedUsers.length > 0

  const exportCsv = async () => {
    if (!selected.length) return
    try {
      const kind = mode === 'camera' ? 'cameras' : 'users'
      const parts = await Promise.all(selected.map(async (id) => ({
        subject: nameOf(id), blob: (await apiService.exportAccessReport(kind, id)).data as Blob,
      })))
      // One subject: the server's file as it is. Several: one file, a
      // subject column first, so a spreadsheet can filter by it.
      const blob = parts.length === 1
        ? parts[0].blob
        : new Blob([await mergeCsv(parts, mode === 'camera' ? t('accessReport.camera') : t('accessReport.person'))], { type: 'text/csv' })
      const url = window.URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = parts.length === 1 ? `access_${mode}_${selected[0]}.csv` : `access_${mode}s_${parts.length}.csv`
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
    style.textContent = 'body{font:12px system-ui,sans-serif;margin:24px;color:#000}table{border-collapse:collapse;width:100%}td,th{border:1px solid #999;padding:4px;text-align:left;vertical-align:top}h3{margin:16px 0 6px}thead tr:first-child th{border:0;padding:12px 0 6px;font-size:13px}section{break-inside:auto;margin-bottom:24px}'
    w.document.head.appendChild(style)
    w.document.body.innerHTML = html
    w.focus()
    w.print()
  }

  if (!canRead) return <div className="text-sm text-[var(--warn)]">{t('admin.needsPermission', { perm: 'audit.view' })}</div>

  const btn = 'h-8 px-2.5 border border-[var(--border)] bg-[var(--panel-2)] hover:bg-[var(--panel)] disabled:opacity-50 whitespace-nowrap'
  const atCap = selected.length >= MAX_SUBJECTS

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 text-sm" data-testid="access-report">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-base font-semibold mr-2">{t('accessReport.title')}</h2>
        <div className="inline-flex border border-[var(--border)]" role="group" aria-label={t('accessReport.title')}>
          {(['camera', 'user'] as const).map((m) => (
            <button key={m} type="button" aria-pressed={mode === m}
              className={`h-8 px-3 ${mode === m ? 'bg-[var(--accent)] text-white' : 'bg-[var(--panel-2)] text-[var(--text-dim)] hover:text-[var(--text)]'}`}
              onClick={() => { if (mode !== m) switchMode(m) }}>
              {m === 'camera' ? t('accessReport.byCamera') : t('accessReport.byUser')}
            </button>
          ))}
        </div>
        <div className="ml-auto flex flex-wrap gap-2">
          <button type="button" className={btn} disabled={!selected.length} onClick={exportCsv}>{t('accessReport.exportCsv')}</button>
          <button type="button" className={btn} disabled={!anyLoaded} onClick={print}>{t('accessReport.printPdf')}</button>
        </div>
      </div>

      <div className="space-y-1.5">
        <ChipPicker
          key={mode}
          options={atCap ? options.filter((o) => selected.includes(o.id)) : options}
          value={selected}
          onChange={(ids) => setSelected(ids.slice(0, MAX_SUBJECTS))}
          placeholder={mode === 'camera' ? t('accessReport.searchCameras') : t('accessReport.searchPeople')}
          emptyText={mode === 'camera' ? t('accessReport.pickCameras') : t('accessReport.pickUsers')}
          noMatch={atCap ? t('accessReport.atCap', { max: MAX_SUBJECTS }) : t('accessReport.noMatch')}
          removeLabel={(label) => t('accessReport.remove', { name: label })}
          testId="access-report-picker"
        />
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[var(--text-dim)]">
          <span>{t('accessReport.selectedCount', { count: selected.length, max: MAX_SUBJECTS })}</span>
          {options.length > 0 && options.length <= MAX_SUBJECTS && selected.length < options.length && (
            <button type="button" className="underline hover:text-[var(--text)]" onClick={() => setSelected(options.map((o) => o.id))}>{t('accessReport.selectAll')}</button>
          )}
          {selected.length > 0 && (
            <button type="button" className="underline hover:text-[var(--text)]" onClick={() => setSelected([])}>{t('accessReport.clear')}</button>
          )}
        </div>
      </div>
      <div className="text-xs text-[var(--text-dim)]">{t('accessReport.intro')}</div>
      {error && <div className="text-[var(--danger)]">{error}</div>}
      {pending > 0 && <div className="text-[var(--text-dim)]">{t('common.loading')}</div>}

      <div ref={printable} className="flex-1 min-h-0 overflow-auto thin-scroll" data-testid="access-report-tables">
        {mode === 'camera' && loadedCameras.map((cameraReport) => (
          <section key={cameraReport.camera.id} className="mb-5">
            <table className={table}>
              <thead className={stickyHead}>
                <tr>
                  <th className={headingCell} colSpan={cameraReport.actions.length + 1}>
                    {t('accessReport.cameraHeading', { name: cameraReport.camera.name })}
                  </th>
                </tr>
                <tr>
                  <th className={colHead}>{t('accessReport.person')}</th>
                  {cameraReport.actions.map((a) => <th key={a} className={colHead}>{ACTIONS[a] ?? a}</th>)}
                </tr>
              </thead>
              <tbody>
                {cameraReport.people.map((p, i) => (
                  <tr key={p.user_id ?? `system-${i}`}>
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
          </section>
        ))}

        {mode === 'user' && loadedUsers.map((userReport) => (
          <section key={userReport.user.id} className="space-y-3 mb-6">
            <table className={table}>
              <thead className={stickyHead}>
                <tr>
                  <th className={headingCell} colSpan={3}>
                    {t('accessReport.userHeading', { name: userReport.user.username })}
                    <span className="ml-2 font-normal text-xs text-[var(--text-dim)]">
                      {userReport.user.is_superuser ? SOURCES.superuser : userReport.user.roles.join(', ')}
                      {!userReport.user.is_active && ` · ${t('admin.inactive')}`}
                    </span>
                  </th>
                </tr>
                <tr>
                  <th className={colHead}>{t('accessReport.permission')}</th>
                  <th className={colHead}>{t('accessReport.allowed')}</th>
                  <th className={colHead}>{t('accessReport.why')}</th>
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
            <table className={table}>
              <thead className={stickyHead}>
                <tr>
                  <th className={headingCell} colSpan={userReport.actions.length + 1}>
                    {t('accessReport.camerasReached')}
                    <span className="ml-2 font-normal text-xs text-[var(--text-dim)]">{userReport.user.username}</span>
                  </th>
                </tr>
                <tr>
                  <th className={colHead}>{t('accessReport.camera')}</th>
                  {userReport.actions.map((a) => <th key={a} className={colHead}>{ACTIONS[a] ?? a}</th>)}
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
          </section>
        ))}
      </div>
    </div>
  )
}
