import assert from 'node:assert/strict'
import test from 'node:test'
import { framesAt, HOLD_MS, parseFrames } from '../src/lib/recordedFrames.ts'

const box = [0.1, 0.2, 0.3, 0.4]
const f = (t, source = 'tier0', label = 'person') =>
  ({ t, source, calibrating: false, tracks: [{ id: 1, label, score: 0.9, box }] })

test('the frame on screen is the latest one captured at or before the instant', () => {
  const frames = [f(1000), f(1200), f(1400)]
  assert.equal(framesAt(frames, 1300).get('tier0').t, 1200)
  assert.equal(framesAt(frames, 1400).get('tier0').t, 1400)
})

test('nothing before the first frame, and nothing once the hold has passed', () => {
  const frames = [f(1000)]
  assert.equal(framesAt(frames, 999).size, 0)
  assert.equal(framesAt(frames, 1000 + HOLD_MS).size, 1)
  assert.equal(framesAt(frames, 1001 + HOLD_MS).size, 0)
})

test('each source keeps its own frame: an app box does not hide the detector', () => {
  const frames = [f(1000, 'tier0'), f(1100, 'app:anpr', 'plate'), f(1150, 'tier0')]
  const at = framesAt(frames, 1200)
  assert.equal(at.get('tier0').t, 1150)
  assert.equal(at.get('app:anpr').t, 1100)
})

test('the server answer is parsed, sorted, and junk boxes are dropped', () => {
  const frames = parseFrames({ frames: [
    { t: 2000, source: 'tier0', tracks: [{ id: 3, label: 'car', score: 0.5, box: [0, 0, 1, 1] }] },
    { t: 1000, source: 'app:x', calibrating: true, tracks: [
      { id: null, label: 'Guard', box: [0.1, 0.1, 0.2, 0.2], layer: 'Staff' },
      { id: 9, label: 'bad', box: [0.1, 0.1] },
      { id: 10, label: 'nan', box: [0.1, 'x', 0.2, 0.2] },
    ] },
    { t: 'nope', tracks: [] },
  ] })
  assert.deepEqual(frames.map((x) => x.t), [1000, 2000])
  assert.equal(frames[0].calibrating, true)
  assert.equal(frames[0].tracks.length, 1)
  assert.equal(frames[0].tracks[0].score, null)   // no score is not 0 %
  assert.equal(frames[0].tracks[0].layer, 'Staff')
  assert.equal(frames[1].source, 'tier0')
})

test('an empty or broken answer is no frames, not an error', () => {
  assert.deepEqual(parseFrames(null), [])
  assert.deepEqual(parseFrames({ frames: 'x' }), [])
})
