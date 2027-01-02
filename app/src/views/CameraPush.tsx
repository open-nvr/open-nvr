/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Camera push: cameras at other places that send their own video to this
 * server over RTMP. Nothing is installed at the place; the camera is given
 * this server's address and a key. Provided by a separately installed
 * plugin (server: services/pro_features.py).
 */

import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { AlertTriangle, Check, Copy, KeyRound, Link2, Pause, Pencil, Play, Plus, RefreshCw, Trash2, Upload } from 'lucide-react'
import { useTranslation } from '../i18n'
import { useConfirm } from '../components/ui/ConfirmDialog'
import { useSnackbar } from '../components/Snackbar'
import { usePermissions } from '../hooks/usePermissions'
import { extractApiError } from '../lib/apiError'
import { copyText } from '../lib/copyText'
import { queryClient } from '../lib/queries'
import { pushState, roomForAnother, type PushState } from '../lib/cameraPush'
import { Badge, Button, EmptyState, Table, TBody, TD, TH, THead, TR, type BadgeVariant } from '../components/ui'
import { Field, Input } from '../components/ui/form'
import { PageTitleBar } from '../components/ui/layout'
import { Modal } from '../components/Modal'
import { ProFeaturePanel } from '../components/ProFeaturePanel'
import { FeatureLicenceStrip } from '../components/FeatureLicenceStrip'
import { featureService } from '../services/featureService'
import { cameraPushService, type PushAddresses, type PushCamera } from '../services/cameraPushService'

const CAMERAS_KEY = ['camera-push', 'cameras']
const STATUS_KEY = ['camera-push', 'status']

const STATE_BADGE: Record<PushState, { variant: BadgeVariant; labelKey: string }> = {
  live: { variant: 'success', labelKey: 'cameraPush.state.live' },
  connecting: { variant: 'info', labelKey: 'cameraPush.state.connecting' },
  waiting: { variant: 'neutral', labelKey: 'cameraPush.state.waiting' },
  paused: { variant: 'warning', labelKey: 'cameraPush.state.paused' },
}

function CopyRow({ label, text }: { label: string; text: string }) {
  const { t } = useTranslation()
  const [done, setDone] = useState(false)
  return (
    <Field label={label}>
      <div className="flex items-start gap-2">
        <code className="flex-1 break-all text-xs bg-[var(--bg)] border border-[var(--border)] px-2 py-1.5 font-mono">{text}</code>
        <Button size="sm" variant="outline" title={t('common.copy')}
          onClick={() => {
            void copyText(text).then(() => {
              setDone(true)
              window.setTimeout(() => setDone(false), 1500)
            }).catch(() => {})
          }}>
          {done ? <Check size={14} /> : <Copy size={14} />}
        </Button>
      </div>
    </Field>
  )
}

/** What to type into the camera, shown after adding one, after a new key,
 *  and on request. */
function AddressDialog({ name, addresses, onClose }: { name: string; addresses: PushAddresses; onClose: () => void }) {
  const { t } = useTranslation()
  return (
    <Modal open title={t('cameraPush.addressTitle', { name })} onClose={onClose}
      footer={<div className="flex justify-end"><Button variant="primary" onClick={onClose}>{t('common.done')}</Button></div>}>
      <div className="space-y-3">
        <p className="text-[var(--text-dim)]">{t('cameraPush.addressHint')}</p>
        <CopyRow label={t('cameraPush.oneField')} text={addresses.rtmp_address} />
        <CopyRow label={t('cameraPush.serverField')} text={addresses.rtmp_server} />
        <CopyRow label={t('cameraPush.keyField')} text={addresses.stream_key} />
        <p className="flex items-start gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-2 text-[var(--text-dim)]">
          <AlertTriangle size={14} className="mt-0.5 shrink-0 text-[var(--warning)]" />
          <span>{t('cameraPush.notEncrypted')}</span>
        </p>
        <p className="text-[var(--text-dim)]">{t('cameraPush.cameraSettings')}</p>
      </div>
    </Modal>
  )
}

/** Delete: in OpenNVR too (its recordings stay until retention), or only
 *  here, leaving the camera and its recordings in OpenNVR. */
