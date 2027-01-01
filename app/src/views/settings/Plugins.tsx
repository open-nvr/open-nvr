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
import { useTranslation } from '../../i18n'
import { pluginNotRunning } from '../../lib/featureLinks'
import { featureService, type FeatureState, type FeatureView } from '../../services/featureService'

// Translation keys, passed to t() where the badge is rendered.
const STATE: Record<FeatureState, [string, BadgeVariant]> = {
  not_installed: ['plugins.state.notInstalled', 'neutral'],
  disabled: ['plugins.state.disabled', 'warning'],
  unlicensed: ['plugins.state.unlicensed', 'warning'],
  expired: ['plugins.state.expired', 'destructive'],
  ready: ['plugins.state.ready', 'success'],
}

export function Plugins() {
  const { t } = useTranslation()
  const { hasPermission } = usePermissions()
  const canInstall = hasPermission('apps.install')
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['features'], queryFn: featureService.list, staleTime: 10_000,
  })

  if (isLoading) return <Skeleton className="h-32" />
  if (isError) return <ErrorCard title={t('plugins.loadFailed')} message={extractApiError(error, '')} onRetry={() => refetch()} />

  return (
    <div className="space-y-4 max-w-3xl">
      <p className="text-sm text-[var(--text-dim)]">
        {t('plugins.intro')}
      </p>
      {(data ?? []).map((v) => (
        <PluginRow key={v.feature} view={v} canInstall={canInstall} onChanged={() => void refetch()} />
      ))}
    </div>
  )
}

function PluginRow({ view, canInstall, onChanged }: { view: FeatureView; canInstall: boolean; onChanged: () => void }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const { showSuccess, showError } = useSnackbar()
  const [removeCommand, setRemoveCommand] = useState<string | null>(null)
  const info = view.install
  const notRunning = pluginNotRunning(view)
  const [labelKey, variant] = notRunning
    ? ['plugins.state.notRunning', 'destructive' as BadgeVariant]
    : STATE[view.state]
  const installed = view.state !== 'not_installed'
  const version = info?.installed_version ?? (installed ? null : info?.version)

  const remove = async () => {
    const ok = await confirm({
      title: t('plugins.removeTitle', { name: view.title }),
      message: t('plugins.removeMessage'),
      confirmLabel: t('common.remove'),
      danger: true,
    })
    if (!ok) return
    try {
      await featureService.uninstall(view.app_id)
      showSuccess(t('plugins.removalRequested'))
      onChanged()
    } catch (e) {
      const status = (e as { response?: { status?: number } })?.response?.status
      if (status === 403 && info?.remove_command) setRemoveCommand(info.remove_command)
      else showError(extractApiError(e, t('plugins.removeFailed')))
    }
  }

  return (
    <div className="border border-[var(--border)] bg-[var(--panel)] p-4 space-y-3" data-testid={`plugin-${view.feature}`}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-semibold">{view.title || view.feature}</h3>
        <Badge variant="neutral">{t('plugins.pro')}</Badge>
        <Badge variant={variant}>{t(labelKey)}</Badge>
        {version && <span className="text-xs text-[var(--text-dim)]">v{version}</span>}
        {info?.update && info.update.signature !== 'failed' && (
          <Link to="/settings/updates"><Badge variant="info">{t('plugins.updateTo', { version: info.update.version })}</Badge></Link>
        )}
        <div className="ml-auto flex gap-2">
          {view.page && (
            <Link to={view.page}>
              <Button size="sm"><ExternalLink size={14} /> {t('common.open')}</Button>
            </Link>
          )}
          {installed && canInstall && (
            <Button size="sm" variant="ghost" onClick={remove}><Trash2 size={14} /> {t('common.remove')}</Button>
          )}
        </div>
      </div>
      {view.summary && <p className="text-sm text-[var(--text-dim)]">{view.summary}</p>}
      {(!installed || notRunning) && canInstall && <PluginInstall view={view} onChanged={onChanged} again={notRunning} />}
      {!installed && !canInstall && (
        <p className="text-sm text-[var(--text-dim)]">{t('plugins.askAdmin')}</p>
      )}
      {removeCommand && (
        <HostCommand command={removeCommand}
          note={t('plugins.removeCommandNote')} />
      )}
    </div>
  )
}
