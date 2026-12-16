import assert from 'node:assert/strict'
import test from 'node:test'
import { daysLeft, pluginNotRunning, trialOffer, trialRequestHref } from '../src/lib/featureLinks.ts'

test('the trial request link carries the feature and this server', () => {
  const href = trialRequestHref({ feature: 'sites', trial_request_url: 'https://opennvr.org/trial',
    licence: { server_id: 'PBIT-5ELL-CQI5-T3TB' } })
  assert.equal(href, 'https://opennvr.org/trial?feature=sites&server=PBIT-5ELL-CQI5-T3TB')
})

test('no link without a url, or for a page that is not https', () => {
  assert.equal(trialRequestHref({ feature: 'sites' }), null)
  assert.equal(trialRequestHref({ feature: 'sites', trial_request_url: 'http://example.com/trial' }), null)
  assert.equal(trialRequestHref({ feature: 'sites', trial_request_url: 'javascript:alert(1)' }), null)
})

test('a plugin is not running only when it is installed and does not answer', () => {
  for (const state of ['disabled', 'unlicensed', 'expired', 'ready']) {
    assert.equal(pluginNotRunning({ state, running: false }), true)
    assert.equal(pluginNotRunning({ state, running: true }), false)
    assert.equal(pluginNotRunning({ state }), false)
  }
  assert.equal(pluginNotRunning({ state: 'not_installed', running: null }), false)
})

test('days left round up, never go below zero', () => {
  const now = Date.parse('2026-12-01T00:00:00Z')
  assert.equal(daysLeft('2026-12-15T00:00:00Z', now), 14)
  assert.equal(daysLeft('2026-12-01T06:00:00Z', now), 1)
  assert.equal(daysLeft('2026-11-30T00:00:00Z', now), 0)
  assert.equal(daysLeft(null, now), null)
})

test('a used trial is resumed while the server says so, never started again', () => {
  const now = Date.parse('2026-12-16T00:00:00Z')
  const trial = { days: 14 }
  const until = '2026-12-29T00:00:00Z'
  assert.equal(trialOffer({ trial, trial_used: false }, now), 'start')
  assert.equal(trialOffer({ trial, trial_used: true, trial_until: until, trial_resumable: true }, now), 'resume')
  // Still running, but an extended trial: only its own key brings it back.
  assert.equal(trialOffer({ trial, trial_used: true, trial_until: until, trial_resumable: false }, now), null)
  assert.equal(trialOffer({ trial, trial_used: true, trial_until: '2026-12-15T00:00:00Z' }, now), 'ended')
  // An older core says only that it was used.
  assert.equal(trialOffer({ trial, trial_used: true }, now), null)
  assert.equal(trialOffer({ trial: null, trial_used: false }, now), null)
})

test("an app's card links with its own id and this server", () => {
  const href = trialRequestHref({ id: 'attendly', trial_request_url: 'https://opennvr.org/trial',
    entitlement: { server_id: 'PBIT-5ELL-CQI5-T3TB' } })
  assert.equal(href, 'https://opennvr.org/trial?feature=attendly&server=PBIT-5ELL-CQI5-T3TB')
  assert.equal(trialRequestHref({ id: 'attendly', trial_request_url: 'javascript:alert(1)' }), null)
  assert.equal(trialRequestHref({ trial_request_url: 'https://opennvr.org/trial' }), null)
})
