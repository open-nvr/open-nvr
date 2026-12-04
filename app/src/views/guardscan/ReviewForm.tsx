/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

// The reviewer's check of the system's verdict.
//
// One question first: did the system get it right? Most screenings are
// confirmed with one click. Only "No" opens the part-by-part form, and
// it opens already filled in with what the system decided, so the
// reviewer changes just the parts it got wrong.
//
// Every answer is stored with the screening and set beside the verdict
// ("agrees", "too strict", "missed a skip"); together they are what the
// rule is tuned against: exported as labels and replayed under each
// candidate rule before one goes live.
//
// The parts are the procedure as guards are seen doing it, FIXED rather
// than the app's configured surfaces, so the same answers stay
// comparable whatever rule judged the screening. ⏱ records the moment
// the wand is on a part, which is what tells a rule that credited the
// right part from one that credited it by accident.

import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, Check, HelpCircle, Pencil, Timer, UserX, X } from 'lucide-react'
import { clsx } from 'clsx'
import { useDateFormat } from '../../i18n'
import { useSnackbar } from '../../components/Snackbar'
import {
  guardScanService, REVIEW_PARTS,
  type ReviewAnswer, type ReviewPart, type Screening, type ScreeningReviewInput,
} from '../../services/guardScanService'
import { OUTCOME_TEXT, PART_LABEL, systemParts } from './screeningFormat'

const ANSWERS: { value: ReviewAnswer; label: string; icon: typeof Check; tone: string }[] = [
  { value: 'yes', label: 'Scanned', icon: Check, tone: 'var(--ok)' },
  { value: 'no', label: 'Not scanned', icon: X, tone: 'var(--danger)' },
  { value: 'unsure', label: "Can't tell", icon: HelpCircle, tone: 'var(--text-dim)' },
]

/** 12.4 -> '0:12'. */
function clock(secs: number): string {
  const whole = Math.max(0, Math.floor(secs))
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
}

type Mode = 'ask' | 'correct' | 'done'

