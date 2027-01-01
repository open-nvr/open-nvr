/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Sites: cameras at other locations, relayed to this server by a small agent
 * at each site (issue #925, cloud ingest). The agent dials out over 443, so
 * the site needs no port forwarded; it is enrolled once with a one-time code.
 */

import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { toDataURL } from 'qrcode'
import { AlertTriangle, Check, CheckCircle2, Copy, Gauge, Globe, KeyRound, Link2, Loader2, Plus, RefreshCw, Settings, Share2, ShieldAlert, Stethoscope, Trash2, Unplug, Video, XCircle } from 'lucide-react'
import { rich, useDateFormat, useTranslation } from '../i18n'
import { useConfirm } from '../components/ui/ConfirmDialog'
import { useSnackbar } from '../components/Snackbar'
import { usePermissions } from '../hooks/usePermissions'
import { extractApiError } from '../lib/apiError'
import { queryClient } from '../lib/queries'
import { Badge, Button, EmptyState } from '../components/ui'
import { Field, Input, Select } from '../components/ui/form'
import { PageTitleBar } from '../components/ui/layout'
import { Modal } from '../components/Modal'
import { SegmentedControl } from '../components/ui/SegmentedControl'
import {
  AGENT_DOWNLOADS, cameraRelayState, siteService, siteStatus, siteUplinkKbps, suggestedRtspUrl,
  type DiscoveredDevice, type EnrolCode, type SetupLink, type Site,
} from '../services/siteService'
import { AddCamerasDialog } from './SiteAddCameras'
import { ProFeaturePanel } from '../components/ProFeaturePanel'
import { FeatureLicenceStrip } from '../components/FeatureLicenceStrip'
import { featureService } from '../services/featureService'

const SITES_KEY = ['sites']

function CopyBox({ text, label }: { text: string; label: string }) {
  const [done, setDone] = useState(false)
  return (
    <div className="flex items-start gap-2">
      <code className="flex-1 break-all text-xs bg-[var(--bg)] border border-[var(--border)] px-2 py-1.5 font-mono">{text}</code>
      <Button
        size="sm"
        variant="outline"
        title={label}
        onClick={() => {
          void navigator.clipboard?.writeText(text).then(() => {
            setDone(true)
            window.setTimeout(() => setDone(false), 1500)
          })
        }}
      >
        {done ? <Check size={14} /> : <Copy size={14} />}
      </Button>
    </div>
  )
}

const LINK_HOURS = [
  { value: 1, labelKey: 'sites.linkHours.1' },
  { value: 24, labelKey: 'sites.linkHours.24' },
  { value: 72, labelKey: 'sites.linkHours.72' },
  { value: 168, labelKey: 'sites.linkHours.168' },
]

/** What the agent reports for a camera's relay, as a translation key. */
const RELAY_STATE_KEYS: Record<string, string> = {
  starting: 'sites.relay.starting',
  live: 'sites.relay.live',
  error: 'sites.relay.error',
  waiting: 'sites.relay.waiting',
  uplink_cap: 'sites.relay.uplinkCap',
  unknown: 'sites.relay.unknown',
}

/** The setup link: one link for the person at the site, instead of a code and
 *  a fingerprint (services/site_setup.py). Made when the dialog opens. */
function SetupLinkPanel({ site }: { site: Site }) {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const { showError } = useSnackbar()
  const { data: status } = useQuery({ queryKey: ['site-setup-status'], queryFn: () => siteService.setupStatus() })
  const [hours, setHours] = useState(72)
  const [link, setLink] = useState<SetupLink | null>(null)
  const [qr, setQr] = useState<string>('')
  const made = useRef<string | null>(null)
  const started = useRef(false)

  const make = async (h: number) => {
    try {
      const fresh = await siteService.newSetupLink(site.id, h)
      // One usable link at a time from this dialog: the previous one goes.
      if (made.current) await siteService.revokeSetupLink(site.id, made.current).catch(() => {})
      made.current = fresh.token_id
      setLink(fresh)
      void queryClient.invalidateQueries({ queryKey: ['site-setup-links', site.id] })
    } catch (e) {
      showError(extractApiError(e, t('sites.setupLinkFailed')))
    }
  }
  useEffect(() => {
    // Once per dialog (React may run this effect twice in development).
    if (status?.ready && !started.current) {
      started.current = true
      void make(hours)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status?.ready])
  useEffect(() => {
    if (link?.url) void toDataURL(link.url, { margin: 1, width: 180 }).then(setQr).catch(() => setQr(''))
  }, [link?.url])

  if (!status) return null
  if (!status.ready && status.reason === 'agents_use_another_address') {
    return (
      <p className="text-[var(--text-dim)]">
        <Link2 size={13} className="inline mr-1" />
        {status.detail}
      </p>
    )
  }
  if (!status.ready) {
    return (
      <p className="text-[var(--text-dim)]">
        <Link2 size={13} className="inline mr-1" />
        {t('sites.setupLinkNeedsCert', { detail: status.detail ?? '' })}
      </p>
    )
  }
  if (!link?.url) return <p className="text-[var(--text-dim)]">{t('sites.makingSetupLink')}</p>
  const share = typeof navigator.share === 'function'
  return (
    <div className="space-y-2 border border-[var(--border)] p-3 bg-[var(--panel-2)]">
      <p className="font-medium">{t('sites.sendLink')}</p>
      <p className="text-[var(--text-dim)]">
        {t('sites.sendLinkHint')}
      </p>
      <CopyBox text={link.url} label={t('sites.copySetupLink')} />
      <div className="flex flex-wrap items-center gap-3">
        {qr && <img src={qr} alt={t('sites.setupLinkQr')} width={120} height={120} />}
        <div className="space-y-2">
          {share && (
            <Button size="sm" variant="outline"
              onClick={() => { void navigator.share({ title: t('sites.shareTitle', { name: site.name }), url: link.url }).catch(() => {}) }}>
              <Share2 size={14} /> {t('sites.share')}
            </Button>
          )}
          <div className="flex items-center gap-2 text-xs">
            <span>{t('sites.validFor')}</span>
            <Select value={String(hours)} onChange={(e) => { const h = Number(e.target.value); setHours(h); void make(h) }}
              aria-label={t('sites.validForLabel')}>
              {LINK_HOURS.map((o) => <option key={o.value} value={o.value}>{t(o.labelKey)}</option>)}
            </Select>
          </div>
          <p className="text-xs text-[var(--text-dim)]">
            {t('sites.linkWorksOnce', { until: fmt.dateTime(link.expires_at) })}
          </p>
        </div>
      </div>
    </div>
  )
}

/** Setup links of a site: who used one, and the ones still open. */
function SetupLinks({ site }: { site: Site }) {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const { showError } = useSnackbar()
  const { data: links = [] } = useQuery({
    queryKey: ['site-setup-links', site.id],
    queryFn: () => siteService.setupLinks(site.id),
    refetchInterval: 15000,
  })
  const shown = links.filter((l) => l.state === 'active' || l.state === 'used').slice(0, 4)
  if (shown.length === 0) return null
  return (
    <ul className="text-xs text-[var(--text-dim)] space-y-1">
      {shown.map((l) => (
        <li key={l.token_id} className="flex items-center gap-2">
          <Link2 size={12} />
          {l.state === 'used' ? (
            <span>{t(l.used_hostname
              ? (l.used_ip ? 'sites.linkUsedByFrom' : 'sites.linkUsedBy')
              : (l.used_ip ? 'sites.linkUsedFrom' : 'sites.linkUsed'),
              { at: l.used_at ? fmt.dateTime(l.used_at) : '', host: l.used_hostname ?? '', ip: l.used_ip ?? '' })}</span>
          ) : (
            <>
              <span>{t('sites.linkOpenUntil', { until: fmt.dateTime(l.expires_at) })}</span>
              <Button size="sm" variant="ghost" title={t('sites.revokeLinkHint')}
                onClick={async () => {
                  try {
                    await siteService.revokeSetupLink(site.id, l.token_id)
                    void queryClient.invalidateQueries({ queryKey: ['site-setup-links', site.id] })
                  } catch (e) { showError(extractApiError(e, t('sites.revokeLinkFailed'))) }
                }}>
                {t('common.revoke')}
              </Button>
            </>
          )}
        </li>
      ))}
    </ul>
  )
}

/** "0.1.12+c4a1da7ad71e…" (a build's full commit) → "0.1.12+c4a1da7a". */
function shortVersion(v: string | null | undefined): string {
  return (v ?? '').replace(/\+([0-9a-f]{8})[0-9a-f]{8,}$/, '+$1')
}

function EnrolDialog({ site, code, onClose }: { site: Site; code: EnrolCode; onClose: () => void }) {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const expires = new Date(code.enrol_expires_at)
  const setups = code.setup ?? []
  const [os, setOs] = useState<string>(() =>
    /windows/i.test(navigator.userAgent) ? 'windows' : 'linux')
  const setup = setups.find((s) => s.os === os) ?? setups[0]
  // Same origin as this page: the SPA is served by the server it talks to.
  const base = '/api/v1/site-agent/download/'
  return (
    <Modal open title={t('sites.enrolTitle', { name: site.name })} onClose={onClose}>
      <div className="space-y-3 text-sm">
        <SetupLinkPanel site={site} />
        <p className="font-medium">{t('sites.orWithCode')}</p>
        <p>
          {t('sites.onSiteComputer')}
        </p>
        {setup ? (
          <>
            <SegmentedControl
              label={t('sites.siteOs')}
              options={setups.map((s) => ({ value: s.os, label: s.label }))}
              value={setup.os}
              onChange={setOs}
            />
            <p className="font-medium">{t('sites.step1Download')}</p>
            <CopyBox text={setup.download} label={t('sites.copyDownloadCommand')} />
            <p className="font-medium">{t('sites.step2Connect')}</p>
            <CopyBox text={setup.enrol} label={t('sites.copyConnectCommand')} />
            <p className="font-medium">{setup.os === 'linux' ? t('sites.step3Linux')
              : setup.os === 'windows' ? t('sites.step3Windows')
              : t('sites.step3Start')}</p>
            <CopyBox text={setup.run} label={t('sites.copyStartCommand')} />
          </>
        ) : (
          <CopyBox text={code.enrol_command} label={t('sites.copyConnectCommand')} />
        )}
        <p className="text-[var(--text-dim)]">
          {rich(t('sites.codeWorksOnce', { code: code.enrol_code, until: fmt.time(expires), port: code.agent_port ?? 443 }),
            { b: (c) => <b>{c}</b> })}
        </p>
        <p className="text-[var(--text-dim)]">
          {rich(t('sites.orDownloadHere'), {
            links: () => AGENT_DOWNLOADS.map((d, i) => (
              <span key={d.platform}>
                {i > 0 && ' · '}
                <a className="underline" href={base + d.platform} download>{d.label}</a>
              </span>
            )),
          })}
        </p>
        {site.server_pin && (
          <p className="text-[var(--text-dim)]">
            {rich(t('sites.pinHint', { pin: site.server_pin.slice(0, 18) }), { code: (c) => <code>{c}</code> })}
          </p>
        )}
      </div>
    </Modal>
  )
}

function AddCameraDialog({ site, device, onClose }: { site: Site; device: DiscoveredDevice | null; onClose: () => void }) {
  const { showSuccess, showError } = useSnackbar()
  const { t } = useTranslation()
  const [name, setName] = useState(device?.name || '')
  const [mainUrl, setMainUrl] = useState(device ? suggestedRtspUrl(device) : 'rtsp://')
  const [subUrl, setSubUrl] = useState('')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [controlHost, setControlHost] = useState(device?.ip || '')
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    setBusy(true)
    try {
      await siteService.addCamera(site.id, name.trim(), {
        main_url: mainUrl.trim(),
        sub_url: subUrl.trim() || null,
        username: username.trim() || null,
        password: password || null,
        control_host: controlHost.trim() || null,
      })
      showSuccess(t('sites.cameraAdded', { name }))
      void queryClient.invalidateQueries({ queryKey: SITES_KEY })
      void queryClient.invalidateQueries({ queryKey: ['cameras'] })
      onClose()
    } catch (e) {
      showError(extractApiError(e, t('sites.addCameraFailed')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open
      title={t('sites.addCameraTitle', { name: site.name })}
      onClose={onClose}
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={onClose}>{t('common.cancel')}</Button>
          <Button variant="primary" disabled={busy || !name.trim() || mainUrl.trim().length < 10} onClick={submit}>{t('sites.addCamera')}</Button>
        </div>
      }
    >
      <div className="space-y-3">
        {device && (
          <p className="text-xs text-[var(--text-dim)]">
            {t('sites.foundByAgent', { address: `${device.ip}${device.hardware ? ` (${device.hardware})` : ''}` })}
          </p>
        )}
        <Field label={t('common.name')} required>
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder={t('sites.namePlaceholder')} />
        </Field>
        <Field label={t('sites.mainUrl')} hint={t('sites.mainUrlHint')} required>
          <Input value={mainUrl} onChange={(e) => setMainUrl(e.target.value)} placeholder="rtsp://192.168.1.64:554/Streaming/Channels/101" />
        </Field>
        <Field label={t('sites.subUrl')} hint={t('sites.subUrlHint')}>
          <Input value={subUrl} onChange={(e) => setSubUrl(e.target.value)} placeholder="rtsp://192.168.1.64:554/Streaming/Channels/102" />
        </Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label={t('sites.cameraUser')}>
            <Input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />
          </Field>
          <Field label={t('sites.cameraPasswordField')} hint={t('sites.cameraPasswordHint')}>
            <Input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
          </Field>
        </div>
        <Field label={t('sites.controlHost')} hint={t('sites.controlHostHint')}>
          <Input value={controlHost} onChange={(e) => setControlHost(e.target.value)} placeholder="192.168.1.64" />
        </Field>
      </div>
    </Modal>
  )
}

function UplinkDialog({ site, onClose }: { site: Site; onClose: () => void }) {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [policy, setPolicy] = useState<'always' | 'sub_only'>(site.live_policy === 'sub_only' ? 'sub_only' : 'always')
  const [cap, setCap] = useState(site.uplink_cap_kbps ? String(site.uplink_cap_kbps) : '')
  const noSub = site.cameras.filter((c) => !c.sub_url).length
  const test = site.uplink_test
  const testUplink = async () => {
    try {
      await siteService.uplinkTest(site.id)
      void queryClient.invalidateQueries({ queryKey: SITES_KEY })
    } catch (e) {
      showError(extractApiError(e, t('sites.uplinkTestFailed')))
    }
  }
  const save = async () => {
    try {
      await siteService.update(site.id, { live_policy: policy, uplink_cap_kbps: cap.trim() ? Number(cap) : null })
      showSuccess(t('sites.uplinkSaved'))
      void queryClient.invalidateQueries({ queryKey: SITES_KEY })
      onClose()
    } catch (e) {
      showError(extractApiError(e, t('sites.saveFailed')))
    }
  }
  return (
    <Modal open title={t('sites.uplinkTitle', { name: site.name })} onClose={onClose}
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={onClose}>{t('common.cancel')}</Button>
          <Button variant="primary" disabled={!!cap.trim() && !(Number(cap) >= 0)} onClick={save}>{t('common.save')}</Button>
        </div>
      }>
      <div className="space-y-3 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <span>
            {test?.pending ? t('sites.freeUploadTesting') : test?.kbps != null
              ? rich(t('sites.freeUploadValue', { mbit: (test.kbps / 1000).toFixed(1) }), { b: (c) => <b>{c}</b> })
              : t('sites.freeUploadNone')}
            {test?.at && !test.pending ? <span className="text-[var(--text-dim)]"> ({fmt.dateTime(test.at)})</span> : null}
          </span>
          <span className="flex-1" />
          <Button size="sm" variant="outline" disabled={!site.online || !!test?.pending} onClick={testUplink}
            title={t('sites.testUplinkHint')}>
            {t('sites.testUplink')}
          </Button>
        </div>
        <Field label={t('sites.whatSiteSends')} hint={policy === 'sub_only'
          ? `${t('sites.policySubOnlyHint')}${noSub ? ` ${t(noSub === 1 ? 'sites.noSubKeepMain.one' : 'sites.noSubKeepMain.other', { count: noSub })}` : ''}`
          : t('sites.policyAlwaysHint')}>
          <Select value={policy} onChange={(e) => setPolicy(e.target.value as 'always' | 'sub_only')}>
            <option value="always">{t('sites.policyAlways')}</option>
            <option value="sub_only">{t('sites.policySubOnly')}</option>
          </Select>
        </Field>
        <Field label={t('sites.uplinkCap')} hint={t('sites.uplinkCapHint')}>
          <Input inputMode="numeric" value={cap} onChange={(e) => setCap(e.target.value.replace(/[^0-9]/g, ''))} placeholder={t('sites.uplinkCapPlaceholder')} />
        </Field>
      </div>
    </Modal>
  )
}

/** "Run checks": the site's agent tests, from the site, the server, the
 *  video route and each camera, and the answers are shown as they come. */
function ChecksDialog({ siteId, onClose }: { siteId: number; onClose: () => void }) {
  const fmt = useDateFormat()
  const { t } = useTranslation()
  const { data: sites = [] } = useQuery({ queryKey: SITES_KEY, queryFn: siteService.list, refetchInterval: 2000 })
  const site = sites.find((s) => s.id === siteId)
  const checks = site?.checks
  return (
    <Modal open title={t('sites.checksTitle', { name: site?.name ?? '' })} onClose={onClose}
      footer={<div className="flex justify-end"><Button variant="outline" onClick={onClose}>{t('common.close')}</Button></div>}>
      <div className="space-y-2 text-sm">
        {site && !site.online && (!checks || checks.pending || checks.timed_out) ? (
          <p>{t('sites.checksOffline')}</p>
        ) : checks?.timed_out ? (
          <p>{t('sites.checksTimedOut')}</p>
        ) : !checks || checks.pending ? (
          <p className="flex items-center gap-2"><Loader2 size={14} className="animate-spin" /> {t('sites.checksRunning')}</p>
        ) : (
          <>
            <ul className="divide-y divide-[var(--border)] border border-[var(--border)]">
              {checks.items.map((it, i) => (
                <li key={i} className="flex items-start gap-2 px-2 py-1.5">
                  {it.ok ? <CheckCircle2 size={15} className="text-[var(--ok)] mt-0.5" /> : <XCircle size={15} className="text-[var(--danger)] mt-0.5" />}
                  <div className="flex-1">
                    <div className="font-medium">{it.name}</div>
                    {it.detail && <div className="text-xs text-[var(--text-dim)] break-all">{it.detail}</div>}
                  </div>
                  {it.ms != null && <span className="text-xs text-[var(--text-dim)]">{t('sites.ms', { ms: it.ms })}</span>}
                </li>
              ))}
            </ul>
            {checks.at && <p className="text-xs text-[var(--text-dim)]">{t('sites.checksRunAt', { at: fmt.dateTime(checks.at * 1000) })}</p>}
          </>
        )}
      </div>
    </Modal>
  )
}

/** Per-site switches: its alerts, and its agent's self-update. */
function SiteSettingsDialog({ site, onClose }: { site: Site; onClose: () => void }) {
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [offline, setOffline] = useState(site.alert_offline !== false)
  const [down, setDown] = useState(site.alert_camera_down !== false)
  const [updates, setUpdates] = useState(site.agent_updates !== false)
  const save = async () => {
    try {
      await siteService.update(site.id, { alert_offline: offline, alert_camera_down: down, agent_updates: updates })
      showSuccess(t('sites.saved'))
      void queryClient.invalidateQueries({ queryKey: SITES_KEY })
      onClose()
    } catch (e) {
      showError(extractApiError(e, t('sites.saveFailed')))
    }
  }
  const row = (checked: boolean, set: (v: boolean) => void, title: string, hint: string) => (
    <label className="flex items-start gap-2">
      <input type="checkbox" className="mt-1" checked={checked} onChange={(e) => set(e.target.checked)} />
      <span><span className="font-medium">{title}</span><br /><span className="text-xs text-[var(--text-dim)]">{hint}</span></span>
    </label>
  )
  return (
    <Modal open title={t('sites.settingsTitle', { name: site.name })} onClose={onClose}
      footer={<div className="flex justify-end gap-2"><Button variant="outline" onClick={onClose}>{t('common.cancel')}</Button><Button variant="primary" onClick={save}>{t('common.save')}</Button></div>}>
      <div className="space-y-3 text-sm">
        {row(offline, setOffline, t('sites.alertOffline'), t('sites.alertOfflineHint'))}
        {row(down, setDown, t('sites.alertCameraDown'), t('sites.alertCameraDownHint'))}
        {row(updates, setUpdates, t('sites.agentUpdates'), t('sites.agentUpdatesHint'))}
      </div>
    </Modal>
  )
}

/** A new user/password for the site's cameras, after it was changed on them. */
function CameraPasswordDialog({ site, onClose }: { site: Site; onClose: () => void }) {
  const { t } = useTranslation()
  const { showSuccess, showError } = useSnackbar()
  const [picked, setPicked] = useState<Record<number, boolean>>(() => Object.fromEntries(site.cameras.map((c) => [c.id, true])))
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const ids = site.cameras.filter((c) => picked[c.id]).map((c) => c.id)
  const save = async () => {
    try {
      const res = await siteService.setCameraCredentials(site.id, {
        camera_ids: ids, username: username.trim() || null, password: password || null,
      })
      showSuccess(t(res.changed.length === 1 ? 'sites.credentialsUpdated.one' : 'sites.credentialsUpdated.other', { count: res.changed.length }))
      void queryClient.invalidateQueries({ queryKey: SITES_KEY })
      onClose()
    } catch (e) {
      showError(extractApiError(e, t('sites.saveFailed')))
    }
  }
  return (
    <Modal open title={t('sites.cameraPasswordTitle', { name: site.name })} onClose={onClose}
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={onClose}>{t('common.cancel')}</Button>
          <Button variant="primary" disabled={ids.length === 0 || (!username.trim() && !password)} onClick={save}>
            {t(ids.length === 1 ? 'sites.saveForCameras.one' : 'sites.saveForCameras.other', { count: ids.length })}
          </Button>
        </div>
      }>
      <div className="space-y-3 text-sm">
        <p className="text-[var(--text-dim)]">
          {t('sites.cameraPasswordIntro')}
        </p>
        <ul className="border border-[var(--border)] divide-y divide-[var(--border)] max-h-48 overflow-auto">
          {site.cameras.map((c) => (
            <li key={c.id} className="flex items-center gap-2 px-2 py-1">
              <input type="checkbox" checked={!!picked[c.id]} aria-label={c.name}
                onChange={(e) => setPicked({ ...picked, [c.id]: e.target.checked })} />
              <span>{c.name}</span>
              <span className="text-xs text-[var(--text-dim)]">{c.lan_host}</span>
            </li>
          ))}
        </ul>
        <div className="grid grid-cols-2 gap-2">
          <Field label={t('sites.userOptional')}><Input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" /></Field>
          <Field label={t('sites.newPassword')}><Input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" /></Field>
        </div>
      </div>
    </Modal>
  )
}

function SiteCard({ site, canManage, onCode, onAddCameras }: {
  site: Site
  canManage: boolean
  onCode: (site: Site, code: EnrolCode) => void
  onAddCameras: (site: Site) => void
}) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const { showSuccess, showError } = useSnackbar()
  const status = siteStatus(site, t)
  const [uplinkOpen, setUplinkOpen] = useState(false)
  const [passwordOpen, setPasswordOpen] = useState(false)
  const [checksOpen, setChecksOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const uplink = siteUplinkKbps(site)
  const refresh = () => queryClient.invalidateQueries({ queryKey: SITES_KEY })

  const act = async (fn: () => Promise<unknown>, ok: string, fail: string) => {
    try {
      await fn()
      showSuccess(ok)
      void refresh()
    } catch (e) {
      showError(extractApiError(e, fail))
    }
  }

  // Opened from the cameras list (/sites#site-<id>): bring this site into
  // view and mark it for a moment.
  const cardRef = useRef<HTMLDivElement>(null)
  const [flash, setFlash] = useState(false)
  useEffect(() => {
    // #site-<id>, or #camera-<id> for the site that camera is at (the
    // cameras list links a provider's camera there).
    const hash = window.location.hash
    const cam = /^#camera-(\d+)$/.exec(hash)
    const mine = hash === `#site-${site.id}` || (!!cam && site.cameras.some((c) => c.id === Number(cam[1])))
    if (!mine) return
    cardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    setFlash(true)
    const timer = setTimeout(() => setFlash(false), 2500)
    return () => clearTimeout(timer)
  }, [site.id])
  return (
    <div id={`site-${site.id}`} ref={cardRef}
      className={`border border-[var(--border)] bg-[var(--panel)] ${flash ? 'ring-2 ring-[var(--accent)]' : ''}`}>
      {site.approval_pending && (
        <div className="flex flex-wrap items-center gap-2 px-3 py-2 border-b border-[var(--border)] bg-[var(--panel-2)] text-sm">
          <ShieldAlert size={15} className="text-[var(--warning,orange)]" />
          <span>
            {rich(t(site.pending_agent?.hostname
              ? (site.pending_agent?.ip ? 'sites.pendingAgentOnFrom' : 'sites.pendingAgentOn')
              : (site.pending_agent?.ip ? 'sites.pendingAgentFrom' : 'sites.pendingAgent'),
              { host: site.pending_agent?.hostname ?? '', ip: site.pending_agent?.ip ?? '' }), { b: (c) => <b>{c}</b> })}
          </span>
          <span className="flex-1" />
          {canManage && (
            <>
              <Button size="sm" variant="primary"
                onClick={() => act(() => siteService.approveAgent(site.id), t('sites.agentApproved'), t('sites.approveFailed'))}>
                {t('sites.approve')}
              </Button>
              <Button size="sm" variant="danger"
                onClick={async () => {
                  if (!(await confirm({ title: t('sites.revokeConfirmTitle', { name: site.name }), message: t('sites.revokeNewAgentMessage'), confirmLabel: t('common.revoke'), danger: true }))) return
                  await act(() => siteService.revoke(site.id), t('sites.siteRevoked'), t('sites.revokeFailed'))
                }}>
                {t('sites.notMineRevoke')}
              </Button>
            </>
          )}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2 px-3 py-2 border-b border-[var(--border)]">
        <Globe size={15} className="text-[var(--accent)]" />
        <span className="font-semibold">{site.name}</span>
        <Badge variant={status.variant} title={status.hint}>{status.label}</Badge>
        {site.enrolled && site.hostname && (
          <span className="text-xs text-[var(--text-dim)]" title={site.agent_version ?? undefined}>{site.hostname} · {shortVersion(site.agent_version)}</span>
        )}
        {site.online && (
          <span className="text-xs text-[var(--text-dim)]" title={t('sites.uplinkNowHint')}>
            {site.uplink_cap_kbps
              ? t('sites.uplinkRateCap', { kbps: Math.round(uplink), cap: site.uplink_cap_kbps })
              : t('sites.uplinkRate', { kbps: Math.round(uplink) })}
            {site.live_policy === 'sub_only' ? ` · ${t('sites.subStreamsOnly')}` : ''}
          </span>
        )}
        <span className="flex-1" />
        {canManage && (
          <>
            <Button size="sm" variant="outline" title={t('sites.setUpAgentHint')}
              onClick={async () => {
                try { onCode(site, await siteService.newCode(site.id)); void refresh() }
                catch (e) { showError(extractApiError(e, t('sites.newCodeFailed'))) }
              }}>
              <KeyRound size={14} /> {t('sites.setUpAgent')}
            </Button>
            <Button size="sm" variant="outline" disabled={!site.enrolled}
              title={t('sites.addCamerasHint')}
              onClick={() => onAddCameras(site)}>
              <Plus size={14} /> {t('sites.addCameras')}
            </Button>
            <Button size="sm" variant="outline" title={t('sites.uplinkHint')} onClick={() => setUplinkOpen(true)}>
              <Gauge size={14} /> {t('sites.uplink')}
            </Button>
            {site.enrolled && (
              <Button size="sm" variant="outline" disabled={!site.online}
                title={t('sites.runChecksHint')}
                onClick={async () => {
                  try { await siteService.runChecks(site.id); setChecksOpen(true); void refresh() }
                  catch (e) { showError(extractApiError(e, t('sites.runChecksFailed'))) }
                }}>
                <Stethoscope size={14} /> {t('sites.runChecks')}
              </Button>
            )}
            <Button size="sm" variant="ghost" title={t('sites.settingsHint')} onClick={() => setSettingsOpen(true)}>
              <Settings size={14} />
            </Button>
            {site.cameras.length > 0 && (
              <Button size="sm" variant="outline" title={t('sites.cameraPasswordButtonHint')} onClick={() => setPasswordOpen(true)}>
                <KeyRound size={14} /> {t('sites.cameraPassword')}
              </Button>
            )}
            {site.enrolled && (
              <Button size="sm" variant="danger" title={t('sites.revokeHint')}
                onClick={async () => {
                  if (!(await confirm({ title: t('sites.revokeConfirmTitle', { name: site.name }), message: t('sites.revokeMessage'), confirmLabel: t('common.revoke'), danger: true }))) return
                  await act(() => siteService.revoke(site.id), t('sites.siteRevoked'), t('sites.revokeFailed'))
                }}>
                <Unplug size={14} /> {t('common.revoke')}
              </Button>
            )}
            {site.cameras.length === 0 && (
              <Button size="sm" variant="ghost" title={t('sites.deleteSite')}
                onClick={async () => {
                  if (!(await confirm({ title: t('sites.deleteConfirmTitle', { name: site.name }), message: t('sites.deleteMessage'), confirmLabel: t('common.delete'), danger: true }))) return
                  await act(() => siteService.remove(site.id), t('sites.siteDeleted'), t('sites.deleteFailed'))
                }}>
                <Trash2 size={14} />
              </Button>
            )}
          </>
        )}
      </div>

      {uplinkOpen && <UplinkDialog site={site} onClose={() => setUplinkOpen(false)} />}
      {passwordOpen && <CameraPasswordDialog site={site} onClose={() => setPasswordOpen(false)} />}
      {checksOpen && <ChecksDialog siteId={site.id} onClose={() => setChecksOpen(false)} />}
      {settingsOpen && <SiteSettingsDialog site={site} onClose={() => setSettingsOpen(false)} />}
      {(site.health?.problems?.length ?? 0) > 0 && (
        <ul className="px-3 py-1.5 border-b border-[var(--border)] text-sm space-y-0.5">
          {site.health!.problems.map((p) => (
            <li key={p.code} className="flex items-start gap-2 text-[var(--warn)]">
              <AlertTriangle size={14} className="mt-0.5 shrink-0" /> {p.text}
            </li>
          ))}
        </ul>
      )}
      <div className="px-3 py-2 space-y-2 text-sm">
        {canManage && <SetupLinks site={site} />}
        {site.cameras.length === 0 ? (
          <p className="text-[var(--text-dim)]">{t('sites.noCameras')}</p>
        ) : (
          <ul className="divide-y divide-[var(--border)]">
            {site.cameras.map((c) => {
              const st = cameraRelayState(site, c.id)
              const variant = st?.state === 'live' ? 'success' : st?.state === 'error' ? 'destructive' : st?.state === 'uplink_cap' ? 'warning' : 'neutral'
              const label = st ? (RELAY_STATE_KEYS[st.state] ? t(RELAY_STATE_KEYS[st.state]) : st.state) : (site.online ? t('sites.relay.waiting') : '—')
              return (
                <li key={c.id} className="flex items-center gap-2 py-1.5">
                  <Video size={14} className="text-[var(--text-dim)]" />
                  <span className="font-medium">{c.name}</span>
                  <span className="text-xs text-[var(--text-dim)]">{c.lan_host}</span>
                  <Badge variant={variant} title={[st?.detail, st?.relay === 'ffmpeg' ? t('sites.relayedByFfmpeg') : null].filter(Boolean).join(' · ') || undefined}>{label}</Badge>
                  {st?.problem && st.state !== 'live' && <span className="text-xs text-[var(--warn)]">{st.problem.text}</span>}
                  {st?.relay === 'ffmpeg' && <span className="text-xs text-[var(--text-dim)]">{t('sites.viaFfmpeg')}</span>}
                  {st?.kbps ? <span className="text-xs text-[var(--text-dim)]">{t('sites.kbps', { kbps: Math.round(st.kbps) })}</span> : null}
                  <span className="flex-1" />
                  {canManage && (
                    <Button size="sm" variant="ghost" title={t('sites.unlinkHint')}
                      onClick={async () => {
                        if (!(await confirm({ title: t('sites.unlinkConfirmTitle', { name: c.name }), message: t('sites.unlinkMessage'), confirmLabel: t('sites.unlink') }))) return
                        await act(() => siteService.unlink(site.id, c.id), t('sites.cameraUnlinked'), t('sites.unlinkFailed'))
                      }}>
                      <Unplug size={14} />
                    </Button>
                  )}
                </li>
              )
            })}
          </ul>
        )}
        {(site.found?.length ?? site.discovered.length) > 0 && (
          <div className="flex items-center gap-2">
            <span className="text-xs text-[var(--text-dim)]">
              {t('sites.foundNotAdded', { count: site.found?.length ?? site.discovered.length })}
            </span>
            {canManage && (
              <Button size="sm" variant="outline" onClick={() => onAddCameras(site)}>
                <Plus size={13} /> {t('sites.addThem')}
              </Button>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

/** The Sites page, or what it takes to use it: Sites is provided by a
 *  separately installed plugin (server: services/pro_features.py). */
export function Sites() {
  const { data: features, isLoading, refetch } = useQuery({
    queryKey: ['features'], queryFn: featureService.list, staleTime: 30_000,
  })
  const view = features?.find((f) => f.feature === 'sites')
  if (isLoading) return null
  const changed = () => { void refetch(); void queryClient.invalidateQueries({ queryKey: SITES_KEY }) }
  if (view && view.state !== 'ready') {
    return <ProFeaturePanel view={view} onChanged={changed} />
  }
  return (
    <div className="space-y-3">
      {view && <FeatureLicenceStrip view={view} onChanged={changed} />}
      <SitesPage />
    </div>
  )
}

function SitesPage() {
  const { t } = useTranslation()
  const { showError } = useSnackbar()
  const { hasPermission } = usePermissions()
  const canManage = hasPermission('cameras.manage')
  const { data: sites = [], isLoading, refetch, isFetching } = useQuery({
    queryKey: SITES_KEY,
    queryFn: siteService.list,
    refetchInterval: 5000,
  })
  const [creating, setCreating] = useState(false)
  const [newName, setNewName] = useState('')
  const [enrol, setEnrol] = useState<{ site: Site; code: EnrolCode } | null>(null)
  const [adding, setAdding] = useState<{ site: Site; device: DiscoveredDevice | null } | null>(null)
  const [bulk, setBulk] = useState<Site | null>(null)

  const create = async () => {
    try {
      const made = await siteService.create(newName.trim())
      setCreating(false)
      setNewName('')
      setEnrol({ site: made, code: made })
      void queryClient.invalidateQueries({ queryKey: SITES_KEY })
    } catch (e) {
      showError(extractApiError(e, t('sites.createFailed')))
    }
  }

  return (
    <div className="space-y-3">
      <div className="border border-[var(--border)] bg-[var(--panel-2)]">
        <PageTitleBar
          icon={<Globe size={16} />}
          title={t('nav.sites')}
          description={t('sites.description')}
          actions={
            <>
              <Button size="sm" variant="ghost" onClick={() => refetch()} title={t('common.refresh')} disabled={isFetching}>
                <RefreshCw size={14} />
              </Button>
              {canManage && (
                <Button size="sm" variant="primary" onClick={() => setCreating(true)}>
                  <Plus size={14} /> {t('sites.addSite')}
                </Button>
              )}
            </>
          }
        />
      </div>

      {!isLoading && sites.length === 0 ? (
        <EmptyState
          icon={<Globe size={28} />}
          title={t('sites.emptyTitle')}
          description={t('sites.emptyDescription')}
          action={canManage ? <Button variant="primary" onClick={() => setCreating(true)}><Plus size={14} /> {t('sites.addSite')}</Button> : undefined}
        />
      ) : (
        <div className="space-y-3">
          {sites.map((s) => (
            <SiteCard key={s.id} site={s} canManage={canManage}
              onCode={(site, code) => setEnrol({ site, code })}
              onAddCameras={(site) => setBulk(site)} />
          ))}
        </div>
      )}

      {creating && (
        <Modal open title={t('sites.addSiteTitle')} onClose={() => setCreating(false)}
          footer={
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={() => setCreating(false)}>{t('common.cancel')}</Button>
              <Button variant="primary" disabled={!newName.trim()} onClick={create}>{t('sites.createAndGetLink')}</Button>
            </div>
          }>
          <Field label={t('sites.siteName')} required>
            <Input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder={t('sites.siteNamePlaceholder')} autoFocus
              onKeyDown={(e) => { if (e.key === 'Enter' && newName.trim()) void create() }} />
          </Field>
        </Modal>
      )}
      {enrol && <EnrolDialog site={enrol.site} code={enrol.code} onClose={() => setEnrol(null)} />}
      {adding && <AddCameraDialog site={adding.site} device={adding.device} onClose={() => setAdding(null)} />}
      {bulk && (
        <AddCamerasDialog siteId={bulk.id} onClose={() => setBulk(null)}
          onAddByUrl={() => { const s = bulk; setBulk(null); setAdding({ site: s, device: null }) }} />
      )}
    </div>
  )
}
