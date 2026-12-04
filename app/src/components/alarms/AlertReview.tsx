// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Review one alarm from an app's own page: its photo, its description
// and the footage around it, in the same viewer the Alarms page uses.
//
// An app's Recent feed names the alarm by the alert_id the app gave it.
// The inbox has no lookup by that id, so this asks for the app's alarms
// on that camera around that time (a handful) and picks the one with
// that id. The inbox re-checks the viewer's camera scope, as it does
// everywhere.

import { useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useQuery } from '@tanstack/react-query'
import { AuthedImage } from '../AuthedImage'
import { alertsInboxService, type InboxAlert, type InboxPage } from '../../services/alertsInboxService'
import { AlarmEvidenceViewer, bestImageName } from './AlarmsTable'
import { AlertClip } from './AlertClip'
import { Modal } from '../Modal'
import { Skeleton } from '../ui'
import { apiService } from '../../lib/apiService'
import { guardScanService, type Screening } from '../../services/guardScanService'
import { ScreeningReview } from '../../views/guardscan/ScreeningReview'

/** How far around the feed's time to look: the feed's clock is the
 *  app's, the inbox's is core's, and the two may disagree a little. */
const SLACK_MS = 5 * 60_000

export function AlertReview({ sourceName, alertId, camera, at, onClose }: {
  sourceName: string
  alertId: string
  camera?: string | null
  at?: string | null
  onClose: () => void
}) {
  const atMs = at ? new Date(at).getTime() : NaN
  const found = useQuery({
    queryKey: ['alert-review', sourceName, alertId],
    queryFn: async () => {
      const { data } = await alertsInboxService.listInboxAlerts({
        source_name: sourceName,
        camera_id: camera ?? undefined,
        ...(Number.isFinite(atMs) ? {
          from: new Date(atMs - SLACK_MS).toISOString(),
          to: new Date(atMs + SLACK_MS).toISOString(),
        } : {}),
        limit: 100,
      })
      return ((data as InboxPage).alerts ?? []).find((a) => a.alert_id === alertId) ?? null
    },
    retry: 0,
    staleTime: 60_000,
  })

  const alert: InboxAlert | null | undefined = found.data
  if (alert) return <AlarmReviewer alert={alert} onClose={onClose} />
  return onTop(
    <Modal open title="Review alarm" onClose={onClose} widthClassName="w-[720px]">
      {found.isPending ? (
        <Skeleton className="h-64" />
      ) : (
        <p className="text-sm text-[var(--text-dim)]">
          {found.isError
            ? 'Could not look this alarm up right now.'
            : 'This alarm is not in the alarm list: it may have been removed, it may be on a camera you cannot see, or it was raised before the app started naming its alarms.'}
        </p>
      )}
    </Modal>,
  )
}

/** The review renders at the top of the page, not where it was opened.
 *  It is a fixed, full-screen overlay, and "fixed" is relative to the
 *  nearest ancestor with a CSS transform: the dashboard's widgets are
 *  laid out with one, so a review opened from the Open alarms widget was
 *  trapped inside the widget instead of covering the screen. */
function onTop(node: ReactNode) {
  return createPortal(node, document.body)
}

/** One alarm, reviewed: its photos when it has some (with the footage
 *  under them), else its description and the footage on their own. The
 *  alarm bell, the Alarms page and app pages all open this. */
export function AlarmReviewer({ alert, onClose }: { alert: InboxAlert; onClose: () => void }) {
  // An entry-screening alarm is about one screening, and the screening's
  // own review (the footage, every surface, when each was scanned) says
  // far more than the alarm's photos. Its evidence names the screening.
  const screening = typeof alert.evidence?.session === 'string' ? alert.evidence.session : null
  if (alert.source_name === GUARD_SCAN_APP && screening) {
    return onTop(<GuardScanAlarm alert={alert} screeningAlert={screening} onClose={onClose} />)
  }
  return <GenericAlarmReviewer alert={alert} onClose={onClose} />
}

const GUARD_SCAN_APP = 'guard-scan-compliance'

function GuardScanAlarm({ alert, screeningAlert, onClose }: {
  alert: InboxAlert
  screeningAlert: string
  onClose: () => void
}) {
  const found = useQuery({
    queryKey: ['screening-by-alert', screeningAlert],
    queryFn: async () => {
      const { data } = await guardScanService.listScreenings({ alert_id: screeningAlert, limit: 1 })
      return ((data as { screenings?: Screening[] }).screenings ?? [])[0] ?? null
    },
    retry: 0,
    staleTime: 60_000,
  })
  const cameras = useQuery({
    queryKey: ['cameras'],
    queryFn: async () => {
      const { data } = await apiService.getCameras()
      const list = Array.isArray(data) ? data : (data as { cameras?: unknown } | null)?.cameras
      return (Array.isArray(list) ? list : []) as { id: number; name: string }[]
    },
    retry: 0,
  })
  if (found.isPending) {
    return (
      <Modal open title={alert.title} onClose={onClose} widthClassName="w-[720px]">
        <Skeleton className="h-48 w-full" />
      </Modal>
    )
  }
  // Not recorded (yet, or by an older core): the alarm's own view.
  if (!found.data) return <GenericAlarmReviewer alert={alert} onClose={onClose} />
  return (
    <ScreeningReview
      screening={found.data}
      position={0}
      total={0}
      onClose={onClose}
      cameraName={(id) => id == null ? '—'
        : cameras.data?.find((c) => c.id === id)?.name ?? `cam${id}`}
    />
  )
}

function GenericAlarmReviewer({ alert, onClose }: { alert: InboxAlert; onClose: () => void }) {
  if (alert.images?.length) return onTop(<AlarmEvidenceViewer alert={alert} onClose={onClose} />)
  return onTop(
    <Modal open title={alert.title} onClose={onClose} widthClassName="w-[720px]">
      {alert.description && <p className="text-sm text-[var(--text-dim)]">{alert.description}</p>}
      <AlertClip alert={alert} />
    </Modal>,
  )
}

/** A small photo of one of an app's alarms, by the alert_id the app gave
 *  it, for its Recent feed; a click opens the alarm's review. All lines
 *  of a feed share one inbox query (same key), refreshed with the feed,
 *  and each photo is fetched once and kept. */
export function AlarmThumb({ sourceName, alertId }: { sourceName: string; alertId: string }) {
  const [open, setOpen] = useState(false)
  const alarms = useQuery({
    queryKey: ['app-alarms', sourceName],
    queryFn: async () => {
      const { data } = await alertsInboxService.listInboxAlerts({ source_name: sourceName, limit: 50 })
      return (data as InboxPage).alerts ?? []
    },
    staleTime: 10_000,
    refetchInterval: 15_000,
    retry: 0,
  })
  const alert = alarms.data?.find((a) => a.alert_id === alertId)
  const name = alert ? bestImageName(alert.images ?? []) : null
  if (!alert || !name) {
    // Keeps the lines aligned while the photo is on its way, or when an
    // alarm has none.
    return <span className="h-8 w-12 shrink-0 rounded bg-[var(--panel)]" aria-hidden="true" />
  }
  return (
    <>
      <AuthedImage
        queryKey={['alert-image', alert.id, name]}
        fetchBlob={(signal) => alertsInboxService.getAlertImage(alert.id, name, signal)}
        alt={`Evidence for: ${alert.title}`}
        className="h-8 w-12 shrink-0 cursor-zoom-in rounded object-cover"
        onClick={() => setOpen(true)}
      />
      {open && <AlarmReviewer alert={alert} onClose={() => setOpen(false)} />}
    </>
  )
}
