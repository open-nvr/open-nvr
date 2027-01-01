/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * The detector choice, as the AI page shows it. The detect-pipeline owns
 * the catalogue (detect-pipeline profiles.py) and core adds the profile an
 * administrator chose; this turns that document into one card per profile.
 * Pure, so it is tested without a browser (tests/detectorProfiles.test.mjs).
 */

import type { Translate } from '../locales/types'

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

/** The load verdict (detect-pipeline overload.py). */
export type DetectorOverload = {
  overloaded: boolean
  since?: string | null
  missed_pct?: number
  /** Analysed, but with regions left out because of load. */
  shed_pct?: number
  window_minutes?: number
  detector_share_pct?: number | null
  /** step_down: Auto is about to switch. suggest: a fixed profile, offer only. */
  action?: 'step_down' | 'suggest' | 'none'
  reason?: 'fastest' | 'not_detector' | 'manual' | null
  suggest_profile?: string | null
  faster?: string | null
}

/** Auto runs `to` because `from` did not keep up. */
export type DetectorStep = {
  from: string
  to: string
  at?: string | null
  missed_pct?: number
  shed_pct?: number
  cameras?: number | null
}

/** One camera's own profile: the model it runs, or why it stays on the system's. */
export type CameraModel = {
  camera: string
  profile: string
  model: string | null
  problem: string | null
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
  overload?: DetectorOverload
  /** The step down in effect in the running detector. */
  stepped_down?: DetectorStep | null
  /** The step down core holds (null once taken back). */
  step_down?: DetectorStep | null
  /** Cameras that chose a profile of their own in their detection settings. */
  camera_models?: CameraModel[]
  /** Extra models still loaded that no camera runs any more. */
  idle_models?: { model: string; summary: string }[]
}

export const PROFILE_ORDER: DetectorProfileName[] = ['auto', 'accurate', 'fast', 'classic']

