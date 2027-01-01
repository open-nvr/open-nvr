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

import { useState, useEffect } from 'react'
import { apiService } from '../../lib/apiService'
import { Save, FolderOpen, Clock, Shield, HardDrive, Archive, Link2, Trash2, RefreshCw, AlertTriangle, RotateCcw, ScanEye } from 'lucide-react'
import { useSnackbar } from '../../components/Snackbar'
import { UsageBar } from '../../components/ui/stats'
import { RecordingPauseSetting } from './RecordingPauseSetting'
import { rich, useDateFormat, useTranslation, type DateFormatters } from '../../i18n'
import { useConfirm } from '../../components/ui/ConfirmDialog'
import { usePermissions } from '../../hooks/usePermissions'

interface OrphanIdentity {
    camera_uuid?: string | null
    camera_id?: number | null
    camera_name?: string | null
    ip_address?: string | null
}

interface OrphanTree {
    id: string
    original_dir?: string | null
    reason?: string | null
    quarantined_at?: string | null
    identity?: OrphanIdentity | null
    file_count: number
    total_bytes: number
    earliest?: string | null
    latest?: string | null
    suggested_camera_id?: number | null
}

interface CameraOption {
    id: number
    name?: string | null
    ip_address?: string | null
}

function formatBytes(bytes: number): string {
    if (!bytes) return '0 B'
    const units = ['B', 'KB', 'MB', 'GB', 'TB']
    const i = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1)
    return `${(bytes / Math.pow(1024, i)).toFixed(i === 0 ? 0 : 1)} ${units[i]}`
}

/** Where recordings reach the host disk (GET /recordings/storage, #976). */
interface StorageMount {
    // Compose bind-mounts RECORDINGS_PATH: the host folder is chosen in .env.
    docker_managed: boolean
    host_path: string | null
    container_path: string | null
    // The path saved on this page, or null for the default.
    custom_path: string | null
    // ok | other_mount (an operator-added volume) | container_layer (lost on recreate)
    path_status: 'ok' | 'other_mount' | 'container_layer'
}

function apiErrorMessage(e: unknown, fallback: string): string {
    const err = e as { response?: { data?: { detail?: unknown } }; message?: string } | null
    const detail = err?.response?.data?.detail
    return typeof detail === 'string' ? detail : err?.message || fallback
}

function formatDay(iso: string | null | undefined, fmt: DateFormatters): string {
    if (!iso) return '?'
    try {
        return fmt.date(iso)
    } catch {
        return iso
    }
}

