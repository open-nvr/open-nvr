import type { Translate } from '../locales/types'

/**
 * A detection label as the operator reads it.
 *
 * The model names what it sees in English (`person`, `cell phone`), and
 * that name is also what is stored, filtered on and searched for, so it
 * must not change. This translates it only where it is shown. A label
 * the catalogue does not know (a custom model's class) is shown as the
 * model wrote it.
 */
export function detectionLabel(t: Translate, label: string | null | undefined): string {
  if (!label) return ''
  const key = `detectionLabel.${label.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_')}`
  const text = t(key)
  return text === key ? label : text
}
