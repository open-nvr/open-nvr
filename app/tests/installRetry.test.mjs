import assert from 'node:assert/strict'
import test from 'node:test'
import {
  nextInstallPoll, lastAttemptText,
  PENDING_WATCH_MAX_MS, RETRY_WATCH_MAX_MS, PENDING_POLL_MS, RETRY_POLL_MS,
} from '../src/lib/installRetry.ts'
import { t } from './english.mjs'

test('a failed attempt is not the end: the page keeps checking while the installer retries', () => {
  assert.equal(nextInstallPoll('failed', 0), RETRY_POLL_MS)
  assert.equal(nextInstallPoll('failed', 20 * 60_000), RETRY_POLL_MS)
})

test('it stops on success, on no request, and once a budget is spent', () => {
  assert.equal(nextInstallPoll('applied', 0), null)
  assert.equal(nextInstallPoll('none', 0), null)
  assert.equal(nextInstallPoll('failed', RETRY_WATCH_MAX_MS + 1), null)
  assert.equal(nextInstallPoll('pending', PENDING_WATCH_MAX_MS + 1), null)
})

test('pending is checked quickly, and so is the first answer', () => {
  assert.equal(nextInstallPoll('pending', 0), PENDING_POLL_MS)
  assert.equal(nextInstallPoll(undefined, 0), PENDING_POLL_MS)
})

test('a failing request is followed longer than a silent one', () => {
  // Pending past its budget may mean no installer at all; failed proves
  // one is running and retrying.
  assert.ok(RETRY_WATCH_MAX_MS > PENDING_WATCH_MAX_MS)
})

test('the last attempt is shown from updated_at in the operator\'s format, and nothing for junk', () => {
  // The operator's formatters (useDateFormat), never the browser's.
  const fmt = { time: (v) => `T(${new Date(v).toISOString().slice(11, 19)})` }
  assert.equal(lastAttemptText('2026-12-02T02:21:09Z', fmt, t), 'Last attempt T(02:21:09)')
  assert.equal(lastAttemptText(null, fmt, t), '')
  assert.equal(lastAttemptText('not a date', fmt, t), '')
})
