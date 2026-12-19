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
import { useQuery } from '@tanstack/react-query'
import { BellRing, Bug, Handshake, MessageCircle, MessagesSquare, Star, X } from 'lucide-react'
import { useTranslation } from '../i18n'
import { useAuth } from '../auth/AuthContext'
import { usePermissions } from '../hooks/usePermissions'
import { apiService } from '../lib/apiService'
import { useCameras } from '../lib/queries'
import { contactHref, noticesHref } from '../lib/siteLinks'

/*
 * Where to find other OpenNVR users. Plain links only: nothing here fetches
 * anything, so a deployment still never contacts the internet on its own.
 */
const REPO = 'https://github.com/open-nvr/open-nvr'

export const COMMUNITY_LINKS = [
  { key: 'community.discord', href: 'https://opennvr.org/discord', Icon: MessageCircle },
  { key: 'community.discussions', href: `${REPO}/discussions`, Icon: MessagesSquare },
  { key: 'community.reportBug', href: `${REPO}/issues/new/choose`, Icon: Bug },
  { key: 'community.star', href: REPO, Icon: Star },
] as const

const DISMISS_KEY = 'opennvr.community-strip.dismissed.v1'
/** Set when the release-notice line is answered: signed up or turned down. */
const NOTICES_KEY = 'opennvr.notices-strip.dismissed.v1'

function readFlag(key: string): boolean {
  try {
    return localStorage.getItem(key) === '1'
  } catch {
    return false
  }
}

function setFlag(key: string) {
  try {
    localStorage.setItem(key, '1')
  } catch {
    // Storage blocked: hide for this page view only.
  }
}

const readDismissed = () => readFlag(DISMISS_KEY)

/** A strip leaving moves the dashboard grid's top edge without resizing the
 *  grid or necessarily the body: nudge the grid's resize listener. */
function nudgeGrid() {
  requestAnimationFrame(() => window.dispatchEvent(new Event('resize')))
}

function linkProps(href: string) {
  return { href, target: '_blank', rel: 'noopener noreferrer' }
}

/** The full set of community links, as a card for the Support page. */
export function CommunityCard() {
  const { t } = useTranslation()
  return (
    <div className="card">
      <h2 className="font-medium mb-1">{t('community.title')}</h2>
      <p className="text-sm text-[var(--text-dim)] mb-3">{t('community.body')}</p>
      <div className="flex flex-wrap gap-2">
        {COMMUNITY_LINKS.map(({ key, href, Icon }) => (
          <a key={key} className="btn inline-flex items-center gap-1.5" {...linkProps(href)}>
            <Icon size={14} /> {t(key)}
          </a>
        ))}
      </div>
    </div>
  )
}

/**
 * One slim line above the dashboard grid. The grid fills the height left
 * below its top edge, so this must stay a single short row; it is in the DOM
 * before the grid first measures, and dismissing it triggers a re-measure. Dismissal is
 * per browser and survives reloads; if storage is unavailable it just shows.
 */
export function CommunityStrip() {
  const { t } = useTranslation()
  const [dismissed, setDismissed] = useState(readDismissed)
  if (dismissed) return null

  const dismiss = () => {
    setFlag(DISMISS_KEY)
    setDismissed(true)
    nudgeGrid()
  }

  return (
    <div className="flex items-center gap-3 px-3 py-1 text-[12px] border border-[var(--border)] bg-[var(--panel)] text-[var(--text-dim)] min-w-0">
      <MessageCircle size={14} className="shrink-0 text-[var(--accent)]" />
      <span className="truncate min-w-0">{t('community.strip')}</span>
      <span className="flex items-center gap-3 shrink-0 ml-auto">
        {COMMUNITY_LINKS.slice(0, 2).map(({ key, href }) => (
          <a key={key} className="underline text-[var(--accent)] whitespace-nowrap" {...linkProps(href)}>
            {t(key)}
          </a>
        ))}
        <button
          type="button"
          className="inline-flex items-center gap-1 whitespace-nowrap hover:text-[var(--text)]"
          onClick={dismiss}
        >
          <X size={13} /> {t('community.dismiss')}
        </button>
      </span>
    </div>
  )
}

/** The release-notice sign-up on opennvr.org, with this user's address filled in. */
export function NoticesButton({ primary = false }: { primary?: boolean }) {
  const { t } = useTranslation()
  const { user } = useAuth()
  return (
    <a className={`btn ${primary ? 'btn-primary ' : ''}inline-flex items-center gap-1.5`} {...linkProps(noticesHref(user?.email))}>
      <BellRing size={14} /> {t('notices.button')}
    </a>
  )
}

