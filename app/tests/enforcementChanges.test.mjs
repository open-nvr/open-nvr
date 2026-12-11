// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { concernsRole, isFolded, reviewable } from '../src/lib/enforcementChanges.ts'

test('a panel with changes to review starts open', () => {
  assert.equal(isFolded('m1', '', 2, ''), false)
})

test('a panel with every change undone starts folded to its summary', () => {
  assert.equal(isFolded('m1', '', 0, ''), true)
})

test('opening it on this visit keeps it open, until another upgrade adds changes', () => {
  assert.equal(isFolded('m1', '', 0, 'm1'), false)
  assert.equal(isFolded('m1,m2', '', 0, 'm1'), true)
})

test('Hide lasts until a later upgrade, whatever is pending', () => {
  assert.equal(isFolded('m1', 'm1', 2, ''), true)
  assert.equal(isFolded('m1,m2', 'm1', 2, ''), false)
})

test('nothing to show is never folded', () => {
  assert.equal(isFolded('', '', 0, ''), false)
})

test('a change concerns the role it names, and only that one', () => {
  assert.equal(concernsRole({ kind: 'role_grant', role: 'operator' }, 'operator'), true)
  assert.equal(concernsRole({ kind: 'role_grant', role: 'operator' }, 'admin'), false)
  assert.equal(concernsRole({ kind: 'user_allow', user: 'operator' }, 'operator'), false)
  assert.equal(concernsRole({ kind: 'role_grant', role: 'operator' }, null), false)
})

test('only what the upgrade gave or took is shown; "holds" records are not', () => {
  const changes = [
    { kind: 'role_holds', role: 'operator' },
    { kind: 'role_grant', role: 'Guards' },
    { kind: 'user_holds', user: 'ann' },
    { kind: 'user_allow', user: 'bob' },
    { kind: 'role_strip', role: 'Clerks' },
  ]
  assert.deepEqual(reviewable(changes).map((c) => c.kind), ['role_grant', 'user_allow', 'role_strip'])
  assert.deepEqual(reviewable([{ kind: 'role_holds', role: 'operator' }]), [])
  assert.deepEqual(reviewable(undefined), [])
})
