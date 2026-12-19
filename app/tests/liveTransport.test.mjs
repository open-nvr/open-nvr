import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import {
  MEDIAMTX_HANDSHAKE_MS,
  BLIP_PROBE_MS,
  PROBE_INTERVAL_MS,
  addressBarHost,
  candidateLines,
  clearMemory,
  forgetProbe,
  hlsEngine,
  hostCandidates,
  initialTransport,
  insertCandidates,
  isCodecRefusal,
  makeStallTracker,
  pagePortOf,
  parseExtras,
  readMemory,
  rememberHls,
  noteWebRtcConnected,
  webRtcMostlyWorks,
  shouldDeleteSession,
  transportKey,
} from '../src/lib/liveTransport.ts'

const extras = (o = {}) => ({ icePort: 8189, publicIcePort: null, singlePortWebrtc: false, serverHosts: [], ...o })

class MemStorage {
  constructor() { this.m = new Map() }
  getItem(k) { return this.m.has(k) ? this.m.get(k) : null }
  setItem(k, v) { this.m.set(k, String(v)) }
  removeItem(k) { this.m.delete(k) }
}

// ---- address bar ---------------------------------------------------------

test('the address bar host is used only when it is an IP literal', () => {
  assert.equal(addressBarHost('192.168.2.51'), '192.168.2.51')
  assert.equal(addressBarHost('171.78.153.53'), '171.78.153.53')
  assert.equal(addressBarHost('[2001:db8::1]'), '2001:db8::1')
  assert.equal(addressBarHost('nvr.example.com'), null, 'domains are left to the server list')
  assert.equal(addressBarHost('localhost'), '127.0.0.1', 'the only candidate a local browser has when nothing is advertised')
  assert.equal(addressBarHost('LOCALHOST'), '127.0.0.1')
  assert.equal(addressBarHost(''), null)
  assert.equal(addressBarHost(undefined), null)
})

test('loopback is kept (a page on localhost reaches MediaMTX through loopback); link-local is not', () => {
  assert.equal(addressBarHost('127.0.0.1'), '127.0.0.1')
  assert.equal(addressBarHost('[::1]'), '::1')
  assert.equal(addressBarHost('169.254.10.1'), null)
  assert.equal(addressBarHost('[fe80::1]'), null)
  assert.equal(addressBarHost('0.0.0.0'), null)
})

// ---- candidates ----------------------------------------------------------

test('the page host gets UDP and TCP on the ICE port, UDP first', () => {
  const c = hostCandidates({ pageHost: '192.168.2.51', pagePort: 443, extras: extras() })
  assert.deepEqual(c, [
    { ip: '192.168.2.51', port: 8189, proto: 'udp' },
    { ip: '192.168.2.51', port: 8189, proto: 'tcp' },
  ])
})

test('a public ICE port mapped differently on the router is tried too', () => {
  const c = hostCandidates({ pageHost: '171.78.153.53', pagePort: 13443, extras: extras({ publicIcePort: 18189 }) })
  assert.deepEqual(c.map((x) => `${x.proto}:${x.port}`), ['udp:8189', 'tcp:8189', 'udp:18189', 'tcp:18189'])
})

test('single-port mode adds TCP on the page port for the page host and every server IP', () => {
  const c = hostCandidates({
    pageHost: '171.78.153.53',
    pagePort: 13443,
    extras: extras({ singlePortWebrtc: true, serverHosts: ['192.168.2.51', 'nvr.example.com', '171.78.153.53'] }),
  })
  const tcp443 = c.filter((x) => x.port === 13443).map((x) => x.ip)
  assert.deepEqual(tcp443, ['171.78.153.53', '192.168.2.51'], 'deduplicated; the domain is skipped')
  assert.equal(c.filter((x) => x.port === 8189).length, 4, 'both IPs on the ICE port, UDP and TCP')
})