function DeleteDialog({ camera, onClose, onDone }: { camera: PushCamera; onClose: () => void; onDone: () => void }) {
  const { t } = useTranslation()
  const { showError, showSuccess } = useSnackbar()
  const [busy, setBusy] = useState(false)
  const remove = async (keep: boolean) => {
    setBusy(true)
    try {
      await cameraPushService.remove(camera.id, keep)
      showSuccess(t('cameraPush.deleted', { name: camera.name }))
      onDone()
    } catch (e) {
      showError(extractApiError(e, t('cameraPush.deleteFailed')))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Modal open title={t('cameraPush.deleteTitle', { name: camera.name })} onClose={onClose}
      footer={
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="outline" onClick={onClose} disabled={busy}>{t('common.cancel')}</Button>
          <Button variant="outline" onClick={() => void remove(true)} disabled={busy}>{t('cameraPush.deleteKeep')}</Button>
          <Button variant="danger" onClick={() => void remove(false)} disabled={busy}>{t('cameraPush.deleteBoth')}</Button>
        </div>
      }>
      <div className="space-y-2">
        <p>{t('cameraPush.deleteMessage')}</p>
        <p className="text-[var(--text-dim)]">{t('cameraPush.deleteChoices')}</p>
      </div>
    </Modal>
  )
}

/** The Camera push page, or what it takes to use it. */
export function CameraPush() {
  const { data: features, isLoading, refetch } = useQuery({
    queryKey: ['features'], queryFn: featureService.list, staleTime: 30_000,
  })
  const view = features?.find((f) => f.feature === 'camera-push')
  if (isLoading) return null
  const changed = () => { void refetch(); void queryClient.invalidateQueries({ queryKey: ['camera-push'] }) }
  if (view && view.state !== 'ready') {
    return <ProFeaturePanel view={view} onChanged={changed} />
  }
  return (
    <div className="space-y-3">
      {view && <FeatureLicenceStrip view={view} onChanged={changed} />}
      <CameraPushPage />
    </div>
  )
}

function CameraPushPage() {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const { showError, showSuccess } = useSnackbar()
  const { hasPermission } = usePermissions()
  const canManage = hasPermission('cameras.manage')
  const { data: cameras = [], isLoading, refetch, isFetching } = useQuery({
    queryKey: CAMERAS_KEY, queryFn: cameraPushService.list, refetchInterval: 5000,
  })
  const { data: status } = useQuery({ queryKey: STATUS_KEY, queryFn: cameraPushService.status, refetchInterval: 15000 })
  const [creating, setCreating] = useState(false)
  const [newName, setNewName] = useState('')
  const [shown, setShown] = useState<{ name: string; addresses: PushAddresses } | null>(null)
  const [renaming, setRenaming] = useState<{ camera: PushCamera; name: string } | null>(null)
  const [deleting, setDeleting] = useState<PushCamera | null>(null)
  const [busy, setBusy] = useState(false)

  const reload = () => { void queryClient.invalidateQueries({ queryKey: ['camera-push'] }) }
  const act = async (fn: () => Promise<unknown>, done: string, failed: string) => {
    setBusy(true)
    try {
      await fn()
      showSuccess(done)
      reload()
    } catch (e) {
      showError(extractApiError(e, failed))
    } finally {
      setBusy(false)
    }
  }

  const create = async () => {
    setBusy(true)
    try {
      const made = await cameraPushService.add(newName.trim())
      setCreating(false)
      setNewName('')
      setShown({ name: made.camera.name, addresses: made.addresses })
      reload()
    } catch (e) {
      showError(extractApiError(e, t('cameraPush.addFailed')))
    } finally {
      setBusy(false)
    }
  }

  const showAddress = async (c: PushCamera) => {
    try {
      setShown({ name: c.name, addresses: await cameraPushService.addresses(c.id) })
    } catch (e) {
      showError(extractApiError(e, t('cameraPush.addressFailed')))
    }
  }

  const newKey = async (c: PushCamera) => {
    if (!(await confirm({ title: t('cameraPush.newKeyTitle', { name: c.name }), message: t('cameraPush.newKeyMessage'),
      confirmLabel: t('cameraPush.newKey'), danger: true }))) return
    try {
      const r = await cameraPushService.rotateKey(c.id)
      setShown({ name: c.name, addresses: r.addresses })
      reload()
    } catch (e) {
      showError(extractApiError(e, t('cameraPush.newKeyFailed')))
    }
  }

  const full = !roomForAnother(status)
  const addButton = canManage && (
    <Button size="sm" variant="primary" onClick={() => setCreating(true)} disabled={full}
      title={full ? t('cameraPush.limitReached', { count: status?.camera_limit ?? 0 }) : undefined}>
      <Plus size={14} /> {t('cameraPush.add')}
    </Button>
  )

  return (
    <div className="space-y-3">
      <div className="border border-[var(--border)] bg-[var(--panel-2)]">
        <PageTitleBar
          icon={<Upload size={16} />}
          title={t('nav.cameraPush')}
          description={t('cameraPush.description')}
          actions={
            <>
              <Button size="sm" variant="ghost" onClick={() => refetch()} title={t('common.refresh')} disabled={isFetching}>
                <RefreshCw size={14} />
              </Button>
              {addButton}
            </>
          }
        />
      </div>

      {status && !status.receiver_running && (
        <p className="flex items-start gap-2 border border-[var(--border)] bg-[var(--panel-2)] p-3">
          <AlertTriangle size={14} className="mt-0.5 shrink-0 text-[var(--warning)]" />
          <span>{t('cameraPush.receiverDown')}</span>
        </p>
      )}
      {status && !status.public_host_set && (
        <p className="border border-[var(--border)] bg-[var(--panel-2)] p-3 text-[var(--text-dim)]">
          {t('cameraPush.hostNotSet', { host: status.public_host, port: status.rtmp_port })}
        </p>
      )}

      {!isLoading && cameras.length === 0 ? (
        <EmptyState
          icon={<Upload size={28} />}
          title={t('cameraPush.emptyTitle')}
          description={t('cameraPush.emptyDescription')}
          action={canManage ? <Button variant="primary" onClick={() => setCreating(true)} disabled={full}><Plus size={14} /> {t('cameraPush.add')}</Button> : undefined}
        />
      ) : (
        <Table>
          <THead>
            <TR>
              <TH>{t('cameraPush.col.name')}</TH>
              <TH>{t('cameraPush.col.state')}</TH>
              <TH>{t('cameraPush.col.camera')}</TH>
              <TH><span className="sr-only">{t('common.actions')}</span></TH>
            </TR>
          </THead>
          <TBody>
            {cameras.map((c) => {
              const badge = STATE_BADGE[pushState(c)]
              return (
                <TR key={c.id} id={`camera-${c.core_camera_id}`}>
                  <TD className="font-medium">{c.name}</TD>
                  <TD><Badge variant={badge.variant}>{t(badge.labelKey)}</Badge></TD>
                  <TD><Link className="underline" to={`/cameras#camera-${c.core_camera_id}`}>{t('cameraPush.cameraLink', { id: c.core_camera_id })}</Link></TD>
                  <TD>
                    {canManage && (
                      <div className="flex flex-wrap justify-end gap-1">
                        <Button size="sm" variant="outline" onClick={() => void showAddress(c)}>
                          <Link2 size={13} /> {t('cameraPush.showAddress')}
                        </Button>
                        <Button size="sm" variant="ghost" title={t('cameraPush.rename')} disabled={busy}
                          onClick={() => setRenaming({ camera: c, name: c.name })}>
                          <Pencil size={14} />
                        </Button>
                        {c.enabled ? (
                          <Button size="sm" variant="ghost" title={t('cameraPush.pause')} disabled={busy}
                            onClick={() => void act(() => cameraPushService.pause(c.id), t('cameraPush.paused', { name: c.name }), t('cameraPush.pauseFailed'))}>
                            <Pause size={14} />
                          </Button>
                        ) : (
                          <Button size="sm" variant="ghost" title={t('cameraPush.resume')} disabled={busy}
                            onClick={() => void act(() => cameraPushService.resume(c.id), t('cameraPush.resumed', { name: c.name }), t('cameraPush.resumeFailed'))}>
                            <Play size={14} />
                          </Button>
                        )}
                        <Button size="sm" variant="ghost" title={t('cameraPush.newKey')} disabled={busy} onClick={() => void newKey(c)}>
                          <KeyRound size={14} />
                        </Button>
                        <Button size="sm" variant="ghost" title={t('common.delete')} disabled={busy} onClick={() => setDeleting(c)}>
                          <Trash2 size={14} />
                        </Button>
                      </div>
                    )}
                  </TD>
                </TR>
              )
            })}
          </TBody>
        </Table>
      )}

      {creating && (
        <Modal open title={t('cameraPush.addTitle')} onClose={() => setCreating(false)}
          footer={
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={() => setCreating(false)}>{t('common.cancel')}</Button>
              <Button variant="primary" disabled={!newName.trim() || busy} onClick={() => void create()}>{t('cameraPush.addAndGetAddress')}</Button>
            </div>
          }>
          <div className="space-y-3">
            <Field label={t('cameraPush.cameraName')} required>
              <Input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder={t('cameraPush.cameraNamePlaceholder')} autoFocus maxLength={100}
                onKeyDown={(e) => { if (e.key === 'Enter' && newName.trim() && !busy) void create() }} />
            </Field>
            <p className="text-[var(--text-dim)]">{t('cameraPush.addHint')}</p>
          </div>
        </Modal>
      )}
      {renaming && (
        <Modal open title={t('cameraPush.renameTitle', { name: renaming.camera.name })} onClose={() => setRenaming(null)}
          footer={
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={() => setRenaming(null)}>{t('common.cancel')}</Button>
              <Button variant="primary" disabled={!renaming.name.trim() || busy}
                onClick={() => {
                  const r = renaming
                  void act(() => cameraPushService.rename(r.camera.id, r.name.trim()), t('cameraPush.renamed'), t('cameraPush.renameFailed'))
                    .then(() => setRenaming(null))
                }}>{t('common.save')}</Button>
            </div>
          }>
          <Field label={t('cameraPush.cameraName')} required>
            <Input value={renaming.name} onChange={(e) => setRenaming({ ...renaming, name: e.target.value })} autoFocus maxLength={100} />
          </Field>
        </Modal>
      )}
      {shown && <AddressDialog name={shown.name} addresses={shown.addresses} onClose={() => setShown(null)} />}
      {deleting && <DeleteDialog camera={deleting} onClose={() => setDeleting(null)} onDone={() => { setDeleting(null); reload() }} />}
    </div>
  )
}
