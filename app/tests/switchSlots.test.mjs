// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from 'node:assert/strict'
import test from 'node:test'
import { MAX_SWITCHING, takeTurn } from '../src/lib/switchSlots.ts'

test('tiles take turns, in order, and a turn given back goes to the next', () => {
  const started = []
  const release = []
  for (let i = 0; i < MAX_SWITCHING + 3; i++) release[i] = takeTurn(() => started.push(i))
  const first = [...Array(MAX_SWITCHING).keys()]
  assert.deepEqual(started, first)

  release[MAX_SWITCHING]() // gave up while waiting: never starts
  release[0]()
  release[0]() // twice does nothing
  assert.deepEqual(started, [...first, MAX_SWITCHING + 1])

  release.forEach((r) => r())
  assert.deepEqual(started, [...first, MAX_SWITCHING + 1, MAX_SWITCHING + 2])

  // Everything was given back: a full set of turns is free again.
  const again = []
  const r2 = first.map((i) => takeTurn(() => again.push(i)))
  assert.deepEqual(again, first)
  r2.forEach((r) => r())
})
