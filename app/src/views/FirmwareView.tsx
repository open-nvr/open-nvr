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

import { useEffect, useState } from 'react'
import { apiService } from '../lib/apiService'
import { usePermissions } from '../hooks/usePermissions'
import { useTranslation } from '../i18n'
import { useConfirm } from '../components/ui/ConfirmDialog'
import { PageHeader } from '../components/ui'

type OsInfo = { os?: string; kernel?: string; bios?: string; distro?: string; version?: string }
type UpdateStatus = { available?: boolean; count?: number; packages?: string[]; method?: string }
type AutoUpdateSettings = { enabled?: boolean; schedule?: string; reboot_if_required?: boolean }

export function FirmwareView() {
  const { t } = useTranslation()
  const confirm = useConfirm()
  // Checking needs firmware.view (the page's own right); applying updates
  // and the auto-update policy need firmware.manage (RBAC P3).
  const { hasPermission } = usePermissions()
  const canAdmin = hasPermission('firmware.manage')
  const canCheck = hasPermission('firmware.view')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [osInfo, setOsInfo] = useState<OsInfo>({})
  const [updateStatus, setUpdateStatus] = useState<UpdateStatus>({})
  const [autoUpdate, setAutoUpdate] = useState<AutoUpdateSettings>({ enabled: true })

  useEffect(() => {
    ;(async () => {
      try {
        setLoading(true)
        setError(null)
        const [sysRes, updateRes, autoRes] = await Promise.allSettled([
          apiService.getSystemInfo(),
          apiService.getUpdateStatus(),
          apiService.getAutoUpdateSettings(),
        ])
        if (sysRes.status === 'fulfilled') setOsInfo(sysRes.value.data || {})
        if (updateRes.status === 'fulfilled') setUpdateStatus(updateRes.value.data || {})
        if (autoRes.status === 'fulfilled') setAutoUpdate(autoRes.value.data || { enabled: true })
      } catch (e: any) {
        setError(e?.data?.detail || e?.message || t('firmwareView.loadFailed'))
      } finally { setLoading(false) }
    })()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  return (
    <section className="space-y-4">
      <PageHeader title={t('nav.firmware')} />

      {error && <div className="p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">{error}</div>}

      {notice && <div className="p-2 bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] border border-[color-mix(in_oklab,var(--ok)_45%,var(--border))] text-[var(--ok)] text-sm">{notice}</div>}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div className="border border-[var(--border)] bg-[var(--panel-2)] p-3 text-sm space-y-1 break-words">
          <div className="text-[var(--text-dim)]">{t('firmwareView.os')}</div>
          <div className="text-[var(--text)]">{osInfo.os || '—'}</div>
          <div className="text-[var(--text-dim)]">{t('firmwareView.kernel')}</div>
          <div className="text-[var(--text)]">{osInfo.kernel || '—'}</div>
          <div className="text-[var(--text-dim)]">{/* i18n-ignore */}BIOS</div>
          <div className="text-[var(--text)]">{osInfo.bios || '—'}</div>
          <div className="text-[var(--text-dim)]">{t('firmwareView.distribution')}</div>
          <div className="text-[var(--text)]">{osInfo.distro || osInfo.version || '—'}</div>
        </div>

        <div className="border border-[var(--border)] bg-[var(--panel-2)] p-3 text-sm space-y-2">
          <div className="text-[var(--text-dim)]">{t('firmwareView.securityUpdates')}</div>
          <div className="text-[var(--text)]">
            {loading
              ? t('firmwareView.statusChecking')
              : updateStatus.available
                ? t(updateStatus.count === 1 ? 'firmwareView.statusAvailable.one' : 'firmwareView.statusAvailable.other', { count: updateStatus.count || 0 })
                : t('firmwareView.statusUpToDate')}
          </div>
          <div className="flex items-center gap-2 mt-2">
            <input 
              id="auto-update" 
              type="checkbox" 
              className="accent-[var(--accent)]" 
              checked={autoUpdate.enabled || false} 
              disabled={!canAdmin}
              onChange={async (e) => {
                const newSettings = { ...autoUpdate, enabled: e.target.checked }
                setAutoUpdate(newSettings)
                try {
                  await apiService.updateAutoUpdateSettings(newSettings)
                  setNotice(t('firmwareView.autoSaved'))
                } catch (err: any) {
                  setError(err?.data?.detail || t('firmwareView.saveFailed'))
                }
              }} 
            />
            <label htmlFor="auto-update">{t('firmwareView.enableAuto')}</label>
          </div>
          <div className="text-xs text-[var(--text-dim)]">{t('firmwareView.autoDefault')}</div>
          <div className="flex flex-wrap gap-2">
            <button 
              className="px-3 py-1 bg-[var(--panel)] border border-[var(--border)] disabled:opacity-50" 
              disabled={!canCheck || loading}
              onClick={async () => {
                try {
                  setLoading(true)
                  const { data } = await apiService.checkUpdatesManual()
                  setUpdateStatus(data || {})
                  setNotice(t('firmwareView.checkDone'))
                } catch (err: any) {
                  setError(err?.data?.detail || t('firmwareView.checkFailed'))
                } finally { setLoading(false) }
              }}
            >
              {t('firmwareView.check')}
            </button>
            <button 
              className="px-3 py-1 bg-[var(--accent)] text-white disabled:opacity-50" 
              disabled={!canAdmin || loading || !updateStatus.available}
              onClick={async () => {
                // Applying OS updates can restart services under a live NVR.
                const ok = await confirm({
                  title: t('firmware.confirmApplyTitle'),
                  message: t('firmware.confirmApplyMessage'),
                  confirmLabel: t('firmware.apply'),
                  danger: true,
                })
                if (!ok) return
                try {
                  setLoading(true)
                  const { data } = await apiService.applyUpdates()
                  setNotice(data?.status === 'success' ? t('firmwareView.applied') : t('firmwareView.applyNotOk'))
                } catch (err: any) {
                  setError(err?.data?.detail || t('firmwareView.applyFailed'))
                } finally { setLoading(false) }
              }}
            >
              {t('firmware.apply')}
            </button>
          </div>
        </div>
      </div>
    </section>
  )
}


