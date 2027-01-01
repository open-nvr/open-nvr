/**
 * Copyright (c) 2026 OpenNVR
 * Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
 *
 * The filters on Alerts → System: status, severity, type, camera and a
 * text search, applied in the browser to the rows the tab already loaded.
 * Kept free of React so tests/systemAlertFilter.test.mjs can run it.
 */

export type SystemAlertRow = {
  event_type: string
  event_state: string | null
  severity: string
  description: string | null
  camera_id: number | null
  camera_name: string | null
}

export type SystemStatus = 'all' | 'active' | 'resolved'

export type SystemAlertFilters = {
  status: SystemStatus
  severity: string | null
  type: string | null
  camera: string | null
  search: string
}

export const NO_FILTERS: SystemAlertFilters = {
  status: 'all', severity: null, type: null, camera: null, search: '',
}

/** "recording_stalled" -> "recording stalled". */
export function humanAlertType(t: string): string {
  return t.replace(/_/g, ' ')
}

/** "background_task_system_monitor" -> "Background Task System Monitor",
 *  as the table's capitalize class draws it (a <select> option can't). */
export function titleAlertType(t: string): string {
  return humanAlertType(t).replace(/\b\w/g, (c) => c.toUpperCase())
}

/** The words for a camera that has no name ("Camera 7"), in the reader's
 *  language: the caller's translation, since nothing here can call a hook. */
export type CameraN = (id: number) => string

/** What the Camera column shows; '' for a row with no camera. */
export function cameraLabel(r: SystemAlertRow, cameraN: CameraN): string {
  return r.camera_name || (r.camera_id != null ? cameraN(r.camera_id) : '')
}

export function anyFilter(f: SystemAlertFilters): boolean {
  return f.status !== 'all' || !!f.severity || !!f.type || !!f.camera || !!f.search.trim()
}

/** The distinct types and cameras in the rows, for the two dropdowns. */
export function filterChoices(rows: SystemAlertRow[], cameraN: CameraN): { types: string[]; cameras: string[] } {
  return {
    types: [...new Set(rows.map((r) => r.event_type))].sort(),
    cameras: [...new Set(rows.map((r) => cameraLabel(r, cameraN)).filter(Boolean))].sort(),
  }
}

export function filterSystemAlerts<T extends SystemAlertRow>(rows: T[], f: SystemAlertFilters, cameraN: CameraN): T[] {
  const needle = f.search.trim().toLowerCase()
  return rows.filter((r) => {
    const cam = cameraLabel(r, cameraN)
    if (f.status === 'active' && r.event_state !== 'active') return false
    if (f.status === 'resolved' && r.event_state !== 'inactive') return false
    if (f.severity && r.severity !== f.severity) return false
    if (f.type && r.event_type !== f.type) return false
    if (f.camera && cam !== f.camera) return false
    if (needle) {
      const hay = `${humanAlertType(r.event_type)} ${r.event_type} ${r.description ?? ''} ${cam}`.toLowerCase()
      if (!hay.includes(needle)) return false
    }
    return true
  })
}
