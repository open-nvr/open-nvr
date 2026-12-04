/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

// What the reviewer saw on the recording, part by part.
//
// The system's verdict is a guess from body keypoints; the person
// watching the clip knows. Their answer is stored with the screening and
// set beside the verdict ("agrees", "too strict", "missed a skip"), and
// the answers together are what the rule is tuned against: exported as
// labels and replayed under each candidate rule before one goes live.
//
// The parts are the procedure as guards are seen doing it, FIXED rather
// than the app's configured surfaces, so the same answers stay
// comparable whatever rule judged the screening. ⏱ records the moment
// the wand is on a part, which is what tells a rule that credited the
// right part from one that credited it by accident.

import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Check, HelpCircle, Timer, X } from 'lucide-react'
import { clsx } from 'clsx'
import { useDateFormat } from '../../i18n'
import { useSnackbar } from '../../components/Snackbar'
import {
  guardScanService, REVIEW_PARTS,
  type ReviewAnswer, type ReviewPart, type Screening, type ScreeningReviewInput,
} from '../../services/guardScanService'
import { OUTCOME_TEXT, PART_LABEL } from './screeningFormat'


/** The six that make a scan complete; feet are noted, not required. */
const SOP_PARTS = REVIEW_PARTS.filter((p) => p !== 'feet')


const ANSWERS: { value: ReviewAnswer; label: string; icon: typeof Check; tone: string }[] = [
  { value: 'yes', label: 'Scanned', icon: Check, tone: 'var(--ok)' },
  { value: 'no', label: 'Not scanned', icon: X, tone: 'var(--danger)' },
  { value: 'unsure', label: "Can't tell", icon: HelpCircle, tone: 'var(--text-dim)' },
]

function blank(): ScreeningReviewInput {
  return { real: 'yes', parts: {}, at: {}, note: '' }
}

function fromScreening(s: Screening): ScreeningReviewInput {
  const r = s.review
  return r ? { real: r.real, parts: { ...r.parts }, at: { ...r.at }, note: r.note ?? '' } : blank()
}

/** 12.4 -> '0:12'. */
function clock(secs: number): string {
  const whole = Math.max(0, Math.floor(secs))
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
}

