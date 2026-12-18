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

import { Navigate, NavLink, useLocation } from 'react-router-dom'
import { UsersManager } from './settings/UsersManager'
import { RolesManager } from './settings/RolesManager'
import { PermissionsManager } from './settings/PermissionsManager'
import { AuthenticationSettings } from './settings/AuthenticationSettings'
import { AccessReport } from './settings/AccessReport'
import { CameraGroupsManager } from './settings/CameraGroupsManager'
import { useFillHeight } from '../hooks/useFillHeight'
import { usePermissions } from '../hooks/usePermissions'
import { useTranslation } from '../i18n'

export function AccessControl() {
  const { t } = useTranslation()
  const { hasPermission } = usePermissions()
  const subtabs = [
    { key: 'users', label: t('admin.users') },
    { key: 'roles', label: t('admin.roles') },
    { key: 'permissions', label: t('admin.permissions') },
    { key: 'camera-groups', label: t('cameraGroups.tab') },
    // Password rules, two-step sign-in, sessions, single sign-on, reset mail.
    { key: 'sign-in', label: t('admin.signInSecurity') },
    // Who can do what, and why: for auditors (audit.view).
    ...(hasPermission('audit.view') ? [{ key: 'access-report', label: t('accessReport.tab') }] : []),
  ]
  const location = useLocation()
  // The page fills the window: title and tabs stay put, the panel scrolls.
  const { ref: pageRef, height } = useFillHeight<HTMLElement>()
  const active = (location.pathname.split('/rbac/')[1] || '').replace(/\/$/, '') || 'users'
  return (
    <section ref={pageRef} className="flex flex-col gap-3" style={height ? { height } : undefined}>
      <div className="flex shrink-0 items-center justify-between">
        <h1 className="text-lg font-semibold">{t('nav.accessControl')}</h1>
      </div>

      {/* Top-style navigation like Configuration tabs */}
      <div className="shrink-0 bg-[var(--accent)] text-white px-3 py-2 text-sm flex items-center gap-4 max-sm:gap-1 overflow-x-auto thin-scroll">
        {subtabs.map((s) => (
          <NavLink
            key={s.key}
            to={`/rbac/${s.key}`}
            className={({ isActive }) => `px-2 py-1 whitespace-nowrap ${isActive ? 'bg-white/15' : 'opacity-90 hover:opacity-100'}`}
            end
          >
            {s.label}
          </NavLink>
        ))}
      </div>

      {/* relative: the panel is the box anything positioned inside it is placed
          in (such as a screen-reader-only legend), so nothing can reach past it
          and give the window a second scrollbar. Side padding only for focus
          rings: the content lines up with the title and the tab bar. */}
      <div className="relative flex-1 min-h-0 overflow-auto thin-scroll px-0.5 py-3 bg-[var(--panel)]">
        {active === 'users' ? (
          <UsersManager />
        ) : active === 'roles' ? (
          <RolesManager />
        ) : active === 'permissions' ? (
          <PermissionsManager />
        ) : active === 'sign-in' ? (
          <AuthenticationSettings />
        ) : active === 'password-policy' || active === 'authentication' ? (
          // The two tabs this one replaced: old links and bookmarks land here.
          <Navigate to="/rbac/sign-in" replace />
        ) : active === 'camera-groups' ? (
          <CameraGroupsManager />
        ) : active === 'access-report' ? (
          <AccessReport />
        ) : (
          <div className="text-sm text-[var(--text-dim)]">{t('admin.selectSection')}</div>
        )}
      </div>
    </section>
  )
}


