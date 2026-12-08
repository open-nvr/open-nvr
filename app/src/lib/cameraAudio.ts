/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

// Who may hear which camera. The server answers with the camera ids this
// user may hear (GET /streams/audio-access): the camera's audio is on and the
// user's grant on it allows hearing ("Can hear audio"; owners and
// administrators always may). Everything else plays muted, with no sound
// controls. Only the sound: the picture is never affected.

/** True when the camera's sound may play for this user. Until the answer
 *  arrives (or if it fails) nothing is audible: players start muted anyway. */
export function canHearCamera(audible: readonly number[] | undefined, cameraId: number | null | undefined): boolean {
  if (!audible || cameraId == null) return false
  return audible.includes(cameraId)
}
