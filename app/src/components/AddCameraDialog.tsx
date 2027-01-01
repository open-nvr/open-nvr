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

import { useEffect, useRef, useState } from 'react'
import { usePermissions } from '../hooks/usePermissions'
import { apiService } from '../lib/apiService'
import { duplicateCameraNames, isDuplicateCameraError } from '../services/cameraService'
import { QrScanner } from './QrScanner'
import { parseCameraQr } from '../lib/cameraQr'
import { syncCameraIdentity } from '../lib/cameraIdentity'
import type { IdentityField } from '../lib/cameraIdentity'
import { Modal } from './Modal'
import { Badge, Button, EmptyState } from './ui'
import { Checkbox, Field, Input } from './ui/form'
import { Tabs } from './ui/Tabs'
import { Camera, ChevronDown, CheckCircle, Loader2, Monitor, Plus, RefreshCw, Search, SearchX, Server, Video, X } from 'lucide-react'
import { WebcamAddPanel } from './WebcamAddPanel'
import { JobView, type Job } from './cameras/CameraImportExport'
import { rich, useTranslation } from '../i18n'
import type { Translate } from '../locales/types'
import { extractApiError } from '../lib/apiError'
import {
  bulkRowsForChannels,
  channelAddable,
  channelCameraName,
  channelSizeLabel,
  defaultChannelSelection,
  firstCreatedCameraId,
  isMultiChannel,
  type OnvifChannel,
} from '../lib/onvifChannels'

type DiscoveredCamera = {
  ip: string
  scheme?: string
  service_urls?: string[]
  /** From the camera's own WS-Discovery answer (host agent), when it gave one. */
  name?: string | null
  hardware?: string | null
}

function isValidIpv4Address(value: string): boolean {
  const octets = value.split('.')
  return octets.length === 4 && octets.every((octet) =>
    /^(0|[1-9]\d{0,2})$/.test(octet) && Number(octet) <= 255,
  )
}

function isValidIpv6Address(value: string): boolean {
  if (value.includes(':::')) return false
  const compressed = value.includes('::')
  if (compressed && value.indexOf('::') !== value.lastIndexOf('::')) return false

  const groups = value.split('::').flatMap((part) => part ? part.split(':') : [])
  let groupCount = 0
  for (const [index, group] of groups.entries()) {
    if (group.includes('.')) {
      if (index !== groups.length - 1 || !value.endsWith(group) || !isValidIpv4Address(group)) return false
      groupCount += 2
    } else if (/^[\da-f]{1,4}$/i.test(group)) {
      groupCount += 1
    } else {
      return false
    }
  }

  return compressed ? groupCount < 8 : groupCount === 8
}

function isValidCameraIpAddress(value: string): boolean {
  const [address, zone, ...extraZones] = value.trim().split('%')
  if (extraZones.length > 0 || (zone !== undefined && !/^[\w.-]+$/.test(zone))) return false
  if (address.includes(':')) return isValidIpv6Address(address)
  return zone === undefined && isValidIpv4Address(address)
}

function isValidCameraName(value: string): boolean {
  return /[\p{L}\p{N}]/u.test(value.trim())
}

function ipKey(ip: unknown): number {
  if (typeof ip !== 'string') return Number.MAX_SAFE_INTEGER
  const p = ip.split('.')
  if (p.length !== 4) return Number.MAX_SAFE_INTEGER
  const n = p.map((s) => (/^\d{1,3}$/.test(s) ? Number(s) : -1))
  return n.every((v) => v >= 0 && v <= 255) ? ((n[0] * 256 + n[1]) * 256 + n[2]) * 256 + n[3] : Number.MAX_SAFE_INTEGER
}

// Results arrive from two places (the multicast probe within seconds, the
// subnet sweep later): merge by address and keep the list in address order
// so it does not reshuffle as the sweep lands. The probe's row contributes
// the name and model the camera announced; the sweep's row contributes the
// service URL and port it MEASURED, which beat the probe's guess of
// http://ip:80 — the first cut let the guess win and Connect went to the
// wrong port on a camera the sweep alone would have connected.
function mergeCameras(prev: DiscoveredCamera[], next: DiscoveredCamera[], from: 'probe' | 'sweep'): DiscoveredCamera[] {
  const by = new Map(prev.filter((c) => typeof c.ip === 'string').map((c) => [c.ip, c]))
  for (const c of next) {
    if (typeof c.ip !== 'string') continue
    const old = by.get(c.ip)
    if (!old) { by.set(c.ip, c); continue }
    const measured = from === 'sweep' ? c : old
    const announced = from === 'sweep' ? old : c
    by.set(c.ip, {
      ...announced, ...measured,
      name: announced.name ?? measured.name ?? null,
      hardware: announced.hardware ?? measured.hardware ?? null,
    })
  }
  return [...by.values()].sort((a, b) => ipKey(a.ip) - ipKey(b.ip))
}

// The device's ONVIF port lives inside its service URL. The server sends
// {ip, scheme, service_urls}; both the subtitle and the connect call need
// the real port (connect used to hardcode 80, breaking non-80 devices).
function devicePort(cam: DiscoveredCamera): number {
  const scheme = cam.scheme || 'http'
  try {
    const u = new URL(cam.service_urls?.[0] || '')
    return Number(u.port) || (u.protocol === 'https:' ? 443 : 80)
  } catch {
    return scheme === 'https' ? 443 : 80
  }
}

// "http · port 80" style subtitle for a discovered device.
function deviceSubtitle(cam: DiscoveredCamera): string {
  return `${cam.scheme || 'http'} · port ${devicePort(cam)}`
}

// IPv4 address → its /24, e.g. "192.168.0.106" → "192.168.0.0/24".
function subnet24(ip: string): string | null {
  const m = ip.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.\d{1,3}$/)
  return m ? `${m[1]}.${m[2]}.${m[3]}.0/24` : null
}

// The /connect 403 for an IP outside the configured Camera LAN. The other
// /connect 403 ("non-internal address") deliberately doesn't match — that
// one isn't fixable from here.
/**
 * A server detail an operator can read, or ''. A camera's raw SOAP fault
 * ("GetProfiles failed: <?xml … ter:NotAuthorized …") is reduced to its
 * fault code; nothing with markup reaches the red box.
 */
const humanServerDetail = (detail: string, t: Translate): string => {
  if (!detail) return ''
  if (!detail.includes('<')) return detail.length <= 400 ? detail : detail.slice(0, 397) + '…'
  const code = detail.match(/ter:([A-Za-z]+)/)?.[1] || detail.match(/wsse:([A-Za-z]+)/)?.[1]
  const prefix = detail.split('<')[0].replace(/[:\s]+$/, '')
  if (code === 'NotAuthorized' || code === 'FailedAuthentication') {
    return t('addCameraDialog.onvifAuthRejected')
  }
  return `${prefix || t('addCameraDialog.cameraError')}${code ? ` (${code})` : ''}.`
}

function parseLanBlock(e: any): { configured: string[] } | null {
  if (e?.status !== 403) return null
  const detail = typeof e?.data?.detail === 'string' ? e.data.detail : e?.message || ''
  const m = detail.match(/outside the configured Camera LAN subnet\(s\) \((.+)\)\./)
  if (!m) return null
  return { configured: m[1].split(',').map((s: string) => s.trim()).filter(Boolean) }
}

