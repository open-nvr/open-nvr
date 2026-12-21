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

function summaryOf(doc: DetectorDoc, id: string | null | undefined): string {
  return (doc.entries ?? []).find((e) => e.id === id)?.summary ?? id ?? 'another model'
}

export type OverloadNotice = {
  text: string
  /** A fixed profile to offer with one click, or null. Never set on Auto. */
  suggest: DetectorProfileName | null
}

/** What to say when the box has not kept up for some time, or null. */
export function overloadNotice(doc: DetectorDoc): OverloadNotice | null {
  const o = doc.overload
  if (!o?.overloaded) return null
  const shed = o.shed_pct ? ` and ${o.shed_pct}% were analysed only in part` : ''
  const base = `This box is not keeping up: ${o.missed_pct ?? 0}% of frames were not analysed${shed} `
    + `over the last ${o.window_minutes ?? 10} minutes.`
  if (o.action === 'step_down') {
    return { text: `${base} Auto is switching to ${summaryOf(doc, o.faster)}, which is faster.`, suggest: null }
  }
  if (o.action === 'suggest' && o.suggest_profile && PROFILE_ORDER.includes(o.suggest_profile as DetectorProfileName)) {
    const name = o.suggest_profile as DetectorProfileName
    return {
      text: `${base} ${summaryOf(doc, o.faster)} is installed and measured faster. `
        + `${PROFILE_TEXT[name].title} runs it; nothing is changed until you choose.`,
      suggest: name,
    }
  }
  if (o.reason === 'not_detector') {
    return {
      text: `${base} The detection model is only ${o.detector_share_pct ?? 0}% of the time spent on each frame, `
        + 'so a faster model would not fix it. Fewer cameras or a lower analysis rate would.',
      suggest: null,
    }
  }
  if (o.reason === 'manual') {
    return { text: `${base} The detector runs on settings made by hand, so no other model is offered here.`, suggest: null }
  }
  return {
    text: `${base} No installed model is measured faster than the one running. `
      + 'Fewer cameras or a lower analysis rate would help.',
    suggest: null,
  }
}

/** The line for a step down Auto made, or null when none is in effect. */
export function stepNotice(doc: DetectorDoc): string | null {
  const s = doc.stepped_down
  if (!s) return null
  const when = s.at ? ` on ${s.at.slice(0, 10)}` : ''
  // Name what was really short: frames missed, frames analysed in part, or both.
  const parts = [
    s.missed_pct ? `${s.missed_pct}% of frames were not analysed` : '',
    s.shed_pct ? `${s.shed_pct}% ${s.missed_pct ? '' : 'of frames '}were analysed only in part` : '',
  ].filter(Boolean)
  const cams = s.cameras != null ? ` with ${s.cameras} ${s.cameras === 1 ? 'camera' : 'cameras'}` : ''
  const why = parts.length ? ` (${parts.join(' and ')}${cams})` : ''
  return `Auto switched from ${summaryOf(doc, s.from)} to ${summaryOf(doc, s.to)}${when} because this box `
    + `did not keep up${why}. It stays on the faster model until you take this back.`
}

/** What to say about extra models that are loaded and unused, or null. */
export function idleModelsNotice(doc: DetectorDoc): string | null {
  const idle = doc.idle_models ?? []
  if (idle.length === 0) return null
  const names = idle.map((m) => m.summary).join('; ')
  return idle.length === 1
    ? `Still loaded, though no camera runs it now: ${names}. It keeps its memory until the detector restarts.`
    : `Still loaded, though no camera runs them now: ${names}. They keep their memory until the detector restarts.`
}

export type CameraModelLine = { camera: string; text: string; warn: boolean }

/** One line per camera that chose its own profile: what it runs, or why not. */
export function cameraModelLines(doc: DetectorDoc): CameraModelLine[] {
  return (doc.camera_models ?? []).map((c) => {
    const title = PROFILE_ORDER.includes(c.profile as DetectorProfileName)
      ? PROFILE_TEXT[c.profile as DetectorProfileName].title : c.profile
    if (!c.model) {
      return {
        camera: c.camera, warn: true,
        text: `${title} was chosen but cannot run here (${c.problem ?? 'unknown reason'}); `
          + 'this camera stays on the system model.',
      }
    }
    const same = c.model === doc.running
    return {
      camera: c.camera, warn: false,
      text: `${title}: ${summaryOf(doc, c.model)}${same ? ' (the model the system runs)' : ''}`,
    }
  })
}
