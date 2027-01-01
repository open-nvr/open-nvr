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

import { useRef, useEffect, useState, useCallback } from 'react'
import {
  Play, Pause, Volume2, VolumeX, Maximize, Minimize,
  Settings, Camera, SkipBack, SkipForward, RefreshCw,
  Loader2, Move
} from 'lucide-react'
import { useTranslation } from '../../i18n'

export interface VideoControlsProps {
  videoRef: React.RefObject<HTMLVideoElement | null>
  isLive?: boolean
  isPlaying: boolean
  isMuted: boolean
  volume: number
  currentTime: number
  duration: number
  buffered: number
  isFullscreen: boolean
  isLoading?: boolean
  streamType?: 'webrtc' | 'hls' | 'mp4'
  onPlay: () => void
  onPause: () => void
  onMute: () => void
  onUnmute: () => void
  onVolumeChange: (volume: number) => void
  onSeek: (time: number) => void
  onFullscreen: () => void
  onSnapshot?: () => void
  onRefresh?: () => void
  onStreamTypeChange?: (type: 'webrtc' | 'hls') => void
  availableStreamTypes?: Array<'webrtc' | 'hls'>
  /** Present only when the camera supports PTZ; toggles the PTZ pad */
  onTogglePtz?: () => void
  ptzActive?: boolean
  /** The viewer may not hear this camera: no mute/volume controls. */
  noAudio?: boolean
}

