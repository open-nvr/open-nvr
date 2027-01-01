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

import {
  forwardRef,
  useRef,
  useEffect,
  useState,
  useImperativeHandle,
  useCallback,
  useMemo,
  useLayoutEffect,
} from 'react'
import { apiService } from '../../lib/apiService'
import type Hls from 'hls.js'
import { loadHls } from '../../lib/loadHls'
import { resolveWhepSessionUrl } from '../../lib/streamUrl'
import {
  DEFAULT_EXTRAS,
  GATHER_WAIT_MS,
  ICE_GIVE_UP_MS,
  BLIP_PROBE_MS,
  CODEC_REFUSED,
  PROBE_INTERVAL_MS,
  RETURN_PROBE_DELAY_MS,
  SLOW_RETRY_MS,
  STALL_AFTER_MS,
  STALL_CHECK_MS,
  WEBRTC_BACK_EVENT,
  addressBarHost,
  candidateLines,
  clearMemory,
  noteWebRtcConnected,
  forgetProbe,
  hostCandidates,
  initialTransport,
  insertCandidates,
  isCodecRefusal,
  makeStallTracker,
  pagePortOf,
  parseExtras,
  rememberHls,
  shouldDeleteSession,
  transportKey,
  hlsEngine,
  type RtcExtras,
} from '../../lib/liveTransport'
import { displayAspect, isStretched, snapshotSize } from '../../lib/aspect'
import type { AspectOverride } from '../../lib/aspect'
import { useVideoSize } from '../../hooks/useVideoAspect'
import { VideoControls } from './VideoControls'
import { DetectionOverlay } from './DetectionOverlay'
import { useDigitalZoom } from '../../hooks/useDigitalZoom'
import { ZoomBadge } from '../ZoomBadge'
import { AlertCircle } from 'lucide-react'
import { useTranslation, type Translate } from '../../i18n'
import { LAST_FRAME_EVERY_MS, keepFrame, lastFrameOf } from '../../lib/lastFrame'
import { adopt as adoptParked, canAdopt, park, parkKey } from '../../lib/liveStreams'
import { takeTurn } from '../../lib/switchSlots'

export type VideoPlayerMode = 'live' | 'playback'
export type StreamType = 'webrtc' | 'hls' | 'mp4'

/** Where the session remembers, per stream path, that WebRTC could not
 *  connect from this network (lib/liveTransport). Per origin, so the LAN address and the
 *  public one keep separate answers. Unavailable storage just means the
 *  tiles forget between mounts. */
function transportMemory(): Storage | null {
  try {
    return typeof window !== 'undefined' ? window.sessionStorage : null
  } catch {
    return null
  }
}

/** Wait for the browser's own ICE candidates, so the offer carries them:
 *  MediaMTX takes candidates in the offer only (no trickle), and without
 *  them it can never send a check back to the viewer. */
function waitForIceGathering(pc: RTCPeerConnection, timeoutMs: number): Promise<void> {
  if (pc.iceGatheringState === 'complete') return Promise.resolve()
  return new Promise((resolve) => {
    const done = () => {
      pc.removeEventListener('icegatheringstatechange', check)
      window.clearTimeout(timer)
      resolve()
    }
    const check = () => {
      if (pc.iceGatheringState === 'complete') done()
    }
    const timer = window.setTimeout(done, timeoutMs)
    pc.addEventListener('icegatheringstatechange', check)
  })
}

// A network change is the one event that makes an earlier "WebRTC can't
// connect from here" answer stale: the next tile to mount probes again.
let onlineHookInstalled = false
function installOnlineHook() {
  if (onlineHookInstalled || typeof window === 'undefined') return
  onlineHookInstalled = true
  window.addEventListener('online', () => forgetProbe(transportMemory()))
}

export interface VideoPlayerProps {
  /** Mode: 'live' for live streaming, 'playback' for recorded videos */
  mode: VideoPlayerMode
  /** WebRTC WHEP URL (live mode) */
  whepUrl?: string
  /** HLS URL (live mode) */
  hlsUrl?: string
  /** MP4 URL (playback mode - direct MediaMTX URL) */
  mp4Url?: string
  /** HLS VOD URL (playback mode - backend-generated manifest) */
  hlsPlaybackUrl?: string
  /** MediaMTX JWT token for stream authentication */
  mediamtxToken?: string
  /** Preferred stream type for live mode */
  preferredStreamType?: 'webrtc' | 'hls'
  /** Preferred playback type for playback mode */
  preferredPlaybackType?: 'hls' | 'mp4'
  /** Camera/stream name overlay */
  title?: string
  /** Auto play on load */
  autoPlay?: boolean
  /** Start muted */
  muted?: boolean
  /** CSS class */
  className?: string
  /** Callback when snapshot is taken */
  onSnapshot?: (dataUrl: string) => void
  /** Callback on error */
  onError?: (error: string) => void
  /** Live mode: a stream request was rejected as unauthorized — the
      mediamtxToken has expired. The parent owns the token, so it must
      refetch stream URLs; the changed token prop re-runs setup here. */
  onAuthExpired?: () => void
  /** Callback when HLS playback fails (to trigger fallback) */
  onHlsPlaybackError?: () => void
  /** Present only when the camera supports PTZ; toggles the PTZ pad */
  onTogglePtz?: () => void
  ptzActive?: boolean
  /** Extra overlay rendered inside the player (e.g. the PTZ pad) — kept
      inside so it stays visible when the player element goes fullscreen */
  overlay?: React.ReactNode
  /** Operator's per-camera display-aspect override ('auto' | 'native' | 'W:H').
      Absent or 'auto' runs the detection in lib/aspect.ts (issue #354). */
  displayAspectOverride?: AspectOverride | null
  /** Core camera id — needed to subscribe this tile to its live tracks. */
  cameraId?: number | null
  /** The viewer may not hear this camera (camera audio is off, or they do
      not hold "Listen to camera audio"): the video stays muted and the
      mute/volume controls are hidden. The picture is unaffected. */
  noAudio?: boolean
  /** Draw Tier-0 bounding boxes with label + score over the video.
      Live mode only; costs nothing when false (no canvas, no socket). */
  showDetections?: boolean
  /** Which view this player is in ('live', 'dashboard', 'tour', 'peek',
   *  'app:<id>'): each keeps its own choice of overlay layers per camera
   *  (lib/overlayLayerStore). Default 'live'. */
  overlayScope?: string
  /** 'full' (default) draws the title, LIVE badge and control bar and binds
      keyboard shortcuts. 'none' is a bare feed for glance surfaces such as
      the dashboard wall: the caller draws its own labels, and with several
      players on one page a shortcut bound to the page body would toggle
      every one of them at once. 'controls' keeps the control bar and the
      shortcuts but, like 'none', leaves the title and state badges to the
      caller and uses the compact loading and error states — a wall of
      tiles that labels its own feeds. */
  chrome?: 'full' | 'controls' | 'none'
  /** Crop the picture to fill the whole player instead of letterboxing it
      (a tour wall's "Fill"). Off by default: every other surface keeps the
      stream's own shape. */
  cover?: boolean
  /** Shown instead of "No signal" while the path has no stream — e.g. a
      webcam that is still starting, or a browser webcam nobody is
      publishing. The player keeps retrying either way. */
  offlineLabel?: string
  /** Live: when this tile leaves the screen, keep its WebRTC connection
      warm for a short while (lib/liveStreams) so the next tile for the same
      stream picks it up at once. For surfaces people move away from and
      back to (Live View, the dashboard wall, peek); not for a tour, whose
      pages would keep each other connected. A function is asked at the
      moment the tile leaves: a tour says yes only when the whole tour is
      closing, never on a page flip. */
  keepWarm?: boolean | (() => boolean)
  /** The camera's stream version: a warm connection made before the camera
      changed is never picked up. */
  warmKey?: string | number | null
  /** Live: told when the viewer starts or stops looking at this one tile
      (it is fullscreen, zoomed in, or unmuted), so a wall that plays small
      tiles from the substream can give this one the main stream. */
  onAttention?: (attention: boolean) => void
}

/** A switch between two streams of one camera waits this long for the new
 *  one's first picture before it goes over on packets alone (some cameras
 *  send a keyframe only every ten seconds). */
const SWITCH_PICTURE_WAIT_MS = 8_000
/** The switch itself, when no spinner is drawn, takes far less than this. */
const SWITCH_QUIET_MS = 1_500

/** An on-screen live tile in a hidden tab stops streaming after this long
 *  and starts again when the tab is shown. */
export const HIDDEN_CLOSE_MS = 2 * 60 * 1000

// The player's failure messages are also codes: they reach `onError`, and
// callers compare them ('Camera offline'). So they stay as written where
// they are raised, and are translated here, where one is shown.
const ERROR_TEXT_KEYS: Record<string, string> = {
  "This browser can't play this camera's video in real time (codec not supported)": 'videoPlayer.codecNotSupported',
  'WebRTC connection failed': 'videoPlayer.webrtcFailed',
  'WebRTC connection timed out': 'videoPlayer.webrtcTimedOut',
  'No video frames': 'videoPlayer.noVideoFrames',
  'WebRTC connection lost': 'videoPlayer.webrtcLost',
  'Camera offline': 'videoPlayer.cameraOffline',
  'WebRTC setup failed': 'videoPlayer.webrtcSetupFailed',
  'HLS not supported': 'videoPlayer.hlsNotSupported',
  'Video error': 'videoPlayer.videoError',
}
const ERROR_TEXT_PATTERNS: Array<[RegExp, string]> = [
  [/^WHEP connection failed: (.*)$/, 'videoPlayer.whepFailed'],
  [/^HLS Error: (.*)$/, 'videoPlayer.hlsError'],
  [/^HLS Playback Error: (.*)$/, 'videoPlayer.hlsPlaybackError'],
]

/** A failure message in the user's language; one the browser wrote is shown as it is. */
function errorText(message: string, t: Translate): string {
  const key = ERROR_TEXT_KEYS[message]
  if (key) return t(key)
  for (const [pattern, patternKey] of ERROR_TEXT_PATTERNS) {
    const m = pattern.exec(message)
    if (m) return t(patternKey, { detail: m[1] })
  }
  return message
}

export interface VideoPlayerHandle {
  play: () => Promise<void>
  pause: () => void
  snapshot: () => string | null
  requestFullscreen: () => void
  getVideoElement: () => HTMLVideoElement | null
  switchStreamType: (type: 'webrtc' | 'hls') => void
}

