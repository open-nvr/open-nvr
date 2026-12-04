/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

import { api } from '../lib/api'

// Entry-screening compliance: every screening the guard-scan app ruled
// on, the clean ones included. That is what makes the percentage mean
// something — complete scans over ALL screenings, not a complaint count.

export type Verdict = 'compliant' | 'partial' | 'incomplete' | 'no_scan'

export type Screening = {
  id: number
  session_id: string
  camera_id: number | null
  started_at: string | null
  ended_at: string | null
  verdict: Verdict | string
  score: number
  coverage: number | null
  order_score: number | null
  steps_done: string[]
  steps_missing: string[]
  /** Seconds after started_at at which each covered surface was
   *  credited. Empty for screenings recorded before the app sent it. */
  step_times?: Record<string, number>
  /** The rule the app judged it by; null before apps sent one. */
  rule?: ScreeningRule | null
  /** What a person saw on the recording, once someone has looked. */
  review?: ScreeningReviewRecord | null
  reviewed_at?: string | null
  review_outcome?: ReviewOutcome | null
  flagged: boolean
  ended_by: string | null
  duration_s: number | null
  engaged_s: number | null
  guard_key: string | null
  guard_name: string | null
  /** The alarm this screening raised, when it raised one. */
  alert_id: string | null
  // Names of the photos on this screening ('face', 'body', 'scene',
  // 'guard_face'); the bytes come from screeningImage() below.
  images: string[]
}

export type ScreeningRule = {
  surfaces?: string[]
  order_weight?: number
  weights?: Record<string, number>
  front_back?: 'face' | 'guard_side' | string
  split_legs?: boolean
  nearest_by?: string
  arm_width?: number
  torso_width?: number
  dwell_s?: number
  [key: string]: unknown
}

/** The parts a reviewer judges: the procedure as guards are seen doing
 *  it. Fixed, so answers compare across every rule tried against them.
 *  Feet are recorded but are not part of "complete". */
export const REVIEW_PARTS = [
  'left_arm', 'right_arm', 'front_upper', 'front_legs', 'back_upper', 'back_legs', 'feet',
] as const
export type ReviewPart = (typeof REVIEW_PARTS)[number]
export type ReviewAnswer = 'yes' | 'no' | 'unsure'

export type ScreeningReviewInput = {
  real: ReviewAnswer
  parts: Partial<Record<ReviewPart, ReviewAnswer>>
  /** Seconds after the screening started that the wand was seen on it. */
  at: Partial<Record<ReviewPart, number>>
  note: string
}
export type ScreeningReviewRecord = ScreeningReviewInput & { by?: string; by_id?: number }

/** The system's verdict set beside the reviewer's. */
export type ReviewOutcome = 'agrees' | 'too_strict' | 'missed_skip' | 'not_a_screening' | 'unsure'

export type ReviewTally = Record<ReviewOutcome | 'reviewed', number>

/** A screening under way, from the app's live progress (never stored). */
export type LiveScreening = {
  session: string
  camera_id: number
  started_at: string | null
  /** Seconds it had run when the app last said. */
  elapsed_s: number | null
  /** Surfaces covered so far, in the order they were. */
  done: string[]
  /** Required surfaces not covered yet. */
  missing: string[]
  /** The surface the wand is on now, as the rule sees it. */
  current: string | null
  flagged: boolean
}

export type Tally = {
  label?: string
  /** Axis-sized form of `label` ("Sep", "W37", "Sun 13"); the server
   *  builds it, because only it knows what the period means. */
  short?: string
  key?: string
  camera_id?: number
  screenings: number
  flagged: number
  compliant: number
  partial: number
  incomplete: number
  no_scan: number
  // null, not 0, when nothing was screened: no one walked past the
  // camera, and "100%" over an empty period is a lie.
  compliance: number | null
  mean_score: number | null
}

export type ComplianceReport = {
  days: number
  period: 'day' | 'week' | 'month'
  tz_offset_minutes: number
  generated_at: string
  totals: Tally
  buckets: Tally[]
  guards: Tally[]
  cameras: Tally[]
  /** How often each surface was skipped, worst first. */
  missed: { step: string; count: number }[]
  /** Hour of the operator's local day; only hours that saw somebody. */
  hours: (Tally & { hour: number })[]
  /** How often reviewers agreed with the system, in this period. */
  reviews?: ReviewTally
}

export const VERDICT_LABEL: Record<string, string> = {
  compliant: 'Complete',
  partial: 'Partial',
  incomplete: 'Incomplete',
  no_scan: 'No scan',
}

export const guardScanService = {
  getReport: (params: {
    days?: number
    period?: 'day' | 'week' | 'month'
    camera_id?: number
    tz_offset_minutes?: number
  }) => api.get('/api/v1/guardscan/report', { params }),

  listScreenings: (params?: {
    camera_id?: number
    verdict?: string
    // 'problems' is everything that was not a complete scan — the rows
    // an operator opens this page for.
    outcome?: 'problems' | 'compliant'

    guard?: string
    flagged?: boolean
    /** The screening an alarm is about (the alarm's evidence.session). */
    alert_id?: string
    /** true: reviewed ones; false: waiting for a review. */
    reviewed?: boolean
    from?: string
    to?: string
    skip?: number
    limit?: number
  }) => api.get('/api/v1/guardscan/screenings', { params }),

  // Through the JWT api client (hence AuthedImage, not a bare <img>):
  // a photo of a customer is as camera-scoped as the screening it
  // belongs to.
  screeningImage: (id: number, name: string, signal?: AbortSignal) =>
    api.get(`/api/v1/guardscan/screenings/${id}/images/${encodeURIComponent(name)}`,
            { responseType: 'blob', signal }),

  live: () => api.get('/api/v1/guardscan/live'),

  saveReview: (id: number, review: ScreeningReviewInput) =>
    api.put(`/api/v1/guardscan/screenings/${id}/review`, review),

  // The reviews as labels, for tuning the rule (tools/replay.py --labels).
  exportReviews: (days: number) =>
    api.get(`/api/v1/guardscan/reviews/export`, { params: { days }, responseType: 'blob' }),

  exportUrl: (days: number) => `/api/v1/guardscan/export?days=${days}`,
  exportCsv: (days: number, cameraId?: number) =>
    api.get(`/api/v1/guardscan/export`, {
      params: { days, ...(cameraId === undefined ? {} : { camera_id: cameraId }) },
      responseType: 'blob',
    }),
}