test('a page opened on a domain name still gets the server IPs on the ICE port', () => {
  // vms.example.org in the address bar: addressBarHost is null, so the only
  // public candidate the browser can get is the one core resolved.
  const c = hostCandidates({ pageHost: null, pagePort: 443, extras: extras({ serverHosts: ['171.78.153.53', '192.168.2.51'] }) })
  assert.deepEqual(c, [
    { ip: '171.78.153.53', port: 8189, proto: 'udp' },
    { ip: '171.78.153.53', port: 8189, proto: 'tcp' },
    { ip: '192.168.2.51', port: 8189, proto: 'udp' },
    { ip: '192.168.2.51', port: 8189, proto: 'tcp' },
  ])
})

test('the page host ranks above the server list, with no duplicate when it is in it', () => {
  const c = hostCandidates({ pageHost: '192.168.2.51', pagePort: 443, extras: extras({ serverHosts: ['171.78.153.53', '192.168.2.51'] }) })
  assert.deepEqual(c.map((x) => `${x.proto}:${x.ip}`), [
    'udp:192.168.2.51', 'tcp:192.168.2.51', 'udp:171.78.153.53', 'tcp:171.78.153.53',
  ])
})

test('server entries that are not IPs, or loopback, add nothing', () => {
  const c = hostCandidates({ pageHost: null, pagePort: 443, extras: extras({ serverHosts: ['nvr.example.com', 'localhost', '127.0.0.1', ''] }) })
  assert.deepEqual(c, [])
})

test('candidate lines are well-formed, UDP above TCP, each one lower than the last', () => {
  const lines = candidateLines(hostCandidates({ pageHost: '10.0.0.5', pagePort: 443, extras: extras({ singlePortWebrtc: true }) }))
  assert.equal(lines.length, 3)
  assert.match(lines[0], /^candidate:onvr1 1 udp 2130706431 10\.0\.0\.5 8189 typ host$/)
  assert.match(lines[1], /^candidate:onvr2 1 tcp \d+ 10\.0\.0\.5 8189 typ host tcptype passive$/)
  assert.match(lines[2], /^candidate:onvr3 1 tcp \d+ 10\.0\.0\.5 443 typ host tcptype passive$/)
  const prio = (l) => Number(l.split(' ')[3])
  assert.ok(prio(lines[0]) > prio(lines[1]) && prio(lines[1]) > prio(lines[2]))
})

test('pagePortOf reads the explicit port and falls back to the scheme default', () => {
  assert.equal(pagePortOf({ port: '13443', protocol: 'https:' }), 13443)
  assert.equal(pagePortOf({ port: '', protocol: 'https:' }), 443)
  assert.equal(pagePortOf({ port: '', protocol: 'http:' }), 80)
})

test('parseExtras tolerates an older core that sends none of it', () => {
  assert.deepEqual(parseExtras({ iceServers: [] }), extras())
  assert.deepEqual(parseExtras({ icePort: 18189, publicIcePort: 70000, singlePortWebrtc: 'yes', serverHosts: ['a', 1] }),
    extras({ icePort: 18189, publicIcePort: null, singlePortWebrtc: false, serverHosts: ['a'] }))
})

// ---- SDP insertion -------------------------------------------------------

const ANSWER = [
  'v=0', 'o=- 1 1 IN IP4 0.0.0.0', 's=-', 't=0 0', 'a=group:BUNDLE 0 1',
  'm=video 9 UDP/TLS/RTP/SAVPF 96', 'c=IN IP4 0.0.0.0', 'a=mid:0', 'a=ice-ufrag:abc', 'a=ice-pwd:def',
  'a=candidate:1 1 udp 2130706431 172.28.0.5 8189 typ host', 'a=end-of-candidates',
  'm=audio 9 UDP/TLS/RTP/SAVPF 111', 'c=IN IP4 0.0.0.0', 'a=mid:1',
].join('\r\n') + '\r\n'

