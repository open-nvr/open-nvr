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

// Search — "find me the red truck at the dock yesterday", over the
// canonical event store.
//
// Three things make this page rather than a box that returns JSON:
//
// 1. The interpretation is shown as chips, and each one can be removed.
//    Natural-language search fails by parsing a query wrongly and then
//    answering confidently with nothing; a chip row turns that dead end
//    into one click. Removing a chip re-runs with parse=false and the
//    remaining chips as explicit filters — the API's own contract.
// 2. Every result is a picture. The visit's best frame is already on
//    disk, chosen at capture time, so a result is recognisable at a
//    glance instead of being a row of text to decode.
// 3. Every result opens the footage. A card links to Recordings at that
//    camera and that instant — the whole point of searching, and the
//    step that used to be left to the operator and a wristwatch.

import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import {
  Camera as CameraIcon, CarFront, Clock, CornerDownLeft, ImageOff, Info, LayoutGrid, List, Mic, Play, Route,
  Search as SearchIcon, Sparkles, Tag, Type, UserRound, X,
  Users,
} from 'lucide-react'
import { api } from '../lib/api'
import { VoiceCapture, blobToBase64, voiceCaptureAvailable } from '../lib/voiceCapture'
import { apiService } from '../lib/apiService'
import { PageTitleBar, TITLE_PANEL_BODY_CLASS } from '../components/ui/layout'
import SearchAnswer, { type SearchAnswerData } from '../components/SearchAnswer'
import { ResultCount } from '../components/SearchCount'
import {
  estimateNote, formatCount, formatResults, type CountKind, type ExactStatus,
} from '../lib/searchCount'
import { AuthedImage } from '../components/AuthedImage'
import { JourneyPanel } from '../components/JourneyPanel'
import { rich, useTranslation, useDateFormat, type DateFormatters, type Translate } from '../i18n'
import { detectionLabel } from '../lib/detectionLabels'
import { Badge, Button, EmptyState, SeverityBadge, Skeleton } from '../components/ui'
import { DataTable, type Column } from '../components/ui/DataTable'
import { Pagination } from '../components/ui/Pagination'
import { SegmentedControl } from '../components/ui/SegmentedControl'

/** One thing the question asked of a skill, and whether this box has it
 *  (services/search_intent.py). `state` is `available`, `never-produced`
 *  (skill here, never assigned to a camera) or `not-on-this-box`. */
type Need = {
  word: string
  kind: string
  skill: string
  state: string
  fallback: string | null
  /** Installed apps whose manifest brings this skill — pick the camera there. */
  apps?: string[]
}
type Interpretation = {
  wants_plate?: boolean
  needs?: Need[]
  labels: string[]
  camera_ids: number[]
  from: string | null
  to: string | null
  text: string
  plate: string
  attrs: string[]
  matched: Record<string, string>
  ignored: string[]
  /** Typed word → the vocabulary word it was read as ("persn" → "person"). */
  corrections?: Record<string, string>
  min_people?: number | null
  source: 'parsed' | 'explicit' | string
  overridden: string[]
}
type SearchAlert = {
  alert_id: string
  fired_at: string | null
  severity: string
  title: string
  description: string | null
  alert_type: string | null
  source_name: string | null
  camera_id: number | null
  camera_name: string | null
}
type Claim = {
  kind: string
  value: string
  confidence: number | null
  task: string | null
  adapter: string | null
}
type Hit = {
  id: number
  camera_id: number
  camera_name: string | null
  label: string | null
  score: number
  started_at: string | null
  ended_at: string | null
  plate_text: string | null
  caption: string | null
  attributes: string | null
  source: string
  event_type: string
  evidence_url: string | null
  claims: Claim[]
  anchor: { camera_id: number; at: string | null; ended_at: string | null }
}
type RelaxHint = {
  /** The server's field name — mapped to a Filters key by RELAXABLE. */
  drop: 'text' | 'when' | 'camera_ids' | 'labels' | 'plate'
  value: string
  would_match: number
  /** "exact", or past the server's count cap an "estimate"/"lower_bound". */
  would_match_kind?: CountKind
}

type SearchResponse = {
  query: string
  interpretation: Interpretation
  results: Hit[]
  count: number
  /** Counted facts about `results` — see components/SearchAnswer. */
  answer?: SearchAnswerData
  total: number
  /** How far `total` can be trusted. Counting stops at `count_cap` so a
   *  big site stays fast: past it `total` is the database's estimate
   *  ("estimate") or the cap itself ("lower_bound" — more than this). */
  total_kind?: CountKind
  count_cap?: number
  /** Present when exact_count=true was asked and could not be honoured:
   *  "timeout" (too many to count in time), "busy" or "error". */
  exact_count?: { status: 'timeout' | 'busy' | 'error' }
  /** Empty result: which ONE chip is responsible, and what dropping it
   *  would find. Empty when there were results, or when no single chip
   *  explains it. */
  relax?: RelaxHint[]
  /** Present when a leftover word was DROPPED to avoid an empty page.
   *  These results are not the search that was typed, so the page owes
   *  the operator a visible say-so and a way back. */
  relaxed?: { dropped: string; without: number; without_kind?: CountKind }
  /** No time in the question: how far back the whole-index search went. */
  scope?: {
    all_time: boolean; oldest: string; days: number; total: number; total_kind?: CountKind
  } | null
  /** The class word was never detected in this window; the rows are the
   *  visits whose frames or captions look most like it. */
  lookalike?: { classes: string[]; what: string } | null
  /** Why the ranking looks the way it does, when a second arm took part
   *  — or why it could not. Absent on a deployment that has never
   *  embedded anything, which is most of them. */
  semantic?: { used: boolean; reason?: string; note?: string; text_total?: number }
  /** App alerts the question's words named (loitering, occupancy, a
   *  package…), in the same window and cameras. Null when the question
   *  named nothing alert-shaped; [] when it did and nothing fired. */
  alerts?: SearchAlert[] | null
  /** What the question needed that the matching visits do not have yet,
   *  and what this search queued to be described now. "Not yet" is a
   *  different answer from "no": an empty page over undescribed visits
   *  must say so, and say when to look again. Null when the question
   *  needed nothing a description would add. */
  pending?: {
    missing: number
    requested: number
    already_queued: number
    eta_s: number
    request_id?: string | null
    capped_at?: number
    needs?: { caption: boolean; kinds: string[] }
  } | null
}

/** The filters the page owns, which are exactly the API's parameters. */
type Filters = {
  labels: string[]
  cameraIds: number[]
  from: string | null
  to: string | null
  text: string
  plate: string
  /** kind:value claims a skill made, ANDed. */
  attrs: string[]
  /** "three people together": at least this many people in frame. */
  minPeople: number | null
}

/** The server names the field; the UI already has a dropper keyed by
 *  Filters. "when" maps to `from` because drop() clears both ends of a
 *  window together — a half-open range is not a thing anyone meant. */
const RELAXABLE: Record<RelaxHint['drop'], { key: keyof Filters; labelKey: string }> = {
  text: { key: 'text', labelKey: 'search.relax.text' },
  when: { key: 'from', labelKey: 'search.relax.when' },
  camera_ids: { key: 'cameraIds', labelKey: 'search.relax.camera' },
  labels: { key: 'labels', labelKey: 'search.relax.object' },
  plate: { key: 'plate', labelKey: 'search.relax.plate' },
}

/** One entry in the people picker — see GET /search/people. */
type Person = { value: string; attr: string; visits: number; last_seen: string | null }

/** The claim kind whose value is a person, spelled the same as the
 *  server's PERSON_KIND. It is a constant here for the same reason it is
 *  one there: this kind is handled differently from every other claim,
 *  because it is the one that is not a search word. */
const PERSON_KIND = 'face_id'

