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

// App Catalog: detector apps built on the OpenNVR App SDK. Cards read from
// GET /api/v1/apps; each checks its manifest.requires_tasks against the tasks
// advertised by KAI-C adapters, so the operator can see whether the backing
// model is present before enabling. Config forms are generated from the
// manifest param schema — no app-specific UI code.

import { HardwareBadge, type HardwareBar } from '../components/HardwareBadge'
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, ArrowDownWideNarrow, ArrowLeft, ArrowRight, BadgeCheck, Boxes, Check, Copy, Download, ExternalLink, Info, KeyRound, Loader2, RefreshCw, Search, Settings2, Trash2 } from 'lucide-react'
import { apiService } from '../lib/apiService'
import { appsService } from '../services/appsService'
import { trialOffer, trialRequestHref } from '../lib/featureLinks'
import { INSTALL_RETRY_NOTE, RETRY_WATCH_ENDED_NOTE, lastAttemptText, nextInstallPoll } from '../lib/installRetry'
import { ExtendedTrialLink, TrialDaysLeft, TrialOffer } from '../components/TrialControls'
import { usePermissions } from '../hooks/usePermissions'
import { copyText } from '../lib/copyText'
import { ServerIdLine } from '../components/ServerIdLine'
import { extractApiError } from '../lib/apiError'
import { Modal } from '../components/Modal'
import { useSnackbar } from '../components/Snackbar'
import { useDateFormat, useTranslation, type DateFormatters } from '../i18n'
import { useConfirm } from '../components/ui/ConfirmDialog'
import { Badge, Button, Card, CardContent, CardHeader, CardTitle, EmptyState, ErrorCard, PageHeader, Skeleton, type BadgeVariant } from '../components/ui'
import { GeometryEditor } from './apps/GeometryEditor'
import { ChipListEditor } from './apps/ChipListEditor'
import { ColorRangeEditor } from './apps/ColorRangeEditor'
import { TimeWindowEditor } from './apps/TimeWindowEditor'
import {
  AppCameraScope,
  type CameraSetupItem,
  cameraLabel,
  CameraPicker,
  appCamerasKey,
  savePicks,
  savedPicks,
  useAppCameras,
} from './apps/CameraPicker'
import {
  CameraSetupDialog, entryFor, isCameraSetupType, isDrawn, shortParamName,
} from './apps/CameraSetupDialog'
import { taskProvider, type CapabilitiesLike, type Tier0Like } from '../lib/kaic'
import { listOf, skillLabel } from '../lib/skillNames'
import { InfoTip } from '../components/ui/InfoTip'
import { MoreMenu } from '../components/ui/MoreMenu'
import { AppHeader } from './apps/AppHeader'
import { AlarmThumb, AlertReview } from '../components/alarms/AlertReview'
import { verticalFor } from '../lib/appVerticals'
import { matchesCatalogFilter, sortCatalog, type CatalogSort } from '../lib/catalogFilter'
import type { AppOffer } from '../services/updateService'

export type ManifestParam = {
  name: string
  type: string
  default?: any
  per_camera?: boolean
  required?: boolean
  description?: string
  // One-click values the catalog offers for list params (SDK Param.suggestions).
  suggestions?: string[]
  /** What to CALL this. Falls back to `name` — apps adopt it one at a time. */
  label?: string
  /** Heading to file this under. Ungrouped params stay at the top. */
  group?: string
  /** Real but rarely touched: collapsed behind a disclosure, never dropped. */
  advanced?: boolean
  /** A closed set — rendered as a select, and enforced by the server. */
  choices?: { value: any; label: string }[]
}

export type AppManifest = {
  id: string
  name: string
  version: string
  category: string
  summary?: string
  requires_tasks?: string[]
  subscribes?: string[]
  params?: ManifestParam[]
  emits?: { name: string; severity?: string; description?: string }[]
  // Declarative live-state views (SDK StateView.to_dict()) — rendered
  // generically by LiveStateViews below; absent for older manifests.
  state_schema?: {
    name: string
    label: string
    kind: 'metric' | 'table'
    path?: string
    columns?: string[]
    description?: string
  }[]
  // Declarative operator actions (SDK Action.to_dict()) — generic forms
  // POSTed through the server's user-JWT-only proxy.
  actions?: ManifestAction[]
  // RFC-0002 Phase 4: the app serves an HTML dashboard at /ui on its
  // contract port; AppView renders it via core's proxy, sandboxed.
  has_ui?: boolean
  // RFC-0002 Phase 5: event scopes the app requested (granted at
  // registration, each grant audited) — plate reads are PII, so who
  // consumes them is visible here, not buried in code.
  requires_scopes?: string[]
  // How the app's UI reaches the operator: "internal" (default) embeds
  // the sandboxed /ui dashboard; "external" means the app is a full
  // application — the catalog shows an "Open app" button to ui_url
  // ("{host}" in it is replaced with the browser's hostname).
  ui_mode?: 'internal' | 'external'
  ui_url?: string
  // App publishes overlay.boxes.v1 — the catalog shows an Overlay switch.
  overlay?: boolean
  // Store listing (the Details section): long-form description
  // (blank-line-separated paragraphs), authorship, and the concrete
  // jobs the app solves.
  description?: string
  author?: string
  website?: string
  license?: string
  use_cases?: string[]
  // Where a deployment can reach the developer for custom work
  // (mailto: or https:) — rendered as a "Contact" action.
  contact?: string
  // Vertical capabilities this app provides ("vehicles", "occupancy")
  // — first-class pages in the main nav light up per capability.
  provides?: string[]
  // Commerce: free | paid | subscription | contact, a human price line,
  // and whether enabling needs a licence key the app verifies.
  pricing?: 'free' | 'paid' | 'subscription' | 'contact'
  price_note?: string
  entitlement?: 'none' | 'license_key'
}

// The platform's record of a licensed app's key (never the key itself)
// and the app's own verdict on it — GET /apps and the config poll.
export type Entitlement = {
  mode: 'none' | 'license_key'
  status: 'none' | 'unverified' | 'valid' | 'invalid'
  plan?: string | null
  expires_at?: string | null
  message?: string
  limits?: Record<string, any>
  checked_at?: string | null
  has_license_key: boolean
  /** This server's ID, for a licence sold for one server. */
  server_id?: string
}

/** A small pricing badge for cards and listings; nothing for free apps. */
function PricingBadge({ pricing, note }: { pricing?: string; note?: string }) {
  if (!pricing || pricing === 'free') return null
  const label = pricing === 'contact' ? 'contact for pricing' : pricing
  return (
    <Badge variant="neutral" title={note || undefined}>
      {label}{note ? ` · ${note}` : ''}
    </Badge>
  )
}

/** "Licence key required" — shown BEFORE install so an operator knows a
 * licensed app will not enable until an administrator enters a key the
 * app accepts (the installed card then carries the LicensePanel). */
function LicenceRequiredBadge({ entitlement }: { entitlement?: string }) {
  if (entitlement !== 'license_key') return null
  return (
    <Badge
      variant="warning"
      title="Installs normally, but cannot be enabled until an administrator enters a licence key the app verifies"
    >
      <KeyRound size={12} /> licence key required
    </Badge>
  )
}

/** Every catalog app is reviewed, and open source unless it is a
 * first-party app marked closed source;
 * this badge means MORE than that: the OpenNVR maintainers run this app
 * in production and vouch for it. Set by reviewers in the index. */
function VerifiedBadge({ verified, author }: { verified?: boolean; author?: string }) {
  if (!verified) return null
  return (
    <Badge
      variant="success"
      title={`Maintainer-verified${author ? ` (by ${author})` : ''} — the OpenNVR maintainers run this app in production`}
    >
      <BadgeCheck size={12} /> maintainer-verified
    </Badge>
  )
}

/** What an operator should know before installing: where the code is,
 * who to reach, and which hosts the app talks to outside the stack. */
function ProvenanceLine({ app, hideEgress = false }: { app: IndexApp; hideEgress?: boolean }) {
  const egress = app.network_egress ?? []
  const external = app.kind === 'external'
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[var(--text-dim)]">
      {external ? (
        <span title="Distributed by its author; OpenNVR has not reviewed it and never installs it">not reviewed by OpenNVR</span>
      ) : app.license === 'proprietary' ? (
        <span title="A first-party app from OpenNVR: the image is built and signed by OpenNVR's CI; its source is not published">
          closed source · by OpenNVR
        </span>
      ) : app.source ? (
        <a href={app.source} target="_blank" rel="noreferrer" className="hover:text-[var(--text)]"
           title="Open source — the catalog image is built from this repository">
          open source · built from source
        </a>
      ) : null}
      {!external && app.signed_by && (
        <span title={`Image signed (Sigstore) by ${app.signed_by}; the installer verifies the signature before installing`}>
          signed
        </span>
      )}
      {app.contact && (
        <a href={app.contact.includes('@') && !app.contact.startsWith('http') ? `mailto:${app.contact}` : app.contact}
           target="_blank" rel="noreferrer" className="hover:text-[var(--text)]">
          contact
        </a>
      )}
      {!external && !hideEgress && (
        <span
          title={
            egress.length
              ? 'Apps run on an isolated network. These are the only hosts this one declared, reviewed with the listing; anything else it tries is blocked and reported after install.'
              : 'Apps run on an isolated network with no route to your LAN or the internet, and this one declared no hosts at all — anything it tries is blocked and reported.'
          }
        >
          {egress.length === 0
            ? 'no outside connections'
            : `connects to: ${egress.join(', ')}`}
        </span>
      )}
    </div>
  )
}

/** Resolve an external ui_url for THIS browser: apps rarely know their
 * deployment hostname at build time, so "{host}" is substituted with
 * wherever the operator is browsing from. */
export function resolveUiUrl(uiUrl: string): string {
  return uiUrl.split('{host}').join(window.location.hostname)
}

export type ManifestAction = {
  name: string
  label: string
  params?: ManifestParam[]
  description?: string
  confirm?: boolean
}

export type RegisteredApp = {
  id: string
  name: string
  category: string
  version: string
  url: string
  enabled: boolean
  status?: string
  last_seen?: string | null
  manifest?: AppManifest | null
  hardware?: HardwareBar | null
  config?: Record<string, any> | null
  entitlement?: Entitlement | null
  /** The app's built-in trial (its manifest's terms), whether this server
   *  used it, and where to ask for a longer one (the catalog's page). */
  trial?: { days?: number; limits?: Record<string, number> } | null
  trial_used?: boolean
  /** Until when the used trial runs or ran, and whether it can be resumed. */
  trial_until?: string | null
  trial_resumable?: boolean
  trial_request_url?: string | null
  egress?: AppEgress | null
  /** Operator allowed this app's overlay.boxes.v1 to draw over live video. */
  overlay_enabled?: boolean
  /** Does this app work on cameras picked for it? False for apps that act
   *  only on other apps' alerts; they get no Cameras section. */
  camera_picker?: boolean
  /** Runs on every camera; the platform holds its picks (the agent). */
  all_cameras?: boolean
  /** The model skills a pick of this app brings to a camera. */
  skills?: string[]
  /** How many live cameras are picked for this app (list endpoint only). */
  picked_cameras?: number
  /** The copy-paste that removes this app's container from the OpenNVR
   *  host, shown when one-click removal is off or refused. */
  remove_command?: string | null
  /** What the app may do on the apps bus beyond the base set (event
   *  scopes it reads, event families it publishes), and what a newer
   *  manifest asks for that waits for a superuser's approval. */
  scopes?: { approved?: AppBusGrants; pending?: AppBusGrants } | null
}

export type AppBusGrants = { scopes?: string[]; families?: string[] }

// GET /apps/{id}/egress — apps live on an internal network and leave it
// only through the egress proxy, which allows what the listing declared
// plus what the operator allowed here; the rest is refused and listed.
export type AppEgress = {
  declared: string[]
  allow: string[]
  enforced: string[]
  denied: { host: string; port: number | null; count: number; first_seen: string; last_seen: string }[]
}

export type AppStatusResp = {
  // `ready` is the SDK contract (spec §03); `status` is the string core
  // normalises on top of it. Read status first, fall back to ready.
  health?: { status?: string; ready?: boolean; [k: string]: any } | null
  state?: any
}

// An entry from GET /api/v1/apps/index — the store listing. Entries with
// installed=true are already registered and surface under "Installed" instead.
type IndexApp = {
  /** Editorial rank set by maintainers (0-100), not measured telemetry. */
  popularity?: number | null
  /** Paths under the frontend build; see app/public/app-screenshots. */
  screenshots?: string[]
  id: string
  name: string
  summary?: string
  category: string
  version: string
  // "installable" (image + compose service) or "external" (a listing
  // that links out — no Install button, a "Learn more" link instead).
  kind?: 'installable' | 'external'
  external_url?: string | null
  pricing?: 'free' | 'paid' | 'subscription' | 'contact'
  price_note?: string
  entitlement?: 'none' | 'license_key'
  author?: string
  // Reviewer-set curation flags (never from the submitter's manifest).
  verified?: boolean
  featured?: boolean
  // Catalog policy: where the open source lives, who maintains it, and
  // every host it talks to outside the stack ([] = never leaves the site).
  source?: string | null
  // 'proprietary' = a first-party app whose source is not published
  // (an image built and signed by OpenNVR's CI); absent = open source.
  license?: string | null
  contact?: string | null
  network_egress?: string[]
  // Who the one-click installer expects to have signed the image
  // ("OpenNVR CI", or a declared identity); null = unsigned.
  signed_by?: string | null
  image?: string | null
  requires_tasks?: string[]
  /** Derived on the server from requires_tasks; see HardwareBadge. */
  hardware?: HardwareBar | null
  emits?: string[]
  docs_url?: string
  install?: { compose?: string; command?: string } | null
  installed: boolean
  enabled: boolean | null
  /** An install the installer has not finished (null once installed). */
  install_request?: { status: 'pending' | 'failed'; requested_at?: string | null; updated_at?: string | null } | null
  /** 'registry': released by its own repository, and sites move to each
   * release by themselves (docs/design/app-updates-from-registry.md). */
  updates?: 'registry' | null
  /** What the host's last check found; null until it has checked. */
  update?: { installed_version: string | null; available: AppOffer | null } | null
}

type CapabilitiesResp = { kai_c?: Record<string, any>; adapters?: Record<string, Record<string, any>> }

// One entry from GET /api/v1/skills (RFC-0002 Phase 1) — the platform
// registry's view of a capability: who provides it, its lifecycle status
// derived from real signals, and the contracted events it publishes.
export type SkillEntry = {
  id: string
  name: string
  provider: { kind: 'app' | 'adapter'; providers: string[] }
  status: 'available' | 'dormant' | 'active' | 'degraded' | 'missing-dependency'
  reason?: string | null
  publishes: string[]
}

// Reconciler-driven install lifecycle. install/uninstall POST an intent that
// lands "pending"; the reconciler later flips it to "applied" or "failed".
type InstallStatusPhase = 'none' | 'pending' | 'applied' | 'failed'
type InstallStatusResp = {
  id: string // the app id (the server serializes `id`, not `app_id`)
  status: InstallStatusPhase
  message?: string
  image?: string
  image_digest?: string
  /** When the installer last wrote this request: moves on each attempt. */
  updated_at?: string | null
}

// Poll budgets and intervals: lib/installRetry. "Pending" stops after ~5
// minutes: the reconciler is a separately-deployed OPT-IN component, so an
// intent can sit pending forever (installer container not running), and
// the page then surfaces a hint. "Failed" is followed longer: the installer
// is running and retries it by itself.

// The install/uninstall endpoints are opt-in + RBAC gated: a 403 is a normal,
// expected path (operator disabled one-click, or caller lacks apps.install) —
// NOT an error to toast. Callers treat it as "fall back to the command."
export function isForbidden(e: any): boolean {
  return e?.status === 403 || e?.response?.status === 403
}

// An app the one-click remover does not know: installed some other way
// than the curated catalog (its own overlay, a developer's compose file).
export function isNotFound(e: any): boolean {
  return e?.status === 404 || e?.response?.status === 404
}

// A command or file to copy, with its Copy button: the install modal's
// command and compose block, and the removal command on an installed app.
export function CopyBlock({ label, text, tall }: { label: string; text: string; tall?: boolean }) {
  const { showSuccess, showError } = useSnackbar()
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await copyText(text)
      setCopied(true)
      showSuccess('Copied to clipboard')
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      showError('Copy failed — select the text and copy manually')
    }
  }
  return (
    <div>
      <div className="flex items-center justify-between mb-1">
        <span className="text-xs font-medium text-[var(--text-dim)]">{label}</span>
        <Button variant="ghost" className="text-xs px-2 py-1" onClick={copy}>
          {copied ? <Check size={12} /> : <Copy size={12} />} Copy
        </Button>
      </div>
      <pre
        className={`w-full border border-[var(--border)] bg-[var(--bg-2)] p-3 text-xs text-[var(--text)] font-mono ${
          tall ? 'max-h-72 overflow-auto' : 'overflow-x-auto whitespace-pre-wrap'
        }`}
      >
        {text}
      </pre>
    </div>
  )
}

