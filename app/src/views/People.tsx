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

// People — the face directory behind the door. Capability-keyed on
// manifest `provides` ("people"), so any app that recognises faces can
// light this page; today that is the Smart Doorbell.
//
// Everything here goes through the providing app's declared surfaces —
// /state for the live feed and the strangers wall, and its actions for
// the directory (list / enroll / enroll_stranger / update / delete) —
// via core's JWT-only proxy. The page owns no data of its own.
//
// The one workflow this page exists for, and that a generic action form
// cannot give: enrolling a person FROM a snapshot the door already took.
// A stranger on the wall becomes "Priya, contractor, until Friday" in
// one dialog, no photo to go and find.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Camera, Check, Clock, ImagePlus, Pencil, RefreshCw, RotateCcw, ScanFace, Search,
  ShieldAlert, SkipForward, Trash2, Upload, UserPlus, UserRound, Users, VideoOff,
} from 'lucide-react'
import { apiService } from '../lib/apiService'
import { extractApiError } from '../lib/apiError'
import { useSnackbar } from '../components/Snackbar'
import { rich, useTranslation, type Translate } from '../i18n'
import {
  Badge, Button, Card, CardContent, CardHeader, CardTitle,
  EmptyState, ErrorCard, PageHeader, Skeleton,
  type BadgeVariant,
} from '../components/ui'
import { Modal } from '../components/Modal'
import type { RegisteredApp } from './AppCatalog'
import { AppCamerasCard } from './apps/AppCamerasCard'
import { AppConfigureButton, AppPageHeader } from './apps/AppSetup'

export const PEOPLE_CAPABILITY = 'people'

/** The enabled app providing the face directory — capability-keyed. */
export function findPeopleApp(apps: RegisteredApp[] | undefined): RegisteredApp | null {
  return (
    (apps ?? []).find(
      (a) => a.enabled && ((a.manifest as any)?.provides ?? []).includes(PEOPLE_CAPABILITY)
    ) ?? null
  )
}

type Person = {
  person_id: string
  name: string
  category: string
  notes?: string
  valid_until?: string
  expired?: boolean
  thumbnail?: string | null
  /** Face samples the adapter holds for them — more angles, fewer false strangers. */
  samples?: number
  registered_at?: number | null
  last_seen?: number | null
}

type Stranger = {
  id: string; image: string; label: string; time: number
  /** The nearest enrolled face came close: probably someone known, seen badly. Not alerted. */
  uncertain?: boolean
}

type Visit = {
  message: string
  time: number
  level: 'low' | 'high' | string
  camera?: string
  name?: string | null
  category?: string | null
  similarity?: number | null
  /** A near miss the door recorded but did not alert on. */
  uncertain?: boolean
  /** Announced as a stranger first, then matched — one visit, one line, now with the name. */
  corrected?: boolean
}

type CameraHealth = { camera_id: string; status: string; last_frame_age_s: number | null; error?: string | null }

type DoorState = {
  enrolled_faces?: number | null
  visits?: { known: number; unknown: number }
  camera_health?: CameraHealth[]
  stranger_gallery?: Stranger[]
  recent?: Visit[]
}

type CameraRow = { id: number; name: string }

// Fallback vocabulary when the app's list_faces reply predates
// `categories`. Same words the app's manifest declares.
const DEFAULT_CATEGORIES = ['family', 'resident', 'friend', 'staff', 'contractor', 'visitor', 'watchlist']

// Who gets which badge. Watchlist is the one category that alarms.
const CATEGORY_VARIANT: Record<string, BadgeVariant> = {
  family: 'success', resident: 'success', friend: 'success',
  staff: 'info', contractor: 'info', visitor: 'info',
  watchlist: 'destructive',
}

/** A category as the operator reads it. The word itself is the app's
 *  and is what is stored and sent; one the catalogue does not know (an
 *  app's own category) is shown as the app wrote it. */
function categoryLabel(t: Translate, category: string): string {
  const key = `people.category.${category}`
  const text = t(key)
  return text === key ? category : text
}

function ago(t: Translate, ts: number | null | undefined): string {
  if (!ts) return '—'
  const age = Math.max(0, Date.now() / 1000 - ts)
  if (age < 60) return t('people.ago.justNow')
  if (age < 3600) return t('people.ago.minutes', { count: Math.floor(age / 60) })
  if (age < 86400) return t('people.ago.hours', { count: Math.floor(age / 3600) })
  return t('people.ago.days', { count: Math.floor(age / 86400) })
}

function blobToBase64(blob: Blob, t: Translate): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const dataUrl = String(reader.result || '')
      resolve(dataUrl.includes(',') ? dataUrl.split(',', 2)[1] : dataUrl)
    }
    reader.onerror = () => reject(new Error(t('people.couldNotReadImage')))
    reader.readAsDataURL(blob)
  })
}

/* ------------------- Guided capture, this device ------------------- */

// Why a pose sequence rather than one photo.
//
// The adapter matches a face against the best of a person's samples, so
// what limits recognition at a real door is not the quality of one
// portrait but how little of the person it covers. A single front-on
// shot is the pose a door camera almost never gets: people arrive at an
// angle, look at the lock, glance down at a parcel. Enrol four views in
// one sitting and the same person walking up to the porch matches on
// whichever one their head happens to resemble.
//
// Four is a deliberate stopping point. Each pose is another action call
// and another wait, and past roughly four the returns come from
// DIFFERENT LIGHT rather than different angles — which this dialog
// cannot give, because the light here is the light at the operator's
// desk. That is what the strangers wall and "Add a photo" are for: the
// samples that matter most are the ones the door camera takes itself.
const CAPTURE_POSES = [
  { key: 'front', labelKey: 'people.pose.front', hintKey: 'people.pose.frontHint' },
  { key: 'left', labelKey: 'people.pose.left', hintKey: 'people.pose.leftHint' },
  { key: 'right', labelKey: 'people.pose.right', hintKey: 'people.pose.rightHint' },
  { key: 'up', labelKey: 'people.pose.up', hintKey: 'people.pose.upHint' },
] as const

type Shot = { key: string; labelKey: string; b64: string | null; skipped: boolean }

const freshShots = (): Shot[] =>
  CAPTURE_POSES.map((p) => ({ key: p.key, labelKey: p.labelKey, b64: null, skipped: false }))