const PAGE_SIZES = [24, 48, 96]
/** The deepest offset /api/v1/search serves (its `skip` limit). Past the
 *  count cap there is no last page to compute, so paging stops here. */
const MAX_SKIP = 100_000

/** Thumbnails or a table — a preference, so it is remembered per browser. */
type View = 'grid' | 'table'
const VIEW_KEY = 'opennvr.search.view'
function storedView(): View {
  try { return localStorage.getItem(VIEW_KEY) === 'table' ? 'table' : 'grid' } catch { return 'grid' }
}

const EXAMPLES = [
  'red truck at the dock yesterday',
  'person in the last 10 minutes',
  'plate ka01ab1234',
  'bicycle last night',
]

function when(iso: string | null, fmt: DateFormatters): string {
  if (!iso) return '—'
  const d = new Date(iso)
  const today = new Date()
  const sameDay = d.toDateString() === today.toDateString()
  const time = fmt.time(d, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  return sameDay ? time : `${fmt.date(d, { day: 'numeric', month: 'short' })} ${time}`
}

function rangeLabel(from: string | null, to: string | null, fmt: DateFormatters, tr: Translate): string {
  if (!from && !to) return ''
  const f = from ? new Date(from) : null
  const t = to ? new Date(to) : null
  const d = (x: Date) => fmt.dateTime(x, {
    day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
  })
  if (f && t) return `${d(f)} → ${d(t)}`
  return f ? tr('search.range.after', { date: d(f) }) : tr('search.range.before', { date: d(t!) })
}

/* ----------------------------- Page ----------------------------- */

export function Search() {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const num = (v: number) => fmt.number(v)
  const [params, setParams] = useSearchParams()
  const [draft, setDraft] = useState(params.get('q') ?? '')
  // The query that has actually been run, and the filters it produced.
  const [sentence, setSentence] = useState(params.get('q') ?? '')
  const [filters, setFilters] = useState<Filters | null>(null)
  const [page, setPage] = useState(0)
  const [exactCount, setExactCount] = useState<
    { key: string; status: ExactStatus; value?: number } | null
  >(null)
  const [pageSize, setPageSize] = useState(PAGE_SIZES[0])
  const [view, setViewState] = useState<View>(storedView)
  const navigate = useNavigate()
  /** The visit whose route is open, if any. */
  const [following, setFollowing] = useState<number | null>(null)
  const boxRef = useRef<HTMLInputElement>(null)

  // A search page that needs a click before you can type is a search page
  // people stop using. Focus only on a cold open: arriving back from a
  // result with a query already in the URL should leave the page scrolled
  // where it was, not yank the caret.
  useEffect(() => {
    if (!params.get('q')) boxRef.current?.focus()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Typing a new sentence puts the page back under the parser's control;
  // editing chips takes it away. That is the whole state machine.
  const editing = filters !== null
  // "Search the letters as typed": the parser read a word as a typo of one
  // it knows; the operator can refuse the correction for this sentence.
  const [literal, setLiteral] = useState(false)
  useEffect(() => { setLiteral(false) }, [sentence])

  const request = useMemo(() => {
    const qs = new URLSearchParams()
    qs.set('limit', String(pageSize))
    qs.set('skip', String(page * pageSize))
    if (literal && !editing) qs.set('correct', 'false')
    if (editing) {
      qs.set('parse', 'false')
      for (const l of filters!.labels) qs.append('label', l)
      for (const c of filters!.cameraIds) qs.append('camera_id', String(c))
      for (const a of filters!.attrs) qs.append('attr', a)
      if (filters!.text) qs.set('text', filters!.text)
      if (filters!.plate) qs.set('plate', filters!.plate)
      if (filters!.minPeople) qs.set('min_people', String(filters!.minPeople))
      if (filters!.from) qs.set('from', filters!.from)
      if (filters!.to) qs.set('to', filters!.to)
    } else if (sentence) {
      qs.set('q', sentence)
    }
    return qs
  }, [editing, filters, sentence, page, pageSize, literal])

  // Names for the camera chip: "Loading dock" says what "1 camera"
  // cannot, and the id alone tells an operator nothing.
  const camerasQuery = useQuery({
    queryKey: ['cameras'],
    queryFn: async () => {
      const { data } = await apiService.getCameras()
      const list = Array.isArray(data) ? data : (data as any)?.cameras
      return (Array.isArray(list) ? list : []) as { id: number; name: string }[]
    },
    retry: 0,
    staleTime: 5 * 60_000,
  })
  const cameraName = (id: number) =>
    camerasQuery.data?.find((c) => c.id === id)?.name ?? `cam${id}`

  // What this deployment can actually describe a visit with. The
  // endpoint asks KAI-C which skills are registered AND healthy, and
  // its docstring has always said the UI should use it "to say what
  // searching by colour or by face would even mean here, instead of
  // offering filters that can never match". Until now nothing did, so
  // the empty state guessed on the operator's behalf.
  const planQuery = useQuery({
    queryKey: ['enrichment-plan'],
    queryFn: async () => {
      const { data } = await api.get('/api/v1/search/enrichment-plan')
      return data as { descriptor_kinds?: string[] }
    },
    retry: 0,
    staleTime: 60_000,
  })
  // undefined = not asked yet or unreachable, which is NOT the same as
  // "this box describes nothing" and must not be rendered as if it were.
  const kinds: string[] | undefined = planQuery.isSuccess
    ? (planQuery.data?.descriptor_kinds ?? [])
    : undefined

  // WHO THIS BOX HAS ACTUALLY RECOGNISED.
  //
  // "was Varun here yesterday" cannot be typed. A name is deliberately
  // kept out of the words a caption search matches (see
  // descriptor_store._UNPROJECTED_KINDS) — projecting it would make any
  // query containing that word match the person, and would widen who can
  // discover the identity from the app that recognised them to anyone
  // with search access. So the name matches nothing, silently, and no
  // amount of rephrasing helps: the box cannot express the question.
  //
  // The filter that answers it, attr=face_id:varun, has worked all
  // along. It was simply unreachable unless you already knew the exact
  // stored value. This list is what turns it into a control.
  const peopleQuery = useQuery({
    queryKey: ['search-people'],
    queryFn: async () => {
      const { data } = await api.get('/api/v1/search/people')
      return (data as { people?: Person[] })?.people ?? []
    },
    retry: 0,
    staleTime: 60_000,
  })
  const people = peopleQuery.data ?? []

  const searchQuery = useQuery({
    queryKey: ['footage-search', request.toString()],
    queryFn: async () => {
      const { data } = await api.get(`/api/v1/search?${request.toString()}`)
      return data as SearchResponse
    },
    retry: 0,
  })

  const data = searchQuery.data
  const interp = data?.interpretation

  // Keep the URL in step with the sentence, so a search can be shared or
  // reloaded. Chip edits deliberately do NOT rewrite it: they are a
  // refinement of this search, not a new one.
  useEffect(() => {
    const current = params.get('q') ?? ''
    if (current !== sentence) {
      const next = new URLSearchParams(params)
      if (sentence) next.set('q', sentence)
      else next.delete('q')
      setParams(next, { replace: true })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sentence])

  // ── Voice: push to talk, transcribed on the box ──
  // Click starts the microphone, click again stops it; the clip goes to
  // /search/transcribe (the box's own STT adapter through KAI-C) and the
  // words land in the box as if typed, with what the read-back changed
  // ("twenty three" → 23) shown once under the field.
  //
  // The state is made unmistakable the way Google's 2025 voice search
  // does it: while listening the whole field glows, live level bars
  // replace the search icon, the placeholder says so, the words appear
  // in the field as they are heard (an interim transcription every two
  // seconds, grey until final), and the one button on the right becomes
  // a large accent "Search". It ends on that click, on Escape, or by
  // itself after 1.8 s of silence once something was said — the
  // end-pointing phones use — with a 20 s cap.
  const [voice, setVoice] = useState<'idle' | 'listening' | 'transcribing'>('idle')
  const [voiceNote, setVoiceNote] = useState<string | null>(null)
  const [voiceLevel, setVoiceLevel] = useState(0)
  const [interim, setInterim] = useState<string | null>(null)
  const captureRef = useRef<VoiceCapture | null>(null)
  const voiceRef = useRef(voice)
  voiceRef.current = voice
  const interimBusy = useRef(false)
  const voiceOk = voiceCaptureAvailable()
  // The box says whether it can transcribe at all (a speech adapter is
  // registered: VOICE_SEARCH=on, or the voice agent). Until it answers,
  // or if it cannot be asked, the microphone shows as before; a clear no
  // hides it — a microphone that said "no speech to text" after you had
  // spoken was the wrong way to find out.
  const sttQuery = useQuery({
    queryKey: ['search-stt-status'],
    queryFn: async () => {
      const { data } = await api.get('/api/v1/search/transcribe/status')
      return data as { available?: boolean; adapter?: string | null }
    },
    staleTime: 5 * 60 * 1000,
    retry: 0,
  })
  const sttOk = sttQuery.data?.available !== false

  const transcribeClip = async (wav: Blob): Promise<{ query: string; transcript: string; changes: string[] } | null> => {
    const audio_b64 = await blobToBase64(wav)
    const { data } = await api.post('/api/v1/search/transcribe', { audio_b64 })
    const query: string = data?.query ?? ''
    const transcript: string = data?.transcript ?? ''
    const changes: string[] = Array.isArray(data?.changes) ? data.changes : []
    return query ? { query, transcript, changes } : null
  }

  const finishVoice = async (cancel = false) => {
    const cap = captureRef.current
    captureRef.current = null
    if (!cap) { setVoice('idle'); return }
    if (cancel) {
      await cap.stop().catch(() => undefined)
      setInterim(null)
      setVoice('idle')
      return
    }
    setVoice('transcribing')
    try {
      const { wav, seconds } = await cap.stop()
      if (seconds < 0.3 || !cap.heardSpeech) { setVoiceNote(t('search.voice.nothing')); setInterim(null); return }
      const got = await transcribeClip(wav)
      if (!got) { setVoiceNote(t('search.voice.nothing')); setInterim(null); return }
      setInterim(null)
      setVoiceNote(got.changes.length ? `${t('search.voice.heard')} “${got.transcript}” · ${got.changes.join(' · ')}` : null)
      run(got.query)
    } catch (err: unknown) {
      const detail = (err as { data?: { detail?: { reason?: string } } })?.data?.detail
      setVoiceNote(detail?.reason === 'no-stt' ? t('search.voice.noStt') : t('search.voice.failed'))
      setInterim(null)
    } finally {
      setVoice('idle')
    }
  }

  const startVoice = async () => {
    setVoiceNote(null)
    setInterim(null)
    const cap = new VoiceCapture()
    try {
      await cap.start()
    } catch {
      setVoiceNote(t('search.voice.micDenied'))
      return
    }
    captureRef.current = cap
    setVoice('listening')
    const startedAt = performance.now()
    let lastInterimAt = startedAt
    const tick = window.setInterval(() => {
      if (captureRef.current !== cap || voiceRef.current !== 'listening') { window.clearInterval(tick); return }
      setVoiceLevel(cap.level)
      const now = performance.now()
      // End by itself: something was said, then 1.8 s of quiet; or 20 s in all.
      if ((cap.heardSpeech && now - cap.lastSpeechAt > 1800) || now - startedAt > 20000) {
        window.clearInterval(tick)
        void finishVoice()
        return
      }
      // The words as they are heard: the whole clip so far, every two
      // seconds, one request in flight at a time.
      if (cap.heardSpeech && now - lastInterimAt > 2000 && !interimBusy.current) {
        lastInterimAt = now
        interimBusy.current = true
        const { wav } = cap.snapshot()
        transcribeClip(wav)
          .then((got) => { if (captureRef.current === cap && got) setInterim(got.transcript) })
          .catch(() => undefined)
          .finally(() => { interimBusy.current = false })
      }
    }, 100)
  }

  const toggleVoice = async () => {
    if (voice === 'transcribing') return
    if (voice === 'listening') { await finishVoice(); return }
    await startVoice()
  }

  useEffect(() => {
    if (voice !== 'listening') return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.preventDefault(); void finishVoice(true) } }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [voice])

  const run = (text: string) => {
    setSentence(text)
    setDraft(text)
    setFilters(null)      // a new sentence hands control back to the parser
    setPage(0)
  }

  /** Start editing from whatever is on screen now. */
  const asFilters = (): Filters => ({
    labels: [...(interp?.labels ?? [])],
    cameraIds: [...(interp?.camera_ids ?? [])],
    from: interp?.from ?? null,
    to: interp?.to ?? null,
    text: interp?.text ?? '',
    plate: interp?.plate ?? '',
    attrs: [...(interp?.attrs ?? [])],
    minPeople: interp?.min_people ?? null,
  })

  const drop = (part: keyof Filters, value?: string) => {
    const base = editing ? { ...filters! } : asFilters()
    if (part === 'labels') base.labels = []
    if (part === 'cameraIds') base.cameraIds = []
    if (part === 'text') base.text = ''
    if (part === 'plate') base.plate = ''
    if (part === 'minPeople') base.minPeople = null
    if (part === 'from' || part === 'to') { base.from = null; base.to = null }
    // One claim at a time: dropping "colour:red" must not also drop
    // "vehicle_type:van" that is narrowing the same search.
    if (part === 'attrs') base.attrs = base.attrs.filter((a) => a !== value)
    setFilters(base)
    setPage(0)
  }

  /** "Every other red van" — refine by something a skill actually saw. */
  const addAttr = (claim: Claim) => {
    const pair = `${claim.kind}:${claim.value}`
    const base = editing ? { ...filters! } : asFilters()
    if (!base.attrs.includes(pair)) base.attrs = [...base.attrs, pair]
    setFilters(base)
    setPage(0)
  }

  /** Pick a person, or clear the pick.
   *
   *  ONE at a time, deliberately. The attr filter ANDs, and a visit is
   *  one object: two names required at once describes a visit claimed to
   *  be two people, which is all but never a row. Adding rather than
   *  replacing would quietly guarantee an empty page and look like "she
   *  was never here". */
  const setPerson = (value: string) => {
    const base = editing ? { ...filters! } : asFilters()
    base.attrs = base.attrs.filter((a) => !a.startsWith(`${PERSON_KIND}:`))
    if (value) {
      base.attrs = [...base.attrs, `${PERSON_KIND}:${value}`]
      // And the name stops being a word. It is still sitting in the text
      // filter if that is how it got typed, where it matches nothing and
      // ANDs the whole search down to an empty page — so switching to
      // the filter that works while leaving the one that cannot would
      // answer "was Varun here" with "no" a second time.
      const parts = new Set(value.split(/[^a-z0-9]+/).filter(Boolean))
      base.text = base.text
        .split(/\s+/)
        .filter((w) => w && !parts.has(w.toLowerCase()))
        .join(' ')
    }
    setFilters(base)
    setPage(0)
  }

  /** Whoever the running search is filtered to, read back off the
   *  interpretation so the control shows the state of the QUERY rather
   *  than a copy of it that can drift. */
  const pickedPerson =
    (interp?.attrs ?? [])
      .find((a) => a.startsWith(`${PERSON_KIND}:`))
      ?.slice(PERSON_KIND.length + 1) ?? ''

  const results = data?.results ?? []
  const relax = data?.relax ?? []
  const relaxed = data?.relaxed
  const pending = data?.pending
  const semantic = data?.semantic
  // An exact count the operator asked for, for THIS request only: any
  // change to the search makes it stale, so it is keyed by the request.
  const requestKey = request.toString()
  const exactHere = exactCount?.key === requestKey ? exactCount : null
  const counted = exactHere?.status === 'done' && exactHere.value !== undefined
  const total = counted ? exactHere.value! : (data?.total ?? 0)
  const totalKind: CountKind = counted ? 'exact' : (data?.total_kind ?? 'exact')
  const pages = Math.ceil(total / pageSize)
  // Past the count cap there is no last page to compute: Next is offered
  // while pages come back full, up to the deepest offset the API serves.
  const hasNext = results.length === pageSize && (page + 1) * pageSize < MAX_SKIP

  const countExactly = async () => {
    if (exactHere?.status === 'counting') return
    const key = requestKey
    setExactCount({ key, status: 'counting' })
    const qs = new URLSearchParams(request)
    // The same search, asked only for its count: one row, nothing queued
    // for description, no re-rank.
    qs.set('exact_count', 'true')
    qs.set('limit', '1')
    qs.set('skip', '0')
    qs.set('describe', 'false')
    qs.set('rerank', '0')
    try {
      const { data: r } = await api.get(`/api/v1/search?${qs.toString()}`)
      const res = r as SearchResponse
      setExactCount(res.total_kind === 'exact' || !res.total_kind
        ? { key, status: 'done', value: res.total }
        : { key, status: res.exact_count?.status ?? 'error' })
    } catch {
      setExactCount({ key, status: 'error' })
    }
  }
  const nothingAsked = !sentence && !editing

  // A NAME TYPED INTO THE BOX IS A QUESTION THAT CANNOT BE ANSWERED.
  //
  // It goes to the text filter, the text filter matches words a skill
  // wrote, and a name is never one of those. The result is an empty page
  // — or, worse, a page relaxed past the name, which reads as "here is
  // everything, and she is not in it". Both say "she was never here"
  // when the truth is "you cannot ask that way".
  //
  // So when the words this search used, or the ones it had to drop,
  // carry a name this box knows, say so and offer the filter that works.
  // Matching on all of a name's parts rather than the whole string is
  // what makes "was varun singh here" and "varun" both land.
  const typedName = useMemo(() => {
    if (people.length === 0) return null
    const words = new Set(
      `${interp?.text ?? ''} ${relaxed?.dropped ?? ''} ${(interp?.ignored ?? []).join(' ')}`
        .toLowerCase()
        .split(/[^a-z0-9]+/)
        .filter(Boolean),
    )
    if (words.size === 0) return null
    return (
      people.find((p) => {
        const parts = p.value.split(/[^a-z0-9]+/).filter(Boolean)
        return parts.length > 0 && parts.every((part) => words.has(part))
      }) ?? null
    )
  }, [people, interp?.text, interp?.ignored, relaxed?.dropped])

  // WHAT THIS BOX CAN ANSWER, not what deployments in general can.
  //
  // The old sentence said "a deployment with no captioner can search
  // classes, cameras, times and plates, but not colours" — true, and
  // useless, because it never said which kind of deployment this is.
  // An operator reading it cannot tell whether their search failed
  // because nothing was red or because nothing here has ever looked at
  // a colour. Those are opposite answers.
  //
  // kinds === undefined means the registry could not be asked. That is
  // a third state and gets the old wording: claiming a box describes
  // nothing because KAI-C was briefly unreachable would be a worse lie
  // than the vague one.
  // face_id is a kind this box can produce, and it is NOT something to
  // type — listing it among the words to try sends the operator back to
  // the query that cannot work. It gets its own sentence pointing at the
  // control that does, and the rest are said in words rather than in
  // column names.
  const sayable = (kinds ?? [])
    .filter((k) => k !== PERSON_KIND)
    .map((k) => k.replace(/_/g, ' '))
  const recognisesPeople = (kinds ?? []).includes(PERSON_KIND)
  const pickerHint = recognisesPeople && people.length > 0
    ? ` ${t('search.empty.pickerHint')}`
    : ''
  const emptyReason =
    kinds === undefined
      ? t('search.empty.generic')
      : sayable.length === 0
        ? `${t('search.empty.noDescriber')}${pickerHint}`
        : `${t('search.empty.withKinds', { kinds: sayable.join(', ') })}${pickerHint}`

  const chips = interp
    ? [
        interp.labels.length > 0 && {
          key: 'labels' as const,
          icon: <Tag size={12} />,
          label: interp.labels.map((l) => detectionLabel(t, l)).join(` ${t('search.chip.or')} `),
          title: t('search.chip.labelsTitle'),
        },
        interp.camera_ids.length > 0 && {
          key: 'cameraIds' as const,
          icon: <CameraIcon size={12} />,
          label: interp.camera_ids.length === 1
            ? cameraName(interp.camera_ids[0])
            : t('search.chip.cameras', { count: interp.camera_ids.length }),
          title: interp.camera_ids.map(cameraName).join(', '),
        },
        (interp.from || interp.to) && {
          key: 'from' as const,
          icon: <Clock size={12} />,
          // Your word, not the machine's expansion of it: "yesterday" is
          // what you typed and what you would edit, and the range it
          // became is one hover away.
          label: interp.matched?.when || rangeLabel(interp.from, interp.to, fmt, t),
          title: interp.matched?.when
            ? `"${interp.matched.when}" = ${rangeLabel(interp.from, interp.to, fmt, t)}`
            : t('search.chip.timeTitle'),
        },
        interp.text && {
          key: 'text' as const,
          icon: <Type size={12} />,
          label: `"${interp.text}"`,
          title: t('search.chip.textTitle'),
        },
        ...(interp.attrs ?? []).map((pair) => {
          const person = pair.startsWith(`${PERSON_KIND}:`)
          return {
            key: 'attrs' as const,
            value: pair,
            icon: person ? <UserRound size={12} /> : <Sparkles size={12} />,
            label: pair.split(':').slice(1).join(':'),
            title: person
              ? t('search.chip.personTitle')
              : `${pair.split(':')[0].replace(/_/g, ' ')}: ${pair.split(':').slice(1).join(':')}`,
          }
        }),
        interp.plate && {
          key: 'plate' as const,
          icon: <CarFront size={12} />,
          label: interp.plate,
          title: t('search.chip.plateTitle'),
        },
        interp.min_people && interp.min_people > 1 && {
          key: 'minPeople' as const,
          icon: <Users size={12} />,
          label: t('search.chip.peopleTogether', { count: interp.min_people }),
          title: interp.matched?.count
            ? t('search.chip.peopleTitleMatched', { word: interp.matched.count, count: interp.min_people })
            : t('search.chip.peopleTitle', { count: interp.min_people }),
        },
      ].filter(Boolean) as {
        key: keyof Filters; value?: string; icon: React.ReactNode; label: string; title: string
      }[]
    : []

  // Notices sit between the box and the results, one line each. They used
  // to be stacked paragraphs that pushed the results off the screen; the
  // honesty they carry is kept, the length is not.
  const notices: { key: string; tone: 'info' | 'warn'; icon: React.ReactNode; text: React.ReactNode; action?: React.ReactNode }[] = []
  if (typedName && typedName.value !== pickedPerson) {
    notices.push({
      key: 'typed-name',
      tone: 'info',
      icon: <UserRound size={13} />,
      text: rich(t('search.notice.typedName'), { name: () => <b>{typedName.value}</b> }),
      action: (
        <Button variant="outline" size="sm" onClick={() => setPerson(typedName.value)}>
          {t('search.notice.showPerson', { name: typedName.value, count: typedName.visits })}
        </Button>
      ),
    })
  }
  for (const n of (interp?.needs ?? []).filter((x) => x.state !== 'available')) {
    // The state's own line names what would make the word EXACT: an
    // app to turn on, a setting (people descriptions), or nothing on
    // this box. With a captioner the word is already matched from the
    // scene descriptions — "blue kurta" in the caption was found while
    // the old notice said blue could not be searched — so that case is
    // an info note that leads with the match, not a warning.
    const stateKey = n.state === 'never-produced' && (n.apps?.length ?? 0) > 0
      ? 'search.needs.never-produced-app'
      : `search.needs.${n.state}`
    const vars = {
      word: n.word,
      kind: t(`search.kind.${n.kind}`),
      skill: t(`search.skill.${n.skill}`),
      apps: (n.apps ?? []).join(', '),
    }
    const captioned = n.fallback === 'captions'
    notices.push({
      key: `need:${n.kind}:${n.word}`,
      tone: captioned ? 'info' : 'warn',
      icon: <Sparkles size={13} />,
      text: captioned
        ? <>{t('search.needs.captioned', vars)} {t(`${stateKey}.exact`, vars)}</>
        : <>{t(stateKey, vars)}</>,
    })
  }
  if (interp?.wants_plate) {
    notices.push({ key: 'plate', tone: 'info', icon: <CarFront size={13} />, text: t('search.needs.wantsPlate') })
  }
  // A question with no time searches everything the box holds. Cheap for
  // the database, expensive for the person scrolling: say how far back it
  // reached and offer the usual windows in one click. An explicit window
  // (even an edited one) means the operator chose, so no notice.
  if (data?.scope?.all_time && data.scope.days > 1 && !(editing && filters?.from)) {
    const narrow = (days: number) => {
      const base = editing ? { ...filters! } : asFilters()
      const now = new Date()
      base.from = new Date(now.getTime() - days * 86400000).toISOString()
      base.to = null
      setFilters(base)
      setPage(0)
    }
    notices.push({
      key: 'scope',
      tone: 'info',
      icon: <Clock size={13} />,
      text: t('search.notice.scope', {
        days: data.scope.days,
        count: formatCount(num, counted ? total : data.scope.total, counted ? 'exact' : data.scope.total_kind),
      }),
      action: (
        <span className="flex gap-1">
          <Button variant="outline" size="sm" onClick={() => narrow(1)}>{t('search.notice.last24h')}</Button>
          <Button variant="outline" size="sm" onClick={() => narrow(7)}>{t('search.notice.days7')}</Button>
          <Button variant="outline" size="sm" onClick={() => narrow(30)}>{t('search.notice.days30')}</Button>
        </span>
      ),
    })
  }
  // A word read as a typo of one the box knows: said, with the way back.
  const corrections = Object.entries(interp?.corrections ?? {})
  if (corrections.length > 0 && !editing) {
    notices.push({
      key: 'corrected',
      tone: 'info',
      icon: <Info size={13} />,
      text: rich(t('search.notice.corrected'), {
        list: () => corrections.map(([from, to], i) => (
          <span key={from}>{i > 0 ? ', ' : ''}{rich(t('search.notice.correctedPair'), { from: () => <b>{from}</b>, to: () => <b>{to}</b> })}</span>
        )),
      }),
      action: (
        <Button variant="outline" size="sm" onClick={() => setLiteral(true)}>
          {t('search.notice.asTyped')}
        </Button>
      ),
    })
  }
  if (interp && interp.ignored.length > 0) {
    notices.push({
      key: 'ignored',
      tone: 'info',
      icon: <Info size={13} />,
      text: t('search.notice.skipped', { words: interp.ignored.join(', ') }),
    })
  }
  // The class word was never detected; these rows LOOK like it (frames and
  // captions). Said as a warning, with the strict search one click away.
  if (data?.lookalike && results.length > 0 && !editing) {
    const classes = data.lookalike.classes
    const lookalikeWhat = data.lookalike.what
    notices.push({
      key: 'lookalike',
      tone: 'warn',
      icon: <Sparkles size={13} />,
      text: rich(t('search.notice.lookalike'), { what: () => <b>{detectionLabel(t, lookalikeWhat)}</b> }),
      action: (
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            const base = asFilters()
            base.labels = classes
            setFilters(base)
            setPage(0)
          }}
        >
          {t('search.notice.onlyDetected', { what: detectionLabel(t, lookalikeWhat) })}
        </Button>
      ),
    })
  }
  // THESE ARE NOT THE SEARCH THAT WAS TYPED. The server drops a leftover
  // word rather than showing a blank page for a sentence it mostly
  // understood; the operator is told, and gets the strict search back in
  // one click — an explicit `text` is never dropped.
  if (relaxed && results.length > 0) {
    notices.push({
      key: 'relaxed',
      tone: 'warn',
      icon: <Info size={13} />,
      text: rich(t('search.notice.relaxed', { count: formatCount(num, relaxed.without, relaxed.without_kind) }), {
        b: (c) => <b>{c}</b>,
        dropped: () => <b>{relaxed.dropped}</b>,
      }),
      action: (
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            const base = editing ? { ...filters! } : asFilters()
            base.text = relaxed.dropped
            setFilters(base)
            setPage(0)
          }}
        >
          {t('search.notice.searchOnly', { word: relaxed.dropped })}
        </Button>
      ),
    })
  }
  // NOT YET IS NOT NO. The question needed a description the matching
  // visits do not have; the server queued them to be described now.
  // Say how many and roughly when, and give the operator the refetch.
  if (pending && pending.missing > 0 && pending.requested + pending.already_queued > 0) {
    const queued = pending.requested + pending.already_queued
    const eta =
      pending.eta_s >= 90
        ? t('search.pending.minutes', { n: Math.max(1, Math.round(pending.eta_s / 60)) })
        : t('search.pending.seconds', { n: Math.max(5, Math.round(pending.eta_s / 5) * 5) })
    notices.push({
      key: 'pending',
      tone: 'info',
      icon: <Clock size={13} />,
      text: t(pending.missing > queued ? 'search.pending.describingSome' : 'search.pending.describing', {
        missing: pending.missing,
        queued,
        eta,
      }),
      action: (
        <Button variant="outline" size="sm" onClick={() => void searchQuery.refetch()}>
          {t('search.pending.checkAgain')}
        </Button>
      ),
    })
  }
  // Only when vectors exist here and the query could not use them — a
  // permanent banner about a feature nobody switched on would be noise.
  if (semantic && semantic.used === false && semantic.reason === 'embedder-unreachable') {
    notices.push({
      key: 'semantic',
      tone: 'warn',
      icon: <Info size={13} />,
      text: t('search.notice.semanticOffline'),
    })
  }

  const setView = (v: View) => {
    setViewState(v)
    try { localStorage.setItem(VIEW_KEY, v) } catch { /* private window */ }
  }

  const openRecording = (h: Hit) => {
    navigate(recordingHref(h))
  }

  const toolbar = (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-2 text-xs">
      <span className="font-medium text-[var(--text)]">
        {searchQuery.isPending ? t('search.searching') : (
          <ResultCount
            value={total}
            kind={totalKind}
            status={exactHere?.status}
            onCountExactly={countExactly}
          />
        )}
      </span>
      {results.length > 0 && (
        <SearchAnswer answer={data?.answer} totalText={formatCount(num, total, totalKind)} />
      )}
      <span className="ml-auto flex items-center gap-2">
        {searchQuery.isFetching && !searchQuery.isPending && (
          <span className="text-[var(--text-dim)]">{t('search.updating')}</span>
        )}
        <SegmentedControl<View>
          label={t('common.view')}
          value={view}
          onChange={setView}
          options={[
            { value: 'grid', label: <LayoutGrid size={14} />, title: t('search.view.thumbnails') },
            { value: 'table', label: <List size={14} />, title: t('search.view.table') },
          ]}
        />
      </span>
    </div>
  )

  const footer = pages > 0 ? (
    <Pagination
      page={page + 1}
      pageSize={pageSize}
      total={totalKind === 'exact' ? total : undefined}
      hasNext={hasNext}
      rowCount={results.length}
      pageSizeOptions={PAGE_SIZES}
      onPageChange={(p) => setPage(p - 1)}
      onPageSizeChange={(n) => { setPageSize(n); setPage(0) }}
      isFetching={searchQuery.isFetching}
      label={t('search.resultsNoun')}
    />
  ) : null

  const emptyBody = searchQuery.isError ? (
    <EmptyState
      icon={<SearchIcon size={24} />}
      title={t('search.failed')}
      description={t('search.failedBody')}
      action={<Button variant="outline" onClick={() => searchQuery.refetch()}>{t('shared.tryAgain')}</Button>}
    />
  ) : (
    <div className="space-y-3">
      <EmptyState
        icon={<SearchIcon size={24} />}
        title={nothingAsked ? t('search.startTitle') : t('search.noneTitle')}
        description={
          nothingAsked
            ? t('search.startBody')
            : relax.length > 0
              ? t('search.relaxBody')
              : chips.length > 1
                ? t('search.tooNarrowBody')
                : emptyReason
        }
      />
      {/* The server already counted what dropping each chip would find,
          so the operator does not have to guess which one to remove. */}
      {relax.length > 0 && (
        <div className="flex flex-wrap items-center justify-center gap-2">
          {relax.map((hint) => {
            const spec = RELAXABLE[hint.drop]
            if (!spec) return null
            return (
              <Button
                key={hint.drop}
                variant="outline"
                onClick={() => drop(spec.key)}
                title={estimateNote(t, hint.would_match_kind)}
              >
                {hint.value
                  ? t('search.relax.value', { value: hint.value, results: formatResults(t, num, hint.would_match, hint.would_match_kind) })
                  : t(spec.labelKey, { results: formatResults(t, num, hint.would_match, hint.would_match_kind) })}
              </Button>
            )
          })}
        </div>
      )}
    </div>
  )

  const shell = 'flex min-h-0 flex-1 flex-col border border-[var(--border)] bg-[var(--panel-2)]'

  return (
    // Bounded to the viewport, like Live View: the page itself never
    // scrolls; the results do, under a toolbar and pager that stay put.
    // 5rem = the 3rem top bar + the shell's p-4.
    <section className="flex h-[calc(100vh-5rem)] min-h-[480px] flex-col gap-2">
      <div className="shrink-0 border border-[var(--border)] bg-[var(--panel-2)]">
        <PageTitleBar icon={<SearchIcon size={16} />} title={t('search.title')} description={t('search.description')} />

        {/* ── The box ── */}
        {/* Title and field in one panel: the title is the panel's header, the
            field its body, so the two no longer read as the same control. The
            submit sits inside the field's end as a quiet Enter key — the box is
            the control, not a button beside it. */}
        <div className={`space-y-2 ${TITLE_PANEL_BODY_CLASS}`}>
          <form
            className="flex items-stretch"
            onSubmit={(e) => { e.preventDefault(); run(draft.trim()) }}
          >
            <div className="relative min-w-0 flex-1">
              {voice === 'listening' ? (
                <span
                  aria-hidden
                  className="pointer-events-none absolute left-3 top-1/2 flex h-4 -translate-y-1/2 items-end gap-[2px]"
                >
                  {[0.55, 0.85, 1, 0.7, 0.45].map((k, i) => (
                    <span
                      key={i}
                      className="w-[3px] rounded-sm bg-[var(--accent)] transition-[height] duration-100"
                      style={{ height: `${Math.max(3, Math.min(16, 3 + voiceLevel * 40 * k))}px` }}
                    />
                  ))}
                </span>
              ) : (
                <SearchIcon
                  size={15}
                  className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--text-dim)]"
                />
              )}
              <input
                ref={boxRef}
                value={voice === 'listening' ? (interim ?? '') : draft}
                readOnly={voice === 'listening'}
                onChange={(e) => setDraft(e.target.value)}
                placeholder={voice === 'listening' ? (interim ? '' : t('search.voice.listening')) : voice === 'transcribing' ? t('search.voice.transcribing') : t('search.placeholder')}
                aria-label={t('search.title')}
                aria-live={voice === 'listening' ? 'polite' : undefined}
                className={`h-9 w-full border bg-[var(--bg-2)] pl-9 text-[13px] outline-none transition-[border-color,box-shadow] placeholder:text-[color-mix(in_oklab,var(--text-dim)_50%,transparent)] focus:border-[var(--accent)] focus:placeholder:text-[color-mix(in_oklab,var(--text-dim)_20%,transparent)] ${
                  voice === 'listening'
                    ? 'border-[var(--accent)] pr-28 text-[var(--text-dim)] shadow-[0_0_0_3px_color-mix(in_oklab,var(--accent)_30%,transparent)] placeholder:text-[var(--accent)]'
                    : 'border-[var(--border)] pr-16'
                }`}
              />
              <span className="absolute right-1.5 top-1/2 flex -translate-y-1/2 items-center gap-0.5">
                {voice === 'listening' ? (
                  <button
                    type="button"
                    onClick={() => { void finishVoice() }}
                    title={t('search.voice.searchNow')}
                    aria-label={t('search.voice.searchNow')}
                    className="flex h-7 items-center gap-1.5 bg-[var(--accent)] px-3 text-[12px] font-medium text-white hover:brightness-110"
                  >
                    <SearchIcon size={13} />
                    {t('search.voice.searchNow')}
                  </button>
                ) : sttOk && (
                  <button
                    type="button"
                    onClick={() => { void toggleVoice() }}
                    disabled={!voiceOk || voice === 'transcribing'}
                    title={!voiceOk ? t('search.voice.insecure') : voice === 'transcribing' ? t('search.voice.transcribing') : t('search.voice.start')}
                    aria-label={t('search.voice.start')}
                    className={`grid h-6 w-6 place-items-center transition-colors disabled:opacity-40 ${
                      voice === 'transcribing'
                        ? 'animate-pulse text-[var(--accent)]'
                        : 'text-[var(--text-dim)] hover:bg-[var(--panel)] hover:text-[var(--text)]'
                    }`}
                  >
                    <Mic size={14} />
                  </button>
                )}
                {voice !== 'listening' && draft && (
                  <button
                    type="button"
                    onClick={() => { setDraft(''); run('') }}
                    title={t('common.clear')}
                    aria-label={t('common.clear')}
                    className="grid h-6 w-6 place-items-center text-[var(--text-dim)] hover:bg-[var(--panel)] hover:text-[var(--text)]"
                  >
                    <X size={14} />
                  </button>
                )}
                {voice !== 'listening' && <button
                  type="submit"
                  title={t('search.submitTitle')}
                  aria-label={t('common.search')}
                  className={`grid h-6 w-7 place-items-center border transition-colors ${
                    draft.trim()
                      ? 'border-[var(--accent)] text-[var(--accent)] hover:bg-[var(--accent)] hover:text-white'
                      : 'border-[var(--border)] text-[var(--text-dim)] hover:text-[var(--text)]'
                  }`}
                >
                  <CornerDownLeft size={13} />
                </button>}
              </span>
            </div>
          </form>
          {voiceNote && (
            <div className="flex items-center gap-2 text-[12px] text-[var(--text-dim)]">
              <Mic size={12} className="shrink-0" />
              <span className="min-w-0 truncate">{voiceNote}</span>
              <button type="button" onClick={() => setVoiceNote(null)} aria-label={t('common.dismiss')} className="ml-auto grid h-5 w-5 shrink-0 place-items-center hover:text-[var(--text)]">
                <X size={12} />
              </button>
            </div>
          )}

          {/* What it understood — each chip removable, which is the way out
              of a wrong guess — and the person picker on the same line. */}
          {(chips.length > 0 || people.length > 0 || nothingAsked) && (
            <div className="flex flex-wrap items-center gap-2 px-1 text-xs">
              {chips.length > 0 && (
                <span className="text-[var(--text-dim)]">
                  {editing ? t('search.chipsFilters') : t('search.chipsSearchingFor')}
                </span>
              )}
              {chips.map((c) => (
                <span
                  key={`${c.key}:${c.value ?? ''}`}
                  title={c.title}
                  className="inline-flex items-center gap-1 border border-[var(--border)] bg-[var(--bg-2)] pl-2 pr-1 py-0.5"
                >
                  {c.icon}
                  <span>{c.label}</span>
                  <button
                    type="button"
                    aria-label={t('search.removeChip', { label: c.label })}
                    className="ml-0.5 p-0.5 text-[var(--text-dim)] hover:text-[var(--danger)]"
                    onClick={() => drop(c.key, c.value)}
                  >
                    <X size={11} />
                  </button>
                </span>
              ))}
              {editing && (
                <Button size="sm" variant="ghost" onClick={() => { setFilters(null); setPage(0) }}>
                  {t('search.undoChanges')}
                </Button>
              )}

              {nothingAsked && chips.length === 0 && (
                <>
                  <span className="text-[var(--text-dim)]">{t('search.try')}</span>
                  {EXAMPLES.map((e, i) => (
                    <span key={e} className="inline-flex items-center gap-2">
                      {i > 0 && <span aria-hidden className="text-[var(--border)]">·</span>}
                      <button
                        type="button"
                        className="text-[var(--accent)] hover:underline"
                        onClick={() => run(e)}
                      >
                        {e}
                      </button>
                    </span>
                  ))}
                </>
              )}

              {/* Only when this box has recognised somebody: a picker that
                  can only be set to "Anyone" is worse than none. Names are
                  deliberately not searchable words, so this is the way in. */}
              {people.length > 0 && (
                <label className="ml-auto inline-flex items-center gap-1.5 text-[var(--text-dim)]">
                  <UserRound size={12} /> {t('search.person')}
                  <select
                    value={pickedPerson}
                    onChange={(e) => setPerson(e.target.value)}
                    className="border border-[var(--border)] bg-[var(--bg-2)] px-2 py-1 text-[var(--text)] outline-none focus:border-[var(--accent)]"
                  >
                    <option value="">{t('search.anyone')}</option>
                    {people.map((p) => (
                      <option key={p.value} value={p.value}>
                        {p.value} ({p.visits})
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
          )}
        </div>
      </div>

      {notices.length > 0 && (
        <div className="shrink-0 max-h-28 space-y-1 overflow-y-auto thin-scroll">
          {notices.map((n) => (
            <div
              key={n.key}
              className={`flex flex-wrap items-center gap-2 border px-3 py-1.5 text-xs ${
                n.tone === 'warn'
                  ? 'border-[var(--badge-warning-bg)] bg-[var(--badge-warning-bg)]/40 text-[var(--badge-warning-text)]'
                  : 'border-[var(--border)] bg-[var(--bg-2)] text-[var(--text-dim)]'
              }`}
            >
              <span className="shrink-0">{n.icon}</span>
              <span className="min-w-0 flex-1">{n.text}</span>
              {n.action}
            </div>
          ))}
        </div>
      )}

      {/* ── Results ── */}
      {view === 'table' && !searchQuery.isError && (searchQuery.isPending || results.length > 0) ? (
        <DataTable<Hit>
          fillParent
          dense
          fixed
          minWidth="min-w-[760px]"
          caption={t('search.tableCaption')}
          columns={tableColumns(t, fmt, addAttr, setFollowing, page * pageSize)}
          rows={results}
          rowKey={(h) => h.id}
          isPending={searchQuery.isPending}
          isFetching={searchQuery.isFetching}
          skeletonRows={10}
          onRowClick={(h) => {
            reportOpened(results.indexOf(h) + 1 + page * pageSize)
            openRecording(h)
          }}
          toolbar={toolbar}
          footer={footer}
        />
      ) : (
        <div className={shell}>
          <div className="shrink-0 border-b border-[var(--border)]">{toolbar}</div>
          <div className="min-h-0 flex-1 overflow-y-auto thin-scroll p-3">
            {data?.alerts && data.alerts.length > 0 && (
              <div className="mb-3 rounded-md border border-border bg-muted/30 p-2" data-testid="search-alerts">
                <div className="mb-1 text-xs font-medium text-muted-foreground">
                  {data.alerts.length === 1 ? t('search.alerts.one') : t('search.alerts.other', { count: data.alerts.length })}
                </div>
                <ul className="space-y-1">
                  {data.alerts.map((a) => (
                    <li key={a.alert_id} className="flex flex-wrap items-baseline gap-x-2 text-sm">
                      <SeverityBadge severity={a.severity} />
                      <span className="font-medium">{a.title}</span>
                      {a.camera_id != null && <span className="text-muted-foreground">{a.camera_name ?? t('search.alerts.cameraN', { id: a.camera_id })}</span>}
                      {a.fired_at && <span className="text-muted-foreground">{fmt.dateTime(new Date(a.fired_at))}</span>}
                      {a.source_name && <span className="text-xs text-muted-foreground">{a.source_name}</span>}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {data?.alerts && data.alerts.length === 0 && results.length === 0 && (
              <div className="mb-3 text-sm text-muted-foreground" data-testid="search-alerts-none">{t('search.alerts.none')}</div>
            )}
            {searchQuery.isPending ? (
              <div className="grid grid-cols-[repeat(auto-fill,minmax(180px,1fr))] items-start gap-2">
                {Array.from({ length: 12 }).map((_, i) => <Skeleton key={i} className="aspect-video" />)}
              </div>
            ) : searchQuery.isError || results.length === 0 ? (
              emptyBody
            ) : (
              <div className="grid grid-cols-[repeat(auto-fill,minmax(180px,1fr))] items-start gap-2">
                {results.map((h, i) => (
                  <ResultCard
                    key={h.id}
                    hit={h}
                    rank={page * pageSize + i + 1}
                    onRefine={addAttr}
                    onFollow={() => setFollowing(h.id)}
                  />
                ))}
              </div>
            )}
          </div>
          {footer && results.length > 0 && (
            <div className="shrink-0 border-t border-[var(--border)]">{footer}</div>
          )}
        </div>
      )}

      {/* A route is read against the results it came from, so it opens
          beside the page rather than replacing it. */}
      <JourneyPanel eventId={following} onClose={() => setFollowing(null)} />
    </section>
  )
}

/* --------------------------- Pieces ----------------------------- */

/** Recordings opens on this camera, this day, this instant. */
function recordingHref(hit: Hit): string {
  const at = hit.anchor?.at ?? hit.started_at
  return at
    ? `/playback/sync?camera=${hit.camera_id}&at=${encodeURIComponent(at)}`
    : '/playback/sync'
}

/** Which position in the list was worth opening — the only relevance
 *  judgement available without somebody labelling footage. The POSITION
 *  and nothing else. Fire-and-forget: a metric must never get between an
 *  operator and the video. */
function reportOpened(rank: number) {
  api.post(`/api/v1/search/opened?rank=${rank}`).catch(() => {})
}

/** A claim, said the way a person would read it. */
function claimTitle(c: Claim, t: Translate): string {
  const kind = c.kind.replace(/_/g, ' ')
  return c.confidence != null
    ? t('search.claim.titleSure', { kind, value: c.value, percent: Math.round(c.confidence * 100) })
    : t('search.claim.title', { kind, value: c.value })
}

function Thumb({ hit, className }: { hit: Hit; className: string }) {
  const { t } = useTranslation()
  return hit.evidence_url ? (
    // Through the api client, not a bare <img src>: the evidence endpoint
    // is camera-scoped and needs the JWT header, which an <img> cannot send.
    <AuthedImage
      queryKey={['search-evidence', hit.id]}
      fetchBlob={(signal) =>
        api.get(`/api/v1/events/${hit.id}/evidence`, { responseType: 'blob', signal })
      }
      alt={t('search.thumbAlt', { label: hit.label != null ? detectionLabel(t, hit.label) : t('search.object'), camera: hit.camera_name ?? hit.camera_id })}
      className={className}
    />
  ) : (
    <span className="flex h-full w-full flex-col items-center justify-center gap-1 text-[11px] text-[var(--text-dim)]">
      <ImageOff size={16} />
      {t('search.noImage')}
    </span>
  )
}

function ClaimChips({ claims, onRefine, max }: { claims: Claim[]; onRefine: (c: Claim) => void; max: number }) {
  const { t } = useTranslation()
  const shown = claims.slice(0, max)
  const rest = claims.length - shown.length
  return (
    <>
      {shown.map((c) => (
        <button
          key={`${c.kind}:${c.value}`}
          type="button"
          onClick={() => onRefine(c)}
          title={claimTitle(c, t)}
          className="border border-[var(--border)] bg-[var(--bg-2)] px-1.5 py-0.5 text-[10px] text-[var(--text-dim)] hover:text-[var(--text)] hover:border-[var(--accent)]"
        >
          {c.value}
        </button>
      ))}
      {rest > 0 && (
        <span className="text-[10px] text-[var(--text-dim)]" title={claims.slice(max).map((c) => c.value).join(', ')}>
          +{rest}
        </span>
      )}
    </>
  )
}

function FollowButton({ onFollow, compact, className = '' }: { onFollow: () => void; compact?: boolean; className?: string }) {
  const { t } = useTranslation()
  return (
    // Following an object is a different question from watching this
    // moment, so it is its own control, outside the link to the video.
    <button
      type="button"
      onClick={(e) => { e.stopPropagation(); onFollow() }}
      title={t('search.follow')}
      aria-label={t('search.follow')}
      className={className || 'inline-flex items-center gap-1 border border-[var(--border)] px-1.5 py-0.5 text-[11px] text-[var(--text-dim)] hover:text-[var(--text)] hover:border-[var(--accent)]'}
    >
      <Route size={12} />
      {!compact && t('search.follow')}
    </button>
  )
}

function ResultCard(
  { hit, rank, onRefine, onFollow }: {
    hit: Hit
    rank: number
    onRefine: (c: Claim) => void
    onFollow: () => void
  },
) {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const at = hit.anchor?.at ?? hit.started_at
  return (
    <div className="group/card relative flex flex-col overflow-hidden border border-[var(--border)] bg-black transition-colors hover:border-[var(--accent)]">
      <Link
        onClick={() => reportOpened(rank)}
        to={recordingHref(hit)}
        className="group relative block aspect-video focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent)]"
        title={at ? t('search.playFrom', { time: fmt.dateTime(at) }) : t('search.openRecordings')}
      >
        {/* The whole crop, on black: filling the box cut objects off and
            blew a small crop up past what it can hold. Absolute, because an
            aspect-ratio box is only a minimum — a tall crop in normal flow
            grows it, and the grid then stretches the whole row. */}
        <span className="absolute inset-0">
          <Thumb hit={hit} className="h-full w-full object-contain" />
        </span>
        <span className="absolute left-1.5 top-1.5 flex max-w-[calc(100%-2.5rem)] flex-wrap items-center gap-1">
          <Badge variant="neutral" className="capitalize">{hit.label != null ? detectionLabel(t, hit.label) : hit.event_type}</Badge>
          {hit.plate_text && <Badge variant="info" className="font-mono">{hit.plate_text}</Badge>}
        </span>
        <span className="absolute inset-0 flex items-center justify-center bg-black/30 opacity-0 transition-opacity group-hover:opacity-100">
          <span className="rounded-full bg-black/60 p-2 text-white"><Play size={16} /></span>
        </span>
        {/* Label band, as on Live View: camera and time over the picture. */}
        <span className="pointer-events-none absolute inset-x-0 bottom-0 h-9 bg-gradient-to-t from-black/80 to-transparent" />
        <span className="pointer-events-none absolute inset-x-2 bottom-1 flex items-center gap-2 text-[11px] text-white [text-shadow:0_1px_2px_rgba(0,0,0,0.9)]">
          <span className="truncate font-medium">{hit.camera_name ?? t('common.cameraN', { id: hit.camera_id })}</span>
          <span className="ml-auto shrink-0 tabular-nums text-white/75">{when(at, fmt)}</span>
        </span>
      </Link>
      {/* Below the picture: a caption and claims on the left — each claim
          is itself a search, one click finds every other red van — and on
          the right "where did it go", outside the link to the video
          because following an object is a different question from
          watching this moment. */}
      <div className="flex items-start gap-1.5 border-t border-[var(--border)] bg-[var(--panel-2)] px-2 py-1">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1">
          {hit.caption && (
            <span className="w-full truncate text-[11px] text-[var(--text-dim)]" title={hit.caption}>{hit.caption}</span>
          )}
          <ClaimChips claims={hit.claims} onRefine={onRefine} max={3} />
        </div>
        <FollowButton onFollow={onFollow} compact />
      </div>
    </div>
  )
}

function tableColumns(
  t: Translate,
  fmt: DateFormatters,
  onRefine: (c: Claim) => void,
  onFollow: (id: number) => void,
  offset: number,
): Column<Hit>[] {
  return [
    {
      key: 'thumb',
      header: t('search.col.snapshot'),
      width: 'w-28',
      cell: (h) => (
        <div className="h-12 w-20 overflow-hidden bg-black">
          <Thumb hit={h} className="h-full w-full object-contain" />
        </div>
      ),
    },
    {
      key: 'what',
      header: t('search.col.object'),
      width: 'w-28',
      cell: (h) => <Badge variant="neutral" className="capitalize">{h.label != null ? detectionLabel(t, h.label) : h.event_type}</Badge>,
    },
    {
      key: 'camera',
      header: t('common.camera'),
      width: 'w-40',
      cellClassName: 'truncate',
      cell: (h) => h.camera_name ?? t('common.cameraN', { id: h.camera_id }),
    },
    {
      key: 'time',
      header: t('common.time'),
      width: 'w-36',
      cellClassName: 'tabular-nums text-[var(--text-dim)]',
      cell: (h) => when(h.anchor?.at ?? h.started_at, fmt),
    },
    {
      key: 'plate',
      header: t('search.col.plate'),
      width: 'w-32',
      hideBelow: 'md',
      cellClassName: 'font-mono',
      cell: (h) => h.plate_text ?? <span className="text-[var(--text-dim)]">—</span>,
    },
    {
      key: 'details',
      header: t('common.details'),
      hideBelow: 'lg',
      isAction: true,
      cell: (h) => (
        <div className="flex min-w-0 flex-wrap items-center gap-1">
          <ClaimChips claims={h.claims} onRefine={onRefine} max={4} />
          {h.caption && (
            <span className="min-w-0 truncate text-xs text-[var(--text-dim)]" title={h.caption}>{h.caption}</span>
          )}
          {h.claims.length === 0 && !h.caption && <span className="text-[var(--text-dim)]">—</span>}
        </div>
      ),
    },
    {
      key: 'actions',
      header: '',
      srHeader: t('common.actions'),
      width: 'w-40',
      align: 'right',
      isAction: true,
      cell: (h, i) => (
        <div className="flex items-center justify-end gap-1">
          <Link
            to={recordingHref(h)}
            onClick={() => reportOpened(offset + i + 1)}
            className="inline-flex items-center gap-1 border border-[var(--border)] px-1.5 py-0.5 text-[11px] text-[var(--text-dim)] hover:text-[var(--text)] hover:border-[var(--accent)]"
            title={t('search.playFromHere')}
          >
            <Play size={12} /> {t('search.play')}
          </Link>
          <FollowButton onFollow={() => onFollow(h.id)} compact />
        </div>
      ),
    },
  ]
}