export function VideoControls({
  videoRef,
  isLive = false,
  isPlaying,
  isMuted,
  volume,
  currentTime,
  duration,
  buffered,
  isFullscreen,
  isLoading = false,
  streamType,
  onPlay,
  onPause,
  onMute,
  onUnmute,
  onVolumeChange,
  onSeek,
  onFullscreen,
  onSnapshot,
  onRefresh,
  onStreamTypeChange,
  availableStreamTypes = [],
  onTogglePtz,
  ptzActive = false,
  noAudio = false,
}: VideoControlsProps) {
  const { t } = useTranslation()
  const [showVolumeSlider, setShowVolumeSlider] = useState(false)
  const [showSettings, setShowSettings] = useState(false)
  const [isDragging, setIsDragging] = useState(false)
  const progressRef = useRef<HTMLDivElement>(null)
  const volumeTimeoutRef = useRef<number | null>(null)
  const settingsRef = useRef<HTMLDivElement>(null)
  // Volume: the slider stays open while it is being dragged, even when the
  // pointer strays off it, and the wheel over the speaker steps the level.
  const volumeRef = useRef<HTMLDivElement>(null)
  const volumeDragging = useRef(false)
  const volumeHover = useRef(false)
  const level = isMuted ? 0 : volume
  const levelRef = useRef(level)
  levelRef.current = level
  const onVolumeChangeRef = useRef(onVolumeChange)
  onVolumeChangeRef.current = onVolumeChange

  useEffect(() => {
    const el = volumeRef.current
    if (!el) return
    // Native and non-passive: a React wheel handler cannot stop the page
    // scrolling under the tile.
    const onWheel = (e: WheelEvent) => {
      e.preventDefault()
      const step = e.deltaY < 0 ? 0.05 : -0.05
      const next = Math.round(Math.min(1, Math.max(0, levelRef.current + step)) * 20) / 20
      onVolumeChangeRef.current(next)
      setShowVolumeSlider(true)
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [noAudio])

  // Format time as MM:SS or HH:MM:SS
  const formatTime = (seconds: number): string => {
    if (!isFinite(seconds) || seconds < 0) return '0:00'
    const h = Math.floor(seconds / 3600)
    const m = Math.floor((seconds % 3600) / 60)
    const s = Math.floor(seconds % 60)
    if (h > 0) {
      return `${h}:${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`
    }
    return `${m}:${s.toString().padStart(2, '0')}`
  }

  // Progress bar click/drag handling
  const handleProgressClick = useCallback((e: React.MouseEvent<HTMLDivElement>) => {
    if (isLive || !progressRef.current || !duration) return
    const rect = progressRef.current.getBoundingClientRect()
    const percent = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width))
    onSeek(percent * duration)
  }, [isLive, duration, onSeek])

  const handleProgressDrag = useCallback((e: MouseEvent) => {
    if (!isDragging || isLive || !progressRef.current || !duration) return
    const rect = progressRef.current.getBoundingClientRect()
    const percent = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width))
    onSeek(percent * duration)
  }, [isDragging, isLive, duration, onSeek])

  useEffect(() => {
    if (isDragging) {
      window.addEventListener('mousemove', handleProgressDrag)
      window.addEventListener('mouseup', () => setIsDragging(false))
      return () => {
        window.removeEventListener('mousemove', handleProgressDrag)
        window.removeEventListener('mouseup', () => setIsDragging(false))
      }
    }
  }, [isDragging, handleProgressDrag])

  // Close settings dropdown when clicking outside
  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (settingsRef.current && !settingsRef.current.contains(e.target as Node)) {
        setShowSettings(false)
      }
    }
    if (showSettings) {
      document.addEventListener('mousedown', handleClickOutside)
      return () => document.removeEventListener('mousedown', handleClickOutside)
    }
  }, [showSettings])

  const progressPercent = duration > 0 ? (currentTime / duration) * 100 : 0
  const bufferedPercent = duration > 0 ? (buffered / duration) * 100 : 0

  // The transport the chip switches to when clicked — the next one in the
  // list, wrapping, so it flips with the usual two. null when there is
  // nothing to switch to, which is what turns the chip back into a label.
  // An unknown current transport falls back to the first available.
  const nextStreamType =
    availableStreamTypes.length > 1
      ? availableStreamTypes[
          (availableStreamTypes.indexOf(streamType as 'webrtc' | 'hls') + 1) % availableStreamTypes.length
        ]
      : null

  return (
    // The bar sits on video, never on the page, so its ink is always light
    // whatever the app theme: inheriting the page colour gave dark icons on
    // this black gradient in the light theme (#1225). The drop shadow keeps
    // them legible where a bright frame shows through the gradient's top.
    <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/90 via-black/60 to-transparent pt-8 pb-2 px-3 @max-[300px]:px-1.5 @max-[300px]:pb-1 transition-opacity group-hover:opacity-100 focus-within:opacity-100 opacity-0 text-white [&_svg]:drop-shadow-[0_1px_2px_rgba(0,0,0,0.9)] [&_button]:outline-none [&_button:focus-visible]:ring-2 [&_button:focus-visible]:ring-white/80">
      {/* Progress bar (hidden for live) */}
      {!isLive && (
        <div
          ref={progressRef}
          className="h-1 bg-white/20 rounded-full mb-3 cursor-pointer group/progress relative"
          onClick={handleProgressClick}
          onMouseDown={() => setIsDragging(true)}
        >
          {/* Buffered */}
          <div
            className="absolute inset-y-0 left-0 bg-white/30 rounded-full"
            style={{ width: `${bufferedPercent}%` }}
          />
          {/* Progress */}
          <div
            className="absolute inset-y-0 left-0 bg-[var(--accent)] rounded-full"
            style={{ width: `${progressPercent}%` }}
          />
          {/* Thumb */}
          <div
            className="absolute top-1/2 -translate-y-1/2 w-3 h-3 bg-[var(--accent)] rounded-full opacity-0 group-hover/progress:opacity-100 transition-opacity shadow-md"
            style={{ left: `calc(${progressPercent}% - 6px)` }}
          />
        </div>
      )}

      {/* Controls row — container-queried against the chrome band, which is
          the width these controls are actually laid out in. Low-priority
          controls drop out as the tile narrows, in reverse order of how much
          an operator needs them (snapshot outlives PTZ and refresh), and
          below 300px the remaining icons shrink rather than clip, so play,
          mute and fullscreen survive at any size. */}
      <div className="flex items-center gap-2 @max-[300px]:gap-0.5 @max-[300px]:[&_button:not(.menu-item)]:p-1 @max-[300px]:[&_svg]:w-4 @max-[300px]:[&_svg]:h-4">
        {/* Play/Pause */}
        <button
          onClick={isPlaying ? onPause : onPlay}
          className="p-1.5 hover:bg-white/20 rounded transition-colors flex-shrink-0"
          title={isPlaying ? t('video.pause') : t('video.play')}
        >
          {isLoading ? (
            <Loader2 size={20} className="animate-spin" />
          ) : isPlaying ? (
            <Pause size={20} />
          ) : (
            <Play size={20} />
          )}
        </button>

        {/* Skip buttons (playback only) */}
        {!isLive && (
          <>
            <button
              onClick={() => onSeek(Math.max(0, currentTime - 10))}
              className="p-1.5 hover:bg-white/20 rounded transition-colors @max-[220px]:hidden"
              title={t('video.back10')}
            >
              <SkipBack size={18} />
            </button>
            <button
              onClick={() => onSeek(Math.min(duration, currentTime + 10))}
              className="p-1.5 hover:bg-white/20 rounded transition-colors @max-[220px]:hidden"
              title={t('video.forward10')}
            >
              <SkipForward size={18} />
            </button>
          </>
        )}

        {/* Refresh (live only) */}
        {isLive && onRefresh && (
          <button
            onClick={onRefresh}
            className="p-1.5 hover:bg-white/20 rounded transition-colors @max-[260px]:hidden"
            title={t('video.refresh')}
          >
            <RefreshCw size={18} />
          </button>
        )}

        {/* PTZ (live only, PTZ-capable cameras only) */}
        {isLive && onTogglePtz && (
          <button
            onClick={onTogglePtz}
            className={`p-1.5 rounded transition-colors flex-shrink-0 @max-[220px]:hidden ${
              ptzActive ? 'bg-[var(--accent)]/40 text-[var(--accent)]' : 'hover:bg-white/20'
            }`}
            title={t('video.ptz')}
          >
            <Move size={18} />
          </button>
        )}

        {/* Volume. The slider is a thick track with a round handle and the
            level as a number beside it, under a plain arrow: the old 4 px
            line had no handle and the hand cursor sat right on top of it,
            hiding the level being set. */}
        {!noAudio && <div
          ref={volumeRef}
          className="relative flex items-center"
          onMouseEnter={() => {
            volumeHover.current = true
            if (volumeTimeoutRef.current) clearTimeout(volumeTimeoutRef.current)
            setShowVolumeSlider(true)
          }}
          onMouseLeave={() => {
            volumeHover.current = false
            if (volumeDragging.current) return
            volumeTimeoutRef.current = window.setTimeout(() => setShowVolumeSlider(false), 400)
          }}
        >
          <button
            onClick={isMuted ? onUnmute : onMute}
            className="p-1.5 hover:bg-white/20 rounded transition-colors flex-shrink-0"
            title={isMuted ? t('video.unmute') : t('video.mute')}
          >
            {isMuted || volume === 0 ? <VolumeX size={18} /> : <Volume2 size={18} />}
          </button>
          <div className={`flex items-center gap-2 overflow-hidden transition-all duration-200 @max-[420px]:hidden ${showVolumeSlider ? 'w-[7.5rem] ml-1 pr-1' : 'w-0'}`}>
            <input
              type="range"
              min="0"
              max="1"
              step="0.05"
              value={level}
              aria-label={t('video.volume')}
              onChange={(e) => onVolumeChange(parseFloat(e.target.value))}
              onPointerDown={() => {
                volumeDragging.current = true
                const up = () => {
                  volumeDragging.current = false
                  window.removeEventListener('pointerup', up)
                  if (!volumeHover.current) {
                    volumeTimeoutRef.current = window.setTimeout(() => setShowVolumeSlider(false), 400)
                  }
                }
                window.addEventListener('pointerup', up)
              }}
              className="vc-volume flex-1 min-w-0"
              style={{ '--vol': `${Math.round(level * 100)}%` } as React.CSSProperties}
            />
            <span className="w-8 shrink-0 text-right font-mono tabular-nums text-[11px] text-white [text-shadow:0_1px_2px_rgba(0,0,0,0.9)]">
              {Math.round(level * 100)}%
            </span>
          </div>
        </div>}

        {/* Time display (playback only — live state is shown by the corner badge) */}
        {!isLive && (
          <div className="text-xs text-white/80 ml-2 font-mono @max-[280px]:hidden">
            {formatTime(currentTime)} / {formatTime(duration)}
          </div>
        )}

        {/* Spacer */}
        <div className="flex-1 min-w-0" />

        {/* Transport chip (live only). Where there is more than one transport
            this IS the switcher — clicking flips to the next — so the chip
            styling that already made it look like a button is now honest,
            and swapping transport costs one click instead of finding it in a
            menu. That matters when the camera's audio codec rules one of them
            out: AAC cannot travel over WebRTC, so HLS is the one with sound.
            With a single transport there is nothing to switch to, so it drops
            the button styling and renders as a plain status label. */}
        {isLive && streamType && (
          nextStreamType && onStreamTypeChange ? (
            <button
              onClick={() => onStreamTypeChange(nextStreamType)}
              className="text-[10px] font-semibold uppercase tracking-wider text-white bg-white/25 hover:bg-white/35 px-1.5 py-0.5 rounded transition-colors @max-[220px]:hidden"
              title={t('videoControls.switchTransport', { current: streamType.toUpperCase(), next: nextStreamType.toUpperCase() })}
            >
              {streamType}
            </button>
          ) : (
            <span className="text-[10px] font-semibold uppercase tracking-wider text-white/85 px-1 [text-shadow:0_1px_2px_rgba(0,0,0,0.9)] @max-[360px]:hidden">
              {streamType}
            </span>
          )
        )}

        {/* Snapshot */}
        {onSnapshot && (
          <button
            onClick={onSnapshot}
            className="p-1.5 hover:bg-white/20 rounded transition-colors @max-[180px]:hidden"
            title={t('video.snapshot')}
          >
            <Camera size={18} />
          </button>
        )}

        {/* Settings — playback only. Its menu had exactly two sections, one
            gated on live and one on playback, so with the transport switcher
            moved onto the chip a live tile's gear would open an empty menu.
            Speed is the only thing left, and that is playback-only. Dropping
            it from live tiles also hands a control's worth of width back to
            the row, which is scarce on a narrow tile. */}
        {!isLive && (
          <div className="relative @max-[220px]:hidden" ref={settingsRef}>
            <button
              onClick={() => setShowSettings(!showSettings)}
              className="p-1.5 hover:bg-white/20 rounded transition-colors"
              title={t('video.settings')}
            >
              <Settings size={18} />
            </button>
            {showSettings && (
              <div className="absolute bottom-full right-0 mb-2 bg-[var(--panel)] text-[var(--text)] border border-[var(--border)] rounded shadow-lg min-w-[140px] py-1 text-sm">
                {/* Playback speed */}
                {videoRef.current && (
                  <div className="px-3 py-1.5">
                    <div className="text-[10px] uppercase text-[var(--text-dim)] mb-1">{t('video.speed')}</div>
                    {[0.5, 1, 1.5, 2].map((speed) => (
                      <button
                        key={speed}
                        onClick={() => {
                          if (videoRef.current) videoRef.current.playbackRate = speed
                          setShowSettings(false)
                        }}
                        className={`menu-item block w-full text-left px-2 py-1 rounded text-xs ${videoRef.current?.playbackRate === speed ? 'bg-[var(--accent)]/30 text-[var(--accent)]' : 'hover:bg-[var(--panel-2)]'}`}
                      >
                        {speed}x
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* Fullscreen */}
        <button
          onClick={onFullscreen}
          className="p-1.5 hover:bg-white/20 rounded transition-colors flex-shrink-0"
          title={isFullscreen ? t('video.exitFullscreen') : t('video.fullscreen')}
        >
          {isFullscreen ? <Minimize size={18} /> : <Maximize size={18} />}
        </button>
      </div>
    </div>
  )
}