// What an administrator sees when one-click removal is off, not permitted,
// or does not cover this app: the reason, and the command that removes it
// by hand — the same fail-closed fallback the install dialog has had. The
// server derives the command from the app id (its compose service name).
export function RemoveByHand({ app, reason }: { app: RegisteredApp; reason: string }) {
  const command = app.remove_command?.trim()
  return (
    <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3 text-sm space-y-2">
      <div className="text-[var(--warn)]">{reason}</div>
      {command ? (
        <>
          <div className="text-[var(--text-dim)]">
            Remove it by hand: run this in the OpenNVR checkout on the host. The card
            disappears once the app stops answering.
          </div>
          <CopyBlock label="Command" text={command} />
          <div className="text-xs text-[var(--text-dim)]">
            If you picked this app when you installed OpenNVR, also take its id out of
            OPENNVR_EXAMPLE_PROFILE in .env, or the next ./start.sh up starts it again
            (the two default apps: OPENNVR_DEFAULT_APPS=off).
          </div>
        </>
      ) : (
        <div className="text-[var(--text-dim)]">
          Remove it the way it was installed — its id is not a compose service name, so
          there is no command to show.
        </div>
      )}
    </div>
  )
}

function useApps() {
  return useQuery({
    queryKey: ['apps'],
    queryFn: async () => {
      const { data } = await apiService.getApps()
      return (Array.isArray(data) ? data : []) as RegisteredApp[]
    },
    retry: 0,
  })
}

// The index is best-effort: if the endpoint 404s or errors, the Installed group
// still renders. retry:0 keeps a missing endpoint from thrashing.
function useAppIndex() {
  return useQuery({
    queryKey: ['apps-index'],
    queryFn: async () => {
      const { data } = await apiService.getAppIndex()
      const apps = (data as { apps?: unknown })?.apps
      return (Array.isArray(apps) ? apps : []) as IndexApp[]
    },
    retry: 0,
  })
}

/** "Update available" on an installed app that releases from the registry,
 * linking to the Updates page where it is installed (or happens by itself).
 * Reads the catalog query the page already holds. */
function AppUpdateBadge({ appId }: { appId: string }) {
  const { t } = useTranslation()
  const entry = useAppIndex().data?.find((a) => a.id === appId)
  const offer = entry?.update?.available
  if (!offer || offer.signature === 'failed') return null
  return (
    <Link to="/settings/updates" data-testid={`app-update-${appId}`}>
      <Badge variant={offer.kind === 'major' ? 'warning' : 'info'} title={t('upd.apps.cardTitle', { version: offer.version })}>
        {t('upd.apps.cardBadge', { version: offer.version })}
      </Badge>
    </Link>
  )
}

// Best-effort like the index: an older backend without /skills (or an
// errored fetch) simply omits the per-app skill line. retry:0.
function useSkillsRegistry() {
  return useQuery({
    queryKey: ['skills-registry'],
    queryFn: async () => {
      const { data } = await apiService.getSkills()
      const skills = (data as { skills?: unknown })?.skills
      return (Array.isArray(skills) ? skills : []) as SkillEntry[]
    },
    retry: 0,
  })
}

function useKaiCapabilities() {
  return useQuery({
    queryKey: ['kai-c-capabilities'],
    queryFn: async () => {
      const { data } = await apiService.getCapabilities()
      return data as CapabilitiesResp
    },
    retry: 0,
  })
}

// Polls install-status while a reconcile is in flight. Enabled only after an
// install/uninstall intent is accepted (`active`); refetches while pending
// AND while failed — the installer retries a failed request by itself with
// backoff, so "failed" is the last attempt, not the end (#1102) — and stops
// on applied, or once that phase's watch budget is spent (pending: the
// installer may not be running; failed: it goes on in the background).
// On applied it invalidates ['apps'] + ['apps-index'] so the app hops groups.
function useInstallStatusPoll(id: string, active: boolean) {
  const queryClient = useQueryClient()
  const startedAtRef = useRef<number | null>(null)
  const [timedOut, setTimedOut] = useState(false)
  const [retryWatchEnded, setRetryWatchEnded] = useState(false)
  useEffect(() => {
    // Reset the budget each time a new intent starts polling.
    startedAtRef.current = active ? Date.now() : null
    setTimedOut(false)
    setRetryWatchEnded(false)
  }, [active, id])
  const query = useQuery({
    queryKey: ['app-install-status', id],
    queryFn: async () => {
      const { data } = await apiService.getInstallStatus(id)
      return data as InstallStatusResp
    },
    enabled: active && !timedOut && !retryWatchEnded,
    retry: 0,
    refetchInterval: (query) => {
      const status = query.state.data?.status
      const started = startedAtRef.current
      const delay = nextInstallPoll(status, started === null ? 0 : Date.now() - started)
      if (delay !== null) return delay
      if (status === 'pending') setTimedOut(true)
      if (status === 'failed') setRetryWatchEnded(true)
      return false
    },
  })
  // Refresh the groups from an EFFECT, not from inside refetchInterval.
  // That callback is the observer computing its next delay — a spot React
  // Query may call more than once per settle and never promises to call
  // on a terminal status, so invalidating there made "the app appears
  // under Installed" depend on scheduler timing. Keyed on the status
  // transition instead, it fires exactly once when the reconciler lands.
  const settledStatus = query.data?.status
  useEffect(() => {
    if (settledStatus !== 'applied') return
    queryClient.invalidateQueries({ queryKey: ['apps'] })
    queryClient.invalidateQueries({ queryKey: ['apps-index'] })
  }, [settledStatus, queryClient])
  // Another observer of the same query key (InstallWatcher) can still land
  // applied/failed after this budget ran out — a slow image pull on a small
  // board. Only report a timeout while the status really is still pending,
  // or the dialog shows "applied" and "still pending" side by side.
  return {
    ...query,
    timedOut: timedOut && query.data?.status === 'pending',
    retryWatchEnded: retryWatchEnded && query.data?.status === 'failed',
  }
}

/** A pending request the installer last touched longer ago than this is
 *  stuck (installer container not running), not "installing": the card
 *  offers Install again, as the dialog does once its poll gives up. */
const STALE_INSTALL_REQUEST_MS = 10 * 60 * 1000

/** Whether the index says this app is being installed right now, so a
 *  card opened after the dialog was closed (or the page reloaded) still
 *  says "Installing…" instead of offering Install again. */
function installUnderWay(app: Pick<IndexApp, 'installed' | 'install_request'>, now = Date.now()): boolean {
  const req = app.install_request
  if (app.installed || req?.status !== 'pending') return false
  const at = Date.parse(req.updated_at ?? req.requested_at ?? '')
  return Number.isNaN(at) || now - at < STALE_INSTALL_REQUEST_MS
}

/** Headless: keeps an accepted install intent polling at PAGE level, so
 *  the group refresh survives the operator closing the install dialog.
 *  Mounted per pending id by AppCatalog; shares the modal's query key,
 *  so this costs no extra requests while the dialog is still open. */
function InstallWatcher({ id, onSettled }: { id: string; onSettled: () => void }) {
  const { data, timedOut, retryWatchEnded } = useInstallStatusPoll(id, true)
  const status = data?.status
  useEffect(() => {
    // Not on "failed": the installer retries it, and a later attempt that
    // succeeds must still move the app to Installed (#1102).
    if (timedOut || retryWatchEnded || (status && status !== 'pending' && status !== 'failed')) onSettled()
    // onSettled is recreated per render by the parent; depending on it
    // here would retrigger the effect endlessly.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status, timedOut, retryWatchEnded])
  return null
}

/** Longer than this, an install message is folded behind a toggle. */
const LONG_INSTALL_MESSAGE = 160

function InstallStatusNote({ status, watchEnded = false }: { status: InstallStatusResp; watchEnded?: boolean }) {
  const fmt = useDateFormat()
  const variant: BadgeVariant =
    status.status === 'applied' ? 'success' : status.status === 'failed' ? 'destructive' : 'warning'
  const label =
    status.status === 'applied'
      ? 'applied'
      : status.status === 'failed'
        ? 'failed, retrying'
        : status.status === 'pending'
          ? 'pending'
          : status.status
  // The installer stores one sentence on success and the end of the
  // output on failure, but rows written before that hold compose's whole
  // build log — show anything long or multi-line folded, never inline.
  const message = (status.message ?? '').trim()
  const long = message.length > LONG_INSTALL_MESSAGE || message.includes('\n')
  return (
    <div className="flex flex-col gap-1 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={variant}>{label}</Badge>
        {message && !long && <span className="text-[var(--text-dim)]">{message}</span>}
        {status.image && <code className="text-xs text-[var(--text-dim)]">{status.image}</code>}
      </div>
      {long && (
        <details className="text-[var(--text-dim)]">
          <summary className="cursor-pointer select-none">
            {status.status === 'failed' ? 'What went wrong' : 'Installer output'}
          </summary>
          <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-all rounded bg-[var(--bg-2)] p-2 text-xs">
            {message}
          </pre>
        </details>
      )}
      {status.status === 'failed' && (
        <div className="text-[var(--text-dim)]" data-testid="install-retry-note">
          {watchEnded ? RETRY_WATCH_ENDED_NOTE : INSTALL_RETRY_NOTE}
          {lastAttemptText(status.updated_at, fmt) && ` ${lastAttemptText(status.updated_at, fmt)}.`}
        </div>
      )}
    </div>
  )
}

export function asStringList(v: unknown): string[] {
  if (Array.isArray(v)) return v.map(String)
  return []
}

/** Tier-0 detect-pipeline liveness — the platform's own object detection,
 *  which Detector apps ride even with no KAI-C adapter registered. */
function useTier0() {
  return useQuery({
    queryKey: ['tier0-metrics'],
    queryFn: async () => {
      const { data } = await apiService.getTier0Metrics()
      return data as Tier0Like
    },
    retry: 0,
    staleTime: 30_000,
  })
}

/** One-click values for a list param: for a *_labels param, the labels
 *  Tier-0 has seen on this site first, then the manifest's own
 *  suggestions, then the stock detection vocabulary. */
const STOCK_LABELS = ['person', 'car', 'truck', 'bus', 'motorcycle', 'bicycle', 'dog', 'cat', 'backpack', 'handbag', 'suitcase']
function suggestionsFor(p: ManifestParam, seenLabels: string[]): string[] {
  const out: string[] = []
  const push = (v: string) => { if (v && !out.includes(v)) out.push(v) }
  if (/label/i.test(p.name)) for (const l of seenLabels) push(l)
  for (const v of p.suggestions ?? []) push(String(v))
  if (/label/i.test(p.name)) for (const l of STOCK_LABELS) push(l)
  return out
}

/** What an app needs from the models on this system, in plain words:
 *  either "all there" or exactly which piece is missing. */
function RequiresBadge({ requires, caps, tier0 }: { requires: string[]; caps: CapabilitiesLike; tier0: Tier0Like }) {
  if (requires.length === 0) return null
  const missing = requires.filter((t) => !taskProvider(t, caps, tier0))
  const say = (ids: string[]) => {
    const text = listOf(ids.map(skillLabel))
    return text.charAt(0).toUpperCase() + text.slice(1)
  }
  if (missing.length === 0) {
    return (
      <Badge variant="success" title="Everything this app needs is already running on this system.">
        ✓ {say(requires)} — available
      </Badge>
    )
  }
  return (
    <Badge
      variant="warning"
      title="Nothing on this system provides this yet. Add a model for it under AI & Detections, then install the app."
    >
      {say(missing)} — not available yet
    </Badge>
  )
}

export function statusVariant(status?: string): BadgeVariant {
  switch ((status || '').toLowerCase()) {
    case 'ok':
    case 'ready':
    case 'running':
    case 'healthy':
    case 'online':
      return 'success'
    case 'degraded':
    case 'starting':
    case 'loading':
      return 'warning'
    case 'error':
    case 'unhealthy':
    case 'unreachable':
    case 'offline':
      return 'destructive'
    default:
      return 'neutral'
  }
}

/** Params whose values aren't scalar edit as JSON in the generated form. */
function isJsonParam(p: ManifestParam): boolean {
  const t = (p.type || '').toLowerCase()
  // A closed set is a picker whatever its values are made of, so it
  // never becomes a JSON textarea.
  if (hasChoices(p)) return false
  return p.per_camera === true || t === 'list' || t.startsWith('geometry.') || t === 'dict' || t === 'json' || t === 'time_range'
}

function hasChoices(p: ManifestParam): boolean {
  return Array.isArray(p.choices) && p.choices.length > 0
}

/** What the operator should see as this param's name. */
function paramLabel(p: ManifestParam): string {
  return p.label || p.name
}

/**
 * Choice values survive the round trip through a <select>, whose value
 * is always a string. The index is the key, so 0 and 0.0 and "0" stay
 * distinct and a value never has to be parsed back out of its label.
 */
function choiceIndex(p: ManifestParam, value: any): string {
  const i = (p.choices ?? []).findIndex((c) => c.value === value)
  return i < 0 ? '' : String(i)
}

/**
 * Params whose VALUE is JSON, whatever editor draws them.
 *
 * Distinct from `isJsonParam`, which answers a different question — "is
 * a raw textarea the right EDITOR". A colour range has its own picker
 * and so is not a textarea param, but it is still an object on the
 * wire, and conflating the two sent `[object Object]` to an endpoint
 * expecting `{low, high}`.
 */
function isJsonValued(p: ManifestParam): boolean {
  return isJsonParam(p) || (p.type || '').toLowerCase() === 'color.hsv_range'
}

function initialFormValue(p: ManifestParam, config: Record<string, any> | null | undefined): string | boolean {
  const current = config && p.name in config ? config[p.name] : p.default
  if (hasChoices(p)) return choiceIndex(p, current)
  if (p.type === 'bool' && !isJsonValued(p)) return Boolean(current)
  // NULL counts as unset, exactly like undefined. A param declared with
  // no default arrives as null, and stringifying that gave the literal
  // text "null" — which is not empty, so it was parsed back to null and
  // SAVED, and the server rightly refused a per-camera param that was
  // not a dict. Nobody had touched the field.
  if (isJsonValued(p)) {
    return current === undefined || current === null
      ? '' : JSON.stringify(current, null, 2)
  }
  return current === undefined || current === null ? '' : String(current)
}

/* ------------------------- Config modal ------------------------- */

/** Stable empty draft while the picks load. */
const NO_PICKS: Set<number> = new Set()

export function AppConfigModal({ app, onClose, initialCamera }: {
  app: RegisteredApp
  onClose: () => void
  /** Open straight onto this camera's Set up (id or "camN" handle) — how
   *  an app page's "Draw it" lands on the right camera. */
  initialCamera?: number | string
}) {
  const queryClient = useQueryClient()
  const { showSuccess } = useSnackbar()
  const params = app.manifest?.params ?? []
  // Site-wide params need apps.manage on the server; anyone else may
  // draw/edit only the per-camera entries of cameras they manage (the
  // server merges those into the stored config and refuses the rest).
  const isAdmin = usePermissions().hasPermission('apps.manage')
  const canEditParam = (p: ManifestParam) => isAdmin || p.per_camera === true
  const [values, setValues] = useState<Record<string, string | boolean>>(() =>
    Object.fromEntries(params.map((p) => [p.name, initialFormValue(p, app.config)]))
  )
  const [error, setError] = useState<string | null>(null)
  const takesPicks = app.camera_picker !== false
  // Camera picks are a draft until Save, like every other field here.
  // Seeded once from the server; a background refetch never overwrites
  // what the user has ticked.
  const picksQuery = useAppCameras(app.id, takesPicks)
  const [draftPicks, setDraftPicks] = useState<Set<number> | null>(null)
  useEffect(() => {
    if (draftPicks === null && picksQuery.data) setDraftPicks(savedPicks(picksQuery.data))
  }, [draftPicks, picksQuery.data])
  // What is drawn on each camera, read from this form's own per-camera
  // geometry fields (live, so a zone drawn below ticks its card above).
  // "Not drawn" is information, not an error: most apps treat no zone as
  // the whole frame.
  //
  // Those fields are set up from each camera's card (#480), not in the
  // form body: there they were one section per field, each with its own
  // camera dropdown, so two zones on two cameras meant choosing a camera
  // four times. Only for apps that select cameras — an app without a
  // camera list keeps its per-camera fields in the form.
  const cameraParams = useMemo(
    () => (takesPicks
      ? params.filter((p) => p.per_camera && isCameraSetupType(p.type))
      : []),
    [params, takesPicks],
  )
  const formParams = useMemo(
    () => params.filter((p) => !cameraParams.includes(p)),
    [params, cameraParams],
  )
  const cameraSetup = useCallback((cameraId: number): CameraSetupItem[] =>
    cameraParams.map((p) => ({
      label: shortParamName(p.name),
      done: isDrawn(entryFor(values[p.name], cameraId)),
    })), [cameraParams, values])
  const [setupCameraId, setSetupCameraId] = useState<number | null>(null)
  const setupCamera = picksQuery.data?.cameras.find((c) => c.id === setupCameraId)
  // Land on the requested camera's Set up once the camera list is known —
  // once, so closing the dialog does not reopen it.
  const seededSetup = useRef(false)
  useEffect(() => {
    if (seededSetup.current || initialCamera == null || !picksQuery.data) return
    seededSetup.current = true
    const wanted = picksQuery.data.cameras.find((c) =>
      typeof initialCamera === 'number' ? c.id === initialCamera
        : c.handle === initialCamera || String(c.id) === initialCamera)
    if (wanted && cameraParams.length > 0) setSetupCameraId(wanted.id)
  }, [initialCamera, picksQuery.data, cameraParams.length])
  // Roles an app keeps per camera elsewhere (ANPR's gate roles, set on the
  // Vehicles page), shown read-only in the picker so unpicking one is a
  // decision rather than an accident.
  const cameraRoles = useMemo(() => {
    const raw = (app.config as any)?.camera_roles
    if (!raw || typeof raw !== 'object') return undefined
    const out: Record<string, string> = {}
    for (const [id, v] of Object.entries(raw as Record<string, any>)) {
      const label = typeof v === 'string' ? v : (v?.label || v?.role)
      if (label) out[String(id)] = String(label)
    }
    return out
  }, [app.config])
  // Labels Tier-0 has actually detected on this site (from its metrics)
  // — the most useful vocabulary for a *_labels param, ahead of the
  // manifest's generic suggestions.
  const tier0 = useTier0()
  const seenLabels = useMemo(() => {
    const by = (tier0.data as any)?.detector?.detections_by_class as Record<string, number> | undefined
    if (!by) return [] as string[]
    return Object.entries(by).sort((a, b) => b[1] - a[1]).map(([k]) => k)
  }, [tier0.data])

  const saveMutation = useMutation({
    // Picks first: a zone saved for a camera is only useful once that
    // camera is the app's.
    mutationFn: async (config: Record<string, any> | null) => {
      if (takesPicks && picksQuery.data && draftPicks) {
        await savePicks(picksQuery.data, draftPicks)
      }
      if (config) await apiService.updateAppConfig(app.id, config)
    },
    onSuccess: () => {
      showSuccess(`${app.name} configuration saved`)
      onClose()
    },
    onError: (e) => setError(extractApiError(e, 'Failed to save app configuration.')),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ['apps'] })
      queryClient.invalidateQueries({ queryKey: ['cameras'] })
      queryClient.invalidateQueries({ queryKey: appCamerasKey(app.id) })
    },
  })

  const submit = () => {
    setError(null)
    if (params.length === 0) {
      saveMutation.mutate(null)
      return
    }
    const config: Record<string, any> = {}
    for (const p of params) {
      if (!canEditParam(p)) continue   // untouched site-wide keys stay as stored
      const raw = values[p.name]
      const t = (p.type || '').toLowerCase()
      if (hasChoices(p)) {
        const picked = (p.choices ?? [])[Number(raw)]
        if (!picked) {
          if (p.required) {
            setError(`"${paramLabel(p)}" is required.`)
            return
          }
          continue
        }
        config[p.name] = picked.value
      } else if (isJsonValued(p)) {
        const text = String(raw ?? '').trim()
        if (!text) {
          if (p.required) {
            setError(`"${paramLabel(p)}" is required.`)
            return
          }
          continue
        }
        try {
          config[p.name] = JSON.parse(text)
        } catch {
          setError(`"${paramLabel(p)}" is not valid JSON.`)
          return
        }
      } else if (t === 'bool') {
        config[p.name] = Boolean(raw)
      } else if (t === 'int' || t === 'float') {
        const text = String(raw ?? '').trim()
        if (!text) {
          if (p.required) {
            setError(`"${paramLabel(p)}" is required.`)
            return
          }
          continue
        }
        const num = Number(text)
        if (!Number.isFinite(num) || (t === 'int' && !Number.isInteger(num))) {
          setError(`"${paramLabel(p)}" must be a valid ${t === 'int' ? 'integer' : 'number'}.`)
          return
        }
        config[p.name] = num
      } else {
        const text = String(raw ?? '')
        if (!text && p.required) {
          setError(`"${paramLabel(p)}" is required.`)
          return
        }
        if (text || !p.required) config[p.name] = text
      }
    }
    saveMutation.mutate(config)
  }

  return (
    <Modal
      open
      title={`Configure ${app.name}`}
      onClose={onClose}
      // A side panel, not a centred dialog: configuring an app is work
      // you do AGAINST the page you came from — the screening list, the
      // occupancy zones — and a centred box behind a dark backdrop hides
      // the very thing you are tuning. Full height also suits a form
      // that is now grouped into sections.
      //
      // It stays WIDE on purpose. The scan zone and the uniform colour
      // are drawn on a 16:9 camera snapshot, and a conventional 400px
      // drawer would make the most important part of setup worse, not
      // better. Forms with nothing to draw get a narrower one.
      placement="side"
      widthClassName={
        formParams.some((p) => {
          const t = (p.type || '').toLowerCase()
          return t.startsWith('geometry.') || t === 'color.hsv_range'
        })
          ? 'w-[780px]'
          : 'w-[520px]'
      }
    >
      <AppCameraScope.Provider value={takesPicks ? (draftPicks ?? NO_PICKS) : null}>
      {takesPicks && (
        <section className="mb-5">
          <h3 className="mb-1 text-sm font-semibold">Cameras</h3>
          <p className="mb-2 text-xs text-[var(--text-dim)]">
            The cameras {app.name} watches. A camera can be used by several apps.
          </p>
          <CameraPicker
            appName={app.name}
            query={picksQuery}
            draft={draftPicks}
            onChange={setDraftPicks}
            cameraRoles={cameraRoles}
            setup={cameraSetup}
            onSetUp={setSetupCameraId}
          />
        </section>
      )}
      {setupCamera && (
        <CameraSetupDialog
          appName={app.name}
          cameraId={setupCamera.id}
          cameraName={cameraLabel(setupCamera, picksQuery.data?.cameras ?? [])}
          location={setupCamera.location}
          params={cameraParams}
          values={values}
          canEdit={setupCamera.can_manage}
          otherCameras={(picksQuery.data?.cameras ?? [])
            .filter((c) => draftPicks?.has(c.id) && c.id !== setupCamera.id)
            .map((c) => ({ id: c.id, name: cameraLabel(c, picksQuery.data?.cameras ?? []) }))}
          onCancel={() => setSetupCameraId(null)}
          onDone={(edited) => {
            setValues((v) => ({ ...v, ...edited }))
            setSetupCameraId(null)
          }}
        />
      )}
      {formParams.length === 0 ? (
        cameraParams.length === 0 && (
          <div className="text-sm text-[var(--text-dim)]">This app declares no configurable parameters.</div>
        )
      ) : (
        <ParamForm
          params={formParams}
          values={values}
          setValues={setValues}
          canEditParam={canEditParam}
          seenLabels={seenLabels}
        />
      )}
      </AppCameraScope.Provider>

      {error && <div className="mt-3 text-sm text-[var(--danger)]">{error}</div>}

      <div className="mt-4 flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        {(params.length > 0 || takesPicks) && (
          <Button variant="primary" onClick={submit} disabled={saveMutation.isPending}>
            {saveMutation.isPending ? 'Saving…' : 'Save'}
          </Button>
        )}
      </div>
    </Modal>
  )
}

