import assert from 'node:assert/strict'
import test from 'node:test'
import { canHearCamera } from '../src/lib/cameraAudio.ts'

test('a camera on the list may be heard', () => {
  assert.equal(canHearCamera([1, 3], 3), true)
})

test('a camera not on the list stays silent', () => {
  assert.equal(canHearCamera([1, 3], 2), false)
  assert.equal(canHearCamera([], 1), false)
})

test('silent until the answer arrives, and without a camera', () => {
  assert.equal(canHearCamera(undefined, 1), false)
  assert.equal(canHearCamera([1], null), false)
  assert.equal(canHearCamera([1], undefined), false)
})