export function RecordingSettings() {
    const { t } = useTranslation()
    const confirm = useConfirm()
    // Schedule, storage, retention and orphaned footage need recordings.manage;
    // purging orphaned footage stays superuser-only (RBAC P3, D10).
    const { hasPermission, isAdmin } = usePermissions()
    const canManage = hasPermission('recordings.manage')
    const fmt = useDateFormat()
    const { showError, showSuccess, showWarning } = useSnackbar()
    const [loading, setLoading] = useState(false)
    const [path, setPath] = useState('')
    const [mount, setMount] = useState<StorageMount | null>(null)

    // Retention settings
    const [retentionDays, setRetentionDays] = useState(30)
    const [protectFlagged, setProtectFlagged] = useState(true)
    const [minFreeSpace, setMinFreeSpace] = useState<number | ''>('')
    // The floor in force when the field is empty (automatic: 5 % of the disk, 5 to 20 GB).
    const [autoFreeSpace, setAutoFreeSpace] = useState<number | null>(null)
    // What the gauge marks: the operator's floor, else the automatic one; none when rotation is off (0).
    const floorInForce = minFreeSpace !== '' ? (minFreeSpace > 0 ? minFreeSpace : null) : autoFreeSpace
    const [purgeOrphaned, setPurgeOrphaned] = useState(false)
    // Keep the live detection boxes so playback can draw them. `boxesAllowed`
    // is false when DETECTION_TRACKS_HISTORY_ENABLED=false in .env overrides it.
    const [keepBoxes, setKeepBoxes] = useState(true)
    const [boxesAllowed, setBoxesAllowed] = useState(true)

    // Disk usage of the effective recordings volume (absent on older
    // backends or stat failure — the gauge is simply hidden then).
    const [diskInfo, setDiskInfo] = useState<{ total: number; used: number; free: number } | null>(null)

    // Orphaned (quarantined) recording trees — superuser only; the card is
    // hidden entirely when the list is empty or the API refuses access.
    const [orphans, setOrphans] = useState<OrphanTree[]>([])
    const [orphansAvailable, setOrphansAvailable] = useState(false)
    const [cameras, setCameras] = useState<CameraOption[]>([])
    const [attachTarget, setAttachTarget] = useState<Record<string, number | ''>>({})
    const [orphanBusy, setOrphanBusy] = useState<string | null>(null)

    useEffect(() => {
        if (!canManage) return
        loadSettings()
        loadOrphans()
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [canManage])

    const loadSettings = async () => {
        try {
            setLoading(true)
            const [storageRes, retentionRes] = await Promise.all([
                apiService.getRecordingStorage(),
                apiService.getRecordingRetention()
            ])
            const s = storageRes.data
            // The saved path only; the default shows as the placeholder.
            setPath(s.custom_path ?? s.root_path ?? s.recordings_base_path ?? '')
            setMount(
                typeof s.docker_managed === 'boolean'
                    ? {
                          docker_managed: s.docker_managed,
                          host_path: s.host_path ?? null,
                          container_path: s.container_path ?? null,
                          custom_path: s.custom_path ?? null,
                          path_status: s.path_status ?? 'ok',
                      }
                    : null
            )
            setDiskInfo(
                s.disk_total != null && s.disk_used != null && s.disk_free != null
                    ? { total: s.disk_total, used: s.disk_used, free: s.disk_free }
                    : null
            )

            // Load retention settings
            const retention = retentionRes.data
            setRetentionDays(retention.retention_days ?? 30)
            setProtectFlagged(retention.protect_flagged ?? true)
            setMinFreeSpace(retention.min_free_space_gb ?? '')
            setAutoFreeSpace(retention.effective_min_free_space_gb ?? null)
            setPurgeOrphaned(retention.purge_orphaned_under_pressure ?? false)
            setKeepBoxes(retention.keep_detection_boxes ?? true)
            setBoxesAllowed(retention.detection_boxes_allowed ?? true)
        } catch (e: any) {
            showError(e?.message || t('recordingSettings.loadFailed'))
        } finally {
            setLoading(false)
        }
    }

    const loadOrphans = async () => {
        try {
            const [orphanRes, cameraRes] = await Promise.all([
                apiService.getRecordingOrphans(),
                apiService.getCameras({}),
            ])
            const items: OrphanTree[] = orphanRes.data?.items || []
            setOrphans(items)
            setOrphansAvailable(true)
            const cams: CameraOption[] = (cameraRes.data?.items || cameraRes.data || [])
            setCameras(Array.isArray(cams) ? cams : [])
            // Pre-select the suggested camera in each row's picker.
            const pre: Record<string, number | ''> = {}
            for (const o of items) pre[o.id] = o.suggested_camera_id ?? ''
            setAttachTarget(pre)
        } catch {
            // Non-superuser (403) or older backend — keep the card hidden.
            setOrphansAvailable(false)
        }
    }

    const handleAttach = async (orphan: OrphanTree) => {
        const camId = attachTarget[orphan.id]
        if (camId === '' || camId === undefined) {
            showError(t('recordingSettings.pickCamera'))
            return
        }
        const cam = cameras.find((c) => c.id === camId)
        const ok = await confirm({
            title: t('recordingSettings.attachConfirmTitle', {
                count: orphan.file_count,
                from: formatDay(orphan.earliest, fmt),
                to: formatDay(orphan.latest, fmt),
                size: formatBytes(orphan.total_bytes),
                camera: cam?.name || camId,
            }),
            message: t('recordingSettings.attachConfirmMessage'),
            confirmLabel: t('recordingSettings.attach'),
        })
        if (!ok) return
        try {
            setOrphanBusy(orphan.id)
            const res = await apiService.attachRecordingOrphan(orphan.id, camId as number)
            if (res.data?.fully_merged === false) {
                showSuccess(
                    t('recordingSettings.attachedWithSkipped', { count: res.data.skipped_files?.length ?? 0 })
                )
            } else {
                showSuccess(t('recordingSettings.attached', { count: res.data?.indexed_rows ?? 0 }))
            }
            await loadOrphans()
        } catch (e: any) {
            showError(e?.response?.data?.detail || e?.message || t('recordingSettings.attachFailed'))
        } finally {
            setOrphanBusy(null)
        }
    }

    const handleDeleteOrphan = async (orphan: OrphanTree) => {
        const ok = await confirm({
            title: t('recordingSettings.deleteConfirmTitle', {
                count: orphan.file_count,
                size: formatBytes(orphan.total_bytes),
                id: orphan.id,
            }),
            message: t('recordingSettings.cannotUndo'),
            confirmLabel: t('common.delete'),
            danger: true,
        })
        if (!ok) return
        try {
            setOrphanBusy(orphan.id)
            await apiService.deleteRecordingOrphan(orphan.id)
            showSuccess(t('recordingSettings.orphanDeleted'))
            await loadOrphans()
        } catch (e: any) {
            showError(e?.response?.data?.detail || e?.message || t('recordingSettings.deleteFailed'))
        } finally {
            setOrphanBusy(null)
        }
    }

    const handleRescan = async () => {
        try {
            setOrphanBusy('__rescan__')
            const res = await apiService.rescanRecordingOrphans()
            const n = res.data?.quarantined ?? 0
            showSuccess(n ? t('recordingSettings.rescanQuarantined', { count: n }) : t('recordingSettings.rescanNothing'))
            await loadOrphans()
        } catch (e: any) {
            showError(e?.response?.data?.detail || e?.message || t('recordingSettings.rescanFailed'))
        } finally {
            setOrphanBusy(null)
        }
    }

    const handleSaveStorage = async (e: React.FormEvent) => {
        e.preventDefault()
        try {
            setLoading(true)
            const res = await apiService.updateRecordingStorage({ recordings_base_path: path.trim() || null })
            if (res?.data?.warning) showWarning(res.data.warning)
            else showSuccess(t('recordingSettings.storageSaved'))
            await loadSettings()
        } catch (e: any) {
            showError(apiErrorMessage(e, t('recordingSettings.storageSaveFailed')))
        } finally {
            setLoading(false)
        }
    }

    // Back to the default location (the RECORDINGS_PATH mount under Docker).
    // Existing recordings stay where they are.
    const handleResetStorage = async () => {
        try {
            setLoading(true)
            await apiService.updateRecordingStorage({ recordings_base_path: null })
            showSuccess(t('recordingSettings.locationReset'))
            await loadSettings()
        } catch (e: any) {
            showError(apiErrorMessage(e, t('recordingSettings.locationResetFailed')))
        } finally {
            setLoading(false)
        }
    }

    const dockerManaged = mount?.docker_managed === true
    // A path saved before this page explained the mount; the reset button
    // is the way out.
    const customPathOnDocker =
        dockerManaged && !!mount?.custom_path && mount.custom_path.replace(/\/+$/, '') !== mount.container_path

    const handleSaveRetention = async (e: React.FormEvent) => {
        e.preventDefault()
        try {
            setLoading(true)
            const payload = {
                retention_days: retentionDays,
                protect_flagged: protectFlagged,
                min_free_space_gb: minFreeSpace === '' ? null : minFreeSpace,
                purge_orphaned_under_pressure: purgeOrphaned,
                keep_detection_boxes: keepBoxes
            }
            await apiService.updateRecordingRetention(payload)
            showSuccess(t('recordingSettings.retentionSaved'))
        } catch (e: any) {
            showError(e?.message || t('recordingSettings.retentionSaveFailed'))
        } finally {
            setLoading(false)
        }
    }

    if (!canManage) {
        return (
            <div className="p-6 max-w-4xl">
                <h2 className="text-xl font-semibold mb-4 flex items-center gap-2">
                    <FolderOpen className="text-[var(--accent)]" />
                    {t('recordingSettings.title')}
                </h2>
                <p className="text-sm text-[var(--text-dim)]">
                    {rich(t('recordingSettings.needPermission'), { em: c => <em>{c}</em> })}
                </p>
            </div>
        )
    }

    return (
        <div className="p-6 max-w-4xl">
            <h2 className="text-xl font-semibold mb-6 flex items-center gap-2">
                <FolderOpen className="text-[var(--accent)]" />
                {t('recordingSettings.title')}
            </h2>

            <RecordingPauseSetting />

            {/* Storage Settings */}
            <form onSubmit={handleSaveStorage} className="space-y-6 mb-8">
                <div className="bg-[var(--panel)] border border-[var(--border)] p-6">
                    <h3 className="text-lg font-medium mb-4 flex items-center gap-2">
                        <HardDrive size={20} />
                        {t('recordingSettings.storageLocation')}
                    </h3>
                    
                    {dockerManaged ? (
                        <div className="space-y-4 mb-4">
                            <div>
                                <div className="text-sm font-medium mb-1">{t('recordingSettings.hostFolder')}</div>
                                <code className="block w-full px-3 py-2 bg-[var(--bg-2)] border border-[var(--border)] break-all">
                                    {mount?.host_path}
                                </code>
                                {mount?.host_path?.startsWith('.') && (
                                    <p className="text-xs text-[var(--text-dim)] mt-1">{t('recordingSettings.relativeToFolder')}</p>
                                )}
                            </div>
                            <p className="text-sm text-[var(--text-dim)]">
                                {rich(t('recordingSettings.dockerHint'), { code: c => <code>{c}</code> })}
                            </p>

                            {customPathOnDocker && mount?.path_status === 'container_layer' && (
                                <div className="flex gap-3 p-3 border border-[var(--danger)]/50 bg-[var(--danger)]/10 text-sm">
                                    <AlertTriangle size={18} className="mt-0.5 shrink-0 text-[var(--danger)]" />
                                    <div className="space-y-2">
                                        <div>
                                            {rich(t('recordingSettings.containerLayerWarning'), { path: () => <code>{mount.custom_path}</code> })}
                                        </div>
                                        <button
                                            type="button"
                                            onClick={handleResetStorage}
                                            disabled={loading}
                                            className="px-3 py-1.5 border border-[var(--border)] bg-[var(--panel)] hover:border-[var(--accent)] disabled:opacity-50 flex items-center gap-2"
                                        >
                                            <RotateCcw size={14} /> {t('recordingSettings.recordToInstead', { path: mount.host_path ?? '' })}
                                        </button>
                                    </div>
                                </div>
                            )}
                            {customPathOnDocker && mount?.path_status !== 'container_layer' && (
                                <div className="flex gap-3 p-3 border border-[var(--border)] bg-[var(--bg-2)] text-sm">
                                    <div className="space-y-2">
                                        <div>
                                            {rich(
                                                t(mount?.path_status === 'other_mount'
                                                    ? 'recordingSettings.otherMountNote'
                                                    : 'recordingSettings.insideMountNote'),
                                                { path: () => <code>{mount?.custom_path}</code> },
                                            )}
                                        </div>
                                        <button
                                            type="button"
                                            onClick={handleResetStorage}
                                            disabled={loading}
                                            className="px-3 py-1.5 border border-[var(--border)] bg-[var(--panel)] hover:border-[var(--accent)] disabled:opacity-50 flex items-center gap-2"
                                        >
                                            <RotateCcw size={14} /> {t('recordingSettings.useDefault')}
                                        </button>
                                    </div>
                                </div>
                            )}
                        </div>
                    ) : (
                        <>
                            <p className="text-sm text-[var(--text-dim)] mb-6">
                                {t('recordingSettings.storageIntro')}
                            </p>
                            <div className="mb-4">
                                <label className="block text-sm font-medium mb-1">
                                    {rich(t('recordingSettings.recordingPath'), { hint: c => <span className="text-[var(--text-dim)] text-xs">{c}</span> })}
                                </label>
                                <input
                                    type="text"
                                    value={path}
                                    onChange={(e) => setPath(e.target.value)}
                                    className="w-full px-3 py-2 bg-[var(--bg-2)] border border-[var(--border)] focus:border-[var(--accent)] focus:outline-none"
                                    placeholder="./recordings" // i18n-ignore
                                />
                                <p className="text-xs text-[var(--text-dim)] mt-1">
                                    {t('recordingSettings.pathHelp')}
                                </p>
                            </div>
                        </>
                    )}

                    <div className="space-y-4">
                        {diskInfo && diskInfo.total > 0 && (
                            <div>
                                <div className="flex items-baseline justify-between text-sm mb-1.5">
                                    <span className="font-medium">{t('recordingSettings.diskUsage')}</span>
                                    <span className="text-[var(--text-dim)]">
                                        {t('recordingSettings.diskFree', { free: formatBytes(diskInfo.free), total: formatBytes(diskInfo.total), percent: Math.round((diskInfo.used / diskInfo.total) * 100) })}
                                    </span>
                                </div>
                                <UsageBar
                                    used={diskInfo.used}
                                    total={diskInfo.total}
                                    warnAt={floorInForce != null ? Math.max(0, 1 - (2 * floorInForce * 1024 ** 3) / diskInfo.total) : 0.8}
                                    critAt={floorInForce != null ? Math.max(0, 1 - (floorInForce * 1024 ** 3) / diskInfo.total) : 0.9}
                                />
                            </div>
                        )}
                    </div>
                </div>

                {!dockerManaged && (
                    <div className="flex justify-end">
                        <button
                            type="submit"
                            disabled={loading}
                            className="px-4 py-2 bg-[var(--accent)] text-white hover:bg-[var(--accent)]/90 disabled:opacity-50 flex items-center gap-2"
                        >
                            <Save size={16} />
                            {loading ? t('recordingSettings.saving') : t('recordingSettings.saveStorage')}
                        </button>
                    </div>
                )}
            </form>

            {/* Retention Settings */}
            <form onSubmit={handleSaveRetention} className="space-y-6">
                <div className="bg-[var(--panel)] border border-[var(--border)] p-6">
                    <h3 className="text-lg font-medium mb-4 flex items-center gap-2">
                        <Clock size={20} />
                        {t('recordingSettings.retentionPolicy')}
                    </h3>
                    <p className="text-sm text-[var(--text-dim)] mb-6">
                        {t('recordingSettings.retentionIntro')}
                    </p>

                    <div className="space-y-6">
                        {/* Retention Days */}
                        <div>
                            <label className="block text-sm font-medium mb-1">{t('recordingSettings.retentionDays')}</label>
                            <input
                                type="number"
                                min={0}
                                max={3650}
                                value={retentionDays}
                                onChange={(e) => setRetentionDays(parseInt(e.target.value) || 0)}
                                className="w-full px-3 py-2 bg-[var(--bg-2)] border border-[var(--border)] focus:border-[var(--accent)] focus:outline-none"
                                placeholder="30"
                            />
                            <p className="text-xs text-[var(--text-dim)] mt-1">
                                {t('recordingSettings.retentionDaysHelp')}
                            </p>
                        </div>

                        {/* Protect Flagged */}
                        <div className="flex items-center gap-3">
                            <input
                                type="checkbox"
                                id="protect-flagged"
                                checked={protectFlagged}
                                onChange={(e) => setProtectFlagged(e.target.checked)}
                                className="w-4 h-4 text-[var(--accent)] bg-[var(--bg-2)] border-[var(--border)] focus:ring-[var(--accent)]"
                            />
                            <label htmlFor="protect-flagged" className="text-sm font-medium flex items-center gap-2">
                                <Shield size={16} className="text-[var(--accent)]" />
                                {t('recordingSettings.protectFlagged')}
                            </label>
                        </div>
                        <p className="text-xs text-[var(--text-dim)] ml-7">
                            {t('recordingSettings.protectFlaggedHelp')}
                        </p>

                        {/* Minimum Free Space */}
                        <div>
                            <label className="block text-sm font-medium mb-1">{t('recordingSettings.minFreeSpace')}</label>
                            <input
                                type="number"
                                min={0}
                                max={100000}
                                value={minFreeSpace}
                                onChange={(e) => setMinFreeSpace(e.target.value === '' ? '' : parseInt(e.target.value))}
                                className="w-full px-3 py-2 bg-[var(--bg-2)] border border-[var(--border)] focus:border-[var(--accent)] focus:outline-none"
                                placeholder={autoFreeSpace != null ? t('recordingSettings.automaticGb', { gb: autoFreeSpace }) : t('recordingSettings.automatic')}
                            />
                            <p className="text-xs text-[var(--text-dim)] mt-1">
                                {autoFreeSpace != null
                                    ? t('recordingSettings.minFreeSpaceHelpHere', { gb: autoFreeSpace })
                                    : t('recordingSettings.minFreeSpaceHelp')}
                            </p>
                        </div>

                        {/* Purge quarantined footage under pressure */}
                        <div className="flex items-center gap-3">
                            <input
                                type="checkbox"
                                id="purge-orphaned"
                                checked={purgeOrphaned}
                                onChange={(e) => setPurgeOrphaned(e.target.checked)}
                                className="w-4 h-4 text-[var(--accent)] bg-[var(--bg-2)] border-[var(--border)] focus:ring-[var(--accent)]"
                            />
                            <label htmlFor="purge-orphaned" className="text-sm font-medium flex items-center gap-2">
                                <Archive size={16} className="text-[var(--accent)]" />
                                {t('recordingSettings.purgeOrphaned')}
                            </label>
                        </div>
                        <p className="text-xs text-[var(--text-dim)] ml-7">
                            {t('recordingSettings.purgeOrphanedHelp')}
                        </p>

                        {/* Detection boxes kept for playback */}
                        <div className="flex items-center gap-3">
                            <input
                                type="checkbox"
                                id="keep-detection-boxes"
                                checked={boxesAllowed && keepBoxes}
                                disabled={!boxesAllowed}
                                onChange={(e) => setKeepBoxes(e.target.checked)}
                                className="w-4 h-4 text-[var(--accent)] bg-[var(--bg-2)] border-[var(--border)] focus:ring-[var(--accent)]"
                            />
                            <label htmlFor="keep-detection-boxes" className="text-sm font-medium flex items-center gap-2">
                                <ScanEye size={16} className="text-[var(--accent)]" />
                                {t('recordingSettings.keepBoxes')}
                            </label>
                        </div>
                        <p className="text-xs text-[var(--text-dim)] ml-7">
                            {boxesAllowed ? t('recordingSettings.keepBoxesHelp') : t('recordingSettings.boxesOff')}
                        </p>
                    </div>
                </div>

                <div className="flex justify-end">
                    <button
                        type="submit"
                        disabled={loading}
                        className="px-4 py-2 bg-[var(--accent)] text-white hover:bg-[var(--accent)]/90 disabled:opacity-50 flex items-center gap-2"
                    >
                        <Save size={16} />
                        {loading ? t('recordingSettings.saving') : t('recordingSettings.saveRetention')}
                    </button>
                </div>
            </form>

            {/* Orphaned recordings — quarantined footage that could not be
                attributed to a current camera (e.g. after a database rebuild).
                Hidden when empty or when the user is not a superuser. */}
            {orphansAvailable && orphans.length > 0 && (
                <div className="mt-8 bg-[var(--panel)] border border-[color-mix(in_oklab,var(--warn)_45%,var(--border))] p-6">
                    <div className="flex items-center justify-between mb-4">
                        <h3 className="text-lg font-medium flex items-center gap-2">
                            <Archive size={20} className="text-[var(--warn)]" />
                            {t('recordingSettings.orphanedTitle')}
                        </h3>
                        <button
                            onClick={handleRescan}
                            disabled={orphanBusy !== null}
                            className="px-3 py-1.5 text-sm border border-[var(--border)] hover:border-[var(--accent)] disabled:opacity-50 flex items-center gap-2"
                        >
                            <RefreshCw size={14} className={orphanBusy === '__rescan__' ? 'animate-spin' : ''} />
                            {t('recordingSettings.rescan')}
                        </button>
                    </div>
                    <p className="text-sm text-[var(--text-dim)] mb-4">
                        {t('recordingSettings.orphanedIntro')}
                    </p>
                    <div className="overflow-x-auto">
                        <table className="w-full text-sm">
                            <thead>
                                <tr className="text-left text-[var(--text-dim)] border-b border-[var(--border)]">
                                    <th className="py-2 pr-4">{t('recordingSettings.colIdentity')}</th>
                                    <th className="py-2 pr-4">{t('recordingSettings.colFootage')}</th>
                                    <th className="py-2 pr-4">{t('recordingSettings.colReason')}</th>
                                    <th className="py-2 pr-4">{t('recordingSettings.attachTo')}</th>
                                    <th className="py-2"></th>
                                </tr>
                            </thead>
                            <tbody>
                                {orphans.map((o) => (
                                    <tr key={o.id} className="border-b border-[var(--border)] align-middle">
                                        <td className="py-3 pr-4">
                                            <div className="font-medium">
                                                {o.identity?.camera_name || o.original_dir || o.id}
                                            </div>
                                            <div className="text-xs text-[var(--text-dim)]">
                                                {/* i18n-ignore */}
                                                {o.identity?.ip_address ? `IP ${o.identity.ip_address} · ` : ''}
                                                {o.original_dir || o.id}
                                            </div>
                                        </td>
                                        <td className="py-3 pr-4 whitespace-nowrap">
                                            <div>{t('recordingSettings.filesSize', { count: o.file_count, size: formatBytes(o.total_bytes) })}</div>
                                            <div className="text-xs text-[var(--text-dim)]">
                                                {formatDay(o.earliest, fmt)} – {formatDay(o.latest, fmt)}
                                            </div>
                                        </td>
                                        <td className="py-3 pr-4 text-xs text-[var(--text-dim)] whitespace-nowrap">
                                            {o.reason === 'no-owner' && t('recordingSettings.reasonNoOwner')}
                                            {o.reason === 'uuid-mismatch' && t('recordingSettings.reasonUuidMismatch')}
                                            {o.reason === 'predates-camera' && t('recordingSettings.reasonPredates')}
                                            {!o.reason && t('common.unknown')}
                                        </td>
                                        <td className="py-3 pr-4">
                                            <select
                                                value={attachTarget[o.id] ?? ''}
                                                onChange={(e) =>
                                                    setAttachTarget((prev) => ({
                                                        ...prev,
                                                        [o.id]: e.target.value === '' ? '' : parseInt(e.target.value),
                                                    }))
                                                }
                                                className="px-2 py-1.5 bg-[var(--bg-2)] border border-[var(--border)] focus:border-[var(--accent)] focus:outline-none"
                                            >
                                                <option value="">{t('recordingSettings.selectCamera')}</option>
                                                {cameras.map((c) => (
                                                    <option key={c.id} value={c.id}>
                                                        {c.id === o.suggested_camera_id
                                                            ? t('recordingSettings.cameraSuggested', { name: c.name || t('common.cameraN', { id: c.id }) })
                                                            : c.name || t('common.cameraN', { id: c.id })}
                                                    </option>
                                                ))}
                                            </select>
                                        </td>
                                        <td className="py-3 whitespace-nowrap">
                                            <div className="flex items-center gap-2 justify-end">
                                                <button
                                                    onClick={() => handleAttach(o)}
                                                    disabled={orphanBusy !== null || attachTarget[o.id] === '' || attachTarget[o.id] === undefined}
                                                    className="px-3 py-1.5 text-sm bg-[var(--accent)] text-white hover:bg-[var(--accent)]/90 disabled:opacity-50 flex items-center gap-1.5"
                                                >
                                                    <Link2 size={14} />
                                                    {orphanBusy === o.id ? t('common.working') : t('recordingSettings.attach')}
                                                </button>
                                                {isAdmin && (
                                                <button
                                                    onClick={() => handleDeleteOrphan(o)}
                                                    disabled={orphanBusy !== null}
                                                    className="px-3 py-1.5 text-sm border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] text-[var(--danger)] hover:bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] disabled:opacity-50 flex items-center gap-1.5"
                                                >
                                                    <Trash2 size={14} />
                                                    {t('common.delete')}
                                                </button>
                                                )}
                                            </div>
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>
            )}
        </div>
    )
}
