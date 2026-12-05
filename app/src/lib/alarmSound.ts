/**
 * Copyright (c) 2026 OpenNVR
 * This file is part of OpenNVR.
 *
 * OpenNVR is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * OpenNVR is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.
 */

// The dashboard's alarm sounds, in one place. Every alarm sound goes
// through here, so the account's alarm-sound setting (set by an
// administrator under Access Control → Users) silences all of them on
// every page. Only the sound: alerts still show everywhere.

let _accountAllows = true

/** Follow the signed-in account's setting (AuthProvider calls this
 *  whenever the account is loaded). Read at the moment a sound would
 *  play, so a running siren stops on its next tick. */
export function setAccountAlarmSound(enabled: boolean) {
  _accountAllows = enabled
}

/** False when an administrator turned this account's alarm sound off. */
export function accountAlarmSoundOn(): boolean {
  return _accountAllows
}


// ── Web Audio ring engine ──────────────────────────────────────────
//
// Same annunciation model as the camera-agent's alarm UI, driven by the
// site-wide ring-config:
//   none       — badge only
//   ping       — one chime when a NEW alert of that severity arrives
//   continuous — repeats until every alert of that severity is
//                acknowledged. The SOUND escalates with severity: a
//                critical alert wails like a real siren (sweeping
//                pitch); anything else rings the two-tone beep — an
//                operator can tell "critical" from "high" across the
//                room without looking.
//
// Browsers block audio before the first user gesture; the engine
// resumes its AudioContext on the first click/keypress and the siren
// loop simply starts sounding from that moment — the visual badge and
// red banner are the fallback until then.

let _ctx: AudioContext | null = null

export function audioCtx(): AudioContext | null {
  try {
    if (!_ctx) {
      const Ctor =
        window.AudioContext ??
        (window as unknown as { webkitAudioContext?: typeof AudioContext })
          .webkitAudioContext
      if (!Ctor) return null
      _ctx = new Ctor()
    }
    if (_ctx.state === 'suspended') void _ctx.resume()
    return _ctx
  } catch {
    return null
  }
}

function tone(freq: number, at: number, dur: number, gainValue = 0.08) {
  if (!_accountAllows) return
  const ctx = audioCtx()
  if (!ctx || ctx.state !== 'running') return
  const osc = ctx.createOscillator()
  const gain = ctx.createGain()
  osc.type = 'sine'
  osc.frequency.value = freq
  gain.gain.setValueAtTime(gainValue, ctx.currentTime + at)
  gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + at + dur)
  osc.connect(gain).connect(ctx.destination)
  osc.start(ctx.currentTime + at)
  osc.stop(ctx.currentTime + at + dur)
}

export function playPing() {
  tone(880, 0, 0.25)
}

/** Two-tone beep — the continuous ring for high/medium/low. */
export function playSiren() {
  tone(660, 0, 0.35, 0.1)
  tone(880, 0.4, 0.35, 0.1)
}

/** CRITICAL only: a proper siren wail — one sawtooth oscillator whose
 *  pitch sweeps 600→1250→600 Hz over 1.4s. Looped every 1600ms this
 *  sounds like an actual alarm siren, unmistakably more urgent than
 *  the beep. Synthesized (no audio asset): nothing to load, works on
 *  an air-gapped NVR. */
export function playWail() {
  if (!_accountAllows) return
  const ctx = audioCtx()
  if (!ctx || ctx.state !== 'running') return
  const osc = ctx.createOscillator()
  const gain = ctx.createGain()
  osc.type = 'sawtooth'
  const t = ctx.currentTime
  osc.frequency.setValueAtTime(600, t)
  osc.frequency.linearRampToValueAtTime(1250, t + 0.7)
  osc.frequency.linearRampToValueAtTime(600, t + 1.4)
  gain.gain.setValueAtTime(0.1, t)
  gain.gain.setValueAtTime(0.1, t + 1.3)
  gain.gain.exponentialRampToValueAtTime(0.0001, t + 1.5)
  osc.connect(gain).connect(ctx.destination)
  osc.start(t)
  osc.stop(t + 1.5)
}

/** Direct, in-gesture sound check (exported for the Alarms page).
 *  Runs inside the caller's click handler, so the browser cannot block
 *  it — separating "is audio working at all" from the alert chain.
 *  Plays the two-tone beep, then the critical wail, so the operator
 *  hears BOTH alarm sounds they may need to recognize. */
export function playTestSound() {
  const c = audioCtx()
  if (c) void c.resume()
  playSiren()
  window.setTimeout(playWail, 1000)
}
