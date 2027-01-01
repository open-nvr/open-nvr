// Alerts → System filters: status, severity, type, camera and text search,
// applied in the browser to the rows the tab already loaded.
import assert from 'node:assert/strict'
import test from 'node:test'

const f = await import('../src/lib/systemAlertFilter.ts')

const rows = [
  { id: 1, event_type: 'background_task_system_monitor', event_state: 'inactive', severity: 'info',
    description: 'System monitor is running again.', camera_id: null, camera_name: null },
  { id: 2, event_type: 'background_task_system_monitor', event_state: 'active', severity: 'critical',
    description: 'System monitor has not completed a run for 5 min', camera_id: null, camera_name: null },
  { id: 3, event_type: 'recording_stalled', event_state: 'active', severity: 'warning',
    description: 'No new recording segment since never', camera_id: 7, camera_name: 'GScan' },
  { id: 4, event_type: 'recording_stalled', event_state: 'inactive', severity: 'info',
    description: 'Recording resumed', camera_id: 8, camera_name: null },
  { id: 5, event_type: 'disk_pressure_purge', event_state: null, severity: 'warning',
    description: 'Disk pressure purge deleted 12 files', camera_id: null, camera_name: null },
]

// The view passes its translation of "Camera 7"; the French one here, so a
// test shows the words are the caller's and not this file's.
const cameraN = (id) => `Caméra ${id}`
const ids = (filters) => f.filterSystemAlerts(rows, { ...f.NO_FILTERS, ...filters }, cameraN).map((r) => r.id)

test('no filter shows every row, in order', () => {
  assert.deepEqual(ids({}), [1, 2, 3, 4, 5])
  assert.equal(f.anyFilter(f.NO_FILTERS), false)
})

test('status: raised is active, resolved is inactive; a stateless row is neither', () => {
  assert.deepEqual(ids({ status: 'active' }), [2, 3])
  assert.deepEqual(ids({ status: 'resolved' }), [1, 4])
})

test('severity', () => {
  assert.deepEqual(ids({ severity: 'critical' }), [2])
  assert.deepEqual(ids({ severity: 'warning' }), [3, 5])
  assert.deepEqual(ids({ severity: 'info' }), [1, 4])
})

test('type', () => {
  assert.deepEqual(ids({ type: 'recording_stalled' }), [3, 4])
})

test('camera matches what the Camera column shows, name or "Camera <id>"', () => {
  assert.deepEqual(ids({ camera: 'GScan' }), [3])
  assert.deepEqual(ids({ camera: 'Caméra 8' }), [4])
})

test('search is case-insensitive over message, type (as words) and camera', () => {
  assert.deepEqual(ids({ search: 'NOT COMPLETED' }), [2])
  assert.deepEqual(ids({ search: 'background task' }), [1, 2])
  assert.deepEqual(ids({ search: 'disk_pressure' }), [5])
  assert.deepEqual(ids({ search: 'gscan' }), [3])
  assert.deepEqual(ids({ search: '   ' }), [1, 2, 3, 4, 5])
  assert.deepEqual(ids({ search: 'nothing like this' }), [])
})

test('filters combine', () => {
  assert.deepEqual(ids({ status: 'active', type: 'background_task_system_monitor' }), [2])
  assert.deepEqual(ids({ status: 'resolved', search: 'recording' }), [4])
  assert.equal(f.anyFilter({ ...f.NO_FILTERS, search: 'x' }), true)
  assert.equal(f.anyFilter({ ...f.NO_FILTERS, search: '  ' }), false)
})

test('dropdown choices are the distinct types and cameras, sorted', () => {
  assert.deepEqual(f.filterChoices(rows, cameraN), {
    types: ['background_task_system_monitor', 'disk_pressure_purge', 'recording_stalled'],
    cameras: ['Caméra 8', 'GScan'],
  })
})

test('type names read as words', () => {
  assert.equal(f.titleAlertType('background_task_system_monitor'), 'Background Task System Monitor')
  assert.equal(f.humanAlertType('recording_stalled'), 'recording stalled')
})
