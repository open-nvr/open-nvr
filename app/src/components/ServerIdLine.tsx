/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * This server's ID beside a licence box: a licence sold for one server is
 * made out to it (server: services/server_identity.py), so the admin sends
 * it to whoever sells the licence.
 */

import { useState } from 'react'
import { Check, Copy } from 'lucide-react'
import { Button } from './ui'
import { useSnackbar } from './Snackbar'
import { copyText } from '../lib/copyText'

export function ServerIdLine({ id }: { id: string }) {
  const { showError } = useSnackbar()
  const [copied, setCopied] = useState(false)
  return (
    <div className="flex items-center gap-2 flex-wrap text-xs text-[var(--text-dim)]">
      <span>This server's ID:</span>
      <code className="font-mono text-[var(--text)] select-all">{id}</code>
      <Button size="sm" variant="ghost" title="Copy the server ID"
        onClick={async () => {
          try {
            await copyText(id)
            setCopied(true)
            setTimeout(() => setCopied(false), 1500)
          } catch {
            showError('Could not copy; select the ID and copy it by hand')
          }
        }}>
        {copied ? <Check size={12} /> : <Copy size={12} />}
      </Button>
      <span>Send it with your licence request: a licence is made out to one server.</span>
    </div>
  )
}
