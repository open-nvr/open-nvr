import assert from 'node:assert/strict'
import test from 'node:test'
import { pushState, roomForAnother } from '../src/lib/cameraPush.ts'

test('a row says paused, live, connecting or waiting', () => {
  assert.equal(pushState({ enabled: false, sending: true, relaying: true }), 'paused')
  assert.equal(pushState({ enabled: true, sending: true, relaying: true }), 'live')
  assert.equal(pushState({ enabled: true, sending: true, relaying: false }), 'connecting')
  assert.equal(pushState({ enabled: true, sending: false, relaying: false }), 'waiting')
})

test('another camera fits until the licence limit is reached', () => {
  assert.equal(roomForAnother(undefined), true)
  assert.equal(roomForAnother({ cameras: 9, camera_limit: null }), true)
  assert.equal(roomForAnother({ cameras: 1, camera_limit: 2 }), true)
  assert.equal(roomForAnother({ cameras: 2, camera_limit: 2 }), false)
})
