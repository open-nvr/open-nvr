import assert from 'node:assert/strict'
import test from 'node:test'
import { contactHref, mailableEmail, noticesHref } from '../src/lib/siteLinks.ts'

test('the sign-up link carries the address in the fragment only', () => {
  const href = noticesHref('Asha@Acme.co.in')
  const u = new URL(href)
  assert.equal(u.origin + u.pathname, 'https://opennvr.org/notify/')
  assert.equal(u.search, '?utm_source=opennvr-app')
  const hash = new URLSearchParams(u.hash.slice(1))
  assert.equal(hash.get('from'), 'app')
  assert.equal(hash.get('email'), 'Asha@Acme.co.in')
  // The part a server sees has no address in it.
  assert.ok(!href.split('#')[0].includes('Acme'))
})

test('no address is filled in when there is none that mail could reach', () => {
  for (const e of [null, undefined, '', 'admin', 'admin@nvr.local', 'root@box.lan', 'a@b', 'x@corp.internal',
    'admin@example.com', 'ops@mail.example.org', 'root@EXAMPLE.NET']) {
    assert.equal(mailableEmail(e), null, String(e))
    assert.equal(noticesHref(e), 'https://opennvr.org/notify/?utm_source=opennvr-app#from=app')
  }
  assert.equal(mailableEmail('  ops@site.co.in '), 'ops@site.co.in')
  // Only the reserved domains themselves, not names that merely contain them.
  assert.equal(mailableEmail('me@myexample.com'), 'me@myexample.com')
})

test('the contact link chooses the topic and adds nothing unasked', () => {
  const u = new URL(contactHref('pilot'))
  assert.equal(u.pathname, '/contact/')
  assert.equal(u.hash, '#enquiry')
  assert.deepEqual([...u.searchParams], [['topic', 'pilot'], ['utm_source', 'opennvr-app']])
})

test('version and camera count go along when given, and only when well-formed', () => {
  const u = new URL(contactHref('usecase', { version: '0.1.13', cameras: 12 }))
  assert.equal(u.searchParams.get('about'), 'OpenNVR 0.1.13')
  assert.equal(u.searchParams.get('cameras'), '12')

  const bad = new URL(contactHref('usecase', { version: '<script>', cameras: -1 }))
  assert.equal(bad.searchParams.get('about'), null)
  assert.equal(bad.searchParams.get('cameras'), null)
  assert.equal(new URL(contactHref('usecase', { cameras: 0 })).searchParams.get('cameras'), '0')
})
