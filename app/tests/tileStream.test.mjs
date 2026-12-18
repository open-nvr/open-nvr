// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
import assert from 'node:assert/strict'
import test from 'node:test'
import { pictureWidth, tileWantsSub } from '../src/lib/tileStream.ts'

const tile = (over = {}) => ({
  cameras: 16, pictureWidth: 460, onSub: false, attention: false, fullQuality: false, ...over,
})

test('small tiles of a big wall play the substream, large ones the main stream', () => {
  assert.equal(tileWantsSub(tile()), true)
  // 1+12: the 2x2 tile beside twelve small ones.
  assert.equal(tileWantsSub(tile({ cameras: 13, pictureWidth: 920 })), false)
})

test('nine cameras or fewer stay on the main stream at any size', () => {
  assert.equal(tileWantsSub(tile({ cameras: 9, pictureWidth: 200 })), false)
  assert.equal(tileWantsSub(tile({ cameras: 10, pictureWidth: 200 })), true)
})

test('attention or full quality means the main stream', () => {
  assert.equal(tileWantsSub(tile({ attention: true })), false)
  assert.equal(tileWantsSub(tile({ fullQuality: true, onSub: true })), false)
})

test('a tile at the limit does not flip back and forth', () => {
  assert.equal(tileWantsSub(tile({ pictureWidth: 680 })), false)
  assert.equal(tileWantsSub(tile({ pictureWidth: 680, onSub: true })), true)
  assert.equal(tileWantsSub(tile({ pictureWidth: 721, onSub: true })), false)
})

test('a tile with no size yet stays on the main stream', () => {
  assert.equal(tileWantsSub(tile({ pictureWidth: 0 })), false)
})

test('the picture, not the tile, is measured, in device pixels', () => {
  assert.equal(pictureWidth(480, 270, 1), 480)
  assert.equal(pictureWidth(1000, 270, 1), 480) // a wide tile letterboxes
  assert.equal(pictureWidth(480, 270, 2), 960)
  assert.equal(pictureWidth(480, 270, 0), 480)
})
