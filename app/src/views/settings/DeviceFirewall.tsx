/**
 * Copyright (c) 2026 OpenNVR
 * This file is part of OpenNVR.
 *
 * OpenNVR is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * OpenNVR is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.
 */

import { useCallback, useEffect, useState } from 'react'
import { useSnackbar } from '../../components/Snackbar'
import { Badge, Button, ErrorCard, Skeleton } from '../../components/ui'
import { apiService } from '../../lib/apiService'
import { rich, useDateFormat, useTranslation, type DateFormatters, type Translate } from '../../i18n'
import { useConfirm } from '../../components/ui/ConfirmDialog'
import { usePermissions } from '../../hooks/usePermissions'

type Device = {
  id: number
  ip_address: string | null
  label: string | null
  status: 'approved' | 'pending' | 'blocked' | null
  user_agent: string | null
  attempt_count: number
  auto_enrolled: boolean
  last_seen: string | null
}

/** Condense a user-agent into something an admin can recognise at a glance. */
function describeAgent(ua: string | null, t: Translate): string {
  if (!ua) return t('deviceFirewall.unknownBrowser')
  // i18n-ignore-start: browser and system names
  const browser =
    /Edg\//.test(ua) ? 'Edge'
    : /OPR\//.test(ua) ? 'Opera'
    : /Chrome\//.test(ua) ? 'Chrome'
    : /Firefox\//.test(ua) ? 'Firefox'
    : /Safari\//.test(ua) ? 'Safari'
    : t('deviceFirewall.browser')
  const os =
    /Android/.test(ua) ? 'Android'
    : /iPhone|iPad|iOS/.test(ua) ? 'iOS'
    : /Windows/.test(ua) ? 'Windows'
    : /Mac OS X/.test(ua) ? 'macOS'
    : /Linux/.test(ua) ? 'Linux'
    : ''
  // i18n-ignore-end
  return os ? t('deviceFirewall.browserOnOs', { browser, os }) : browser
}

const STATUS_BADGE: Record<string, 'success' | 'warning' | 'destructive'> = {
  approved: 'success',
  pending: 'warning',
  blocked: 'destructive',
}

/**
 * OpenNVR device firewall — controls which browsers may use OpenNVR.
 *
 * A device is identified by a long-lived cookie the server issues at login, not
 * by its IP (behind NAT every client shares one address). The first browser to
 * log in on a fresh install is trusted automatically; any new one is held
 * pending until approved here. Because identity is per browser profile, a second
 * profile / another browser / cleared cookies enroll as a new device.
 *
 * Enforcement is off until you turn it on. Streams are covered too: MediaMTX
 * only serves an OpenNVR-signed token, which a blocked device cannot obtain.
 */
