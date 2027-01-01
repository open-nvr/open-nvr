import { Badge, type BadgeVariant } from './ui'
import { useTranslation, type Translate } from '../i18n'

/** What an app or an adapter needs and whether this box meets it — derived
 *  on the server from the tasks involved (`services/hardware_profile`), never
 *  declared by the app. Advisory: a badge beside "needs <task>", not a
 *  disabled button. */
export type HardwareBar = {
  cores: number | null
  ram_gb: number | null
  gpu: 'none' | 'optional' | 'recommended' | 'required'
  tasks: string[]
  verdict: 'ok' | 'tight' | 'short'
  reasons: string[]
}

// i18n-ignore
const VARIANT: Record<HardwareBar['verdict'], BadgeVariant> = { ok: 'success', tight: 'warning', short: 'destructive' }
const VERDICT_TEXT: Record<HardwareBar['verdict'], string> = {
  ok: 'hardwareBadge.verdictOk',
  tight: 'hardwareBadge.verdictTight',
  short: 'hardwareBadge.verdictShort', // i18n-ignore
}
const GPU_TEXT: Record<HardwareBar['gpu'], string | null> = {
  // i18n-ignore
  none: null, optional: 'hardwareBadge.gpuOptional', recommended: 'hardwareBadge.gpuRecommended', required: 'hardwareBadge.gpuRequired',
}

export function describeBar(bar: HardwareBar, t: Translate): string {
  const parts: string[] = []
  if (bar.cores) parts.push(t('hardwareBadge.cores', { count: bar.cores }))
  if (bar.ram_gb) parts.push(t('hardwareBadge.ramGb', { count: bar.ram_gb }))
  const gpu = GPU_TEXT[bar.gpu]
  if (gpu) parts.push(t(gpu))
  return parts.join(' · ')
}

export function HardwareBadge({ hardware }: { hardware?: HardwareBar | null }) {
  const { t } = useTranslation()
  if (!hardware) return null
  const bar = describeBar(hardware, t)
  if (!bar) return null
  const verdict = t(VERDICT_TEXT[hardware.verdict])
  const title = [
    t('hardwareBadge.needs', { bar, verdict }),
    ...hardware.reasons,
    t('hardwareBadge.advisory'),
  ].join(' ')
  return (
    <Badge variant={VARIANT[hardware.verdict]} title={title}>
      {t('hardwareBadge.summary', { bar, verdict })}
    </Badge>
  )
}
