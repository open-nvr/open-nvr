// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { HardwareDevice, SystemResourcesResp } from '../../lib/queries'

type Translate = (key: string, vars?: Record<string, string | number>) => string

/** "Intel GPU (idle)", "2 × NVIDIA RTX A2000". */
export function deviceText(devices: HardwareDevice[], idle: string) {
  return devices.map((d) => `${d.count > 1 ? `${d.count} × ` : ''}${d.name}${d.in_use ? '' : ` (${idle})`}`).join(', ')
}

/** ["14 cores", "28 threads"]; one entry when they are equal or only one is known. */
export function coresText(hw: SystemResourcesResp['hardware'], t: Translate): string[] {
  const cores = hw?.cpu_cores ?? null
  const threads = hw?.cpu_threads ?? null
  return [
    ...(cores != null ? [t('dashboard.hw.cores', { n: cores })] : []),
    ...(threads != null && threads !== cores ? [t('dashboard.hw.threads', { n: threads })] : []),
  ]
}

/** Sizes for a narrow tile, in the total's unit and without needless decimals:
 *  (126 GB) → ["126 GB"], (126 GB, 121 GB) → ["121", "126 GB"]. */
export function shortSizes(total: number, part?: number): string[] {
  const tb = total >= 1024 ** 4
  const unit = tb ? 1024 ** 4 : 1024 ** 3
  const num = (v: number) => String(Number((v / unit).toFixed(v / unit >= 10 ? 0 : 1)))
  return [...(part != null ? [num(part)] : []), `${num(total)} ${tb ? 'TB' : 'GB'}`]
}