/**
 * The line above the dashboard grid. An administrator, once there is a
 * camera to watch, is asked about release notices first; after they sign up
 * or say no, the community line takes its place. One row either way, so the
 * grid below keeps its height.
 */
export function DashboardStrip() {
  const { t } = useTranslation()
  const { user } = useAuth()
  const { isAdmin } = usePermissions()
  // Every camera, paused ones too: a site whose cameras are all paused has
  // still been set up, and is just as worth telling about a security fix.
  const { data: cams } = useCameras({ active_only: false })
  const [answered, setAnswered] = useState(() => readFlag(NOTICES_KEY))
  const ask = isAdmin && !answered && !!cams && cams.total >= 1
  // The line turns up only once permissions and cameras have loaded, after
  // the grid has measured itself, and it adds a row when the community line
  // was dismissed. Nothing the grid watches changes size then (the body is
  // fixed at 100%), so nudge it both when the line arrives and when it goes.
  useEffect(() => {
    nudgeGrid()
  }, [ask])
  if (!ask) return <CommunityStrip />

  const answer = () => {
    setFlag(NOTICES_KEY)
    setAnswered(true)
  }

  return (
    <div
      className="flex items-center gap-3 px-3 py-1 text-[12px] border border-[color-mix(in_oklab,var(--accent)_45%,var(--border))] bg-[color-mix(in_oklab,var(--accent)_8%,var(--panel))] text-[var(--text-dim)] min-w-0"
      data-testid="notices-strip"
    >
      <BellRing size={14} className="shrink-0 text-[var(--accent)]" />
      <span className="truncate min-w-0 text-[var(--text)]">{t('notices.strip')}</span>
      <span className="flex items-center gap-3 shrink-0 ml-auto">
        {/* Opening the page counts as an answer: the person is on the sign-up
            form, and asking again would only nag. */}
        <a className="underline text-[var(--accent)] whitespace-nowrap font-medium" {...linkProps(noticesHref(user?.email))} onClick={answer}>
          {t('notices.stripLink')}
        </a>
        <button type="button" className="inline-flex items-center gap-1 whitespace-nowrap hover:text-[var(--text)]" onClick={answer}>
          <X size={13} /> {t('notices.stripNo')}
        </button>
      </span>
    </div>
  )
}

/**
 * Release notices, and a way to reach the people who build OpenNVR, for the
 * Support page. Links only: the version and the camera count go along only
 * when the box is ticked, and the person sees the whole message on
 * opennvr.org before it is sent.
 */
export function TeamCard() {
  const { t } = useTranslation()
  // Every camera, paused ones too, so the count in the message is the site's.
  const { data: cams } = useCameras({ active_only: false })
  const { data: health } = useQuery({
    queryKey: ['support', 'health-version'],
    queryFn: async () => (await apiService.getHealth()).data as { version?: string },
    staleTime: 5 * 60_000,
  })
  const [share, setShare] = useState(false)
  const about = share ? { version: health?.version, cameras: cams?.total } : undefined

  return (
    <div className="card" data-testid="team-card">
      <h2 className="font-medium mb-3">{t('team.title')}</h2>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-sm">
        <div className="p-3 bg-[var(--bg)] border border-[var(--border)] flex flex-col gap-2">
          <div className="font-medium">{t('notices.title')}</div>
          <p className="text-[var(--text-dim)]">{t('notices.body')}</p>
          <div className="mt-auto"><NoticesButton /></div>
        </div>
        <div className="p-3 bg-[var(--bg)] border border-[var(--border)] flex flex-col gap-2">
          <div className="font-medium">{t('team.talkTitle')}</div>
          <p className="text-[var(--text-dim)]">{t('team.talkBody')}</p>
          <label className="flex items-start gap-2 text-xs text-[var(--text-dim)] cursor-pointer">
            <input type="checkbox" className="mt-0.5" checked={share} onChange={(e) => setShare(e.target.checked)} />
            <span>{t('team.share')}</span>
          </label>
          <div className="mt-auto flex flex-wrap gap-2">
            <a className="btn btn-primary inline-flex items-center gap-1.5" {...linkProps(contactHref('usecase', about))}>
              <MessageCircle size={14} /> {t('team.talkButton')}
            </a>
            <a className="btn inline-flex items-center gap-1.5" {...linkProps(contactHref('pilot', about))}>
              <Handshake size={14} /> {t('team.pilotButton')}
            </a>
          </div>
        </div>
      </div>
      <p className="mt-2 text-xs text-[var(--text-dim)]">{t('team.note')}</p>
    </div>
  )
}
