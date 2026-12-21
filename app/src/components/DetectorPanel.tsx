/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Detection model: which detector the pipeline runs, and the choice between
 * the measured profiles (Auto, Accurate, Fast, Classic). One card per
 * profile with the model it would run on this box, what that model found on
 * our labelled footage, its licence and the cameras it was measured to hold.
 *
 * Choosing a profile needs ai.manage: it changes what is detected on every
 * camera. The detector applies a choice by restarting itself (a model is
 * never swapped under a running detector), so the card says so and the
 * change is confirmed first.
 */

import type { ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ScanSearch } from 'lucide-react'
import { apiService } from '../lib/apiService'
import { extractApiError } from '../lib/apiError'
import {
  cameraModelLines, idleModelsNotice, overloadNotice, profileCards, runningLine, stepNotice, type DetectorDoc, type DetectorProfileName, type ProfileCard,
} from '../lib/detectorProfiles'
import { usePermissions } from '../hooks/usePermissions'
import { useConfirm } from './ui/ConfirmDialog'
import { useSnackbar } from './Snackbar'
import { Badge, Button, Card, CardContent, CardHeader, CardTitle, Skeleton } from './ui'

function useDetector() {
  return useQuery({
    queryKey: ['detector'],
    queryFn: async () => {
      const { data } = await apiService.getDetector()
      return data as DetectorDoc
    },
    retry: 0,
    // Faster while a choice waits for the detector's restart, and while the
    // detector is away (it is away during that restart).
    refetchInterval: (q) => {
      const doc = q.state.data as DetectorDoc | undefined
      return doc && (doc.pending || !doc.available) ? 10_000 : 60_000
    },
  })
}

function Numbers({ card }: { card: ProfileCard }) {
  const m = card.entry?.measured
  if (!m) {
    return <div className="text-xs text-[var(--text-dim)]">Not scored on our labelled footage yet.</div>
  }
  return (
    <dl className="grid grid-cols-3 gap-2 text-xs">
      <div><dt className="text-[var(--text-dim)]">People found</dt><dd className="text-sm font-medium">{m.people_found_pct}%</dd></div>
      <div><dt className="text-[var(--text-dim)]">Vehicles found</dt><dd className="text-sm font-medium">{m.vehicles_found_pct}%</dd></div>
      <div><dt className="text-[var(--text-dim)]">False alarms</dt><dd className="text-sm font-medium">{m.false_alarms}</dd></div>
    </dl>
  )
}

function ProfileCardView({ card, canChoose, busy, otherChosen, onChoose }: {
  card: ProfileCard; canChoose: boolean; busy: boolean
  /** Another profile was chosen and waits for the restart: this one, still
   *  in use, can be chosen back. */
  otherChosen: boolean
  onChoose: (name: DetectorProfileName) => void
}) {
  const border = card.active
    ? 'border-[color-mix(in_oklab,var(--ok)_45%,var(--border))]'
    : 'border-[var(--border)]'
  return (
    <div className={`border ${border} bg-[var(--bg-2)] p-3 flex flex-col gap-2`}>
      <div className="flex items-center gap-2 flex-wrap">
        <span className="font-medium">{card.title}</span>
        {card.active && <Badge variant="success">In use</Badge>}
        {card.chosen && !card.active && <Badge variant="info">Chosen, restarting</Badge>}
      </div>
      <div className="text-xs text-[var(--text-dim)]">{card.blurb}</div>
      {card.entry && (
        <>
          <div className="text-sm">
            {card.afterRestart && <span className="text-[var(--text-dim)]">After a restart: </span>}
            {card.entry.summary}
          </div>
          <Numbers card={card} />
          <div className="text-xs text-[var(--text-dim)] space-y-0.5">
            {card.speed && <div>{card.speed}</div>}
            <div>{card.capacity}</div>
            <div>Model licence: {card.entry.licence}</div>
          </div>
        </>
      )}
      {card.blocked && <div className="text-xs text-[var(--warn,#d9a441)]">{card.blocked}</div>}
      <div className="mt-auto pt-1">
        {card.chosen || (card.active && !otherChosen) ? (
          <span className="text-xs text-[var(--text-dim)] inline-flex items-center gap-1"><Check size={12} /> Selected</span>
        ) : (
          <Button size="sm" variant="outline" disabled={!canChoose || busy || !!card.blocked}
            onClick={() => onChoose(card.name)}>
            Use {card.title}
          </Button>
        )}
      </div>
    </div>
  )
}

