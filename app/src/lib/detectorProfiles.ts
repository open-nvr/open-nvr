/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * The detector choice, as the AI page shows it. The detect-pipeline owns
 * the catalogue (detect-pipeline profiles.py) and core adds the profile an
 * administrator chose; this turns that document into one card per profile.
 * Pure, so it is tested without a browser (tests/detectorProfiles.test.mjs).
 */

export type DetectorMeasured = {
  people_found_pct: number
  vehicles_found_pct: number
  false_alarms: number
  ms_per_crop: [number, number]
  timed_on: string
}

export type DetectorEntry = {
  id: string
  summary: string
  licence: string
  chip: string | null
  max_cameras: number | null
  installed: boolean
  verified: boolean | null
  problem: string | null
  measured: DetectorMeasured | null
}

export type DetectorProfileName = 'auto' | 'accurate' | 'fast' | 'classic'

export type DetectorDoc = {
  available: boolean
  reason?: string
  hardware?: string
  chip?: string | null
  cameras?: number | null
  /** The profile the detector's own settings select ("manual" = set by hand). */
  profile?: string
  implicit?: boolean
  selected?: string | null
  running?: string | null
  running_model_id?: string
  /** The model did not load: the detector runs, but finds nothing. */
  detection_off?: boolean
  managed?: string | null
  restart_would_switch?: boolean
  would_run?: Partial<Record<DetectorProfileName, string>>
  entries?: DetectorEntry[]
  /** The profile chosen in the web interface, kept by core. */
  override?: string | null
  /** Chosen here and not yet picked up by the detector. */
  pending?: boolean
}

export const PROFILE_ORDER: DetectorProfileName[] = ['auto', 'accurate', 'fast', 'classic']

export const PROFILE_TEXT: Record<DetectorProfileName, { title: string; blurb: string }> = {
  auto: { title: 'Auto', blurb: 'Picks the model for this box and the number of cameras it analyses.' },
  accurate: { title: 'Accurate', blurb: 'The model that finds the most on this hardware.' },
  fast: { title: 'Fast', blurb: 'The lightest model: more cameras on one box.' },
  classic: { title: 'Classic', blurb: 'YOLO26n, the detector every earlier release shipped.' },
}

export type ProfileCard = {
  name: DetectorProfileName
  title: string
  blurb: string
  entry: DetectorEntry | null
  /** The profile in effect now (what the running detector was started with). */
  active: boolean
  /** Chosen in the web interface (may still be waiting for the restart). */
  chosen: boolean
  /** In use, but started with another model than it would pick now. */
  afterRestart: boolean
  /** Why it cannot be chosen, or null. */
  blocked: string | null
  capacity: string
  speed: string | null
}

/** The profile the running detector was started with, or null for hand settings. */
export function profileInEffect(doc: DetectorDoc): DetectorProfileName | null {
  const p = (doc.managed || doc.profile || '') as DetectorProfileName
  if (!PROFILE_ORDER.includes(p)) return null
  // The hardware default that found nothing better than the stock model
  // steps aside: the hand settings run, and nothing is "in effect".
  if (!doc.managed && doc.implicit && !doc.running) return null
  return p
}

export function capacityText(entry: DetectorEntry | null, chip: string | null | undefined): string {
  if (!entry) return ''
  if (entry.max_cameras != null && (!entry.chip || !chip || entry.chip === chip)) {
    return `Measured to hold ${entry.max_cameras} busy cameras on this board`
  }
  return 'Camera capacity not measured on this hardware'
}

export function speedText(entry: DetectorEntry | null, chip: string | null | undefined): string | null {
  const m = entry?.measured
  if (!m) return null
  // A time taken on another board says nothing about this one.
  if (!chip || !m.timed_on.includes(chip)) return null
  const [lo, hi] = m.ms_per_crop
  return lo === hi ? `${lo} ms per crop` : `${lo}–${hi} ms per crop`
}

export function profileCards(doc: DetectorDoc): ProfileCard[] {
  const byId = new Map((doc.entries ?? []).map((e) => [e.id, e]))
  const inEffect = profileInEffect(doc)
  return PROFILE_ORDER.map((name) => {
    const entry = byId.get(doc.would_run?.[name] ?? '') ?? null
    let blocked: string | null = null
    if (!entry) blocked = 'Not offered on this hardware'
    else if (!entry.installed) blocked = 'The model file is not installed on this box'
    else if (entry.problem) blocked = entry.problem
    return {
      name,
      title: PROFILE_TEXT[name].title,
      blurb: PROFILE_TEXT[name].blurb,
      entry,
      active: inEffect === name,
      afterRestart: inEffect === name && !!entry && !!doc.running && entry.id !== doc.running,
      chosen: doc.override === name,
      blocked,
      capacity: capacityText(entry, doc.chip),
      speed: speedText(entry, doc.chip),
    }
  })
}

/** One line on what runs and who chose it. */
export function runningLine(doc: DetectorDoc): string {
  const entry = (doc.entries ?? []).find((e) => e.id === doc.running)
  const what = entry ? entry.summary : (doc.running_model_id || 'the hand-set detector')
  let who = 'the settings of this install'
  const p = profileInEffect(doc)
  if (doc.managed && p) who = `${PROFILE_TEXT[p].title}, chosen here`
  else if (doc.managed === 'manual') who = 'hand settings, chosen here'
  else if (p) who = doc.implicit ? `${PROFILE_TEXT[p].title}, the default for this hardware` : `${PROFILE_TEXT[p].title}, set in the install`
  const cams = doc.cameras == null ? '' : ` · ${doc.cameras} camera${doc.cameras === 1 ? '' : 's'} analysed`
  return `${what} (${who})${cams}`
}
