/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * A thin line above a plugin feature's page while it runs on a trial (or a
 * licence about to end): how long is left, where to ask for a longer
 * trial, and a box for a licence key. Administrators only; nothing for a
 * licence with time to spare.
 */

import { useState } from 'react'
import { ExternalLink, KeyRound } from 'lucide-react'
import { Button } from './ui'
import { Input } from './ui/form'
import { useSnackbar } from './Snackbar'
import { usePermissions } from '../hooks/usePermissions'
import { extractApiError } from '../lib/apiError'
import { ServerIdLine } from './ServerIdLine'
import { featureService, type FeatureView } from '../services/featureService'
import { daysLeft, trialRequestHref } from '../lib/featureLinks'

/** A licence (not a trial) shows the strip this many days before it ends. */
const RENEW_WARN_DAYS = 30

export function FeatureLicenceStrip({ view, onChanged }: { view: FeatureView; onChanged?: () => void }) {
  const { isSuperuser } = usePermissions()
  const { showError, showSuccess } = useSnackbar()
  const [entering, setEntering] = useState(false)
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const lic = view.licence
  const left = daysLeft(lic?.expires_at)
  const trial = lic?.plan === 'trial'
  if (!isSuperuser || !lic || left === null || (!trial && left > RENEW_WARN_DAYS)) return null
  const requestHref = trial ? trialRequestHref(view) : null

  const save = async () => {
    setBusy(true)
    try {
      await featureService.enterLicence(view.app_id, key.trim())
      showSuccess('Licence key saved')
      setKey('')
      setEntering(false)
      onChanged?.()
    } catch (e) {
      showError(extractApiError(e, 'The licence key was not accepted'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="border border-[var(--border)] bg-[var(--panel-2)] px-3 py-2 space-y-2 text-sm">
      <div className="flex items-center gap-3 flex-wrap">
        <span>
          {trial ? 'Trial' : 'Licence'}: {left === 0 ? 'ends today' : `${left} day${left === 1 ? '' : 's'} left`}
        </span>
        {requestHref && (
          <a href={requestHref} target="_blank" rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-[var(--accent)] hover:underline">
            Request an extended trial <ExternalLink size={12} />
          </a>
        )}
        <Button size="sm" variant="ghost" onClick={() => setEntering((v) => !v)}>
          <KeyRound size={12} /> Enter licence key
        </Button>
      </div>
      {entering && (
        <div className="space-y-2">
          <div className="flex gap-2">
            <Input value={key} onChange={(e) => setKey(e.target.value)} placeholder="Paste the licence key"
              autoComplete="off" spellCheck={false} />
            <Button disabled={busy || !key.trim()} onClick={save}>Use key</Button>
          </div>
          {lic.server_id && <ServerIdLine id={lic.server_id} />}
        </div>
      )}
    </div>
  )
}
