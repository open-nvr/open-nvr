// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from '../../i18n'
import { apiService } from '../../lib/apiService'
import { rebaseToCurrentOrigin } from '../../lib/streamUrl'
import { Modal } from '../Modal'
import { VideoPlayer } from '../VideoPlayer'
import { useCameraStatus } from '../../hooks/useCameraStatus'
import { detectionsPreferred } from '../../lib/detectionFeed'
import { OverlayLayersButton } from './OverlayLayersButton'
import { useCameraAudio } from '../../lib/queries'
import { useLiveViewDenied } from '../../hooks/usePermissions'

type PeekCamera = {
  name: string
  location?: string | null
  ip_address?: string
  display_aspect_ratio?: string | null
}

/**
 * One camera live in a dialog, over whatever page opened it: closing it puts
 * the viewer back exactly where they were. Used where a list shows stills
 * (the tour editor, the Cameras grid) and live is one click away.
 */
export function LivePeek({ cameraId, cam, onClose, footer }: {
  cameraId: number
  cam: PeekCamera | undefined
  onClose: () => void
  /** Extra controls beside the camera's details, e.g. "Open in Live View". */
  footer?: ReactNode
}) {
  const { t } = useTranslation()
  // Same version as every other surface, so peek can pick up a warm
  // connection (lib/liveStreams) and leave one behind.
  const { version: streamVersion } = useCameraStatus(cameraId)
  const canHear = useCameraAudio()
  const liveDenied = useLiveViewDenied()
  const info = useQuery({
    enabled: !liveDenied,
    queryKey: ['tour-stream', cameraId],
    queryFn: async () => (await apiService.getTourStreamInfo(cameraId)).data as { urls?: { webrtc?: string; hls?: string }; token?: string },
    staleTime: 45 * 60_000,
  })
  const name = cam?.name ?? `#${cameraId}`
  const details = [cam?.location, cam?.ip_address].filter(Boolean).join(' · ')
  return (
    <Modal open title={t('tours.liveTitle', { name })} onClose={onClose} widthClassName="w-[calc(100vw-2rem)] max-w-4xl" bodyClassName="p-0">
      <div className="aspect-video bg-black" data-testid="tour-live-peek">
        {!liveDenied && info.data?.urls ? (
          <VideoPlayer
            noAudio={!canHear(cameraId)}
            mode="live"
            chrome="controls"
            keepWarm
            warmKey={streamVersion}
            whepUrl={rebaseToCurrentOrigin(info.data.urls.webrtc)}
            hlsUrl={rebaseToCurrentOrigin(info.data.urls.hls)}
            mediamtxToken={info.data.token}
            onAuthExpired={() => info.refetch()}
            preferredStreamType="webrtc"
            autoPlay
            muted
            displayAspectOverride={cam?.display_aspect_ratio}
            cameraId={cameraId}
            className="w-full h-full"
            showDetections={detectionsPreferred()}
            overlayScope="peek"
          />
        ) : (
          <div className="w-full h-full flex items-center justify-center text-sm text-white/60">
            {liveDenied ? t('live.noAccess') : info.isError ? t('tours.liveFailed') : t('tours.loading')}
          </div>
        )}
      </div>
      <div className="flex items-center justify-between gap-3 px-3 py-2 text-xs text-[var(--text-dim)]">
        <span className="truncate">{details}</span>
        <span className="flex items-center gap-2">
          {detectionsPreferred() && <OverlayLayersButton cameraId={cameraId} scope="peek" />}
          {footer}
        </span>
      </div>
    </Modal>
  )
}