export function DeviceFirewall() {
  // Seeing devices needs network.view; changing them network.manage (RBAC P3).
  const { hasPermission } = usePermissions()
  const canManage = hasPermission('network.manage')
  const fmt = useDateFormat()
  const { showSuccess, showError } = useSnackbar()
  const { t } = useTranslation()
  const confirm = useConfirm()
  const [devices, setDevices] = useState<Device[]>([])
  const [active, setActive] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await apiService.listTrustedDevices()
      setDevices(data.devices || [])
      setActive(!!data.enforcement_active)
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('deviceFirewall.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [t])
  useEffect(() => {
    load()
  }, [load])

  const toggle = async (v: boolean) => {
    setBusy('toggle')
    try {
      const { data } = await apiService.setFirewallEnforcement(v)
      setActive(!!data.enforcement_active)
      if (v && !data.enforcement_active) {
        showError(t('deviceFirewall.killOverride'))
      } else {
        showSuccess(data.enforcement_active ? t('deviceFirewall.enabled') : t('deviceFirewall.disabled'))
      }
    } catch (e: any) {
      showError(e?.data?.detail || e?.message || t('deviceFirewall.toggleFailed'))
    } finally {
      setBusy('')
    }
  }

  const act = async (fn: () => Promise<any>, key: string) => {
    setBusy(key)
    try {
      await fn()
      await load()
    } catch (e: any) {
      showError(e?.data?.detail || e?.message || t('deviceFirewall.actionFailed'))
    } finally {
      setBusy('')
    }
  }

  if (loading) return <Skeleton className="h-40 w-full" />
  if (error) return <ErrorCard message={error} onRetry={load} />

  const approvedCount = devices.filter((d) => d.status === 'approved').length
  const pending = devices.filter((d) => d.status === 'pending')

  return (
    <div className="space-y-4">
      {/* Enforcement toggle */}
      <div className="flex items-start justify-between gap-4 border border-[var(--border)] p-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="text-sm font-medium">{t('deviceFirewall.restrict')}</span>
            {active ? (
              <Badge variant="success">{t('common.on')}</Badge>
            ) : (
              <Badge variant="neutral">{t('common.off')}</Badge>
            )}
          </div>
          <p className="text-xs text-[var(--text-dim)] mt-1 max-w-xl">
            {t('deviceFirewall.restrictHelp')}
          </p>
        </div>
        <Button
          variant={active ? 'outline' : 'primary'}
          disabled={!canManage || busy === 'toggle'}
          onClick={() => toggle(!active)}
        >
          {busy === 'toggle' ? t('common.working') : active ? t('common.disable') : t('common.enable')}
        </Button>
      </div>

      {active && approvedCount === 0 && (
        <div className="border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] bg-[color-mix(in_oklab,var(--warn)_14%,transparent)] px-3 py-2 text-xs text-[var(--warn)]">
          {t('deviceFirewall.noneApproved')}
        </div>
      )}

      {pending.length > 0 && (
        <div className="border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] bg-[color-mix(in_oklab,var(--warn)_14%,transparent)] px-3 py-2 text-xs text-[var(--warn)]">
          {t(pending.length > 1 ? 'deviceFirewall.pending.other' : 'deviceFirewall.pending.one', { count: pending.length })}
        </div>
      )}

      {/* Device table */}
      <div className="overflow-auto border border-[var(--border)]">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-[var(--text-dim)] border-b border-[var(--border)]">
              <th className="px-3 py-2 font-medium">{t('deviceFirewall.browser')}</th>
              <th className="px-3 py-2 font-medium">{t('common.status')}</th>
              <th className="px-3 py-2 font-medium">{t('deviceFirewall.logins')}</th>
              <th className="px-3 py-2 font-medium">{t('deviceFirewall.lastActivity')}</th>
              <th className="px-3 py-2 font-medium text-right">{t('common.actions')}</th>
            </tr>
          </thead>
          <tbody>
            {devices.length === 0 && (
              <tr>
                <td colSpan={5} className="px-3 py-6 text-center text-[var(--text-dim)]">
                  {t('deviceFirewall.empty')}
                </td>
              </tr>
            )}
            {devices.map((d) => (
              <tr key={d.id} className="border-b border-[var(--border)]/60">
                <td className="px-3 py-2">
                  <div>
                    {d.label || describeAgent(d.user_agent, t)}
                    <span className="ml-1.5 text-xs text-[var(--text-dim)]">#{d.id}</span>
                  </div>
                  <div className="text-xs text-[var(--text-dim)] font-mono truncate max-w-[22rem]">
                    {t('deviceFirewall.lastSeenFrom', { ip: d.ip_address || t('deviceFirewall.unknownIp') })}
                  </div>
                </td>
                <td className="px-3 py-2">
                  <Badge variant={STATUS_BADGE[d.status || ''] ?? 'neutral'}>
                    {t(`deviceFirewall.status.${d.status ?? 'unknown'}`)}
                  </Badge>
                  {d.auto_enrolled && (
                    <span className="ml-1 text-xs text-[var(--text-dim)]">{t('deviceFirewall.auto')}</span>
                  )}
                </td>
                <td className="px-3 py-2 text-[var(--text-dim)]">{d.attempt_count}×</td>
                <td className="px-3 py-2 text-xs text-[var(--text-dim)]">
                  {d.last_seen ? fmt.dateTime(d.last_seen) : '—'}
                </td>
                <td className="px-3 py-2">
                  <div className="flex justify-end gap-2">
                    {d.status !== 'approved' && (
                      <Button
                        variant="primary"
                        disabled={!canManage || busy === String(d.id)}
                        onClick={() => act(() => apiService.approveDevice(d.id), String(d.id))}
                      >
                        {t('deviceFirewall.approve')}
                      </Button>
                    )}
                    {d.status !== 'blocked' && (
                      <Button
                        disabled={!canManage || busy === String(d.id)}
                        onClick={async () => {
                          // Blocking the browser you are using locks you out,
                          // so this one asks first and says so.
                          const ok = await confirm({
                            title: t('firewall.confirmBlockTitle'),
                            message: t('firewall.confirmBlockMessage', { name: d.label || d.ip_address || `#${d.id}` }),
                            confirmLabel: t('firewall.block'),
                            danger: true,
                          })
                          if (ok) act(() => apiService.blockDevice(d.id), String(d.id))
                        }}
                      >
                        {t('firewall.block')}
                      </Button>
                    )}
                    <Button
                      disabled={!canManage || busy === String(d.id)}
                      onClick={async () => {
                        const ok = await confirm({
                          title: t('firewall.confirmForgetTitle'),
                          message: t('firewall.confirmForgetMessage', { name: d.label || d.ip_address || `#${d.id}` }),
                          confirmLabel: t('firewall.forget'),
                          danger: true,
                        })
                        if (ok) act(() => apiService.deleteDevice(d.id), String(d.id))
                      }}
                    >
                      {t('firewall.forget')}
                    </Button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <p className="text-xs text-[var(--text-dim)]">
        {rich(t('deviceFirewall.lockedOut'), {
          kill: () => <span className="font-mono">DEVICE_FIREWALL_KILL=true</span>, // i18n-ignore
          list: () => <span className="font-mono">python -m manage_devices list</span>, // i18n-ignore
          approve: () => <span className="font-mono">python -m manage_devices approve &lt;id&gt;</span>, // i18n-ignore
        })}
      </p>
    </div>
  )
}
