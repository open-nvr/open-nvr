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

// "Someone is in the yard. Send the drone?" A workflow's Ask a person step,
// answered beside the drone it would send. Only questions with a reply that
// sets this app in motion are shown; other workflows' questions are not
// about the drone. Needs `workflows.approve`: the caller checks it.

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Plane } from 'lucide-react'
import { useDateFormat, useTranslation } from '../../i18n'
import { Button, Card, CardContent, CardHeader, CardTitle } from '../ui'
import { AuthedImage } from '../AuthedImage'
import { cameraService } from '../../services/cameraService'
import { missionsService } from '../../services/missionsService'
import { extractApiError } from '../../lib/apiError'
import { countdown, questionsFor, sets, type Approval } from '../../lib/approvals'

const KEY = ['approvals', 'open']

export function DispatchQuestions({ appId, now }: { appId: string; now: number }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [answered, setAnswered] = useState<number | null>(null)

  const open = useQuery({
    queryKey: KEY,
    queryFn: async () => {
      const { data } = await missionsService.getApprovals()
      return (Array.isArray(data) ? data : []) as Approval[]
    },
    retry: 0,
    // Someone is standing in the yard: the question must not wait for a slow poll.
    refetchInterval: 2000,
  })
  const answer = useMutation({
    mutationFn: async ({ id, reply }: { id: number; reply: string }) => {
      const { data } = await missionsService.answerApproval(id, reply)
      return data as Approval
    },
    onSuccess: (a) => {
      setAnswered(a.id)
      // Gone at once, so a second click cannot land on it.
      qc.setQueryData<Approval[]>(KEY, (old) => (old ?? []).filter((q) => q.id !== a.id))
    },
    // Answered by someone else, or out of time: read the list again.
    onError: () => qc.invalidateQueries({ queryKey: KEY }),
  })
  // What the answer set off: the app may still have refused.
  const after = useQuery({
    queryKey: ['approvals', answered],
    queryFn: async () => (await missionsService.getApproval(answered!)).data as Approval,
    enabled: answered != null,
    retry: 0,
    refetchInterval: (q) => (q.state.data?.run_status === 'done' || q.state.data?.run_status === 'failed' ? false : 1000),
  })

  const questions = questionsFor(open.data, appId)
  const problems = after.data?.problems ?? []
  if (!questions.length && !answer.isError && !problems.length && !open.isError) return null

  return (
    <div className="space-y-3">
      {open.isError && <Note>{t('missions.ask.unread')}</Note>}
      {answer.isError && <Note>{extractApiError(answer.error, t('missions.ask.failed'))}</Note>}
      {problems.map((p) => <Note key={p}><b>{t('missions.ask.notDone')}</b> {p}</Note>)}
      {questions.map((q) => (
        <Question key={q.id} q={q} appId={appId} now={now} busy={answer.isPending}
                  onReply={(reply) => { setAnswered(null); answer.mutate({ id: q.id, reply }) }} />
      ))}
    </div>
  )
}

function Question({ q, appId, now, busy, onReply }: {
  q: Approval; appId: string; now: number; busy: boolean; onReply: (reply: string) => void
}) {
  const { t } = useTranslation()
  const fmt = useDateFormat()
  // The picture is fetched once, when the question shows: say when that was.
  const [seenAt] = useState(() => new Date().toISOString())
  return (
    <Card style={{ borderColor: 'var(--warn)' }}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2"><Plane size={16} /> <span role="alert">{q.question}</span></CardTitle>
      </CardHeader>
      <CardContent className="flex flex-wrap items-start gap-4 text-sm">
        {q.camera_id != null && (
          <figure className="w-64 max-w-full">
            <AuthedImage
              fetchBlob={() => cameraService.getCameraSnapshot(q.camera_id!)}
              queryKey={['approval-picture', q.id]}
              alt={q.camera ?? ''}
              className="aspect-video w-full object-cover rounded"
            />
            <figcaption className="mt-1 text-xs text-[var(--text-dim)]">{q.camera} · {fmt.time(seenAt)}</figcaption>
          </figure>
        )}
        <div className="flex-1 min-w-56 space-y-3">
          <p className="text-[var(--text-dim)]">
            {t('missions.ask.from', { name: q.workflow_name ?? '?', time: fmt.time(q.created_at) })}
          </p>
          <div className="flex flex-wrap gap-2">
            {q.replies.map((r) => (
              <Button key={r} variant={sets(q, r, appId) ? 'primary' : 'outline'} disabled={busy} onClick={() => onReply(r)}>
                {sets(q, r, appId) && <Plane size={14} />} {r}
              </Button>
            ))}
          </div>
          <p className="tabular-nums" role="timer">{t('missions.ask.left', { left: countdown(q.timeout_at, now) })}</p>
        </div>
      </CardContent>
    </Card>
  )
}

function Note({ children }: { children: React.ReactNode }) {
  return (
    <p role="alert" className="px-3 py-2 text-sm border"
       style={{ borderColor: 'color-mix(in oklab, var(--danger) 50%, transparent)', background: 'color-mix(in oklab, var(--danger) 10%, transparent)' }}>
      {children}
    </p>
  )
}
