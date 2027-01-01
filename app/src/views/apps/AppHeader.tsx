// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The header of an app's detail page — the same component whether the app
// is installed (AppView) or only listed in the catalog
// (UninstalledAppPage), so the two never drift apart again.
//
// One row: who the app is on the left, what you can do to it on the
// right. It used to be a tall hero with a separate back link, a stacked
// status column and full-size buttons, and it took as much height as the
// app's actual content.
import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Boxes, RefreshCw } from 'lucide-react'
import { Badge, Card } from '../../components/ui'
import { Switch } from '../../components/ui/Switch'
import { useConfirm } from '../../components/ui/ConfirmDialog'
import { useSnackbar } from '../../components/Snackbar'
import { useTranslation } from '../../i18n'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { statusVariant, type RegisteredApp } from '../AppCatalog'
import { usePermissions } from '../../hooks/usePermissions'

export function AppHeader({
  name, category, version, badges, summary, meta, actions, children, icon, sticky = true,
}: {
  /** Text, or a node when the page dresses its title. */
  name: ReactNode
  category?: string | null
  version?: string | null
  /** Extra badges after the version — status, pricing, "not installed". */
  badges?: ReactNode
  summary?: ReactNode
  /** A quiet line under the summary (provenance, links). */
  meta?: ReactNode
  /** Right-hand controls. Keep them `size="sm"`. */
  actions?: ReactNode
  /** Full-width content under the row: a notice, screenshots. */
  children?: ReactNode
  /** The tile's icon. Defaults to the generic app glyph; an app's own
   *  page passes its sidebar icon. */
  icon?: ReactNode
  /** Held under the top bar (3rem) while the page scrolls, as PageHeader
   *  is, so the app's name, switch and tabs stay one glance away. Off for
   *  a header whose children are tall (a screenshot strip). */
  sticky?: boolean
}) {
  const { t } = useTranslation()
  return (
    <Card className={sticky ? 'sticky top-12 z-30 px-4 py-3' : 'px-4 py-3'}>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
        <Link
          to="/app-catalog"
          className="grid h-8 w-8 shrink-0 place-items-center text-[var(--text-dim)] hover:bg-[var(--panel)] hover:text-[var(--text)]"
          title={t('appHeader.back')}
          aria-label={t('appHeader.back')}
        >
          <ArrowLeft size={16} />
        </Link>
        <div className="grid h-10 w-10 shrink-0 place-items-center border border-[var(--border)] bg-[var(--bg-2)]">
          <span className="text-[var(--accent,var(--text-dim))]">{icon ?? <Boxes size={20} />}</span>
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <h1 className="text-lg font-semibold leading-tight text-[var(--text)]">{name}</h1>
            {category && <Badge variant="info">{category}</Badge>}
            {version && <span className="text-xs text-[var(--text-dim)]">v{version}</span>}
            {badges}
          </div>
          {/* The whole sentence: cut at the card's edge it ended mid-word
              ("and the dwell …") on any window narrower than ~1800px. */}
          <p className="mt-0.5 text-sm leading-snug text-[var(--text-dim)]">
            {summary || t('appHeader.noSummary')}
          </p>
          {meta && <div className="mt-1">{meta}</div>}
        </div>
        {actions && <div className="ml-auto flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children}
    </Card>
  )
}

function formatUptime(seconds: number): string {
  const s = Math.floor(seconds)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  if (h < 24) return `${h}h ${m % 60}m`
  return `${Math.floor(h / 24)}d ${h % 24}h`
}

/** "Running · up 6h 15m ⟳" — the app's health beside its name, the same
 *  on its catalog page and on its own page in the sidebar. */
export function AppStatusBadges({ health, uptimeS, enabled, onRefresh, refreshing }: {
  health: string
  uptimeS?: number
  enabled: boolean
  onRefresh?: () => void
  refreshing?: boolean
}) {
  const { t } = useTranslation()
  return (
    <span className="inline-flex items-center gap-1.5 text-xs">
      <Badge variant={statusVariant(health)}>{health === 'ok' ? t('appHeader.running') : health}</Badge>
      {uptimeS != null && (
        <span className="text-[var(--text-dim)]">{t('appHeader.uptime', { uptime: formatUptime(uptimeS) })}</span>
      )}
      {enabled && onRefresh && (
        <button
          className="text-[var(--text-dim)] hover:text-[var(--text)]"
          title={t('appHeader.refreshStatus')}
          aria-label={t('appHeader.refreshStatus')}
          onClick={onRefresh}
        >
          <RefreshCw size={12} className={refreshing ? 'animate-spin' : ''} />
        </button>
      )}
    </span>
  )
}

/** The app's On/Off switch — the same control on its catalog page and on
 *  its own page in the sidebar. Turning an app off stops its detections
 *  and alerts on every camera at once, so that direction asks first;
 *  turning it on needs no second thought. */
export function AppEnableSwitch({ app }: { app: Pick<RegisteredApp, 'id' | 'name' | 'enabled'> }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const queryClient = useQueryClient()
  const { showSuccess, showError } = useSnackbar()
  const { isAdmin } = usePermissions()
  const toggle = useMutation({
    mutationFn: () => (app.enabled ? apiService.disableApp(app.id) : apiService.enableApp(app.id)),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['apps'] })
      showSuccess(
        app.enabled
          ? t('appHeader.disabledNotice', { name: app.name })
          : t('appHeader.enabledNamed', { name: app.name })
      )
    },
    onError: (e) => showError(extractApiError(e, t('appHeader.toggleFailed'))),
  })
  // Turning an app on or off is a site decision: the server lets only a
  // superuser do it. Anyone else got the switch, the confirmation and
  // then a refusal, so they do not get the switch (as with Configure).
  if (!isAdmin) return null
  return (
    <label
      className="inline-flex items-center gap-2 border border-[var(--border)] px-2.5 py-1 text-sm"
      title={app.enabled ? t('appHeader.turnOffHint') : t('appHeader.turnOnHint')}
    >
      <Switch
        checked={app.enabled}
        onChange={async () => {
          if (app.enabled) {
            const ok = await confirm({
              title: t('apps.confirmDisableTitle', { name: app.name }),
              message: t('apps.confirmDisableMessage'),
              confirmLabel: t('apps.disable'),
              danger: true,
            })
            if (!ok) return
          }
          toggle.mutate()
        }}
        disabled={toggle.isPending}
        label={t('appHeader.enabledNamed', { name: app.name })}
      />
      <span className={app.enabled ? '' : 'text-[var(--text-dim)]'}>
        {toggle.isPending ? t('common.working') : app.enabled ? t('common.on') : t('common.off')}
      </span>
    </label>
  )
}
