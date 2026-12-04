/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

// One screening, everything about it, and the way to the next.
//
// A manager opens this to decide whether the app was right, and then
// does the same for the next row, and the next. So it is built for
// going through a list, not for looking at one record:
//
//  * the header never scrolls away — what this is, and Close, and
//    Previous / Next, stay where the hand is (← and → do the same);
//  * the footage is the largest thing on screen, because "was the left
//    arm scanned" is answered by watching, not by reading;
//  * every figure the app recorded sits beside it — which surfaces were
//    credited, the score and its parts, how long the wand was on the
//    person, why the screening ended — so nothing needs a second screen;
//  * the photos are a strip under the video, and one click shows one
//    full size inside this same dialog;
//  * the reviewer's own answer comes first in the side column: what
//    they saw, part by part, saved with the screening and compared
//    with the verdict. "Save and next" keeps a review session moving.

import { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle, CheckCircle2, ChevronLeft, ChevronRight, XCircle,
} from 'lucide-react'
import { clsx } from 'clsx'
import { useDateFormat } from '../../i18n'
import { AuthedImage } from '../../components/AuthedImage'
import { Badge, type BadgeVariant } from '../../components/ui'
import { Modal } from '../../components/Modal'
import { ScreeningClip, type ClipMark, type SeekRequest } from './ScreeningClip'
import { OUTCOME_TEXT, ruleSummary, seconds, shortSurface, surfacesOf } from './screeningFormat'
import { ReviewForm } from './ReviewForm'
import { guardScanService, VERDICT_LABEL, type Screening } from '../../services/guardScanService'

const VERDICT_BADGE: Record<string, BadgeVariant> = {
  compliant: 'success',
  partial: 'warning',
  incomplete: 'destructive',
  no_scan: 'critical',
}

/** The verdict's colour, for text (the badge has its own). */
const VERDICT_TONE: Record<string, string> = {
  compliant: 'var(--ok)',
  partial: 'var(--warn)',
  incomplete: 'var(--danger)',
  no_scan: 'var(--danger)',
}

const ENDED_BY: Record<string, string> = {
  complete: 'Every surface was covered',
  left: 'The person left the scan point',
  timeout: 'The screening ran too long',
  feed_lost: 'The camera feed dropped',
  end_of_run: 'The app stopped',
}

/** 12.4 -> '0:12': a moment in the screening, as the player shows it. */
function clock(secs: number): string {
  const whole = Math.max(0, Math.floor(secs))
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
}

