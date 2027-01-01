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

import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bell, BellOff, Check, CheckCheck, Volume2, VolumeX } from 'lucide-react'
import {
  alertsInboxService,
  type RingConfig,
  type RingMode,
} from '../services/alertsInboxService'
import { useClickOutside } from '../hooks/useClickOutside'
import { useDateFormat, useTranslation, type Translate } from '../i18n'
import { useConfirm } from './ui/ConfirmDialog'
import { useUnackedAlerts } from '../lib/queries'
import { AlarmReviewer } from './alarms/AlertReview'
import { useAlarmSoundDenied } from '../hooks/usePermissions'
import { audioCtx, playPing, playSiren, playWail } from '../lib/alarmSound'
import type { InboxAlert } from '../services/alertsInboxService'

const SEVERITIES = ['critical', 'high', 'medium', 'low'] as const
const RING_MODES: RingMode[] = ['none', 'ping', 'continuous']

const SEVERITY_STYLE: Record<string, string> = {
  critical: 'bg-[var(--critical)] text-white',
  high: 'bg-[var(--danger)] text-white',
  medium: 'bg-[var(--warn)] text-black',
  low: 'bg-[var(--badge-neutral-bg)] text-[var(--badge-neutral-text)]',
}

// ── Sound off (per browser) ────────────────────────────────────────
//
// An operator next to a ringing console needs to stop the noise without
// acknowledging alarms they have not looked at yet. Muting is local to
// this browser (a wall display in another room keeps ringing), never
// touches the alarms themselves, and offers timed choices first so a
// forgotten mute ends on its own. Stored in localStorage so a reload
// does not quietly undo it, and shared by every tab of this browser.

const MUTE_KEY = 'opennvr.alarmSoundMutedUntil'
const MUTE_FOREVER = 'forever'
const MUTE_EVENT = 'opennvr-alarm-mute'

type MuteState = { muted: false } | { muted: true; until: number | null }

function readMute(): MuteState {
  try {
    const v = window.localStorage.getItem(MUTE_KEY)
    if (!v) return { muted: false }
    if (v === MUTE_FOREVER) return { muted: true, until: null }
    const until = Number(v)
    return Number.isFinite(until) && until > Date.now()
      ? { muted: true, until }
      : { muted: false }
  } catch {
    return { muted: false }
  }
}

/** Checked at the moment a ring would sound, so a timed mute ends on the
 *  next siren tick with nothing else to wake up. */
function isAlarmMuted(): boolean {
  return readMute().muted
}

function setAlarmMute(minutes: number | null | false) {
  try {
    if (minutes === false) window.localStorage.removeItem(MUTE_KEY)
    else
      window.localStorage.setItem(
        MUTE_KEY,
        minutes === null ? MUTE_FOREVER : String(Date.now() + minutes * 60_000),
      )
  } catch {
    /* storage blocked: nothing to persist, nothing muted */
  }
  // 'storage' fires only in OTHER tabs; this tab is told directly.
  window.dispatchEvent(new Event(MUTE_EVENT))
}

function useAlarmMute(): MuteState {
  const [state, setState] = useState<MuteState>(readMute)
  useEffect(() => {
    const sync = () => setState(readMute())
    window.addEventListener(MUTE_EVENT, sync)
    window.addEventListener('storage', sync)
    return () => {
      window.removeEventListener(MUTE_EVENT, sync)
      window.removeEventListener('storage', sync)
    }
  }, [])
  // Flip the button back when a timed mute runs out.
  const until = state.muted ? state.until : null
  useEffect(() => {
    if (until === null) return
    const t = window.setTimeout(
      () => setState(readMute()),
      Math.max(0, until - Date.now()) + 50,
    )
    return () => window.clearTimeout(t)
  }, [until])
  return state
}

const MUTE_CHOICES: { minutes: number | null; label: string }[] = [
  { minutes: 15, label: 'alerts.mute15m' },
  { minutes: 60, label: 'alerts.mute1h' },
  { minutes: 480, label: 'alerts.mute8h' },
  { minutes: null, label: 'alerts.muteUntilOn' },
]

/** Header button beside the bell: one click opens the "off for…" choices;
 *  when muted, one click turns sound straight back on. */
