// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { canTurnOn, grantChanges } from '../src/lib/cameraGrants.ts'

const g = (v, m, h) => ({ can_view: v, can_manage: m, can_hear: h })
const row = (id, grant, extra = {}) => ({
  camera_id: id, name: `c${id}`, is_owner: false, grant,
  effective: { view: false, live: false, manage: false, hear: false },
  editable: true, may_give: { view: true, manage: true, hear: false }, ...extra,
})

test('changes: assign, revoke, and nothing for unchanged or locked rows', () => {
  const rows = [row(1, null), row(2, g(true, false, true)), row(3, g(true, false, false)),
    row(4, g(true, true, true), { editable: false }), row(5, null)]
  assert.deepEqual(grantChanges(rows, {
    1: g(true, false, false),
    2: g(false, false, false),
    3: g(true, false, false),
    4: g(false, false, false),
    5: g(false, false, false),
  }), [
    { camera_id: 1, action: 'assign', grant: g(true, false, false) },
    { camera_id: 2, action: 'revoke' },
  ])
})

test('a box beyond what the editor holds stays off unless it was already on', () => {
  assert.equal(canTurnOn(row(1, null), 'can_hear', g(true, false, false)), false)
  assert.equal(canTurnOn(row(1, g(true, false, true)), 'can_hear', g(true, false, false)), true)
  assert.equal(canTurnOn(row(1, null), 'can_manage', g(true, false, false)), true)
})