export const VideoPlayer = forwardRef<VideoPlayerHandle, VideoPlayerProps>(
  function VideoPlayer(
    {
      mode,
      whepUrl: wantedWhepUrl,
      hlsUrl,
      mp4Url,
      hlsPlaybackUrl,
      mediamtxToken,
      preferredStreamType = 'webrtc',
      preferredPlaybackType = 'hls',
      title,
      autoPlay = true,
      muted = true,
      className = '',
      onSnapshot,
      onError,
      onAuthExpired,
      onHlsPlaybackError,
      onTogglePtz,
      ptzActive = false,
      overlay,
      displayAspectOverride,
      cameraId = null,
      noAudio = false,
      showDetections = false,
      overlayScope,
      chrome = 'full',
      cover = false,
      offlineLabel,
      keepWarm = false,
      warmKey = null,
      onAttention,
    },
    ref
  ) {
    const { t } = useTranslation()
    const containerRef = useRef<HTMLDivElement>(null)
    const videoRef = useRef<HTMLVideoElement>(null)
    // Digital zoom (Ctrl + scroll, drag to pan) on the feed box.
    const zoom = useDigitalZoom()
    const hlsInstanceRef = useRef<Hls | null>(null)
    const pcRef = useRef<RTCPeerConnection | null>(null)
    const whepResourceRef = useRef<string | null>(null)

    // The stream this tile plays. A new `whepUrl` for a tile that is playing
    // (main stream <-> substream) is connected in the background first; this
    // follows once it has a picture (the switch effect below).
    const [whepUrl, setWhepUrl] = useState(wantedWhepUrl)
    // The newest token, for every request. `tokenInUse` is what rebuilds the
    // connection: it stays put while WebRTC plays, because an open session
    // does not need the new token and must not be dropped for it.
    const tokenRef = useRef(mediamtxToken)
    tokenRef.current = mediamtxToken
    const [tokenInUse, setTokenInUse] = useState(mediamtxToken)
    // A switch is going over now: the last frame stands in, no spinner.
    const [switching, setSwitching] = useState(false)

    // Live tiles climb a ladder (lib/liveTransport): WebRTC first, HLS when
    // it cannot connect. The session remembers a fallback so later tiles
    // start on HLS at once, and one tile per interval probes WebRTC again.
    // Decided once, at mount: the memory must not re-route a playing tile.
    // The memory is kept per stream path: one camera connecting by luck
    // says nothing about the next one.
    const memoryKey = transportKey(whepUrl)
    // The warm-connection key (lib/liveStreams): stream path + camera version.
    const warmId = parkKey(whepUrl, warmKey)
    const [initial] = useState(() => {
      if (mode === 'playback') return { start: 'webrtc' as const, probing: false, fallenBack: false }
      installOnlineHook()
      // A warm connection for this very stream is waiting: take it, whatever
      // the memory says (it is proof that WebRTC works from here).
      if (preferredStreamType === 'webrtc' && canAdopt(warmId)) {
        return { start: 'webrtc' as const, probing: false, fallenBack: false }
      }
      return initialTransport(preferredStreamType, !!hlsUrl && !!whepUrl, transportMemory(), Date.now(), memoryKey)
    })
    // Identifies this tile's own WEBRTC_BACK_EVENT so it does not answer it.
    const tileIdRef = useRef<object>({})
    // Determine initial stream type based on mode and available URLs
    const getInitialStreamType = (): StreamType => {
      if (mode === 'playback') {
        // Prefer HLS for playback if available, fallback to MP4
        if (hlsPlaybackUrl && preferredPlaybackType === 'hls') return 'hls'
        return 'mp4'
      }
      return initial.start
    }

    const [streamType, setStreamType] = useState<StreamType>(getInitialStreamType())
    // True while this tile plays HLS because WebRTC could not connect (as
    // opposed to the caller or the viewer asking for HLS). Drives the badge.
    const [autoHls, setAutoHls] = useState(initial.fallenBack)
    // When this tile's next WebRTC probe is due, once it is on HLS by
    // fallback: at once for the tile the session picked to probe (it starts
    // on HLS and probes in the background) and right after WebRTC had worked
    // and then dropped, PROBE_INTERVAL_MS otherwise.
    const nextProbeInRef = useRef(initial.probing ? 0 : PROBE_INTERVAL_MS)
    // Set by a drop: if the probe at once fails, the next one comes after
    // BLIP_PROBE_MS rather than the full interval.
    const afterDropRef = useRef(false)
    // WebRTC reached `connected` at least once on this mount.
    const everConnectedRef = useRef(false)
    const [isPlaying, setIsPlaying] = useState(false)
    const [isMuted, setIsMuted] = useState(muted || noAudio)
    const [volume, setVolume] = useState(muted || noAudio ? 0 : 1)
    const noAudioRef = useRef(noAudio)
    noAudioRef.current = noAudio
    useEffect(() => {
      if (noAudio && videoRef.current) videoRef.current.muted = true
    }, [noAudio])
    const [currentTime, setCurrentTime] = useState(0)
    const [duration, setDuration] = useState(0)
    const [buffered, setBuffered] = useState(0)
    const [isFullscreen, setIsFullscreen] = useState(false)
    // This tile is the fullscreen element, not a page around it.
    const [ownFullscreen, setOwnFullscreen] = useState(false)
    const [isLoading, setIsLoading] = useState(true)
    const [error, setError] = useState<string | null>(null)
    const [showControls, setShowControls] = useState(true)
    const hideControlsTimeout = useRef<number | null>(null)
    // Bounded auto-reconnect (live mode). Covers stream drops the backend
    // can't push an event for (e.g. a network blip between this browser and
    // MediaMTX). Refs, not state, so the setup callbacks' event handlers can
    // use them without creating dependency cycles.
    const retryCountRef = useRef(0)
    const retryTimerRef = useRef<number | null>(null)
    const disconnectGraceRef = useRef<number | null>(null)
    const restartRef = useRef<() => void>(() => {})
    // Slow, unbounded poll while the WHEP path 404s (path missing
    // server-side, e.g. a MediaMTX restart raced the backend's
    // re-provisioning). Separate from the bounded fast-retry budget: the
    // offline overlay stays up while probe attempts run.
    const offlinePollTimerRef = useRef<number | null>(null)
    const offlinePollingRef = useRef(false)
    // Via a ref so the setup callbacks don't take the parent's callback
    // identity as a dependency — an unstable identity would tear down and
    // rebuild the stream on every parent render.
    const onAuthExpiredRef = useRef(onAuthExpired)
    onAuthExpiredRef.current = onAuthExpired
    const [isReconnecting, setIsReconnecting] = useState(false)
    // A frame of the current source has reached the screen. WebRTC's
    // ontrack fires before the first keyframe, so a live tile can be
    // "connected" for seconds with nothing to show; until this is true the
    // tile says "Connecting…" and the detection boxes stay hidden, so they
    // never float over a black picture and the two appear together.
    const [hasPicture, setHasPicture] = useState(false)
    const waitingForPicture = mode === 'live' && !hasPicture
    // Until the picture arrives, the camera's last frame in this tab
    // (lib/lastFrame) stands in for it under the spinner: a tile coming
    // back after a page change or a reconnect is never a black box.
    // A switch draws it before the old stream goes, so not one frame is black.
    const poster = waitingForPicture || switching ? lastFrameOf(cameraId) : undefined
    // For cleanup(), which keeps the frame before it tears the element down.
    const frameCameraRef = useRef<number | null>(null)
    frameCameraRef.current = mode === 'live' ? cameraId : null
    // The current WHEP attempt: when it was answered, whether ICE ever
    // reached `connected`, and the deadline after which the tile gives up on
    // WebRTC. A viewer's explicit stream choice (the player menu) switches
    // the automatic ladder off for this tile.
    const whepCreatedAtRef = useRef(0)
    const whepConnectedRef = useRef(false)
    const iceDeadlineRef = useRef<number | null>(null)
    const manualChoiceRef = useRef(false)
    const rtcExtrasRef = useRef<RtcExtras>(DEFAULT_EXTRAS)
    // The WebRTC frame watchdog (lib/liveTransport makeStallTracker) and the
    // probe a fallen-back tile runs to find its way back to WebRTC.
    const stallTimerRef = useRef<number | null>(null)
    const probeTimerRef = useRef<number | null>(null)
    const probePcRef = useRef<RTCPeerConnection | null>(null)
    const probeFinishRef = useRef<(() => void) | null>(null)
    const scheduleProbeRef = useRef<(ms: number) => void>(() => {})
    const giveUpRef = useRef<(reason: string) => void>(() => {})
    // Coded frame size of the incoming stream, read from the video metadata.
    // null until known (or after the source is torn down).
    const videoSize = useVideoSize(videoRef)
    // Title chip fades to half opacity after a few seconds so it stops
    // competing with the camera's burned-in OSD; tile hover restores it
    // purely via CSS (group-hover), so there are no re-renders on hover.
    const [titleDimmed, setTitleDimmed] = useState(false)
    useEffect(() => {
      const t = window.setTimeout(() => setTitleDimmed(true), 4000)
      return () => window.clearTimeout(t)
    }, [])

    const isLive = mode === 'live'

    // The aspect the picture is DISPLAYED at, which is not always the aspect it
    // is CODED at: a Dahua-family "1080N" stream is 960x1080 for a 16:9 scene
    // and declares no SAR to correct from. Every box below sizes off this —
    // never off videoWidth/videoHeight directly. See lib/aspect.ts.
    const videoAspect = useMemo(
      () => displayAspect(videoSize?.width, videoSize?.height, displayAspectOverride),
      [videoSize?.width, videoSize?.height, displayAspectOverride]
    )
    // True only when the two disagree, i.e. the frame has to be stretched
    // rather than letterboxed. Drives object-fit on the <video> below.
    const stretched = isStretched(videoSize?.width, videoSize?.height, videoAspect)

    /** JPEG of the current frame at the CORRECTED width. An anamorphic stream
        has to be un-squished in the export too, or the saved file looks nothing
        like the tile it was taken from; drawImage's explicit destination rect
        does the stretch. null when no frame is capturable — callers report why. */
    const captureSnapshot = useCallback((): string | null => {
      const el = videoRef.current
      if (!el || el.readyState < 2) return null
      const codedW = el.videoWidth || el.clientWidth
      const codedH = el.videoHeight || el.clientHeight
      if (!codedW || !codedH) return null
      const aspect = displayAspect(codedW, codedH, displayAspectOverride)
      const { width, height } = snapshotSize(codedW, codedH, aspect)
      const canvas = document.createElement('canvas')
      canvas.width = width
      canvas.height = height
      const ctx = canvas.getContext('2d')
      if (!ctx) return null
      try {
        ctx.drawImage(el, 0, 0, width, height)
      } catch {
        return null
      }
      return canvas.toDataURL('image/jpeg', 0.92)
    }, [displayAspectOverride])

    // Determine available stream types
    const availableStreamTypes: Array<'webrtc' | 'hls'> = []
    if (isLive) {
      if (whepUrl) availableStreamTypes.push('webrtc')
      if (hlsUrl) availableStreamTypes.push('hls')
    }

    // Expose methods via ref
    useImperativeHandle(
      ref,
      () => ({
        play: async () => {
          if (videoRef.current) await videoRef.current.play().catch(() => {})
        },
        pause: () => {
          if (videoRef.current) videoRef.current.pause()
        },
        snapshot: captureSnapshot,
        requestFullscreen: () => {
          if (containerRef.current) {
            const fn =
              (containerRef.current as any).requestFullscreen ||
              (containerRef.current as any).webkitRequestFullscreen ||
              (containerRef.current as any).msRequestFullscreen
            if (fn) fn.call(containerRef.current)
          }
        },
        getVideoElement: () => videoRef.current,
        switchStreamType: (type: 'webrtc' | 'hls') => {
          if (isLive) setStreamType(type)
        },
      }),
      [isLive, captureSnapshot]
    )

    // Cleanup function
    const cleanup = useCallback(() => {
      // The picture on screen now is the best stand-in for the next start.
      if (frameCameraRef.current != null) keepFrame(frameCameraRef.current, videoRef.current)

      // Clear any existing error state — except mid-offline-poll, where the
      // overlay must not flash off while a probe attempt tears down/rebuilds.
      if (!offlinePollingRef.current) setError(null)

      // Cancel pending auto-reconnect timers
      if (retryTimerRef.current) {
        clearTimeout(retryTimerRef.current)
        retryTimerRef.current = null
      }
      if (disconnectGraceRef.current) {
        clearTimeout(disconnectGraceRef.current)
        disconnectGraceRef.current = null
      }
      if (offlinePollTimerRef.current) {
        clearTimeout(offlinePollTimerRef.current)
        offlinePollTimerRef.current = null
      }
      if (iceDeadlineRef.current) {
        clearTimeout(iceDeadlineRef.current)
        iceDeadlineRef.current = null
      }
      if (stallTimerRef.current) {
        clearInterval(stallTimerRef.current)
        stallTimerRef.current = null
      }

      // Cleanup HLS
      if (hlsInstanceRef.current) {
        hlsInstanceRef.current.destroy()
        hlsInstanceRef.current = null
      }
      // Cleanup WebRTC
      if (pcRef.current) {
        // Detach the handler first: an intentional close must not look like a
        // connection drop and trigger an auto-retry.
        pcRef.current.onconnectionstatechange = null
        pcRef.current.getSenders().forEach((s) => {
          try {
            if (s.track) s.track.stop()
          } catch {}
        })
        pcRef.current.close()
        pcRef.current = null
      }
      // DELETE WHEP resource. Not for a session that never connected and
      // that MediaMTX has already timed out: that request can only 404.
      if (whepResourceRef.current) {
        if (shouldDeleteSession(whepConnectedRef.current, Date.now() - whepCreatedAtRef.current)) {
          fetch(whepResourceRef.current, { method: 'DELETE' }).catch(() => {})
        }
        whepResourceRef.current = null
      }
      whepConnectedRef.current = false
      whepCreatedAtRef.current = 0
      setHasPicture(false)
      // Clear video source completely and reset the element
      if (videoRef.current) {
        const el = videoRef.current
        el.pause()
        el.srcObject = null
        el.removeAttribute('src')
        // Clear any buffered data by loading empty
        el.load()
      }
    }, [])

    // Schedule a bounded, exponentially backed-off restart of the live
    // stream: 2s, 4s, 8s, 16s, 30s — then give up into the manual-retry
    // error overlay. Success paths reset the counter.
    const MAX_AUTO_RETRIES = 5
    const OFFLINE_POLL_INTERVAL_MS = 10000
    const scheduleAutoRetry = useCallback((failMessage: string) => {
      if (mode !== 'live') {
        setError(failMessage)
        setIsLoading(false)
        return
      }
      if (retryTimerRef.current) return // one pending retry at a time
      if (retryCountRef.current >= MAX_AUTO_RETRIES) {
        // The fast budget is spent: show the error, and keep trying on a
        // slow cadence for as long as the tile is on screen. A VPN that
        // takes two minutes to come back, a router reboot or a laptop lid
        // must not leave a tile parked on a Retry button, and a VPN route
        // change fires no browser `online` event to wake it.
        setIsReconnecting(false)
        setError(failMessage)
        setIsLoading(false)
        retryTimerRef.current = window.setTimeout(() => {
          retryTimerRef.current = null
          restartRef.current()
        }, SLOW_RETRY_MS)
        return
      }
      const delay = Math.min(2000 * 2 ** retryCountRef.current, 30000)
      retryCountRef.current += 1
      setIsReconnecting(true)
      setError(null)
      retryTimerRef.current = window.setTimeout(() => {
        retryTimerRef.current = null
        restartRef.current()
      }, delay)
    }, [mode])

    // The video-element error listener is bound once, on mount, so it reaches
    // the current scheduler through a ref instead of capturing the one that
    // existed at mount.
    const scheduleAutoRetryRef = useRef(scheduleAutoRetry)
    scheduleAutoRetryRef.current = scheduleAutoRetry

    // WebRTC could not connect from this network (ICE failed, or the
    // deadline passed), or a connection that worked was lost (ICE dropped,
    // or no frames). With an HLS URL and no explicit choice from the
    // viewer, the tile switches to HLS at once and the session remembers
    // it; the spinner (over the last frame) stays up throughout, never an
    // error. Otherwise the old bounded WebRTC retry applies.
    const giveUpWebRTC = useCallback((reason: string) => {
      if (mode === 'live' && hlsUrl && !manualChoiceRef.current) {
        if (everConnectedRef.current) {
          // It worked here minutes ago: a blip (Wi-Fi hand-over, VPN
          // re-key), not a network without WebRTC. HLS for now, and look
          // again soon rather than in fifteen minutes.
          rememberHls(transportMemory(), memoryKey, reason, Date.now(), BLIP_PROBE_MS)
          // Probe at once, in the background, while HLS starts: where
          // WebRTC normally works (a LAN) the tile is back on it in about a
          // second; where it only gets through by luck, HLS carries on.
          nextProbeInRef.current = 0
          afterDropRef.current = true
        } else {
          rememberHls(transportMemory(), memoryKey, reason, Date.now())
        }
        cleanup()
        setIsReconnecting(false)
        setAutoHls(true)
        setStreamType('hls')
        return
      }
      if (reason === 'codec') {
        // No HLS to fall back to, and retrying gets the same refusal.
        cleanup()
        setIsReconnecting(false)
        setIsLoading(false)
        setError("This browser can't play this camera's video in real time (codec not supported)") // i18n-ignore: code, translated by errorText
        onError?.('codec not supported by this browser')
        return
      }
      scheduleAutoRetry(
        reason === 'ice-failed' ? 'WebRTC connection failed' // i18n-ignore: code, translated by errorText
          : reason === 'ice-timeout' ? 'WebRTC connection timed out' // i18n-ignore
            : reason === 'no-frames' ? 'No video frames' // i18n-ignore
              : 'WebRTC connection lost', // i18n-ignore
      )
    }, [mode, hlsUrl, memoryKey, cleanup, scheduleAutoRetry, onError])
    giveUpRef.current = giveUpWebRTC

    // The RTCPeerConnection configuration. ICE servers come from Settings >
    // More Settings > WebRTC and from nowhere else (a fresh install lists one
    // public STUN server there; the admin can clear it). MediaMTX advertises
    // every address the server knows and the player adds the address-bar
    // host, so the browser needs no STUN server to reach the server; the
    // server-side use is core learning its public IP for viewers who open
    // the page by name from outside.
    const rtcConfig = useCallback(async (): Promise<RTCConfiguration> => {
      let iceServers: RTCIceServer[] = []
      let policy: RTCIceTransportPolicy | undefined
      let poolSize: number | undefined
      try {
        const { data } = await apiService.getWebRTCClientConfigShared()
        if (Array.isArray(data?.iceServers)) {
          iceServers = data.iceServers
        }
        if (data?.iceTransportPolicy) policy = data.iceTransportPolicy
        if (typeof data?.iceCandidatePoolSize === 'number') {
          poolSize = data.iceCandidatePoolSize
        }
        rtcExtrasRef.current = parseExtras(data)
      } catch {
        // keep the defaults
      }
      return {
        iceServers,
        ...(policy ? { iceTransportPolicy: policy } : {}),
        ...(poolSize !== undefined ? { iceCandidatePoolSize: poolSize } : {}),
      }
    }, [])

    // One WHEP exchange on `pc`: the offer with the browser's own candidates,
    // MediaMTX's answer with the address-bar host added (lib/liveTransport).
    // Resolves to the session URL for the DELETE, or null when `alive()`
    // says the caller gave up meanwhile (the session is then ended here).
    // Throws 'Camera offline' on 404; an auth failure asks the parent for a
    // fresh token before throwing. Used by the tile and by the probe below.
    const negotiateWhep = useCallback(
      async (
        pc: RTCPeerConnection, alive: () => boolean, url: string | undefined = whepUrl,
      ): Promise<{ resource: string | null } | null> => {
        if (!url) return null
        const offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        await waitForIceGathering(pc, GATHER_WAIT_MS)
        if (!alive()) return null

        const headers: Record<string, string> = { 'Content-Type': 'application/sdp' }
        if (tokenRef.current) {
          headers['Authorization'] = `Bearer ${tokenRef.current}`
        }
        const resp = await fetch(url, {
          method: 'POST',
          headers,
          body: pc.localDescription?.sdp || offer.sdp || '',
        })

        if (!(resp.status === 200 || resp.status === 201)) {
          // 404 means the stream/path doesn't exist or camera is not streaming
          if (resp.status === 404) {
            throw new Error('Camera offline') // i18n-ignore: code, compared by callers
          }
          // This browser can't receive the camera's codec over WebRTC: no
          // token or retry changes that, so say so and let the tile take
          // HLS (issue #1084). Before, this 400 was read as an expired
          // token and the tile reconnected for ever.
          if (resp.status === 400 && isCodecRefusal(400, await resp.text().catch(() => ''))) {
            throw new Error(CODEC_REFUSED)
          }
          // MediaMTX rejects an expired/invalid stream JWT with 400/401 on
          // the WHEP POST (observed: 400 for "token is expired"). Retrying
          // with the same token can never succeed, so ask the parent for a
          // fresh one — the changed token prop re-runs setup. The bounded
          // auto-retry still runs as a fallback for non-auth 400s.
          if (resp.status === 400 || resp.status === 401 || resp.status === 403) {
            onAuthExpiredRef.current?.()
          }
          throw new Error(`WHEP connection failed: ${resp.status}`) // i18n-ignore: code, translated by errorText
        }

        const resource = resolveWhepSessionUrl(resp.headers.get('Location'), url)
        // The address this page was opened on is proven reachable from
        // here, which is more than any configured list can say. Add it to
        // MediaMTX's answer as host candidates; ICE tries them alongside the
        // advertised ones and keeps the best.
        const extraLines = candidateLines(hostCandidates({
          pageHost: addressBarHost(window.location.hostname),
          pagePort: pagePortOf(window.location),
          extras: rtcExtrasRef.current,
        }))
        const answerSdp = insertCandidates(await resp.text(), extraLines)
        if (!alive()) {
          if (resource) fetch(resource, { method: 'DELETE' }).catch(() => {})
          return null
        }
        await pc.setRemoteDescription({ type: 'answer', sdp: answerSdp })
        return { resource }
      },
      // tokenInUse is not read here: a new one must rebuild a tile that is
      // not playing, which is how it recovers from an expired token.
      // eslint-disable-next-line react-hooks/exhaustive-deps
      [whepUrl, tokenInUse],
    )

    // The frame watchdog. ICE can report "connected" long after a route
    // change (consent checks still pass on the old path, or never fail over
    // TCP) while no media arrives; counting decoded frames is the truth.
    // Eight seconds without a new frame rebuilds the connection through the
    // ordinary retry path. Before the first frame, packets still arriving
    // mean a long keyframe interval, so that wait is longer (see
    // FIRST_FRAME_WAIT_MS). A hidden tab or a paused element decodes nothing
    // by design, so those checks are skipped.
    const startStallWatch = useCallback((pc: RTCPeerConnection, adopted = false) => {
      if (stallTimerRef.current) clearInterval(stallTimerRef.current)
      const stalled = makeStallTracker(STALL_AFTER_MS, undefined, adopted)
      stallTimerRef.current = window.setInterval(async () => {
        if (pcRef.current !== pc) {
          if (stallTimerRef.current) clearInterval(stallTimerRef.current)
          stallTimerRef.current = null
          return
        }
        if (document.visibilityState === 'hidden' || videoRef.current?.paused) return
        let frames = 0
        let bytes = 0
        try {
          const stats = await pc.getStats()
          stats.forEach((r: any) => {
            if (r.type === 'inbound-rtp' && (r.kind === 'video' || r.mediaType === 'video')) {
              frames += Number(r.framesDecoded ?? r.framesReceived ?? 0)
              bytes += Number(r.bytesReceived ?? 0)
            }
          })
        } catch {
          return
        }
        if (pcRef.current !== pc) return
        if (stalled(frames, Date.now(), bytes)) {
          if (stallTimerRef.current) clearInterval(stallTimerRef.current)
          stallTimerRef.current = null
          // Connected but no picture: the same as a lost connection.
          giveUpRef.current('no-frames')
        }
      }, STALL_CHECK_MS)
    }, [])

    // The tile's connection reached `connected` (or was adopted connected).
    const markConnected = useCallback((pc: RTCPeerConnection, adopted = false) => {
      setIsLoading(false)
      offlinePollingRef.current = false
      setError(null)
      setIsReconnecting(false)
      retryCountRef.current = 0
      whepConnectedRef.current = true
      everConnectedRef.current = true
      if (iceDeadlineRef.current) {
        clearTimeout(iceDeadlineRef.current)
        iceDeadlineRef.current = null
      }
      if (disconnectGraceRef.current) {
        clearTimeout(disconnectGraceRef.current)
        disconnectGraceRef.current = null
      }
      // WebRTC works from here for this path: forget its earlier
      // fallback so its new tiles start on it again, and count it.
      noteWebRtcConnected(transportMemory(), memoryKey, Date.now())
      setAutoHls(false)
      startStallWatch(pc, adopted)
      // Every other tile on HLS by fallback runs its own probe now: WebRTC
      // works from here at this moment (a port was just forwarded, the
      // network changed, a camera came online), so waiting out their
      // probe intervals would only keep them on HLS for nothing.
      window.dispatchEvent(new CustomEvent(WEBRTC_BACK_EVENT, { detail: tileIdRef.current }))
    }, [memoryKey, startStallWatch])

    // The tile's reaction to its connection's state, for a connection it
    // built and for one it adopted.
    const watchConnection = useCallback((pc: RTCPeerConnection) => {
      pc.onconnectionstatechange = () => {
        if (pc.connectionState === 'connected') {
          markConnected(pc)
        } else if (
          pc.connectionState === 'failed' ||
          pc.connectionState === 'closed'
        ) {
          if (whepConnectedRef.current) {
            // A drop after it had worked. Straight to HLS (the last frame
            // stays up), not another WebRTC attempt first: on a network that
            // only gets through by NAT hole punching that attempt usually
            // fails and costs ICE_GIVE_UP_MS of spinner. The probe looks for
            // WebRTC again after BLIP_PROBE_MS.
            giveUpRef.current('webrtc-lost')
          } else {
            giveUpRef.current('ice-failed')
          }
        } else if (pc.connectionState === 'disconnected') {
          // 'disconnected' can self-heal; give ICE a short grace period
          // before tearing down and reconnecting.
          if (!disconnectGraceRef.current) {
            disconnectGraceRef.current = window.setTimeout(() => {
              disconnectGraceRef.current = null
              if (pcRef.current === pc && pc.connectionState !== 'connected') {
                giveUpRef.current('webrtc-lost')
              }
            }, 5000)
          }
        }
      }
    }, [markConnected])

    // Setup WebRTC WHEP
    const setupWebRTC = useCallback(async () => {
      if (!whepUrl || !videoRef.current) return

      // A warm connection for this stream (lib/liveStreams): a tile that just
      // left, or this tile's own successful probe. No new session, no ICE.
      // Synchronous, before anything awaits, so the picture is back at once.
      const warm = adoptParked(warmId)
      if (warm) {
        pcRef.current = warm.pc
        whepResourceRef.current = warm.resource
        whepCreatedAtRef.current = Date.now()
        offlinePollingRef.current = false
        watchConnection(warm.pc)
        const el = videoRef.current
        el.srcObject = warm.stream
        el.play().catch(() => {})
        markConnected(warm.pc, true)
        return
      }

      if (!offlinePollingRef.current) {
        setIsLoading(true)
        setError(null)
      }

      try {
        const pc = new RTCPeerConnection(await rtcConfig())
        pcRef.current = pc

        pc.addTransceiver('video', { direction: 'recvonly' })
        pc.addTransceiver('audio', { direction: 'recvonly' })

        pc.ontrack = (ev) => {
          const [stream] = ev.streams
          if (videoRef.current && stream) {
            // Clear any existing error when we get a valid stream
            offlinePollingRef.current = false
            setError(null)
            videoRef.current.srcObject = stream
            videoRef.current.play().catch(() => {})
            setIsLoading(false)
          }
        }

        watchConnection(pc)

        const done = await negotiateWhep(pc, () => pcRef.current === pc)
        if (!done || pcRef.current !== pc) return // torn down meanwhile
        whepResourceRef.current = done.resource
        whepCreatedAtRef.current = Date.now()
        whepConnectedRef.current = false
        // The deadline: not connected by then means no candidate answers
        // from this network, so stop waiting and take the HLS rung.
        iceDeadlineRef.current = window.setTimeout(() => {
          iceDeadlineRef.current = null
          if (pcRef.current === pc && pc.connectionState !== 'connected') {
            giveUpRef.current('ice-timeout')
          }
        }, ICE_GIVE_UP_MS)
      } catch (e: any) {
        const msg = e?.message || 'WebRTC setup failed' // i18n-ignore: code, translated by errorText
        if (msg === CODEC_REFUSED) {
          // The HLS rung, remembered like an ICE failure; without an HLS
          // URL, a message that says why instead of an endless reconnect.
          offlinePollingRef.current = false
          giveUpRef.current('codec')
          return
        }
        onError?.(msg)
        if (msg === 'Camera offline') {
          // The path doesn't exist server-side — e.g. a MediaMTX restart and
          // this WHEP attempt raced the backend's re-provisioning. The
          // camera-status event remounts the player when the backend notices,
          // but an outage shorter than its offline debounce never emits one,
          // so also poll on a slow cadence until the path comes back.
          setError(msg)
          setIsLoading(false)
          offlinePollingRef.current = true
          if (!offlinePollTimerRef.current) {
            offlinePollTimerRef.current = window.setTimeout(() => {
              offlinePollTimerRef.current = null
              restartRef.current()
            }, OFFLINE_POLL_INTERVAL_MS)
          }
        } else {
          // Any non-404 failure leaves offline-poll mode for the bounded
          // fast-retry path.
          offlinePollingRef.current = false
          scheduleAutoRetry(msg)
        }
      }
    }, [whepUrl, warmId, onError, scheduleAutoRetry, rtcConfig, negotiateWhep, watchConnection, markConnected])

    // Setup HLS
    const setupHLS = useCallback(async () => {
      if (!hlsUrl || !videoRef.current) return
      setIsLoading(true)
      setError(null)

      const el = videoRef.current
      el.muted = isMuted || noAudioRef.current
      el.autoplay = autoPlay

      // Build HLS URL with JWT token as query parameter (MediaMTX requirement)
      // MediaMTX accepts JWT tokens via ?jwt=<token> query param
      const hlsUrlWithToken = mediamtxToken
        ? `${hlsUrl}${hlsUrl.includes('?') ? '&' : '?'}jwt=${mediamtxToken}`
        : hlsUrl

      // hls.js wherever it runs (lazy-loaded chunk), the browser's own HLS
      // only where it cannot: see hlsEngine (issue #1332).
      const Hls = await loadHls().catch(() => null)
      if (!videoRef.current) return // unmounted while the chunk loaded
      const engine = hlsEngine(!!Hls?.isSupported(), el.canPlayType('application/vnd.apple.mpegurl') !== '')
      if (Hls && engine === 'hls.js') {
        const hls = new Hls({
          enableWorker: true,
          // MediaMTX serves low-latency HLS (hlsVariant: lowLatency, 200 ms
          // parts); playing it as such is what brings a live tile from
          // several seconds behind to one or two. A live tile needs no
          // long back buffer: nobody scrubs it, and 90 s per tile adds up
          // on a wall.
          lowLatencyMode: true,
          backBufferLength: 10,
          maxBufferLength: 30,
          maxMaxBufferLength: 60,
          startLevel: -1,
          // Auto-recover from media errors
          fragLoadingMaxRetry: 3,
          manifestLoadingMaxRetry: 3,
          // MediaMTX authenticates every HLS request by its ?jwt= query and
          // propagates it from the playlist URL into the real segment and
          // part URLs, but not into every URL it writes (the low-latency
          // variant's GAP placeholders lack it). A request without the token
          // is answered 401 with a Basic challenge, which the browser turns
          // into its own sign-in box, so put the token on any URL that lacks
          // it. hls.js leaves the request to us once xhrSetup has opened it.
          xhrSetup: (xhr, url) => {
            if (!mediamtxToken) return
            const withToken = /[?&]jwt=/.test(url)
              ? url
              : `${url}${url.includes('?') ? '&' : '?'}jwt=${mediamtxToken}`
            xhr.open('GET', withToken, true)
            xhr.setRequestHeader('Authorization', `Bearer ${mediamtxToken}`)
          },
        })
        hlsInstanceRef.current = hls

        hls.loadSource(hlsUrlWithToken)
        hls.attachMedia(el)

        hls.on(Hls.Events.MANIFEST_PARSED, () => {
          setIsLoading(false)
          setError(null) // Clear any previous errors
          setIsReconnecting(false)
          retryCountRef.current = 0
          if (autoPlay) {
            el.play().catch(() => {
              el.muted = true
              el.play().catch(() => {})
            })
          }
        })

        hls.on(Hls.Events.FRAG_LOADED, () => {
          setError(null) // Clear error on successful fragment load
          setIsReconnecting(false)
          retryCountRef.current = 0
          if (el.paused && autoPlay) el.play().catch(() => {})
        })

        hls.on(Hls.Events.ERROR, (_event, data) => {
          console.warn('[HLS] Error:', data.type, data.details, data.fatal)
          if (data.fatal) {
            const msg = `HLS Error: ${data.details}` // i18n-ignore: code, translated by errorText
            setIsLoading(false)
            onError?.(msg)

            // Auto-recover from errors
            if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
              console.log('[HLS] Attempting media error recovery...')
              hls.recoverMediaError()
            } else if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {
              // An expired stream JWT surfaces here as a 400/401 on the
              // manifest/fragment request — same recovery as the WHEP path:
              // a fresh token from the parent, since retrying with the
              // stale one can never succeed.
              const code = data.response?.code
              if (code === 400 || code === 401 || code === 403) {
                onAuthExpiredRef.current?.()
              }
              // Full restart with backoff (a bare startLoad() retry keeps
              // failing while MediaMTX is briefly unreachable).
              console.log('[HLS] Attempting network error recovery...')
              scheduleAutoRetry(msg)
            } else {
              setError(msg)
            }
          }
        })
      } else if (engine === 'native') {
        el.src = hlsUrlWithToken
        el.play().catch(() => {})
        setIsLoading(false)
      } else {
        setError('HLS not supported') // i18n-ignore: code, translated by errorText
        setIsLoading(false)
      }
    }, [hlsUrl, mediamtxToken, isMuted, autoPlay, onError, scheduleAutoRetry])

    // Setup MP4 playback with optimized loading for fast start
    const setupMP4 = useCallback(() => {
      if (!mp4Url || !videoRef.current) return
      setIsLoading(true)
      setError(null)

      const el = videoRef.current
      
      // Use 'auto' preload to start buffering immediately
      // Combined with server-side range request optimization, this allows faster playback
      el.preload = 'auto'
      el.muted = isMuted || noAudioRef.current
      
      // Start playback as soon as we can (don't wait for full buffer)
      const onCanPlay = () => {
        setIsLoading(false)
        if (autoPlay) {
          el.play().catch(() => {
            // If autoplay fails, try muted
            el.muted = true
            el.play().catch(() => {})
          })
        }
      }
      
      const onLoadedMetadata = () => {
        // Metadata loaded - video dimensions and duration are available
        // Try to start playing immediately if we have any data
        if (el.readyState >= 2) { // HAVE_CURRENT_DATA
          setIsLoading(false)
          if (autoPlay && el.paused) {
            el.play().catch(() => {})
          }
        }
      }
      
      const onProgress = () => {
        // As data buffers, try to start playback ASAP
        if (el.readyState >= 3 && el.paused && autoPlay) { // HAVE_FUTURE_DATA
          setIsLoading(false)
          el.play().catch(() => {})
        }
      }
      
      // Remove listeners after successful playback start
      const onPlaying = () => {
        setIsLoading(false)
        el.removeEventListener('progress', onProgress)
      }
      
      el.addEventListener('canplay', onCanPlay, { once: true })
      el.addEventListener('loadedmetadata', onLoadedMetadata, { once: true })
      el.addEventListener('progress', onProgress)
      el.addEventListener('playing', onPlaying, { once: true })
      
      // Set source - this triggers loading
      el.src = mp4Url
      
      // Load the video (triggers metadata fetch via range request)
      el.load()
    }, [mp4Url, isMuted, autoPlay])

    // Setup HLS VOD playback (for recordings via backend-generated manifest)
    const setupHLSPlayback = useCallback(async () => {
      if (!hlsPlaybackUrl || !videoRef.current) return
      setIsLoading(true)
      setError(null)

      const el = videoRef.current
      el.muted = isMuted || noAudioRef.current
      el.autoplay = autoPlay

      // Prefer hls.js: it fetches our #EXT-X-BYTERANGE VOD fragments as exact
      // closed-range requests, which is what makes deep seeks a single small
      // ranged read. Some browsers' native HLS engines (incl. desktop Chromium
      // that reports canPlayType('...mpegurl') as playable) over-fetch byte-range
      // VOD with open-ended ranges, redundantly streaming toward EOF. So only
      // fall back to native HLS when hls.js isn't available (iOS Safari).
      const Hls = await loadHls().catch(() => null)
      if (!videoRef.current) return // unmounted while the chunk loaded
      if (Hls?.isSupported()) {
        const hls = new Hls({
          enableWorker: true,
          lowLatencyMode: false,
          // VOD-optimized settings
          backBufferLength: 30,
          maxBufferLength: 60,
          maxMaxBufferLength: 120,
          startLevel: -1,
          // Retry settings
          fragLoadingMaxRetry: 4,
          manifestLoadingMaxRetry: 4,
          levelLoadingMaxRetry: 4,
          // No auth headers needed - session ID is in URL
        })
        hlsInstanceRef.current = hls

        hls.loadSource(hlsPlaybackUrl)
        hls.attachMedia(el)

        hls.on(Hls.Events.MANIFEST_PARSED, () => {
          setIsLoading(false)
          setError(null)
          console.log('[HLS Playback] Manifest parsed, starting VOD playback')
          if (autoPlay) {
            el.play().catch(() => {
              el.muted = true
              el.play().catch(() => {})
            })
          }
        })

        hls.on(Hls.Events.FRAG_LOADED, () => {
          setError(null)
          if (el.paused && autoPlay) el.play().catch(() => {})
        })

        hls.on(Hls.Events.ERROR, (_event, data) => {
          console.warn('[HLS Playback] Error:', data.type, data.details, data.fatal)
          if (data.fatal) {
            const msg = `HLS Playback Error: ${data.details}` // i18n-ignore: code, translated by errorText
            setIsLoading(false)
            onError?.(msg)
            
            // Try to recover from errors
            if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
              console.log('[HLS Playback] Attempting media error recovery...')
              hls.recoverMediaError()
            } else if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {
              console.log('[HLS Playback] Network error - triggering fallback to MP4')
              setError(msg)
              // Notify parent to fallback to MP4
              onHlsPlaybackError?.()
            } else {
              setError(msg)
              onHlsPlaybackError?.()
            }
          }
        })
      } else if (el.canPlayType('application/vnd.apple.mpegurl')) {
        // Native HLS fallback (iOS Safari, where hls.js/MSE isn't available).
        el.src = hlsPlaybackUrl
        el.play().catch(() => {})
        setIsLoading(false)
      } else {
        console.warn('[HLS Playback] Neither hls.js nor native HLS available, falling back to MP4')
        setError('HLS not supported') // i18n-ignore: code, translated by errorText
        setIsLoading(false)
        onHlsPlaybackError?.()
      }
    }, [hlsPlaybackUrl, isMuted, autoPlay, onError, onHlsPlaybackError])

    const keepWarmRef = useRef(keepWarm)
    keepWarmRef.current = keepWarm
    const warmIdRef = useRef(warmId)
    warmIdRef.current = warmId

    // Leaving the screen with a healthy WebRTC connection: hand it to
    // lib/liveStreams instead of closing it, so the next tile for this
    // stream (the same page a moment later) picks it up at once.
    const parkIfWarm = useCallback(() => {
      const pc = pcRef.current
      const stream = videoRef.current?.srcObject
      const kw = keepWarmRef.current
      if (
        !(typeof kw === 'function' ? kw() : kw) || mode !== 'live' || manualChoiceRef.current ||
        !pc || pc.connectionState !== 'connected' || !(stream instanceof MediaStream)
      ) return
      if (frameCameraRef.current != null) keepFrame(frameCameraRef.current, videoRef.current)
      pc.onconnectionstatechange = null
      pc.ontrack = null
      park(warmIdRef.current, pc, stream, whepResourceRef.current)
      // cleanup() below must neither close it nor end its session.
      pcRef.current = null
      whepResourceRef.current = null
    }, [mode])

    // Leaving the screen is the only time a connection is parked: never on a
    // restart, a fallback or a manual switch (those close it). A layout
    // effect's cleanup runs when React removes the player and BEFORE React
    // detaches the <video> ref, so the stream and the picture are still
    // there; the main effect's teardown runs later and then finds nothing
    // left to close.
    const parkIfWarmRef = useRef(parkIfWarm)
    parkIfWarmRef.current = parkIfWarm
    useLayoutEffect(() => () => {
      // The last frame too, for HLS tiles as well (cleanup() is too late).
      if (frameCameraRef.current != null) keepFrame(frameCameraRef.current, videoRef.current)
      parkIfWarmRef.current()
    }, [])

    // An on-screen live tile in a hidden tab streams for nobody: after
    // HIDDEN_CLOSE_MS it stops, and it starts again when the tab is shown
    // (its last frame stands in meanwhile).
    const [suspended, setSuspended] = useState(false)
    useEffect(() => {
      if (mode !== 'live') return
      let timer: number | undefined
      const onVisibility = () => {
        window.clearTimeout(timer)
        if (document.visibilityState === 'hidden') {
          timer = window.setTimeout(() => setSuspended(true), HIDDEN_CLOSE_MS)
        } else {
          setSuspended(false)
        }
      }
      document.addEventListener('visibilitychange', onVisibility)
      return () => {
        window.clearTimeout(timer)
        document.removeEventListener('visibilitychange', onVisibility)
      }
    }, [mode])

    // On HLS the WHEP URL is only where a probe would look, so a new one must
    // not restart the picture.
    const rtcUrl = streamType === 'webrtc' ? whepUrl : undefined
    const startWebRTC = streamType === 'webrtc' ? setupWebRTC : null

    // Initialize player based on mode and stream type
    useEffect(() => {
      cleanup()
      if (suspended) return

      // Small delay to ensure video element is fully reset before loading new source
      const timeoutId = setTimeout(() => {
        if (mode === 'playback') {
          // For playback mode, use HLS if available and preferred, otherwise MP4
          if (streamType === 'hls' && hlsPlaybackUrl) {
            setupHLSPlayback()
          } else if (mp4Url) {
            setupMP4()
          }
        } else if (rtcUrl && startWebRTC) {
          startWebRTC()
        } else if (streamType === 'hls' && hlsUrl) {
          setupHLS()
        }
      }, 50)

      return () => {
        clearTimeout(timeoutId)
        cleanup()
      }
    }, [mode, streamType, rtcUrl, hlsUrl, mp4Url, hlsPlaybackUrl, suspended, cleanup, startWebRTC, setupHLS, setupMP4, setupHLSPlayback])

    // While a live picture plays, keep its last frame fresh.
    useEffect(() => {
      if (mode !== 'live' || cameraId == null || !hasPicture) return
      const grab = () => keepFrame(cameraId, videoRef.current)
      const first = window.setTimeout(grab, 1_500)
      const timer = window.setInterval(grab, LAST_FRAME_EVERY_MS)
      return () => {
        window.clearTimeout(first)
        window.clearInterval(timer)
      }
    }, [mode, cameraId, hasPicture])

    // Video event listeners
    useEffect(() => {
      const el = videoRef.current
      if (!el) return

      const onPlay = () => setIsPlaying(true)
      const onPause = () => setIsPlaying(false)
      // Frames are actually flowing, so any retry state left over from
      // getting here is stale. 'playing' rather than 'play', which only
      // means play() was called and fires even while the stream is stalled.
      //
      // Cancelling the pending timer matters as much as hiding the overlay:
      // a retry scheduled while the stream was failing would otherwise fire
      // afterwards and tear down a stream that has since recovered. The
      // hls.js path clears this itself on MANIFEST_PARSED/FRAG_LOADED, but
      // native playback — which is the path Chrome takes for HLS — has no
      // such hook, so it used to keep showing "Reconnecting…" over a
      // perfectly healthy picture until the operator hit refresh.
      const onPlaying = () => {
        if (retryTimerRef.current) {
          clearTimeout(retryTimerRef.current)
          retryTimerRef.current = null
        }
        retryCountRef.current = 0
        offlinePollingRef.current = false
        setIsReconnecting(false)
        setIsLoading(false)
        setHasPicture(true)
        setSwitching(false)
        setError(null)
      }
      const onTimeUpdate = () => setCurrentTime(el.currentTime)
      const onDurationChange = () => setDuration(el.duration || 0)
      const onLoadedData = () => {
        setIsLoading(false)
        setHasPicture(true)
        setSwitching(false)
      }
      const onWaiting = () => setIsLoading(true)
      const onCanPlay = () => setIsLoading(false)
      const onVolumeChange = () => {
        // Whatever unmuted it (a stream setup, a key), it stays silent.
        if (noAudioRef.current && !el.muted) { el.muted = true; return }
        setIsMuted(el.muted)
        setVolume(el.volume)
      }
      const onProgress = () => {
        if (el.buffered.length > 0) {
          setBuffered(el.buffered.end(el.buffered.length - 1))
        }
      }
      const onError = () => {
        // For WebRTC (srcObject), ignore errors since we use srcObject instead of src
        if (el.srcObject) {
          return
        }
        // Ignore "Empty src attribute" errors - these happen during cleanup/transitions
        const errorMsg = el.error?.message || ''
        if (errorMsg.includes('Empty src') || errorMsg.includes('empty src')) {
          return
        }
        // Only show error if there's no source set at all and we're not loading
        if (!el.src && !el.srcObject) {
          return
        }
        // Go through the retry scheduler rather than straight to the error
        // overlay. A media error on a live stream is usually transient: with
        // hlsAlwaysRemux disabled, MediaMTX only builds an HLS muxer once a
        // client asks for one, so the first request right after switching a
        // tile to HLS can be answered before any segment exists. The native
        // player reports that unparsable body as DEMUXER_ERROR_COULD_NOT_PARSE,
        // which used to park the tile on a manual Retry that succeeded purely
        // because the muxer had warmed up by the time it was clicked. The
        // scheduler still lands on the error overlay once the backoff budget
        // is spent, so a genuinely broken stream is not hidden — and for
        // playback it sets the error immediately, as before.
        scheduleAutoRetryRef.current(errorMsg || 'Video error') // i18n-ignore: code, translated by errorText
      }

      el.addEventListener('play', onPlay)
      el.addEventListener('playing', onPlaying)
      el.addEventListener('pause', onPause)
      el.addEventListener('timeupdate', onTimeUpdate)
      el.addEventListener('durationchange', onDurationChange)
      el.addEventListener('loadeddata', onLoadedData)
      el.addEventListener('waiting', onWaiting)
      el.addEventListener('canplay', onCanPlay)
      el.addEventListener('volumechange', onVolumeChange)
      el.addEventListener('progress', onProgress)
      el.addEventListener('error', onError)

      return () => {
        el.removeEventListener('play', onPlay)
        el.removeEventListener('playing', onPlaying)
        el.removeEventListener('pause', onPause)
        el.removeEventListener('timeupdate', onTimeUpdate)
        el.removeEventListener('durationchange', onDurationChange)
        el.removeEventListener('loadeddata', onLoadedData)
        el.removeEventListener('waiting', onWaiting)
        el.removeEventListener('canplay', onCanPlay)
        el.removeEventListener('volumechange', onVolumeChange)
        el.removeEventListener('progress', onProgress)
        el.removeEventListener('error', onError)
      }
    }, [])

    // Fullscreen change listener
    useEffect(() => {
      const onFullscreenChange = () => {
        setIsFullscreen(!!document.fullscreenElement)
        setOwnFullscreen(!!document.fullscreenElement && document.fullscreenElement === containerRef.current)
      }
      document.addEventListener('fullscreenchange', onFullscreenChange)
      return () => document.removeEventListener('fullscreenchange', onFullscreenChange)
    }, [])

    const attention = isLive && (ownFullscreen || zoom.view.s > 1 || (!isMuted && !noAudio))
    const onAttentionRef = useRef(onAttention)
    onAttentionRef.current = onAttention
    useEffect(() => { onAttentionRef.current?.(attention) }, [attention])

    // Auto-hide controls
    useEffect(() => {
      const resetHideTimer = () => {
        setShowControls(true)
        if (hideControlsTimeout.current) clearTimeout(hideControlsTimeout.current)
        hideControlsTimeout.current = window.setTimeout(() => {
          if (isPlaying) setShowControls(false)
        }, 3000)
      }

      const container = containerRef.current
      if (container) {
        container.addEventListener('mousemove', resetHideTimer)
        container.addEventListener('touchstart', resetHideTimer)
      }

      return () => {
        if (container) {
          container.removeEventListener('mousemove', resetHideTimer)
          container.removeEventListener('touchstart', resetHideTimer)
        }
        if (hideControlsTimeout.current) clearTimeout(hideControlsTimeout.current)
      }
    }, [isPlaying])

    // Control handlers
    const handlePlay = () => videoRef.current?.play().catch(() => {})
    const handlePause = () => videoRef.current?.pause()
    const handleMute = () => {
      if (videoRef.current) videoRef.current.muted = true
    }
    const handleUnmute = () => {
      if (noAudioRef.current) return
      if (videoRef.current) {
        videoRef.current.muted = false
        if (volume === 0) {
          videoRef.current.volume = 0.5
          setVolume(0.5)
        }
      }
    }
    const handleVolumeChange = (vol: number) => {
      if (noAudioRef.current) return
      if (videoRef.current) {
        videoRef.current.volume = vol
        videoRef.current.muted = vol === 0
      }
    }
    const handleSeek = (time: number) => {
      if (videoRef.current) videoRef.current.currentTime = time
    }
    const handleFullscreen = () => {
      if (isFullscreen) {
        document.exitFullscreen?.()
      } else if (containerRef.current) {
        containerRef.current.requestFullscreen?.()
      }
    }
    const handleSnapshot = () => {
      const el = videoRef.current
      if (!el) {
        console.warn('[VideoPlayer] Snapshot failed: No video element')
        return
      }
      if (el.readyState < 2) {
        console.warn('[VideoPlayer] Snapshot failed: Video not ready, readyState:', el.readyState)
        return
      }
      const dataUrl = captureSnapshot()
      if (!dataUrl) {
        console.warn('[VideoPlayer] Snapshot failed: no frame could be captured')
        return
      }
      console.log('[VideoPlayer] Snapshot captured, length:', dataUrl.length)
      onSnapshot?.(dataUrl)
    }
    const restartStream = () => {
      cleanup()
      if (streamType === 'webrtc' && whepUrl) {
        setupWebRTC()
      } else if (streamType === 'hls' && hlsUrl) {
        setupHLS()
      }
    }
    // Auto-retries go through the ref so scheduleAutoRetry (defined before
    // the setup callbacks) always calls the current stream config.
    restartRef.current = restartStream

    // ---- recovering from a network change ----------------------------
    // A VPN coming or going, a Wi-Fi switch, a laptop lid: the connection
    // in hand is dead and nothing renegotiates it (WHEP has no ICE
    // restart). The proven shape, the one go2rtc's player and the like use,
    // is to rebuild: the watchdog and the ICE state notice the loss, the
    // retry path rebuilds, and two events bring a stuck tile back at once
    // instead of at the next slow retry.
    const autoHlsRef = useRef(autoHls)
    autoHlsRef.current = autoHls
    const errorRef = useRef(error)
    errorRef.current = error

    // Leave the HLS rung: this tile goes back to WebRTC now.
    const backToWebRTC = useCallback(() => {
      if (manualChoiceRef.current) return
      clearMemory(transportMemory(), memoryKey)
      offlinePollingRef.current = false
      retryCountRef.current = 0
      setAutoHls(false)
      setStreamType('webrtc')
    }, [memoryKey])

    // Can WebRTC connect from here now? A throwaway WHEP session, video
    // only, never attached to the element, so the HLS picture keeps playing
    // while it runs. Success flips this tile back to WebRTC (and, through
    // markConnected, every other fallen-back tile runs its own probe);
    // failure leaves HLS alone and asks again at the next interval.
    const probeWebRTC = useCallback(async () => {
      if (!whepUrl || probePcRef.current || manualChoiceRef.current) return
      let pc: RTCPeerConnection
      try {
        pc = new RTCPeerConnection(await rtcConfig())
      } catch {
        scheduleProbeRef.current(PROBE_INTERVAL_MS)
        return
      }
      probePcRef.current = pc
      // Audio too: a probe that gets through becomes the tile's connection.
      pc.addTransceiver('video', { direction: 'recvonly' })
      pc.addTransceiver('audio', { direction: 'recvonly' })
      let probeStream: MediaStream | null = null
      pc.ontrack = (ev) => { if (!probeStream && ev.streams[0]) probeStream = ev.streams[0] }
      let resource: string | null = null
      let deadline = 0
      let settled = false
      const finish = (ok: boolean, retryInMs?: number) => {
        if (settled) return
        settled = true
        window.clearTimeout(deadline)
        pc.onconnectionstatechange = null
        pc.ontrack = null
        if (ok && probeStream) {
          // Keep the connection the probe won: the tile adopts it in
          // setupWebRTC (lib/liveStreams) instead of dialling again, which on
          // a network that only gets through by NAT hole punching would be a
          // second gamble.
          park(warmIdRef.current, pc, probeStream, resource)
        } else {
          pc.close()
          if (resource) fetch(resource, { method: 'DELETE' }).catch(() => {})
        }
        if (probePcRef.current === pc) probePcRef.current = null
        if (probeFinishRef.current === abandon) probeFinishRef.current = null
        if (ok) {
          // The tile adopts the probe's connection; markConnected then tells
          // the other fallen-back tiles.
          backToWebRTC()
          return
        }
        scheduleProbeRef.current(retryInMs ?? (afterDropRef.current ? BLIP_PROBE_MS : PROBE_INTERVAL_MS))
        if (retryInMs === undefined) afterDropRef.current = false
      }
      // The effect's cleanup ends a probe still in flight through this.
      const abandon = () => finish(false)
      probeFinishRef.current = abandon
      deadline = window.setTimeout(() => finish(false), ICE_GIVE_UP_MS)
      pc.onconnectionstatechange = () => {
        if (pc.connectionState === 'connected') finish(true)
        else if (pc.connectionState === 'failed' || pc.connectionState === 'closed') finish(false)
      }
      try {
        const done = await negotiateWhep(pc, () => probePcRef.current === pc)
        if (!done) {
          finish(false)
          return
        }
        resource = done.resource
      } catch (e: unknown) {
        // WHEP refused before any ICE (e.g. this camera has no stream yet: a
        // browser webcam nobody is publishing, a camera still starting).
        // Nothing learnt about the network, so no record either way, and look
        // again soon: waiting out PROBE_INTERVAL_MS left a camera that came
        // online on HLS for a quarter of an hour. A codec refusal (#1084) is
        // the exception: this browser won't gain the codec in 30 s, so look
        // again at the usual interval instead of every half minute.
        const codec = e instanceof Error && e.message === CODEC_REFUSED
        finish(false, codec ? PROBE_INTERVAL_MS : SLOW_RETRY_MS)
      }
    }, [whepUrl, rtcConfig, negotiateWhep, backToWebRTC])

    const hasPictureRef = useRef(hasPicture)
    hasPictureRef.current = hasPicture
    const onErrorRef = useRef(onError)
    onErrorRef.current = onError
    // The camera the stream in `whepUrl` belongs to: another camera's picture
    // must never stay up while the new one connects.
    const playedCameraRef = useRef(cameraId)
    const playsWebRTC = useCallback(
      () => pcRef.current?.connectionState === 'connected' && hasPictureRef.current,
      [],
    )

    // A new token reaches an idle or failing tile at once (see tokenRef).
    useEffect(() => {
      if (mediamtxToken !== tokenInUse && !playsWebRTC()) setTokenInUse(mediamtxToken)
    }, [mediamtxToken, tokenInUse, playsWebRTC])

    // The caller asks for another stream. If this tile is playing one of the
    // same camera, connect the new one beside it and go over when it has a
    // picture; a failure leaves the picture alone, tells the caller and is
    // tried again. In every other case there is nothing to keep: change now.
    useEffect(() => {
      if (wantedWhepUrl === whepUrl) {
        playedCameraRef.current = cameraId
        return
      }
      const change = () => {
        retryCountRef.current = 0
        offlinePollingRef.current = false
        // On HLS because the other stream's WebRTC failed (its codec, say):
        // this one may well work, so look at once.
        if (autoHlsRef.current) nextProbeInRef.current = 0
        playedCameraRef.current = cameraId
        setWhepUrl(wantedWhepUrl)
      }
      const sameCamera = cameraId != null && playedCameraRef.current === cameraId
      if (!wantedWhepUrl || !sameCamera || streamType !== 'webrtc' || !playsWebRTC()) {
        change()
        return
      }

      let over = false // switched, or no longer wanted
      let pc: RTCPeerConnection | null = null
      let resource: string | null = null
      let timer = 0
      let giveBack = () => {}
      const sink = document.createElement('video')
      sink.muted = true
      const drop = () => {
        window.clearTimeout(timer)
        sink.srcObject = null
        if (pc) {
          pc.onconnectionstatechange = null
          pc.ontrack = null
          pc.close()
        }
        pc = null
        if (resource) fetch(resource, { method: 'DELETE' }).catch(() => {})
        resource = null
        giveBack()
      }
      const fail = (message: string) => {
        if (over) return
        drop()
        if (message === CODEC_REFUSED) {
          // This browser plays that stream over HLS only: let the ladder do it.
          over = true
          change()
          return
        }
        timer = window.setTimeout(begin, SLOW_RETRY_MS)
        onErrorRef.current?.(message)
      }
      const connect = async () => {
        try {
          const mine = new RTCPeerConnection(await rtcConfig())
          if (over) {
            mine.close()
            return
          }
          pc = mine
          mine.addTransceiver('video', { direction: 'recvonly' })
          mine.addTransceiver('audio', { direction: 'recvonly' })
          let stream: MediaStream | null = null
          mine.ontrack = (ev) => {
            if (stream || !ev.streams[0]) return
            stream = ev.streams[0]
            // Something has to play the track for it to be decoded everywhere.
            sink.srcObject = stream
            sink.play().catch(() => {})
          }
          const goOver = () => {
            if (over || pc !== mine || !stream) return
            over = true
            sink.srcObject = null
            mine.onconnectionstatechange = null
            // setupWebRTC adopts it from there.
            park(parkKey(wantedWhepUrl, warmKey), mine, stream, resource)
            pc = null
            resource = null
            giveBack()
            if (cameraId != null) keepFrame(cameraId, videoRef.current)
            setSwitching(true)
            change()
          }
          const awaitPicture = (since: number) => {
            if (over || pc !== mine) return
            if (sink.readyState >= 2 || Date.now() - since > SWITCH_PICTURE_WAIT_MS) goOver()
            else timer = window.setTimeout(() => awaitPicture(since), 100)
          }
          mine.onconnectionstatechange = () => {
            if (pc !== mine) return
            if (mine.connectionState === 'connected') {
              window.clearTimeout(timer)
              awaitPicture(Date.now())
            } else if (mine.connectionState === 'failed' || mine.connectionState === 'closed') {
              fail('WebRTC connection failed') // i18n-ignore: code passed to onError
            }
          }
          const done = await negotiateWhep(mine, () => !over && pc === mine, wantedWhepUrl)
          if (!done) return
          if (over || pc !== mine) {
            // Given up while the answer was being applied.
            if (done.resource) fetch(done.resource, { method: 'DELETE' }).catch(() => {})
            return
          }
          resource = done.resource
          if (mine.connectionState !== 'connected') {
            timer = window.setTimeout(() => fail('WebRTC connection timed out'), ICE_GIVE_UP_MS) // i18n-ignore: code passed to onError
          }
        } catch (e: unknown) {
          fail(e instanceof Error ? e.message : 'WebRTC setup failed') // i18n-ignore: code passed to onError
        }
      }
      const begin = () => { giveBack = takeTurn(() => void connect()) }
      begin()
      return () => {
        if (over) return
        over = true
        drop()
      }
      // mediamtxToken: an attempt refused for an expired token starts again
      // with the new one.
    }, [wantedWhepUrl, whepUrl, cameraId, warmKey, streamType, mediamtxToken, negotiateWhep, rtcConfig, playsWebRTC])

    useEffect(() => {
      if (!switching) return
      const timer = window.setTimeout(() => setSwitching(false), SWITCH_QUIET_MS)
      return () => window.clearTimeout(timer)
    }, [switching])

    // A tile on HLS by fallback keeps looking for the way back: a probe
    // every PROBE_INTERVAL_MS, one soon after the network changed (browser
    // `online`, the tab shown again), and its own probe at once when another
    // tile's probe got through.
    useEffect(() => {
      if (!isLive || !autoHls || streamType !== 'hls' || !whepUrl || suspended) return
      const schedule = (ms: number) => {
        if (probeTimerRef.current) window.clearTimeout(probeTimerRef.current)
        probeTimerRef.current = window.setTimeout(() => {
          probeTimerRef.current = null
          void probeWebRTC()
        }, ms)
      }
      scheduleProbeRef.current = schedule
      schedule(nextProbeInRef.current)
      nextProbeInRef.current = PROBE_INTERVAL_MS
      const soon = () => {
        if (document.visibilityState !== 'hidden') schedule(RETURN_PROBE_DELAY_MS)
      }
      const onBack = (e: Event) => {
        if ((e as CustomEvent).detail !== tileIdRef.current) schedule(0)
      }
      window.addEventListener('online', soon)
      document.addEventListener('visibilitychange', soon)
      window.addEventListener(WEBRTC_BACK_EVENT, onBack)
      return () => {
        scheduleProbeRef.current = () => {}
        if (probeTimerRef.current) {
          window.clearTimeout(probeTimerRef.current)
          probeTimerRef.current = null
        }
        probeFinishRef.current?.()
        probePcRef.current = null
        window.removeEventListener('online', soon)
        document.removeEventListener('visibilitychange', soon)
        window.removeEventListener(WEBRTC_BACK_EVENT, onBack)
      }
    }, [isLive, autoHls, streamType, whepUrl, suspended, probeWebRTC])

    // A tile that is not playing (a retry pending, the error overlay, the
    // offline poll) does not wait out its backoff when the network comes
    // back or the tab is shown again: it starts over now, budget reset. A
    // tile that is playing is left alone; if its connection is dead the
    // watchdog says so within seconds.
    useEffect(() => {
      if (!isLive) return
      const kick = () => {
        if (document.visibilityState === 'hidden' || autoHlsRef.current) return
        if (retryTimerRef.current || errorRef.current || offlinePollingRef.current) {
          retryCountRef.current = 0
          offlinePollingRef.current = false
          restartRef.current()
        }
      }
      window.addEventListener('online', kick)
      document.addEventListener('visibilitychange', kick)
      return () => {
        window.removeEventListener('online', kick)
        document.removeEventListener('visibilitychange', kick)
      }
    }, [isLive])

    const handleRefresh = () => {
      // Manual retry: start the auto-retry budget over and show the normal
      // loading UX rather than the frozen offline overlay.
      retryCountRef.current = 0
      offlinePollingRef.current = false
      setIsReconnecting(false)
      restartStream()
    }
    const handleStreamTypeChange = (type: 'webrtc' | 'hls') => {
      // The viewer chose: the automatic ladder stays out of it from now on.
      manualChoiceRef.current = true
      setAutoHls(false)
      if (type !== streamType) {
        offlinePollingRef.current = false
        cleanup()
        setStreamType(type)
      }
    }

    // Keyboard shortcuts
    useEffect(() => {
      const handleKeyDown = (e: KeyboardEvent) => {
        if (chrome === 'none') return
        if (!containerRef.current?.contains(document.activeElement) && document.activeElement !== document.body) return

        switch (e.key) {
          case ' ':
          case 'k':
            e.preventDefault()
            isPlaying ? handlePause() : handlePlay()
            break
          case 'f':
            e.preventDefault()
            handleFullscreen()
            break
          case 'm':
            e.preventDefault()
            isMuted ? handleUnmute() : handleMute()
            break
          case 'ArrowLeft':
            if (!isLive) {
              e.preventDefault()
              handleSeek(Math.max(0, currentTime - 5))
            }
            break
          case 'ArrowRight':
            if (!isLive) {
              e.preventDefault()
              handleSeek(Math.min(duration, currentTime + 5))
            }
            break
          case 'ArrowUp':
            e.preventDefault()
            handleVolumeChange(Math.min(1, volume + 0.1))
            break
          case 'ArrowDown':
            e.preventDefault()
            handleVolumeChange(Math.max(0, volume - 0.1))
            break
        }
      }

      window.addEventListener('keydown', handleKeyDown)
      return () => window.removeEventListener('keydown', handleKeyDown)
    }, [isPlaying, isMuted, isLive, currentTime, duration, volume, chrome])

    // Double-click on the picture toggles fullscreen. Not on a control drawn
    // over it: tapping a button twice quickly (a PTZ pad arrow, snapshot, mute)
    // is two presses, not a request to go fullscreen.
    const handleDoubleClick = (e: React.MouseEvent) => {
      if ((e.target as Element | null)?.closest?.('button, a, input, select, textarea, [role="group"], [role="slider"]')) return
      handleFullscreen()
    }
    const bare = chrome === 'none'
    const compact = chrome !== 'full'

    return (
      <div
        ref={containerRef}
        className={`relative bg-[var(--bg-2)] overflow-hidden group flex items-center justify-center ${className}`}
        style={{ containerType: 'size' }}
        tabIndex={bare ? undefined : 0}
        onDoubleClick={bare ? undefined : handleDoubleClick}
      >
        {/* Chrome band — full tile width, exactly as tall as the video, and
            vertically centred on it (100cqw = tile width). It is transparent:
            only the feed box inside it paints black, so the residual space
            around the video still shows the app panel background rather than
            letterbox bars.

            The chrome (title, LIVE badge, controls) anchors HERE rather than
            to the video rectangle. For a landscape stream the two are the
            same width, so nothing moves. For a portrait stream the video is a
            narrow strip with wide dead margins either side, and confining the
            control row to that strip left room for only play/mute/fullscreen
            — snapshot and settings dropped out entirely. Spanning the tile
            reclaims the margins, and because the band is only as tall as the
            video the chrome still sits on the feed's own top and bottom edges
            instead of floating below it.

            The band is also the query container the controls size themselves
            against, so the breakpoints now measure the width they actually
            get. 'inline-size' is enough — every query here is width-based. */}
        <div
          className="relative flex justify-center"
          style={
            videoAspect && !cover
              ? { width: '100%', height: `min(100%, calc(100cqw / ${videoAspect}))`, containerType: 'inline-size' }
              : { width: '100%', height: '100%', containerType: 'inline-size' }
          }
        >
        {/* Feed box — the video rectangle itself, centred in the band. Width
            follows from the band's height and the stream's aspect ratio.
            min-w-0 keeps the video's intrinsic size from inflating it. */}
        <div
          {...(bare ? {} : zoom.surfaceProps)}
          className="relative h-full min-w-0 bg-black"
          style={{
            ...(videoAspect && !cover ? { aspectRatio: String(videoAspect) } : { width: '100%' }),
            ...(bare ? {} : zoom.surfaceProps.style),
          }}
        >

        {/* Video element. The feed box already carries the stream's DISPLAY
            aspect, so object-fill stretches an anamorphic frame across it with
            nothing cropped — exactly what the DVR's own client does, and a
            no-op whenever the coded and display aspects agree. object-contain
            until metadata lands, when the box has no aspect of its own yet and
            fill would smear the frame across the whole tile. */}
        {/* Zoom layer: clips to the feed box so a zoomed picture never
            spills into the letterbox, and carries the zoom transform. */}
        <div className="absolute inset-0 overflow-hidden">
          <div className="w-full h-full" style={zoom.layerStyle}>
            <video
              ref={videoRef}
              className={`block w-full h-full ${cover ? 'object-cover' : stretched ? 'object-fill' : 'object-contain'}`}
              playsInline
              muted={isMuted || noAudio}
              autoPlay={autoPlay}
              crossOrigin="anonymous"
              preload={mode === 'playback' ? 'metadata' : 'auto'}
            />
          </div>
        </div>

        {poster && (
          <img src={poster} alt="" aria-hidden="true" draggable={false}
            className={`pointer-events-none absolute inset-0 w-full h-full ${cover ? 'object-cover' : 'object-contain'}`} />
        )}

        {/* Detection overlay — INSIDE the feed box so its rectangle is the
            video's rectangle and normalized boxes need no letterbox math.
            Below the loading/error overlays in the tree, so those still
            cover it. Live only: recordings carry no live tracks. */}
        {mode === 'live' && showDetections && cameraId != null && (
          // Mounted from the start (its feed subscription is warm when the
          // picture arrives) but not shown until there is a picture.
          // visibility, not display:none: the canvas sizes itself from its
          // layout box, and a display:none canvas measures 0×0 and stays
          // blank after it is shown again.
          <div className="contents" style={{ visibility: hasPicture ? 'visible' : 'hidden' }}>
            <DetectionOverlay cameraId={cameraId} zoom={zoom.view} scope={overlayScope} />
          </div>
        )}

        {/* Top-left, under the tile's name: the top-right corner holds the
            tile's own buttons (change camera) on Live View. */}
        {!bare && <ZoomBadge zoom={zoom} className="top-8 left-2" />}

        {/* Loading / reconnecting overlay */}
        {compact && !switching && (isLoading || isReconnecting || waitingForPicture) && !error && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-1.5 bg-black/30">
            <div className="w-5 h-5 border-2 border-white/25 border-t-white/80 rounded-full animate-spin" />
            <div className="text-[10px] font-mono uppercase tracking-[0.2em] text-white/55">
              {isReconnecting ? t('video.reconnecting') : t('video.connecting')}
            </div>
          </div>
        )}
        {compact && error && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-1 bg-[#07090d] text-white/60">
            <AlertCircle size={16} className="opacity-70" />
            <div className="text-[10px] font-mono uppercase tracking-[0.2em] text-center px-2">
              {error === 'Camera offline' && offlineLabel ? offlineLabel : t('video.noSignalShort')}
            </div>
            {!bare && (
              <button
                type="button"
                onClick={handleRefresh}
                className="mt-1 px-2 py-0.5 text-[10px] border border-white/15 text-white/75 hover:bg-white/5 hover:text-white"
              >
                {t('common.refresh')}
              </button>
            )}
          </div>
        )}
        {!compact && !switching && (isLoading || isReconnecting || waitingForPicture) && !error && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-black/40">
            <div className="w-10 h-10 border-2 border-white/30 border-t-white rounded-full animate-spin" />
            <div className="text-xs text-white/80">
              {isReconnecting ? t('video.reconnecting') : t('video.connecting')}
            </div>
          </div>
        )}

        {/* Error overlay */}
        {!compact && error && (
          <div className="absolute inset-0 flex flex-col items-center justify-center text-white" style={{ background: '#1e3a8a' }}>
            {/* TV Static background */}
            <div 
              className="absolute inset-0 opacity-20"
              style={{
                background: 'repeating-linear-gradient(0deg, transparent, transparent 2px, rgba(255,255,255,.03) 2px, rgba(255,255,255,.03) 4px), repeating-linear-gradient(90deg, transparent, transparent 2px, rgba(255,255,255,.03) 2px, rgba(255,255,255,.03) 4px)',
                animation: 'tvStatic 0.2s infinite'
              }}
            />
            <style>
              {/* i18n-ignore: CSS */}
              {`
                @keyframes tvStatic {
                  0% { opacity: 0.1; }
                  25% { opacity: 0.15; }
                  50% { opacity: 0.2; }
                  75% { opacity: 0.15; }
                  100% { opacity: 0.1; }
                }
              `}
            </style>
            <div className="absolute inset-0 bg-gradient-to-b from-blue-900/40 via-transparent to-blue-900/40" />
            
            {/* Error content */}
            <div className="relative z-10 flex flex-col items-center">
              <AlertCircle size={48} className="text-blue-200 mb-3" />
              <div className="text-lg font-medium text-white mb-1">
                {error === 'Camera offline' && offlineLabel ? offlineLabel : errorText(error, t)}
              </div>
              <div className="text-xs text-blue-200 mb-4">{t('video.noSignal')}</div>
              <button
                onClick={handleRefresh}
                className="px-4 py-2 bg-blue-800/60 hover:bg-blue-700/60 border border-blue-500/50 rounded text-sm transition-colors"
              >
                {t('common.refresh')}
              </button>
            </div>
          </div>
        )}

        {/* Which rung of the ladder this tile is on, when it is not the top
            one. Quiet on purpose: the picture is fine, just a second or two
            behind. The tooltip says why; the port to forward is on the
            WebRTC settings page, where the people who can act on it look. */}
        {isLive && autoHls && streamType === 'hls' && !error && (
          <div
            className="absolute bottom-1.5 left-1.5 z-10 px-1 py-px text-[9px] font-mono uppercase tracking-wider text-white/70 bg-black/40 border border-white/15 cursor-help"
            title={t('video.hlsFallback')}
          >
            {/* i18n-ignore: protocol name */}
            HLS
          </div>
        )}

        {/* Caller-provided overlay (PTZ pad etc.) — hugs the feed, since it is
            aimed at the picture rather than the tile */}
        {overlay}
        </div>

        {/* Title overlay — transparent top-centre label (clear of the corner
            OSD burn-ins), legible via text shadow instead of a scrim. Centred
            on the band, which is centred on the video, so it stays visually
            attached to the feed while free to run wider than it — the old cap
            measured a narrow video strip and cut ordinary camera names to a
            few characters.

            The width cap reserves a fixed gutter rather than a percentage.
            Being centred, the title's right edge sits at (100% - gutter/2),
            so a gutter wider than the LIVE badge means the two can never
            collide at any tile size; a percentage cap only holds until the
            tile gets small enough for the badge to outgrow its share. */}
        {!compact && title && (
          <div
            className={`absolute top-1.5 left-1/2 -translate-x-1/2 z-10 truncate text-sm @max-[300px]:text-xs leading-tight font-medium text-white/90 px-1.5 py-0.5 [text-shadow:0_1px_3px_rgba(0,0,0,0.9)] transition-opacity duration-700 group-hover:opacity-100 ${
              isLive && !error ? 'max-w-[calc(100%_-_110px)]' : 'max-w-[85%]'
            } ${titleDimmed ? 'opacity-50' : 'opacity-100'}`}
          >
            {title}
          </div>
        )}

        {/* Live indicator — transparent: glowing dot + shadowed text so it
            doesn't overshadow the stream like the old solid red chip. Pinned
            to the band's corner so a long title can never run under it. */}
        {!compact && isLive && !error && (
          <div className="absolute top-1.5 right-1.5 z-10 flex items-center gap-1 text-[10px] font-semibold tracking-wider text-red-400 [text-shadow:0_1px_3px_rgba(0,0,0,0.9)]">
            <span className="w-1.5 h-1.5 bg-red-500 rounded-full animate-pulse [box-shadow:0_0_5px_rgba(239,68,68,0.9)]" />
            {t('live.live')}
          </div>
        )}

        {/* Custom controls */}
        {!bare && <div className={`transition-opacity duration-200 focus-within:opacity-100 ${showControls || !isPlaying ? 'opacity-100' : 'opacity-0'}`}>
          <VideoControls
            videoRef={videoRef}
            isLive={isLive}
            isPlaying={isPlaying}
            isMuted={isMuted}
            noAudio={noAudio}
            volume={volume}
            currentTime={currentTime}
            duration={duration}
            buffered={buffered}
            isFullscreen={isFullscreen}
            isLoading={isLoading}
            streamType={streamType}
            onPlay={handlePlay}
            onPause={handlePause}
            onMute={handleMute}
            onUnmute={handleUnmute}
            onVolumeChange={handleVolumeChange}
            onSeek={handleSeek}
            onFullscreen={handleFullscreen}
            onSnapshot={onSnapshot ? handleSnapshot : undefined}
            onRefresh={isLive ? handleRefresh : undefined}
            onStreamTypeChange={isLive ? handleStreamTypeChange : undefined}
            availableStreamTypes={availableStreamTypes}
            onTogglePtz={onTogglePtz}
            ptzActive={ptzActive}
          />
        </div>}
        </div>
      </div>
    )
  }
)