function AlarmSoundToggle({ accountSound }: { accountSound: boolean }) {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  const mute = useAlarmMute()
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useClickOutside(ref, open, () => setOpen(false))

  // An administrator turned this account's alarm sound off: nothing here
  // can turn it back on, so say so instead of offering a mute.
  if (!accountSound) {
    return (
      <span
        className="grid h-8 w-8 place-items-center rounded-md text-[var(--text-dim)]"
        title={t('alerts.soundOffForAccount')}
        aria-label={t('alerts.soundOffForAccount')}
        role="img"
      >
        <VolumeX size={17} />
      </span>
    )
  }

  const mutedLabel = mute.muted
    ? mute.until === null
      ? t('alerts.mutedIndefinitely')
      : t('alerts.mutedUntil', { time: fmt.time(mute.until) })
    : ''

  return (
    <div className="relative" ref={ref}>
      <button
        className={`grid h-8 w-8 place-items-center rounded-md transition-colors ${
          mute.muted
            ? 'bg-[var(--warn)] text-black'
            : 'text-[var(--text-dim)] hover:bg-[var(--panel-2)] hover:text-[var(--text)]'
        }`}
        onClick={() => (mute.muted ? setAlarmMute(false) : setOpen((s) => !s))}
        title={mute.muted ? `${mutedLabel} — ${t('alerts.unmute')}` : t('alerts.soundOn')}
        aria-label={mute.muted ? t('alerts.unmute') : t('alerts.muteFor')}
        aria-pressed={mute.muted}
      >
        {mute.muted ? <VolumeX size={17} /> : <Volume2 size={17} />}
      </button>
      {open && !mute.muted && (
        <div className="absolute right-0 mt-2 w-60 border border-[var(--border)] bg-[var(--panel)] text-sm z-50 shadow-2xl">
          <div className="px-3 py-2 border-b border-[var(--border)] font-semibold">
            {t('alerts.muteFor')}
          </div>
          {MUTE_CHOICES.map((c) => (
            <button
              key={c.label}
              className="block w-full text-left px-3 py-1.5 hover:bg-[var(--panel-2)]"
              onClick={() => {
                setAlarmMute(c.minutes)
                setOpen(false)
              }}
            >
              {t(c.label)}
            </button>
          ))}
          <div className="px-3 py-2 border-t border-[var(--border)] text-[11px] text-[var(--text-dim)]">
            {t('alerts.muteScope')}
          </div>
        </div>
      )}
    </div>
  )
}

/** Resume the shared AudioContext on user gestures until it is RUNNING.
 *  Deliberately not one-shot: a first gesture that fails to unlock
 *  (keyboard activation quirks, a still-suspended resume) must not burn
 *  the only chance — every further gesture retries until audio works. */
function useAudioUnlock() {
  useEffect(() => {
    const unlock = () => {
      const c = audioCtx()          // creates + resumes as needed
      if (c && c.state === 'running') {
        window.removeEventListener('pointerdown', unlock)
        window.removeEventListener('keydown', unlock)
      }
    }
    window.addEventListener('pointerdown', unlock)
    window.addEventListener('keydown', unlock)
    return () => {
      window.removeEventListener('pointerdown', unlock)
      window.removeEventListener('keydown', unlock)
    }
  }, [])
}

/** Is the audio engine actually able to sound right now? Re-checked on
 *  an interval while relevant, so the UI can SAY "sound blocked" instead
 *  of failing silently — the failure mode that looks exactly like
 *  'alarms don't work'. */
function useAudioBlocked(active: boolean): boolean {
  const [blocked, setBlocked] = useState(false)
  useEffect(() => {
    if (!active) {
      setBlocked(false)
      return
    }
    const check = () => {
      const c = audioCtx()
      setBlocked(!c || c.state !== 'running')
    }
    check()
    const t = window.setInterval(check, 1000)
    return () => window.clearInterval(t)
  }, [active])
  return blocked
}

// Fed the alarm's observed_at where there is one, so "3m ago" means the
// car was there three minutes ago rather than "we finished deciding three
// minutes ago". Under OCR backlog those differ, and a bell disagreeing
// with the row it links to is the same bug in miniature (#451).
function timeAgo(iso: string | null, t: Translate): string {
  if (!iso) return ''
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000)
  if (s < 60) return t('alertBell.secondsAgo', { n: Math.floor(s) })
  if (s < 3600) return t('alertBell.minutesAgo', { n: Math.floor(s / 60) })
  if (s < 86400) return t('alertBell.hoursAgo', { n: Math.floor(s / 3600) })
  return t('alertBell.daysAgo', { n: Math.floor(s / 86400) })
}

