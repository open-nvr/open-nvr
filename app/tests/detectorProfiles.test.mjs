import assert from 'node:assert/strict'
import test from 'node:test'
import {
  cameraModelLines, capacityText, overloadNotice, profileCards, profileInEffect, runningLine, speedText, stepNotice,
} from '../src/lib/detectorProfiles.ts'
import { t } from './english.mjs'

const NPU = 'Ventuno Q (QCS8275 NPU, shared with a running stack)'
const entry = (id, summary, extra = {}) => ({
  id, summary, licence: 'Apache-2.0 (Megvii)', chip: 'QCS8275', max_cameras: 12, installed: true,
  verified: true, problem: null,
  measured: { people_found_pct: 72, vehicles_found_pct: 59, false_alarms: 4, ms_per_crop: [6.5, 7.0], timed_on: NPU },
  ...extra,
})
const M = entry('yolox-m', 'YOLOX-m, 8-bit')
const S = entry('yolox-s', 'YOLOX-s, 8-bit', { max_cameras: 20 })
const Y = entry('yolo26n', 'YOLO26n', { chip: null, max_cameras: null, licence: 'AGPL-3.0 (Ultralytics)', verified: null })
const doc = (extra = {}) => ({
  available: true, hardware: 'qualcomm', chip: 'QCS8275', cameras: 3, profile: 'auto', implicit: true,
  selected: 'yolox-m', running: 'yolox-m', managed: null, override: null, pending: false,
  would_run: { auto: 'yolox-m', accurate: 'yolox-m', fast: 'yolox-s', classic: 'yolo26n' },
  entries: [M, S, Y], ...extra,
})

test('one card per profile, with the model each would run here', () => {
  const cards = profileCards(doc(), t)
  assert.deepEqual(cards.map((c) => [c.name, c.entry?.id]),
    [['auto', 'yolox-m'], ['accurate', 'yolox-m'], ['fast', 'yolox-s'], ['classic', 'yolo26n']])
  assert.deepEqual(cards.map((c) => c.active), [true, false, false, false])
  assert.ok(cards.every((c) => !c.chosen && c.blocked === null))
})

test('a choice made here is marked, and is in effect once the detector runs it', () => {
  const waiting = profileCards(doc({ override: 'fast', pending: true }), t)
  assert.equal(waiting[2].chosen, true)
  assert.equal(waiting[2].active, false)
  assert.equal(waiting[0].active, true)
  const applied = profileCards(doc({ override: 'fast', managed: 'fast', profile: 'fast', implicit: false, running: 'yolox-s' }), t)
  assert.deepEqual(applied.map((c) => c.active), [false, false, true, false])
})

test('a model that is missing or failed its check cannot be chosen', () => {
  const cards = profileCards(doc({ entries: [M, { ...S, problem: 'model.bin is not the build this version was measured with' }, { ...Y, installed: false }] }), t)
  assert.match(cards[2].blocked, /not the build/)
  assert.match(cards[3].blocked, /not installed/)
  assert.match(profileCards(doc({ would_run: {} }), t)[0].blocked, /Not offered/)
})

test('capacity and speed are only claimed for the board they were measured on', () => {
  assert.equal(capacityText(M, 'QCS8275', t), 'Measured to hold 12 busy cameras on this board')
  assert.match(capacityText(M, 'QCS6490', t), /not measured/)
  assert.match(capacityText(Y, 'QCS8275', t), /not measured/)
  assert.equal(speedText(M, 'QCS8275', t), '6.5–7 ms per crop')
  assert.equal(speedText({ ...Y, measured: { ...M.measured, ms_per_crop: [7.5, 7.5] } }, 'QCS8275', t), '7.5 ms per crop')
  assert.equal(speedText(M, '', t), null)
  assert.equal(speedText({ ...M, measured: null }, 'QCS8275', t), null)
})

test('nothing is in effect for hand settings or a default that stepped aside', () => {
  assert.equal(profileInEffect(doc({ profile: 'manual', implicit: false, running: null })), null)
  assert.equal(profileInEffect(doc({ running: null })), null)
  assert.equal(profileInEffect(doc({ managed: 'classic', running: 'yolo26n' })), 'classic')
})

test('the running line names the model, who chose it and the cameras', () => {
  assert.equal(runningLine(doc(), t), 'YOLOX-m, 8-bit (Auto, the default for this hardware) · 3 cameras analysed')
  assert.equal(runningLine(doc({ implicit: false, cameras: 1 }), t), 'YOLOX-m, 8-bit (Auto, set in the install) · 1 camera analysed')
  assert.equal(runningLine(doc({ managed: 'fast', profile: 'fast', running: 'yolox-s', cameras: null }), t), 'YOLOX-s, 8-bit (Fast, chosen here)')
  assert.equal(runningLine(doc({ profile: 'manual', implicit: false, running: null, running_model_id: 'my_model', cameras: null }), t),
    'my_model (the settings of this install)')
})