test('candidates go into the first m-section, before end-of-candidates, keeping CRLF', () => {
  const out = insertCandidates(ANSWER, ['candidate:onvr1 1 udp 2130706430 192.168.2.51 8189 typ host'])
  const rows = out.split('\r\n')
  const i = rows.indexOf('a=candidate:onvr1 1 udp 2130706430 192.168.2.51 8189 typ host')
  assert.ok(i > rows.indexOf('a=ice-pwd:def'))
  assert.equal(rows[i + 1], 'a=end-of-candidates')
  assert.ok(i < rows.findIndex((r) => r.startsWith('m=audio')))
  assert.ok(out.endsWith('\r\n'))
  assert.ok(!out.includes('\n\n'))
})

test('without an end-of-candidates marker they go at the end of the first section', () => {
  const sdp = ANSWER.replace('a=end-of-candidates\r\n', '')
  const rows = insertCandidates(sdp, ['candidate:x 1 tcp 1 10.0.0.1 443 typ host tcptype passive']).split('\r\n')
  const i = rows.indexOf('a=candidate:x 1 tcp 1 10.0.0.1 443 typ host tcptype passive')
  assert.equal(rows[i + 1], 'm=audio 9 UDP/TLS/RTP/SAVPF 111')
})

test('nothing to insert, or no media section, leaves the SDP untouched', () => {
  assert.equal(insertCandidates(ANSWER, []), ANSWER)
  assert.equal(insertCandidates('v=0\r\n', ['candidate:x 1 udp 1 1.2.3.4 1 typ host']), 'v=0\r\n')
})

// ---- decisions -----------------------------------------------------------

test('the frame watchdog trips only when the count stands still long enough', () => {
  const stalled = makeStallTracker(8000)
  assert.equal(stalled(0, 0), false, 'first sample only records')
  assert.equal(stalled(0, 3000), false)
  assert.equal(stalled(0, 7999), false)
  assert.equal(stalled(0, 8000), true, 'connected and nothing ever arrived')
  const live = makeStallTracker(8000)
  live(10, 0)
  assert.equal(live(40, 3000), false)
  assert.equal(live(70, 6000), false)
  assert.equal(live(70, 9000), false, 'three seconds still is not a stall')
  assert.equal(live(70, 14000), true, 'eight seconds still is')
  assert.equal(live(71, 15000), false, 'one new frame resets it')
})

test('before the first frame, arriving packets wait for a slow keyframe', () => {
  // A camera with a 15 s I-frame interval: bytes flow, nothing decodes yet.
  const waiting = makeStallTracker(8000, 30000)
  assert.equal(waiting(0, 0, 0), false)
  assert.equal(waiting(0, 3000, 40_000), false)
  assert.equal(waiting(0, 9000, 120_000), false, 'not a stall at 8 s while bytes arrive')
  assert.equal(waiting(0, 15000, 200_000), false)
  assert.equal(waiting(25, 18000, 260_000), false, 'the keyframe came')
  assert.equal(waiting(25, 27000, 260_000), true, 'after the first frame the 8 s rule is back')

  const never = makeStallTracker(8000, 30000)
  never(0, 0, 0)
  for (let t = 3000; t < 30000; t += 3000) assert.equal(never(0, t, t * 10), false)
  assert.equal(never(0, 30000, 300_000), true, 'no keyframe in 30 s gives up')

  const silent = makeStallTracker(8000, 30000)
  silent(0, 0, 0)
  assert.equal(silent(0, 3000, 0), false)
  assert.equal(silent(0, 8000, 0), true, 'no bytes at all is still a stall at 8 s')

  const dried = makeStallTracker(8000, 30000)
  dried(0, 0, 0)
  dried(0, 3000, 5000)
  assert.equal(dried(0, 9000, 5000), false, 'bytes stopped 6 s ago')
  assert.equal(dried(0, 11000, 5000), true, 'bytes stopped 8 s ago')
})