/** The severity word in the operator's language; an unknown one as it came. */
function severityLabel(severity: string, t: Translate): string {
  const key = `notifications.severity.${severity}`
  const text = t(key)
  return text === key ? severity : text
}

export function AlertBell() {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const [open, setOpen] = useState(false)
  // Outside the dropdown, so closing the list does not close the review.
  const [reviewing, setReviewing] = useState<InboxAlert | null>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  useClickOutside(panelRef, open, () => setOpen(false))
  useAudioUnlock()
  const qc = useQueryClient()
  // Off when the account lacks alerts.sound (lib/alarmSound silences
  // every sound); the alerts still show.
  const accountSound = !useAlarmSoundDenied()

  // Shared with the dashboard's alarm feed (lib/queries), which is also
  // where the keep-polling-in-a-background-tab rationale lives.
  const inbox = useUnackedAlerts()

  const ringCfg = useQuery({
    queryKey: ['alerts-inbox-ring-config'],
    queryFn: async () => {
      const { data } = await alertsInboxService.getRingConfig()
      return data as { ring: RingConfig }
    },
    staleTime: 60_000,
  })

  const ack = useMutation({
    mutationFn: (ids?: number[]) => alertsInboxService.ackInboxAlerts(ids),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['alerts-inbox-unacked'] })
      // The Alarms page and the Apps tab read the same table — an ack
      // from the bell must not leave them showing 'unacked' for 10s.
      qc.invalidateQueries({ queryKey: ['alarms-page'] })
      qc.invalidateQueries({ queryKey: ['alerts-inbox-page'] })
    },
  })

  const alerts = inbox.data?.alerts ?? []
  const unackedCount = inbox.data?.unacked_count ?? 0
  const ring = ringCfg.data?.ring

  // Ping on NEW arrivals only — never on page load (a shift change must
  // not replay the whole night), tracked by the highest id yet seen.
  const maxSeenId = useRef<number | null>(null)
  useEffect(() => {
    // Wait for BOTH the inbox and the ring policy: baselining before the
    // policy loads would swallow the ping for an alert arriving in that
    // window.
    if (!inbox.data || !ring) return
    const top = alerts.length ? Math.max(...alerts.map((a) => a.id)) : 0
    if (maxSeenId.current === null) {
      maxSeenId.current = top // baseline: what existed when we opened
      return
    }
    if (top > maxSeenId.current) {
      const fresh = alerts.filter((a) => a.id > (maxSeenId.current as number))
      maxSeenId.current = top
      if (ring && fresh.some((a) => ring[a.severity] === 'ping') && !isAlarmMuted()) playPing()
    }
  }, [inbox.data]) // eslint-disable-line react-hooks/exhaustive-deps

  // Continuous: repeats while ANY unacked alert maps to it. The sound
  // is picked by the WORST offender — one unacked critical alert makes
  // the wail override every beep (never both at once; layered sounds
  // would be mud), and the beep only returns once all criticals are
  // acknowledged.
  const sirenMode = useMemo<'wail' | 'beep' | null>(() => {
    if (!ring) return null
    const continuous = alerts.filter((a) => ring[a.severity] === 'continuous')
    if (continuous.length === 0) return null
    return continuous.some((a) => a.severity === 'critical')
      ? 'wail'
      : 'beep'
  }, [alerts, ring])
  const sirenActive = sirenMode !== null
  const audioBlocked = useAudioBlocked(accountSound && (sirenActive || unackedCount > 0))
  const enableSound = () => {
    const c = audioCtx()
    if (c) void c.resume()
    if (sirenMode === 'wail') playWail()
    else if (sirenMode === 'beep') playSiren()
    else playPing()               // audible confirmation either way
  }
  useEffect(() => {
    if (!sirenMode) return
    const sound = sirenMode === 'wail' ? playWail : playSiren
    // Mute is read per tick, not captured: muting silences the very next
    // cycle and a timed mute running out resumes the siren by itself.
    const play = () => { if (!isAlarmMuted()) sound() }
    play()
    const t = window.setInterval(play, 1600)
    return () => window.clearInterval(t)
  }, [sirenMode])

  return (
    <>
    <div className="relative" ref={panelRef}>
      <button
        aria-label={t('alerts.alarms')}
        className={`relative grid h-8 w-8 place-items-center rounded-md transition-colors ${
          sirenActive
            ? 'bg-[var(--critical)] text-white animate-pulse'
            : 'text-[var(--text-dim)] hover:bg-[var(--panel-2)] hover:text-[var(--text)]'
        }`}
        onClick={() => setOpen((s) => !s)}
        title={audioBlocked ? t('alertBell.alarmsSoundBlocked') : t('alerts.alarms')}
      >
        {audioBlocked ? <BellOff size={17} /> : <Bell size={17} />}
        {unackedCount > 0 && (
          <span className="absolute -top-0.5 -right-0.5 min-w-4 h-4 px-1 rounded-full bg-[var(--critical)] text-white text-[10px] font-semibold leading-4 text-center ring-2 ring-[var(--bg-2)]">
            {unackedCount > 99 ? '99+' : unackedCount}
          </span>
        )}
      </button>

      {open && (
        <div className="absolute right-0 mt-2 w-96 max-w-[90vw] overflow-hidden border border-[var(--border)] bg-[var(--panel)] text-sm z-50 shadow-2xl">
          {audioBlocked && (
            <button
              className="w-full text-left px-3 py-2 bg-[var(--warn)] text-black text-[12px] font-medium"
              onClick={enableSound}
            >
              {t('alertBell.soundBlockedEnable')}
            </button>
          )}
          <div className="flex items-center justify-between px-3 py-2 border-b border-[var(--border)]">
            <span className="font-semibold">
              {t('alerts.alarms')}{unackedCount ? ` (${unackedCount})` : ''}
            </span>
            <div className="flex items-center gap-2">
              {unackedCount > 0 && (
                <button
                  className="inline-flex items-center gap-1 px-2 py-0.5 hover:bg-[var(--panel-2)]"
                  // One click in a small dropdown silenced every alarm in
                  // scope; the count makes the consequence explicit first.
                  onClick={async () => {
                    const ok = await confirm({
                      title: t('alerts.confirmAckAllTitle'),
                      message: t('alerts.confirmAckAllMessage', { count: unackedCount }),
                      confirmLabel: t('alerts.ackAll'),
                    })
                    if (ok) ack.mutate(undefined)
                  }}
                  title={t('alerts.ackAll')}
                >
                  <CheckCheck size={13} /> {t('alerts.ackAll')}
                </button>
              )}
            </div>
          </div>


          <div className="max-h-96 overflow-y-auto">
            {alerts.length === 0 ? (
              <div className="px-3 py-6 text-center text-[var(--text-dim)]">
                <BellOff size={18} className="mx-auto mb-1" />
                {t('alerts.noUnacknowledged')}
              </div>
            ) : (
              alerts.map((a) => (
                <div
                  key={a.id}
                  className="px-3 py-2 border-b border-[var(--border)] last:border-b-0 flex items-start gap-2"
                >
                  <span
                    className={`mt-0.5 px-1.5 py-0.5 rounded text-[10px] uppercase ${
                      SEVERITY_STYLE[a.severity] ?? SEVERITY_STYLE.low
                    }`}
                  >
                    {severityLabel(a.severity, t)}
                  </span>
                  {/* The alarm itself opens its review — photo, footage —
                      so the bell is a way in, not only a counter. */}
                  <button
                    type="button"
                    className="flex-1 min-w-0 text-left hover:underline"
                    title={t('alertBell.reviewHint')}
                    onClick={() => { setReviewing(a); setOpen(false) }}
                  >
                    <div className="truncate font-medium">{a.title}</div>
                    <div className="text-[11px] text-[var(--text-dim)] truncate">
                      {[a.source_name, a.camera_id,
                        timeAgo(a.observed_at ?? a.fired_at, t)]
                        .filter(Boolean)
                        .join(' · ')}
                    </div>
                  </button>
                  <button
                    className="p-1 hover:bg-[var(--panel-2)]"
                    title={t('common.acknowledge')}
                    onClick={() => ack.mutate([a.id])}
                  >
                    <Check size={14} />
                  </button>
                </div>
              ))
            )}
          </div>

          <div className="p-2 border-t border-[var(--border)]">
            <Link
              to="/alerts-incidents"
              className="block w-full text-center px-3 py-1.5 bg-[var(--panel-2)] hover:bg-[var(--border)] font-medium"
              onClick={() => setOpen(false)}
            >
              {t('alerts.openHistory')}
            </Link>
          </div>
        </div>
      )}
      {reviewing && <AlarmReviewer alert={reviewing} onClose={() => setReviewing(null)} />}
    </div>
    <AlarmSoundToggle accountSound={accountSound} />
    </>
  )
}
