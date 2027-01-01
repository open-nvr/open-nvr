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
import { useTranslation } from '../i18n'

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
  const { t } = useTranslation()
  const m = card.entry?.measured
  if (!m) {
    return <div className="text-xs text-[var(--text-dim)]">{t('detectorPanel.notScored')}</div>
  }
  return (
    <dl className="grid grid-cols-3 gap-2 text-xs">
      <div><dt className="text-[var(--text-dim)]">{t('detectorPanel.peopleFound')}</dt><dd className="text-sm font-medium">{m.people_found_pct}%</dd></div>
      <div><dt className="text-[var(--text-dim)]">{t('detectorPanel.vehiclesFound')}</dt><dd className="text-sm font-medium">{m.vehicles_found_pct}%</dd></div>
      <div><dt className="text-[var(--text-dim)]">{t('detectorPanel.falseAlarms')}</dt><dd className="text-sm font-medium">{m.false_alarms}</dd></div>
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
  const { t } = useTranslation()
  const border = card.active
    ? 'border-[color-mix(in_oklab,var(--ok)_45%,var(--border))]'
    : 'border-[var(--border)]'
  return (
    <div className={`border ${border} bg-[var(--bg-2)] p-3 flex flex-col gap-2`}>
      <div className="flex items-center gap-2 flex-wrap">
        <span className="font-medium">{card.title}</span>
        {card.active && <Badge variant="success">{t('detectorPanel.inUse')}</Badge>}
        {card.chosen && !card.active && <Badge variant="info">{t('detectorPanel.chosenRestarting')}</Badge>}
      </div>
      <div className="text-xs text-[var(--text-dim)]">{card.blurb}</div>
      {card.entry && (
        <>
          <div className="text-sm">
            {card.afterRestart && <span className="text-[var(--text-dim)]">{t('detectorPanel.afterRestart')} </span>}
            {card.entry.summary}
          </div>
          <Numbers card={card} />
          <div className="text-xs text-[var(--text-dim)] space-y-0.5">
            {card.speed && <div>{card.speed}</div>}
            <div>{card.capacity}</div>
            <div>{t('detectorPanel.modelLicence', { licence: card.entry.licence })}</div>
          </div>
        </>
      )}
      {card.blocked && <div className="text-xs text-[var(--warn,#d9a441)]">{card.blocked}</div>}
      <div className="mt-auto pt-1">
        {card.chosen || (card.active && !otherChosen) ? (
          <span className="text-xs text-[var(--text-dim)] inline-flex items-center gap-1"><Check size={12} /> {t('detectorPanel.selected')}</span>
        ) : (
          <Button size="sm" variant="outline" disabled={!canChoose || busy || !!card.blocked}
            onClick={() => onChoose(card.name)}>
            {t('detectorPanel.useProfile', { title: card.title })}
          </Button>
        )}
      </div>
    </div>
  )
}

