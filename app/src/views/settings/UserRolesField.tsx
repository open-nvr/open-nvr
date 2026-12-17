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
import { apiService } from '../../lib/apiService'
import { useTranslation } from '../../i18n'
import { ChipPicker } from '../../components/ui/ChipPicker'

type Role = { id: number; name: string; description?: string }

type Props = {
  roles: Role[]
  /** The user's roles, the main one first. */
  value: number[]
  onChange: (ids: number[]) => void
  /** Single sign-on replaces this user's main role at each sign-in. */
  ssoSetsMain?: boolean
  /** Say which roles add nothing over the others (not for a superuser). */
  checkOverlap?: boolean
}

/**
 * Every role a user holds, in one picker. They hold the permissions and
 * camera access of all of them together; the first is the main role, the
 * one single sign-on role mapping and the default-role setting set.
 */
export function UserRolesField({ roles, value, onChange, ssoSetsMain, checkOverlap = true }: Props) {
  const { t } = useTranslation()
  const [redundant, setRedundant] = useState<{ role_id: number; covered_by: string[] }[]>([])
  const key = value.join(',')

  useEffect(() => {
    if (!checkOverlap || value.length < 2) { setRedundant([]); return }
    let live = true
    const timer = window.setTimeout(() => {
      apiService.roleOverlap(value)
        .then(({ data }) => { if (live) setRedundant(data.redundant ?? []) })
        // An older server, or no right to read roles: say nothing.
        .catch(() => { if (live) setRedundant([]) })
    }, 250)
    return () => { live = false; window.clearTimeout(timer) }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- ``key`` stands for ``value``
  }, [key, checkOverlap])

  const name = (id: number) => roles.find((r) => r.id === id)?.name ?? String(id)
  const shown = redundant.filter((r) => value.includes(r.role_id))

  return (
    <fieldset className="col-span-full flex flex-col gap-1" data-testid="user-roles">
      <legend className="text-xs text-[var(--text-dim)]">{t('userRoles.label')} *</legend>
      <span className="text-[11px] text-[var(--text-dim)]">
        {t('userRoles.help')}
        {value.length > 1 && <> {t('userRoles.mainHelp')}</>}
      </span>
      <ChipPicker
        options={roles.map((r) => ({ id: r.id, label: r.name, hint: r.description || undefined }))}
        value={value}
        onChange={onChange}
        placeholder={t('userRoles.addPlaceholder')}
        noMatch={t('userRoles.noMatch')}
        emptyText={t('userRoles.none')}
        removeLabel={(role) => t('userRoles.remove', { role })}
        testId="user-roles-picker"
        // At the foot of the user dialog: a list left open after a pick
        // covered the buttons. A click or typing opens it; a pick closes it.
        closeOnPick
        chipTag={(_id, i) => (i === 0 && value.length > 1
          ? <span className="text-[10px] px-1 border border-[var(--accent)]/40 text-[var(--text-dim)]" data-testid="user-roles-main">{t('userRoles.main')}</span>
          : null)}
        onChipClick={(id, i) => { if (i > 0) onChange([id, ...value.filter((v) => v !== id)]) }}
        chipClickLabel={(role, i) => (i > 0 ? t('userRoles.makeMain', { role }) : undefined)}
      />
      {value.length === 0 && (
        <span className="text-xs text-[var(--danger)]" data-testid="user-roles-empty">{t('userRoles.needOne')}</span>
      )}
      {ssoSetsMain && (
        <span className="text-xs text-[var(--warn)]" data-testid="user-role-sso-note">{t('admin.sso.roleNote')}</span>
      )}
      {shown.map((r) => (
        <span key={r.role_id} className="text-xs text-[var(--warn)]" data-testid={`user-roles-redundant-${r.role_id}`}>
          {r.covered_by.length
            ? t('userRoles.addsNothingBeyond', { role: name(r.role_id), others: r.covered_by.join(', ') })
            : t('userRoles.addsNothing', { role: name(r.role_id) })}
        </span>
      ))}
    </fieldset>
  )
}