test('an adopted connection counts frames from adoption and waits for a keyframe like a new one', () => {
  // Parked with 500 frames decoded; the browser stopped decoding while it
  // was parked, so nothing new comes until the camera's next keyframe.
  const adopted = makeStallTracker(8000, 30000, true)
  assert.equal(adopted(500, 0, 1000), false)
  assert.equal(adopted(500, 9000, 50_000), false)   // bytes arrive: waiting, not stalled
  assert.equal(adopted(500, 29_000, 90_000), false)
  assert.equal(adopted(500, 30_000, 95_000), true)  // first-frame patience runs out
  // Without `relative`, the same samples trip the plain 8 s rule.
  const plain = makeStallTracker(8000, 30000)
  assert.equal(plain(500, 0, 1000), false)
  assert.equal(plain(500, 9000, 50_000), true)
  // Decoding carries on (Chromium): plain frame counting from there.
  const flowing = makeStallTracker(8000, 30000, true)
  assert.equal(flowing(500, 0, 1000), false)
  assert.equal(flowing(530, 3000, 9000), false)
  assert.equal(flowing(530, 11_100, 9000), true)
})

test('no DELETE for a never-connected session MediaMTX has already dropped', () => {
  assert.equal(shouldDeleteSession(true, MEDIAMTX_HANDSHAKE_MS * 5), true)
  assert.equal(shouldDeleteSession(false, 2000), true)
  assert.equal(shouldDeleteSession(false, MEDIAMTX_HANDSHAKE_MS), false)
})

// ---- memory --------------------------------------------------------------

const A = '/webrtc/cam-2/whep'
const B = '/webrtc/cam-6/whep'

test('the memory key is the WHEP path, without host or token', () => {
  assert.equal(transportKey('https://vms.example.org/webrtc/cam-2/whep?jwt=abc'), A)
  assert.equal(transportKey('/webrtc/cam-2/whep?jwt=def'), A)
  assert.equal(transportKey(null), '')
})

test('a fresh session starts on WebRTC; after a fallback that path starts on HLS', () => {
  const s = new MemStorage()
  const now = 1_000_000
  assert.deepEqual(initialTransport('webrtc', true, s, now, A), { start: 'webrtc', probing: false, fallenBack: false })
  rememberHls(s, A, 'ice-timeout', now)
  assert.deepEqual(initialTransport('webrtc', true, s, now + 1000, A), { start: 'hls', probing: false, fallenBack: true })
  assert.equal(readMemory(s).paths[A].reason, 'ice-timeout')
})

test('another path connecting by luck does not reset a path that fell back', () => {
  // The vms case: the webcam connects over WebRTC by NAT hole punching, the
  // classroom camera never does. The classroom tile must not wait out ICE
  // again on the next visit.
  const s = new MemStorage()
  rememberHls(s, A, 'ice-timeout', 1_000_000)
  clearMemory(s, B)
  assert.deepEqual(initialTransport('webrtc', true, s, 1_000_100, A), { start: 'hls', probing: false, fallenBack: true })
  clearMemory(s, A)
  assert.equal(readMemory(s).paths[A], undefined)
})

test('a path with no record starts on HLS and probes at once while the site has fallen back', () => {
  const s = new MemStorage()
  const t0 = 1_000_000
  rememberHls(s, A, 'ice-timeout', t0)
  assert.deepEqual(initialTransport('webrtc', true, s, t0 + 10, B), { start: 'hls', probing: true, fallenBack: true })
  // Its probe is recorded: a second tile of the same path does not run another.
  assert.deepEqual(initialTransport('webrtc', true, s, t0 + 20, B), { start: 'hls', probing: false, fallenBack: true })
  // The hint expires with the probe interval.
  assert.deepEqual(initialTransport('webrtc', true, s, t0 + PROBE_INTERVAL_MS, '/webrtc/cam-9/whep'), { start: 'webrtc', probing: false, fallenBack: false })
})

