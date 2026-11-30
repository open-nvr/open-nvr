/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * A feature a separately installed plugin provides, shown where the
 * feature's page would be while it cannot run here: what it does, and what
 * it takes (install it, switch it on, a licence, or a trial). The same for
 * every such feature (server: services/pro_features.py).
 */

import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Boxes, ExternalLink, KeyRound, Sparkles } from 'lucide-react'
import { Badge, Button } from './ui'
import { Field, Input } from './ui/form'
import { useSnackbar } from './Snackbar'
import { usePermissions } from '../hooks/usePermissions'
import { extractApiError } from '../lib/apiError'
import { featureService, type FeatureView } from '../services/featureService'
import { trialRequestHref } from '../lib/featureLinks'
import { ServerIdLine } from './ServerIdLine'

const STATE_TEXT: Record<FeatureView['state'], string> = {
  not_installed: 'Not installed on this server.',
  disabled: 'Installed, but switched off.',
  unlicensed: 'Needs a licence to run.',
  expired: 'Its licence or trial has ended.',
  ready: 'Ready.',
}

export function ProFeaturePanel({ view, onChanged }: { view: FeatureView; onChanged?: () => void }) {
  const navigate = useNavigate()
  const { isSuperuser } = usePermissions()
  const { showError, showSuccess } = useSnackbar()
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const trialDays = view.trial?.days
  const requestHref = trialRequestHref(view)
  const canTrial = !!trialDays && !view.trial_used && (view.state === 'unlicensed' || view.state === 'disabled')

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true)
    try {
      await fn()
      showSuccess(ok)
      onChanged?.()
    } catch (e) {
      showError(extractApiError(e, 'That did not work'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="max-w-2xl mx-auto my-8 border border-[var(--border)] bg-[var(--panel)] p-6 space-y-4">
      <div className="flex items-center gap-2">
        <Sparkles size={18} className="text-[var(--accent)]" />
        <h2 className="text-lg font-semibold">{view.title || view.feature}</h2>
        <Badge variant="neutral">Pro</Badge>
      </div>
      {view.summary && <p className="text-sm">{view.summary}</p>}
      <p className="text-sm text-[var(--text-dim)]">
        {STATE_TEXT[view.state]}
        {view.licence?.message ? ` ${view.licence.message}` : ''}
      </p>

      {!isSuperuser ? (
        <p className="text-sm text-[var(--text-dim)]">Ask an administrator of this server to set it up.</p>
      ) : view.state === 'not_installed' ? (
        <Button variant="primary" onClick={() => navigate(`/app-catalog/${view.app_id}`)}>
          <Boxes size={14} /> Install from the App Catalog
        </Button>
      ) : view.state === 'disabled' && !view.licence_required ? (
        <Button variant="primary" disabled={busy}
          onClick={() => run(() => featureService.enable(view.app_id), 'Switched on')}>
          Switch it on
        </Button>
      ) : (
        <div className="space-y-3">
          {canTrial && (
            <Button variant="primary" disabled={busy}
              onClick={() => run(() => featureService.startTrial(view.app_id), 'Trial started')}>
              <Sparkles size={14} /> Start a {trialDays}-day trial
            </Button>
          )}
          <Field label="Licence key">
            <div className="flex gap-2">
              <Input value={key} onChange={(e) => setKey(e.target.value)} placeholder="Paste the licence key"
                autoComplete="off" spellCheck={false} />
              <Button disabled={busy || !key.trim()}
                onClick={() => run(() => featureService.enterLicence(view.app_id, key.trim()), 'Licence accepted')}>
                <KeyRound size={14} /> Use key
              </Button>
            </div>
          </Field>
          {requestHref && (
            <p className="text-sm">
              <a href={requestHref} target="_blank" rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-[var(--accent)] hover:underline">
                Need longer, or more cameras? Request an extended trial <ExternalLink size={12} />
              </a>
            </p>
          )}
          {view.licence?.server_id && <ServerIdLine id={view.licence.server_id} />}
        </div>
      )}
    </div>
  )
}