/* ------------------- Image param (action forms) ------------------ */

// A file picker for `image`/`file` action params. Reads the chosen
// image as RAW base64 (data: prefix stripped) into the param value and
// shows a thumbnail. Used by smart-doorbell's face enrollment.
function ImageParamInput({ hasValue, onPick }: { hasValue: boolean; onPick: (b64: string) => void }) {
  const [preview, setPreview] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const MAX_BYTES = 6 * 1024 * 1024 // under the SDK's 8MB action-body cap after base64

  const onFile = (file: File | undefined) => {
    setErr(null)
    if (!file) return
    if (!file.type.startsWith('image/')) return setErr('Please choose an image file.')
    if (file.size > MAX_BYTES) return setErr('Image is too large (max ~6 MB).')
    const reader = new FileReader()
    reader.onload = () => {
      const dataUrl = String(reader.result || '')
      setPreview(dataUrl)
      onPick(dataUrl.includes(',') ? dataUrl.split(',', 2)[1] : dataUrl) // raw base64
    }
    reader.onerror = () => setErr('Could not read the file.')
    reader.readAsDataURL(file)
  }

  return (
    <div className="space-y-1.5">
      <input
        type="file"
        accept="image/*"
        className="block w-full text-sm text-[var(--text-dim)] file:mr-2 file:px-2 file:py-1 file:border file:border-[var(--border)] file:bg-[var(--bg-2)] file:text-[var(--text)]"
        onChange={(e) => onFile(e.target.files?.[0])}
      />
      {preview && (
        <img src={preview} alt="selected" className="h-24 border border-[var(--border)] object-cover" />
      )}
      {!preview && hasValue && <div className="text-xs text-[var(--text-dim)]">image selected</div>}
      {err && <div className="text-xs text-[var(--danger)]">{err}</div>}
    </div>
  )
}

/* --------------------------- Action modal ------------------------ */

// Generic form for one manifest-declared action — the same
// params-to-form mechanics as the config modal, POSTed through the
// server's user-JWT-only proxy to the app's /actions/{name}. Results
// with a list under "results" reuse the TableView renderer; a plain
// {"ok": true, ...} reply reads as a sentence, the raw reply one click
// away under "Details".
//
// Apps name a camera argument "camera" by convention (SDK camera_key()
// takes "cam3", "3" or 3 alike). An operator knows the camera as
// "Lab Cam", not "cam2", so that field is a list of the app's cameras.
function isCameraParam(p: ManifestParam): boolean {
  return p.name === 'camera' && ['str', 'string', ''].includes((p.type || '').toLowerCase())
}

/** "bars_at_start" → "Bars at start", when the app gives no label. */
function humanParamLabel(p: ManifestParam): string {
  if (p.label) return p.label
  const words = p.name.replace(/[_-]+/g, ' ').trim()
  return words.charAt(0).toUpperCase() + words.slice(1)
}

export function AppActionModal({
  app,
  action,
  onClose,
}: {
  app: RegisteredApp
  action: ManifestAction
  onClose: () => void
}) {
  const confirm = useConfirm()
  const { showSuccess } = useSnackbar()
  const params = action.params ?? []
  const [values, setValues] = useState<Record<string, string | boolean>>(() =>
    Object.fromEntries(
      params.map((p) => [
        p.name,
        (p.type || '').toLowerCase() === 'bool'
          ? Boolean(p.default)
          : p.default == null
            ? ''
            : typeof p.default === 'object'
              ? JSON.stringify(p.default)
              : String(p.default),
      ])
    )
  )
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<any>(null)

  const wantsCamera = params.some(isCameraParam)
  const picksQuery = useAppCameras(app.id, wantsCamera && app.camera_picker !== false)
  const actionCameras = useMemo(() => {
    const all = picksQuery.data?.cameras ?? []
    const picked = all.filter((c) => c.picked)
    // "All cameras" apps may list nothing as picked: offer every camera.
    return (picked.length ? picked : all).map((c) => ({ key: `cam${c.id}`, id: c.id, name: c.name }))
  }, [picksQuery.data])
  const cameraName = (handle: unknown): string => {
    const m = /^cam-?(\d+)$/i.exec(String(handle ?? '').trim())
    const id = m ? Number(m[1]) : Number(handle)
    return actionCameras.find((c) => c.id === id)?.name ?? String(handle)
  }

  // {"ok": true, "message": "..."} → the app's message;
  // {"ok": true, "cameras": ["cam2"]} → "Start a new shift: done on Lab Cam."
  const doneMessage = (reply: unknown): string | null => {
    if (!reply || typeof reply !== 'object') return null
    const data = reply as { ok?: unknown; results?: unknown; message?: unknown; cameras?: unknown }
    if (data.ok !== true || Array.isArray(data.results)) return null
    if (typeof data.message === 'string' && data.message.trim()) return data.message.trim()
    return Array.isArray(data.cameras) && data.cameras.length
      ? `${action.label}: done on ${data.cameras.map(cameraName).join(', ')}.`
      : `${action.label}: done.`
  }

  const runMutation = useMutation({
    mutationFn: (payload: Record<string, any>) =>
      apiService.invokeAppAction(app.id, action.name, payload),
    onSuccess: ({ data }) => {
      setError(null)
      // A plain acknowledgement ({"ok": true, ...}) has nothing left to
      // show: close the dialog and say what happened, in the app's own
      // words when it gives some ("message"). Replies with results stay
      // open so they can be read.
      const done = doneMessage(data)
      if (done) {
        showSuccess(done)
        onClose()
        return
      }
      setResult(data)
    },
    onError: (e) => setError(extractApiError(e, `${action.label} failed.`)),
  })

  const submit = async () => {
    setError(null)
    const payload: Record<string, any> = {}
    for (const p of params) {
      const raw = values[p.name]
      const t = (p.type || '').toLowerCase()
      const text = String(raw ?? '').trim()
      if (t === 'bool') {
        payload[p.name] = Boolean(raw)
      } else if (t === 'int' || t === 'float') {
        if (!text) {
          if (p.required) return setError(`"${humanParamLabel(p)}" is required.`)
          continue
        }
        const num = Number(text)
        if (!Number.isFinite(num) || (t === 'int' && !Number.isInteger(num))) {
          return setError(`"${humanParamLabel(p)}" must be a valid ${t === 'int' ? 'integer' : 'number'}.`)
        }
        payload[p.name] = num
      } else if (t === 'list' || t === 'dict') {
        if (!text) {
          if (p.required) return setError(`"${humanParamLabel(p)}" is required.`)
          continue
        }
        try {
          payload[p.name] = JSON.parse(text)
        } catch {
          return setError(`"${humanParamLabel(p)}" is not valid JSON.`)
        }
      } else {
        if (!text && p.required) return setError(`"${humanParamLabel(p)}" is required.`)
        if (text || !p.required) payload[p.name] = text
      }
    }
    if (action.confirm && !(await confirm({ title: `Run "${action.label}" on ${app.name}?` }))) return
    runMutation.mutate(payload)
  }

  const resultsList = Array.isArray(result?.results) ? result.results : null

  return (
    <Modal open title={`${action.label} — ${app.name}`} onClose={onClose} widthClassName="w-[640px]">
      <div className="space-y-3">
        {action.description && (
          <div className="text-sm text-[var(--text-dim)]">{action.description}</div>
        )}
        {params.map((p) => {
          const t = (p.type || '').toLowerCase()
          const value = values[p.name]
          return (
            <div key={p.name}>
              <label className="block text-sm mb-1">
                <span className="font-medium">{humanParamLabel(p)}</span>
                {p.required && (
                  <span className="ml-2 text-xs text-[var(--text-dim)]">required</span>
                )}
              </label>
              {p.description && (
                <div className="text-xs text-[var(--text-dim)] mb-1">{p.description}</div>
              )}
              {isCameraParam(p) && actionCameras.length > 0 ? (
                <select
                  className="w-full px-2 py-1.5 text-sm border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
                  value={String(value ?? '')}
                  onChange={(e) => setValues((v) => ({ ...v, [p.name]: e.target.value }))}
                >
                  <option value="">{p.required ? 'Choose a camera…' : 'Every camera'}</option>
                  {actionCameras.map((c) => (
                    <option key={c.key} value={c.key}>{c.name}</option>
                  ))}
                </select>
              ) : t === 'bool' ? (
                <label className="inline-flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={Boolean(value)}
                    onChange={(e) => setValues((v) => ({ ...v, [p.name]: e.target.checked }))}
                  />
                  Enabled
                </label>
              ) : t === 'image' || t === 'file' ? (
                <ImageParamInput
                  hasValue={Boolean(String(value ?? ''))}
                  onPick={(b64) => setValues((v) => ({ ...v, [p.name]: b64 }))}
                />
              ) : (
                <input
                  type={t === 'int' || t === 'float' ? 'number' : 'text'}
                  step={t === 'float' ? 'any' : undefined}
                  className="w-full px-2 py-1.5 text-sm border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
                  value={String(value ?? '')}
                  onChange={(e) => setValues((v) => ({ ...v, [p.name]: e.target.value }))}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') submit()
                  }}
                />
              )}
            </div>
          )
        })}

        {error && <div className="text-sm text-[var(--danger)]">{error}</div>}

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>Close</Button>
          <Button variant="primary" onClick={submit} disabled={runMutation.isPending}>
            {runMutation.isPending ? 'Running…' : action.label}
          </Button>
        </div>

        {result != null && (
          <div className="pt-2 border-t border-[var(--border)] space-y-2">
            {resultsList ? (
              resultsList.length === 0 ? (
                <div className="text-sm text-[var(--text-dim)]">No results.</div>
              ) : (
                <TableView
                  view={{ name: 'results', label: `Results (${resultsList.length})`, kind: 'table' }}
                  value={resultsList}
                />
              )
            ) : (
              <pre className="text-xs bg-[var(--bg-2)] border border-[var(--border)] p-2 overflow-x-auto">
                {JSON.stringify(result, null, 2)}
              </pre>
            )}
          </div>
        )}
      </div>
    </Modal>
  )
}