/** 'guard_face' -> 'Guard face'. The names are wire keys, not labels. */
function caption(name: string): string {
  const words = name.replace(/_/g, ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

export function ScreeningReview({
  screening, position, total, onPrev, onNext, onClose, cameraName, onSaved,
}: {
  screening: Screening
  /** 1-based place of this screening in the list it was opened from. */
  position: number
  total: number
  onPrev?: () => void
  onNext?: () => void
  onClose: () => void
  cameraName: (id: number | null) => string
  /** The screening as saved with a review. */
  onSaved?: (saved: Screening) => void
}) {
  const fmt = useDateFormat()
  const s = screening
  const [zoom, setZoom] = useState<string | null>(null)
  const [seek, setSeek] = useState<SeekRequest | null>(null)
  const [shown, setShown] = useState<string | null>(null)
  useEffect(() => { setZoom(null); setSeek(null); setShown(null) }, [s.id])
  // Where the footage is, for the review's "the wand is on it now".
  const clockRef = useRef<(() => number | null) | null>(null)
  const seekTo = (at: number) => setSeek((prev) => ({ at, n: (prev?.n ?? 0) + 1 }))

  const times = s.step_times && Object.keys(s.step_times).length > 0 ? s.step_times : null
  const marks: ClipMark[] = times
    ? Object.entries(times).sort((a, b) => a[1] - b[1])
        .map(([label, at]) => ({ label: shortSurface(label), at }))
    : []
  // Stop the footage on the moment a surface was credited. A marker
  // carries the short label, so map it back to the surface's own name.
  const show = (name: string) => {
    const full = times && (name in times ? name
      : Object.keys(times).find((k) => shortSurface(k) === name))
    if (!full || !times) return
    setShown(full)
    seekTo(times[full])
  }

  // Escape is the dialog's; the arrows step through the list. Not while
  // a photo is open (it is a dialog of its own) or a field has focus.
  useEffect(() => {
    if (zoom) return
    const key = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null
      if (el && (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA')) return
      if (e.key === 'ArrowLeft' && onPrev) {
        e.preventDefault(); onPrev()
      } else if (e.key === 'ArrowRight' && onNext) {
        e.preventDefault(); onNext()
      }
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [onPrev, onNext, zoom])

  const surfaces = surfacesOf(s)
  const verdict = VERDICT_LABEL[s.verdict] ?? s.verdict
  const navBtn = 'inline-flex items-center gap-1 rounded border border-[var(--border)] px-2 py-1 text-xs '
    + 'hover:bg-[var(--panel)] disabled:cursor-not-allowed disabled:opacity-40'

  return (
    <Modal
      open
      onClose={onClose}
      // The title bar and the footer are outside the scrolling body: what
      // this is, Close, and Previous / Next never scroll away.
      widthClassName="w-[1400px] max-w-[96vw] h-[94vh] !max-h-[94vh]"
      bodyClassName="p-3 !overflow-hidden"
      title={
        <span className="flex min-w-0 flex-wrap items-center gap-x-2.5 gap-y-1 font-normal">
          <Badge variant={VERDICT_BADGE[s.verdict] ?? 'neutral'}>{verdict}</Badge>
          <span className="text-base font-semibold tabular-nums">{Math.round(s.score)}%</span>
          {s.flagged && <Badge variant="critical">Scanner flagged</Badge>}
          {s.review_outcome && (
            <span className="text-xs" style={{ color: OUTCOME_TEXT[s.review_outcome].tone }}
                  title={OUTCOME_TEXT[s.review_outcome].text}>
              Reviewed · {s.review_outcome === 'agrees' ? 'agrees' : s.review_outcome.replace(/_/g, ' ')}
            </span>
          )}
          <span className="text-xs text-[var(--text-dim)]">
            <span className="font-medium text-[var(--text)]">{cameraName(s.camera_id)}</span>
            {' · '}{s.ended_at ? fmt.dateTime(s.ended_at) : '—'}
            {s.steps_missing.length > 0 && (
              <span className="text-[var(--danger)]"> · missed {s.steps_missing.join(', ')}</span>
            )}
          </span>
        </span>
      }
      footer={!onPrev && !onNext && position <= 0 ? undefined : (
        <div className="flex items-center gap-2">
          <span className="text-[11px] text-[var(--text-dim)]">
            ← → step through the list · Esc closes
          </span>
          <span className="ml-auto mr-1 text-xs tabular-nums text-[var(--text-dim)]">
            {position > 0 ? `${position} of ${total}` : ''}
          </span>
          <button type="button" className={navBtn} onClick={onPrev} disabled={!onPrev}
                  title="Newer screening (←)">
            <ChevronLeft size={14} /> Previous
          </button>
          <button type="button" className={navBtn} onClick={onNext} disabled={!onNext}
                  title="Older screening (→)">
            Next <ChevronRight size={14} />
          </button>
        </div>
      )}
    >
      {/* One screen, no scrolling: the footage takes the height, and only
          the figures column may scroll, on a screen too short for them. */}
      <div className="grid h-full min-h-0 gap-3 lg:grid-cols-[minmax(0,1fr)_330px]">
        <div className="flex min-h-0 min-w-0 flex-col">
          {/* Keyed by screening: a new one is a new playback session, and
              the old session is released as this one unmounts. */}
          <ScreeningClip
            key={s.id}
            screening={s}
            videoClassName="min-h-0 flex-1 w-full"
            bare
            fill
            seek={seek}
            marks={marks}
            onMark={(m) => show(m.label)}
            clock={clockRef}
          />
        </div>

        <aside className="min-h-0 space-y-2 overflow-y-auto thin-scroll text-xs">
          {/* What the system decided comes first: the reviewer's job is to
              say whether it is right, so they need it in front of them. */}
          <Section title={<>The system decided: <span style={{ color: VERDICT_TONE[s.verdict] }}>{verdict}</span>
            {times && <span className="font-normal normal-case tracking-normal"> · click a surface to see it</span>}</>}>
            <ul className="space-y-0.5">
              {surfaces.map((x) => {
                const at = times?.[x.name]
                const icon = x.done
                  ? <CheckCircle2 size={14} className="shrink-0 text-[var(--ok)]" aria-label="scanned" />
                  : <XCircle size={14} className="shrink-0 text-[var(--danger)]" aria-label="missed" />
                const body = (
                  <>
                    {icon}
                    <span className={clsx('truncate', !x.done && 'font-medium text-[var(--danger)]')}>{x.name}</span>
                    <span className="ml-auto text-[10px] tabular-nums text-[var(--text-dim)]">
                      {!x.done ? 'missed' : at != null ? `at ${clock(at)}` : 'scanned'}
                    </span>
                  </>
                )
                return (
                  <li key={x.name}>
                    {at != null ? (
                      <button
                        type="button"
                        onClick={() => show(x.name)}
                        className={clsx(
                          'flex w-full items-center gap-1.5 rounded px-1 py-0.5 text-left hover:bg-[var(--panel-2)]',
                          shown === x.name && 'bg-[var(--panel-2)] ring-1 ring-[var(--accent)]',
                        )}
                        title={`Show the moment ${x.name.toLowerCase()} was scanned`}
                      >
                        {body}
                      </button>
                    ) : (
                      <div className="flex items-center gap-1.5 px-1 py-0.5">{body}</div>
                    )}
                  </li>
                )
              })}
              {surfaces.length === 0 && <li className="text-[var(--text-dim)]">No surfaces recorded.</li>}
            </ul>
          </Section>

          <Section title={s.review ? 'Your check' : 'Your check · is it right?'} accent={!s.review}>
            <ReviewForm
              key={`${s.id}-${s.reviewed_at ?? ''}`}
              screening={s}
              now={() => clockRef.current?.() ?? null}
              onSeek={seekTo}
              onSaved={onSaved}
              onNext={onNext}
            />
          </Section>

          <details className="rounded border border-[var(--border)] bg-[var(--panel)] px-2.5 py-2">
            <summary className="cursor-pointer text-[10px] font-semibold uppercase tracking-wider text-[var(--text-dim)]">
              Details · score, timing, guard, rule
            </summary>
            <SubHead>Score</SubHead>
            <Row label="Overall" value={`${Math.round(s.score)}%`} />
            <Row label="Surfaces covered" value={s.coverage === null ? '—' : `${Math.round(s.coverage)}%`} />
            <Row label="Order followed" value={s.order_score === null ? '—' : `${Math.round(s.order_score)}%`} />

          <SubHead>Timing</SubHead>
            <Row label="Started – ended"
                 value={`${s.started_at ? fmt.time(s.started_at) : '—'} – ${s.ended_at ? fmt.time(s.ended_at) : '—'}`} />
            <Row label="Lasted" value={seconds(s.duration_s)} />
            <Row label="Wand on the person" value={seconds(s.engaged_s)}
                 hint="Time the guard's detector hand was at the person" />
            <Row label="Ended because" value={s.ended_by ? ENDED_BY[s.ended_by] ?? s.ended_by : '—'} />

          <SubHead>Scanner, guard, record</SubHead>
            <Row
              label="Scanner"
              value={s.flagged
                ? <span className="inline-flex items-center gap-1 text-[var(--danger)]"><AlertTriangle size={12} />Flagged</span>
                : 'Not flagged'}
            />
            <Row label="Guard" value={s.guard_name || s.guard_key || 'No duty roster yet'} />
            <Row label="Alert raised" value={s.alert_id ? 'Yes' : 'No'} />
            <Row label="Screening id" value={<span className="font-mono">{s.session_id}</span>} />
            <SubHead>Judged by</SubHead>
            <p className="leading-4 text-[var(--text-dim)]">
              {ruleSummary(s.rule) ?? 'Not recorded (screened before the app sent its rule)'}
            </p>
          </details>

          {/* Who was screened and who screened them: the photos are the
              identity record, kept small; one click shows one full size. */}
          {s.images.length > 0 && (
            <Section title="Photos">
              <div className="grid grid-cols-4 gap-1.5">
                {s.images.map((name) => (
                  <button
                    key={name}
                    type="button"
                    onClick={() => setZoom(name)}
                    className="group m-0 min-w-0"
                    title={`${caption(name)} — click for full size`}
                  >
                    <AuthedImage
                      queryKey={['screening-image', s.id, name]}
                      fetchBlob={(signal) => guardScanService.screeningImage(s.id, name, signal)}
                      alt={caption(name)}
                      className="aspect-square w-full rounded border border-[var(--border)] object-cover
                                 group-hover:border-[var(--accent)]"
                    />
                    <div className="truncate text-center text-[9px] text-[var(--text-dim)]">{caption(name)}</div>
                  </button>
                ))}
              </div>
            </Section>
          )}
        </aside>
      </div>

      <Modal
        open={zoom != null}
        onClose={() => setZoom(null)}
        title={zoom ? caption(zoom) : ''}
        widthClassName="w-auto max-w-[94vw] !max-h-[94vh]"
        bodyClassName="p-2"
      >
        {zoom && (
          <AuthedImage
            queryKey={['screening-image', s.id, zoom]}
            fetchBlob={(signal) => guardScanService.screeningImage(s.id, zoom, signal)}
            alt={caption(zoom)}
            className="max-h-[84vh] max-w-full rounded"
          />
        )}
      </Modal>
    </Modal>
  )
}

function Section({ title, children, accent = false }: {
  title: React.ReactNode
  children: React.ReactNode
  /** Draws the eye: the section waiting for the reader to act. */
  accent?: boolean
}) {
  return (
    <section className={clsx('rounded border bg-[var(--panel)] px-2.5 py-2',
      accent ? 'border-[var(--accent)]' : 'border-[var(--border)]')}>
      <h3 className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--text-dim)]">{title}</h3>
      {children}
    </section>
  )
}

function SubHead({ children }: { children: React.ReactNode }) {
  return <h4 className="mb-0.5 mt-2 text-[10px] font-semibold uppercase tracking-wider text-[var(--text-dim)]">{children}</h4>
}

function Row({ label, value, hint }: { label: string; value: React.ReactNode; hint?: string }) {
  return (
    <div className="flex items-baseline gap-2 leading-5">
      <span className="text-[var(--text-dim)]" title={hint}>{label}</span>
      <span className="ml-auto min-w-0 truncate text-right">{value}</span>
    </div>
  )
}