test('one tile per path probes WebRTC again after the interval, from HLS', () => {
  const s = new MemStorage()
  const t0 = 1_000_000
  rememberHls(s, A, 'ice-failed', t0)
  const later = t0 + PROBE_INTERVAL_MS
  // The probing tile starts on HLS too: a picture at once, the probe runs
  // in the background, never a black tile waiting out ICE.
  assert.deepEqual(initialTransport('webrtc', true, s, later, A), { start: 'hls', probing: true, fallenBack: true })
  assert.deepEqual(initialTransport('webrtc', true, s, later + 10, A), { start: 'hls', probing: false, fallenBack: true })
})

test('a fallback after WebRTC had worked probes again after BLIP_PROBE_MS, not the full interval', () => {
  const s = new MemStorage()
  const t0 = 1_000_000
  rememberHls(s, A, 'ice-timeout', t0, BLIP_PROBE_MS)
  assert.equal(initialTransport('webrtc', true, s, t0 + BLIP_PROBE_MS - 1, A).probing, false)
  assert.equal(initialTransport('webrtc', true, s, t0 + BLIP_PROBE_MS, A).probing, true)
})

test('a plain fallback never pushes an earlier, sooner probe back', () => {
  const s = new MemStorage()
  rememberHls(s, A, 'ice-timeout', 1_000_000, BLIP_PROBE_MS)
  const soon = readMemory(s).paths[A].probedAt
  rememberHls(s, A, 'ice-timeout', 1_000_500)
  assert.equal(readMemory(s).paths[A].probedAt, soon)
})

test('where WebRTC mostly connects, a fallback is a busy server: new tiles still start on WebRTC (#1373)', () => {
  const s = new MemStorage()
  const t0 = 1_000_000
  noteWebRtcConnected(s, '/webrtc/cam-7-sub/whep', t0)
  noteWebRtcConnected(s, '/webrtc/cam-8-sub/whep', t0 + 10)
  rememberHls(s, A, 'ice-timeout', t0 + 20)
  assert.equal(webRtcMostlyWorks(readMemory(s), t0 + 30), true)
  assert.deepEqual(initialTransport('webrtc', true, s, t0 + 30, B), { start: 'webrtc', probing: false, fallenBack: false })
  // The tile that timed out tries WebRTC again soon, not in fifteen minutes.
  assert.equal(initialTransport('webrtc', true, s, t0 + 20 + BLIP_PROBE_MS, A).probing, true)
})

test('where WebRTC gets through only now and then, the site hint still applies', () => {
  const s = new MemStorage()
  const t0 = 1_000_000
  noteWebRtcConnected(s, '/webrtc/cam-7/whep', t0)
  rememberHls(s, A, 'ice-timeout', t0 + 10)
  rememberHls(s, '/webrtc/cam-9/whep', 'ice-timeout', t0 + 20)
  assert.equal(webRtcMostlyWorks(readMemory(s), t0 + 30), false)
  assert.deepEqual(initialTransport('webrtc', true, s, t0 + 30, B), { start: 'hls', probing: true, fallenBack: true })
  // A path that fell back with failures in the majority waits the full interval.
  assert.equal(initialTransport('webrtc', true, s, t0 + 20 + BLIP_PROBE_MS, '/webrtc/cam-9/whep').probing, false)
})

test('successes older than the probe interval do not count', () => {
  const s = new MemStorage()
  const t0 = 1_000_000
  noteWebRtcConnected(s, B, t0)
  rememberHls(s, A, 'ice-timeout', t0 + PROBE_INTERVAL_MS)
  assert.equal(webRtcMostlyWorks(readMemory(s), t0 + PROBE_INTERVAL_MS + 1), false)
})