export function ReviewForm({
  screening, now, onSeek, onSaved, onNext,
}: {
  screening: Screening
  /** Where the footage is, in seconds after the screening started. */
  now: () => number | null
  /** Put the footage on a moment the reviewer stamped. */
  onSeek: (at: number) => void
  /** The screening as saved, review included. */
  onSaved?: (saved: Screening) => void
  /** The next screening in the list (absent at its end). */
  onNext?: () => void
}) {
  const fmt = useDateFormat()
  const qc = useQueryClient()
  const { showError } = useSnackbar()
  const s = screening
  const system = systemParts(s)
  // Keyed by the caller on the screening and its review time, so a new
  // screening, or a review just saved, starts here afresh.
  const [mode, setMode] = useState<Mode>(s.review ? 'done' : 'ask')
  const [form, setForm] = useState<ScreeningReviewInput>(() => (
    s.review?.real === 'yes'
      ? { real: 'yes', parts: { ...s.review.parts }, at: { ...s.review.at }, note: s.review.note ?? '' }
      : { real: 'yes', parts: { ...system }, at: {}, note: '' }
  ))

  const save = useMutation({
    mutationFn: (body: ScreeningReviewInput) => guardScanService.saveReview(s.id, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['guardscan-screenings'] })
      qc.invalidateQueries({ queryKey: ['guardscan-report'] })
      qc.invalidateQueries({ queryKey: ['screening-by-alert'] })
    },
    onError: () => showError('Could not save the review'),
  })
  // Awaited here rather than in a per-call onSuccess: handing the saved
  // record back remounts this form (it is keyed on the review), and a
  // per-call callback does not fire for a form that has gone.
  const submit = async (body: ScreeningReviewInput) => {
    try {
      const res = await save.mutateAsync({ ...body, note: body.note.trim() })
      onSaved?.(res.data as Screening)
    } catch {
      // said by onError
    }
  }

  const answer = (part: ReviewPart, value: ReviewAnswer) =>
    setForm({ ...form, parts: { ...form.parts, [part]: value } })
  const stamp = (part: ReviewPart) => {
    const at = now()
    if (at == null) return
    // Seeing the wand on it IS seeing it scanned.
    setForm({
      ...form,
      at: { ...form.at, [part]: Math.round(at * 10) / 10 },
      parts: { ...form.parts, [part]: 'yes' },
    })
  }

  const btn = 'inline-flex items-center justify-center gap-1 rounded border px-2 py-1 text-xs disabled:opacity-40'
  const nextBtn = onNext && (
    <button type="button" onClick={onNext}
            className={clsx(btn, 'border-[var(--accent)] bg-[var(--accent)] text-white hover:opacity-90')}>
      Next screening <ArrowRight size={13} />
    </button>
  )

  // ── 1. One question ──
  if (mode === 'ask') {
    return (
      <div className="space-y-2">
        <p className="leading-4 text-[var(--text-dim)]">
          Play the clip and compare it with what the system decided above.
        </p>
        <p className="font-medium">Did the system get this screening right?</p>
        <div className="grid grid-cols-2 gap-1.5">
          <button type="button" disabled={save.isPending}
                  onClick={() => submit({ real: 'yes', parts: system, at: {}, note: '' })}
                  className={clsx(btn, 'border-[var(--ok)] text-[var(--ok)] hover:bg-[var(--ok)] hover:text-white')}>
            <Check size={13} /> Yes, it's right
          </button>
          <button type="button" disabled={save.isPending} onClick={() => setMode('correct')}
                  className={clsx(btn, 'border-[var(--danger)] text-[var(--danger)] hover:bg-[var(--danger)] hover:text-white')}>
            <X size={13} /> No, correct it
          </button>
        </div>
        <button type="button" disabled={save.isPending}
                onClick={() => submit({ real: 'no', parts: {}, at: {}, note: '' })}
                className={clsx(btn, 'w-full border-[var(--border)] text-[var(--text-dim)] hover:bg-[var(--panel-2)]')}>
          <UserX size={13} /> Nobody was being screened
        </button>
        {onNext && (
          <button type="button" onClick={onNext}
                  className="w-full text-center text-[10px] text-[var(--text-dim)] underline hover:text-[var(--text)]">
            Can't tell from this clip, skip to the next
          </button>
        )}
      </div>
    )
  }

  // ── 3. Saved: what was said, and what to do next ──
  if (mode === 'done' && s.review) {
    const outcome = s.review_outcome ? OUTCOME_TEXT[s.review_outcome] : null
    const changed = REVIEW_PARTS.filter((p) => s.review?.parts[p] && s.review.parts[p] !== system[p])
    return (
      <div className="space-y-1.5">
        {outcome && (
          <p className="flex items-start gap-1.5 leading-4" style={{ color: outcome.tone }}>
            {s.review_outcome === 'agrees' ? <Check size={14} className="mt-px shrink-0" />
              : <X size={14} className="mt-px shrink-0" />}
            {s.review_outcome === 'agrees' ? 'You confirmed the system was right.' : outcome.text}
          </p>
        )}
        {s.review.real === 'yes' && changed.length > 0 && (
          <ul className="space-y-0.5 text-[11px]">
            {changed.map((p) => (
              <li key={p} className="flex gap-1">
                <span className="text-[var(--text-dim)]">{PART_LABEL[p]}:</span>
                <span className={s.review?.parts[p] === 'no' ? 'text-[var(--danger)]' : ''}>
                  {s.review?.parts[p] === 'yes' ? 'scanned' : s.review?.parts[p] === 'no' ? 'not scanned' : "can't tell"}
                </span>
                {s.review?.at[p] != null && (
                  <button type="button" className="text-[var(--accent)] hover:underline"
                          onClick={() => onSeek(s.review?.at[p] as number)}>
                    at {clock(s.review.at[p] as number)}
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
        {s.review.note && <p className="italic text-[var(--text-dim)]">“{s.review.note}”</p>}
        <p className="text-[10px] text-[var(--text-dim)]">
          {s.review.by ? `${s.review.by} · ` : ''}{s.reviewed_at ? fmt.dateTime(s.reviewed_at) : ''}
        </p>
        <div className="flex items-center gap-1.5 pt-0.5">
          <button type="button" onClick={() => setMode('correct')}
                  className={clsx(btn, 'border-[var(--border)] hover:bg-[var(--panel-2)]')}>
            <Pencil size={12} /> Change
          </button>
          <span className="ml-auto">{nextBtn}</span>
        </div>
        {!onNext && (
          <p className="text-[10px] text-[var(--text-dim)]">
            That was the last one here. Close this, and pick “To review” to see what is still waiting.
          </p>
        )}
      </div>
    )
  }

  // ── 2. Correct it, part by part ──
  const wrong = REVIEW_PARTS.filter((p) => form.parts[p] && form.parts[p] !== system[p]).length
  return (
    <div className="space-y-1.5">
      <ol className="list-decimal space-y-0.5 pl-4 text-[11px] leading-4 text-[var(--text-dim)]">
        <li>The system's answers are filled in. Play the clip.</li>
        <li>Change each part it got wrong: <Check size={10} className="inline" /> scanned,
          {' '}<X size={10} className="inline" /> not scanned, <HelpCircle size={10} className="inline" /> can't tell.</li>
        <li>Optional: press <Timer size={10} className="inline" /> while the wand is on a part. It shows the
          system exactly where it went wrong.</li>
        <li>Save.</li>
      </ol>
      <ul className="space-y-0.5">
        {REVIEW_PARTS.map((part) => {
          const at = form.at[part]
          const differs = form.parts[part] !== undefined && form.parts[part] !== system[part]
          return (
            <li key={part} className={clsx('flex items-center gap-1 rounded px-0.5',
              differs && 'bg-[var(--panel-2)]')}>
              <span className={clsx('min-w-0 flex-1 truncate',
                part === 'feet' && 'text-[var(--text-dim)]',
                form.parts[part] === 'no' && 'font-medium text-[var(--danger)]')}>
                {PART_LABEL[part]}
                {part === 'feet' && <span className="text-[9px]"> (noted only)</span>}
                {differs && <span className="text-[9px] text-[var(--accent)]"> · changed</span>}
              </span>
              {at != null ? (
                <button type="button" onClick={() => onSeek(at)}
                        className="w-8 text-right text-[10px] tabular-nums text-[var(--accent)] hover:underline"
                        title="Show this moment">{clock(at)}</button>
              ) : <span className="w-8" />}
              <button type="button" onClick={() => stamp(part)}
                      className="rounded p-0.5 text-[var(--text-dim)] hover:bg-[var(--panel-2)] hover:text-[var(--text)]"
                      title={`The wand is on the ${PART_LABEL[part].toLowerCase()} now`}
                      aria-label={`Mark the moment for ${PART_LABEL[part]}`}>
                <Timer size={13} />
              </button>
              <span className="flex gap-0.5" role="radiogroup" aria-label={PART_LABEL[part]}>
                {ANSWERS.map(({ value, label, icon: Icon, tone }) => {
                  const on = form.parts[part] === value
                  return (
                    <button key={value} type="button" role="radio" aria-checked={on}
                            onClick={() => answer(part, value)} title={label} aria-label={label}
                            className={clsx('rounded border p-0.5',
                              on ? 'border-transparent' : 'border-[var(--border)] hover:bg-[var(--panel-2)]')}
                            style={on ? { background: tone, color: 'white' } : { color: tone }}>
                      <Icon size={12} />
                    </button>
                  )
                })}
              </span>
            </li>
          )
        })}
      </ul>
      <input
        value={form.note}
        maxLength={500}
        onChange={(e) => setForm({ ...form, note: e.target.value })}
        placeholder="Note (optional): what did the system get wrong?"
        className="w-full rounded border border-[var(--border)] bg-[var(--bg)] px-2 py-1 text-xs"
      />
      <div className="flex items-center gap-1.5">
        <button type="button" disabled={save.isPending} onClick={() => submit(form)}
                className={clsx(btn, 'border-[var(--accent)] bg-[var(--accent)] text-white hover:opacity-90')}>
          Save correction
        </button>
        <button type="button" onClick={() => setMode(s.review ? 'done' : 'ask')}
                className={clsx(btn, 'border-[var(--border)] hover:bg-[var(--panel-2)]')}>
          Cancel
        </button>
        <span className="ml-auto text-[10px] text-[var(--text-dim)]">
          {wrong === 0 ? 'nothing changed yet' : `${wrong} part${wrong === 1 ? '' : 's'} changed`}
        </span>
      </div>
    </div>
  )
}