test('auto that would now pick another model says it applies after a restart', () => {
  const cards = profileCards(doc({ cameras: 14, would_run: { auto: 'yolox-s', accurate: 'yolox-m', fast: 'yolox-s', classic: 'yolo26n' } }), t)
  assert.equal(cards[0].afterRestart, true)
  assert.equal(cards[2].afterRestart, false)
  assert.equal(profileCards(doc(), t)[0].afterRestart, false)
})

const over = (extra = {}) => ({
  overloaded: true, missed_pct: 41, window_minutes: 10, detector_share_pct: 70,
  action: 'none', reason: null, suggest_profile: null, faster: null, ...extra,
})

test('no notice while the box keeps up', () => {
  assert.equal(overloadNotice(doc(), t), null)
  assert.equal(overloadNotice(doc({ overload: over({ overloaded: false }) }), t), null)
  assert.equal(stepNotice(doc(), t), null)
})

test('a fixed profile is offered the faster one and nothing is changed for it', () => {
  const n = overloadNotice(doc({ managed: 'accurate', profile: 'accurate',
    overload: over({ action: 'suggest', suggest_profile: 'fast', faster: 'yolox-s' }) }), t)
  assert.equal(n.suggest, 'fast')
  assert.match(n.text, /41% of frames were not analysed over the last 10 minutes/)
  assert.match(n.text, /YOLOX-s, 8-bit is installed and measured faster\. Fast runs it; nothing is changed until you choose/)
  // A profile name this page does not know is never turned into a button.
  assert.equal(overloadNotice(doc({ overload: over({ action: 'suggest', suggest_profile: 'turbo' }) }), t).suggest, null)
})

test('auto says it is switching, and offers no button', () => {
  const n = overloadNotice(doc({ overload: over({ action: 'step_down', faster: 'yolox-s' }) }), t)
  assert.equal(n.suggest, null)
  assert.match(n.text, /Auto is switching to YOLOX-s, 8-bit/)
})

test('no faster model is promised when there is none or the time goes elsewhere', () => {
  assert.match(overloadNotice(doc({ overload: over({ reason: 'fastest' }) }), t).text, /No installed model is measured faster/)
  const n = overloadNotice(doc({ overload: over({ reason: 'not_detector', detector_share_pct: 20 }) }), t)
  assert.match(n.text, /only 20% of the time spent on each frame, so a faster model would not fix it/)
  assert.match(overloadNotice(doc({ overload: over({ reason: 'manual' }) }), t).text, /settings made by hand/)
})

test('a step down is told with its date, its reason and the two models', () => {
  const step = { from: 'yolox-m', to: 'yolox-s', at: '2026-12-17T10:00:00+00:00', missed_pct: 41, cameras: 14 }
  assert.equal(stepNotice(doc({ running: 'yolox-s', stepped_down: step }), t),
    'Auto switched from YOLOX-m, 8-bit to YOLOX-s, 8-bit on 2026-12-17 because this box did not keep up '
    + '(41% of frames were not analysed with 14 cameras). It stays on the faster model until you take this back.')
  assert.match(stepNotice(doc({ stepped_down: { from: 'yolox-m', to: 'yolox-s' } }), t), /to YOLOX-s, 8-bit because this box did not keep up\. It stays/)
})

test('frames analysed only in part are named beside the ones missed', () => {
  const n = overloadNotice(doc({ overload: over({ missed_pct: 2, shed_pct: 50, reason: 'fastest' }) }), t)
  assert.match(n.text, /2% of frames were not analysed and 50% were analysed only in part over the last 10 minutes/)
})

test('a step made for frames analysed in part says so, not "0% not analysed"', () => {
  const base = { from: 'yolox-m', to: 'yolox-s', at: '2026-12-17T02:42:29+00:00', cameras: 2 }
  assert.match(stepNotice(doc({ stepped_down: { ...base, missed_pct: 0, shed_pct: 96 } }), t),
    /did not keep up \(96% of frames were analysed only in part with 2 cameras\)\./)
  assert.match(stepNotice(doc({ stepped_down: { ...base, missed_pct: 30, shed_pct: 20 } }), t),
    /\(30% of frames were not analysed and 20% were analysed only in part with 2 cameras\)/)
})

test('cameras with their own model are listed with what they run, or why not', () => {
  assert.deepEqual(cameraModelLines(doc(), t), [])
  const lines = cameraModelLines(doc({ camera_models: [
    { camera: 'cam1', profile: 'fast', model: 'yolox-s', problem: null },
    { camera: 'cam2', profile: 'accurate', model: 'yolox-m', problem: null },
    { camera: 'cam3', profile: 'classic', model: null, problem: 'YOLO26n is not installed' },
  ] }), t)
  assert.deepEqual(lines[0], { camera: 'cam1', warn: false, text: 'Fast: YOLOX-s, 8-bit' })
  assert.equal(lines[1].text, 'Accurate: YOLOX-m, 8-bit (the model the system runs)')
  assert.equal(lines[2].warn, true)
  assert.match(lines[2].text, /Classic was chosen but cannot run here \(YOLO26n is not installed\); this camera stays on the system model/)
})
