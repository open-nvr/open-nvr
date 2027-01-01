// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/**
 * Publish this device's camera into a webcam camera (/cameras/:cameraId/publish).
 *
 * The browser is the camera: once Started, its webcam is pushed over WHIP
 * into the camera's MediaMTX path, where it is recorded, shown in Live View
 * and analysed like any other camera. The session lives in
 * lib/webcamSessions, not in this page: moving to another page of OpenNVR in
 * this tab keeps publishing (the header shows it), closing the tab stops it —
 * said plainly on the page, because a recorder that silently stops is the
 * worst surprise.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { AlertTriangle, Camera as CameraIcon, Loader2, Mic, MicOff, Play, Square } from 'lucide-react'
import { apiService } from '../lib/apiService'
import { useTranslation, type Translate } from '../i18n'
import { extractApiError } from '../lib/apiError'
import type { PublisherState } from '../lib/whipPublisher'
import { sessionOnDevice, startSession, stopSession, streamDevice, useWebcamSessions } from '../lib/webcamSessions'
import { webcamLabel } from '../components/WebcamOption'
import { Badge, Button, Card, CardContent, EmptyState, PageHeader } from '../components/ui'

const RESOLUTIONS = [
  { label: '480p', width: 854, height: 480 },
  { label: '720p', width: 1280, height: 720 },
  { label: '1080p', width: 1920, height: 1080 },
]
// 15 fps: enough for recording and detection, and it keeps the encoder,
// the upload and the disk at sub-stream levels.
const FPS = 15

function stateBadge(s: PublisherState, t: Translate) {
  switch (s.kind) {
    case 'live':
      return <Badge variant="success">{t('webcamPublisher.state.live')}</Badge>
    case 'connecting':
      return <Badge variant="info">{t('webcamPublisher.state.connecting')}</Badge>
    case 'retrying':
      return <Badge variant="warning">{t('webcamPublisher.state.retrying', { seconds: s.inSeconds })}</Badge>
    case 'error':
      return <Badge variant="destructive">{t('webcamPublisher.state.stopped')}</Badge>
    default:
      return <Badge variant="neutral">{t('webcamPublisher.state.idle')}</Badge>
  }
}