/* -------------------------- Status chip -------------------------- */

// Lazy: only fetched after the operator clicks "Check" — the registry list is
// cheap, but /status proxies to each app's /health, so don't fan out on mount.
function AppStatusChip({ appId }: { appId: string }) {
  const [requested, setRequested] = useState(false)
  const statusQuery = useQuery({
    queryKey: ['app-status', appId],
    queryFn: async () => {
      const { data } = await apiService.getAppStatus(appId)
      return data as AppStatusResp
    },
    enabled: requested,
    retry: 0,
  })

  if (!requested) {
    return (
      <Button
        variant="ghost"
        className="text-xs px-2 py-1"
        onClick={() => setRequested(true)}
        title="Ask the app for its health — core fetches the app's /health and /state on demand. Not automatic: probing every card on load would fan out one request per installed app."
      >
        <Activity size={12} /> Check health
      </Button>
    )
  }
  if (statusQuery.isPending) return <Skeleton className="h-5 w-16" />
  if (statusQuery.isError) {
    return <Badge variant="destructive">{extractApiError(statusQuery.error, 'status check failed')}</Badge>
  }
  // Core normalises `status` onto /health now. Still derive from the
  // contract's own `ready` when it is absent, so a newer UI against an
  // older core shows the truth instead of "unknown" — the SDK has always
  // spoken `ready` (spec §03), and `status` is the convenience on top.
  const rawHealth = statusQuery.data?.health
  const health =
    typeof rawHealth?.status === 'string'
      ? rawHealth.status
      : typeof rawHealth?.ready === 'boolean'
        ? rawHealth.ready
          ? 'ok'
          : 'degraded'
        : 'unknown'
  return (
    <span className="inline-flex items-center gap-1">
      <Badge variant={statusVariant(health)}>{health}</Badge>
      <Button variant="ghost" className="text-xs px-1.5 py-1" onClick={() => statusQuery.refetch()} title="Re-check status">
        <RefreshCw size={12} className={statusQuery.isFetching ? 'animate-spin' : ''} />
      </Button>
    </span>
  )
}

/* ----------------------- Declarative state views ------------------ */

// Manifest-declared views over GET /state (SDK StateView) — the same
// zero-app-specific-UI bet as params → config form. Rendered from the
// SAME react-query cache entry the status chip fills, so the live state
// appears when the operator clicks "Check" and refreshes with it.
export type StateViewSpec = {
  name: string
  label: string
  kind: 'metric' | 'table' | 'gauge' | 'log' | 'gallery'
  path?: string
  columns?: string[]
  description?: string
  // gauge
  min?: number
  max?: number
  unit?: string
  warn?: number
  danger?: number
  // log / gallery
  limit?: number
}

function getStatePath(obj: any, path?: string): any {
  if (!path) return obj
  return path.split('.').reduce((acc: any, key: string) => (acc == null ? undefined : acc[key]), obj)
}

function MetricView({ view, value }: { view: StateViewSpec; value: any }) {
  let display: string
  if (value == null) display = '—'
  else if (Array.isArray(value)) display = String(value.length)
  else if (typeof value === 'object') display = String(Object.keys(value).length)
  else display = String(value)
  return (
    <div
      className="border border-[var(--border)] bg-[var(--bg-2)] px-2 py-1 text-xs"
      title={view.description || view.name}
    >
      <span className="text-[var(--text-dim)]">{view.label}</span>{' '}
      <span className="font-semibold">{display}</span>
    </div>
  )
}