export function DetectorPanel() {
  const { t } = useTranslation()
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
      showSuccess(t('detectorPanel.saved'))
      queryClient.invalidateQueries({ queryKey: ['detector'] })
    },
    onError: (e) => showError(extractApiError(e, t('detectorPanel.changeFailed'))),
  })

  const takeBack = useMutation({
    mutationFn: async () => { await apiService.clearDetectorStepDown() },
    onSuccess: () => {
      showSuccess(t('detectorPanel.takenBack'))
      queryClient.invalidateQueries({ queryKey: ['detector'] })
    },
    onError: (e) => showError(extractApiError(e, t('detectorPanel.takeBackFailed'))),
  })

  const header = (badge?: ReactNode) => (
    <CardHeader className="flex-wrap">
      <ScanSearch size={16} className="text-[var(--text-dim)]" />
      <CardTitle>{t('detectorPanel.title')}</CardTitle>
      {badge && <div className="ml-auto">{badge}</div>}
    </CardHeader>
  )

  if (query.isError || (d && !d.available)) {
    const reason = d?.reason === 'disabled'
      ? t('detectorPanel.reasonDisabled')
      : d?.reason === 'unsupported'
        ? t('detectorPanel.reasonUnsupported')
        : t('detectorPanel.reasonNotAnswering')
    return (
      <Card>
        {header(<Badge variant="neutral">{t('detectorPanel.unavailable')}</Badge>)}
        <CardContent><div className="text-sm text-[var(--text-dim)]">{reason}</div></CardContent>
      </Card>
    )
  }
  if (query.isPending || !d) return <Skeleton className="h-40" />

  const cards = profileCards(d, t)
  const ask = async (profile: DetectorProfileName | null) => {
    const card = cards.find((c) => c.name === profile)
    const ok = await confirm({
      title: profile ? t('detectorPanel.confirmUseTitle', { title: card?.title ?? '' }) : t('detectorPanel.confirmInstallTitle'),
      message: profile && card?.entry
        ? t('detectorPanel.confirmUseMessage', { summary: card.entry.summary })
        : t('detectorPanel.confirmInstallMessage'),
      confirmLabel: profile ? t('detectorPanel.useProfile', { title: card?.title ?? '' }) : t('detectorPanel.useInstallSetting'),
    })
    if (ok) choose.mutate(profile)
  }

  const ownModels = cameraModelLines(d, t)
  const idleModels = idleModelsNotice(d, t)
  const overload = overloadNotice(d, t)
  const stepped = stepNotice(d, t)
  const askTakeBack = async () => {
    const ok = await confirm({
      title: t('detectorPanel.takeBackTitle'),
      message: t('detectorPanel.takeBackMessage'),
      confirmLabel: t('detectorPanel.goBack'),
    })
    if (ok) takeBack.mutate()
  }

  return (
    <Card>
      {header(d.pending ? <Badge variant="info">{t('detectorPanel.restartingToApply')}</Badge> : undefined)}
      <CardContent>
        <div className="space-y-3">
          <div className="text-sm">{t('detectorPanel.running', { line: runningLine(d, t) })}</div>
          {d.detection_off && (
            <div className="border border-[var(--danger,#e5484d)]/60 bg-[var(--danger,#e5484d)]/10 p-3 text-sm">
              {t('detectorPanel.detectionOff')}
            </div>
          )}
          {overload && !d.pending && (
            <div className="border border-[var(--warn,#d9a441)]/60 bg-[var(--warn,#d9a441)]/10 p-3 text-sm flex items-center gap-3 flex-wrap">
              <span className="flex-1 min-w-[16rem]">{overload.text}</span>
              {overload.suggest && (
                <Button size="sm" variant="outline" className="shrink-0"
                  disabled={!canChoose || choose.isPending} onClick={() => ask(overload.suggest)}>
                  {t('detectorPanel.useProfile', { title: cards.find((c) => c.name === overload.suggest)?.title ?? '' })}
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
                  {t('detectorPanel.goBackAccurate')}
                </Button>
              )}
            </div>
          )}
          {d.restart_would_switch && !d.pending && (
            <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3 text-xs text-[var(--text-dim)]">
              {t('detectorPanel.restartWouldSwitch')}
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
              <div className="text-sm">{t('detectorPanel.ownModels')}</div>
              {ownModels.map((c) => (
                <div key={c.camera} className={c.warn ? 'text-[var(--warn,#d9a441)]' : 'text-[var(--text-dim)]'}>
                  {c.camera}: {c.text}
                </div>
              ))}
              <div className="text-[var(--text-dim)]">{t('detectorPanel.ownModelsHint')}</div>
            </div>
          )}
          {idleModels && (
            <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3 text-xs text-[var(--text-dim)]">
              {idleModels}
            </div>
          )}
          <div className="flex items-center gap-3 flex-wrap text-xs text-[var(--text-dim)]">
            <span>
              {t('detectorPanel.footnote')}
            </span>
            {!canChoose && <span className="shrink-0">{t('detectorPanel.needsPermission')}</span>}
            {d.override && (
              <Button size="sm" variant="ghost" className="ml-auto shrink-0"
                disabled={!canChoose || choose.isPending} onClick={() => ask(null)}>
                {t('detectorPanel.useInstallSetting')}
              </Button>
            )}
          </div>
        </div>
      </CardContent>
    </Card>
  )
}