export function WebcamPublisher() {
  const { t } = useTranslation()
  const { cameraId: idParam } = useParams()
  const cameraId = Number(idParam)
  const [camera, setCamera] = useState<{ name: string; source_type?: string } | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)

  // A session already running for this camera (started earlier, then the
  // user browsed away and came back) is shown, not restarted.
  const sessions = useWebcamSessions()
  const session = sessions.find((s) => s.cameraId === cameraId)
  const sessionRef = useRef(session)
  sessionRef.current = session

  const [devices, setDevices] = useState<MediaDeviceInfo[]>([])
  const [deviceId, setDeviceId] = useState<string>(session?.settings.deviceId ?? '')
  const [resolution, setResolution] = useState(session?.settings.resolution ?? '720p')
  const [audio, setAudio] = useState(session?.settings.audio ?? false)
  const [mediaError, setMediaError] = useState<string | null>(null)
  const state: PublisherState = session?.state ?? { kind: 'idle' }

  const videoRef = useRef<HTMLVideoElement | null>(null)
  // The page's own preview, before Start. On Start it is handed to the
  // session, which owns it from then on.
  const previewRef = useRef<MediaStream | null>(null)
  const [hasPicture, setHasPicture] = useState(false)
  // The camera the picture really comes from ("Default camera" resolves).
  const [shownDevice, setShownDevice] = useState('')
  // One webcam feeds one camera: this tab may already stream it elsewhere.
  const running = !!session && state.kind !== 'error'
  const takenBy = running ? undefined : sessionOnDevice(sessions, shownDevice, cameraId)

  const secure = typeof window !== 'undefined' && window.isSecureContext
  const hasMedia = typeof navigator !== 'undefined' && !!navigator.mediaDevices?.getUserMedia

  useEffect(() => {
    let cancelled = false
    apiService.getCamera(cameraId).then(
      (res: any) => { if (!cancelled) setCamera(res?.data ?? null) },
      (e: any) => { if (!cancelled) setLoadError(extractApiError(e, t('webcamPublisher.loadFailed'))) },
    )
    return () => { cancelled = true }
  }, [cameraId, t])

  const show = (stream: MediaStream | null) => {
    setHasPicture(!!stream)
    setShownDevice(streamDevice(stream))
    if (videoRef.current) {
      videoRef.current.srcObject = stream
      if (stream) videoRef.current.play().catch(() => {})
    }
  }

  const stopPreview = () => {
    previewRef.current?.getTracks().forEach((t) => t.stop())
    previewRef.current = null
  }

  // Open the camera with the chosen settings. Device labels are only
  // readable once permission is granted, so the list is refreshed after.
  const openCamera = useCallback(async (): Promise<MediaStream | null> => {
    setMediaError(null)
    const res = RESOLUTIONS.find((r) => r.label === resolution) ?? RESOLUTIONS[1]
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: {
          ...(deviceId ? { deviceId: { exact: deviceId } } : {}),
          width: { ideal: res.width },
          height: { ideal: res.height },
          frameRate: { ideal: FPS, max: FPS },
        },
        audio,
      })
      const list = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'videoinput')
      setDevices(list)
      return stream
    } catch (e: any) {
      setMediaError(
        e?.name === 'NotAllowedError'
          ? t('webcamPublisher.accessBlocked')
          : e?.name === 'NotReadableError'
          ? t('webcamPublisher.inUse')
          : e?.message || t('webcamPublisher.openFailed'),
      )
      return null
    }
  }, [deviceId, resolution, audio, t])

  // The picture: the running session's stream, or the page's own preview.
  // A settings change re-opens the camera; while publishing, the session
  // moves to the new stream (it stops the old one).
  const settingsKey = `${deviceId}|${resolution}|${audio}`
  useEffect(() => {
    if (!secure || !hasMedia || camera?.source_type !== 'publisher') return
    const s = sessionRef.current
    const same = s && `${s.settings.deviceId}|${s.settings.resolution}|${s.settings.audio}` === settingsKey
    if (s && same) {
      show(s.stream)
      return
    }
    let cancelled = false
    void openCamera().then((stream) => {
      if (cancelled || !stream) {
        stream?.getTracks().forEach((t) => t.stop())
        return
      }
      const live = sessionRef.current
      if (live) {
        startSession(cameraId, live.cameraName, stream, { deviceId, resolution, audio }, t)
      } else {
        stopPreview()
        previewRef.current = stream
      }
      show(stream)
    })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settingsKey, secure, hasMedia, camera?.source_type])

  const start = async () => {
    const stream = previewRef.current ?? (await openCamera())
    if (!stream) return
    previewRef.current = null // the session owns it now
    startSession(cameraId, camera?.name ?? t('common.cameraN', { id: cameraId }), stream, { deviceId, resolution, audio }, t)
    show(stream)
  }

  const stop = async () => {
    stopSession(cameraId)
    show(null)
    // Back to a preview, so Start works again without a reload.
    const stream = await openCamera()
    if (stream) {
      previewRef.current = stream
      show(stream)
    }
  }

  // Leaving the page: a preview is released; a running session is not.
  useEffect(() => () => stopPreview(), [])

  const header = (
    <PageHeader
      breadcrumb={<Link to="/cameras" className="hover:underline">{t('common.cameras')}</Link>}
      title={<span className="inline-flex items-center gap-2"><CameraIcon size={18} /> {camera?.name ?? t('webcamPublisher.webcam')}</span>}
      description={t('webcamPublisher.description')}
      actions={stateBadge(state, t)}
    />
  )

  if (loadError) {
    return <div className="p-4">{header}<EmptyState icon={<AlertTriangle size={28} />} title={loadError} /></div>
  }
  if (camera && camera.source_type !== 'publisher') {
    return (
      <div className="p-4">
        {header}
        <EmptyState
          icon={<AlertTriangle size={28} />}
          title={t('webcamPublisher.notWebcamTitle')}
          description={t('webcamPublisher.notWebcamBody')}
        />
      </div>
    )
  }
  if (!secure || !hasMedia) {
    return (
      <div className="p-4">
        {header}
        <EmptyState
          icon={<AlertTriangle size={28} />}
          title={t('webcamPublisher.insecureTitle')}
          description={t('webcamPublisher.insecureBody')}
        />
      </div>
    )
  }

  return (
    <div className="p-4 space-y-4 max-w-4xl">
      {header}

      <div className="p-2 text-sm border border-[var(--warn)] bg-[color-mix(in_oklab,var(--warn)_12%,transparent)] flex items-start gap-2">
        <AlertTriangle size={16} className="shrink-0 mt-0.5 text-[var(--warn)]" />
        <span>
          {t('webcamPublisher.tabWarning')}
        </span>
      </div>

      <Card>
        <CardContent className="space-y-3">
          {/* Height-capped so the controls below stay on screen without scrolling. */}
          <div className="relative bg-black w-full h-[min(50vh,520px)]">
            <video ref={videoRef} muted playsInline className="w-full h-full object-contain" />
            {!hasPicture && !mediaError && (
              <div className="absolute inset-0 flex items-center justify-center text-[var(--text-dim)]">
                <Loader2 className="animate-spin" />
              </div>
            )}
          </div>
          {mediaError && <div className="text-sm text-[var(--danger)]">{mediaError}</div>}
          {takenBy && (
            <div className="flex items-start gap-2 text-sm text-[var(--warn)]">
              <AlertTriangle size={16} className="shrink-0 mt-0.5" />
              <span>
                {t('webcamPublisher.takenBy', { name: takenBy.cameraName })}
              </span>
            </div>
          )}
          {state.kind === 'error' && <div className="text-sm text-[var(--danger)]">{state.reason}</div>}
          {state.kind === 'retrying' && (
            <div className="text-xs text-[var(--text-dim)]">{state.reason}</div>
          )}

          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1 text-xs text-[var(--text-dim)]">
              {t('common.camera')}
              <select
                className="bg-[var(--bg-2)] border border-[var(--border)] px-2 py-1.5 text-sm text-[var(--text)] min-w-[12rem]"
                value={deviceId}
                onChange={(e) => setDeviceId(e.target.value)}
              >
                <option value="">{t('webcamPublisher.defaultCamera')}</option>
                {devices.map((d, i) => (
                  (() => {
                    const other = sessionOnDevice(sessions, d.deviceId, cameraId)
                    const label = webcamLabel(d.label) || t('common.cameraN', { id: i + 1 })
                    return (
                      <option key={d.deviceId || i} value={d.deviceId} disabled={!!other}>
                        {other ? t('webcamPublisher.deviceInUse', { label, camera: other.cameraName }) : label}
                      </option>
                    )
                  })()
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1 text-xs text-[var(--text-dim)]">
              {t('webcamPublisher.quality')}
              <select
                className="bg-[var(--bg-2)] border border-[var(--border)] px-2 py-1.5 text-sm text-[var(--text)]"
                value={resolution}
                onChange={(e) => setResolution(e.target.value)}
              >
                {/* i18n-ignore */}
                {RESOLUTIONS.map((r) => <option key={r.label} value={r.label}>{r.label} · {FPS} fps</option>)}
              </select>
            </label>
            <Button
              onClick={() => setAudio((a) => !a)}
              title={audio ? t('webcamPublisher.micRecorded') : t('webcamPublisher.micOff')}
              aria-pressed={audio}
            >
              {audio ? <Mic size={14} /> : <MicOff size={14} />} {audio ? t('webcamPublisher.soundOn') : t('webcamPublisher.soundOff')}
            </Button>
            <div className="ml-auto">
              {running ? (
                <Button variant="danger" onClick={() => void stop()}><Square size={14} /> {t('common.stop')}</Button>
              ) : (
                <Button variant="primary" onClick={() => void start()} disabled={(!!mediaError && !hasPicture) || !!takenBy}>
                  <Play size={14} /> {t('webcamPublisher.startPublishing')}
                </Button>
              )}
            </div>
          </div>
          {audio && (
            <div className="text-xs text-[var(--text-dim)]">
              {t('webcamPublisher.soundConsent')}
            </div>
          )}
        </CardContent>
      </Card>

    </div>
  )
}
