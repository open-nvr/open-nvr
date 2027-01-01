/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * A feature a separately installed plugin provides, shown where the
 * feature's page would be while it cannot run here: what it does, and what
 * it takes (install it, switch it on, a licence, or a trial). The same for
 * every such feature (server: services/pro_features.py). A plugin installs
 * here, not from the App Catalog: it is part of OpenNVR, not an app.
 */

import { useState } from 'react'
import { KeyRound, Sparkles } from 'lucide-react'
import { Badge, Button } from './ui'
import { Field, Input } from './ui/form'
import { useSnackbar } from './Snackbar'
import { usePermissions } from '../hooks/usePermissions'
import { extractApiError } from '../lib/apiError'
import { featureService, type FeatureView } from '../services/featureService'
import { pluginNotRunning, trialRequestHref } from '../lib/featureLinks'
import { ExtendedTrialLink, TrialOffer } from './TrialControls'
import { ServerIdLine } from './ServerIdLine'
import { useTranslation } from '../i18n'
import { PluginInstall } from './PluginInstall'

// Translation keys; rendered through t().
const STATE_TEXT: Record<FeatureView['state'], string> = {
  not_installed: 'proFeaturePanel.state.notInstalled',
  disabled: 'proFeaturePanel.state.disabled',
  unlicensed: 'proFeaturePanel.state.unlicensed',
  expired: 'proFeaturePanel.state.expired',
  ready: 'proFeaturePanel.state.ready',
}

export function ProFeaturePanel({ view, onChanged }: { view: FeatureView; onChanged?: () => void }) {
  const { t } = useTranslation()
  const { isAdmin } = usePermissions()
  const { showError, showSuccess } = useSnackbar()
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const requestHref = trialRequestHref(view)
  const notRunning = pluginNotRunning(view)
  const offerTrial = view.state === 'unlicensed' || view.state === 'disabled'

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true)
    try {
      await fn()
      showSuccess(ok)
      onChanged?.()
    } catch (e) {
      showError(extractApiError(e, t('proFeaturePanel.failed')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="max-w-2xl mx-auto my-8 border border-[var(--border)] bg-[var(--panel)] p-6 space-y-4">
      <div className="flex items-center gap-2">
        <Sparkles size={18} className="text-[var(--accent)]" />
        <h2 className="text-lg font-semibold">{view.title || view.feature}</h2>
        {/* i18n-ignore: product tier name */}
        <Badge variant="neutral">Pro</Badge>
      </div>
      {view.summary && <p className="text-sm">{view.summary}</p>}
      <p className="text-sm text-[var(--text-dim)]">
        {notRunning
          ? t('proFeaturePanel.notRunning')
          : <>{t(STATE_TEXT[view.state])}{view.licence?.message ? ` ${view.licence.message}` : ''}</>}
      </p>

      {!isAdmin ? (
        <p className="text-sm text-[var(--text-dim)]">{t('proFeaturePanel.askAdmin')}</p>
      ) : view.state === 'not_installed' ? (
        <PluginInstall view={view} onChanged={onChanged} />
      ) : notRunning ? (
        <PluginInstall view={view} onChanged={onChanged} again />
      ) : view.state === 'disabled' && !view.licence_required ? (
        <Button variant="primary" disabled={busy}
          onClick={() => run(() => featureService.enable(view.app_id), t('proFeaturePanel.switchedOn'))}>
          {t('proFeaturePanel.switchOn')}
        </Button>
      ) : (
        <div className="space-y-3">
          {offerTrial && (
            <TrialOffer view={view} busy={busy}
              onStart={(offer) => run(() => featureService.startTrial(view.app_id),
                offer === 'resume' ? t('proFeaturePanel.trialResumed') : t('proFeaturePanel.trialStarted'))} />
          )}
          <Field label={t('proFeaturePanel.licenceKey')}>
            <div className="flex gap-2">
              <Input value={key} onChange={(e) => setKey(e.target.value)} placeholder={t('proFeaturePanel.licenceKeyPlaceholder')}
                autoComplete="off" spellCheck={false} />
              <Button disabled={busy || !key.trim()}
                onClick={() => run(() => featureService.enterLicence(view.app_id, key.trim()), t('proFeaturePanel.licenceAccepted'))}>
                <KeyRound size={14} /> {t('proFeaturePanel.useKey')}
              </Button>
            </div>
          </Field>
          {requestHref && (
            <p className="text-sm">
              <ExtendedTrialLink href={requestHref}>{t('proFeaturePanel.extendedTrial')}</ExtendedTrialLink>
            </p>
          )}
          {view.licence?.server_id && <ServerIdLine id={view.licence.server_id} />}
        </div>
      )}
    </div>
  )
}
