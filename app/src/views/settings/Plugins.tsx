// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/**
 * Settings › Plugins: the features of OpenNVR that a separately installed
 * plugin provides (server: services/pro_features.py), such as Remote sites.
 * A plugin is not an app, so it is not in the App Catalog: it is listed,
 * installed and removed here (and installed from its own page too). Its
 * updates are on OpenNVR Updates, with the apps that release on their own.
 */

import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ExternalLink, Trash2 } from 'lucide-react'
import { Badge, Button, ErrorCard, Skeleton, type BadgeVariant } from '../../components/ui'
import { useConfirm } from '../../components/ui/ConfirmDialog'
import { useSnackbar } from '../../components/Snackbar'
import { HostCommand, PluginInstall } from '../../components/PluginInstall'
import { usePermissions } from '../../hooks/usePermissions'
import { extractApiError } from '../../lib/apiError'
import { pluginNotRunning } from '../../lib/featureLinks'
import { featureService, type FeatureState, type FeatureView } from '../../services/featureService'

const STATE: Record<FeatureState, [string, BadgeVariant]> = {
  not_installed: ['Not installed', 'neutral'],
  disabled: ['Switched off', 'warning'],
  unlicensed: ['Needs a licence', 'warning'],
  expired: ['Licence ended', 'destructive'],
  ready: ['Running', 'success'],
}

export function Plugins() {
  const { hasPermission } = usePermissions()
  const canInstall = hasPermission('apps.install')
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['features'], queryFn: featureService.list, staleTime: 10_000,
  })

  if (isLoading) return <Skeleton className="h-32" />
  if (isError) return <ErrorCard title="Could not load plugins" message={extractApiError(error, '')} onRetry={() => refetch()} />

  return (
    <div className="space-y-4 max-w-3xl">
      <p className="text-sm text-[var(--text-dim)]">
        Plugins add features to OpenNVR itself. Each is an image released by OpenNVR and updated from
        OpenNVR Updates. Apps that watch cameras are in the App Catalog.
      </p>
      {(data ?? []).map((v) => (
        <PluginRow key={v.feature} view={v} canInstall={canInstall} onChanged={() => void refetch()} />
      ))}
    </div>
  )
}

function PluginRow({ view, canInstall, onChanged }: { view: FeatureView; canInstall: boolean; onChanged: () => void }) {
  const confirm = useConfirm()
  const { showSuccess, showError } = useSnackbar()
  const [removeCommand, setRemoveCommand] = useState<string | null>(null)
  const info = view.install
  const notRunning = pluginNotRunning(view)
  const [label, variant] = notRunning
    ? ['Not running', 'destructive' as BadgeVariant]
    : STATE[view.state]
  const installed = view.state !== 'not_installed'
  const version = info?.installed_version ?? (installed ? null : info?.version)

  const remove = async () => {
    const ok = await confirm({
      title: `Remove ${view.title}?`,
      message: 'Its container stops and it is removed from this server. Its data is kept, so installing it again carries on where it left off, but a licence key has to be entered again, so keep a copy. A trial keeps running: it can be resumed until it ends, not started over.',
      confirmLabel: 'Remove',
      danger: true,
    })
    if (!ok) return
    try {
      await featureService.uninstall(view.app_id)
      showSuccess('Removal requested')
      onChanged()
    } catch (e) {
      const status = (e as { response?: { status?: number } })?.response?.status
      if (status === 403 && info?.remove_command) setRemoveCommand(info.remove_command)
      else showError(extractApiError(e, 'Could not remove it'))
    }
  }

  return (
    <div className="border border-[var(--border)] bg-[var(--panel)] p-4 space-y-3" data-testid={`plugin-${view.feature}`}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-semibold">{view.title || view.feature}</h3>
        <Badge variant="neutral">Pro</Badge>
        <Badge variant={variant}>{label}</Badge>
        {version && <span className="text-xs text-[var(--text-dim)]">v{version}</span>}
        {info?.update && info.update.signature !== 'failed' && (
          <Link to="/settings/updates"><Badge variant="info">Update to {info.update.version}</Badge></Link>
        )}
        <div className="ml-auto flex gap-2">
          {view.page && (
            <Link to={view.page}>
              <Button size="sm"><ExternalLink size={14} /> Open</Button>
            </Link>
          )}
          {installed && canInstall && (
            <Button size="sm" variant="ghost" onClick={remove}><Trash2 size={14} /> Remove</Button>
          )}
        </div>
      </div>
      {view.summary && <p className="text-sm text-[var(--text-dim)]">{view.summary}</p>}
      {(!installed || notRunning) && canInstall && <PluginInstall view={view} onChanged={onChanged} again={notRunning} />}
      {!installed && !canInstall && (
        <p className="text-sm text-[var(--text-dim)]">Ask an administrator of this server to install it.</p>
      )}
      {removeCommand && (
        <HostCommand command={removeCommand}
          note="One-click removal is off on this server. Run this in the OpenNVR folder on the server:" />
      )}
    </div>
  )
}
