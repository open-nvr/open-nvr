import assert from 'node:assert/strict'
import test from 'node:test'
import { countdown, questionsFor, sets } from '../src/lib/approvals.ts'

const ask = (id, reply_apps, timeout_at, state = 'open') =>
  ({ id, state, timeout_at, replies: ['Send the drone', 'Not now'], reply_apps })
const DRONE = { 'Send the drone': ['drone-dispatch'], 'Not now': [] }

test('only open questions that would send the drone, the most urgent first', () => {
  const all = [
    ask(1, DRONE, '2026-12-26T08:05:00+00:00'),
    ask(2, { 'Send the drone': ['gate-controller'], 'Not now': [] }, '2026-12-26T08:01:00+00:00'),
    ask(3, DRONE, '2026-12-26T08:02:00+00:00'),
    ask(4, DRONE, '2026-12-26T08:00:00+00:00', 'answered'),
    ask(5, undefined, '2026-12-26T08:00:00+00:00'),          // an older server
  ]
  assert.deepEqual(questionsFor(all, 'drone-dispatch').map((a) => a.id), [3, 1])
  assert.deepEqual(questionsFor(undefined, 'drone-dispatch'), [])
})

test('the reply that sends it is told from the one that does not', () => {
  const a = ask(1, DRONE, '')
  assert.equal(sets(a, 'Send the drone', 'drone-dispatch'), true)
  assert.equal(sets(a, 'Not now', 'drone-dispatch'), false)
})

test('time left counts down to 0:00 and stays there', () => {
  const at = Date.parse('2026-12-26T08:00:00Z')
  assert.equal(countdown('2026-12-26T08:02:00+00:00', at), '2:00')
  assert.equal(countdown('2026-12-26T08:00:09+00:00', at), '0:09')
  assert.equal(countdown('2026-12-26T07:59:00+00:00', at), '0:00')
  assert.equal(countdown('', at), '0:00')
})
