import assert from 'node:assert/strict'
import test from 'node:test'
import { durationFieldError } from '../src/utils/mediamtxDuration.ts'
import { t } from './english.mjs'

const field = 'recordPartDuration'
const withinLimit = `1.${'9'.repeat(1_000)}ns`
const beyondLimit = `1.${'9'.repeat(1_001)}ns`

test('duration parser preserves fractional nanosecond truncation at the limit', () => {
  assert.equal(durationFieldError(field, withinLimit, t), undefined)
  assert.equal(durationFieldError(field, '1.9ns', t), undefined)
})

test('duration parser rejects fractional components beyond the shared limit', () => {
  assert.match(durationFieldError(field, beyondLimit, t) ?? '', /fraction exceeds 1000 digits/)
})
