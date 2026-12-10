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

import type { ReactNode } from 'react'
import { ShieldOff } from 'lucide-react'
import { EmptyState, Skeleton } from './ui'
import { usePermissions } from '../hooks/usePermissions'
import { useTranslation } from '../i18n'

/**
 * A page that needs ``permission`` (the same entry as its menu item in
 * NAV_PERMISSIONS). Opened by URL without it, the page says so instead of
 * failing call by call. While permissions load it shows a placeholder; if
 * they could not be read the page renders and the server stays the judge.
 */
export function RouteGate({ permission, children }: { permission: string; children: ReactNode }) {
  const { t } = useTranslation()
  const { loading, error, hasPermission } = usePermissions()
  if (loading) return <Skeleton className="h-40 w-full" />
  if (error || hasPermission(permission)) return <>{children}</>
  return (
    <EmptyState
      icon={<ShieldOff size={28} />}
      title={t('access.pageDenied')}
      description={t('access.pageNeeds', { perm: permission })}
    />
  )
}
