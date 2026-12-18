// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/**
 * Which of a camera's two streams a Live View tile plays (issue #1297).
 *
 * A wall of many cameras draws each one small, and decoding a dozen or more
 * full-resolution streams to do that is most of the work the viewing PC and
 * its network do. Those tiles play the camera's low-res substream. Up to
 * MAIN_STREAM_CAMERAS cameras on screen everything stays on the main stream.
 *
 * Pure, so the node tests cover it; hooks/useTileStream measures the tile.
 */

/** With this many cameras on screen or fewer, every tile plays the main stream. */
export const MAIN_STREAM_CAMERAS = 9
/** A tile whose picture is at most this many device pixels wide is small:
 *  common substreams are 640 wide. */
export const SMALL_TILE_PX = 640
/** A tile on the substream grows past this before it changes back, so one
 *  sitting on the limit does not flip while the window is resized. */
export const SMALL_TILE_LEAVE_PX = 720

/** Width in device pixels of a 16:9 picture fitted into the tile. */
export function pictureWidth(width: number, height: number, pixelRatio: number): number {
  return Math.min(width, (height * 16) / 9) * (pixelRatio > 0 ? pixelRatio : 1)
}

export function tileWantsSub(o: {
  /** Cameras on screen now (empty tiles do not count). */
  cameras: number
  /** pictureWidth() of this tile; 0 when it has not been laid out. */
  pictureWidth: number
  /** The tile plays the substream now. */
  onSub: boolean
  /** Someone is looking at this one tile: fullscreen, zoomed in, listening. */
  attention: boolean
  /** The viewer asked for the main stream in every tile. */
  fullQuality: boolean
}): boolean {
  if (o.fullQuality || o.attention || o.cameras <= MAIN_STREAM_CAMERAS || o.pictureWidth <= 0) return false
  return o.pictureWidth <= (o.onSub ? SMALL_TILE_LEAVE_PX : SMALL_TILE_PX)
}
