// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from 'node:assert/strict'
import test from 'node:test'
import { classifySubError, maySlowDrop, SLOW_DROP_LIMIT } from '../src/lib/subFallback.ts'

test('the server saying the substream is not there is broken', () => {
  assert.equal(classifySubError('Camera offline'), 'broken')
  assert.equal(classifySubError('codec not supported by this browser'), 'broken')
})

test('a refusal is counted, not acted on at once', () => {
  for (const s of [400, 401, 403]) assert.equal(classifySubError(`WHEP connection failed: ${s}`), 'refused')
})

test('a busy proxy or network is slow, not broken', () => {
  assert.equal(classifySubError('WHEP connection failed: 502'), 'slow')
  assert.equal(classifySubError('WHEP connection failed: 504'), 'slow')
  assert.equal(classifySubError('Failed to fetch'), 'slow')
  assert.equal(classifySubError('WebRTC setup failed'), 'slow')
})

test('HLS errors say nothing about the substream', () => {
  assert.equal(classifySubError('HLS Error: fragLoadError'), 'ignore')
})

test('only a few cameras at a time move to the main stream for being slow', () => {
  const now = 1_000_000
  assert.equal(maySlowDrop([], now), true)
  const live = Array.from({ length: SLOW_DROP_LIMIT - 1 }, () => now + 60_000)
  assert.equal(maySlowDrop(live, now), true)
  assert.equal(maySlowDrop([...live, now + 60_000], now), false)
})

test('a camera back on its substream no longer counts', () => {
  const now = 1_000_000
  const expired = Array.from({ length: SLOW_DROP_LIMIT + 5 }, () => now - 1)
  assert.equal(maySlowDrop(expired, now), true)
})
