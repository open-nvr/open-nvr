// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { pendingChanges } from '../src/lib/permissionOverrides.ts'

const row = (name, override) => ({ name, description: null, effective: false, source: 'none', override })

test('only edits that differ from the saved value are sent', () => {
  const rows = [row('live.view', 'inherit'), row('recordings.view', 'deny'), row('alerts.view', 'allow')]
  assert.deepEqual(pendingChanges(rows, {}), {})
  assert.deepEqual(
    pendingChanges(rows, { 'live.view': 'allow', 'recordings.view': 'deny', 'alerts.view': 'inherit' }),
    { 'live.view': 'allow', 'alerts.view': 'inherit' },
  )
})

test('edits for permissions the server did not list are dropped', () => {
  assert.deepEqual(pendingChanges([row('live.view', 'inherit')], { 'gone.perm': 'deny' }), {})
})