export function ReviewForm({
  screening, now, onSeek, onSaved, onSavedNext,
}: {
  screening: Screening
  /** Where the footage is, in seconds after the screening started. */
  now: () => number | null
  /** Put the footage on a moment the reviewer stamped. */
  onSeek: (at: number) => void
  /** The screening as saved, review included. */
  onSaved?: (saved: Screening) => void
  /** After saving, go to the next screening (absent at the end of a list). */
  onSavedNext?: () => void
}) {
  const fmt = useDateFormat()
  const qc = useQueryClient()
  const { showError } = useSnackbar()
  const s = screening
  // Keyed by the caller on the screening and its review time, so a new
  // screening, or a review saved elsewhere, starts the form afresh.
  const [form, setForm] = useState<ScreeningReviewInput>(() => fromScreening(s))
  const [dirty, setDirty] = useState(false)

  const change = (next: ScreeningReviewInput) => { setForm(next); setDirty(true) }
  const answer = (part: ReviewPart, value: ReviewAnswer) =>
    change({ ...form, parts: { ...form.parts, [part]: value } })
  const stamp = (part: ReviewPart) => {
    const at = now()
    if (at == null) return
    // Seeing the wand on it IS seeing it scanned, unless already said.
    change({
      ...form,
      at: { ...form.at, [part]: Math.round(at * 10) / 10 },
      parts: { ...form.parts, [part]: form.parts[part] ?? 'yes' },
    })
  }

  const save = useMutation({
    mutationFn: (body: ScreeningReviewInput) => guardScanService.saveReview(s.id, body),
    onSuccess: () => {
      setDirty(false)
      qc.invalidateQueries({ queryKey: ['guardscan-screenings'] })
      qc.invalidateQueries({ queryKey: ['guardscan-report'] })
      qc.invalidateQueries({ queryKey: ['screening-by-alert'] })
    },
    onError: () => showError('Could not save the review'),
  })
  const submit = async (andNext: boolean) => {
    const body: ScreeningReviewInput = form.real === 'no'
      ? { real: 'no', parts: {}, at: {}, note: form.note.trim() }
      : { ...form, note: form.note.trim() }
    // Awaited here rather than in a per-call onSuccess: handing the saved
    // record back remounts this form (it is keyed on the review), and a
    // per-call callback does not fire for a form that has gone.
    let res
    try {
      res = await save.mutateAsync(body)
    } catch {
      return                                  // said by onError
    }
    if (andNext && onSavedNext) onSavedNext()
    else onSaved?.(res.data as Screening)
  }

  const answered = SOP_PARTS.filter((p) => form.parts[p]).length
  const outcome = !dirty && s.review_outcome ? OUTCOME_TEXT[s.review_outcome] : null
  const btn = 'rounded border border-[var(--border)] px-2 py-1 text-xs hover:bg-[var(--panel-2)] disabled:opacity-40'

  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-1.5">
        <span className="text-[var(--text-dim)]">Was someone being screened?</span>
        <span className="ml-auto flex gap-1">
          {(['yes', 'no', 'unsure'] as const).map((v) => (
            <button key={v} type="button" onClick={() => change({ ...form, real: v })}
                    aria-pressed={form.real === v}
                    className={clsx('rounded px-1.5 py-0.5 text-[11px] border',
                      form.real === v
                        ? 'border-[var(--accent)] bg-[var(--accent)] text-white'
                        : 'border-[var(--border)] hover:bg-[var(--panel-2)]')}>
              {v === 'yes' ? 'Yes' : v === 'no' ? 'No' : "Can't tell"}
            </button>
          ))}
        </span>
      </div>

      {form.real !== 'no' && (
        <>
          <div className="flex items-center text-[10px] text-[var(--text-dim)]">
            <span>Play the clip; press ⏱ when the wand is on a part</span>
            <button type="button" className="ml-auto underline hover:text-[var(--text)]"
                    onClick={() => change({
                      ...form,
                      parts: { ...form.parts, ...Object.fromEntries(SOP_PARTS.map((p) => [p, 'yes'])) },
                    })}>
              All scanned
            </button>
          </div>
          <ul className="space-y-0.5">
            {REVIEW_PARTS.map((part) => {
              const at = form.at[part]
              return (
                <li key={part} className="flex items-center gap-1">
                  <span className={clsx('min-w-0 flex-1 truncate',
                    part === 'feet' && 'text-[var(--text-dim)]',
                    form.parts[part] === 'no' && 'font-medium text-[var(--danger)]')}>
                    {PART_LABEL[part]}
                    {part === 'feet' && <span className="text-[9px]"> (noted only)</span>}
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
        </>
      )}

      <input
        value={form.note}
        maxLength={500}
        onChange={(e) => change({ ...form, note: e.target.value })}
        placeholder="Note (optional): what the system got wrong"
        className="w-full rounded border border-[var(--border)] bg-[var(--bg)] px-2 py-1 text-xs"
      />

      <div className="flex items-center gap-1.5">
        <button type="button" className={btn} disabled={save.isPending}
                onClick={() => submit(false)}>
          {s.review ? 'Update review' : 'Save review'}
        </button>
        {onSavedNext && (
          <button type="button" disabled={save.isPending} onClick={() => submit(true)}
                  className={clsx(btn, 'border-[var(--accent)] bg-[var(--accent)] text-white hover:opacity-90 hover:bg-[var(--accent)]')}>
            Save and next
          </button>
        )}
        <span className="ml-auto text-[10px] tabular-nums text-[var(--text-dim)]">
          {form.real === 'no' ? '' : `${answered}/${SOP_PARTS.length} parts`}
        </span>
      </div>

      {outcome && (
        <p className="text-[11px] leading-4" style={{ color: outcome.tone }}>{outcome.text}</p>
      )}
      {s.review?.by && s.reviewed_at && (
        <p className="text-[10px] text-[var(--text-dim)]">
          Reviewed by {s.review.by} · {fmt.dateTime(s.reviewed_at)}
        </p>
      )}
    </div>
  )
}