test('a connection forgets its own path\'s fallback, like clearMemory', () => {
  const s = new MemStorage()
  rememberHls(s, A, 'ice-timeout', 1_000_000)
  noteWebRtcConnected(s, A, 1_000_100)
  assert.equal(readMemory(s).paths[A], undefined)
})

test('coming back online forces a probe for every path and drops the site hint', () => {
  const s = new MemStorage()
  rememberHls(s, A, 'ice-timeout', 5000)
  forgetProbe(s)
  assert.equal(initialTransport('webrtc', true, s, 6000, A).probing, true)
  assert.deepEqual(initialTransport('webrtc', true, s, 6000, B), { start: 'webrtc', probing: false, fallenBack: false })
  clearMemory(s, A)
  assert.equal(readMemory(s), null)
})

test('a manual HLS preference, or no HLS URL, bypasses the memory', () => {
  const s = new MemStorage()
  rememberHls(s, A, 'x', 1)
  assert.deepEqual(initialTransport('hls', true, s, 2, A), { start: 'hls', probing: false, fallenBack: false })
  assert.deepEqual(initialTransport('webrtc', false, s, 2, A), { start: 'webrtc', probing: false, fallenBack: false })
})

test('corrupt, missing or old-format storage is treated as no memory', () => {
  const s = new MemStorage()
  s.setItem('opennvr.live.transport', '{nope')
  assert.equal(readMemory(s), null)
  s.setItem('opennvr.live.transport', JSON.stringify({ mode: 'hls', reason: 'x', at: 1, probedAt: 1 }))
  assert.equal(readMemory(s), null)
  assert.equal(readMemory(null), null)
  assert.doesNotThrow(() => rememberHls(null, A, 'x', 1))
})

// ---- no hardcoded ICE servers anywhere in the app ----------------------------

test('no STUN or TURN host is hardcoded in app/src (ICE servers come from Settings only)', () => {
  const root = new URL('../src', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')
  const offenders = []
  const walk = (dir) => {
    for (const name of readdirSync(dir)) {
      const p = join(dir, name)
      if (statSync(p).isDirectory()) walk(p)
      else if (/\.(ts|tsx)$/.test(name)) {
        // Placeholders on RFC 2606 example domains are fine; a real server is not.
        const hits = readFileSync(p, 'utf8').match(/\b(?:stun|turns?):[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?::\d+)?\b/g) || []
        if (hits.some((h) => !/\.example(?:\.(?:org|com|net))?(?::\d+)?$/.test(h.replace(/^(?:stun|turns?):/, '')))) offenders.push(p)
      }
    }
  }
  walk(root)
  assert.deepEqual(offenders, [])
})

test('a WHEP refusal for codecs is told apart from an expired token (#1084)', () => {
  // What MediaMTX answers a browser without the camera's codec for WebRTC.
  assert.equal(isCodecRefusal(400, '{"error":"codecs not supported by client"}'), true)
  assert.equal(isCodecRefusal(400, 'Codec not supported'), true)
  // An expired stream token is also a 400: that one still means "new token".
  assert.equal(isCodecRefusal(400, '{"error":"token is expired"}'), false)
  assert.equal(isCodecRefusal(400, ''), false)
  assert.equal(isCodecRefusal(400, null), false)
  // Only a 400 is a codec refusal.
  assert.equal(isCodecRefusal(401, '{"error":"codecs not supported by client"}'), false)
  assert.equal(isCodecRefusal(500, 'codecs not supported'), false)
})

test('live HLS plays in hls.js wherever it runs, natively only where it cannot (#1332)', () => {
  // Chrome and Edge report native HLS too: hls.js must still win, since the
  // native player never renews its token and draws the browser's sign-in box.
  assert.equal(hlsEngine(true, true), 'hls.js')
  assert.equal(hlsEngine(true, false), 'hls.js')
  assert.equal(hlsEngine(false, true), 'native')
  assert.equal(hlsEngine(false, false), null)
})