function TableView({ view, value }: { view: StateViewSpec; value: any }) {
  // Accept a list of dicts, a list of scalars, or a dict-of-dicts
  // (rendered with the key as a leading "id" column) — /state shapes
  // vary and the renderer must never crash on live data.
  let rows: Record<string, any>[] = []
  if (Array.isArray(value)) {
    rows = value.map((v) => (v != null && typeof v === 'object' ? v : { value: v }))
  } else if (value != null && typeof value === 'object') {
    rows = Object.entries(value).map(([k, v]) => ({
      id: k,
      ...(v != null && typeof v === 'object' ? (v as Record<string, any>) : { value: v }),
    }))
  }
  if (rows.length === 0) return null
  const columns =
    view.columns && view.columns.length > 0
      ? view.columns.filter((c) => rows.some((r) => c in r))
      : Array.from(new Set(rows.flatMap((r) => Object.keys(r)))).slice(0, 6)
  if (columns.length === 0) return null
  return (
    <div className="overflow-x-auto" title={view.description || view.name}>
      <div className="text-xs text-[var(--text-dim)] mb-1">{view.label}</div>
      <table className="w-full text-xs border-collapse">
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c} className="text-left px-2 py-1 border-b border-[var(--border)] text-[var(--text-dim)] font-normal">
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.slice(0, 25).map((row, i) => (
            <tr key={i}>
              {columns.map((c) => (
                <td key={c} className="px-2 py-1 border-b border-[var(--border)]">
                  {row[c] == null ? '—' : typeof row[c] === 'object' ? JSON.stringify(row[c]) : String(row[c])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > 25 && (
        <div className="text-xs text-[var(--text-dim)] mt-1">…and {rows.length - 25} more</div>
      )}
    </div>
  )
}

// A single horizontal gauge: value against min..max with warn/danger
// thresholds coloring the fill. Used for occupancy, queue depth, etc.
function GaugeBar({ label, value, view }: { label: string; value: number; view: StateViewSpec }) {
  const min = view.min ?? 0
  const max = view.max ?? 100
  const span = max - min || 1
  const pct = Math.max(0, Math.min(100, ((value - min) / span) * 100))
  const danger = view.danger != null && value >= view.danger
  const warn = !danger && view.warn != null && value >= view.warn
  const color = danger ? 'var(--danger,#ef4444)' : warn ? 'var(--warning,#f59e0b)' : 'var(--success,#22c55e)'
  return (
    <div title={view.description || view.name}>
      <div className="flex items-baseline justify-between text-xs mb-1">
        <span className="text-[var(--text-dim)]">{label}</span>
        <span className="font-semibold tabular-nums">
          {value}
          {view.unit ? <span className="text-[var(--text-dim)] font-normal"> {view.unit}</span> : null}
        </span>
      </div>
      <div className="h-2 w-full rounded-full bg-[var(--bg-2)] overflow-hidden">
        <div className="h-full rounded-full transition-all" style={{ width: `${pct}%`, background: color }} />
      </div>
    </div>
  )
}

function GaugeView({ view, value }: { view: StateViewSpec; value: any }) {
  // Scalar → one gauge; dict-of-numbers → one gauge per key (per camera/zone).
  const entries: [string, number][] =
    value != null && typeof value === 'object' && !Array.isArray(value)
      ? Object.entries(value)
          .filter(([, v]) => typeof v === 'number')
          .map(([k, v]) => [k, v as number])
      : typeof value === 'number'
        ? [[view.label, value]]
        : []
  if (entries.length === 0) return null
  const single = entries.length === 1 && entries[0][0] === view.label
  return (
    <div title={view.description || view.name}>
      {!single && <div className="text-xs text-[var(--text-dim)] mb-1">{view.label}</div>}
      <div className="space-y-2">
        {entries.map(([k, v]) => (
          <GaugeBar key={k} label={k} value={v} view={view} />
        ))}
      </div>
    </div>
  )
}

/** A feed's time as the operator reads it. The formatters come from the
 *  caller's useDateFormat(): the operator's language and format, not the
 *  browser's (tests/test_ui_date_localisation.py). */
function fmtWhen(v: unknown, fmt: DateFormatters): string {
  if (v == null) return ''
  if (typeof v === 'number') {
    // epoch seconds or ms → relative age
    const now = Date.now() / 1000
    const t = v > 1e12 ? v / 1000 : v
    const age = Math.max(0, now - t)
    if (age < 60) return `${Math.floor(age)}s ago`
    if (age < 3600) return `${Math.floor(age / 60)}m ago`
    if (age < 86400) return `${Math.floor(age / 3600)}h ago`
    return `${Math.floor(age / 86400)}d ago`
  }
  // An ISO time WITH a zone ("…T01:20:29+00:00", "…Z") is shown in the
  // viewer's local time; a bare string is the app's own wording, as is.
  const text = String(v)
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$/.test(text)) {
    const d = new Date(text)
    if (!Number.isNaN(d.getTime())) {
      const today = new Date().toDateString() === d.toDateString()
      return today
        ? fmt.time(d, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
        : fmt.dateTime(d, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' })
    }
  }
  return text
}

/** "Review" on a feed line that names an alarm: its photo and footage. */
function ReviewAlertButton({ appId, row }: {
  appId: string
  row: { alert_id: string; camera?: string; time?: string }
}) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="shrink-0 border border-[var(--border)] px-1.5 py-0.5 text-[11px] text-[var(--accent,var(--text))] hover:bg-[var(--panel)]"
        title="See this alarm's photo and the footage around it"
      >
        Review
      </button>
      {open && (
        <AlertReview sourceName={appId} alertId={row.alert_id} camera={row.camera}
                     at={row.time} onClose={() => setOpen(false)} />
      )}
    </>
  )
}

function LogView({ view, value, appId }: { view: StateViewSpec; value: any; appId: string }) {
  // A recent-events feed: array of strings or {message/text, time/ts, level}.
  // A line with an "alert_id" (and its "camera") is an alarm the app
  // raised: it gets a Review button that opens the alarm itself.
  const fmt = useDateFormat()
  if (!Array.isArray(value) || value.length === 0) return null
  const limit = view.limit ?? 12
  const rows = value.slice(-limit).reverse()
  return (
    <div title={view.description || view.name}>
      <div className="text-xs text-[var(--text-dim)] mb-1">{view.label}</div>
      <div className="border border-[var(--border)] bg-[var(--bg-2)] divide-y divide-[var(--border)] max-h-64 overflow-y-auto">
        {rows.map((row, i) => {
          const isObj = row != null && typeof row === 'object'
          const msg = isObj ? row.message ?? row.text ?? row.msg ?? JSON.stringify(row) : String(row)
          const when = isObj ? fmtWhen(row.time ?? row.ts ?? row.timestamp ?? row.at, fmt) : ''
          const level = isObj ? String(row.level ?? row.severity ?? '') : ''
          const dot = level === 'high' || level === 'error' ? 'var(--danger,#ef4444)'
            : level === 'warn' || level === 'warning' ? 'var(--warning,#f59e0b)'
            : 'var(--text-dim)'
          return (
            <div key={i} className="flex items-start gap-2 px-2 py-1.5 text-xs">
              <span className="mt-1 h-1.5 w-1.5 rounded-full shrink-0" style={{ background: dot }} />
              {isObj && typeof row.alert_id === 'string' && row.alert_id && (
                <AlarmThumb sourceName={appId} alertId={row.alert_id} />
              )}
              <span className="flex-1 break-words">{msg}</span>
              {when && <span className="text-[var(--text-dim)] shrink-0 tabular-nums">{when}</span>}
              {isObj && typeof row.alert_id === 'string' && row.alert_id && (
                <ReviewAlertButton appId={appId} row={row} />
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

function GalleryView({ view, value }: { view: StateViewSpec; value: any }) {
  // A thumbnail wall: array of {image|url|src (data-uri or path), label, time}.
  // For LPR plate crops, package-on-porch snapshots, doorbell faces.
  const fmt = useDateFormat()
  if (!Array.isArray(value) || value.length === 0) return null
  const limit = view.limit ?? 12
  const items = value.slice(-limit).reverse()
  return (
    <div title={view.description || view.name}>
      <div className="text-xs text-[var(--text-dim)] mb-1">{view.label}</div>
      <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2">
        {items.map((it, i) => {
          const isObj = it != null && typeof it === 'object'
          const src = isObj ? it.image ?? it.url ?? it.src ?? it.thumbnail : typeof it === 'string' ? it : undefined
          const caption = isObj ? it.label ?? it.plate ?? it.name ?? it.caption : undefined
          const when = isObj ? fmtWhen(it.time ?? it.ts ?? it.timestamp ?? it.at, fmt) : ''
          return (
            <div key={i} className="border border-[var(--border)] bg-[var(--bg-2)] overflow-hidden">
              {src ? (
                <img src={src} alt={caption || 'snapshot'} className="w-full h-24 object-cover" loading="lazy" />
              ) : (
                <div className="w-full h-24 grid place-items-center text-[var(--text-dim)] text-xs">no image</div>
              )}
              {(caption || when) && (
                <div className="px-2 py-1 text-xs flex items-center justify-between gap-1">
                  <span className="truncate font-medium">{caption}</span>
                  {when && <span className="text-[var(--text-dim)] shrink-0">{when}</span>}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

export function LiveStateViews({ appId, views }: { appId: string; views: StateViewSpec[] }) {
  // Same key as AppStatusChip; enabled:false — this component only
  // OBSERVES the cache the chip's "Check" fills (no extra fan-out).
  const statusQuery = useQuery({
    queryKey: ['app-status', appId],
    queryFn: async () => {
      const { data } = await apiService.getAppStatus(appId)
      return data as AppStatusResp
    },
    enabled: false,
    retry: 0,
  })
  const state = statusQuery.data?.state
  if (state == null) return null
  const metrics = views.filter((v) => v.kind === 'metric')
  const gauges = views.filter((v) => v.kind === 'gauge')
  // Tables, logs and galleries are full-width blocks rendered in the
  // author's declared order (so a manifest can interleave them).
  const blocks = views.filter((v) => v.kind === 'table' || v.kind === 'log' || v.kind === 'gallery')
  return (
    <div className="space-y-3 pt-1">
      {metrics.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {metrics.map((v) => (
            <MetricView key={v.name} view={v} value={getStatePath(state, v.path)} />
          ))}
        </div>
      )}
      {gauges.length > 0 && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-3">
          {gauges.map((v) => (
            <GaugeView key={v.name} view={v} value={getStatePath(state, v.path)} />
          ))}
        </div>
      )}
      {blocks.map((v) =>
        v.kind === 'table' ? (
          <TableView key={v.name} view={v} value={getStatePath(state, v.path)} />
        ) : v.kind === 'log' ? (
          <LogView key={v.name} view={v} value={getStatePath(state, v.path)} appId={appId} />
        ) : (
          <GalleryView key={v.name} view={v} value={getStatePath(state, v.path)} />
        )
      )}
    </div>
  )
}

/* ---------------------------- App card --------------------------- */

// The registry's lifecycle vocabulary → badge colors. Distinct from
// statusVariant (health strings): dormant is a normal resting state, not
// a warning.
function skillStatusVariant(status: SkillEntry['status']): BadgeVariant {
  switch (status) {
    case 'active':
    case 'available':
      return 'success'
    case 'degraded':
      return 'warning'
    case 'missing-dependency':
      return 'destructive'
    default:
      return 'neutral'
  }
}

/** A text box with buttons after it, inside a card: the box may shrink
 *  (min-w-0) and the buttons wrap below it rather than squeeze. */
const KEY_ROW = 'flex flex-wrap items-center gap-2'
const KEY_INPUT = 'min-w-0 flex-[1_1_12rem] px-2 py-1.5 text-sm font-mono border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)] rounded-[var(--radius-button)]'

/** A panel's explanation, folded: the same paragraph repeated on every
 *  installed card used to be most of each card's height. One line says
 *  where it is; the text is a click away and still read by screen readers. */
function PanelHelp({ children }: { children: ReactNode }) {
  return (
    <details className="group text-[var(--text-dim)]">
      <summary className="cursor-pointer list-none inline-flex items-center gap-1 hover:text-[var(--text)] [&::-webkit-details-marker]:hidden">
        <Info size={12} aria-hidden /> <span className="group-open:hidden">What this means</span><span className="hidden group-open:inline">Hide</span>
      </summary>
      <p className="mt-1 leading-relaxed">{children}</p>
    </details>
  )
}

/** What uninstalling costs an app that holds a licence key (with a leading
 *  space, to follow another sentence); empty for any other app. */
export function uninstallLicenceWarning(app: RegisteredApp): string {
  if (!app.entitlement?.has_license_key) return ''
  return app.entitlement.plan === 'trial' && app.trial_resumable
    ? ' Its trial keeps running; install it again to resume it.'
    : ' Its licence key is removed too: keep a copy, it has to be entered again after a reinstall.'
}

/** The licence line on a licensed app's card: status, plan, expiry, the
 * app's own message; and, for administrators, the key entry itself. The
 * key is sent once and never read back. Also on the app's own page
 * (AppView), which is where an app's "Licence needed" notice sends people. */
export function LicensePanel({ app, isAdmin, compact = false }: { app: RegisteredApp; isAdmin: boolean; compact?: boolean }) {
  const queryClient = useQueryClient()
  const { showSuccess, showError } = useSnackbar()
  const { t } = useTranslation()
  const confirm = useConfirm()
  const [key, setKey] = useState('')
  const ent = app.entitlement
  const status = ent?.status ?? 'none'
  const variant: BadgeVariant =
    status === 'valid' ? 'success' : status === 'invalid' ? 'destructive' : 'warning'
  const label =
    status === 'valid'
      ? `licensed${ent?.plan ? ` · ${ent.plan}` : ''}${ent?.expires_at ? ` · until ${ent.expires_at.slice(0, 10)}` : ''}`
      : status === 'invalid'
        ? 'licence rejected'
        : status === 'unverified'
          ? 'licence not yet verified'
          : 'licence required'
  const set = useMutation({
    mutationFn: () => apiService.setAppLicense(app.id, key.trim()),
    onSuccess: (res: any) => {
      queryClient.invalidateQueries({ queryKey: ['apps'] })
      setKey('')
      const e = res?.data?.entitlement
      if (e?.status === 'valid') showSuccess(`${app.name}: licence accepted`)
      else showError(`${app.name}: ${e?.message || 'licence not accepted'}`)
    },
    onError: (e) => showError(extractApiError(e, 'Could not store the licence key.')),
  })
  const verify = useMutation({
    mutationFn: () => apiService.verifyAppLicense(app.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['apps'] }),
    onError: (e) => showError(extractApiError(e, 'Could not re-verify the licence.')),
  })
  const clear = useMutation({
    mutationFn: () => apiService.clearAppLicense(app.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['apps'] }),
    onError: (e) => showError(extractApiError(e, 'Could not clear the licence key.')),
  })
  const startTrial = useMutation({
    mutationFn: (_offer: 'start' | 'resume') => appsService.startTrial(app.id),
    onSuccess: (_res, offer) => {
      queryClient.invalidateQueries({ queryKey: ['apps'] })
      showSuccess(`${app.name}: trial ${offer === 'resume' ? 'resumed' : 'started'}`)
    },
    onError: (e) => {
      queryClient.invalidateQueries({ queryKey: ['apps'] })
      showError(extractApiError(e, 'The trial could not be started.'))
    },
  })
  const onTrial = status === 'valid' && ent?.plan === 'trial'
  const offerTrial = isAdmin && status !== 'valid' && trialOffer(app) !== null
  // Offered while the app has no licence, or runs on a trial.
  const requestHref = isAdmin && (status !== 'valid' || onTrial) ? trialRequestHref(app) : null
  // The server ID and the key box: what an admin needs to change a licence.
  const manage = (
    <>
      {isAdmin && ent?.server_id && <ServerIdLine id={ent.server_id} />}
      {isAdmin && (
        // The box shrinks and the buttons wrap under it: before, the box
        // kept its natural width, the buttons' words stacked and "Forget"
        // was pushed out of the card in a narrow grid column.
        <div className={`${KEY_ROW} [&_button]:whitespace-nowrap`}>
          <input
            className={KEY_INPUT}
            placeholder={ent?.has_license_key ? 'replace licence key…' : 'licence key'}
            value={key}
            onChange={(e) => setKey(e.target.value)}
            autoComplete="off"
            spellCheck={false}
          />
          <Button variant="outline" onClick={() => set.mutate()} disabled={!key.trim() || set.isPending}>
            {set.isPending ? 'Verifying…' : 'Save & verify'}
          </Button>
          {ent?.has_license_key && (
            <>
              <Button variant="ghost" onClick={() => verify.mutate()} disabled={verify.isPending}>Re-check</Button>
              <Button
                variant="ghost"
                disabled={clear.isPending}
                onClick={async () => {
                  const ok = await confirm({
                    title: t('catalog.confirmForgetLicenceTitle'),
                    message: t('catalog.confirmForgetLicenceMessage', { name: app.name }),
                    confirmLabel: t('catalog.forget'),
                    danger: true,
                  })
                  if (ok) clear.mutate()
                }}
              >
                Forget
              </Button>
            </>
          )}
        </div>
      )}
    </>
  )
  // On a card (compact) a licence that works folds its management away, so
  // a licensed app's card is about as tall as any other; one that needs
  // something (none, rejected, not yet verified) keeps it open.
  const fold = compact && isAdmin && status === 'valid'
  return (
    <div className="border border-[var(--border)] p-2 space-y-2">
      {(offerTrial || onTrial || requestHref) && (
        <div className="flex items-center gap-3 flex-wrap text-sm">
          {offerTrial && (
            <TrialOffer view={app} busy={startTrial.isPending} onStart={(offer) => startTrial.mutate(offer)} />
          )}
          {onTrial && <TrialDaysLeft expiresAt={ent?.expires_at} />}
          <ExtendedTrialLink href={requestHref} />
        </div>
      )}
      <div className="flex items-center gap-2 flex-wrap text-xs">
        <Badge variant={variant}>{label}</Badge>
        {ent?.message && status !== 'valid' && (
          <span className="text-[var(--text-dim)]">{ent.message}</span>
        )}
        {ent?.limits && Object.keys(ent.limits).length > 0 && (
          <span className="text-[var(--text-dim)]">
            {Object.entries(ent.limits).map(([k, v]) => `${k}: ${String(v)}`).join(' · ')}
          </span>
        )}
      </div>
      {fold ? (
        <details className="group text-xs">
          <summary className="cursor-pointer list-none inline-flex items-center gap-1 text-[var(--text-dim)] hover:text-[var(--text)] [&::-webkit-details-marker]:hidden">
            <KeyRound size={12} aria-hidden />
            <span className="group-open:hidden">Manage licence</span>
            <span className="hidden group-open:inline">Hide</span>
          </summary>
          <div className="mt-2 space-y-2">{manage}</div>
        </details>
      ) : manage}
    </div>
  )
}

/** Per-app permission to draw on the live video. Shown only for apps
 *  whose manifest declares `overlay`; off by default because an app
 *  painting on every operator's screen is a privilege, not a default. */
/** An update of this app asked to read or publish more events than it
 *  was approved for. Until a superuser approves, the apps bus keeps it to
 *  what it had: the app runs, the new part is refused. Shown only while
 *  something waits. */
export function ScopesPanel({ app, isAdmin }: { app: RegisteredApp; isAdmin: boolean }) {
  const queryClient = useQueryClient()
  const { showSuccess, showError } = useSnackbar()
  const approve = useMutation({
    mutationFn: () => apiService.approveAppScopes(app.id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['apps'] })
      showSuccess(`${app.name}: new event access approved`)
    },
    onError: (e) => showError(extractApiError(e, 'Could not approve the new event access.')),
  })
  const reads = app.scopes?.pending?.scopes ?? []
  const publishes = app.scopes?.pending?.families ?? []
  if (reads.length === 0 && publishes.length === 0) return null
  return (
    <div className="border border-[var(--warning,var(--border))] p-2 space-y-1 text-xs">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="font-medium text-[var(--text)]">Event access</span>
        <Badge variant="warning">waiting for approval</Badge>
        {isAdmin && (
          <Button
            variant="outline"
            className="ml-auto"
            onClick={() => approve.mutate()}
            disabled={approve.isPending}
          >
            Approve
          </Button>
        )}
      </div>
      <ul className="list-disc pl-4 text-[var(--text)]">
        {reads.map((s) => <li key={`r-${s}`}>Read {s.replace(/^events:/, '')} events</li>)}
        {publishes.map((f) => <li key={`p-${f}`}>Publish {f} events</li>)}
      </ul>
      <PanelHelp>
        This version of the app asks for more than it was approved for when
        it was installed. It keeps running with what it had; the new access
        is refused on the event bus until a superuser approves it. Publishing
        matters most: other apps act on these events (a gate relay opens on
        an access decision).
      </PanelHelp>
    </div>
  )
}

function OverlayPanel({ app, isAdmin }: { app: RegisteredApp; isAdmin: boolean }) {
  const queryClient = useQueryClient()
  const { showSuccess, showError } = useSnackbar()
  const on = Boolean(app.overlay_enabled)
  const set = useMutation({
    mutationFn: (enabled: boolean) => apiService.setAppOverlay(app.id, enabled),
    onSuccess: (_d, enabled) => {
      queryClient.invalidateQueries({ queryKey: ['apps'] })
      showSuccess(enabled
        ? `${app.name} may now draw boxes over the live view (turn on "Boxes" in Live View to see them)`
        : `${app.name} no longer draws over the live view`)
    },
    onError: (e) => showError(extractApiError(e, 'Could not change the overlay setting.')),
  })
  return (
    <div className="border border-[var(--border)] p-2 space-y-1 text-xs">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="font-medium text-[var(--text)]">Overlay</span>
        <Badge variant={on ? 'success' : 'neutral'}>{on ? 'draws on live view' : 'not drawn'}</Badge>
        {isAdmin && (
          <Button
            variant="outline"
            className="ml-auto"
            onClick={() => set.mutate(!on)}
            disabled={set.isPending}
            aria-pressed={on}
          >
            {on ? 'Stop drawing' : 'Allow drawing'}
          </Button>
        )}
      </div>
      <PanelHelp>
        This app publishes boxes it wants shown over the live video — plate
        outlines, zones. They appear only if you allow it here <em>and</em> an
        operator has Boxes on in Live View. The app keeps running either way.
      </PanelHelp>
    </div>
  )
}

function NetworkPanel({ app, isAdmin }: { app: RegisteredApp; isAdmin: boolean }) {
  const queryClient = useQueryClient()
  const fmt = useDateFormat()
  const { showSuccess, showError } = useSnackbar()
  const [draft, setDraft] = useState('')
  const [open, setOpen] = useState<null | 'help' | 'allow'>(null)
  const eg = app.egress
  const save = useMutation({
    mutationFn: (allow: string[]) => apiService.setAppEgress(app.id, allow),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['apps'] })
      setDraft('')
      showSuccess(`${app.name}: allowed hosts updated`)
    },
    onError: (e) => showError(extractApiError(e, 'Could not update the allowed hosts.')),
  })
  if (!eg) return null
  const allow = eg.allow ?? []
  const denied = eg.denied ?? []
  const notes = (eg.declared ?? []).filter((d) => !eg.enforced.includes(d.trim().toLowerCase()))
  const listingHosts = eg.enforced.filter((h) => !allow.includes(h))
  const addHost = (host: string) => {
    const h = host.trim().toLowerCase()
    if (!h || allow.includes(h)) return
    save.mutate([...allow, h])
  }
  return (
    <div className="rounded-[var(--radius)] bg-[var(--bg-2)] px-2.5 py-1.5 space-y-1.5 text-xs">
      {/* What it may reach and the two toggles share one line when they
          fit: as two stacked rows inside a border the panel was the
          heaviest block on a card whose usual answer is "nothing". */}
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="font-medium text-[var(--text)]">Network</span>
        {eg.enforced.length === 0 && denied.length === 0 ? (
          <span className="text-[var(--text-dim)]">nothing outside OpenNVR</span>
        ) : null}
        {listingHosts.map((h) => (
          <Badge key={`l-${h}`} variant="neutral" title="Declared in the catalog listing">{h}</Badge>
        ))}
        {allow.map((h) => (
          <span key={`a-${h}`} className="inline-flex items-center gap-1">
            <Badge variant="success" title="Allowed by an administrator for this install">{h}</Badge>
            {isAdmin && (
              <button
                type="button"
                className="text-[var(--text-dim)] hover:text-[var(--text)]"
                title="Stop allowing this host"
                onClick={() => save.mutate(allow.filter((x) => x !== h))}
                disabled={save.isPending}
              >
                ×
              </button>
            )}
          </span>
        ))}
        {notes.length > 0 && (
          <span className="text-[var(--text-dim)]" title="From the listing — a note, not a rule">
            also: {notes.join('; ')}
          </span>
        )}
      </div>
      {/* Say what this panel IS (it reads like a bare list of hostnames
          otherwise), and let an admin allow a host: two toggles on one
          line, folded since both are the same on every card. The status
          line above ("nothing outside OpenNVR", the hosts) stays in view. */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[var(--text-dim)]">
        <button type="button" className="inline-flex items-center gap-1 hover:text-[var(--text)]"
          aria-expanded={open === 'help'} onClick={() => setOpen(open === 'help' ? null : 'help')}>
          <Info size={12} aria-hidden /> {open === 'help' ? 'Hide' : 'What this means'}
        </button>
        {isAdmin && (
          <button type="button" className="inline-flex items-center gap-1 hover:text-[var(--text)]"
            aria-expanded={open === 'allow'} onClick={() => setOpen(open === 'allow' ? null : 'allow')}>
            <Check size={12} aria-hidden /> {open === 'allow' ? 'Hide' : 'Allow a host'}
          </button>
        )}
      </div>
      </div>
      {open === 'help' && (
        <p className="text-[var(--text-dim)] leading-relaxed">
          Apps run on an isolated network with no route to your camera
          network or the internet. Everything above is what this app may
          reach through the OpenNVR egress proxy — anything else is blocked
          and reported here, so an app cannot quietly send footage or data
          somewhere you did not approve.
          {isAdmin && ' Allow a host only if you know why the app needs it.'}
        </p>
      )}
      {denied.length > 0 && (
        <div className="space-y-1">
          <div className="text-[var(--text-dim)]">
            Refused by the egress proxy — the app tried to reach these and they are neither declared nor allowed:
          </div>
          {denied.map((d) => {
            const dest = d.port ? `${d.host}:${d.port}` : d.host
            return (
              <div key={dest} className="flex items-center gap-2 flex-wrap">
                <Badge variant="destructive">{dest}</Badge>
                <span className="text-[var(--text-dim)]">
                  {d.count}× · last {fmtWhen(d.last_seen, fmt)}
                </span>
                {isAdmin && (
                  <Button variant="outline" onClick={() => addHost(dest)} disabled={save.isPending}>
                    Allow
                  </Button>
                )}
              </div>
            )
          })}
        </div>
      )}
      {isAdmin && open === 'allow' && (
        <div className={`${KEY_ROW} [&_button]:whitespace-nowrap`}>
          <input
            className={KEY_INPUT}
            autoFocus
            placeholder="allow a host: ha.local:8123, *.ntfy.sh, 192.168.1.0/24"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); addHost(draft) } }}
            autoComplete="off"
            spellCheck={false}
          />
          <Button variant="outline" onClick={() => addHost(draft)} disabled={!draft.trim() || save.isPending}>
            Allow
          </Button>
        </div>
      )}
    </div>
  )
}

function AppCard({ app, caps, tier0, skill }: { app: RegisteredApp; caps: CapabilitiesLike; tier0: Tier0Like; skill?: SkillEntry }) {
  const confirm = useConfirm()
  const queryClient = useQueryClient()
  const { showSuccess, showError } = useSnackbar()
  // Enable/disable, licence, network and overlay are site decisions
  // (apps.manage on the server; uninstall keeps its own apps.install);
  // everyone can open Configure for their cameras' zones. Actions need
  // apps.actions.
  const { hasPermission } = usePermissions()
  const isAdmin = hasPermission('apps.manage')
  const canAct = hasPermission('apps.actions')
  const [uninstallPollActive, setUninstallPollActive] = useState(false)
  const [uninstallNote, setUninstallNote] = useState<string | null>(null)
  // One-click removal was refused (off, not permitted, or not a catalog
  // app): show the command to run instead of a bare note.
  const [removeByHand, setRemoveByHand] = useState(false)
  // Shown after THIS operator enables the app — a toast is gone in a few
  // seconds and an external app's URL is something you need to read,
  // click, or copy.
  const [enableNote, setEnableNote] = useState(false)
  // Manifest-declared operator action currently open in its form modal.
  const [activeAction, setActiveAction] = useState<ManifestAction | null>(null)

  const requires = asStringList(app.manifest?.requires_tasks)
  const noCameras = app.camera_picker !== false && !app.all_cameras && app.picked_cameras === 0
  const manifestActions =(app.manifest?.actions ?? []).filter((a) => a && a.name && a.label)

  // Where this app surfaces once enabled, decided from the manifest:
  // an external app is a product of its own at a URL; an internal app
  // that provides a vertical gets a page under Applications; anything
  // else lives on its own catalog dashboard.
  const externalUrl =
    app.manifest?.ui_mode === 'external' && app.manifest?.ui_url
      ? resolveUiUrl(app.manifest.ui_url)
      : null
  const vertical = externalUrl ? null : verticalFor(app.manifest)

  const toggleMutation = useMutation({
    mutationFn: () => (app.enabled ? apiService.disableApp(app.id) : apiService.enableApp(app.id)),
    onSuccess: () => {
      const wasEnabling = !app.enabled
      queryClient.invalidateQueries({ queryKey: ['apps'] })
      if (!wasEnabling) {
        setEnableNote(false)
        // Say what it does, now that it does something: disabling used
        // to leave the app running and only stop operator actions.
        showSuccess(`${app.name} disabled — it stops watching its cameras within a few seconds. Its settings and camera selection are kept.`)
        return
      }
      // Enabling used to redirect straight to the app's page, which
      // answered "what does it do" but not "where do I find it again" —
      // the operator was moved somewhere without being told why. Say
      // where it now lives and let them choose to go.
      showSuccess(
        externalUrl
          ? `${app.name} enabled — open it at ${externalUrl}`
          : vertical
            ? `${app.name} enabled — listed under Applications → ${vertical.label}`
            : `${app.name} enabled — open it from its card`
      )
      setEnableNote(true)
    },
    onError: (e) => showError(extractApiError(e, `Failed to ${app.enabled ? 'disable' : 'enable'} ${app.name}.`)),
  })

  const uninstallStatus = useInstallStatusPoll(app.id, uninstallPollActive)
  // A licensed app cannot be enabled until the app has accepted a key.
  const needsLicense =
    app.manifest?.entitlement === 'license_key' && app.entitlement?.status !== 'valid'

  // Same opt-in + RBAC gating as install: a 403 degrades to an inline note
  // (fail-closed) rather than an error toast, since the operator may have
  // one-click disabled and expects to run the removal command by hand.
  const uninstallMutation = useMutation({
    mutationFn: () => apiService.uninstallApp(app.id),
    onMutate: () => {
      setUninstallNote(null)
      setRemoveByHand(false)
    },
    onSuccess: () => {
      showSuccess(`Uninstall requested — ${app.name} will be removed once the reconciler applies it`)
      setUninstallPollActive(true)
    },
    onError: (e) => {
      if (isForbidden(e)) {
        setUninstallNote(
          extractApiError(
            e,
            "One-click uninstall is disabled by your operator (or you don't have permission)."
          )
        )
        setRemoveByHand(true)
      } else if (isNotFound(e)) {
        // Installed some other way than the curated catalog — the
        // reconciler has no entry for it.
        setUninstallNote(`One-click removal covers catalog apps only; ${app.name} was installed another way.`)
        setRemoveByHand(true)
      } else {
        setUninstallNote(extractApiError(e, `Failed to request uninstall of ${app.name}.`))
      }
    },
  })

  // timedOut releases the button (installer may not be running) — same
  // anti-wedge as the install modal.
  const uninstallInFlight =
    uninstallMutation.isPending ||
    (uninstallStatus.data?.status === 'pending' && !uninstallStatus.timedOut)

  const confirmUninstall = async () => {
    if (await confirm({
      title: `Uninstall ${app.name}?`,
      message: `Removes the app from this host, with its settings and camera selection.${uninstallLicenceWarning(app)} With one-click off you get the command to run instead.`,
      confirmLabel: 'Uninstall',
      danger: true,
    })) {
      uninstallMutation.mutate()
    }
  }

  return (
    <Card className="flex h-full flex-col">
      {/* Two lines. The name with its state (enabled, health) on the right,
          then the facts (category, version, update, price) in one quiet
          line. One wrapping row used to break the state onto a line of its
          own under an empty gap, at a different height on every card.
          enabled/disabled is STATE, not an action: it stays beside the
          health chip, never at the end of the button row. */}
      <CardHeader className="flex-col items-stretch gap-1 px-3 py-2.5">
        <div className="flex items-start gap-2">
          <Boxes size={16} className="mt-0.5 shrink-0 text-[var(--text-dim)]" />
          <Link to={`/app-catalog/${app.id}`} className="min-w-0 flex-1 hover:underline" title={app.name}>
            <CardTitle className="break-words leading-snug">{app.name}</CardTitle>
          </Link>
          <Badge variant={app.enabled ? 'success' : 'neutral'} className="shrink-0">
            {app.enabled ? 'Enabled' : 'Disabled'}
          </Badge>
        </div>
        {/* The health check sits at the end of the facts line: beside the
            name it made the title row three controls wide and squeezed a
            long app name onto two lines. */}
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 pl-6 text-xs text-[var(--text-dim)]">
          <Badge variant="info" className="capitalize">{app.category}</Badge>
          <span>v{app.version}</span>
          <AppUpdateBadge appId={app.id} />
          <PricingBadge pricing={app.manifest?.pricing} note={app.manifest?.price_note} />
          <span className="ml-auto"><AppStatusChip appId={app.id} /></span>
        </div>
      </CardHeader>
      <CardContent className="flex flex-1 flex-col gap-2.5 p-3 text-sm">
        {/* Three lines on the card (the whole text on hover and on the
            app's page): a six-line summary made one card twice as tall as
            its row. */}
        <div className="line-clamp-2 text-[var(--text-dim)]" title={app.manifest?.summary || undefined}>
          {app.manifest?.summary || 'No summary provided.'}
        </div>

        {app.manifest?.entitlement === 'license_key' && (
          <LicensePanel app={app} isAdmin={isAdmin} compact />
        )}

        <NetworkPanel app={app} isAdmin={isAdmin} />

        <ScopesPanel app={app} isAdmin={isAdmin} />

        {app.manifest?.overlay && <OverlayPanel app={app} isAdmin={isAdmin} />}

        {/* RFC-0002 Phase 1: the skill this app provides, as the platform
            registry sees it — same derivation the agent's panel renders,
            so the two consumers can never tell a different story. */}
        {/* One wrapping row of status chips. Each used to be a row of its
            own, so a card was a ladder of four single badges; the event
            names a skill publishes are a developer's detail and moved to
            the chip's hover text. */}
        {(skill || requires.length > 0 || app.all_cameras || noCameras) && (
          <div className="flex flex-wrap items-center gap-1.5">
            {/* Where every freshly installed app starts. Said on the card,
                not only inside Configure, because an enabled app with no
                cameras otherwise looks exactly like one that is working. */}
            {noCameras && (
              <Badge variant="warning" title="Select cameras in Open & configure — until then this app does nothing">
                No cameras selected
              </Badge>
            )}
            {app.all_cameras && (
              <Badge title="Runs on every camera — the platform selects them for this app, and its skills are in every camera's set while it is enabled">
                All cameras
              </Badge>
            )}
            {skill && (
              <Badge
                variant={skillStatusVariant(skill.status)}
                title={skill.publishes.length > 0 ? `Publishes ${skill.publishes.join(', ')}` : undefined}
              >
                Skill {skill.status}
                {skill.reason ? ` — ${skill.reason}` : ''}
              </Badge>
            )}
            {requires.length > 0 && (
              <>
                <RequiresBadge requires={requires} caps={caps} tier0={tier0} />
                <HardwareBadge hardware={app.hardware} />
              </>
            )}
          </div>
        )}

        {/* Live results deliberately do NOT render here. The catalog is
            the management surface — install, enable, configure, remove —
            and an app's output belongs to the app: /app-catalog/<id>
            (AppView) already renders the same state_schema as a polling
            dashboard, and a first-class vertical has its own page on top
            of that. Worse, this card shares the ['app-status', id] query
            key with those pages, so merely visiting Vehicles or Occupancy
            filled the cache and the card sprouted plate tables nobody
            asked for. Card title → AppView is the route to results. */}

        {/* The same three places on every card, pinned to its foot: the
            Enable/Disable switch, then Open, then a "more" menu at the far
            end. The app's own actions and Uninstall live in that menu:
            as buttons, an app with one extra action wrapped its row and
            pushed Uninstall to a different spot on every card. */}
        <div className="mt-auto flex items-center gap-2 border-t border-[var(--border)] pt-2.5 [&_button]:whitespace-nowrap">
          {isAdmin && (
          <Button
            size="sm"
            variant={app.enabled ? 'default' : 'primary'}
            onClick={() => toggleMutation.mutate()}
            disabled={toggleMutation.isPending || (!app.enabled && needsLicense)}
            title={!app.enabled && needsLicense ? 'Enter a licence key the app accepts first' : undefined}
            aria-pressed={app.enabled}
          >
            {toggleMutation.isPending ? 'Working…' : app.enabled ? 'Disable' : 'Enable'}
          </Button>
          )}
          {/* Configuration lives on the app's own page: the catalog is
              the store (install, enable, remove), the page is the product. */}
          <Link to={verticalFor(app.manifest)?.to ?? `/app-catalog/${app.id}`}>
            <Button size="sm" variant="outline"><Settings2 size={13} /> Open &amp; configure</Button>
          </Link>
          {app.manifest?.ui_mode === 'external' && app.manifest?.ui_url && (
            // A full application with its own web UI (the OpenNVR Agent):
            // link out to it — its {host} is wherever this browser is.
            <Button
              size="sm"
              variant="primary"
              onClick={() => window.open(resolveUiUrl(app.manifest!.ui_url!), '_blank', 'noopener,noreferrer')}
              disabled={!app.enabled}
              title={app.enabled ? resolveUiUrl(app.manifest.ui_url) : 'Enable the app first'}
            >
              <ExternalLink size={13} /> Open app
            </Button>
          )}
          <div className="ml-auto">
            <MoreMenu
              label={`More actions for ${app.name}`}
              items={[
                ...(canAct ? manifestActions.map((a) => ({
                  key: a.name,
                  label: a.label,
                  onClick: () => setActiveAction(a),
                  disabled: !app.enabled,
                  title: app.enabled ? (a.description || a.name) : 'Enable the app first',
                })) : []),
                {
                  key: 'uninstall',
                  label: <span className="text-[var(--danger)]">{uninstallInFlight ? 'Uninstalling…' : 'Uninstall'}</span>,
                  icon: <Trash2 size={13} className="text-[var(--danger)]" />,
                  onClick: confirmUninstall,
                  disabled: uninstallInFlight,
                },
              ]}
            />
          </div>
        </div>

        {enableNote && app.enabled && (
          <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3 text-sm space-y-2">
            {externalUrl ? (
              <>
                <div className="text-[var(--text-dim)]">
                  {app.name} runs as its own application. Open it at:
                </div>
                <a
                  href={externalUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="font-mono text-xs break-all text-[var(--accent)] hover:underline"
                >
                  {externalUrl}
                </a>
              </>
            ) : vertical ? (
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[var(--text-dim)]">
                  Listed in the sidebar under Applications →
                </span>
                <Link to={vertical.to} className="text-[var(--accent)] hover:underline">
                  {vertical.label}
                </Link>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[var(--text-dim)]">
                  This app has no page of its own — its dashboard lives on
                </span>
                <Link to={`/app-catalog/${app.id}`} className="text-[var(--accent)] hover:underline">
                  its app page
                </Link>
              </div>
            )}
          </div>
        )}

        {uninstallNote && removeByHand && <RemoveByHand app={app} reason={uninstallNote} />}
        {uninstallNote && !removeByHand && <div className="text-sm text-[var(--warn)]">{uninstallNote}</div>}
        {uninstallPollActive && uninstallStatus.data && (
          <InstallStatusNote status={uninstallStatus.data} watchEnded={uninstallStatus.retryWatchEnded} />
        )}
        {uninstallStatus.timedOut && (
          <RemoveByHand
            app={app}
            reason="Still pending after 5 minutes — the app-installer service may not be running (APP_INSTALLER=on in .env, then ./start.sh up; see docs/APPS_INSTALL.md)."
          />
        )}
      </CardContent>
      {activeAction && (
        <AppActionModal app={app} action={activeAction} onClose={() => setActiveAction(null)} />
      )}
    </Card>
  )
}

/* -------------------------- Install modal ------------------------ */

// The command/compose display is the ALWAYS-PRESENT fallback (the fail-closed
// path): install may be disabled or unpermitted, so we never assume one-click
// works. When the backend opts in AND the caller is permitted, the primary
// "Install (one-click)" button POSTs an intent and we poll the reconciler; a
// 403 quietly degrades to "run the command below instead."
function InstallModal({
  app,
  onClose,
  onAccepted,
}: {
  app: IndexApp
  onClose: () => void
  /** Fired when the backend accepts the intent, so the PAGE can keep
   *  watching the reconciler even after this dialog is dismissed. */
  onAccepted: (id: string) => void
}) {
  const { showSuccess } = useSnackbar()
  // A request already under way (started before this dialog opened) is
  // followed from the start, so Install is not offered a second time.
  const [pollActive, setPollActive] = useState(() => installUnderWay(app))
  const [forbidden, setForbidden] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const statusQuery = useInstallStatusPoll(app.id, pollActive)

  const installMutation = useMutation({
    mutationFn: () => apiService.installApp(app.id),
    onMutate: () => {
      setForbidden(null)
      setError(null)
    },
    onSuccess: () => {
      showSuccess('Install requested — the app will appear under Installed once the reconciler applies it')
      setPollActive(true)
      // Hand the intent to the page too: closing this dialog unmounts the
      // poll above, and that poll is what refreshes the groups. Without
      // it, an operator who dismissed the dialog (the normal thing to do
      // while the reconciler works) had to hit Refresh by hand before the
      // app showed up under Installed.
      onAccepted(app.id)
    },
    onError: (e) => {
      if (isForbidden(e)) {
        setForbidden(
          extractApiError(
            e,
            "One-click install is disabled by your operator (or you don't have permission). Run the command below instead."
          )
        )
      } else {
        setError(extractApiError(e, 'Failed to request install.'))
      }
    },
  })

  const status = statusQuery.data?.status
  // timedOut releases the button: an intent can sit "pending" forever when
  // the opt-in installer container isn't running — don't wedge the modal.
  const inFlight =
    installMutation.isPending
    || (status === 'pending' && !statusQuery.timedOut)
    || (pollActive && status === undefined && !statusQuery.timedOut)

  const command = app.install?.command?.trim()
  const compose = app.install?.compose?.trim()
  // Once the reconciler reports the app running, there is nothing left to
  // install: no second Install button, no "or run this command" — just
  // the outcome and where to find the app.
  const installed = pollActive && status === 'applied'

  return (
    <Modal open title={installed ? `${app.name} installed` : `Install ${app.name}`} onClose={onClose} widthClassName="w-[640px]">
      <div className="space-y-4">
        {/* Primary path: one-click install (opt-in + RBAC gated server-side). */}
        <div className="border border-[var(--border)] bg-[var(--bg-2)] p-3 space-y-2">
          {installed ? (
            <div className="text-sm">
              {app.name} is installed. It is listed under Installed, where you open and
              configure it.
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="primary" onClick={() => installMutation.mutate()} disabled={inFlight}>
                <Download size={14} /> {inFlight ? 'Installing…' : 'Install (one-click)'}
              </Button>
              <span className="text-xs text-[var(--text-dim)]">
                The backend enforces opt-in and permissions; if it's disabled, use the command below.
              </span>
            </div>
          )}
          {forbidden && <div className="text-sm text-[var(--warn)]">{forbidden}</div>}
          {error && <div className="text-sm text-[var(--danger)]">{error}</div>}
          {pollActive && statusQuery.data && (
            <InstallStatusNote status={statusQuery.data} watchEnded={statusQuery.retryWatchEnded} />
          )}
          {statusQuery.timedOut && (
            <div className="text-sm text-[var(--warn)]">
              Still pending after 5 minutes — the app-installer service may not be
              running. Start it with the app-installer compose profile (see
              docs/APPS_INSTALL.md), or use the command below.
            </div>
          )}
        </div>

        {!installed && (
          <>
            <div className="text-sm text-[var(--text-dim)]">
              Or run this in the OpenNVR checkout on your host, then the app self-registers and
              appears under Installed. The checkout's .env carries the compose files the stack
              runs with, so the command names none.
            </div>

            {command && <CopyBlock label="Command" text={command} />}

            {compose && <CopyBlock label="docker-compose.yml" text={compose} tall />}

            {!command && !compose && (
              <div className="text-sm text-[var(--text-dim)]">This entry provides no install instructions.</div>
            )}
          </>
        )}
      </div>

      <div className="mt-4 flex justify-end">
        <Button variant="primary" onClick={onClose}>Done</Button>
      </div>
    </Modal>
  )
}

/* ------------------------ Available app card --------------------- */

/** Install, or a disabled "Installing…" while a request the operator
 *  already made is with the installer — after the dialog is closed, and
 *  after leaving the page and coming back. */
function InstallButton({ installing, failed, onClick, size }: { installing: boolean; failed: boolean; onClick: () => void; size: number }) {
  if (installing) {
    return (
      <Button size="sm" variant="primary" disabled title="The installer is pulling and starting this app; it moves to Installed when it is running">
        <Loader2 size={size} className="animate-spin" /> Installing…
      </Button>
    )
  }
  return (
    <Button
      size="sm"
      variant="primary"
      onClick={onClick}
      title={failed ? 'The last install attempt failed; the installer retries by itself. Open to see why.' : undefined}
    >
      <Download size={size} /> {failed ? 'Install failed — view' : 'Install'}
    </Button>
  )
}

function AvailableAppCard({ app, caps, tier0, installing, onInstall }: { app: IndexApp; caps: CapabilitiesLike; tier0: Tier0Like; installing: boolean; onInstall: () => void }) {
  const requires = asStringList(app.requires_tasks)

  return (
    <Card className="flex h-full flex-col">
      {/* The same two lines as the installed card: the name, then its
          facts (category, version, price, licence, popular, third-party).
          In one wrapping row a long name pushed the version onto a line of
          its own. An uninstalled listing has a detail page too, so the
          title links to it like the installed card's. */}
      <CardHeader className="flex-col items-stretch gap-1 px-3 py-2.5">
        <div className="flex items-start gap-2">
          <Boxes size={16} className="mt-0.5 shrink-0 text-[var(--text-dim)]" />
          <Link to={`/app-catalog/${app.id}`} className="min-w-0 flex-1 hover:underline" title={app.name}>
            <CardTitle className="break-words leading-snug">{app.name}</CardTitle>
          </Link>
        </div>
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 pl-6 text-xs text-[var(--text-dim)]">
          <Badge variant="info" className="capitalize">{app.category}</Badge>
          <span>v{app.version}</span>
          <PricingBadge pricing={app.pricing} note={app.price_note} />
          <LicenceRequiredBadge entitlement={app.entitlement} />
          <PopularityBadge popularity={app.popularity} />
          {app.kind === 'external' && <Badge variant="neutral">third-party</Badge>}
        </div>
      </CardHeader>
      <CardContent className="flex flex-1 flex-col gap-2.5 p-3 text-sm">
        <ScreenshotStrip shots={app.screenshots} appName={app.name} />
        <div className="line-clamp-2 text-[var(--text-dim)]" title={app.summary || undefined}>{app.summary || 'No summary provided.'}</div>
        {(app.author || app.verified) && (
          <div className="flex items-center gap-2 text-xs text-[var(--text-dim)]">
            {app.author && <span>by {app.author}</span>}
            <VerifiedBadge verified={app.verified} author={app.author} />
          </div>
        )}
        <ProvenanceLine app={app} />
        {app.entitlement === 'license_key' && (
          <div className="text-xs text-[var(--text-dim)]">
            Licensed app: after install, an administrator enters the vendor's key in the
            catalog; the app cannot be enabled until it accepts one.
          </div>
        )}

        {requires.length > 0 && (
          <div className="flex flex-wrap gap-2">
            <RequiresBadge requires={requires} caps={caps} tier0={tier0} />
            <HardwareBadge hardware={app.hardware} />
          </div>
        )}

        {/* At the card's foot, so Install lines up across a row. */}
        <div className="mt-auto flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-[var(--border)] pt-2.5">
          {app.kind === 'external' && app.external_url ? (
            <a href={app.external_url} target="_blank" rel="noreferrer">
              <Button size="sm" variant="primary">
                <ExternalLink size={13} /> Learn more
              </Button>
            </a>
          ) : (
            <InstallButton installing={installing} failed={app.install_request?.status === 'failed'} onClick={onInstall} size={13} />
          )}
          <Link
            to={`/app-catalog/${app.id}`}
            className="inline-flex items-center gap-1 text-xs text-[var(--text-dim)] hover:text-[var(--text)]"
          >
            Details <ArrowRight size={13} />
          </Link>
          {app.docs_url && (
            <a
              href={app.docs_url}
              target="_blank"
              rel="noreferrer"
              className="ml-auto inline-flex items-center gap-1 text-xs text-[var(--text-dim)] hover:text-[var(--text)]"
            >
              <ExternalLink size={13} /> Docs
            </a>
          )}
        </div>
      </CardContent>
    </Card>
  )
}

/** The catalog is a curated index anyone can add to, and nothing on the
 *  page said so. Deliberately ONE line at the page and detail level
 *  rather than on every card: repeated twelve times down a grid it stops
 *  being an invitation and becomes chrome competing with Install. */
function ContributeNote({ appName }: { appName?: string }) {
  const { t } = useTranslation()
  return (
    <p className="text-xs text-[var(--text-dim)] leading-relaxed">
      {t('catalog.feedback')}
      {appName ? <> — {t('catalog.contributeNext')}</> : null}. {t('catalog.missingBroken')}{' '}
      <a
        className="text-[var(--accent)] hover:underline"
        href="mailto:contact@opennvr.org?subject=OpenNVR%20App%20Catalog%20feedback"
      >
        contact@opennvr.org
      </a>
      , {t('catalog.orSend')}{' '}
      <a
        className="text-[var(--accent)] hover:underline"
        href="https://github.com/open-nvr/open-nvr/blob/main/docs/CONTRIBUTING_APPS.md"
        target="_blank"
        rel="noreferrer"
      >
        {t('catalog.howContribute')}
      </a>
      .
    </p>
  )
}

/* --------------------- Uninstalled app detail --------------------- */

/** The detail page for an app that is NOT installed — /app-catalog/<id>
 *  used to dead-end there with "App <id> is not installed", which is
 *  backwards: the moment you most want to read about an app is before
 *  you install it. Rendered here rather than in AppView because every
 *  piece it needs (provenance, requires, egress, install) already lives
 *  in this file. */
export function UninstalledAppPage({ appId }: { appId: string }) {
  const indexQuery = useAppIndex()
  const capsQuery = useKaiCapabilities()
  const tier0Query = useTier0()
  const [installOpen, setInstallOpen] = useState(false)
  const [pendingInstall, setPendingInstall] = useState<string | null>(null)

  const app = (indexQuery.data ?? []).find((a) => a.id === appId) ?? null

  const back = (
    <Link to="/app-catalog" className="inline-flex items-center gap-1 text-sm text-[var(--text-dim)] hover:text-[var(--text)]">
      <ArrowLeft size={14} /> App Catalog
    </Link>
  )

  if (indexQuery.isPending) {
    return (
      <div className="space-y-3">
        {back}
        <Skeleton className="h-8 w-48" />
        <Skeleton className="h-40 w-full" />
      </div>
    )
  }
  // An errored index and a genuinely unknown id are different problems
  // and get different messages — the first is retryable, the second is
  // a bad link.
  if (indexQuery.isError) {
    return (
      <div className="space-y-3">
        {back}
        <ErrorCard
          title="App index unavailable"
          message={extractApiError(indexQuery.error, `Could not look up "${appId}".`)}
          onRetry={() => indexQuery.refetch()}
        />
      </div>
    )
  }
  if (!app) {
    return (
      <div className="space-y-3">
        {back}
        <ErrorCard message={`"${appId}" is not installed, and no app by that id is listed in the catalog.`} />
      </div>
    )
  }

  const requires = asStringList(app.requires_tasks)
  const external = app.kind === 'external'
  // The index and /apps are separate cache entries refreshed by separate
  // requests, so just after an install the index can already say
  // installed while the registry list this page fell through from is
  // still stale. Offering "Install" there would be wrong, and briefly
  // duplicate an install. Say what is happening instead.
  const registryLagging = Boolean(app.installed)

  const egress = app.network_egress ?? []
  const emits = app.emits ?? []
  const humanize = (s: string) => {
    const t = s.replace(/[-_]+/g, ' ')
    return t.charAt(0).toUpperCase() + t.slice(1)
  }
  const row = 'grid grid-cols-1 gap-1 sm:grid-cols-[11rem_1fr] sm:gap-4'
  const term = 'text-[var(--text-dim)]'

  return (
    <div className="space-y-3">
      <AppHeader
        // Carries a strip of screenshots: pinned, it would cover the screen.
        sticky={false}
        name={app.name}
        category={app.category}
        version={app.version}
        summary={app.summary}
        badges={<>
          <PricingBadge pricing={app.pricing} note={app.price_note} />
          <LicenceRequiredBadge entitlement={app.entitlement} />
          <PopularityBadge popularity={app.popularity} />
          <VerifiedBadge verified={app.verified} author={app.author} />
          {external && <Badge variant="neutral">third-party</Badge>}
          <Badge variant="neutral">{registryLagging ? 'Installing…' : 'Not installed'}</Badge>
        </>}
        meta={<ProvenanceLine app={app} hideEgress />}
        actions={<>
          {external && app.external_url ? (
            <a href={app.external_url} target="_blank" rel="noreferrer">
              <Button size="sm" variant="primary"><ExternalLink size={14} /> Learn more</Button>
            </a>
          ) : registryLagging ? (
            <Button size="sm" variant="outline" onClick={() => indexQuery.refetch()}>
              <RefreshCw size={14} /> Finishing install…
            </Button>
          ) : (
            <InstallButton
              installing={pendingInstall === app.id || installUnderWay(app)}
              failed={app.install_request?.status === 'failed'}
              onClick={() => setInstallOpen(true)}
              size={14}
            />
          )}
          {app.docs_url && (
            <a href={app.docs_url} target="_blank" rel="noreferrer">
              <Button size="sm" variant="outline"><ExternalLink size={14} /> Docs</Button>
            </a>
          )}
        </>}
      >
        {app.screenshots && app.screenshots.length > 0 && (
          <div className="mt-3 flex gap-3 overflow-x-auto pb-1">
            {app.screenshots.map((src) => (
              <img
                key={src}
                src={`/${src}`}
                alt={`${app.name} screenshot`}
                loading="lazy"
                className="h-56 border border-[var(--border)] bg-[var(--bg-2)] shrink-0"
                onError={(e) => { (e.currentTarget as HTMLImageElement).style.display = 'none' }}
              />
            ))}
          </div>
        )}
      </AppHeader>

      {/* Everything worth knowing before installing, as one short list.
          It used to be three cards, each opening with a paragraph about
          KAI-C and Tier-0 that told an operator nothing they could act on. */}
      <Card className="px-4 py-3">
        <dl className="space-y-2.5 text-sm">
          {requires.length > 0 && (
            <div className={row}>
              <dt className={term}>Needs</dt>
              <dd className="flex flex-wrap gap-2">
                <RequiresBadge requires={requires} caps={capsQuery.data} tier0={tier0Query.data} />
                <HardwareBadge hardware={app.hardware} />
              </dd>
            </div>
          )}
          <div className={row}>
            <dt className={`${term} inline-flex items-center gap-1.5`}>
              Internet access <InfoTip>{'Apps run on an isolated network with no route to your cameras or the internet. Anything not listed here is blocked and reported.'}</InfoTip>
            </dt>
            <dd>
              {egress.length === 0 ? (
                <span className="text-[var(--badge-success-text)]">None — stays inside OpenNVR</span>
              ) : (
                <div className="flex flex-wrap gap-1">
                  {egress.map((h) => <Badge key={h} variant="neutral" className="font-mono">{h}</Badge>)}
                </div>
              )}
            </dd>
          </div>
          {emits.length > 0 && (
            <div className={row}>
              <dt className={term}>Alerts it can raise</dt>
              <dd className="flex flex-wrap gap-1">
                {emits.map((e) => <Badge key={e} variant="neutral" title={e}>{humanize(e)}</Badge>)}
              </dd>
            </div>
          )}
          {app.entitlement === 'license_key' && (
            <div className={row}>
              <dt className={term}>Licence</dt>
              <dd className="text-[var(--text-dim)]">
                Needs a licence key from the vendor. An administrator enters it after install;
                the app can’t be turned on until it’s accepted.
              </dd>
            </div>
          )}
        </dl>
      </Card>

      <div className="pt-1">
        <ContributeNote appName={app.name} />
      </div>

      {installOpen && (
        <InstallModal
          app={app}
          onClose={() => setInstallOpen(false)}
          onAccepted={(id) => setPendingInstall(id)}
        />
      )}
      {/* Same reason as the catalog grid: the watcher must outlive the
          dialog, or closing it strands the page on "not installed". */}
      {(pendingInstall || installUnderWay(app)) && (
        <InstallWatcher id={pendingInstall ?? app.id} onSettled={() => setPendingInstall(null)} />
      )}
    </div>
  )
}

/* ----------------------------- View ------------------------------ */

function SkeletonGrid({ count = 3 }: { count?: number }) {
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-3">
      {Array.from({ length: count }).map((_, i) => (
        <Skeleton key={i} className="h-44" />
      ))}
    </div>
  )
}

// Category chips. The selected one is FILLED: an accent border alone was
// one hairline of difference from the eleven chips beside it.
const CHIP = 'px-2.5 py-1 text-xs rounded-[var(--radius)] border transition-colors'
const CHIP_ON = 'border-[var(--accent)] bg-[color-mix(in_oklab,var(--accent)_14%,transparent)] font-medium text-[var(--accent)]'
const CHIP_OFF = 'border-[var(--border)] text-[var(--text-dim)] hover:bg-[var(--panel-2)] hover:text-[var(--text)]'

function CatalogFilters({
  query, onQuery, category, onCategory, categories, resultCount,
  sort, onSort, allowPopular,
}: {
  query: string
  onQuery: (v: string) => void
  category: string | null
  onCategory: (v: string | null) => void
  categories: string[]
  /** null when no filter is active — the counts below speak for themselves. */
  resultCount: number | null
  sort: CatalogSort
  onSort: (v: CatalogSort) => void
  /** False when no listing carries an editorial rank, so the option is
   *  hidden rather than offered as a no-op. */
  allowPopular: boolean
}) {
  const { t } = useTranslation()
  return (
    <div className="flex flex-wrap items-center gap-2">
      <div className="relative flex-1 min-w-[14rem] max-w-md">
        <Search
          size={14}
          className="absolute left-2 top-1/2 -translate-y-1/2 text-[var(--text-dim)] pointer-events-none"
        />
        <input
          type="search"
          value={query}
          onChange={(e) => onQuery(e.target.value)}
          placeholder={t('catalog.search')}
          aria-label="Search apps"
          className="w-full rounded-[var(--radius)] pl-7 pr-2 py-1.5 text-sm border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)] focus:border-[var(--accent)] focus:outline-none"
        />
      </div>
      {/* Search and sort share the first line; the chips take the whole
          second one. In a single wrapping row the sort broke
          onto a third line of its own, and this bar is sticky. */}
      <label className="ml-auto flex items-center gap-1 text-xs text-[var(--text-dim)]">
        <ArrowDownWideNarrow size={14} />
        <span className="sr-only sm:not-sr-only">{t('catalog.sort')}</span>
        <select
          value={sort}
          onChange={(e) => onSort(e.target.value as CatalogSort)}
          aria-label="Sort apps"
          className="px-2 py-1 text-xs border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
        >
          <option value="recommended">{t('catalog.recommended')}</option>
          <option value="name">{t('catalog.nameAZ')}</option>
          {allowPopular && <option value="popular">{t('catalog.mostPopular')}</option>}
        </select>
      </label>
      {resultCount !== null && (
        <span className="text-xs text-[var(--text-dim)]">
          {resultCount === 0 ? 'no matches' : `${resultCount} match${resultCount === 1 ? '' : 'es'}`}
        </span>
      )}
      {/* On a phone the chips are one row that scrolls sideways; wrapped,
          they took four rows before the first app. */}
      <div
        className="flex w-full items-center gap-1 sm:flex-wrap max-sm:overflow-x-auto max-sm:pb-1 [&>button]:shrink-0 [&>button]:max-sm:py-1.5"
        role="group"
        aria-label="Filter by category"
      >
        <button
          type="button"
          onClick={() => onCategory(null)}
          aria-pressed={category === null}
          className={`${CHIP} ${category === null ? CHIP_ON : CHIP_OFF}`}
        >
          All
        </button>
        {categories.map((c) => (
          <button
            key={c}
            type="button"
            onClick={() => onCategory(category === c ? null : c)}
            aria-pressed={category === c}
            className={`${CHIP} capitalize ${category === c ? CHIP_ON : CHIP_OFF}`}
          >
            {c}
          </button>
        ))}
      </div>
    </div>
  )
}

/** Editorial rank, shown as a word rather than a number. The value is a
 *  maintainer's judgement, not a measured install count — rendering
 *  "87" would read as telemetry this product deliberately does not
 *  collect. Only the clearly-popular end of the scale says anything. */
function PopularityBadge({ popularity }: { popularity?: number | null }) {
  if (typeof popularity !== 'number' || popularity < 70) return null
  return (
    <Badge
      variant="info"
      title="Editorial pick by the OpenNVR maintainers — not an install count; deployments never phone home."
    >
      popular
    </Badge>
  )
}

/** Listing screenshots. Local files only (see app/public/app-screenshots),
 *  so this never reaches off-site and works air-gapped. */
function ScreenshotStrip({ shots, appName }: { shots?: string[]; appName: string }) {
  if (!shots || shots.length === 0) return null
  return (
    <div className="flex gap-2 overflow-x-auto pb-1">
      {shots.slice(0, 4).map((src) => (
        <img
          key={src}
          src={`/${src}`}
          alt={`${appName} screenshot`}
          loading="lazy"
          className="h-24 border border-[var(--border)] bg-[var(--bg-2)] shrink-0"
          // A listing must survive a missing file rather than showing a
          // broken-image glyph; the CI gate blocks that case, but a
          // partial deploy should not disfigure the card.
          onError={(e) => { (e.currentTarget as HTMLImageElement).style.display = 'none' }}
        />
      ))}
    </div>
  )
}

function GroupHeader({ title, count }: { title: string; count?: number }) {
  return (
    <h2 className="flex items-center gap-2 text-sm font-semibold text-[var(--text)]">
      {title}
      {typeof count === 'number' && count > 0 && (
        <Badge variant="neutral" className="font-normal">{count}</Badge>
      )}
    </h2>
  )
}

export function AppCatalog() {
  const { t } = useTranslation()
  const appsQuery = useApps()
  const indexQuery = useAppIndex()
  const capsQuery = useKaiCapabilities()
  const skillsQuery = useSkillsRegistry()
  const [installApp, setInstallApp] = useState<IndexApp | null>(null)
  // Install intents the reconciler has not settled yet. Held at page
  // level on purpose — the dialog that started them is usually closed
  // long before the reconciler finishes.
  const [pendingInstalls, setPendingInstalls] = useState<string[]>([])

  const tier0Query = useTier0()
  const apps = appsQuery.data ?? []

  // Registry entries for app-provided skills, keyed by app id ("app:<id>"
  // entries carry the bare app id in provider.providers[0]).
  const skillsByApp = useMemo(() => {
    const m = new Map<string, SkillEntry>()
    for (const s of skillsQuery.data ?? []) {
      if (s?.provider?.kind === 'app' && s.provider.providers?.[0]) {
        m.set(s.provider.providers[0], s)
      }
    }
    return m
  }, [skillsQuery.data])

  // Available = index entries not yet installed. Entries with installed=true are
  // already registered and render in the Installed group (deduped by id there).
  const available = useMemo(
    () => (indexQuery.data ?? []).filter((a) => !a.installed),
    [indexQuery.data]
  )
  // Featured = reviewer-flagged listings not yet installed; they render in
  // their own row above the full list (and stay in the list too, so a
  // category scan still finds them).
  const featured = useMemo(() => available.filter((a) => a.featured), [available])

  // ── Search + category ───────────────────────────────────────────
  // The catalog is meant to grow (community and third-party listings on
  // top of the shipped index), and scrolling three grids to find one app
  // stops working well before that. Both groups filter together: an
  // operator searching "plate" wants to know it is already installed
  // just as much as they want the listing.
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState<string | null>(null)

  const categories = useMemo(() => {
    const seen = new Set<string>()
    for (const a of apps) if (a.category) seen.add(a.category)
    for (const a of indexQuery.data ?? []) if (a.category) seen.add(a.category)
    return Array.from(seen).sort()
  }, [apps, indexQuery.data])

  // Drop a category that nothing carries any more (the index changed
  // under a stale selection), so the page cannot filter to nothing with
  // no way back except reloading.
  useEffect(() => {
    if (category && categories.length > 0 && !categories.includes(category)) {
      setCategory(null)
    }
  }, [categories, category])

  const [sort, setSort] = useState<CatalogSort>('recommended')
  // Offer "Most popular" only when something is actually ranked. With no
  // editorial ranks set, that order collapses to alphabetical, and a
  // control that silently does nothing is worse than one that is absent.
  const anyRanked = useMemo(
    () => (indexQuery.data ?? []).some((a) => typeof a.popularity === 'number'),
    [indexQuery.data]
  )
  useEffect(() => {
    if (!anyRanked && sort === 'popular') setSort('recommended')
  }, [anyRanked, sort])

  const filtering = query.trim() !== '' || category !== null
  const shownInstalled = useMemo(
    () => sortCatalog(apps, sort === 'popular' ? 'name' : sort).filter((a) => matchesCatalogFilter(
      { name: a.name, id: a.id, category: a.category,
        summary: a.manifest?.summary, author: a.manifest?.author },
      query, category)),
    // Installed rows carry no editorial rank — "most popular" among apps
    // you already chose to install means nothing, so that order falls
    // back to name here rather than pretending to rank them.
    [apps, query, category, sort]
  )
  const shownAvailable = useMemo(
    () => sortCatalog(available, sort).filter((a) => matchesCatalogFilter(
      { name: a.name, id: a.id, category: a.category,
        summary: a.summary, author: a.author },
      query, category)),
    [available, query, category, sort]
  )

  // Refresh everything the page RENDERS, not just the two app lists. The
  // "requires X — nothing provides it" badge and the per-app skill line
  // are computed from KAI-C's capabilities, Tier-0 and the skills
  // registry; leaving those three stale meant an operator who registered
  // the missing adapter and pressed Refresh watched the warning sit
  // there, with no way short of a full page reload to clear it.
  const refresh = () => {
    appsQuery.refetch()
    indexQuery.refetch()
    capsQuery.refetch()
    skillsQuery.refetch()
    tier0Query.refetch()
  }
  const refreshing =
    appsQuery.isFetching || indexQuery.isFetching ||
    capsQuery.isFetching || skillsQuery.isFetching || tier0Query.isFetching

  return (
    <section className="space-y-6">
      {/* "App Catalog", matching the sidebar. It called itself "App Store"
          while the nav said "App Catalog" — the same two-names-for-one-
          thing that made the plate app hard to place. */}
      <PageHeader
        title={t('catalog.title')}
        description={t('catalog.description')}
        actions={
          <Button onClick={refresh} disabled={refreshing}>
            <RefreshCw size={14} className={refreshing ? 'animate-spin' : ''} /> {t('catalog.refresh')}
          </Button>
        }
        // Search and filters ride in the header's full-width slot, so they
        // stay in view with the title: the catalog is three grids long, and
        // changing the filter used to mean scrolling back to the top.
        tabs={
          <CatalogFilters
            query={query}
            onQuery={setQuery}
            category={category}
            onCategory={setCategory}
            categories={categories}
            resultCount={filtering ? shownInstalled.length + shownAvailable.length : null}
            sort={sort}
            onSort={setSort}
            allowPopular={anyRanked}
          />
        }
      />

      {/* --------------------------- Installed --------------------------- */}
      <div className="space-y-3">
        <GroupHeader title={t('catalog.installed')} count={shownInstalled.length} />
        {appsQuery.isPending ? (
          <SkeletonGrid count={6} />
        ) : appsQuery.isError ? (
          <ErrorCard
            title={t('catalog.registryUnavailable')}
            message={extractApiError(appsQuery.error, t('catalog.loadRegistry'))}
            onRetry={() => appsQuery.refetch()}
          />
        ) : apps.length === 0 ? (
          <EmptyState
            icon={<Boxes size={28} />}
            title={t('catalog.noInstalled')}
            description="Apps self-register on boot; install one from the index below or see sdk/opennvr-app-sdk to build your own."
          />
        ) : shownInstalled.length === 0 ? (
          <div className="text-sm text-[var(--text-dim)]">
            No installed app matches this filter.
          </div>
        ) : (
          // Cards stretch to their row and keep the actions at the foot.
          // A licensed card folds its key entry ("Manage licence"), so the
          // cards are of a height and a row has no big empty block.
          <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-3">
            {shownInstalled.map((app) => (
              <AppCard key={app.id} app={app} caps={capsQuery.data} tier0={tier0Query.data} skill={skillsByApp.get(app.id)} />
            ))}
          </div>
        )}
      </div>

      {/* ---------------------- Available to install --------------------- */}
      {/* Best-effort: if the index endpoint errors, we simply omit this group
          rather than blanking the page above. */}
      {/* An index that fails to load used to remove BOTH groups below with
          no message at all, so "the index is down" looked exactly like
          "there is nothing to install". Say which it is. */}
      {indexQuery.isError && (
        <ErrorCard
          title={t('catalog.indexUnavailable')}
          message={extractApiError(indexQuery.error, t('catalog.loadIndex'))}
          onRetry={() => indexQuery.refetch()}
        />
      )}

      {/* Featured is a discovery shelf; while filtering it is just the
          same cards twice. */}
      {!indexQuery.isError && !filtering && featured.length > 0 && (
        <div className="space-y-3">
          <GroupHeader title="Featured" count={featured.length} />
          <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-3">
            {featured.map((app) => (
              <AvailableAppCard key={`featured-${app.id}`} app={app} caps={capsQuery.data} tier0={tier0Query.data} installing={pendingInstalls.includes(app.id) || installUnderWay(app)} onInstall={() => setInstallApp(app)} />
            ))}
          </div>
        </div>
      )}

      {!indexQuery.isError && (
        <div className="space-y-3">
          <GroupHeader title="Available to install" count={shownAvailable.length} />
          {indexQuery.isPending ? (
            <SkeletonGrid count={3} />
          ) : available.length === 0 ? (
            <EmptyState
              icon={<Boxes size={28} />}
              title="No additional apps available"
              description="Every app in the index is already installed."
            />
          ) : shownAvailable.length === 0 ? (
            <div className="text-sm text-[var(--text-dim)]">
              No available app matches this filter.
            </div>
          ) : (
            <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-3">
              {shownAvailable.map((app) => (
                <AvailableAppCard key={app.id} app={app} caps={capsQuery.data} tier0={tier0Query.data} installing={pendingInstalls.includes(app.id) || installUnderWay(app)} onInstall={() => setInstallApp(app)} />
              ))}
            </div>
          )}
        </div>
      )}

      <div className="pt-2 border-t border-[var(--border)]">
        <ContributeNote />
      </div>

      {installApp && (
        <InstallModal
          key={installApp.id}
          app={installApp}
          onClose={() => setInstallApp(null)}
          onAccepted={(id) => setPendingInstalls((p) => (p.includes(id) ? p : [...p, id]))}
        />
      )}
      {/* Outlives the dialog: these are what move a freshly installed app
          into the Installed group without a manual Refresh. */}
      {/* ...and installs started earlier (another visit, another tab), which
          the index reports, so they too move to Installed by themselves. */}
      {[...new Set([...pendingInstalls, ...(indexQuery.data ?? []).filter((a) => installUnderWay(a)).map((a) => a.id)])].map((id) => (
        <InstallWatcher
          key={id}
          id={id}
          onSettled={() => setPendingInstalls((p) => p.filter((x) => x !== id))}
        />
      ))}
    </section>
  )
}


/**
 * The generated config form.
 *
 * Params are shown under their declared `group`, in manifest order, and
 * anything marked `advanced` is collapsed behind one disclosure. The
 * point is not tidiness: this app declares sixteen knobs, of which an
 * operator setting up a room touches about five, and a flat list of
 * sixteen makes the five impossible to find. Nothing is ever dropped —
 * a knob nobody should turn is still one somebody may need to reach.
 */
function ParamForm({
  params, values, setValues, canEditParam, seenLabels,
}: {
  params: ManifestParam[]
  values: Record<string, string | boolean>
  setValues: React.Dispatch<React.SetStateAction<Record<string, string | boolean>>>
  canEditParam: (p: ManifestParam) => boolean
  seenLabels: string[]
}) {
  const [showAdvanced, setShowAdvanced] = useState(false)
  const basic = params.filter((p) => !p.advanced)
  const advanced = params.filter((p) => p.advanced)

  const render = (list: ManifestParam[]) => {
    // Manifest order decides both the groups and the params inside them.
    const groups: { name: string; items: ManifestParam[] }[] = []
    for (const p of list) {
      const name = p.group || ''
      const last = groups[groups.length - 1]
      if (last && last.name === name) last.items.push(p)
      else groups.push({ name, items: [p] })
    }
    return groups.map((g, i) => (
      <div key={`${g.name}-${i}`} className="space-y-4">
        {g.name && (
          <div className="border-b border-[var(--border)] pb-1 text-xs font-semibold uppercase tracking-wide text-[var(--text-dim)]">
            {g.name}
          </div>
        )}
        {g.items.map((p) => (
          <ParamField
            key={p.name}
            p={p}
            values={values}
            setValues={setValues}
            canEditParam={canEditParam}
            seenLabels={seenLabels}
          />
        ))}
      </div>
    ))
  }

  return (
    <div className="space-y-4">
      {render(basic)}
      {advanced.length > 0 && (
        <div className="space-y-4 pt-1">
          <button
            type="button"
            onClick={() => setShowAdvanced((v) => !v)}
            aria-expanded={showAdvanced}
            className="text-xs text-[var(--accent)] hover:brightness-110"
          >
            {showAdvanced ? 'Hide' : 'Show'} advanced settings ({advanced.length})
          </button>
          {showAdvanced && render(advanced)}
        </div>
      )}
    </div>
  )
}

function ParamField({
  p, values, setValues, canEditParam, seenLabels,
}: {
  p: ManifestParam
  values: Record<string, string | boolean>
  setValues: React.Dispatch<React.SetStateAction<Record<string, string | boolean>>>
  canEditParam: (p: ManifestParam) => boolean
  seenLabels: string[]
}) {
  const t = (p.type || '').toLowerCase()
  const value = values[p.name]
  return (
              <div key={p.name}>
                <label className="block text-sm mb-1">
                  <span className="font-medium">{paramLabel(p)}</span>
                  {/* The wire name earns its place only when it is not
                      already the label — it is what the API and the docs
                      call this, so it is worth keeping, quietly. The
                      TYPE is not shown beside a labelled param: "float"
                      tells an operator nothing the input does not. */}
                  <span className="ml-2 text-xs text-[var(--text-dim)]">
                    {p.label ? p.name : p.type}
                    {p.per_camera ? ' · per camera' : ''}
                    {p.required ? ' · required' : ''}
                  </span>
                </label>
                {p.description && <div className="text-xs text-[var(--text-dim)] mb-1">{p.description}</div>}
                {!canEditParam(p) ? (
                  <div
                    className="w-full px-2 py-1.5 text-sm font-mono border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text-dim)] whitespace-pre-wrap break-all"
                    title="Site-wide setting — only an administrator can change it"
                  >
                    {String(value ?? '') || '—'}
                    <span className="ml-2 text-[11px] font-sans">(administrator only)</span>
                  </div>
                ) : hasChoices(p) ? (
                  <select
                    value={String(value ?? '')}
                    onChange={(e) => setValues((v) => ({ ...v, [p.name]: e.target.value }))}
                    aria-label={paramLabel(p)}
                    className="w-full px-2 py-1.5 text-sm border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
                  >
                    {/* No blank option: a closed set with a default is
                        always on one of its own values, and an empty row
                        only offers a way to mean nothing. */}
                    {(p.choices ?? []).map((c, i) => (
                      <option key={i} value={String(i)}>{c.label}</option>
                    ))}
                  </select>
                ) : t === 'color.hsv_range' ? (
                  <ColorRangeEditor
                    value={String(value ?? '')}
                    onChange={(json) => setValues((v) => ({ ...v, [p.name]: json }))}
                  />
                ) : t === 'geometry.polygon' || t === 'geometry.tripwire' ? (
                  <GeometryEditor
                    kind={t === 'geometry.tripwire' ? 'tripwire' : 'polygon'}
                    value={String(value ?? '')}
                    onChange={(json) => setValues((v) => ({ ...v, [p.name]: json }))}
                  />
                ) : t === 'list' && !p.per_camera ? (
                  <ChipListEditor
                    value={String(value ?? '')}
                    placeholder={`add ${p.name} value, Enter`}
                    onChange={(json) => setValues((v) => ({ ...v, [p.name]: json }))}
                    suggestions={suggestionsFor(p, seenLabels)}
                    suggestionsLabel={/label/i.test(p.name) && seenLabels.length > 0 ? 'Seen on your cameras / suggested:' : 'Suggestions:'}
                  />
                ) : t === 'time_range' ? (
                  <TimeWindowEditor
                    value={String(value ?? '')}
                    onChange={(range) => setValues((v) => ({ ...v, [p.name]: range }))}
                  />
                ) : isJsonParam(p) ? (
                  <textarea
                    className="w-full h-28 px-2 py-1.5 text-sm font-mono border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
                    value={String(value ?? '')}
                    placeholder={p.per_camera ? '{"camera_id": …}' : '[…]'}
                    onChange={(e) => setValues((v) => ({ ...v, [p.name]: e.target.value }))}
                  />
                ) : t === 'bool' ? (
                  <label className="inline-flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={Boolean(value)}
                      onChange={(e) => setValues((v) => ({ ...v, [p.name]: e.target.checked }))}
                    />
                    Enabled
                  </label>
                ) : (
                  <input
                    type={t === 'int' || t === 'float' ? 'number' : 'text'}
                    step={t === 'float' ? 'any' : undefined}
                    className="w-full px-2 py-1.5 text-sm border border-[var(--border)] bg-[var(--bg-2)] text-[var(--text)]"
                    value={String(value ?? '')}
                    onChange={(e) => setValues((v) => ({ ...v, [p.name]: e.target.value }))}
                  />
                )}
              </div>
  )
}
