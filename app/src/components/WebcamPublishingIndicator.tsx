// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

/**
 * The header's reminder that this tab is publishing a webcam
 * (lib/webcamSessions): which camera, how it is doing, a way back to its
 * page and a Stop. Renders nothing when no webcam is being published.
 */

import { Link } from 'react-router-dom'
import { Square } from 'lucide-react'
import { stopSession, useWebcamSessions, type WebcamSession } from '../lib/webcamSessions'
import { useTranslation, type Translate } from '../i18n'

function dot(s: WebcamSession, t: Translate): { color: string; label: string } {
  switch (s.state.kind) {
    case 'live': return { color: 'var(--danger)', label: t('webcamPublishingIndicator.publishing') }
    case 'connecting': return { color: 'var(--warn)', label: t('webcamPublishingIndicator.connecting') }
    case 'retrying': return { color: 'var(--warn)', label: t('webcamPublishingIndicator.reconnecting') }
    case 'error': return { color: 'var(--text-dim)', label: t('webcamPublishingIndicator.stopped') }
    default: return { color: 'var(--text-dim)', label: t('webcamPublishingIndicator.notPublishing') }
  }
}

export function WebcamPublishingIndicator() {
  const { t } = useTranslation()
  const sessions = useWebcamSessions()
  if (sessions.length === 0) return null
  return (
    <div className="flex items-center gap-1 mr-1">
      {sessions.map((s) => {
        const d = dot(s, t)
        return (
          <div
            key={s.cameraId}
            className="inline-flex items-center border border-[var(--border)] bg-[var(--panel)] text-xs h-7"
            title={t('webcamPublishingIndicator.tooltip', { state: d.label, camera: s.cameraName })}
          >
            <Link to={`/cameras/${s.cameraId}/publish`} className="inline-flex items-center gap-1.5 px-2 h-full hover:bg-[var(--panel-2)]">
              <span
                className={`w-2 h-2 rounded-full ${s.state.kind === 'live' ? 'animate-pulse' : ''}`}
                style={{ background: d.color }}
                aria-hidden="true"
              />
              <span className="max-w-[10rem] truncate max-sm:hidden">{s.cameraName}</span>
              <span className="sr-only">{d.label}</span>
            </Link>
            <button
              type="button"
              onClick={() => stopSession(s.cameraId)}
              className="px-1.5 h-full border-l border-[var(--border)] text-[var(--text-dim)] hover:text-[var(--danger)]"
              aria-label={t('webcamPublishingIndicator.stopPublishingTo', { camera: s.cameraName })}
              title={t('webcamPublishingIndicator.stopPublishing')}
            >
              <Square size={11} />
            </button>
          </div>
        )
      })}
    </div>
  )
}
