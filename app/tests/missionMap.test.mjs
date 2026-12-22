import assert from 'node:assert/strict'
import test from 'node:test'
import { ageSeconds, fit, labelColour, lastFlight, niceLength, toMetres } from '../src/lib/missionMap.ts'

test('a hundredth of a degree north is about 1.1 km, east shrinks with latitude', () => {
  const o = { lat: 17.6, lon: 78.1 }
  const n = toMetres({ lat: 17.61, lon: 78.1 }, o)
  const e = toMetres({ lat: 17.6, lon: 78.11 }, o)
  assert.ok(Math.abs(n.y - 1105.7) < 1 && n.x === 0)
  assert.ok(Math.abs(e.x - 1113.2 * Math.cos((17.6 * Math.PI) / 180)) < 1)
})

test('the drawing keeps metres square, north up, and centred', () => {
  const f = fit([{ x: 0, y: 0 }, { x: 100, y: 50 }], 640, 420, 36)
  assert.equal(f.scale, Math.min(568 / 100, 348 / 50))
  const a = f.at({ x: 0, y: 0 })
  const b = f.at({ x: 100, y: 50 })
  assert.ok(b.x > a.x && b.y < a.y)                       // east is right, north is up
  assert.equal((a.x + b.x) / 2, 320)
  assert.equal((a.y + b.y) / 2, 210)
})

test('a drone that has not moved is drawn at 20 m across, not infinitely zoomed', () => {
  const f = fit([{ x: 5, y: 5 }], 640, 420, 36)
  assert.equal(f.span, 20)
  assert.ok(Number.isFinite(f.scale))
})

test('scale bar lengths are 1, 2 or 5 times a power of ten', () => {
  assert.deepEqual([0.5, 3, 7, 19, 120, 900].map(niceLength), [1, 2, 5, 10, 100, 500])
})

test('a label gets the colour the report gives it', () => {
  // mission_report.label_colour: sum of code points mod 7.
  assert.equal(labelColour('person'), ['#1971c2', '#e67700', '#9c36b5', '#0c8599', '#5f3dc4', '#364fc7', '#495057'][[...'person'].reduce((s, c) => s + c.codePointAt(0), 0) % 7])
  assert.equal(labelColour(null), '#1971c2')
})

test('age of the newest pose, or null without one', () => {
  assert.equal(ageSeconds('2026-12-22T10:00:00Z', Date.parse('2026-12-22T10:00:05Z')), 5)
  assert.equal(ageSeconds(null, 0), null)
  assert.equal(ageSeconds('not a time', 0), null)
})

test('the current flight starts at the last arming', () => {
  const p = (armed) => ({ armed })
  const poses = [p(false), p(true), p(true), p(false), p(false), p(true), p(true)]
  assert.equal(lastFlight(poses).length, 2)
  assert.equal(lastFlight([p(false), p(false)]).length, 2)            // never armed: everything
  const landed = [p(false), p(true), p(true), p(false)]
  assert.equal(lastFlight(landed).length, 3)                          // landed: still its flight
})