/** The current video frame as base64 JPEG, downscaled. */
function grabFrame(video: HTMLVideoElement, maxEdge = 1280): string | null {
  const w = video.videoWidth
  const h = video.videoHeight
  // A stream that has not produced a frame yet reports 0x0, and drawing
  // it yields a blank canvas that passes every check we could make here
  // and fails at the adapter as "no face found".
  if (!w || !h) return null
  const scale = Math.min(1, maxEdge / Math.max(w, h))
  const canvas = document.createElement('canvas')
  canvas.width = Math.round(w * scale)
  canvas.height = Math.round(h * scale)
  const ctx = canvas.getContext('2d')
  if (!ctx) return null
  // Deliberately NOT mirrored. The preview below is flipped in CSS,
  // because looking at an unmirrored image of yourself makes it oddly
  // hard to follow "turn left" — but the frame captured here is the
  // true one. Face embeddings are not mirror-invariant, so enrolling
  // flipped samples and then matching the door camera's unflipped
  // footage against them would cost accuracy for the sake of a preview.
  // CSS transforms do not affect drawImage, so this needs no undoing;
  // it needs only to not be "helpfully" flipped to match the preview.
  ctx.drawImage(video, 0, 0, canvas.width, canvas.height)
  const url = canvas.toDataURL('image/jpeg', 0.92)
  return url.includes(',') ? url.split(',', 2)[1] : null
}

