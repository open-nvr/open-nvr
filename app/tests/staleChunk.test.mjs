import assert from 'node:assert/strict'
import test, { beforeEach } from 'node:test'
import { isChunkLoadError, reloadOnStale } from '../src/lib/staleChunk.ts'

let reloads = 0
let store = new Map()
let now = 1_000_000

beforeEach(() => {
  reloads = 0
  store = new Map()
  now = 1_000_000
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)) },
    removeItem: (k) => { store.delete(k) },
  }
  globalThis.window = { location: { reload: () => { reloads++ } } }
  Date.now = () => now
})

const stale = () => Promise.reject(new TypeError(
  'Failed to fetch dynamically imported module: https://site/assets/Search-old.js'))

// Resolve if the promise settles within a tick; the reload path never settles.
const settles = (p) => Promise.race([
  p.then(() => 'resolved', () => 'rejected'),
  new Promise((r) => setTimeout(() => r('pending'), 20)),
])

test('chunk errors from each browser are recognised; other errors are not', () => {
  assert.ok(isChunkLoadError(new TypeError('Failed to fetch dynamically imported module: x')))
  assert.ok(isChunkLoadError(new TypeError('error loading dynamically imported module: x')))
  assert.ok(isChunkLoadError(new TypeError('Importing a module script failed.')))
  assert.ok(isChunkLoadError(new Error('Unable to preload CSS for /assets/a.css')))
  assert.ok(!isChunkLoadError(new TypeError("Cannot read properties of undefined (reading 'x')")))
  assert.ok(!isChunkLoadError(null))
})

test('a stale chunk reloads the page once', async () => {
  assert.equal(await settles(reloadOnStale(stale)()), 'pending')
  assert.equal(reloads, 1)
})

test('a second failure right after our reload shows the error instead of looping', async () => {
  await settles(reloadOnStale(stale)())
  now += 2_000
  assert.equal(await settles(reloadOnStale(stale)()), 'rejected')
  assert.equal(reloads, 1)
})

test('an old reload does not block the next upgrade in the same tab', async () => {
  // The bug: a flag left from an earlier deploy kept the tab on the error box.
  await settles(reloadOnStale(stale)())
  now += 30 * 60_000
  assert.equal(await settles(reloadOnStale(stale)()), 'pending')
  assert.equal(reloads, 2)
})

test('a crash inside a module is not treated as an upgrade', async () => {
  const broken = () => Promise.reject(new ReferenceError('foo is not defined'))
  assert.equal(await settles(reloadOnStale(broken)()), 'rejected')
  assert.equal(reloads, 0)
})
