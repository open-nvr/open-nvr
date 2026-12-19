// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from 'node:assert/strict'
import test from 'node:test'
import { sharedFor } from '../src/lib/sharedRequest.ts'

test('a wall of tiles asking at once sends one request', async () => {
  let calls = 0
  const get = sharedFor(async () => ({ n: ++calls }), 60_000)
  const answers = await Promise.all(Array.from({ length: 64 }, () => get()))
  assert.equal(calls, 1)
  assert.ok(answers.every((a) => a.n === 1))
})

test('the answer is reused for the TTL, then asked again', async () => {
  let t = 0
  let calls = 0
  const get = sharedFor(async () => ++calls, 60_000, () => t)
  await get()
  t = 59_999
  await get()
  assert.equal(calls, 1)
  t = 60_000
  assert.equal(await get(), 2)
})

test('a failure is not kept: the next call asks again', async () => {
  let calls = 0
  const get = sharedFor(async () => {
    calls += 1
    if (calls === 1) throw new Error('down')
    return 'ok'
  }, 60_000)
  await assert.rejects(get(), /down/)
  await new Promise((r) => setTimeout(r, 0))
  assert.equal(await get(), 'ok')
  assert.equal(calls, 2)
})

test('clear() makes the next call ask again (settings saved)', async () => {
  let calls = 0
  const get = sharedFor(async () => ++calls, 60_000)
  await get()
  get.clear()
  assert.equal(await get(), 2)
})