export function AddCameraDialog({
  onClose,
  onCameraAdded,
  onCameraSelected,
  existingCameras = [],
  title = 'Add Camera to Tile', // i18n-ignore: sentinel, replaced by cameraDialog.title below
}: {
  onClose: () => void
  onCameraAdded: (cameraId?: number) => void
  onCameraSelected?: (cameraId: number) => void
  existingCameras?: Array<{id: number, name: string}>
  title?: string
}) {
  const { t } = useTranslation()
  const localizedTitle = title === 'Add Camera to Tile' ? t('cameraDialog.title') : title // i18n-ignore
  // The host commands in the "network not listed" hints, and the refresh icon.
  const refreshNetParts = {
    sh: () => <code className="font-mono">{'start.sh refresh-net'}</code>, // i18n-ignore
    ps: () => <code className="font-mono">{'start.ps1 refresh-net'}</code>, // i18n-ignore
    icon: () => <RefreshCw size={9} className="inline align-baseline" />,
  }
  // Scanning needs onvif.discover (the server refuses it otherwise): without
  // it the dialog opens on Manual and offers no Discover tab.
  const { hasPermission } = usePermissions()
  const canDiscover = hasPermission('onvif.discover')
  const [mode, setMode] = useState<'discover' | 'select' | 'manual'>(canDiscover ? 'discover' : 'manual')
  // Manual has two kinds of camera: an IP camera (address / RTSP URL) and a
  // webcam (this browser's, or a USB one on the OpenNVR server), which has
  // its own guided flow (WebcamAddPanel) with its own Add and Done.
  // One row of tabs under Manual: an IP camera, or a webcam in this browser
  // or on the OpenNVR server (one level, not a webcam tab with its own sub-tabs).
  const [manualKind, setManualKind] = useState<'ip' | 'browser' | 'server'>('ip')
  // The webcam panel's Add / Done, shown in the footer like every other tab's.
  const [webcamAction, setWebcamAction] = useState<{ label: string; onClick: () => void; disabled: boolean } | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [searchQuery, setSearchQuery] = useState('')

  // ONVIF discovery state. A selected camera keeps its parsed port so the
  // connect call targets the device's real ONVIF port. selectedCamera !== null
  // means we're on the connect step (no separate authStep flag).
  const [discovering, setDiscovering] = useState(false)
  const [discoveredCameras, setDiscoveredCameras] = useState<DiscoveredCamera[]>([])
  const [selectedCamera, setSelectedCamera] = useState<(DiscoveredCamera & {port: number}) | null>(null)

  // Scan range: one persistent toolbar. `configuredCidr` tracks the saved
  // Camera LAN range so the "Save as Camera LAN & scan" row only appears
  // when the input actually moves the boundary.
  const [scanInfo, setScanInfo] = useState<{cidrs: string[], source: string} | null>(null)
  // All of the host's detected LAN subnets (from /discover/plan, topped up by
  // scan responses) — always offered as one-click scan targets so the
  // operator can sweep a host network without knowing its range.
  const [hostCidrs, setHostCidrs] = useState<string[]>([])
  // The subnet the operator's own browser is on (from the server, which sees
  // the request's source address) — a live scan suggestion that can't go
  // stale, unlike the container's env-derived host hints.
  const [clientCidr, setClientCidr] = useState<string | null>(null)
  // No range configured or detectable (e.g. bridge container without a host
  // IP hint) — prompt for one instead of scanning nothing.
  const [noAutoRange, setNoAutoRange] = useState(false)
  const [rangeInput, setRangeInput] = useState('')
  const [configuredCidr, setConfiguredCidr] = useState<string | null>(null)
  // Scan-range combobox: the detected host networks live in a dropdown on the
  // range input itself, so picking a network and editing a range are the same
  // control instead of a separate button stack.
  const [rangeMenuOpen, setRangeMenuOpen] = useState(false)
  const [planRefreshing, setPlanRefreshing] = useState(false)
  const [savingRange, setSavingRange] = useState(false)
  const rangeBoxRef = useRef<HTMLDivElement | null>(null)
  const rangeInputRef = useRef<HTMLInputElement | null>(null)
  // ip → camera name for cameras already in the DB, so discovery results can
  // carry an "Already added" badge. Best-effort: fetch failure = no badges.
  const [addedByIp, setAddedByIp] = useState<Map<string, string>>(new Map())

  // Authentication step (shown while selectedCamera is set)
  const [credentials, setCredentials] = useState({ username: 'admin', password: '' })
  const [authenticating, setAuthenticating] = useState(false)
  const [profiles, setProfiles] = useState<Array<{token: string, name: string, stream_uri?: string, width?: number, height?: number}>>([])
  const [selectedProfile, setSelectedProfile] = useState<string>('')
  const [rtspUrl, setRtspUrl] = useState('')
  // The device's video channels (one for a camera, one per channel for an
  // NVR). With more than one, the connect step shows a checklist and adds
  // the ticked channels in one go through the import job (bulkJob).
  const [channels, setChannels] = useState<OnvifChannel[]>([])
  const [selectedChannels, setSelectedChannels] = useState<Set<number>>(new Set())
  const [namePrefix, setNamePrefix] = useState('')
  const [bulkJob, setBulkJob] = useState<Job | null>(null)
  // The ONVIF control endpoint /connect resolved, stored on every channel.
  const [controlEndpoint, setControlEndpoint] = useState<{ port?: number; scheme?: string }>({})
  const [scanQr, setScanQr] = useState(false)
  const [deviceInfo, setDeviceInfo] = useState<{
    manufacturer?: string
    model?: string
    firmwareversion?: string
    serialnumber?: string
    hardwareid?: string
  } | null>(null)
  const [cameraName, setCameraName] = useState('')
  // Object detection on the camera(s) this dialog adds (issue #1437). On by
  // default, as before; one box for every path below, so a recorder's
  // channels can all come in without it on a small server.
  const [detectionEnabled, setDetectionEnabled] = useState(true)
  const detectionBox = (
    <Checkbox
      label={t('cameras.detectionEnabled')}
      hint={t('cameraDialog.detectionHint')}
      checked={detectionEnabled}
      onChange={(e) => setDetectionEnabled(e.target.checked)}
      data-testid="add-camera-detection"
    />
  )

  // Manual entry form
  const [form, setForm] = useState({
    name: '',
    ip_address: '',
    port: 554,
    username: '',
    password: '',
    rtsp_url: '',
    substream_url: '',
  })
  const validManualCameraName = isValidCameraName(form.name)
  const validManualCameraIp = isValidCameraIpAddress(form.ip_address)

  // The address, port and credentials are captured here and again inside the
  // RTSP URL. Re-sync on blur so a camera cannot be *created* already
  // self-contradicting. A blank URL stays blank — the server derives it over
  // ONVIF, and fabricating one here would pre-empt a better answer.
  const syncIdentity = (changed: IdentityField) =>
    setForm(f => syncCameraIdentity(f, changed))

  // Duplicate-camera 409: hold the payload so "Add Anyway" can retry with force.
  const [duplicatePrompt, setDuplicatePrompt] = useState<{ payload: any; names: string[] } | null>(null)

  // /connect 403 "outside the configured Camera LAN": offer a one-click
  // append of the camera's /24 to the LAN's scan_subnets, then retry.
  const [lanPrompt, setLanPrompt] = useState<{ ip: string; subnet: string; configured: string[] } | null>(null)
  const [lanPromptBusy, setLanPromptBusy] = useState(false)
  const [lanPromptError, setLanPromptError] = useState<string | null>(null)

  // Shared create path for both the discovered and manual flows: create,
  // retry provisioning if it didn't stick, surface the duplicate confirm.
  const createAndFinish = async (payload: any, force = false) => {
    setLoading(true)
    setError(null)
    try {
      const response = await apiService.createCamera(payload, { force })
      const newCameraId = response?.data?.id

      // The server already auto-provisions on create; only retry from here
      // if that didn't stick (e.g. MediaMTX was briefly unreachable).
      // Unconditionally re-provisioning an already-provisioned camera forces
      // a path replace that can drop the stream it just started.
      if (newCameraId && response?.data?.mediamtx_provisioned !== true) {
        try {
          await apiService.provisionCameraMediaMTX(newCameraId, { enable_recording: true })
        } catch (e) {
          console.warn('Auto-provision failed, camera added but not streaming:', e)
        }
      }

      setDuplicatePrompt(null)
      onCameraAdded(newCameraId)
    } catch (e: any) {
      if (!force && isDuplicateCameraError(e)) {
        setDuplicatePrompt({ payload, names: duplicateCameraNames(e) })
      } else {
        setError(
          (typeof e?.data?.detail === 'string' ? e.data.detail : null) ||
            e?.message ||
            t('addCameraDialog.addFailed')
        )
      }
    } finally {
      setLoading(false)
    }
  }

  // Discover cameras on network via ONVIF. `overrideCidr` scans that range
  // once without touching the saved Camera LAN. Starting a new scan while one
  // is in flight supersedes it: the sequence token makes the old request's
  // completion a no-op, and aborting the HTTP request makes the SERVER stop
  // its sweep too (it single-flights scans and cancels on disconnect), so an
  // operator can re-aim a scan mid-sweep without wedging the next one.
  const scanSeqRef = useRef(0)
  const scanAbortRef = useRef<AbortController | null>(null)
  const [scanStopped, setScanStopped] = useState(false)

  // Stop the running scan: invalidate its sequence token and abort the HTTP
  // request so the connection drops (the server cancels its sweep).
  const cancelScan = () => {
    if (!discovering) return
    scanSeqRef.current++
    scanAbortRef.current?.abort()
    setDiscovering(false)
    setScanStopped(true)
  }

  const handleDiscover = async (overrideCidr?: string) => {
    const seq = ++scanSeqRef.current
    scanAbortRef.current?.abort()
    const abort = new AbortController()
    scanAbortRef.current = abort
    setDiscovering(true)
    setScanStopped(false)
    setError(null)
    setDiscoveredCameras([])
    setNoAutoRange(false)
    // Show the target range while the scan is still running.
    if (overrideCidr) setScanInfo({ cidrs: [overrideCidr], source: 'override' })

    // The multicast probe (the LAN prober on Linux, the host agent on Docker
    // Desktop), beside the sweep: cameras on the OpenNVR machine's own
    // network show up within seconds. It is part of THIS scan: awaited with
    // the sweep, cancelled with it, counted in "Found N". No prober (or one
    // that found nothing) just leaves the sweep to it.
    const probe = apiService.onvifDiscoverAgent(abort.signal).then(
      (r: any) => {
        const d = r?.data
        if (seq !== scanSeqRef.current || !d?.available || !d.devices?.length) return
        setDiscoveredCameras((prev) => mergeCameras(prev, d.devices, 'probe'))
      },
      () => {},
    )

    try {
      const [response] = await Promise.all([
        apiService.onvifDiscover(
          overrideCidr ? { cidr: overrideCidr } : undefined,
          abort.signal,
        ),
        probe,
      ])
      if (seq !== scanSeqRef.current) return
      const data = response?.data || {}
      const devices = data.devices || []
      setScanInfo({ cidrs: data.scan_cidrs || [], source: data.source || 'configured' })
      if (data.source === 'configured' && data.scan_cidrs?.[0]) {
        setConfiguredCidr(data.scan_cidrs[0])
      }
      setHostCidrs(prev => Array.from(new Set([...prev, ...(data.suggested_cidrs || [])])))
      if (data.client_cidr) setClientCidr(data.client_cidr)
      setDiscoveredCameras((prev) => mergeCameras(prev, devices.map((d: any) => ({
        ip: d.ip || d.host || d.address,
        scheme: d.scheme || 'http',
        service_urls: d.service_urls || [],
      })), 'sweep'))
    } catch (e: any) {
      if (seq !== scanSeqRef.current || e?.name === 'AbortError') return
      setError(extractApiError(e, t('addCameraDialog.discoveryFailed')))
    } finally {
      if (seq === scanSeqRef.current) setDiscovering(false)
    }
  }

  // One Scan button: an input matching the saved Camera LAN scans normally;
  // anything else is a one-off override scan of that range.
  const handleScanClick = () => {
    const cidrVal = rangeInput.trim()
    if (cidrVal && cidrVal !== configuredCidr) {
      handleDiscover(cidrVal)
    } else {
      handleDiscover()
    }
  }

  // Persist the typed range into the Camera LAN's scan_subnets (leaving the
  // primary subnet untouched — the connect/add guards accept the union), then
  // rescan. Unlike a one-off scan this moves the boundary cameras can be
  // connected/added on. Same pattern as handleLanPromptFix.
  const handleSaveRangeAndScan = async () => {
    const cidrVal = rangeInput.trim()
    if (!cidrVal) return
    setSavingRange(true)
    setError(null)
    try {
      const cur = await apiService.getCameraLAN()
      const settings = cur?.data?.settings || {}
      const scanSubnets: string[] = Array.isArray(settings.scan_subnets) ? settings.scan_subnets : []
      if (!scanSubnets.includes(cidrVal)) {
        await apiService.updateCameraLAN({
          interface_name: settings.interface_name || 'eth0',
          scan_subnets: [...scanSubnets, cidrVal],
        })
      }
      await handleDiscover()
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('addCameraDialog.lanUpdateFailed'))
    } finally {
      setSavingRange(false)
    }
  }

  // Re-fetch the scan plan — the "what networks am I on NOW?" call. The
  // server re-reads the launcher's host-IP hint file on every request and
  // derives the browser's own subnet from the connection, so this follows a
  // host that moved to another network without reopening the dialog. It
  // REPLACES the detected list (networks the host left drop out) but leaves
  // an in-flight scan's status untouched. Returns the plan's scan_cidrs, or
  // null when the endpoint is unavailable.
  const refreshPlan = async (): Promise<string[] | null> => {
    setPlanRefreshing(true)
    try {
      const res = await apiService.onvifDiscoverPlan()
      const data = res?.data || {}
      setHostCidrs(data.detected_cidrs || [])
      setClientCidr(data.client_cidr || null)
      const cidrs: string[] = data.scan_cidrs || []
      if (!discovering) {
        if (cidrs.length === 0) {
          setNoAutoRange(true)
        } else {
          setNoAutoRange(false)
          setScanInfo({ cidrs, source: data.source || 'configured' })
          if (data.source === 'configured' && cidrs[0]) setConfiguredCidr(cidrs[0])
        }
      }
      return cidrs
    } catch {
      return null
    } finally {
      setPlanRefreshing(false)
    }
  }

  // Start discovery on mount. Fetch the scan plan first (fast) so the target
  // range is visible while the scan itself (slow) is still running — and so a
  // "nothing to scan" answer becomes a prompt for a range instead of an error.
  useEffect(() => {
    if (mode !== 'discover') return
    let cancelled = false
    ;(async () => {
      const cidrs = await refreshPlan()
      if (cancelled) return
      // Empty plan → prompt for a range instead of scanning nothing.
      // null (plan endpoint unavailable) → just scan; the server resolves.
      if (cidrs && cidrs.length === 0) return
      handleDiscover()
    })()
    return () => { cancelled = true; scanAbortRef.current?.abort() }
  }, [])

  // Map of already-added camera IPs → names, to badge discovery results.
  // Purely advisory: on failure we just show no badges.
  useEffect(() => {
    let cancelled = false
    apiService.getCameras().then((res: any) => {
      if (cancelled) return
      const map = new Map<string, string>()
      for (const c of res?.data?.cameras || []) {
        if (c?.ip_address) map.set(String(c.ip_address), String(c.name ?? ''))
      }
      setAddedByIp(map)
    }).catch(() => {})
    return () => { cancelled = true }
  }, [])

  // Keep the range input prefilled with the active range, but never clobber
  // what the operator typed.
  useEffect(() => {
    if (scanInfo?.cidrs[0] && !rangeInput) setRangeInput(scanInfo.cidrs[0])
  }, [scanInfo])

  // Close the range dropdown on any click outside it.
  useEffect(() => {
    if (!rangeMenuOpen) return
    const onDown = (e: MouseEvent) => {
      if (!rangeBoxRef.current?.contains(e.target as Node)) setRangeMenuOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [rangeMenuOpen])

  // With nothing to scan, the range input is the only way forward — focus it.
  // (autoFocus can't do this: the input mounts before the plan resolves.)
  useEffect(() => {
    if (noAutoRange) rangeInputRef.current?.focus()
  }, [noAutoRange])

  // Select a discovered camera → connect step (keep the parsed ONVIF port).
  const handleSelectDiscovered = (camera: DiscoveredCamera) => {
    setSelectedCamera({ ...camera, port: devicePort(camera) })
    setError(null)
    setLanPrompt(null)
    setLanPromptError(null)
    // The name the camera announced (multicast discovery), else empty.
    setCameraName(camera.name || '')
  }

  // Leave the connect step back to the results list (results are kept).
  const resetConnectStep = () => {
    setSelectedCamera(null)
    setProfiles([])
    setSelectedProfile('')
    setRtspUrl('')
    setDeviceInfo(null)
    setCameraName('')
    setChannels([])
    setSelectedChannels(new Set())
    setNamePrefix('')
    setBulkJob(null)
    setControlEndpoint({})
    setLanPrompt(null)
    setLanPromptError(null)
    setError(null)
  }

  // Changing credentials invalidates an established connection: clear the
  // connected state so the footer reverts to Connect (no stale profiles).
  const handleCredentialsChange = (patch: Partial<{username: string, password: string}>) => {
    setCredentials(c => ({ ...c, ...patch }))
    if (profiles.length > 0) {
      setProfiles([])
      setSelectedProfile('')
      setRtspUrl('')
      setDeviceInfo(null)
      setChannels([])
      setSelectedChannels(new Set())
      setBulkJob(null)
    }
  }

  // Authenticate and get RTSP URL using HTTP Digest (Hikvision compatible)
  const handleAuthenticate = async () => {
    // Password is intentionally optional — some cameras ship with no
    // password set, and the backend accepts an empty one.
    if (!selectedCamera || !credentials.username.trim()) {
      setError(t('addCameraDialog.usernameRequired'))
      return
    }

    setAuthenticating(true)
    setError(null)
    setLanPrompt(null)
    setLanPromptError(null)

    try {
      // Use new onvifConnect endpoint which uses HTTP Digest auth
      // This works with Hikvision and other devices that don't support WS-Security
      const response = await apiService.onvifConnect(selectedCamera.ip, {
        username: credentials.username,
        password: credentials.password,
        port: selectedCamera.port,
      })

      const data = response?.data || {}
      const profileList = data.profiles || []

      if (profileList.length > 0) {
        setProfiles(profileList)
        setDeviceInfo(data.device_info || null)
        setControlEndpoint({ port: data.port, scheme: data.scheme })

        // Select first profile that has a stream URI
        const firstWithUri = profileList.find((p: any) => p.stream_uri) || profileList[0]
        setSelectedProfile(firstWithUri.token)
        setRtspUrl(firstWithUri.stream_uri || '')

        // Prefill the display name from device identity — but never clobber
        // a name the operator already typed.
        const di = data.device_info || {}
        const suggested = [di.manufacturer, di.model].filter(Boolean).join(' ') || selectedCamera.ip
        setCameraName(n => n || suggested)

        // A recorder: its channels, every addable one ticked unless it is
        // already a camera here. A single-channel device keeps the flow above.
        const chans: OnvifChannel[] = Array.isArray(data.channels) ? data.channels : []
        setChannels(chans)
        setBulkJob(null)
        if (isMultiChannel(chans)) {
          setSelectedChannels(defaultChannelSelection(chans))
          setNamePrefix(p => p || suggested)
        }

        if (!firstWithUri.stream_uri && !isMultiChannel(chans)) {
          setError(t('addCameraDialog.noRtspUrl'))
        }
      } else {
        setError(t('cameraDialog.noProfiles'))
      }
    } catch (e: any) {
      const detail = e?.response?.data?.detail || e?.data?.detail || e?.message || ''
      const lanBlock = parseLanBlock(e)
      const subnet = lanBlock ? subnet24(selectedCamera.ip) : null
      if (lanBlock && subnet) {
        // Fixable in place: offer to extend the Camera LAN with this subnet.
        setLanPrompt({ ip: selectedCamera.ip, subnet, configured: lanBlock.configured })
      } else if (e?.status === 401 || detail.includes('401') || detail.toLowerCase().includes('authentication')) {
        setError(humanServerDetail(detail, t) || t('addCameraDialog.authFailed'))
      } else if (detail.includes('timeout') || detail.includes('connect')) {
          setError(t('cameraDialog.connectError'))
      } else {
        setError(humanServerDetail(detail, t) || t('addCameraDialog.connectFailed'))
      }
    } finally {
      setAuthenticating(false)
    }
  }

  // One-click fix for the LAN prompt: append the camera's subnet to the
  // Camera LAN's scan_subnets (leaving the primary subnet untouched — the
  // /connect guard accepts the union), then retry the connection.
  const handleLanPromptFix = async () => {
    if (!lanPrompt) return
    setLanPromptBusy(true)
    setLanPromptError(null)
    try {
      const cur = await apiService.getCameraLAN()
      const settings = cur?.data?.settings || {}
      const scanSubnets: string[] = Array.isArray(settings.scan_subnets) ? settings.scan_subnets : []
      if (!scanSubnets.includes(lanPrompt.subnet)) {
        await apiService.updateCameraLAN({
          interface_name: settings.interface_name || 'eth0',
          scan_subnets: [...scanSubnets, lanPrompt.subnet],
        })
      }
      setLanPrompt(null)
      await handleAuthenticate()
    } catch (e: any) {
      setLanPromptError(e?.data?.detail || e?.message || t('addCameraDialog.lanUpdateFailed'))
    } finally {
      setLanPromptBusy(false)
    }
  }

  // Handle profile change - use stored stream_uri from profiles list
  const handleProfileChange = (profileToken: string) => {
    setSelectedProfile(profileToken)
    const profile = profiles.find(p => p.token === profileToken)
    if (profile?.stream_uri) {
      setRtspUrl(profile.stream_uri)
    }
  }

  // Helper to embed credentials into RTSP URL
  const embedCredentialsInRtspUrl = (url: string, username: string, password: string): string => {
    try {
      // Parse the URL
      const urlObj = new URL(url)
      // URL-encode the password (handle special chars like @)
      const encodedPassword = encodeURIComponent(password)
      // Set credentials
      urlObj.username = username
      urlObj.password = encodedPassword
      return urlObj.toString()
    } catch {
      // If URL parsing fails, try manual insertion
      if (url.startsWith('rtsp://')) {
        const encodedPassword = encodeURIComponent(password)
        return url.replace('rtsp://', `rtsp://${username}:${encodedPassword}@`)
      }
      return url
    }
  }

  // Add discovered camera
  const handleAddDiscoveredCamera = async () => {
    if (!selectedCamera || !rtspUrl) {
      setError(t('addCameraDialog.rtspUnavailable'))
      return
    }

    if (!cameraName.trim()) {
      setError(t('cameraDialog.requiredName'))
      return
    }

    // Embed credentials into RTSP URL for MediaMTX
    const rtspWithCredentials = embedCredentialsInRtspUrl(rtspUrl, credentials.username, credentials.password)

    await createAndFinish({
      name: cameraName.trim(),
      ip_address: selectedCamera.ip,
      port: 554,
      username: credentials.username,
      password: credentials.password || undefined,
      rtsp_url: rtspWithCredentials,
      // ONVIF device metadata
      manufacturer: deviceInfo?.manufacturer || undefined,
      model: deviceInfo?.model || undefined,
      firmware_version: deviceInfo?.firmwareversion || undefined,
      serial_number: deviceInfo?.serialnumber || undefined,
      hardware_id: deviceInfo?.hardwareid || undefined,
      detection_enabled: detectionEnabled,
    })
  }

  // Add the ticked channels of a recorder in one go. The server runs it as
  // an import job: each channel goes through the same checks and
  // provisioning as a camera added by hand, and a channel already on the
  // system is skipped. Progress is polled below and shown in place.
  const handleAddChannels = async () => {
    if (!selectedCamera || selectedChannels.size === 0) return
    const rows = bulkRowsForChannels(
      channels, selectedChannels, namePrefix, selectedCamera.ip, credentials, deviceInfo,
    )
    if (rows.length === 0) return
    setLoading(true)
    setError(null)
    try {
      const { data } = await apiService.bulkCreateCameras({
        source: `onvif:${selectedCamera.ip}`,
        onvif_port: controlEndpoint.port,
        control_scheme: controlEndpoint.scheme,
        cameras: rows.map(r => ({ ...r, detection_enabled: detectionEnabled })),
      })
      setBulkJob(data as Job)
    } catch (e) {
      setError(extractApiError(e, t('cameraDialog.addChannelsFailed')))
    } finally {
      setLoading(false)
    }
  }

  // Poll the running bulk job (same cadence as the import dialog).
  useEffect(() => {
    if (!bulkJob || bulkJob.state === 'done') return
    const id = window.setTimeout(async () => {
      try {
        const { data } = await apiService.getCameraImportJob(bulkJob.id)
        setBulkJob(data as Job)
      } catch {
        // A blip: the next poll tries again.
        setBulkJob({ ...bulkJob })
      }
    }, 1000)
    return () => window.clearTimeout(id)
  }, [bulkJob])

  // Leaving after a bulk add: the parents close the dialog on this callback
  // and refresh their camera list; LiveView fills the tile it was editing
  // with the camera id, so it gets the first channel that was created.
  const finishBulk = () => {
    onCameraAdded(firstCreatedCameraId(bulkJob?.results))
  }

  const toggleChannel = (index: number) => {
    setSelectedChannels(s => {
      const next = new Set(s)
      if (next.has(index)) next.delete(index)
      else next.add(index)
      return next
    })
  }

  // Add manual camera
  const handleAddManualCamera = async () => {
    if (!form.name.trim() || !form.ip_address.trim()) {
      setError(t('cameraDialog.requiredNameIp'))
      return
    }
    if (!validManualCameraName) {
      setError(t('cameraDialog.invalidName'))
      return
    }
    if (!validManualCameraIp) {
      setError(t('cameraDialog.invalidIp'))
      return
    }

    // rtsp_url is optional. If provided, the server embeds the username/password
    // into it (URL-encoding specials like "@") when they aren't already there.
    // If left blank, the server derives the URL from the IP + credentials.
    // Either way it back-fills device identity.
    await createAndFinish({
      name: form.name,
      ip_address: form.ip_address,
      port: form.port,
      username: form.username || undefined,
      password: form.password || undefined,
      rtsp_url: form.rtsp_url || undefined,
      substream_url: form.substream_url || undefined,
      detection_enabled: detectionEnabled,
    })
  }

  const handleSelectExisting = (cameraId: number) => {
    onCameraSelected?.(cameraId)
    onClose()
  }


  const filteredCameras = existingCameras.filter(c =>
    c.name.toLowerCase().includes(searchQuery.toLowerCase())
  )

  // Dropdown options for the range input: the saved Camera LAN first, then
  // the browser's own network, then every other detected host network.
  const rangeOptions = Array.from(
    new Set([
      ...(configuredCidr ? [configuredCidr] : []),
      ...(clientCidr ? [clientCidr] : []),
      ...hostCidrs,
    ])
  )

  // Networks worth suggesting when a scan comes up empty: every known
  // network that wasn't part of the sweep.
  const suggestionCidrs = rangeOptions.filter(s => !(scanInfo?.cidrs || []).includes(s))

  // The toolbar button is Stop only while the running sweep still matches the
  // input; editing the input mid-scan flips it back to Scan so re-aiming is
  // one click (the server supersedes the old sweep). Enter always re-aims.
  const scanDirty =
    discovering && rangeInput.trim() !== '' && !(scanInfo?.cidrs || []).includes(rangeInput.trim())
  const showStop = discovering && !scanDirty

  // The typed range diverges from what a plain scan covers as "configured" —
  // offer to persist it into the Camera LAN (which is what gates connect/add).
  const saveMovesBoundary =
    !discovering &&
    !!configuredCidr &&
    rangeInput.trim() !== '' &&
    rangeInput.trim() !== configuredCidr &&
    !(scanInfo?.source === 'configured' && scanInfo.cidrs.includes(rangeInput.trim()))

  // One line under the toolbar; scan_cidrs from the server is the single
  // source of truth for what was actually swept.
  const statusText = discovering
    ? t('addCameraDialog.statusScanning', { range: scanInfo?.cidrs.join(', ') || '...' })
    : discoveredCameras.length > 0
    ? (scanInfo && scanInfo.cidrs.length > 0
        ? t(discoveredCameras.length === 1 ? 'addCameraDialog.statusFoundIn.one' : 'addCameraDialog.statusFoundIn.other', { count: discoveredCameras.length, range: scanInfo.cidrs.join(', ') })
        : t(discoveredCameras.length === 1 ? 'addCameraDialog.statusFound.one' : 'addCameraDialog.statusFound.other', { count: discoveredCameras.length }))
    : scanStopped
    ? t('addCameraDialog.statusStopped')
    : noAutoRange
    ? t('addCameraDialog.statusNoAutoRange')
    : scanInfo?.source === 'override'
    ? t('addCameraDialog.statusOneOff')
    : scanInfo?.source === 'auto-detected'
    ? t('addCameraDialog.statusAutoDetected')
    : scanInfo
    ? t('addCameraDialog.statusDefault')
    : ''

  // Connect step is derived, not tracked: a selected camera means we're on
  // it, and profiles arriving means the connection succeeded.
  const connected = profiles.length > 0
  const multiChannel = connected && isMultiChannel(channels)

  // Single primary footer action per screen state, so the CTA never jumps
  // between body and footer.
  const primaryAction =
    mode === 'manual' && manualKind !== 'ip'
      ? webcamAction
      : mode === 'manual'
      ? {
            label: loading ? t('cameraDialog.adding') : t('cameraDialog.title'),
          onClick: handleAddManualCamera,
          disabled: loading || !validManualCameraName || !validManualCameraIp,
        }
      : mode === 'discover' && selectedCamera && !connected
      ? {
          label: authenticating ? t('addCameraDialog.connecting') : t('addCameraDialog.connect'),
          onClick: handleAuthenticate,
          disabled: authenticating || !credentials.username.trim() || lanPromptBusy,
        }
      : mode === 'discover' && selectedCamera && multiChannel && bulkJob
      ? {
          label: bulkJob.state === 'done' ? t('cameraDialog.done') : t('cameraDialog.adding'),
          onClick: finishBulk,
          disabled: bulkJob.state !== 'done',
        }
      : mode === 'discover' && selectedCamera && multiChannel
      ? {
          label: loading
            ? t('cameraDialog.adding')
            : t('cameraDialog.addChannels', { count: selectedChannels.size }),
          onClick: handleAddChannels,
          disabled: loading || selectedChannels.size === 0,
        }
      : mode === 'discover' && selectedCamera && connected
      ? {
            label: loading ? t('cameraDialog.adding') : t('cameraDialog.title'),
          onClick: handleAddDiscoveredCamera,
          disabled: loading || !cameraName.trim() || !rtspUrl,
        }
      : null

  const footer = (
    <div className="space-y-2">
      {/* Duplicate-camera confirm (409 from create) */}
      {duplicatePrompt && (
        <div className="p-3 border border-[var(--warn)] bg-[color-mix(in_oklab,var(--warn)_14%,transparent)] text-sm">
          <div className="mb-2">
            {duplicatePrompt.names.length > 0
              ? rich(t('addCameraDialog.duplicateNamed'), {
                  names: () => <span className="font-medium">{duplicatePrompt.names.join(', ')}</span>,
                })
              : t('addCameraDialog.duplicate')}
          </div>
          <div className="flex justify-end gap-2">
            <Button onClick={() => setDuplicatePrompt(null)} disabled={loading}>
              {t('common.cancel')}
            </Button>
            <button
              className="px-3 py-1 text-sm bg-[var(--warn)] text-white disabled:opacity-50"
              onClick={() => createAndFinish(duplicatePrompt.payload, true)}
              disabled={loading}
            >
              {loading ? t('cameraDialog.adding') : t('cameraDialog.addAnyway')}
            </button>
          </div>
        </div>
      )}
      {/* Hidden while the duplicate prompt is open — its own Cancel /
          Add Anyway pair is the only decision on screen then (a second
          Cancel + Add Camera row underneath was confusing, and Add Camera
          would just re-trigger the same 409). */}
      {!duplicatePrompt && (
        <div className="flex items-center justify-end gap-2">
          {/* Once a bulk add has started the cameras exist whether or not the
              operator waits, so leaving refreshes the parent like Done does. */}
          {!(bulkJob && bulkJob.state === 'done') && (
            <Button onClick={bulkJob ? finishBulk : onClose}>{t('cameraDialog.cancel')}</Button>
          )}
          {primaryAction && (
            <Button
              variant="primary"
              onClick={primaryAction.onClick}
              disabled={primaryAction.disabled}
            >
              {primaryAction.label}
            </Button>
          )}
        </div>
      )}
    </div>
  )

  return (
    <Modal
      open
      onClose={onClose}
      title={<><Video size={16} /> {localizedTitle}</>}
      widthClassName="w-full max-w-3xl mx-4"
      bodyClassName="p-0 flex flex-col"
      footer={footer}
    >
      {/* Tab Switcher */}
      <div className="flex border-b border-[var(--border)]" role="tablist">
        {canDiscover && (
          <button
            role="tab"
            aria-selected={mode === 'discover'}
            className={`flex-1 px-3 py-2 text-xs ${mode === 'discover' ? 'bg-[var(--accent)]/20 text-[var(--accent)] border-b-2 border-[var(--accent)]' : 'text-[var(--text-dim)] hover:bg-[var(--panel-2)]'}`}
            onClick={() => { setMode('discover'); resetConnectStep() }}
          >
            <Search size={12} className="inline mr-1" />
            {t('cameraDialog.discover')}
          </button>
        )}
        <button
          role="tab"
          aria-selected={mode === 'manual'}
          className={`flex-1 px-3 py-2 text-xs ${mode === 'manual' ? 'bg-[var(--accent)]/20 text-[var(--accent)] border-b-2 border-[var(--accent)]' : 'text-[var(--text-dim)] hover:bg-[var(--panel-2)]'}`}
          onClick={() => { setMode('manual'); cancelScan(); setError(null) }}
        >
          <Plus size={12} className="inline mr-1" />
          {t('cameraDialog.manual')}
        </button>
        {existingCameras.length > 0 && (
          <button
            role="tab"
            aria-selected={mode === 'select'}
            className={`flex-1 px-3 py-2 text-xs ${mode === 'select' ? 'bg-[var(--accent)]/20 text-[var(--accent)] border-b-2 border-[var(--accent)]' : 'text-[var(--text-dim)] hover:bg-[var(--panel-2)]'}`}
            onClick={() => { setMode('select'); cancelScan(); setError(null) }}
          >
            <Camera size={12} className="inline mr-1" />
            {t('cameraDialog.existing')}
          </button>
        )}
      </div>

      {/* Content */}
      {/* One fixed height for every tab (and the connect step), so switching
          tabs never resizes the dialog; taller content scrolls inside it. */}
      <div className="p-4 h-[min(500px,62vh)] overflow-y-auto thin-scroll">
        {error && (
          <div className="mb-4 p-2 bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] text-sm">
            {error}
          </div>
        )}

        {/* DISCOVER MODE — toolbar layout: one persistent scan bar (range
            combobox + Scan/Stop), a thin progress bar, a one-line status,
            and the results as the full-width single scroller. Controls never
            move between states. */}
        {mode === 'discover' && !selectedCamera && (
          <div className="flex flex-col gap-2 h-full">
            {/* Scan bar — identical in every state. */}
            <div className="shrink-0">
              <div className="flex gap-2">
                  <div className="relative flex-1" ref={rangeBoxRef}>
                    <input
                      ref={rangeInputRef}
                      role="combobox"
                      aria-expanded={rangeMenuOpen}
                      aria-haspopup="listbox"
                      aria-controls="range-networks-listbox"
                      aria-label={t('addCameraDialog.scanRangeLabel')}
                      className="w-full px-3 py-1.5 pr-8 text-sm font-mono bg-[var(--panel)] border border-[var(--border)] focus:border-[var(--accent)] outline-none"
                      placeholder="e.g. 192.168.1.0/24"
                      value={rangeInput}
                      onChange={(e) => setRangeInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          e.preventDefault()
                          setRangeMenuOpen(false)
                          handleScanClick()
                        } else if (e.key === 'Escape' && rangeMenuOpen) {
                          // Close only the dropdown; without the menu open,
                          // Escape falls through and closes the modal.
                          e.preventDefault()
                          e.stopPropagation()
                          setRangeMenuOpen(false)
                        }
                      }}
                    />
                    {/* Opening the dropdown re-detects, so the list always
                        shows the CURRENT networks — a host that switched
                        WiFi mid-session is picked up right here. */}
                    <button
                      type="button"
                      className="absolute right-0 top-0 h-full px-2 text-[var(--text-dim)] hover:text-[var(--text)]"
                      onClick={() => {
                        const opening = !rangeMenuOpen
                        setRangeMenuOpen(opening)
                        if (opening) refreshPlan()
                      }}
                      aria-label={t('cameraDialog.chooseNetwork')}
                      title={t('cameraDialog.chooseNetworkTitle')}
                    >
                      <ChevronDown size={14} className={`transition-transform ${rangeMenuOpen ? 'rotate-180' : ''}`} />
                    </button>
                    {rangeMenuOpen && (
                      <div
                        id="range-networks-listbox"
                        role="listbox"
                        className="absolute z-10 left-0 right-0 top-full mt-1 bg-[var(--panel)] border border-[var(--border)] shadow-lg"
                      >
                        <div className="flex items-center justify-between px-2 py-1 border-b border-[var(--border)]">
                          <span className="text-[10px] uppercase tracking-wide text-[var(--text-dim)]">{t('cameraDialog.detectedNetworks')}</span>
                          <button
                            type="button"
                            className="p-0.5 text-[var(--text-dim)] hover:text-[var(--text)] disabled:opacity-50"
                            onClick={() => refreshPlan()}
                            disabled={planRefreshing}
                            aria-label={t('cameraDialog.redetect')}
                            title={t('cameraDialog.redetectTitle')}
                          >
                            <RefreshCw size={12} className={planRefreshing ? 'animate-spin' : ''} />
                          </button>
                        </div>
                        {rangeOptions.length === 0 && (
                          <div className="px-2 py-2 text-xs text-[var(--text-dim)]">
                            {planRefreshing
                              ? t('addCameraDialog.detectingNetworks')
                              : rich(t('addCameraDialog.noNetworksDetected'), refreshNetParts)}
                          </div>
                        )}
                        {rangeOptions.map((s) => (
                          <button
                            key={s}
                            type="button"
                            role="option"
                            aria-selected={s === rangeInput.trim()}
                            className="w-full flex items-center justify-between gap-2 px-2 py-1.5 text-xs text-left hover:bg-[var(--accent)]/15"
                            onClick={() => {
                              setRangeMenuOpen(false)
                              setRangeInput(s)
                              if (s === configuredCidr) handleDiscover()
                              else handleDiscover(s)
                            }}
                          >
                            <span className="font-mono">{s}</span>
                            <span className="text-[10px] text-[var(--text-dim)] whitespace-nowrap">
                              {s === configuredCidr ? t('addCameraDialog.cameraLan') : s === clientCidr ? t('cameraDialog.yourNetwork') : t('addCameraDialog.hostNetwork')}
                            </span>
                          </button>
                        ))}
                        {/* Recovery steps for "my network isn't listed" —
                            the one place the operator is guaranteed to be
                            looking when that happens. */}
                        {rangeOptions.length > 0 && (
                          <div className="px-2 py-1.5 border-t border-[var(--border)] text-[10px] leading-relaxed text-[var(--text-dim)]">
                            {rich(t('addCameraDialog.networkNotListed'), refreshNetParts)}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                  {/* Stop while the sweep matches the input; a dirty input
                      flips it back to Scan so re-aiming is one click. */}
                  <Button
                    variant={showStop ? 'danger' : 'primary'}
                    className="shrink-0 min-w-[88px] justify-center"
                    onClick={() => (showStop ? cancelScan() : handleScanClick())}
                    disabled={!discovering && noAutoRange && !rangeInput.trim()}
                    aria-label={showStop ? t('addCameraDialog.stopScan') : t('cameraDialog.scan')}
                  >
                    {showStop ? (
                      <>
                        <X size={14} />
                        {t('common.stop')}
                      </>
                    ) : (
                      <>
                        <Search size={14} />
                        {t('cameraDialog.scan')}
                      </>
                    )}
                  </Button>
              </div>
              {/* Always-rendered 3px slot — the bar appears and disappears
                  with zero layout shift. */}
              <div className="h-[3px] mt-1.5" aria-hidden={!discovering}>
                {discovering && <div className="progress-indeterminate h-full" />}
              </div>
            </div>

            {/* Status line. */}
            <div className="shrink-0 min-h-[18px] flex items-center text-xs text-[var(--text-dim)]" aria-live="polite">
              <span className={`truncate${noAutoRange && !discovering ? ' text-[var(--text)]' : ''}`}>{statusText}</span>
            </div>

            {/* The typed range diverges from the saved Camera LAN — offer to
                persist it (that boundary gates which cameras can be added). */}
            {saveMovesBoundary && (
              <div className="shrink-0 flex items-center gap-2 border border-[var(--border)] bg-[var(--panel-2)]/40 px-3 py-2 text-xs text-[var(--text-dim)]">
                <span className="flex-1 min-w-0 truncate">
                  {rich(t('addCameraDialog.oneOffScans'), {
                    range: () => <span className="font-mono">{rangeInput.trim()}</span>,
                    lan: () => <span className="font-mono">{configuredCidr}</span>,
                  })}
                </span>
                <Button
                  className="text-xs px-2 py-1 shrink-0"
                  onClick={handleSaveRangeAndScan}
                  disabled={savingRange}
                >
                  {savingRange && <Loader2 size={12} className="animate-spin" />}
                  {t('cameraDialog.saveLanScan')}
                </Button>
              </div>
            )}

            {/* Results — full width, the single scroller. */}
            <div className="flex-1 min-h-0 md:overflow-auto thin-scroll space-y-2">
              {/* The wait is a teachable moment: the three things that decide
                  whether a camera will appear at all, plus the escape hatch
                  for operators who already know the IP. (Results are always
                  empty mid-scan — handleDiscover clears them.) */}
              {discovering && (
                <div className="border border-[var(--border)] bg-[var(--panel-2)]/40 p-3 space-y-2">
                  <div className="text-[10px] uppercase tracking-wide text-[var(--text-dim)]">{t('cameraDialog.whileScanning')}</div>
                  <ul className="text-xs text-[var(--text-dim)] space-y-1 list-disc pl-4">
                    <li>{t('cameraDialog.scanGuidancePower')}</li>
                    <li>{t('cameraDialog.scanGuidanceOnvif')}</li>
                    <li>{t('cameraDialog.scanGuidanceSubnet')}</li>
                  </ul>
                  <div className="flex items-center justify-between gap-2 pt-0.5">
                    <span className="text-xs text-[var(--text-dim)]">{t('cameraDialog.knowIp')}</span>
                    <Button
                      className="text-xs px-2 py-1"
                      onClick={() => { setMode('manual'); cancelScan(); setError(null) }}
                    >
                      <Plus size={12} />
                      {t('cameraDialog.addManually')}
                    </Button>
                  </div>
                </div>
              )}

              {!discovering && discoveredCameras.length === 0 && (
                noAutoRange ? (
                  <EmptyState
                    icon={<SearchX size={28} />}
                    title={t('cameraDialog.noRange')}
                    description={t('addCameraDialog.noRangeHelp')}
                  />
                ) : scanStopped ? (
                  <EmptyState
                    icon={<SearchX size={28} />}
                    title={t('cameraDialog.scanStopped')}
                    description={t('cameraDialog.adjustRange')}
                    action={
                      <Button onClick={handleScanClick}>
                        <Search size={14} />
                        {t('cameraDialog.rescan')}
                      </Button>
                    }
                  />
                ) : (
                  <EmptyState
                    icon={<SearchX size={28} />}
                    title={scanInfo && scanInfo.cidrs.length > 0 ? t('addCameraDialog.noCamerasIn', { range: scanInfo.cidrs.join(', ') }) : t('cameraDialog.noCameras')}
                    description={
                      suggestionCidrs.length > 0
                        ? t('cameraDialog.tryNetwork')
                        : t('cameraDialog.scanRangeHelp')
                    }
                    action={
                      <div className="space-y-3">
                        <div className="flex flex-wrap items-center justify-center gap-2">
                          {suggestionCidrs.map((s) => (
                            <Button
                              key={s}
                              onClick={() => {
                                setRangeInput(s)
                                if (s === configuredCidr) handleDiscover()
                                else handleDiscover(s)
                              }}
                            >
                              <Search size={12} />
                              <span className="font-mono text-xs">{s}</span>
                              {s === clientCidr && (
                                <span className="text-[10px] text-[var(--text-dim)]">{t('cameraDialog.yourNetwork')}</span>
                              )}
                            </Button>
                          ))}
                          <Button onClick={() => { setMode('manual'); setError(null) }}>
                            <Plus size={14} />
                            {t('cameraDialog.addManually')}
                          </Button>
                        </div>
                        {/* Visible without opening the dropdown — the dropdown
                            repeats this for people already looking there. */}
                        <div className="text-[10px] leading-relaxed text-[var(--text-dim)] max-w-md mx-auto">
                          {rich(t('addCameraDialog.networkMissing'), refreshNetParts)}
                        </div>
                      </div>
                    }
                  />
                )
              )}

              {discoveredCameras.map((camera) => (
                <button
                  key={camera.ip}
                  className="w-full flex items-center justify-between gap-4 border border-[var(--border)] bg-[var(--panel-2)]/40 px-4 py-3 text-left hover:bg-[var(--panel-2)] transition-colors"
                  onClick={() => handleSelectDiscovered(camera)}
                >
                  <div className="flex items-center gap-3 min-w-0">
                    <Camera size={20} className="text-[var(--accent)] shrink-0" />
                    <div className="min-w-0">
                      <div className="text-sm font-medium flex items-center gap-2">
                        <span className="font-mono">{camera.ip}</span>
                        {camera.name && <span className="truncate font-normal">{camera.name}</span>}
                        {addedByIp.has(camera.ip) && <Badge variant="info">{t('cameraDialog.alreadyAdded')}</Badge>}
                      </div>
                      <div className="text-xs text-[var(--text-dim)]">
                        {deviceSubtitle(camera)}{camera.hardware ? ` · ${camera.hardware}` : ''}
                      </div>
                    </div>
                  </div>
                  <ChevronDown size={16} className="text-[var(--text-dim)] -rotate-90 shrink-0" />
                </button>
              ))}
            </div>
          </div>
        )}

        {/* DISCOVER MODE — CONNECT STEP. Credentials first; the Name and
            stream details appear only after a successful connect. The single
            primary CTA lives in the footer (Connect → Add Camera). */}
        {mode === 'discover' && selectedCamera && (
          <div className="space-y-4">
            {/* Not while a bulk add runs: leaving then is Done/Cancel in the
                footer, which refreshes the parent's camera list. */}
            {!bulkJob && (
              <button
                className="text-xs text-[var(--accent)] flex items-center gap-1 hover:underline"
                onClick={resetConnectStep}
              >
                {t('addCameraDialog.backToList')}
              </button>
            )}

            <div className="p-3 bg-[var(--bg-2)] border border-[var(--border)]">
              <div className="flex items-center gap-3">
                <Camera size={24} className="text-[var(--accent)]" />
                <div>
                  <div className="font-medium flex items-center gap-2">
                    {t('addCameraDialog.onvifCamera')}
                    {addedByIp.has(selectedCamera.ip) && <Badge variant="info">{t('cameraDialog.alreadyAdded')}</Badge>}
                  </div>
                  <div className="text-xs text-[var(--text-dim)]">
                    {selectedCamera.ip} · {deviceSubtitle(selectedCamera)}
                  </div>
                </div>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <label className="flex flex-col gap-1">
                    <span className="text-xs text-[var(--text-dim)]">{t('cameraDialog.username')}</span>
                <input
                  type="text"
                  className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm"
                  value={credentials.username}
                  disabled={!!bulkJob}
                  onChange={(e) => handleCredentialsChange({ username: e.target.value })}
                />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">{t('cameraDialog.password')}</span>
                <input
                  type="password"
                  className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm"
                  placeholder={t('addCameraDialog.passwordBlank')}
                  autoFocus
                  value={credentials.password}
                  disabled={!!bulkJob}
                  onChange={(e) => handleCredentialsChange({ password: e.target.value })}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !connected && credentials.username.trim() && !authenticating) {
                      e.preventDefault()
                      handleAuthenticate()
                    }
                  }}
                />
              </label>
            </div>

            {/* Camera LAN block from /connect — fixable in place. */}
            {lanPrompt && (
              <div className="p-3 border border-[var(--warn)] bg-[color-mix(in_oklab,var(--warn)_14%,transparent)] text-sm space-y-2">
                <div>
                  {lanPrompt.configured.length > 0
                    ? rich(t('addCameraDialog.lanOutsideConfigured', { ip: lanPrompt.ip }), {
                        lan: () => <span className="font-mono">{lanPrompt.configured.join(', ')}</span>,
                      })
                    : t('addCameraDialog.lanOutside', { ip: lanPrompt.ip })}
                </div>
                {lanPromptError && <div className="text-xs text-[var(--danger)]">{lanPromptError}</div>}
                <div className="flex justify-end gap-2">
                  <Button onClick={() => { setLanPrompt(null); setLanPromptError(null) }} disabled={lanPromptBusy}>
                    {t('common.cancel')}
                  </Button>
                  <button
                    className="px-3 py-1 text-sm bg-[var(--warn)] text-white disabled:opacity-50 inline-flex items-center gap-2"
                    onClick={handleLanPromptFix}
                    disabled={lanPromptBusy}
                  >
                    {lanPromptBusy && <Loader2 size={12} className="animate-spin" />}
                    {t('addCameraDialog.addToLanRetry', { subnet: lanPrompt.subnet })}
                  </button>
                </div>
              </div>
            )}

            {/* A recorder: its channels as a checklist, then the job that
                adds them. The single-camera fields below are not shown. */}
            {multiChannel && bulkJob && (
              <div className="max-h-[22rem] overflow-auto">
                <JobView job={bulkJob} />
              </div>
            )}
            {multiChannel && !bulkJob && (
              <>
                <div className="p-2.5 bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] border border-[var(--ok)]">
                  <div className="flex items-center gap-2 text-[var(--ok)] text-sm">
                    <CheckCircle size={14} />
                    {t('cameraDialog.recorderFound', { count: channels.length })}
                  </div>
                </div>

                <label className="flex flex-col gap-1">
                  <span className="text-xs text-[var(--text-dim)]">{t('cameraDialog.namePrefix')}</span>
                  <input
                    type="text"
                    className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm"
                    placeholder={t('addCameraDialog.namePrefixPlaceholder')}
                    autoFocus
                    value={namePrefix}
                    onChange={(e) => setNamePrefix(e.target.value)}
                  />
                  <span className="text-xs text-[var(--text-dim)]">
                    {t('cameraDialog.namePrefixHint', { example: channelCameraName(namePrefix, 1) })}
                  </span>
                </label>

                <div className="flex items-center justify-between text-xs">
                  <span className="text-[var(--text-dim)]">
                    {t('cameraDialog.channelsSelected', { selected: selectedChannels.size, total: channels.length })}
                  </span>
                  <span className="flex gap-3">
                    <button
                      type="button"
                      className="text-[var(--accent)] hover:underline"
                      onClick={() => setSelectedChannels(new Set(channels.filter(channelAddable).map(c => c.index)))}
                    >
                      {t('cameraDialog.selectAll')}
                    </button>
                    <button
                      type="button"
                      className="text-[var(--accent)] hover:underline"
                      onClick={() => setSelectedChannels(new Set())}
                    >
                      {t('cameraDialog.selectNone')}
                    </button>
                  </span>
                </div>

                <ul className="max-h-[14rem] overflow-auto border border-[var(--border)] divide-y divide-[var(--border)]" data-testid="onvif-channel-list">
                  {channels.map((ch) => {
                    const addable = channelAddable(ch)
                    const size = channelSizeLabel(ch)
                    return (
                      <li key={ch.index}>
                        <label
                          className={`flex items-center gap-3 px-3 py-2 text-sm ${addable ? 'cursor-pointer hover:bg-[var(--panel-2)]' : 'opacity-60'}`}
                          title={ch.source_token || undefined}
                        >
                          <input
                            type="checkbox"
                            checked={selectedChannels.has(ch.index)}
                            disabled={!addable}
                            onChange={() => toggleChannel(ch.index)}
                          />
                          <span className="w-14 font-medium">{ch.name}</span>
                          <span className="text-xs text-[var(--text-dim)] flex-1 truncate">
                            {addable
                              ? [size, ch.sub ? t('cameraDialog.hasSub') : null].filter(Boolean).join(' · ')
                              : t('cameraDialog.noStream')}
                          </span>
                          {ch.already_added && (
                            <Badge variant="info">
                              {t('cameraDialog.alreadyAdded')}
                              {ch.already_added_camera?.name ? `: ${ch.already_added_camera.name}` : ''}
                            </Badge>
                          )}
                        </label>
                      </li>
                    )
                  })}
                </ul>

                {detectionBox}
              </>
            )}

            {connected && !multiChannel && (
              <>
                <div className="p-2.5 bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] border border-[var(--ok)]">
                  <div className="flex items-center gap-2 text-[var(--ok)] text-sm">
                    <CheckCircle size={14} />
                    {rtspUrl ? t('addCameraDialog.connectedStream') : t('addCameraDialog.connected')}
                  </div>
                  {rtspUrl && (
                    <details className="mt-1">
                      <summary className="text-xs text-[var(--text-dim)] cursor-pointer">{t('cameraDialog.streamUrl')}</summary>
                      <div className="text-xs font-mono text-[var(--text-dim)] break-all mt-1">{rtspUrl}</div>
                    </details>
                  )}
                </div>

                <label className="flex flex-col gap-1">
                  <span className="text-xs text-[var(--text-dim)]">{t('cameraDialog.cameraName')} *</span>
                  <input
                    type="text"
                    className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm"
                    placeholder={t('addCameraDialog.namePlaceholderDiscovered')}
                    autoFocus
                    value={cameraName}
                    onChange={(e) => setCameraName(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && cameraName.trim() && rtspUrl && !loading) {
                        e.preventDefault()
                        handleAddDiscoveredCamera()
                      }
                    }}
                  />
                </label>

                <label className="flex flex-col gap-1">
                  <span className="text-xs text-[var(--text-dim)]">{t('cameraDialog.streamProfile')}</span>
                  <select
                    className="bg-[var(--bg-2)] border border-[var(--border)] px-3 py-2 text-sm"
                    value={selectedProfile}
                    onChange={(e) => handleProfileChange(e.target.value)}
                  >
                    {profiles.map(p => (
                      <option key={p.token} value={p.token}>
                        {p.name || p.token}
                        {p.width && p.height ? ` (${p.width}x${p.height})` : ''}
                      </option>
                    ))}
                  </select>
                </label>

                {detectionBox}

                {deviceInfo && (
                  <details className="p-3 bg-[var(--bg-2)] border border-[var(--border)] text-xs">
                    <summary className="font-medium text-sm cursor-pointer">
                      {[deviceInfo.manufacturer, deviceInfo.model].filter(Boolean).join(' ') || t('cameraDialog.deviceInfo')}
                    </summary>
                    <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-[var(--text-dim)] mt-2">
                      <span>{t('cameraDialog.manufacturer')}</span>
                      <span className="text-[var(--text)]">{deviceInfo.manufacturer || t('cameraDialog.unknown')}</span>
                      <span>{t('cameraDialog.model')}</span>
                      <span className="text-[var(--text)]">{deviceInfo.model || t('cameraDialog.unknown')}</span>
                      {deviceInfo.serialnumber && (
                        <>
                          <span>{t('cameraDialog.serial')}</span>
                          <span className="text-[var(--text)] font-mono">{deviceInfo.serialnumber}</span>
                        </>
                      )}
                      {deviceInfo.firmwareversion && (
                        <>
                          <span>{t('cameraDialog.firmware')}</span>
                          <span className="text-[var(--text)]">{deviceInfo.firmwareversion}</span>
                        </>
                      )}
                      {deviceInfo.hardwareid && (
                        <>
                          <span>{t('cameraDialog.hardwareId')}</span>
                          <span className="text-[var(--text)] font-mono">{deviceInfo.hardwareid}</span>
                        </>
                      )}
                    </div>
                  </details>
                )}
              </>
            )}
          </div>
        )}

        {/* MANUAL MODE — an IP camera by address/URL, or a webcam. */}
        {mode === 'manual' && (
          <div className="flex flex-col gap-4">
            <Tabs
              tabs={[
                { key: 'ip', label: <span className="inline-flex items-center gap-1.5"><Video size={14} /> {t('addCameraDialog.ipCamera')}</span> },
                { key: 'browser', label: <span className="inline-flex items-center gap-1.5"><Monitor size={14} /> {t('addCameraDialog.browserWebcam')}</span> },
                { key: 'server', label: <span className="inline-flex items-center gap-1.5"><Server size={14} /> {t('addCameraDialog.serverWebcam')}</span> },
              ]}
              active={manualKind}
              onChange={(k) => { setManualKind(k as 'ip' | 'browser' | 'server'); setError(null) }}
            />
            {manualKind !== 'ip' ? (
              <WebcamAddPanel key={manualKind} source={manualKind} onDone={(id) => onCameraAdded(id)} onError={setError} onAction={setWebcamAction} />
            ) : (
              <div className="grid grid-cols-6 gap-3">
                <Field
                  label={t('cameraDialog.cameraName')}
                  required
                  className="col-span-6"
                  error={form.name.trim() && !validManualCameraName ? t('cameraDialog.invalidName') : undefined}
                >
                  <Input
                    placeholder={t('addCameraDialog.namePlaceholder')}
                    value={form.name}
                    onChange={(e) => setForm(f => ({ ...f, name: e.target.value }))}
                  />
                </Field>
                <Field
                  label={t('cameraDialog.ipAddress')}
                  required
                  className="col-span-4"
                  error={form.ip_address.trim() && !validManualCameraIp ? t('cameraDialog.invalidIp') : undefined}
                >
                  <Input
                    placeholder="192.168.1.100"
                    value={form.ip_address}
                    onChange={(e) => setForm(f => ({ ...f, ip_address: e.target.value }))}
                    onBlur={() => syncIdentity('ip_address')}
                  />
                </Field>
                <Field label={t('cameraDialog.port')} className="col-span-2">
                  <Input
                    type="number"
                    value={form.port}
                    onChange={(e) => setForm(f => ({ ...f, port: parseInt(e.target.value) || 554 }))}
                    onBlur={() => syncIdentity('port')}
                  />
                </Field>
                <Field label={t('cameraDialog.username')} className="col-span-3">
                  <Input
                    placeholder="admin" // i18n-ignore: example value
                    autoComplete="off"
                    value={form.username}
                    onChange={(e) => setForm(f => ({ ...f, username: e.target.value }))}
                    onBlur={() => syncIdentity('username')}
                  />
                </Field>
                <Field label={t('cameraDialog.password')} className="col-span-3">
                  <Input
                    type="password"
                    autoComplete="new-password"
                    value={form.password}
                    onChange={(e) => setForm(f => ({ ...f, password: e.target.value }))}
                    onBlur={() => syncIdentity('password')}
                  />
                </Field>
                <Field
                  label={t('addCameraDialog.optionalField', { field: t('cameraDialog.rtspUrl') })}
                  hint={t('addCameraDialog.rtspHint')}
                  className="col-span-6"
                >
                  {(id, describedBy) => (
                    <div className="flex gap-2">
                      <Input
                        id={id}
                        aria-describedby={describedBy}
                        className="flex-1 font-mono text-xs"
                        placeholder="rtsp://192.168.1.100:554/stream1"
                        value={form.rtsp_url}
                        onChange={(e) => setForm(f => ({ ...f, rtsp_url: e.target.value }))}
                        onBlur={() => syncIdentity('rtsp_url')}
                      />
                      <Button variant="outline" onClick={() => setScanQr(true)} title={t('addCameraDialog.scanQrTitle')}>
                        {t('cameraDialog.scanQr')}
                      </Button>
                    </div>
                  )}
                </Field>
                <Field
                  label={t('addCameraDialog.optionalField', { field: t('cameraDialog.substreamUrl') })}
                  hint={t('addCameraDialog.substreamHint')}
                  className="col-span-6"
                >
                  {(id, describedBy) => (
                    <Input
                      id={id}
                      aria-describedby={describedBy}
                      className="font-mono text-xs"
                      placeholder="rtsp://192.168.1.100:554/stream2"
                      value={form.substream_url}
                      onChange={(e) => setForm(f => ({ ...f, substream_url: e.target.value }))}
                    />
                  )}
                </Field>
                <div className="col-span-6">{detectionBox}</div>
              </div>
            )}
          </div>
        )}

        {/* SELECT EXISTING MODE — the Modal body is the single scroller. */}
        {mode === 'select' && (
          <div className="space-y-3">
            <div className="relative">
              <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--text-dim)]" />
              <input
                type="text"
                className="w-full bg-[var(--bg-2)] border border-[var(--border)] pl-10 pr-3 py-2 text-sm"
                placeholder={t('cameraDialog.search')}
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />
            </div>

            <div className="space-y-1">
              {filteredCameras.length === 0 ? (
                <div className="text-center text-sm text-[var(--text-dim)] py-8">
                  {existingCameras.length === 0
                    ? t('addCameraDialog.noExisting')
                    : t('addCameraDialog.noMatch')}
                </div>
              ) : (
                filteredCameras.map(camera => (
                  <button
                    key={camera.id}
                    className="w-full text-left px-3 py-2 bg-[var(--bg-2)] border border-[var(--border)] hover:border-[var(--accent)] flex items-center gap-3 transition-colors"
                    onClick={() => handleSelectExisting(camera.id)}
                  >
                    <div className="w-8 h-8 bg-[var(--panel)] border border-[var(--border)] flex items-center justify-center">
                      <Camera size={16} className="text-[var(--text-dim)]" />
                    </div>
                    <div>
                      <div className="text-sm font-medium">{camera.name}</div>
                      <div className="text-xs text-[var(--text-dim)]">{t('addCameraDialog.cameraId', { id: camera.id })}</div>
                    </div>
                  </button>
                ))
              )}
            </div>
          </div>
        )}
      </div>

      {scanQr && (
        <QrScanner
          title={t('addCameraDialog.scanQrTitle')}
          onResult={(text) => {
            // The QR's rtsp:// URL already holds the host, port and any
            // credentials, so fill those fields too rather than making the
            // operator retype what they just scanned. The suggested name
            // only lands in an empty box — never over one already typed.
            const scanned = parseCameraQr(t, text)
            setForm(f => ({
              ...f,
              ...scanned,
              name: f.name.trim() || scanned.name || f.name,
            }))
            setScanQr(false)
          }}
          onClose={() => setScanQr(false)}
        />
      )}
    </Modal>
  )
}