export function DetectorPanel() {
  const query = useDetector()
  const queryClient = useQueryClient()
  const confirm = useConfirm()
  const { showSuccess, showError } = useSnackbar()
  const canChoose = usePermissions().hasPermission('ai.manage')
  const d = query.data

  const choose = useMutation({
    mutationFn: async (profile: DetectorProfileName | null) => {
      await apiService.setDetector(profile)
      return profile
    },
    onSuccess: () => {
      showSuccess('Saved. The detector restarts within about a minute to load the model.')
      queryClient.invalidateQueries({ queryKey: ['detector'] })
    },
    onError: (e) => showError(extractApiError(e, 'Failed to change the detection model')),
  })

  const takeBack = useMutation({
    mutationFn: async () => { await apiService.clearDetectorStepDown() },
    onSuccess: () => {
      showSuccess('Taken back. The detector restarts within about a minute on the model Auto chooses.')
      queryClient.invalidateQueries({ queryKey: ['detector'] })
    },
    onError: (e) => showError(extractApiError(e, 'Failed to take the switch back')),
  })

  const header = (badge?: ReactNode) => (
    <CardHeader className="flex-wrap">
      <ScanSearch size={16} className="text-[var(--text-dim)]" />
      <CardTitle>Detection model</CardTitle>
      {badge && <div className="ml-auto">{badge}</div>}
    </CardHeader>
  )

  if (query.isError || (d && !d.available)) {
    const reason = d?.reason === 'disabled'
      ? 'The detection pipeline is turned off on this install.'
      : d?.reason === 'unsupported'
        ? 'The detection pipeline on this install is older than this page. Update it to choose a model here.'
        : 'The detection pipeline is not answering. If the model was just changed it is restarting, and this panel fills in again by itself.'
    return (
      <Card>
        {header(<Badge variant="neutral">Unavailable</Badge>)}
        <CardContent><div className="text-sm text-[var(--text-dim)]">{reason}</div></CardContent>
      </Card>
    )
  }
  if (query.isPending || !d) return <Skeleton className="h-40" />

  const cards = profileCards(d)
  const ask = async (profile: DetectorProfileName | null) => {
    const card = cards.find((c) => c.name === profile)
    const ok = await confirm({
      title: profile ? `Use ${card?.title}?` : "Go back to the install's setting?",
      message: (profile && card?.entry
        ? `The detector will run ${card.entry.summary}. `
        : 'The detector will follow the setting of this install. ')
        + 'It restarts to load the model, so detection pauses on every camera for up to a minute. '
        + 'A different model finds different things: alerts may change.',
      confirmLabel: profile ? `Use ${card?.title}` : 'Use the install setting',
    })
    if (ok) choose.mutate(profile)
  }

  const ownModels = cameraModelLines(d)
  const idleModels = idleModelsNotice(d)
  const overload = overloadNotice(d)
  const stepped = stepNotice(d)
  const askTakeBack = async () => {
    const ok = await confirm({
      title: 'Go back to the more accurate model?',
      message: 'The detector restarts on the model Auto chooses for the cameras analysed, so detection '
        + 'pauses on every camera for up to a minute. If the box still does not keep up, Auto switches '
        + 'to the faster model again after about ten minutes and says so here.',
      confirmLabel: 'Go back',
    })
    if (ok) takeBack.mutate()
  }

  return (
    <Card>
      {header(d.pending ? <Badge variant="info">Restarting to apply</Badge> : undefined)}
      <CardContent>
        <div className="space-y-3">
          <div className="text-sm">Running: {runningLine(d)}</div>
          {d.detection_off && (
            <div className="border border-[var(--danger,#e5484d)]/60 bg-[var(--danger,#e5484d)]/10 p-3 text-sm">
              Detection is off: the model did not load, so nothing is being detected. Choose another
              profile here, or check the detector's log.
            </div>
          )}
          {overload && !d.pending && (
            <div className="border border-[var(--warn,#d9a441)]/60 bg-[var(--warn,#d9a441)]/10 p-3 text-sm flex items-center gap-3 flex-wrap">
              <span className="flex-1 min-w-[16rem]">{overload.text}</span>
              {overload.suggest && (
                <Button size="sm" variant="outline" className="shrink-0"
                  disabled={!canChoose || choose.isPending} onClick={() => ask(overload.suggest)}>
                  Use {cards.find((c) => c.name === overload.suggest)?.title}
                </Button>
              )}
            </div>
          )}
          {stepped && (
            <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3 text-sm flex items-center gap-3 flex-wrap">
              <span className="flex-1 min-w-[16rem]">{stepped}</span>
              {d.step_down && (
                <Button size="sm" variant="outline" className="shrink-0"
                  disabled={!canChoose || takeBack.isPending} onClick={askTakeBack}>
                  Go back to the more accurate model
                </Button>
              )}
            </div>
          )}
          {d.restart_would_switch && !d.pending && (
            <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3 text-xs text-[var(--text-dim)]">
              The number of cameras has changed since the detector started. Auto would now run another
              model; it switches the next time the detector restarts, not on its own.
            </div>
          )}
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {cards.map((c) => (
              <ProfileCardView key={c.name} card={c} canChoose={canChoose} busy={choose.isPending}
                otherChosen={!!d.pending && cards.some((o) => o.chosen && o.name !== c.name)} onChoose={ask} />
            ))}
          </div>
          {ownModels.length > 0 && (
            <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3 text-xs space-y-1">
              <div className="text-sm">Cameras with their own model</div>
              {ownModels.map((c) => (
                <div key={c.camera} className={c.warn ? 'text-[var(--warn,#d9a441)]' : 'text-[var(--text-dim)]'}>
                  {c.camera}: {c.text}
                </div>
              ))}
              <div className="text-[var(--text-dim)]">Set per camera under Settings, Detection.</div>
            </div>
          )}
          {idleModels && (
            <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3 text-xs text-[var(--text-dim)]">
              {idleModels}
            </div>
          )}
          <div className="flex items-center gap-3 flex-wrap text-xs text-[var(--text-dim)]">
            <span>
              Found = share of labelled people and vehicles detected on our test footage. Capacity is with
              every camera busy at once, so real sites usually fit more.
            </span>
            {!canChoose && <span className="shrink-0">Changing the model needs the AI manage permission.</span>}
            {d.override && (
              <Button size="sm" variant="ghost" className="ml-auto shrink-0"
                disabled={!canChoose || choose.isPending} onClick={() => ask(null)}>
                Use the install setting
              </Button>
            )}
          </div>
        </div>
      </CardContent>
    </Card>
  )
}
