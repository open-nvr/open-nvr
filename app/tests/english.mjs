// The English catalogue, filled the way the app's own t() fills it, for
// tests of helpers that take `t`. Asserting on the sentence the operator
// reads keeps these tests about the wording, not about a key's name.
import { translations } from '../src/locales/en.ts'

export const t = (key, values) => {
  const text = translations[key] ?? key
  return values ? text.replace(/\{\{(\w+)\}\}/g, (_, name) => String(values[name] ?? `{{${name}}}`)) : text
}
