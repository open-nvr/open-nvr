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

import { useMemo, useRef } from 'react'

/** Series inks in fixed order (index.css), one per camera slot (max 4). */
const SERIES = ['var(--series-1)', 'var(--series-2)', 'var(--series-3)', 'var(--series-4)']

/**
 * A colour per selected camera. A camera keeps its colour while it stays
 * selected: removing another camera must not repaint it. A newly selected
 * camera takes the lowest free colour.
 */
export function useCameraInks(ids: number[]): Record<number, string> {
  const slotsRef = useRef(new Map<number, number>())
  const key = ids.join(',')
  return useMemo(() => {
    const prev = slotsRef.current
    const next = new Map<number, number>()
    for (const id of ids) if (prev.has(id)) next.set(id, prev.get(id)!)
    for (const id of ids) {
      if (next.has(id)) continue
      const used = new Set(next.values())
      let k = 0
      while (used.has(k)) k++
      next.set(id, k)
    }
    slotsRef.current = next
    const out: Record<number, string> = {}
    next.forEach((slot, id) => {
      out[id] = SERIES[slot % SERIES.length]
    })
    return out
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
}
