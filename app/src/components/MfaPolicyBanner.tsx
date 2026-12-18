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

// For administrators, while the site lets accounts go without two-step
// sign-in and some do: how many, and where the setting is. Dismissed for
// the browser session, like the disk banner.

import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { ShieldAlert, X } from 'lucide-react'
import { apiService } from '../lib/apiService'
import { useTranslation } from '../i18n'
import { usePermissions } from '../hooks/usePermissions'

const DISMISS_KEY = 'mfa-policy-banner-dismissed'

export function MfaPolicyBanner() {
  const { t } = useTranslation()
  const { isAdmin } = usePermissions()
  const [count, setCount] = useState(0)
  const [dismissed, setDismissed] = useState(() => sessionStorage.getItem(DISMISS_KEY) === '1')
  const admin = isAdmin

  useEffect(() => {
    if (!admin || dismissed) return
    let live = true
    apiService.getMfaPolicy()
      .then(({ data }) => {
        if (live) setCount(data.policy === 'required' ? 0 : (data.accounts_without_mfa ?? 0))
      })
      .catch(() => { /* the banner is advice; no banner on error */ })
    return () => { live = false }
  }, [admin, dismissed])

  if (!admin || dismissed || count <= 0) return null

  return (
    <div
      className="flex items-center gap-3 mb-4 px-4 py-2.5 border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] bg-[color-mix(in_oklab,var(--warn)_12%,transparent)] text-sm"
      role="status"
      data-testid="mfa-policy-banner"
    >
      <ShieldAlert size={18} className="text-[var(--warn)] shrink-0" />
      <div className="flex-1 min-w-0">
        <span className="font-semibold">{t('mfaPolicy.bannerTitle')}</span>{' '}
        <span>{t('mfaPolicy.bannerBody', { count })}</span>{' '}
        <Link to="/rbac/sign-in" className="underline text-[var(--accent)]">{t('mfaPolicy.bannerLink')}</Link>
      </div>
      <button
        type="button"
        aria-label={t('mfaPolicy.bannerDismiss')}
        className="shrink-0 text-[var(--text-dim)] hover:text-[var(--text)]"
        onClick={() => { sessionStorage.setItem(DISMISS_KEY, '1'); setDismissed(true) }}
      >
        <X size={16} />
      </button>
    </div>
  )
}
