import assert from 'node:assert/strict'
import test from 'node:test'

// A stand-in Web Audio context that counts the oscillators it creates.
let started = 0
class FakeAudioContext {
  state = 'running'
  currentTime = 0
  destination = {}
  resume() { return Promise.resolve() }
  createOscillator() {
    const param = { value: 0, setValueAtTime() {}, linearRampToValueAtTime() {} }
    return { type: '', frequency: param, connect: (n) => n, start: () => { started += 1 }, stop() {} }
  }
  createGain() {
    const gain = { setValueAtTime() {}, exponentialRampToValueAtTime() {} }
    return { gain, connect: (n) => n }
  }
}
const timers = []
globalThis.window = { AudioContext: FakeAudioContext, setTimeout: (fn) => { timers.push(fn); return 0 } }

const sound = await import('../src/lib/alarmSound.ts')

function playEverything() {
  started = 0
  sound.playPing()
  sound.playSiren()
  sound.playWail()
  sound.playTestSound()
  while (timers.length) timers.shift()()
  return started
}

test('every alarm sound plays while the account allows it (the default)', () => {
  assert.equal(sound.accountAlarmSoundOn(), true)
  // ping 1 + beep 2 + wail 1 + test (beep 2 + wail 1)
  assert.equal(playEverything(), 7)
})

test('no alarm sound plays once an administrator turned it off for the account', () => {
  sound.setAccountAlarmSound(false)
  assert.equal(sound.accountAlarmSoundOn(), false)
  assert.equal(playEverything(), 0)
})

test('turning it back on restores every sound', () => {
  sound.setAccountAlarmSound(true)
  assert.equal(playEverything(), 7)
})