/** getUserMedia, with its failures told apart. */
function useDeviceCamera() {
  const { t } = useTranslation()
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const [live, setLive] = useState(false)
  const [starting, setStarting] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const [devices, setDevices] = useState<{ id: string; label: string }[]>([])
  const [deviceId, setDeviceId] = useState<string>('')

  const stop = useCallback(() => {
    // Every track, explicitly. Dropping the reference is not enough:
    // the camera stays on and the indicator light stays lit, which
    // reads as the NVR quietly watching the operator.
    streamRef.current?.getTracks().forEach((t) => t.stop())
    streamRef.current = null
    if (videoRef.current) videoRef.current.srcObject = null
    setLive(false)
  }, [])

  const start = useCallback(async (id?: string) => {
    setProblem(null)
    // No mediaDevices at all means an insecure context in every current
    // browser — http:// on a LAN IP. OpenNVR's own nginx terminates TLS,
    // so the supported setup has this; a reverse proxy in front of it on
    // plain http does not, and the operator needs telling which it is
    // rather than a button that does nothing.
    if (!navigator.mediaDevices?.getUserMedia) {
      setProblem(
        window.isSecureContext === false
          ? t('people.camera.insecure')
          : t('people.camera.unsupported'))
      return
    }
    setStarting(true)
    try {
      stop()
      const stream = await navigator.mediaDevices.getUserMedia({
        video: id
          ? { deviceId: { exact: id }, width: { ideal: 1280 }, height: { ideal: 720 } }
          : { facingMode: 'user', width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      })
      streamRef.current = stream
      if (videoRef.current) {
        videoRef.current.srcObject = stream
        await videoRef.current.play().catch(() => undefined)
      }
      setLive(true)
      // Labels are blank until permission has been granted once, so
      // enumerate AFTER getUserMedia or the picker reads "camera 1".
      try {
        const all = await navigator.mediaDevices.enumerateDevices()
        const cams = all
          .filter((d) => d.kind === 'videoinput')
          .map((d, i) => ({ id: d.deviceId, label: d.label || t('common.cameraN', { id: i + 1 }) }))
        setDevices(cams)
        const active = stream.getVideoTracks()[0]?.getSettings().deviceId
        if (active) setDeviceId(active)
      } catch {
        // A picker we cannot build is not a reason to lose the stream.
      }
    } catch (e) {
      const name = (e as { name?: string } | null)?.name ?? ''
      setProblem(
        name === 'NotAllowedError' || name === 'SecurityError'
          ? t('people.camera.blocked')
          : name === 'NotFoundError' || name === 'OverconstrainedError'
            ? t('people.camera.none')
            : name === 'NotReadableError'
              ? t('people.camera.busy')
              : t('people.camera.failed'))
      stop()
    } finally {
      setStarting(false)
    }
  }, [stop, t])

  // Releasing the camera when the dialog closes is not optional.
  useEffect(() => stop, [stop])

  return { videoRef, live, starting, problem, devices, deviceId, start, stop }
}

/* ----------------------------- Page ----------------------------- */

export function People() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { showSuccess, showError } = useSnackbar()

  const appsQuery = useQuery({
    queryKey: ['apps'],
    queryFn: async () => {
      const { data } = await apiService.getApps()
      return (Array.isArray(data) ? data : []) as RegisteredApp[]
    },
    retry: 0,
  })
  const app = findPeopleApp(appsQuery.data)

  // Live door state — the same key the catalog's status chip uses.
  const statusQuery = useQuery({
    queryKey: ['app-status', app?.id],
    queryFn: async () => {
      const { data } = await apiService.getAppStatus(app!.id)
      return data as { state?: DoorState }
    },
    enabled: Boolean(app),
    retry: 0,
    refetchInterval: 5000,
  })
  const state: DoorState = statusQuery.data?.state ?? {}

  // The directory, through the app's list_faces action.
  const peopleQuery = useQuery({
    queryKey: ['people-directory', app?.id],
    queryFn: async () => {
      const { data } = await apiService.invokeAppAction(app!.id, 'list_faces', {})
      const rows = (data?.results ?? data?.result?.results ?? []) as Person[]
      const categories = (data?.categories ?? data?.result?.categories ?? DEFAULT_CATEGORIES) as string[]
      return { rows, categories }
    },
    enabled: Boolean(app),
    retry: 0,
    // The directory changes when someone here changes it (we invalidate),
    // or when a CLI does — a minute is plenty for that, and each answer
    // carries every avatar.
    refetchInterval: 60_000,
    refetchOnWindowFocus: true,
  })
  const people = peopleQuery.data?.rows ?? []
  const categories = peopleQuery.data?.categories ?? DEFAULT_CATEGORIES

  const camerasQuery = useQuery({
    queryKey: ['cameras'],
    queryFn: async () => {
      const { data } = await apiService.getCameras()
      const list = Array.isArray(data) ? data : (data as any)?.cameras
      return (Array.isArray(list) ? list : []) as CameraRow[]
    },
    enabled: Boolean(app),
    retry: 0,
  })

  const refreshDirectory = () => queryClient.invalidateQueries({ queryKey: ['people-directory', app?.id] })

  // ── Directory filters ──
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState<string>('all')
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return people
      .filter((p) => category === 'all' || p.category === category)
      .filter((p) =>
        !q ||
        p.name.toLowerCase().includes(q) ||
        p.person_id.toLowerCase().includes(q) ||
        (p.notes ?? '').toLowerCase().includes(q)
      )
      .sort((a, b) => a.name.localeCompare(b.name))
  }, [people, search, category])

  const counts = useMemo(() => {
    const c: Record<string, number> = {}
    for (const p of people) c[p.category] = (c[p.category] ?? 0) + 1
    return c
  }, [people])

  // ── Dialogs ──
  const [editor, setEditor] = useState<
    | { mode: 'add' }
    | { mode: 'edit'; person: Person }
    | { mode: 'add-photo'; person: Person }
    | { mode: 'stranger'; stranger: Stranger }
    | null
  >(null)
  const [removing, setRemoving] = useState<Person | null>(null)
  const [viewing, setViewing] = useState<Stranger | null>(null)

  const removeMutation = useMutation({
    mutationFn: async (p: Person) => apiService.invokeAppAction(app!.id, 'delete_face', { person_id: p.person_id }),
    onSuccess: (_d, p) => {
      showSuccess(t('people.removed', { name: p.name }))
      setRemoving(null)
      refreshDirectory()
    },
    onError: (e) => showError(extractApiError(e, t('people.couldNotRemove'))),
  })

  if (!appsQuery.isPending && !app) {
    return (
      <section className="space-y-4">
        <PageHeader title={t('people.title')} description={t('people.description')} />
        <EmptyState
          icon={<UserRound size={28} />}
          title={t('people.noApp')}
          description={t('people.noAppDescription')}
        />
      <AppCamerasCard app={app} />
      </section>
    )
  }

  const cams = state.camera_health ?? []
  const camsOk = cams.filter((c) => c.status === 'ok').length
  const strangers = [...(state.stranger_gallery ?? [])].reverse()
  const visits = [...(state.recent ?? [])].reverse().slice(0, 15)

  return (
    <section className="space-y-4">
      <AppPageHeader
        app={app}
        title={t('people.title')}
        description={t('people.description')}
        actions={
          <>
            <Button size="sm" variant="outline" onClick={() => { refreshDirectory(); statusQuery.refetch() }}>
              <RefreshCw size={14} /> {t('common.refresh')}
            </Button>
            <AppConfigureButton app={app} size="sm" />
            <Button size="sm" variant="primary" onClick={() => setEditor({ mode: 'add' })}>
              <UserPlus size={14} /> {t('people.addPerson')}
            </Button>
          </>
        }
      />

      {/* ── Headline numbers ── */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <Stat icon={<Users size={16} />} value={state.enrolled_faces ?? people.length} label={t('people.stat.enrolled')} />
        <Stat icon={<UserRound size={16} />} value={state.visits?.known ?? 0} label={t('people.stat.knownVisits')} />
        <Stat icon={<ShieldAlert size={16} />} value={state.visits?.unknown ?? 0} label={t('people.stat.strangers')} tone={(state.visits?.unknown ?? 0) > 0 ? 'warn' : undefined} />
        <Stat
          icon={<Camera size={16} />}
          value={cams.length ? `${camsOk}/${cams.length}` : '—'}
          label={t('people.stat.camerasAnswering')}
          tone={cams.length && camsOk < cams.length ? 'bad' : undefined}
        />
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-5 gap-4">
        {/* ── Directory ── */}
        <Card className="xl:col-span-3">
          <CardHeader>
            <Users size={16} className="text-[var(--text-dim)]" />
            <CardTitle>{t('people.directory')}</CardTitle>
            <span className="ml-auto text-xs text-[var(--text-dim)]">{t('people.count', { count: people.length })}</span>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <label className="relative flex-1 min-w-[180px]">
                <Search size={14} className="absolute left-2 top-1/2 -translate-y-1/2 text-[var(--text-dim)]" />
                <input
                  className="w-full pl-7 pr-2 py-1.5 text-sm border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
                  placeholder={t('people.searchPlaceholder')}
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </label>
              <div className="flex flex-wrap gap-1">
                <Chip active={category === 'all'} onClick={() => setCategory('all')}>{t('common.all')}</Chip>
                {categories.map((c) => (
                  <Chip key={c} active={category === c} onClick={() => setCategory(c)}>
                    {categoryLabel(t, c)}{counts[c] ? ` · ${counts[c]}` : ''}
                  </Chip>
                ))}
              </div>
            </div>

            {peopleQuery.isPending ? (
              <div className="space-y-2">
                <Skeleton className="h-12" /><Skeleton className="h-12" /><Skeleton className="h-12" />
              </div>
            ) : peopleQuery.isError ? (
              <ErrorCard
                title={t('people.directoryUnavailable')}
                message={extractApiError(peopleQuery.error, t('people.adapterSilent'))}
                onRetry={() => peopleQuery.refetch()}
              />
            ) : filtered.length === 0 ? (
              <EmptyState
                icon={<UserPlus size={24} />}
                title={people.length === 0 ? t('people.nobodyEnrolled') : t('people.noOneMatches')}
                description={
                  people.length === 0
                    ? t('people.nobodyEnrolledHint')
                    : t('people.noOneMatchesHint')
                }
                action={people.length === 0 ? (
                  <Button size="sm" variant="primary" onClick={() => setEditor({ mode: 'add' })}>
                    <UserPlus size={14} /> {t('people.addPerson')}
                  </Button>
                ) : undefined}
              />
            ) : (
              <ul className="divide-y divide-[var(--border)]">
                {filtered.map((p) => (
                  <li key={p.person_id} className="flex items-center gap-3 py-2">
                    <Avatar src={p.thumbnail} name={p.name} />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium truncate">{p.name}</span>
                        <Badge variant={CATEGORY_VARIANT[p.category] ?? 'neutral'}>{categoryLabel(t, p.category)}</Badge>
                        {p.expired && <Badge variant="critical">{t('people.passExpired')}</Badge>}
                        {!p.expired && p.valid_until && (
                          <span className="text-xs text-[var(--text-dim)] inline-flex items-center gap-1">
                            <Clock size={12} /> {t('people.until', { date: p.valid_until })}
                          </span>
                        )}
                      </div>
                      <div className="text-xs text-[var(--text-dim)] truncate">
                        {p.notes ? <span>{p.notes} · </span> : null}
                        <span title={p.person_id}>{t('people.lastSeen', { when: ago(t, p.last_seen) })}</span>
                        <span title={t('people.samplesTitle')}> · {t((p.samples ?? 1) === 1 ? 'people.photos.one' : 'people.photos.other', { count: p.samples ?? 1 })}</span>
                      </div>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <Button size="sm" variant="ghost" title={t('people.addAPhoto')} onClick={() => setEditor({ mode: 'add-photo', person: p })}>
                        <ImagePlus size={14} />
                      </Button>
                      <Button size="sm" variant="ghost" title={t('common.edit')} onClick={() => setEditor({ mode: 'edit', person: p })}>
                        <Pencil size={14} />
                      </Button>
                      <Button size="sm" variant="ghost" title={t('common.remove')} onClick={() => setRemoving(p)}>
                        <Trash2 size={14} />
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>

        {/* ── At the door ── */}
        <div className="xl:col-span-2 space-y-4">
          <Card>
            <CardHeader>
              <ShieldAlert size={16} className="text-[var(--text-dim)]" />
              <CardTitle>{t('people.strangersAtDoor')}</CardTitle>
              {statusQuery.isFetching && <span className="ml-auto text-xs text-[var(--text-dim)]">{t('common.updating')}</span>}
            </CardHeader>
            <CardContent>
              {strangers.length === 0 ? (
                <div className="text-sm text-[var(--text-dim)] py-4 text-center">
                  {t('people.noStrangers')}
                </div>
              ) : (
                <div className="grid grid-cols-3 sm:grid-cols-4 gap-2">
                  {strangers.map((s, i) => (
                    <button
                      key={s.id ?? i}
                      type="button"
                      className="text-left border border-[var(--border)] bg-[var(--bg-2)] overflow-hidden hover:border-[var(--text-dim)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)] disabled:cursor-default"
                      // An app older than stranger ids can show the wall but
                      // cannot serve the crop behind it.
                      disabled={!s.id}
                      onClick={() => s.id && setViewing(s)}
                      title={s.id ? t('people.reviewOrEnrol') : t('people.updateAppToEnrol')}
                    >
                      <img src={s.image} alt={t('people.unrecognisedFace')} className="w-full h-20 object-cover" loading="lazy" />
                      <div className="px-1.5 py-1 text-[11px] leading-tight">
                        <div className="truncate">{s.label}</div>
                        <div className="flex items-center gap-1 text-[var(--text-dim)]">
                          <span>{ago(t, s.time)}</span>
                          {s.uncertain && (
                            // A near miss: the door held its verdict and did not alert.
                            // Enrolling from this tile is what fixes the next one.
                            <span className="ml-auto text-[var(--warning)]" title={t('people.unclearTitle')}>{t('people.unclear')}</span>
                          )}
                        </div>
                      </div>
                    </button>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <Clock size={16} className="text-[var(--text-dim)]" />
              <CardTitle>{t('people.recentVisitors')}</CardTitle>
            </CardHeader>
            <CardContent>
              {visits.length === 0 ? (
                <div className="text-sm text-[var(--text-dim)] py-4 text-center">{t('people.nobodyYet')}</div>
              ) : (
                <ul className="divide-y divide-[var(--border)] text-sm">
                  {visits.map((v, i) => (
                    <li key={i} className="flex items-center gap-2 py-1.5">
                      <span className={`font-medium ${v.level === 'high' ? 'text-[var(--danger)]' : v.uncertain ? 'text-[var(--warning)]' : 'text-[var(--ok)]'}`}>
                        {v.name ?? (v.uncertain ? t('people.unclearFace') : t('people.unknownVisitor'))}
                      </span>
                      {v.category && <Badge variant={CATEGORY_VARIANT[v.category] ?? 'neutral'}>{categoryLabel(t, v.category)}</Badge>}
                      {v.corrected && <Badge variant="neutral" title={t('people.correctedTitle')}>{t('people.corrected')}</Badge>}
                      <span className="text-[var(--text-dim)] truncate">{v.camera}</span>
                      {typeof v.similarity === 'number' && (
                        <span className="text-xs text-[var(--text-dim)]">{v.similarity.toFixed(2)}</span>
                      )}
                      <span className="ml-auto text-xs text-[var(--text-dim)] shrink-0">{ago(t, v.time)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>

          {cams.some((c) => c.status !== 'ok') && (
            <Card>
              <CardHeader>
                <Camera size={16} className="text-[var(--text-dim)]" />
                <CardTitle>{t('common.cameras')}</CardTitle>
              </CardHeader>
              <CardContent>
                <ul className="text-sm divide-y divide-[var(--border)]">
                  {cams.map((c) => (
                    <li key={c.camera_id} className="flex items-center gap-2 py-1.5">
                      <span className="font-medium">{c.camera_id}</span>
                      <Badge variant={c.status === 'ok' ? 'success' : c.status === 'waiting' ? 'neutral' : c.status === 'stalled' ? 'warning' : 'destructive'}>
                        {c.status}
                      </Badge>
                      <span className="text-xs text-[var(--text-dim)] truncate">{c.error ?? (c.last_frame_age_s != null ? t('people.ago.seconds', { count: c.last_frame_age_s }) : '')}</span>
                    </li>
                  ))}
                </ul>
              </CardContent>
            </Card>
          )}
        </div>
      </div>

      {editor && app && (
        <PersonEditor
          appId={app.id}
          categories={categories}
          cameras={camerasQuery.data ?? []}
          initial={editor}
          onClose={() => setEditor(null)}
          onSaved={(msg) => { showSuccess(msg); setEditor(null); refreshDirectory(); statusQuery.refetch() }}
        />
      )}

      {viewing && app && (
        <StrangerDialog
          appId={app.id}
          stranger={viewing}
          people={people}
          onClose={() => setViewing(null)}
          onEnrol={() => { const s = viewing; setViewing(null); setEditor({ mode: 'stranger', stranger: s }) }}
          onAssigned={(msg) => { showSuccess(msg); setViewing(null); refreshDirectory(); statusQuery.refetch() }}
        />
      )}

      <Modal
        open={Boolean(removing)}
        title={t('people.removeTitle')}
        onClose={() => setRemoving(null)}
        widthClassName="max-w-md"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setRemoving(null)}>{t('common.cancel')}</Button>
            <Button variant="danger" disabled={removeMutation.isPending} onClick={() => removing && removeMutation.mutate(removing)}>
              <Trash2 size={14} /> {t('common.remove')}
            </Button>
          </div>
        }
      >
        {removing && (
          <div className="flex items-center gap-3">
            <Avatar src={removing.thumbnail} name={removing.name} size="lg" />
            <p className="text-sm">
              {rich(t('people.removeBody'), { name: () => <b>{removing.name}</b> })}
            </p>
          </div>
        )}
      </Modal>
    </section>
  )
}

/* --------------------------- Pieces ---------------------------- */

function Stat({ icon, value, label, tone }: { icon: React.ReactNode; value: React.ReactNode; label: string; tone?: 'warn' | 'bad' }) {
  const color = tone === 'bad' ? 'text-[var(--danger)]' : tone === 'warn' ? 'text-[var(--warn)]' : 'text-[var(--text)]'
  return (
    <Card>
      <CardContent className="flex items-center gap-3 py-3">
        <span className="text-[var(--text-dim)]">{icon}</span>
        <div>
          <div className={`text-xl font-semibold leading-none ${color}`}>{value}</div>
          <div className="text-xs text-[var(--text-dim)] mt-1">{label}</div>
        </div>
      </CardContent>
    </Card>
  )
}

/** The pose prompt, the strip of what has been taken, and the controls.
 *  The live video itself lives in the dialog's main preview square. */
function DeviceCapture({
  cam, shots, poseIdx, onCapture, onRetake, onSkip, onPick,
}: {
  cam: ReturnType<typeof useDeviceCamera>
  shots: Shot[]
  poseIdx: number
  onCapture: () => void
  onRetake: (idx: number) => void
  onSkip: () => void
  onPick: (idx: number) => void
}) {
  const { t } = useTranslation()
  const pose = CAPTURE_POSES[poseIdx]
  const done = shots.filter((s) => s.b64).length
  const current = shots[poseIdx]

  if (cam.problem) {
    return (
      <div className="space-y-2">
        <p className="text-[11px] text-[var(--danger)]">{cam.problem}</p>
        <Button size="sm" variant="outline" className="w-full" onClick={() => void cam.start()}>
          <RotateCcw size={14} /> {t('people.tryAgain')}
        </Button>
      </div>
    )
  }

  return (
    <div className="space-y-2">
      {/* What to do now. The count is the honest one — poses with a
          photo on file, not poses stepped past. */}
      <div className="border border-[var(--border)] bg-[var(--bg-2)] px-2 py-1.5">
        <div className="flex items-baseline justify-between gap-2">
          <span className="text-xs font-medium flex items-center gap-1">
            <ScanFace size={13} /> {t(pose.labelKey)}
          </span>
          <span className="text-[10px] text-[var(--text-dim)]">{done}/{CAPTURE_POSES.length}</span>
        </div>
        <p className="text-[11px] text-[var(--text-dim)]">{t(pose.hintKey)}</p>
      </div>

      {/* Every pose, so a bad one can be redone without starting over. */}
      <div className="flex gap-1">
        {shots.map((s, i) => (
          <button
            key={s.key}
            type="button"
            title={s.b64 ? t('people.pose.retakeTitle', { pose: t(s.labelKey) }) : s.skipped ? t('people.pose.skippedTitle', { pose: t(s.labelKey) }) : t(s.labelKey)}
            onClick={() => (s.b64 ? onRetake(i) : onPick(i))}
            className={`relative flex-1 aspect-square rounded border overflow-hidden ${
              i === poseIdx ? 'border-[var(--accent)]' : 'border-[var(--border)]'
            } ${s.b64 ? '' : 'bg-[var(--bg-2)]'}`}
          >
            {s.b64 ? (
              <>
                <img src={`data:image/jpeg;base64,${s.b64}`} alt={t(s.labelKey)} className="w-full h-full object-cover" />
                <Check size={10} className="absolute bottom-0.5 right-0.5 text-[var(--success,#3fb950)]" />
              </>
            ) : (
              <span className="text-[10px] text-[var(--text-dim)] grid place-items-center w-full h-full">
                {s.skipped ? '—' : i + 1}
              </span>
            )}
          </button>
        ))}
      </div>

      {cam.devices.length > 1 && (
        <select
          className="w-full px-2 py-1 text-xs border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
          value={cam.deviceId}
          onChange={(e) => void cam.start(e.target.value)}
        >
          {cam.devices.map((d) => <option key={d.id} value={d.id}>{d.label}</option>)}
        </select>
      )}

      <div className="flex gap-1">
        <Button size="sm" variant="primary" className="flex-1" disabled={!cam.live} onClick={onCapture}>
          <Camera size={14} /> {current?.b64 ? t('people.retake') : t('people.capture')}
        </Button>
        <Button
          size="sm"
          variant="outline"
          title={t('people.skipPose')}
          disabled={poseIdx >= CAPTURE_POSES.length - 1}
          onClick={onSkip}
        >
          <SkipForward size={14} />
        </Button>
      </div>

      <p className="text-[11px] text-[var(--text-dim)]">
        {t('people.fourAngles')}
      </p>
    </div>
  )
}

function Chip({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`px-2 py-1 text-xs rounded-full border transition-colors ${
        active
          ? 'border-[var(--accent)] bg-[var(--accent)]/10 text-[var(--text)]'
          : 'border-[var(--border)] bg-[var(--bg-2)] text-[var(--text-dim)] hover:text-[var(--text)]'
      }`}
    >
      {children}
    </button>
  )
}

function Avatar({ src, name, size = 'md' }: { src?: string | null; name: string; size?: 'md' | 'lg' }) {
  const dim = size === 'lg' ? 'w-16 h-16 text-xl' : 'w-10 h-10 text-sm'
  if (src) {
    return <img src={src} alt={name} className={`${dim} rounded-full object-cover border border-[var(--border)] shrink-0`} />
  }
  const initials = name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]?.toUpperCase()).join('')
  return (
    <div className={`${dim} rounded-full grid place-items-center bg-[var(--bg-2)] border border-[var(--border)] text-[var(--text-dim)] font-medium shrink-0`}>
      {initials || '?'}
    </div>
  )
}

/* ----------------------- Stranger review ------------------------ */

function StrangerDialog({ appId, stranger, people, onClose, onEnrol, onAssigned }: {
  appId: string; stranger: Stranger; people: Person[]
  onClose: () => void; onEnrol: () => void; onAssigned: (message: string) => void
}) {
  const { t } = useTranslation()
  // "This is Alice": the capture joins Alice's samples — the door learns
  // its own angle and light — and the tile leaves the wall.
  const [assignTo, setAssignTo] = useState<string>('')
  const assign = useMutation({
    mutationFn: async () => {
      if (!assignTo) throw new Error(t('people.pickWho'))
      await apiService.invokeAppAction(appId, 'enroll_stranger', { stranger_id: stranger.id, person_id: assignTo })
      const who = people.find((p) => p.person_id === assignTo)?.name ?? assignTo
      return t('people.captureAdded', { who })
    },
    onSuccess: (msg) => onAssigned(msg),
  })
  const sorted = [...people].sort((a, b) => a.name.localeCompare(b.name))
  // The wall carries a small thumbnail; the action returns the real crop.
  const crop = useQuery({
    queryKey: ['stranger-image', appId, stranger.id],
    queryFn: async () => {
      const { data } = await apiService.invokeAppAction(appId, 'stranger_image', { stranger_id: stranger.id })
      const b64 = data?.image ?? data?.result?.image
      return b64 ? `data:image/jpeg;base64,${b64}` : stranger.image
    },
    retry: 0,
    staleTime: 60_000,
  })
  return (
    <Modal
      open
      title={t('people.strangerTitle', { label: stranger.label })}
      onClose={onClose}
      widthClassName="max-w-md"
      footer={
        <div className="flex justify-between gap-2">
          <span className="text-xs text-[var(--text-dim)] self-center">{ago(t, stranger.time)}</span>
          <div className="flex gap-2">
            <Button variant="outline" onClick={onClose}>{t('common.close')}</Button>
            <Button variant="primary" onClick={onEnrol}><UserPlus size={14} /> {t('people.newPerson')}</Button>
          </div>
        </div>
      }
    >
      <div className="space-y-3">
        <img
          src={crop.data ?? stranger.image}
          alt={t('people.unrecognisedFace')}
          className="w-full max-h-72 object-contain border border-[var(--border)] bg-black"
        />
        {sorted.length > 0 && (
          <div className="border border-[var(--border)] bg-[var(--bg-2)] p-2 space-y-1.5">
            <div className="text-xs font-medium">{t('people.alreadyEnrolled')}</div>
            <div className="flex gap-1">
              <select
                className="flex-1 min-w-0 px-2 py-1.5 text-sm border border-[var(--border)] bg-[var(--bg)] text-[var(--text)]"
                value={assignTo}
                onChange={(e) => setAssignTo(e.target.value)}
              >
                <option value="">{t('people.thisIs')}</option>
                {sorted.map((p) => (
                  <option key={p.person_id} value={p.person_id}>{p.name} · {categoryLabel(t, p.category)} · {t((p.samples ?? 1) === 1 ? 'people.photos.one' : 'people.photos.other', { count: p.samples ?? 1 })}</option>
                ))}
              </select>
              <Button size="sm" variant="primary" disabled={!assignTo || assign.isPending} onClick={() => assign.mutate()}>
                <ImagePlus size={14} /> {assign.isPending ? t('people.adding') : t('people.addToThem')}
              </Button>
            </div>
            <p className="text-[11px] text-[var(--text-dim)]">
              {t('people.missedHint')}
              {assign.isError && <span className="text-[var(--danger)]"> {extractApiError(assign.error, t('people.couldNotAdd'))}</span>}
            </p>
          </div>
        )}
        <p className="text-xs text-[var(--text-dim)]">
          {rich(t('people.notEnrolledYet'), { b: (c) => <b>{c}</b> })}
        </p>
      </div>
    </Modal>
  )
}

/* ------------------------ Person editor ------------------------ */

type EditorInitial =
  | { mode: 'add' }
  | { mode: 'edit'; person: Person }
  | { mode: 'add-photo'; person: Person }
  | { mode: 'stranger'; stranger: Stranger }

function PersonEditor({ appId, categories, cameras, initial, onClose, onSaved }: {
  appId: string
  categories: string[]
  cameras: CameraRow[]
  initial: EditorInitial
  onClose: () => void
  onSaved: (message: string) => void
}) {
  const { t } = useTranslation()
  const editing = initial.mode === 'edit' || initial.mode === 'add-photo' ? initial.person : null
  const photoOnly = initial.mode === 'add-photo'
  // A new photo on an existing person ADDS a sample by default; "start
  // over" replaces their set (the haircut case, or a bad first enrolment).
  const [replace, setReplace] = useState(false)
  const [name, setName] = useState(editing?.name ?? '')
  const [category, setCategory] = useState(editing?.category ?? (initial.mode === 'stranger' ? 'visitor' : categories[0] ?? 'family'))
  const [notes, setNotes] = useState(editing?.notes ?? '')
  const [validUntil, setValidUntil] = useState(editing?.valid_until ?? '')
  // Photo: base64 (no data: prefix) + a preview. Not needed for a
  // metadata-only edit, and the stranger flow brings its own crop.
  const [photoB64, setPhotoB64] = useState<string | null>(null)
  const [preview, setPreview] = useState<string | null>(initial.mode === 'stranger' ? initial.stranger.image : editing?.thumbnail ?? null)
  const [photoSource, setPhotoSource] = useState<'upload' | 'camera' | 'device'>('upload')
  const [cameraId, setCameraId] = useState<number | ''>(cameras[0]?.id ?? '')
  const [snapping, setSnapping] = useState(false)
  // Guided capture off the operator's own webcam. `shots` is the whole
  // sequence; `poseIdx` is where they are in it.
  const cam = useDeviceCamera()
  const [shots, setShots] = useState<Shot[]>(freshShots)
  const [poseIdx, setPoseIdx] = useState(0)
  const captured = shots.filter((s) => s.b64)
  const [err, setErr] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => { if (cameraId === '' && cameras[0]) setCameraId(cameras[0].id) }, [cameras, cameraId])

  const needsPhoto = initial.mode === 'add' || (initial.mode === 'edit' && photoB64 !== null)
  const wantsExpiry = category === 'contractor' || category === 'visitor'

  const onFile = async (file: File | undefined) => {
    setErr(null)
    if (!file) return
    if (!file.type.startsWith('image/')) return setErr(t('people.chooseImageFile'))
    if (file.size > 6 * 1024 * 1024) return setErr(t('people.imageTooLarge'))
    try {
      const b64 = await blobToBase64(file, t)
      setPhotoB64(b64)
      setPreview(`data:${file.type};base64,${b64}`)
    } catch (e) {
      setErr(extractApiError(e, t('people.couldNotReadFile')))
    }
  }

  // Switching away from the device releases the camera; the shots taken
  // so far are kept, so flipping to Upload to check something and back
  // does not throw the sequence away.
  const pickSource = (next: 'upload' | 'camera' | 'device') => {
    setErr(null)
    setPhotoSource(next)
    if (next === 'device') void cam.start(cam.deviceId || undefined)
    else cam.stop()
  }

  const capturePose = () => {
    const video = cam.videoRef.current
    if (!video) return
    const b64 = grabFrame(video)
    if (!b64) return setErr(t('people.noFrameYet'))
    setErr(null)
    setShots((prev) => prev.map((s, i) => (i === poseIdx ? { ...s, b64, skipped: false } : s)))
    // The preview follows the last capture, so the operator sees what
    // they just took rather than a live feed they cannot judge.
    setPreview(`data:image/jpeg;base64,${b64}`)
    setPhotoB64(b64)
    setPoseIdx((i) => Math.min(i + 1, CAPTURE_POSES.length - 1))
  }

  const retakePose = (idx: number) => {
    setPoseIdx(idx)
    setShots((prev) => prev.map((s, i) => (i === idx ? { ...s, b64: null, skipped: false } : s)))
  }

  const skipPose = () => {
    setShots((prev) => prev.map((s, i) => (i === poseIdx ? { ...s, skipped: true } : s)))
    setPoseIdx((i) => Math.min(i + 1, CAPTURE_POSES.length - 1))
  }

  const snap = async () => {
    if (cameraId === '') return
    setSnapping(true); setErr(null)
    try {
      const { data } = await apiService.getCameraSnapshot(Number(cameraId))
      const b64 = await blobToBase64(data as Blob, t)
      setPhotoB64(b64)
      setPreview(`data:image/jpeg;base64,${b64}`)
    } catch (e) {
      setErr(extractApiError(e, t('people.couldNotSnapshot')))
    } finally {
      setSnapping(false)
    }
  }

  /** Enrol a captured sequence as one person.
   *
   *  Sequential, and it has to be: a new person's id is derived from
   *  their name by the app (not by us — the slug rules live in Python),
   *  so it is only knowable from the first call's response, and every
   *  later pose appends against it. Firing these in parallel would
   *  either race to create four people or append to an id we guessed.
   *
   *  Partial failure is reported, not hidden and not rolled back. Three
   *  of four poses on file is a usable person and deleting them to
   *  "undo" would be worse than saying so; the count tells the operator
   *  whether to top them up from "Add a photo". */
  const enrolSet = async (images: string[], trimmed: string): Promise<string> => {
    const existing = initial.mode === 'add-photo' || initial.mode === 'edit'
      ? initial.person : null

    if (initial.mode === 'edit') {
      await apiService.invokeAppAction(appId, 'update_face', {
        person_id: initial.person.person_id, name: trimmed, category, notes, valid_until: validUntil,
      })
    }

    // The first pose: creates a new person, or replaces / appends to an
    // existing one exactly as the single-photo path would.
    const firstAppends = existing ? !replace : false
    const { data } = await apiService.invokeAppAction(appId, 'enroll_face', {
      person_id: existing?.person_id ?? '',
      image: images[0],
      append: firstAppends,
      name: existing ? (replace ? trimmed : '') : trimmed,
      category: existing ? (replace ? category : '') : category,
      notes: existing && !replace ? '' : notes,
      valid_until: existing && !replace ? '' : validUntil,
    })

    const personId = String(
      (data as { enrolled?: { person_id?: string } } | undefined)?.enrolled?.person_id
      ?? existing?.person_id ?? '')
    let landed = 1

    // Without an id there is nothing to append to. One pose is enrolled
    // and saying "4 poses" would be a lie.
    if (personId) {
      for (const image of images.slice(1)) {
        try {
          await apiService.invokeAppAction(appId, 'enroll_face', {
            person_id: personId, image, append: true, name: '', category: '',
            notes: '', valid_until: '',
          })
          landed += 1
        } catch {
          // Keep going: a rejected pose is usually "no face found" in
          // that one frame, and the remaining angles are still worth
          // having.
        }
      }
    }

    const who = trimmed || existing?.name || t('people.them')
    if (landed === images.length) {
      return existing && !replace
        ? t('people.saved.addedPhotos', { count: landed, who })
        : t('people.saved.enrolledAngles', { who, count: landed })
    }
    return t(existing && !replace ? 'people.saved.addedPartial' : 'people.saved.enrolledPartial', { who, landed, total: images.length })
  }

  const save = useMutation({
    mutationFn: async () => {
      const trimmed = name.trim()
      if (!trimmed && initial.mode !== 'add-photo') throw new Error(t('people.nameRequired'))
      if (validUntil && !/^\d{4}-\d{2}-\d{2}$/.test(validUntil)) throw new Error(t('people.validUntilDate'))
      if (initial.mode === 'stranger') {
        await apiService.invokeAppAction(appId, 'enroll_stranger', {
          stranger_id: initial.stranger.id, name: trimmed, category, notes, valid_until: validUntil,
        })
        return t('people.saved.enrolledSnapshot', { name: trimmed })
      }
      // A guided sequence goes in as a set. One lone capture falls
      // through to the single-photo paths below, which already do the
      // right thing with it.
      if (photoSource === 'device' && captured.length > 1) {
        return await enrolSet(captured.map((s) => s.b64 as string), trimmed)
      }
      if (initial.mode === 'add-photo') {
        if (!photoB64) throw new Error(t('people.photoNeeded'))
        await apiService.invokeAppAction(appId, 'enroll_face', {
          person_id: initial.person.person_id, image: photoB64, append: !replace,
          name: replace ? trimmed : '', category: replace ? category : '',
        })
        return replace ? t('people.saved.replacedPhotos', { name: initial.person.name }) : t('people.saved.addedPhoto', { name: initial.person.name })
      }
      if (initial.mode === 'edit' && photoB64 === null) {
        await apiService.invokeAppAction(appId, 'update_face', {
          person_id: initial.person.person_id, name: trimmed, category, notes, valid_until: validUntil,
        })
        return t('people.saved.updated', { name: trimmed })
      }
      if (!photoB64) throw new Error(t('people.photoNeeded'))
      if (initial.mode === 'edit') {
        await apiService.invokeAppAction(appId, 'update_face', {
          person_id: initial.person.person_id, name: trimmed, category, notes, valid_until: validUntil,
        })
        await apiService.invokeAppAction(appId, 'enroll_face', {
          person_id: initial.person.person_id, image: photoB64, append: !replace,
          name: trimmed, category, notes, valid_until: validUntil,
        })
        return replace ? t('people.saved.reEnrolled', { name: trimmed }) : t('people.saved.updatedAndPhoto', { name: trimmed })
      }
      await apiService.invokeAppAction(appId, 'enroll_face', {
        name: trimmed, image: photoB64, category, notes, valid_until: validUntil, person_id: '',
      })
      return t('people.saved.enrolled', { name: trimmed })
    },
    onSuccess: (msg) => onSaved(msg),
    onError: (e) => setErr(extractApiError(e, t('people.couldNotSave'))),
  })

  const title = initial.mode === 'add' ? t('people.editor.addTitle')
    : initial.mode === 'edit' ? t('people.editor.editTitle', { name: initial.person.name })
    : initial.mode === 'add-photo' ? t('people.editor.addPhotoTitle', { name: initial.person.name })
    : t('people.editor.strangerTitle', { label: initial.stranger.label })

  return (
    <Modal
      open
      title={title}
      onClose={onClose}
      widthClassName="max-w-2xl"
      footer={
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-[var(--danger)]">{err}</span>
          <div className="flex gap-2">
            <Button variant="outline" onClick={onClose}>{t('common.cancel')}</Button>
            <Button variant="primary" disabled={save.isPending} onClick={() => save.mutate()}>
              {save.isPending ? t('common.saving') : initial.mode === 'edit' ? t('common.save') : initial.mode === 'add-photo' ? t('people.addPhoto') : t('people.enrol')}
            </Button>
          </div>
        </div>
      }
    >
      <div className="grid grid-cols-1 md:grid-cols-5 gap-4">
        {/* ── Photo ── */}
        <div className="md:col-span-2 space-y-2">
          <div className="relative aspect-square w-full border border-[var(--border)] bg-black overflow-hidden grid place-items-center">
            {/* The video element is mounted for the whole life of the
                dialog in device mode rather than swapped in and out:
                remounting it drops srcObject and the stream has to be
                re-acquired, which re-prompts on some browsers. It is
                hidden behind the still while a pose is being reviewed. */}
            {photoSource === 'device' && (
              <video
                ref={cam.videoRef}
                playsInline
                muted
                autoPlay
                aria-label={t('people.deviceLiveView')}
                /* Mirrored for the operator only — grabFrame captures the
                   true, unflipped frame. See its comment. */
                className={`absolute inset-0 w-full h-full object-cover -scale-x-100 ${
                  cam.live ? '' : 'opacity-0'}`}
              />
            )}
            {photoSource === 'device' ? (
              !cam.live && (
                <span className="relative text-xs text-[var(--text-dim)] px-4 text-center">
                  {cam.starting ? t('people.startingCamera')
                    : cam.problem ? <VideoOff size={18} className="mx-auto mb-1" />
                      : t('people.cameraOff')}
                </span>
              )
            ) : preview ? (
              <img src={preview} alt={t('people.faceAlt')} className="w-full h-full object-cover" />
            ) : (
              <span className="text-xs text-[var(--text-dim)] px-4 text-center">{t('people.noPhotoYet')}</span>
            )}
          </div>
          {initial.mode !== 'stranger' && (
            <>
              <div className="flex flex-wrap gap-1">
                <Chip active={photoSource === 'upload'} onClick={() => pickSource('upload')}>{t('common.upload')}</Chip>
                <Chip active={photoSource === 'camera'} onClick={() => pickSource('camera')}>{t('people.source.doorCamera')}</Chip>
                <Chip active={photoSource === 'device'} onClick={() => pickSource('device')}>{t('people.source.thisDevice')}</Chip>
              </div>
              {photoSource === 'device' ? (
                <DeviceCapture
                  cam={cam}
                  shots={shots}
                  poseIdx={poseIdx}
                  onCapture={capturePose}
                  onRetake={retakePose}
                  onSkip={skipPose}
                  onPick={(idx) => setPoseIdx(idx)}
                />
              ) : photoSource === 'upload' ? (
                <>
                  <input ref={fileRef} type="file" accept="image/*" className="hidden" onChange={(e) => onFile(e.target.files?.[0])} />
                  <Button size="sm" variant="outline" className="w-full" onClick={() => fileRef.current?.click()}>
                    <Upload size={14} /> {photoB64 ? t('people.chooseAnother') : t('people.choosePhoto')}
                  </Button>
                </>
              ) : (
                <div className="flex gap-1">
                  <select
                    className="flex-1 min-w-0 px-2 py-1 text-xs border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
                    value={cameraId}
                    onChange={(e) => setCameraId(e.target.value === '' ? '' : Number(e.target.value))}
                  >
                    {cameras.length === 0 && <option value="">{t('people.noCameras')}</option>}
                    {cameras.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select>
                  <Button size="sm" variant="outline" disabled={snapping || cameraId === ''} onClick={snap}>
                    <Camera size={14} /> {snapping ? '…' : t('people.snap')}
                  </Button>
                </div>
              )}
              {initial.mode === 'edit' && photoB64 === null && (
                <p className="text-[11px] text-[var(--text-dim)]">{t((editing?.samples ?? 1) === 1 ? 'people.keeping.one' : 'people.keeping.other', { count: editing?.samples ?? 1 })}</p>
              )}
              {editing && photoB64 !== null && (
                <label className="flex items-start gap-2 text-[11px] text-[var(--text-dim)]">
                  <input type="checkbox" className="mt-0.5" checked={replace} onChange={(e) => setReplace(e.target.checked)} />
                  <span>{t((editing.samples ?? 1) === 1 ? 'people.startOver.one' : 'people.startOver.other', { count: editing.samples ?? 1 })}</span>
                </label>
              )}
            </>
          )}
          <p className="text-[11px] text-[var(--text-dim)]">
            {t('people.bestResults')}
          </p>
        </div>

        {/* ── Details ── */}
        {photoOnly && editing ? (
          <div className="md:col-span-3 space-y-3">
            <div className="flex items-center gap-3">
              <Avatar src={editing.thumbnail} name={editing.name} size="lg" />
              <div>
                <div className="font-medium">{editing.name}</div>
                <div className="text-xs text-[var(--text-dim)]">{categoryLabel(t, editing.category)} · {t((editing.samples ?? 1) === 1 ? 'people.onFile.one' : 'people.onFile.other', { count: editing.samples ?? 1 })}</div>
              </div>
            </div>
            <p className="text-sm text-[var(--text-dim)]">
              {t('people.eachPhoto')}
            </p>
            <p className="text-xs text-[var(--text-dim)]">
              {t('people.tip')}
            </p>
          </div>
        ) : (
        <div className="md:col-span-3 space-y-3">
          <Field label={t('common.name')}>
            <input
              autoFocus
              className="w-full px-2 py-1.5 text-sm border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Alex Rivera" // i18n-ignore (example name)
            />
          </Field>
          <Field label={t('people.field.who')} hint={t('people.field.whoHint')}>
            <div className="flex flex-wrap gap-1">
              {categories.map((c) => (
                <Chip key={c} active={category === c} onClick={() => setCategory(c)}>{categoryLabel(t, c)}</Chip>
              ))}
            </div>
          </Field>
          <Field label={t('people.field.notes')} hint={t('people.field.notesHint')}>
            <input
              className="w-full px-2 py-1.5 text-sm border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder={t('people.field.notesPlaceholder')}
            />
          </Field>
          <Field
            label={t('people.field.validUntil')}
            hint={wantsExpiry
              ? t('people.field.validUntilPassHint')
              : t('people.field.validUntilHint')}
          >
            <input
              type="date"
              className="px-2 py-1.5 text-sm border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
              value={validUntil}
              onChange={(e) => setValidUntil(e.target.value)}
            />
            {validUntil && (
              <Button size="sm" variant="ghost" className="ml-1" onClick={() => setValidUntil('')}>{t('people.clear')}</Button>
            )}
          </Field>
          {category === 'watchlist' && (
            <div className="text-xs border border-[var(--danger)]/40 bg-[var(--danger)]/5 p-2 text-[var(--text)]">
              {rich(t('people.watchlistWarning'), { b: (c) => <b>{c}</b> })}
            </div>
          )}
          {needsPhoto && !photoB64 && initial.mode === 'add' && (
            <p className="text-xs text-[var(--text-dim)]">{t('people.photoRequired')}</p>
          )}
        </div>
        )}
      </div>
    </Modal>
  )
}

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <div className="text-xs font-medium text-[var(--text-dim)] mb-1">{label}</div>
      {children}
      {hint && <div className="text-[11px] text-[var(--text-dim)] mt-1">{hint}</div>}
    </label>
  )
}
