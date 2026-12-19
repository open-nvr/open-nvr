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

/*
 * Links from the app to opennvr.org: the release-notice sign-up and the
 * contact form. They are plain links the person opens in their own browser;
 * the deployment itself sends nothing (docs/WHAT_OPENNVR_SENDS.md).
 *
 * utm_source=opennvr-app tells the website's daily counts, and an enquiry,
 * that the visit came from the app. The email address goes in the URL
 * fragment (#…), which a browser never sends to any server: the notify page
 * reads it to fill in the field, and the person presses the button there.
 */

const SITE = 'https://opennvr.org'
const FROM_APP = 'opennvr-app'

/** Shape only, like the website's own check; and not an address that can
 *  only exist on a LAN (admin@nvr.local), which no mail would reach, or one
 *  at the reserved example domains (server/.env.example's admin@example.com). */
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/
const LOCAL_TLD = /\.(local|lan|internal|localdomain|localhost|home|test|invalid|example)$/i
const EXAMPLE_DOMAIN = /[@.]example\.(com|net|org)$/i

export function mailableEmail(email: string | null | undefined): string | null {
  const e = (email ?? '').trim()
  if (e.length > 254 || !EMAIL_RE.test(e) || LOCAL_TLD.test(e) || EXAMPLE_DOMAIN.test(e)) return null
  return e
}

/** The sign-up page, with the user's address filled in when it is a real one. */
export function noticesHref(email?: string | null): string {
  const hash = new URLSearchParams({ from: 'app' })
  const e = mailableEmail(email)
  if (e) hash.set('email', e)
  return `${SITE}/notify/?utm_source=${FROM_APP}#${hash}`
}

export type ContactTopic = 'usecase' | 'pilot'

/**
 * The contact form with its topic chosen. The version and the camera count
 * go along only when the person ticked the box for them; the website puts
 * them in the form, where they can still be edited before anything is sent.
 */
export function contactHref(topic: ContactTopic, about?: { version?: string | null; cameras?: number | null }): string {
  const q = new URLSearchParams({ topic, utm_source: FROM_APP })
  const version = (about?.version ?? '').trim()
  if (/^[0-9A-Za-z][0-9A-Za-z.+-]{0,31}$/.test(version)) q.set('about', `OpenNVR ${version}`)
  const cameras = about?.cameras
  if (typeof cameras === 'number' && Number.isInteger(cameras) && cameras >= 0) q.set('cameras', String(cameras))
  return `${SITE}/contact/?${q}#enquiry`
}