/** Translation keys: the text is looked up where it is shown. */
export const PROFILE_TEXT: Record<DetectorProfileName, { title: string; blurb: string }> = {
  auto: { title: 'detectorProfiles.autoTitle', blurb: 'detectorProfiles.autoBlurb' },
  accurate: { title: 'detectorProfiles.accurateTitle', blurb: 'detectorProfiles.accurateBlurb' },
  fast: { title: 'detectorProfiles.fastTitle', blurb: 'detectorProfiles.fastBlurb' },
  classic: { title: 'detectorProfiles.classicTitle', blurb: 'detectorProfiles.classicBlurb' },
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

export function capacityText(entry: DetectorEntry | null, chip: string | null | undefined, t: Translate): string {
  if (!entry) return ''
  if (entry.max_cameras != null && (!entry.chip || !chip || entry.chip === chip)) {
    return t('detectorProfiles.capacityMeasured', { count: entry.max_cameras })
  }
  return t('detectorProfiles.capacityNotMeasured')
}

export function speedText(entry: DetectorEntry | null, chip: string | null | undefined, t: Translate): string | null {
  const m = entry?.measured
  if (!m) return null
  // A time taken on another board says nothing about this one.
  if (!chip || !m.timed_on.includes(chip)) return null
  const [lo, hi] = m.ms_per_crop
  return lo === hi ? t('detectorProfiles.speedOne', { ms: lo }) : t('detectorProfiles.speedRange', { lo, hi })
}

export function profileCards(doc: DetectorDoc, t: Translate): ProfileCard[] {
  const byId = new Map((doc.entries ?? []).map((e) => [e.id, e]))
  const inEffect = profileInEffect(doc)
  return PROFILE_ORDER.map((name) => {
    const entry = byId.get(doc.would_run?.[name] ?? '') ?? null
    let blocked: string | null = null
    if (!entry) blocked = t('detectorProfiles.blockedNotOffered')
    else if (!entry.installed) blocked = t('detectorProfiles.blockedNotInstalled')
    else if (entry.problem) blocked = entry.problem
    return {
      name,
      title: t(PROFILE_TEXT[name].title),
      blurb: t(PROFILE_TEXT[name].blurb),
      entry,
      active: inEffect === name,
      afterRestart: inEffect === name && !!entry && !!doc.running && entry.id !== doc.running,
      chosen: doc.override === name,
      blocked,
      capacity: capacityText(entry, doc.chip, t),
      speed: speedText(entry, doc.chip, t),
    }
  })
}

/** One line on what runs and who chose it. */
export function runningLine(doc: DetectorDoc, t: Translate): string {
  const entry = (doc.entries ?? []).find((e) => e.id === doc.running)
  const what = entry ? entry.summary : (doc.running_model_id || t('detectorProfiles.handSetDetector'))
  let who = t('detectorProfiles.whoInstallSettings')
  const p = profileInEffect(doc)
  if (doc.managed && p) who = t('detectorProfiles.whoChosenHere', { profile: t(PROFILE_TEXT[p].title) })
  else if (doc.managed === 'manual') who = t('detectorProfiles.whoHandSettings')
  else if (p) {
    who = doc.implicit
      ? t('detectorProfiles.whoHardwareDefault', { profile: t(PROFILE_TEXT[p].title) })
      : t('detectorProfiles.whoSetInInstall', { profile: t(PROFILE_TEXT[p].title) })
  }
  if (doc.cameras == null) return t('detectorProfiles.running', { what, who })
  return t(doc.cameras === 1 ? 'detectorProfiles.runningCameras.one' : 'detectorProfiles.runningCameras.other',
    { what, who, count: doc.cameras })
}

function summaryOf(doc: DetectorDoc, id: string | null | undefined, t: Translate): string {
  return (doc.entries ?? []).find((e) => e.id === id)?.summary ?? id ?? t('detectorProfiles.anotherModel')
}

export type OverloadNotice = {
  text: string
  /** A fixed profile to offer with one click, or null. Never set on Auto. */
  suggest: DetectorProfileName | null
}

/** What to say when the box has not kept up for some time, or null. */
export function overloadNotice(doc: DetectorDoc, t: Translate): OverloadNotice | null {
  const o = doc.overload
  if (!o?.overloaded) return null
  const figures = { missed: o.missed_pct ?? 0, shed: o.shed_pct ?? 0, minutes: o.window_minutes ?? 10 }
  const base = o.shed_pct ? t('detectorProfiles.overloadBaseShed', figures) : t('detectorProfiles.overloadBase', figures)
  if (o.action === 'step_down') {
    return { text: `${base} ${t('detectorProfiles.overloadStepDown', { model: summaryOf(doc, o.faster, t) })}`, suggest: null }
  }
  if (o.action === 'suggest' && o.suggest_profile && PROFILE_ORDER.includes(o.suggest_profile as DetectorProfileName)) {
    const name = o.suggest_profile as DetectorProfileName
    return {
      text: `${base} ${t('detectorProfiles.overloadSuggest', { model: summaryOf(doc, o.faster, t), profile: t(PROFILE_TEXT[name].title) })}`,
      suggest: name,
    }
  }
  if (o.reason === 'not_detector') {
    return {
      text: `${base} ${t('detectorProfiles.overloadNotDetector', { share: o.detector_share_pct ?? 0 })}`,
      suggest: null,
    }
  }
  if (o.reason === 'manual') {
    return { text: `${base} ${t('detectorProfiles.overloadManual')}`, suggest: null }
  }
  return {
    text: `${base} ${t('detectorProfiles.overloadFastest')}`,
    suggest: null,
  }
}

/** The line for a step down Auto made, or null when none is in effect. */
export function stepNotice(doc: DetectorDoc, t: Translate): string | null {
  const s = doc.stepped_down
  if (!s) return null
  // Name what was really short: frames missed, frames analysed in part, or both.
  const figures = { missed: s.missed_pct ?? 0, shed: s.shed_pct ?? 0 }
  let why = ''
  if (s.missed_pct && s.shed_pct) why = t('detectorProfiles.stepWhyBoth', figures)
  else if (s.missed_pct) why = t('detectorProfiles.stepWhyMissed', figures)
  else if (s.shed_pct) why = t('detectorProfiles.stepWhyShed', figures)
  if (why && s.cameras != null) {
    why = t(s.cameras === 1 ? 'detectorProfiles.stepWhyCameras.one' : 'detectorProfiles.stepWhyCameras.other',
      { why, count: s.cameras })
  }
  const values = { from: summaryOf(doc, s.from, t), to: summaryOf(doc, s.to, t), date: s.at ? s.at.slice(0, 10) : '', why }
  if (s.at) return t(why ? 'detectorProfiles.stepDateWhy' : 'detectorProfiles.stepDate', values)
  return t(why ? 'detectorProfiles.stepWhy' : 'detectorProfiles.step', values)
}

/** What to say about extra models that are loaded and unused, or null. */
export function idleModelsNotice(doc: DetectorDoc, t: Translate): string | null {
  const idle = doc.idle_models ?? []
  if (idle.length === 0) return null
  const names = idle.map((m) => m.summary).join('; ')
  return idle.length === 1
    ? t('detectorProfiles.idleModels.one', { names })
    : t('detectorProfiles.idleModels.other', { names })
}

export type CameraModelLine = { camera: string; text: string; warn: boolean }

/** One line per camera that chose its own profile: what it runs, or why not. */
export function cameraModelLines(doc: DetectorDoc, t: Translate): CameraModelLine[] {
  return (doc.camera_models ?? []).map((c) => {
    const title = PROFILE_ORDER.includes(c.profile as DetectorProfileName)
      ? t(PROFILE_TEXT[c.profile as DetectorProfileName].title) : c.profile
    if (!c.model) {
      return {
        camera: c.camera, warn: true,
        text: t('detectorProfiles.cameraCannotRun', { profile: title, problem: c.problem ?? t('detectorProfiles.unknownReason') }),
      }
    }
    const same = c.model === doc.running
    const model = summaryOf(doc, c.model, t)
    return {
      camera: c.camera, warn: false,
      text: same
        ? t('detectorProfiles.cameraRunsSystem', { profile: title, model })
        : t('detectorProfiles.cameraRuns', { profile: title, model }),
    }
  })
}
